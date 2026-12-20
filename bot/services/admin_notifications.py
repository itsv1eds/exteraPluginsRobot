from __future__ import annotations

from bot.services.plugin_files import send_plugin_document

import asyncio
import html
import logging
from copy import deepcopy
from time import monotonic
from datetime import datetime, timezone
from typing import Any

from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError

from bot.cache import (
    get_admins_icons,
    get_admins_plugins,
    get_admins_super,
    get_config,
    invalidate,
)
from bot.context import get_lang
from bot.helpers import blank_and_delete, link_preview_options, message_is_too_old
from bot.services.file_storage import file_available
from bot.keyboards import admin_appeal_decision_kb, admin_review_kb
from bot.services.moderation import (
    forum_text_with_votes,
    moderation_config,
    request_title,
    vote_counts,
    vote_summary,
)
from bot.texts import t
from core.request_store import get_request_by_id, update_request_payload
from core.storage import save_config

logger = logging.getLogger(__name__)
_unreachable_until: dict[tuple[int, int], float] = {}
_PRIVATE_UNREACHABLE_TTL = 24 * 60 * 60
_GROUP_UNREACHABLE_TTL = 60 * 60


def clear_notification_failure(bot, chat_id: int) -> None:
    _unreachable_until.pop((getattr(bot, "id", 0), int(chat_id)), None)


def _notification_unreachable(bot, chat_id: int, exc: BaseException | None = None) -> bool:
    key = (getattr(bot, "id", 0), int(chat_id))
    if exc is not None and is_unreachable_chat(exc):
        _unreachable_until[key] = monotonic() + (_PRIVATE_UNREACHABLE_TTL if int(chat_id) > 0 else _GROUP_UNREACHABLE_TTL)
        if len(_unreachable_until) > 512:
            _unreachable_until.pop(next(iter(_unreachable_until)))
        return True
    if _unreachable_until.get(key, 0) > monotonic():
        return True
    _unreachable_until.pop(key, None)
    return False

NOTIFICATION_PREF_LABEL_KEYS: dict[str, str] = {
    "new_plugins": "admin_notify_pref_new_plugins",
    "updates": "admin_notify_pref_updates",
    "deletions": "admin_notify_pref_deletions",
    "appeals": "admin_notify_pref_appeals",
    "author_replies": "admin_notify_pref_author_replies",
    "threshold": "admin_notify_pref_threshold",
}
NOTIFICATION_PREF_DEFAULTS: dict[str, bool] = {
    "new_plugins": True,
    "updates": True,
    "deletions": True,
    "appeals": True,
    "author_replies": True,
    "threshold": True,
}


def admin_notification_preferences(user_id: int | None) -> dict[str, bool]:
    prefs = dict(NOTIFICATION_PREF_DEFAULTS)
    if not user_id:
        return prefs
    cfg = get_config()
    moderation = cfg.get("moderation", {}) if isinstance(cfg, dict) else {}
    raw_all = moderation.get("admin_notification_preferences") if isinstance(moderation, dict) else {}
    raw_user = raw_all.get(str(user_id)) if isinstance(raw_all, dict) else {}
    if isinstance(raw_user, dict):
        for key in NOTIFICATION_PREF_DEFAULTS:
            if key in raw_user:
                prefs[key] = bool(raw_user.get(key))
    return prefs


async def notify_admins_event(bot, event: str, text: str) -> int:
    targets = [
        int(admin_id)
        for admin_id in get_admins_super()
        if admin_notification_enabled(int(admin_id), event)
        and not _notification_unreachable(bot, admin_id)
    ]
    if not targets:
        return 0
    semaphore = asyncio.Semaphore(4)

    async def send_one(admin_id: int) -> int:
        async with semaphore:
            try:
                await bot.send_message(
                    admin_id,
                    text,
                    parse_mode=ParseMode.HTML,
                    disable_web_page_preview=True,
                )
                return 1
            except Exception as exc:
                if _notification_unreachable(bot, admin_id, exc):
                    logger.info("event=admin_notify.unreachable admin=%s type=%s", admin_id, event)
                else:
                    logger.exception("event=admin_notify.failed admin=%s type=%s", admin_id, event)
                return 0

    results = await asyncio.gather(*(send_one(admin_id) for admin_id in targets), return_exceptions=True)
    return sum(item for item in results if isinstance(item, int))


