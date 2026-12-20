import asyncio
import logging
from typing import Optional

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InlineQuery,
    InlineQueryResultArticle,
    InlineQueryResultCachedPhoto,
    InputMediaPhoto,
    InputTextMessageContent,
    Message,
)

from bot.cache import get_admin_role, get_config
from bot.context import get_lang
from .service import (
    build_wrapped_data,
    render_wrapped_caption,
    render_wrapped_inline_text,
    render_wrapped_receipt_png,
    resolve_wrapped_target,
    snapshot_wrapped_sources,
)
from .texts import wt as t

logger = logging.getLogger(__name__)
router = Router()

_bot_username_cache: dict[int, str] = {}
_photo_file_id_cache: dict[tuple[str, str, str, bool], str] = {}


async def _ack_callback(callback: CallbackQuery) -> None:
    try:
        await callback.answer()
    except Exception:
        pass


async def _delete_message(message: Message) -> None:
    try:
        await message.delete()
    except Exception:
        pass


async def _get_bot_username(bot) -> str:
    cached = _bot_username_cache.get(int(bot.id))
    if cached:
        return cached
    try:
        me = await bot.get_me()
        if me and me.username:
            _bot_username_cache[int(bot.id)] = me.username
            return me.username
    except Exception:
        pass
    return "exteraPluginsRobot"


def _extract_command_arg(text: Optional[str]) -> str:
    parts = (text or "").strip().split(maxsplit=1)
    if len(parts) < 2:
        return ""
    return parts[1].strip().split()[0]


def _extract_inline_arg(query: Optional[str]) -> Optional[str]:
    q = (query or "").strip()
    low = q.lower()
    for prefix in ("-wrapped", "-итоги"):
        if low == prefix:
            return ""
        if low.startswith(prefix + " "):
            rest = q[len(prefix):].strip()
            if rest.lower() == "2026":
                return ""
            return rest.split()[0]
    return None


def _is_wrapped_query(inline_query: InlineQuery) -> bool:
    return _extract_inline_arg(inline_query.query) is not None


def _cache_key(target_id: int, username: Optional[str], mode: str, lang: str, include_mod: bool) -> tuple[str, str, str, bool]:
    if mode == "global":
        return ("0", "global", lang, False)
    ident = str(target_id) if target_id else f"@{str(username or '').lstrip('@').lower()}"
    return (ident, mode, lang, include_mod)


def _remember_photo_id(
    target_id: int,
    username: Optional[str],
    mode: str,
    lang: str,
    include_mod: bool,
    message: Optional[Message],
) -> Optional[str]:
    if not message or not getattr(message, "photo", None):
        return None
    file_id = message.photo[-1].file_id
    if len(_photo_file_id_cache) > 500:
        _photo_file_id_cache.clear()
    _photo_file_id_cache[_cache_key(target_id, username, mode, lang, include_mod)] = file_id
    return file_id


def _tech_upload_chat_id() -> Optional[int]:
    cfg = get_config()
    archive_cfg = cfg.get("archive") if isinstance(cfg, dict) else None
    if isinstance(archive_cfg, dict):
        for key in ("technical_channel_id", "channel_id"):
            val = archive_cfg.get(key)
            if val:
                try:
                    cid = int(val)
                    if cid != 0:
                        return cid
                except (TypeError, ValueError):
                    pass
    return None


async def _ensure_photo_file_id(
    bot,
    target_id: int,
    username: Optional[str],
    mode: str,
    lang: str,
    include_mod: bool,
    png_bytes: Optional[bytes],
) -> Optional[str]:
    key = _cache_key(target_id, username, mode, lang, include_mod)
    cached = _photo_file_id_cache.get(key)
    if cached:
        return cached
    if not png_bytes:
        return None
    chat_id = _tech_upload_chat_id()
    if not chat_id:
        return None
    try:
        photo = BufferedInputFile(png_bytes, filename=f"wrapped_2026_{mode}.png")
        sent = await bot.send_photo(chat_id=chat_id, photo=photo, disable_notification=True)
        file_id = _remember_photo_id(target_id, username, mode, lang, include_mod, sent)
        await _delete_message(sent)
        return file_id
    except Exception:
        logger.debug("Unable to upload wrapped photo to technical channel", exc_info=True)
        return None


async def _get_or_upload_photo_file_id(
    bot,
    target_id: int,
    username: Optional[str],
    mode: str,
    lang: str,
    include_mod: bool,
    data: dict,
) -> Optional[str]:
    key = _cache_key(target_id, username, mode, lang, include_mod)
    cached = _photo_file_id_cache.get(key)
    if cached:
        return cached
    if not _tech_upload_chat_id():
        return None
    png_bytes = await asyncio.to_thread(render_wrapped_receipt_png, data, mode)
    return await _ensure_photo_file_id(
        bot,
        target_id,
        username,
        mode,
        lang,
        include_mod,
        png_bytes,
    )


