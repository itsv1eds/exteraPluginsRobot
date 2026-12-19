import asyncio
import logging
import re
import time
from typing import Any, Awaitable, Callable, Optional

from aiogram import BaseMiddleware
from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError, TelegramRetryAfter, TelegramServerError
from aiogram.types import CallbackQuery, ErrorEvent, Message, Update

from bot.telemetry import CallbackTrace, callback_trace

logger = logging.getLogger(__name__)

_STALE_QUERY_MARKERS = (
    "query is too old",
    "query id is invalid",
    "response timeout expired",
)


def is_stale_query_error(exc: BaseException) -> bool:
    return isinstance(exc, TelegramBadRequest) and any(m in str(exc).lower() for m in _STALE_QUERY_MARKERS)


async def on_transient_error(event: ErrorEvent) -> bool:
    exc = event.exception
    update_id = getattr(event.update, "update_id", None)

    if is_stale_query_error(exc):
        logger.warning("event=callback.stale_query update_id=%s", update_id)
        return True

    if isinstance(exc, (TelegramNetworkError, TelegramServerError, TelegramRetryAfter)):
        text = str(exc)
        logger.warning(
            "event=telegram.transient_error update_id=%s type=%s error=%s",
            update_id,
            type(exc).__name__,
            text[:200],
        )
        return True

    return False

_log_queue: Optional[asyncio.Queue] = None
_log_task: Optional[asyncio.Task] = None


async def _log_worker() -> None:
    while True:
        try:
            log_entry = await _log_queue.get()
            if log_entry is None:
                break
            logger.info(log_entry)
        except asyncio.CancelledError:
            break
        except Exception:
            pass


async def start_log_worker() -> None:
    global _log_queue, _log_task
    _log_queue = asyncio.Queue(maxsize=1000)
    _log_task = asyncio.create_task(_log_worker())


async def stop_log_worker() -> None:
    if _log_queue:
        await _log_queue.put(None)
    if _log_task:
        try:
            await asyncio.wait_for(_log_task, timeout=2.0)
        except asyncio.TimeoutError:
            _log_task.cancel()


BOT_COMMANDS = {"start", "admin", "lang", "new", "settings", "unlockchat", "help", "cancel", "wrapped"}

_COMMAND_RE = re.compile(r"^/([A-Za-z0-9_]+)(?:@[A-Za-z0-9_]+)?(?:\s|$)")


def parse_command(text: str | None) -> Optional[str]:
    match = _COMMAND_RE.match((text or "").strip())
    if not match:
        return None
    name = match.group(1).lower()
    return name if name in BOT_COMMANDS else None


class CommandStateResetMiddleware(BaseMiddleware):

    async def __call__(
        self,
        handler: Callable[[Any, dict[str, Any]], Awaitable[Any]],
        event: Any,
        data: dict[str, Any],
    ) -> Any:
        if isinstance(event, Message):
            if event.chat.type == "private" and event.from_user and data.get("bot"):
                from bot.services.admin_notifications import clear_notification_failure

                clear_notification_failure(data["bot"], event.from_user.id)
            raw = event.text or event.caption
            command = parse_command(raw)
            joinly_input = False
            if event.from_user and event.chat.type in {"group", "supergroup"} and _COMMAND_RE.match((raw or "").strip()):
                from bot.routers.joinly_flow import _cancel_settings_input

                joinly_input = _cancel_settings_input(event.chat.id, event.from_user.id)
            state = data.get("state")
            in_input = False
            if state is not None:
                try:
                    in_input = await state.get_state() is not None
                except Exception:
                    in_input = False

            if command:
                if in_input:
                    try:
                        if event.from_user:
                            from bot.routers.moderation_flow import cancel_vote_input

                            await cancel_vote_input(event.bot, state, event.from_user.id)
                        await state.set_state(None)
                        data["raw_state"] = None
                        logger.info(
                            "event=command.state_reset command=%s user_id=%s",
                            command, event.from_user.id if event.from_user else None,
                        )
                    except Exception:
                        logger.exception("command state reset failed")
            elif (in_input or joinly_input) and _COMMAND_RE.match((raw or "").strip()):
                logger.info(
                    "event=command.ignored_in_input text=%s user_id=%s",
                    "command", event.from_user.id if event.from_user else None,
                )
                try:
                    from bot.context import get_lang
                    from bot.texts import t

                    await event.answer(
                        t("command_ignored_in_input", get_lang(event.from_user.id if event.from_user else None)),
                        disable_web_page_preview=True,
                    )
                except Exception:
                    pass
                return None
        return await handler(event, data)