def admin_notification_enabled(user_id: int | None, event: str) -> bool:
    if event not in NOTIFICATION_PREF_DEFAULTS:
        return True
    return admin_notification_preferences(user_id).get(event, True)


def set_admin_notification_preference(user_id: int, event: str, enabled: bool) -> dict[str, bool]:
    if event not in NOTIFICATION_PREF_DEFAULTS:
        raise ValueError(event)
    cfg = get_config()
    moderation = cfg.setdefault("moderation", {})
    if not isinstance(moderation, dict):
        moderation = {}
        cfg["moderation"] = moderation
    all_prefs = moderation.setdefault("admin_notification_preferences", {})
    if not isinstance(all_prefs, dict):
        all_prefs = {}
        moderation["admin_notification_preferences"] = all_prefs
    user_prefs = all_prefs.setdefault(str(user_id), {})
    if not isinstance(user_prefs, dict):
        user_prefs = {}
        all_prefs[str(user_id)] = user_prefs
    user_prefs[event] = bool(enabled)
    save_config(cfg)
    invalidate("config")
    return admin_notification_preferences(user_id)


def notification_chat_ids() -> list[int]:
    cfg = get_config()
    moderation = cfg.get("moderation", {}) if isinstance(cfg, dict) else {}
    raw = moderation.get("notification_chat_ids") if isinstance(moderation, dict) else []
    if not isinstance(raw, list):
        raw = []
    result: list[int] = []
    for item in raw:
        try:
            chat_id = int(item)
        except Exception:
            continue
        if chat_id and chat_id not in result:
            result.append(chat_id)
    return result


def request_notification_event(entry: dict[str, Any]) -> str:
    payload = entry.get("payload", {}) if isinstance(entry.get("payload"), dict) else {}
    request_type = str(entry.get("type") or "new")
    if payload.get("submission_type") == "icon" or payload.get("icon"):
        return "icons"
    if request_type == "update":
        return "updates"
    if request_type == "delete":
        return "deletions"
    return "new_plugins"


_UNREACHABLE_MARKERS = (
    "bot can't initiate conversation",
    "bot was blocked by the user",
    "user is deactivated",
    "chat not found",
)


def is_unreachable_chat(exc: BaseException) -> bool:
    if not isinstance(exc, (TelegramForbiddenError, TelegramBadRequest)):
        return False
    text = str(exc).lower()
    return any(marker in text for marker in (*_UNREACHABLE_MARKERS, "chat not found"))


def _comment_media_count(entry: dict[str, Any] | None) -> int:
    if not isinstance(entry, dict):
        return 0
    payload = entry.get("payload", {}) if isinstance(entry.get("payload"), dict) else {}
    if not isinstance(payload, dict):
        return 0
    return len([m for m in (payload.get("comment_media") or []) if isinstance(m, dict) and m.get("file_id")])


