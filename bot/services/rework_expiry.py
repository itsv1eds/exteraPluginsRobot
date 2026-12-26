from __future__ import annotations

import asyncio
import logging

from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramRetryAfter
from aiogram.types import InlineKeyboardMarkup

from bot.context import get_lang
from bot.formatting import plain_html
from bot.keyboards import _btn
from bot.services.audit import add_audit_event
from bot.services.moderation import request_title
from bot.texts import t
from core.request_store import (
    collect_expired_rework_requests,
    collect_rework_warnings,
    grant_rework_grace_all,
    request_callback_token,
)
from core.storage import flush_documents

logger = logging.getLogger(__name__)


def _rework_edit_kb(entry: dict, lang: str) -> InlineKeyboardMarkup | None:
    request_id = str(entry.get("id") or "").strip()
    if not request_id:
        return None
    try:
        token = request_callback_token(request_id)
    except ValueError:
        return None
    if not token:
        return None
    prefix = "pendupdreq" if entry.get("type") == "update" else "pendreq"
    return InlineKeyboardMarkup(
        inline_keyboard=[[_btn(t("btn_edit_request", lang), callback_data=f"{prefix}:{token}", icon="edit")]]
    )


async def _send_safe(
    bot,
    user_id: int,
    text: str,
    reply_markup: InlineKeyboardMarkup | None = None,
) -> bool:
    for attempt in range(2):
        try:
            await bot.send_message(
                int(user_id),
                text,
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
                reply_markup=reply_markup,
            )
            return True
        except TelegramRetryAfter as exc:
            if attempt == 0:
                await asyncio.sleep(float(exc.retry_after or 1))
                continue
            logger.warning("Failed to send rework notice to %s after retry: %s", user_id, exc)
            return False
        except Exception as exc:
            logger.warning("Failed to send rework notice to %s: %s", user_id, exc)
            return False
    return False


async def notify_rework_warning(bot, entry: dict, *, days: int = 1) -> bool:
    user_id = (entry.get("payload") or {}).get("user_id")
    if not user_id:
        return False
    uid = int(user_id)
    lang = get_lang(uid)
    name = plain_html(request_title(entry))
    text = (
        t("notify_rework_expiring_1d", lang, name=name)
        if days == 1
        else t("notify_rework_expiring_days", lang, name=name, days=days)
    )
    return await _send_safe(bot, uid, text, reply_markup=_rework_edit_kb(entry, lang))


async def notify_rework_expired(bot, entry: dict) -> bool:
    user_id = (entry.get("payload") or {}).get("user_id")
    if not user_id:
        return False
    uid = int(user_id)
    lang = get_lang(uid)
    name = plain_html(request_title(entry))
    return await _send_safe(bot, uid, t("notify_rework_expired", lang, name=name))


async def process_rework_expirations(bot) -> tuple[int, int]:
    expired = collect_expired_rework_requests()
    for entry in expired:
        add_audit_event(
            "moderation.rework_expired",
            actor_id=0,
            actor="system",
            request_id=str(entry.get("id") or ""),
        )
        await notify_rework_expired(bot, entry)
    warnings = collect_rework_warnings()
    for entry in warnings:
        await notify_rework_warning(bot, entry, days=1)
    return len(expired), len(warnings)


async def warn_all_rework_now(bot, *, days: int = 3) -> dict[str, int]:
    entries = grant_rework_grace_all(days=days)
    await flush_documents("requests")
    sent = 0
    failed = 0
    for idx, entry in enumerate(entries):
        if await notify_rework_warning(bot, entry, days=days):
            sent += 1
        else:
            failed += 1
        if idx + 1 < len(entries):
            await asyncio.sleep(0.05)
    return {"total": len(entries), "sent": sent, "failed": failed}
