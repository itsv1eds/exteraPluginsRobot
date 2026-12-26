import asyncio
import logging

from core import memory

memory.tune()

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode

from bot.telemetry import TelegramRequestTimingMiddleware
from bot.services.archive import ArchiveApiMiddleware, start_archive, stop_archive

from bot.cache import get_config, preload_cache
from bot.routers import admin_flow, author_flow, catalog_flow, dialog_flow, inline_flow, user_flow, joinly_flow, moderation_flow, poster_flow
from bot.wrapped import router as wrapped_router
from bot.middlewares import (
    RequestCallbackMiddleware,
    CallbackAckWatchdogMiddleware,
    CommandStateResetMiddleware,
    UserActionLoggingMiddleware,
    UserIdentityMiddleware,
    on_transient_error,
    start_log_worker,
    stop_log_worker,
)


class PollingFilter(logging.Filter):
    def filter(self, record):
        msg = record.getMessage()
        return "getUpdates" not in msg and "Updates handled" not in msg


def _resolve_level(level_name: str | None, default: int) -> int:
    if not level_name:
        return default
    value = str(level_name).upper()
    parsed = getattr(logging, value, None)
    return parsed if isinstance(parsed, int) else default


def _configure_external_loggers() -> None:
    config = get_config()
    logging_cfg = config.get("logging", {}) if isinstance(config, dict) else {}
    levels = logging_cfg.get("levels", {}) if isinstance(logging_cfg, dict) else {}

    aiogram_event_level = _resolve_level(levels.get("aiogram.event"), logging.WARNING)
    telethon_uploads_level = _resolve_level(levels.get("telethon.client.uploads"), logging.WARNING)

    logging.getLogger("aiogram.event").setLevel(aiogram_event_level)
    logging.getLogger("telethon.client.uploads").setLevel(telethon_uploads_level)


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s"
)
logger = logging.getLogger(__name__)

logging.getLogger("aiogram.event").addFilter(PollingFilter())
logging.getLogger("aiogram.dispatcher").addFilter(PollingFilter())
logging.getLogger("httpx").addFilter(PollingFilter())
_configure_external_loggers()


async def start_userbot() -> None:
    from userbot.client import get_userbot
    try:
        userbot = await get_userbot()
        if userbot:
            logger.info("Userbot started in background")
    except Exception:
        logger.exception("Failed to initialize userbot in background")


async def on_startup(bot: Bot) -> None:
    from core.storage import verify_integrity, StorageCorruptError
    try:
        verify_integrity()
    except StorageCorruptError as exc:
        logger.critical("DATABASE CORRUPT — refusing to start. %s", exc)
        raise

    await preload_cache()

    from core.storage import preload_storage
    await preload_storage()

    from bot.services.reason_templates import upgrade_reason_templates
    from core.storage import load_config, save_config, flush_all
    from bot.cache import invalidate
    config = load_config()
    if upgrade_reason_templates(config):
        save_config(config)
        await flush_all()
        invalidate("config")

    from bot.services.moderation_stats import sync_moderation_history
    await asyncio.to_thread(sync_moderation_history)

    from bot.services.publish import seed_updated_plugins
    seed_updated_plugins()
    
    from core.user_store import init_user_store
    await init_user_store()
    await start_archive(bot)

    from core.request_store import (
        start_draft_cleanup_worker,
        start_draft_reminder_worker,
        start_rework_expiry_worker,
        start_scheduled_publish_worker,
    )
    start_draft_cleanup_worker()
    start_draft_reminder_worker(bot)
    start_rework_expiry_worker(bot)
    start_scheduled_publish_worker(bot)

    admin_flow.start_scheduled_posts_cleanup_worker()

    from bot.services.poster import start_poster_worker
    start_poster_worker(bot)

    from bot.services.example_media import start_example_media_worker
    start_example_media_worker(bot)

    from bot.services.forum_retry import start_forum_retry_worker
    start_forum_retry_worker(bot)

    moderation_flow.start_vote_prompt_worker(bot)

    from bot.services.backup import start_backup_worker
    start_backup_worker(bot)

    await joinly_flow.schedule_pending_post_guard_unlocks(bot)
    
    await start_log_worker()
    
    import gc
    gc.collect()
    await asyncio.to_thread(memory.trim)
    logger.info("Bot initialized")