def _wrapped_keyboard(lang: str, mode: str, target_token: str, viewer_id: int, target_id: int) -> InlineKeyboardMarkup:
    switch_mode = "global" if mode == "personal" else "personal"
    switch_text = t("wrapped_btn_global" if mode == "personal" else "wrapped_btn_personal", lang)
    share_query = "wrapped" if (target_id == viewer_id and not target_token.startswith("@")) else f"wrapped {target_token}"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=switch_text, callback_data=f"wrapped:{switch_mode}:{target_token}")],
            [
                InlineKeyboardButton(
                    text=t("wrapped_btn_share", lang),
                    switch_inline_query=share_query,
                ),
                InlineKeyboardButton(text=t("wrapped_btn_menu", lang), callback_data="home"),
            ],
        ]
    )


def _can_see_mod_block(viewer_id: int, target_id: int) -> bool:
    return (target_id != 0 and int(viewer_id) == int(target_id)) or bool(get_admin_role(viewer_id))


async def _build_receipt_payload(
    viewer_id: int,
    viewer_username: Optional[str],
    raw_arg: str,
    lang: str,
    mode: str,
):
    snapshot = snapshot_wrapped_sources()
    target_id, target_username = await asyncio.to_thread(
        resolve_wrapped_target,
        raw_arg,
        viewer_id,
        viewer_username,
        snapshot,
    )
    include_mod = _can_see_mod_block(viewer_id, target_id)
    key = _cache_key(
        0 if mode == "global" else target_id,
        "" if mode == "global" else target_username,
        mode,
        lang,
        False if mode == "global" else include_mod,
    )
    cached_file_id = _photo_file_id_cache.get(key)
    data = await asyncio.to_thread(
        build_wrapped_data,
        target_id,
        target_username,
        lang,
        include_mod,
        snapshot,
    )
    png_bytes = None if cached_file_id else await asyncio.to_thread(render_wrapped_receipt_png, data, mode)
    caption = render_wrapped_caption(data, mode)
    target_token = str(target_id) if target_id else f"@{str(target_username or '').lstrip('@')}"
    kb = _wrapped_keyboard(lang, mode, target_token, viewer_id, target_id)
    return data, cached_file_id, png_bytes, caption, kb, target_id, target_username, include_mod


@router.message(Command("wrapped"), F.chat.type == "private")
@router.message(CommandStart(magic=F.args == "wrapped"), F.chat.type == "private")
async def cmd_wrapped(message: Message) -> None:
    if not message.from_user:
        return
    lang = get_lang(message.from_user.id)
    raw_arg = ""
    if (message.text or "").strip().lower().startswith("/wrapped"):
        raw_arg = _extract_command_arg(message.text)
    data, cached_file_id, png_bytes, caption, kb, target_id, target_username, include_mod = await _build_receipt_payload(
        message.from_user.id,
        message.from_user.username,
        raw_arg,
        lang,
        "personal",
    )
    if cached_file_id:
        try:
            await message.answer_photo(photo=cached_file_id, caption=caption, reply_markup=kb)
            return
        except Exception:
            _photo_file_id_cache.pop(_cache_key(target_id, target_username, "personal", lang, include_mod), None)
            png_bytes = await asyncio.to_thread(render_wrapped_receipt_png, data, "personal")
    if png_bytes:
        photo = BufferedInputFile(png_bytes, filename="wrapped_2026.png")
        sent = await message.answer_photo(photo=photo, caption=caption, reply_markup=kb)
        _remember_photo_id(target_id, target_username, "personal", lang, include_mod, sent)
    else:
        await message.answer(caption, reply_markup=kb)