async def send_review_notification(
    bot,
    chat_id: int,
    entry: dict[str, Any],
    text: str,
    file_path: str | None,
    *,
    commit: bool = True,
) -> tuple[str, dict[str, Any]] | None:
    if _notification_unreachable(bot, chat_id):
        return None
    request_id = str(entry.get("id") or "")
    payload = entry.get("payload", {}) if isinstance(entry.get("payload"), dict) else {}
    if payload.get("moderation_forum_text"):
        text = forum_text_with_votes(entry)
    else:
        from bot.services.request_context import author_context

        context = author_context(payload, existing_text=text)
        if context:
            text += "\n\n" + context
    user_id = int(payload.get("user_id") or 0)
    sent_message_ids: list[int] = []
    request_type = str(entry.get("type") or "new")
    can_delete = request_type == "delete" and int(chat_id) in get_admins_super()
    media_count = _comment_media_count(entry)
    try:
        msg = await bot.send_message(
            chat_id,
            text,
            parse_mode=ParseMode.HTML,
            reply_markup=admin_review_kb(
                request_id,
                user_id,
                submit_label=t("admin_submit_delete", "ru") if request_type == "delete" else None,
                submit_callback=f"adm:delete:{request_id}" if request_type == "delete" else None,
                allow_publish=can_delete,
                allow_vote=request_type != "delete",
                media_count=media_count,
            ),
            disable_web_page_preview=True,
        )
        sent_message_ids.append(int(msg.message_id))
        file_msg = None
        item = payload.get("plugin") or payload.get("icon") or {}
        moderation_file_id = payload.get("moderation_file_id")
        if file_path and (moderation_file_id or item.get("file_id") or file_available(file_path)):
            file_msg = await send_plugin_document(
                bot,
                chat_id,
                {**item, "file_path": file_path},
                file_id=moderation_file_id,
                reply_to_message_id=msg.message_id,
                allow_sending_without_reply=True,
                disable_notification=True,
            )
            sent_message_ids.append(int(file_msg.message_id))
        info: dict[str, Any] = {
            "chat_id": int(chat_id),
            "kind": "text",
            "message_id": int(msg.message_id),
            "sent_at": datetime.now(timezone.utc).isoformat(),
        }
        if file_msg:
            info["file_message_id"] = int(file_msg.message_id)
        if commit:
            mapping = payload.get("admin_notify_messages")
            if not isinstance(mapping, dict):
                mapping = {}
            mapping[str(chat_id)] = info
            payload["admin_notify_messages"] = mapping
            update_request_payload(request_id, {"admin_notify_messages": mapping})
        return str(chat_id), info
    except Exception as exc:
        for message_id in reversed(sent_message_ids):
            try:
                await blank_and_delete(bot, chat_id, message_id)
            except Exception:
                logger.warning(
                    "event=submission.notify_review_target.rollback_failed request_id=%s chat_id=%s message_id=%s",
                    request_id,
                    chat_id,
                    message_id,
                    exc_info=True,
                )
        if _notification_unreachable(bot, chat_id, exc):
            logger.warning(
                "event=submission.notify_review_target.unreachable request_id=%s chat_id=%s reason=%s",
                request_id, chat_id, str(exc).split(" - ")[-1],
            )
            return None
        logger.warning("event=submission.notify_review_target.failed request_id=%s chat_id=%s", request_id, chat_id, exc_info=True)
        return None


async def send_review_notifications(bot, entry: dict[str, Any], text: str, file_path: str | None) -> None:
    payload = entry.get("payload", {}) if isinstance(entry.get("payload"), dict) else {}
    submission_type = payload.get("submission_type") or ("icon" if payload.get("icon") else "plugin")
    superadmins = set(get_admins_super())
    if submission_type == "icon":
        admins = set(get_admins_icons()) - superadmins
    else:
        admins = set(get_admins_plugins()) - superadmins
    event = request_notification_event(entry)
    admin_targets = {
        int(x)
        for x in admins
        if str(x).lstrip("-").isdigit() and admin_notification_enabled(int(x), event)
    }
    targets = sorted(admin_targets | set(notification_chat_ids()))
    if not targets:
        return
    semaphore = asyncio.Semaphore(4)

    async def send_one(chat_id: int) -> tuple[str, dict[str, Any]] | None:
        async with semaphore:
            return await send_review_notification(bot, chat_id, entry, text, file_path, commit=False)

    results = await asyncio.gather(*(send_one(chat_id) for chat_id in targets), return_exceptions=True)
    updates: dict[str, dict[str, Any]] = {}
    for result in results:
        if isinstance(result, tuple) and len(result) == 2:
            chat_key, info = result
            updates[str(chat_key)] = info
    if not updates:
        return
    existing = payload.get("admin_notify_messages")
    mapping = dict(existing) if isinstance(existing, dict) else {}
    mapping.update(updates)
    payload["admin_notify_messages"] = mapping
    request_id = str(entry.get("id") or "")
    if request_id:
        update_request_payload(request_id, {"admin_notify_messages": mapping})


