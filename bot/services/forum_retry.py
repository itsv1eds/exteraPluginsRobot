from __future__ import annotations

import asyncio
import logging
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from typing import Any

from aiogram.exceptions import TelegramRetryAfter

from bot.services.moderation import delete_forum_request_message, send_request_to_forum
from bot.services.request_context import forum_request_text_and_file
from core.request_store import (
    acquire_request_lock,
    get_all_requests,
    get_request_by_id,
    release_request_lock,
    update_request_payload,
)

logger = logging.getLogger(__name__)

_worker_task: asyncio.Task | None = None
_interval = 300
MIN_AGE = timedelta(minutes=2)
MAX_ATTEMPTS = 12
SEND_DELAY = 1.0
PASS_LIMIT = 10
_ACTIVE_STATUSES = ("pending", "error")


def _moment(entry: dict[str, Any]) -> datetime | None:
    raw = entry.get("updated_at") or entry.get("submitted_at")
    try:
        parsed = datetime.fromisoformat(str(raw))
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def needs_delivery(entry: dict[str, Any], now: datetime | None = None) -> bool:
    payload = entry.get("payload") if isinstance(entry.get("payload"), dict) else {}
    if entry.get("history_only") or entry.get("status") not in _ACTIVE_STATUSES:
        return False
    if isinstance(payload.get("moderation_forum_message"), dict) and not payload.get("forum_resend_pending"):
        return False
    if int(payload.get("forum_retry_count") or 0) >= MAX_ATTEMPTS:
        return False
    moment = _moment(entry)
    return bool(moment and (now or datetime.now(timezone.utc)) - moment >= MIN_AGE)


async def _deliver(bot, request_id: str) -> bool:
    entry = get_request_by_id(request_id)
    if not entry or not needs_delivery(entry):
        return True
    payload = entry.get("payload") or {}
    attempt = int(payload.get("forum_retry_count") or 0) + 1
    previous = deepcopy(entry) if payload.get("forum_resend_pending") else None
    try:
        text, file_path = forum_request_text_and_file(entry)
        await send_request_to_forum(bot, entry, text, file_path)
    except TelegramRetryAfter as exc:
        await asyncio.sleep(max(1, int(getattr(exc, "retry_after", 1) or 1)))
        return False
    except Exception:
        logger.warning("event=forum_retry.failed request_id=%s attempt=%s", request_id, attempt, exc_info=True)
        update_request_payload(request_id, {"forum_retry_count": attempt})
        if attempt >= MAX_ATTEMPTS:
            logger.error("event=forum_retry.gave_up request_id=%s", request_id)
        return True
    if attempt > 1:
        update_request_payload(request_id, {"forum_retry_count": 0})
    logger.info("event=forum_retry.sent request_id=%s attempt=%s", request_id, attempt)
    if previous:
        try:
            await delete_forum_request_message(bot, previous)
        except Exception:
            logger.warning("event=forum_retry.cleanup_failed request_id=%s", request_id, exc_info=True)
    return True


async def process_forum_retries(bot) -> int:
    now = datetime.now(timezone.utc)
    ids = [
        str(entry.get("id") or "")
        for entry in get_all_requests()
        if needs_delivery(entry, now)
    ][:PASS_LIMIT]
    handled = 0
    for request_id in ids:
        if not request_id or not acquire_request_lock(request_id):
            continue
        try:
            if not await _deliver(bot, request_id):
                break
            handled += 1
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("event=forum_retry.error request_id=%s", request_id)
        finally:
            release_request_lock(request_id)
        await asyncio.sleep(SEND_DELAY)
    return handled


async def _worker(bot) -> None:
    while True:
        try:
            await process_forum_retries(bot)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("event=forum_retry.worker_failed")
        await asyncio.sleep(_interval)


def start_forum_retry_worker(bot) -> None:
    global _worker_task
    if _worker_task and not _worker_task.done():
        return
    _worker_task = asyncio.create_task(_worker(bot))


async def stop_forum_retry_worker() -> None:
    global _worker_task
    task = _worker_task
    _worker_task = None
    if not task:
        return
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