class CallbackAckWatchdogMiddleware(BaseMiddleware):
    def __init__(self, delay: float = 0.2):
        self.delay = delay

    async def __call__(
        self,
        handler: Callable[[Any, dict[str, Any]], Awaitable[Any]],
        event: Any,
        data: dict[str, Any],
    ) -> Any:
        if not isinstance(event, CallbackQuery):
            return await handler(event, data)

        if event.message and event.data != "adm:broadcast:progress":
            from bot.services.broadcast import hide_progress_view

            hide_progress_view(event.message.chat.id, event.message.message_id)

        trace = CallbackTrace(event.id, event.message.chat.id if event.message else None,
                              ":".join((event.data or "").split(":")[:2]))
        trace_token = callback_trace.set(trace)

        async def _ack_later() -> None:
            try:
                await asyncio.sleep(self.delay)
                if not trace.acknowledged:
                    await event.answer()
            except Exception:
                pass

        watchdog = asyncio.create_task(_ack_later())
        started = time.perf_counter()
        try:
            return await handler(event, data)
        finally:
            watchdog.cancel()
            callback_trace.reset(trace_token)
            duration = time.perf_counter() - started
            if duration >= 0.75:
                logger.info(
                    "event=callback.slow action=%s duration_ms=%.0f api_calls=%s api_total_ms=%.0f first_ui_ms=%s",
                    trace.action, duration * 1000, trace.api_calls, trace.api_seconds * 1000,
                    round(trace.first_ui_ms) if trace.first_ui_ms is not None else "-",
                )


class UserIdentityMiddleware(BaseMiddleware):
    async def __call__(self, handler, event, data):
        if isinstance(event, (Message, CallbackQuery)) and event.from_user:
            from bot.cache import get_admins
            from bot.services.chat_info import observe_user_identity

            user = event.from_user
            if (isinstance(event, CallbackQuery) and event.message and event.message.chat.type == "private"
                    and event.message.chat.id == user.id and data.get("bot")):
                from bot.services.admin_notifications import clear_notification_failure

                clear_notification_failure(data["bot"], user.id)
            if not user.is_bot and user.id in get_admins() and not (isinstance(event, Message) and event.sender_chat):
                try:
                    observe_user_identity(user, data.get("bot"))
                except Exception:
                    logger.exception("event=admin.identity_update_failed user_id=%s", user.id)
        return await handler(event, data)


class UserActionLoggingMiddleware(BaseMiddleware):
    def __init__(self, enabled: bool = True):
        self.enabled = enabled
    
    async def __call__(
        self,
        handler: Callable[[Any, dict[str, Any]], Awaitable[Any]],
        event: Any,
        data: dict[str, Any],
    ) -> Any:
        if not self.enabled:
            return await handler(event, data)

        event_for_log = (event.message or event.callback_query) if isinstance(event, Update) else event
        log_entry = self._format_log(event_for_log, data)
        
        if log_entry and _log_queue:
            try:
                _log_queue.put_nowait(log_entry)
            except asyncio.QueueFull:
                pass

        from bot.services.archive import action_actor

        user = getattr(event_for_log, "from_user", None)
        actor = (user.id, f"@{user.username}" if user.username else user.full_name) if user else None
        token = action_actor.set(actor)
        try:
            return await handler(event, data)
        finally:
            action_actor.reset(token)
    
    def _format_log(self, event: Any, data: dict[str, Any]) -> Optional[str]:
        if isinstance(event, CallbackQuery):
            user = event.from_user
            username = f"@{user.username}" if user and user.username else ""
            chat_id = event.message.chat.id if event.message else "?"
            return f"CB uid={user.id if user else '?'} {username} chat={chat_id} data={event.data}"
        
        elif isinstance(event, Message):
            user = event.from_user
            username = f"@{user.username}" if user and user.username else ""
            content_type = event.content_type
            return f"MSG uid={user.id if user else '?'} {username} chat={event.chat.id} type={content_type}"
        
        return None


class RequestCallbackMiddleware(BaseMiddleware):

    async def __call__(self, handler, event, data):
        if isinstance(event, CallbackQuery) and event.data and event.data.startswith(("adm:", "usr:", "dlg:")):
            from core.request_store import get_request_by_callback_token

            parts = event.data.split(":")
            for index, part in enumerate(parts):
                if re.fullmatch(r"q[0-9a-f]{20}", part):
                    entry = get_request_by_callback_token(part)
                    if entry:
                        parts[index] = str(entry["id"])
            event = event.model_copy(update={"data": ":".join(parts)})
        return await handler(event, data)