async def refresh_admin_notify_messages(bot, entry: dict) -> None:
    payload = entry.get("payload", {}) if isinstance(entry.get("payload"), dict) else {}
    mapping = payload.get("admin_notify_messages")
    if not isinstance(mapping, dict) or not mapping:
        return

    request_id = str(entry.get("id") or "")
    if not request_id:
        return

    user_id = int(payload.get("user_id") or 0)
    text = forum_text_with_votes(entry)
    request_type = str(entry.get("type") or "new")
    media_count = _comment_media_count(entry)
    superadmins = set(get_admins_super())
    submit_label = t("admin_submit_delete", "ru") if request_type == "delete" else None
    submit_callback = f"adm:delete:{request_id}" if request_type == "delete" else None
    allow_vote = request_type != "delete"
    semaphore = asyncio.Semaphore(4)

    async def refresh_one(chat_id: int, message_id: int) -> None:
        reply_markup = admin_review_kb(
            request_id,
            user_id,
            submit_label=submit_label,
            submit_callback=submit_callback,
            allow_publish=request_type == "delete" and chat_id in superadmins,
            allow_vote=allow_vote,
            media_count=media_count,
        )
        async with semaphore:
            try:
                await bot.edit_message_text(
                    text,
                    chat_id=chat_id,
                    message_id=message_id,
                    parse_mode=ParseMode.HTML,
                    reply_markup=reply_markup,
                    disable_web_page_preview=True,
                )
            except Exception:
                try:
                    await bot.edit_message_reply_markup(
                        chat_id=chat_id,
                        message_id=message_id,
                        reply_markup=reply_markup,
                    )
                except Exception:
                    pass

    tasks = []
    for chat_id_str, info in mapping.items():
        if not isinstance(info, dict):
            continue
        try:
            chat_id = int(info.get("chat_id") or chat_id_str)
            message_id = int(info.get("message_id") or 0)
        except Exception:
            continue
        if not message_id:
            continue
        tasks.append(refresh_one(chat_id, message_id))
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


async def finalize_admin_notify_messages(
    bot,
    entry: dict,
    decision_text: str,
    actor_label: str,
) -> None:
    if not isinstance(entry, dict):
        return
    request_id = str(entry.get("id") or "")
    if not request_id:
        return
    payload = entry.get("payload") if isinstance(entry.get("payload"), dict) else {}
    mapping = payload.get("admin_notify_messages")
    if not isinstance(mapping, dict) or not mapping:
        return

    final_text = f"{decision_text} {actor_label}"
    cfg = get_config()
    moderation = cfg.get("moderation", {}) if isinstance(cfg, dict) else {}
    delete_on_decision = bool(
        moderation.get("delete_review_notifications_on_decision")
        if isinstance(moderation, dict)
        else False
    )

    mapping = deepcopy(mapping)
    semaphore = asyncio.Semaphore(4)

    async def finalize(chat_id_str, info):
        try:
            fallback_chat_id = int(chat_id_str)
        except Exception:
            return
        if not isinstance(info, dict):
            return
        try:
            chat_id = int(info.get("chat_id") or fallback_chat_id)
        except (TypeError, ValueError):
            return
        kind = info.get("kind")
        msg_id = info.get("message_id")
        if not msg_id:
            return
        if delete_on_decision and not message_is_too_old(info.get("sent_at") or entry.get("submitted_at")):
            for key in ("file_message_id", "message_id"):
                try:
                    message_id = int(info.get(key) or 0)
                except Exception:
                    message_id = 0
                if not message_id:
                    continue
                try:
                    await blank_and_delete(bot, chat_id, message_id, is_media=key == "file_message_id" or kind == "document")
                except Exception:
                    pass
            return
        try:
            if kind == "document":
                await bot.edit_message_caption(
                    chat_id=chat_id,
                    message_id=int(msg_id),
                    caption=final_text,
                    parse_mode=ParseMode.HTML,
                    reply_markup=None,
                )
            else:
                await bot.edit_message_text(
                    final_text,
                    chat_id=chat_id,
                    message_id=int(msg_id),
                    parse_mode=ParseMode.HTML,
                    reply_markup=None,
                    disable_web_page_preview=True,
                )
        except Exception:
            pass

    async def limited(chat_id_str, info):
        async with semaphore:
            await finalize(chat_id_str, info)

    await asyncio.gather(*(limited(key, value) for key, value in mapping.items()))

    current = get_request_by_id(request_id)
    if current and (current.get("payload") or {}).get("admin_notify_messages") == mapping:
        update_request_payload(request_id, {"admin_notify_messages": {}})