@router.callback_query(F.data.startswith("wrapped:"))
async def cb_wrapped(callback: CallbackQuery) -> None:
    if not callback.from_user or not callback.message:
        await _ack_callback(callback)
        return
    await _ack_callback(callback)
    parts = (callback.data or "").split(":", 2)
    action = parts[1] if len(parts) > 1 else "personal"
    raw_arg = parts[2] if len(parts) > 2 else ""
    mode = "global" if action == "global" else "personal"
    lang = get_lang(callback.from_user.id)
    data, cached_file_id, png_bytes, caption, kb, target_id, target_username, include_mod = await _build_receipt_payload(
        callback.from_user.id,
        callback.from_user.username,
        raw_arg,
        lang,
        mode,
    )
    media_input = cached_file_id or (BufferedInputFile(png_bytes, filename=f"wrapped_2026_{mode}.png") if png_bytes else None)
    if media_input is not None:
        try:
            edited = await callback.message.edit_media(
                media=InputMediaPhoto(media=media_input, caption=caption),
                reply_markup=kb,
            )
            if not cached_file_id:
                _remember_photo_id(target_id, target_username, mode, lang, include_mod, edited)
            return
        except Exception:
            logger.debug("Falling back to sending new wrapped photo", exc_info=True)
        await _delete_message(callback.message)
        try:
            sent = await callback.message.answer_photo(photo=media_input, caption=caption, reply_markup=kb)
            if not cached_file_id:
                _remember_photo_id(target_id, target_username, mode, lang, include_mod, sent)
            return
        except Exception:
            if not cached_file_id:
                raise
            _photo_file_id_cache.pop(_cache_key(target_id, target_username, mode, lang, include_mod), None)
            png_bytes = await asyncio.to_thread(render_wrapped_receipt_png, data, mode)
            if png_bytes:
                photo = BufferedInputFile(png_bytes, filename=f"wrapped_2026_{mode}.png")
                sent = await callback.message.answer_photo(photo=photo, caption=caption, reply_markup=kb)
                _remember_photo_id(target_id, target_username, mode, lang, include_mod, sent)
                return
    try:
        await callback.message.edit_text(caption, reply_markup=kb)
    except Exception:
        await callback.message.answer(caption, reply_markup=kb)


@router.inline_query(_is_wrapped_query)
async def on_wrapped_inline(inline_query: InlineQuery) -> None:
    user = inline_query.from_user
    lang = get_lang(user.id)
    raw_arg = _extract_inline_arg(inline_query.query) or ""
    snapshot = snapshot_wrapped_sources()
    target_id, target_username = await asyncio.to_thread(
        resolve_wrapped_target,
        raw_arg,
        user.id,
        user.username,
        snapshot,
    )
    include_mod = _can_see_mod_block(user.id, target_id)
    data = await asyncio.to_thread(
        build_wrapped_data,
        target_id,
        target_username,
        lang,
        include_mod,
        snapshot,
    )
    bot_username = await _get_bot_username(inline_query.bot)
    cta_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=t("wrapped_inline_cta", lang),
                    url=f"https://t.me/{bot_username}?start=wrapped",
                )
            ]
        ]
    )

    personal_task = _get_or_upload_photo_file_id(
        inline_query.bot,
        target_id,
        target_username,
        "personal",
        lang,
        include_mod,
        data,
    )
    if raw_arg:
        personal_file_id = await personal_task
        global_file_id = None
        global_caption = ""
    else:
        global_task = _get_or_upload_photo_file_id(
            inline_query.bot,
            0,
            "",
            "global",
            lang,
            False,
            data,
        )
        personal_file_id, global_file_id = await asyncio.gather(personal_task, global_task)
        global_caption = render_wrapped_caption(data, mode="global")
    personal_caption = render_wrapped_caption(data, mode="personal")

    uid_tag = f"{target_id}_{str(target_username or '').lstrip('@')}"
    results = []

    if personal_file_id:
        results.append(
            InlineQueryResultCachedPhoto(
                id=f"wrapped:p:{uid_tag}",
                photo_file_id=personal_file_id,
                title=f"{t('wrapped_inline_personal_title', lang)} ({data['username']})",
                description=data["archetype_label"],
                caption=personal_caption,
                reply_markup=cta_kb,
            )
        )
    else:
        results.append(
            InlineQueryResultArticle(
                id=f"wrapped:p:{uid_tag}",
                title=f"{t('wrapped_inline_personal_title', lang)} ({data['username']})",
                description=data["archetype_label"],
                input_message_content=InputTextMessageContent(
                    message_text=render_wrapped_inline_text(data, mode="personal")
                ),
                reply_markup=cta_kb,
            )
        )

    if not raw_arg:
        if global_file_id:
            results.append(
                InlineQueryResultCachedPhoto(
                    id=f"wrapped:g:{user.id}",
                    photo_file_id=global_file_id,
                    title=t("wrapped_inline_global_title", lang),
                    description=f"{data['global']['total_plugins']} plugins · {data['global']['bot_users']} users",
                    caption=global_caption,
                    reply_markup=cta_kb,
                )
            )
        else:
            results.append(
                InlineQueryResultArticle(
                    id=f"wrapped:g:{user.id}",
                    title=t("wrapped_inline_global_title", lang),
                    description=f"{data['global']['total_plugins']} plugins · {data['global']['bot_users']} users",
                    input_message_content=InputTextMessageContent(
                        message_text=render_wrapped_inline_text(data, mode="global")
                    ),
                    reply_markup=cta_kb,
                )
            )

    await inline_query.answer(results, cache_time=10, is_personal=True)