async def on_shutdown(bot: Bot) -> None:
    from core.request_store import (
        stop_draft_cleanup_worker,
        stop_draft_reminder_worker,
        stop_rework_expiry_worker,
        stop_scheduled_publish_worker,
    )
    await stop_draft_cleanup_worker()
    await stop_draft_reminder_worker()
    await stop_rework_expiry_worker()
    await stop_scheduled_publish_worker()

    await admin_flow.stop_scheduled_posts_cleanup_worker()

    from bot.services.poster import stop_poster_worker
    await stop_poster_worker()

    from bot.services.example_media import stop_example_media_worker
    await stop_example_media_worker()

    from bot.services.forum_retry import stop_forum_retry_worker
    await stop_forum_retry_worker()

    await moderation_flow.stop_vote_prompt_worker()

    from bot.services.backup import stop_backup_worker
    await stop_backup_worker()

    from core.user_store import flush_user_store
    await flush_user_store()
    
    from core.storage import flush_all
    await flush_all()
    
    await stop_log_worker()
    await stop_archive()
    
    from bot.services.bot_mtproto import stop_file_client
    await stop_file_client()

    from userbot.client import UserbotClient
    if UserbotClient._instance:
        await UserbotClient._instance.stop()
    
    logger.info("Bot shutdown complete")


async def main() -> None:
    token = get_config().get("bot_token", "")
    if not token:
        raise RuntimeError("BOT_TOKEN not set")

    from bot.helpers import spawn_background

    spawn_background(start_userbot())

    bot = Bot(
        token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    bot.session.middleware(TelegramRequestTimingMiddleware())
    bot.session.middleware(ArchiveApiMiddleware())
    
    from bot.fsm_storage import PersistentStorage
    from core.storage import DATA_DIR

    fsm_storage = PersistentStorage(DATA_DIR / "fsm.sqlite3")
    dp = Dispatcher(storage=fsm_storage)
    dp.shutdown.register(fsm_storage.close)
    
    dp.update.middleware(UserActionLoggingMiddleware(enabled=True))
    dp.callback_query.outer_middleware(CallbackAckWatchdogMiddleware())
    dp.callback_query.outer_middleware(UserIdentityMiddleware())
    dp.callback_query.outer_middleware(RequestCallbackMiddleware())
    dp.message.outer_middleware(UserIdentityMiddleware())
    dp.message.outer_middleware(CommandStateResetMiddleware())
    
    dp.include_router(inline_flow.router)
    dp.include_router(dialog_flow.router)
    dp.include_router(author_flow.router)
    dp.include_router(admin_flow.router)
    dp.include_router(moderation_flow.router)
    dp.include_router(poster_flow.router)
    dp.include_router(wrapped_router)
    dp.include_router(user_flow.router)
    dp.include_router(catalog_flow.router)
    dp.include_router(joinly_flow.router)

    dp.errors.register(on_transient_error)

    dp.startup.register(on_startup)
    dp.shutdown.register(on_shutdown)

    logger.info("Starting bot...")

    allowed_updates = sorted(set(dp.resolve_used_update_types()) | {"edited_message", "channel_post", "edited_channel_post", "chat_join_request"})
    logger.info("event=inline.formatting.ready chosen_inline_result=%s botfather=/setinlinefeedback:100%%",
                "chosen_inline_result" in allowed_updates)
    await dp.start_polling(bot, allowed_updates=allowed_updates, tasks_concurrency_limit=32)


if __name__ == "__main__":
    asyncio.run(main())