async def notify_superadmins_if_threshold(bot, entry: dict) -> None:
    payload = entry.get("payload", {}) if isinstance(entry.get("payload"), dict) else {}
    if payload.get("moderation_threshold_notified_at"):
        return
    _, _, total = vote_counts(entry)
    threshold = moderation_config()["threshold"]
    if total < threshold:
        return

    request_id = str(entry.get("id") or "")
    if not request_id:
        return
    is_appeal = entry.get("type") == "unban_appeal"
    if is_appeal:
        base = str(payload.get("moderation_forum_text") or "").strip() or html.escape(request_title(entry))
        text = (
            f"{t('appeal_threshold_title', 'ru')}\n\n"
            f"{base}\n\n"
            f"{vote_summary(entry)}"
        )
    else:
        title = html.escape(request_title(entry))
        text = (
            f"{t('moderation_threshold_title', 'ru')}\n\n"
            f"<b>ID:</b> <code>{html.escape(request_id)}</code>\n"
            f"<b>Заявка:</b> {title}\n\n"
            f"{vote_summary(entry)}"
        )

    targets = [
        int(admin_id)
        for admin_id in get_admins_super()
        if admin_notification_enabled(int(admin_id), "threshold")
        and not _notification_unreachable(bot, admin_id)
    ]
    if not targets:
        return
    semaphore = asyncio.Semaphore(4)
    request_type = entry.get("type")
    media_count = _comment_media_count(entry)

    async def send_one(admin_id: int) -> int:
        async with semaphore:
            try:
                lang = get_lang(admin_id)
                reply_markup = (
                    admin_appeal_decision_kb(request_id, lang=lang)
                    if is_appeal
                    else admin_review_kb(
                        request_id,
                        0,
                        submit_label=t("admin_submit_delete", lang) if request_type == "delete" else None,
                        submit_callback=f"adm:delete:{request_id}" if request_type == "delete" else None,
                        lang=lang,
                        allow_vote=request_type != "delete",
                        media_count=media_count,
                    )
                )
                await bot.send_message(
                    admin_id,
                    text,
                    parse_mode=ParseMode.HTML,
                    disable_web_page_preview=not is_appeal,
                    link_preview_options=link_preview_options("appeal", lang=lang) if is_appeal else None,
                    reply_markup=reply_markup,
                )
                return 1
            except Exception as exc:
                _notification_unreachable(bot, admin_id, exc)
                return 0

    results = await asyncio.gather(*(send_one(admin_id) for admin_id in targets), return_exceptions=True)
    if sum(item for item in results if isinstance(item, int)):
        update_request_payload(
            request_id,
            {"moderation_threshold_notified_at": datetime.now(timezone.utc).isoformat()},
        )
