
from __future__ import annotations

import asyncio
import html
import logging
import re
from datetime import datetime, timedelta, timezone

from aiogram import F, Router
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardMarkup,
    InlineQuery,
    InlineQueryResultArticle,
    InlineQueryResultCachedAudio,
    InlineQueryResultCachedDocument,
    InlineQueryResultCachedGif,
    InlineQueryResultCachedPhoto,
    InlineQueryResultCachedVideo,
    InputTextMessageContent,
    InputRichMessageContent,
    Message,
)

from bot.cache import get_admins, get_admins_super
from bot.context import get_lang
from bot import limits
from bot.formatting import plain_html, rich_html, telegram_html
from bot.helpers import ack, answer, blank_and_delete, track_screen
from bot.keyboards import _back, _btn, _cancel, pager_row
from bot.menu_owner import MenuOwnerMiddleware
from bot.states import PosterFlow
from bot.texts import t
from bot.services import poster
from bot.services.inline import answer_inline, fit_inline_html

logger = logging.getLogger(__name__)
router = Router(name="poster-flow")
router.callback_query.middleware(MenuOwnerMiddleware())

TZ_DISPLAY = timezone(timedelta(hours=5))
_MEDIA_GROUP_SETTLE_SECONDS = 0.8
_SENT_POSTS_PER_PAGE = 8
_media_group_buffers: dict[tuple[int, int, str], dict] = {}


def _user_tz(user_id) -> timezone:
    try:
        from core.user_store import get_user

        raw = (get_user(int(user_id)) or {}).get("utc_offset")
        if raw is None:
            return TZ_DISPLAY
        return timezone(timedelta(hours=float(raw)))
    except Exception:
        return TZ_DISPLAY


def _tz_of(target) -> timezone:
    user = getattr(target, "from_user", None)
    return _user_tz(getattr(user, "id", 0))


def _tz_label(tz: timezone) -> str:
    hours = tz.utcoffset(None).total_seconds() / 3600
    return f"UTC{hours:+g}"


def _channel_label(chat_id) -> str:
    try:
        ch = poster.get_channel(int(chat_id)) or {}
    except Exception:
        ch = {}
    title = str(ch.get("title") or "").strip()
    username = str(ch.get("username") or "").strip().lstrip("@")
    if username:
        return f"{title} (@{username})" if title else f"@{username}"
    return title or str(chat_id)


def _lang(target) -> str:
    user = getattr(target, "from_user", None)
    return get_lang(getattr(user, "id", None))


def _chat_id(target) -> int:
    msg = getattr(target, "message", None)
    if msg is not None:
        return msg.chat.id
    return target.chat.id


async def _delete_msg(bot, chat_id: int, msg_id) -> None:
    if msg_id:
        await blank_and_delete(bot, chat_id, int(msg_id))


def _preview_message_ids(data: dict) -> list[int]:
    raw = data.get("preview_post_msg_ids")
    values = raw if isinstance(raw, list) else []
    if not values and data.get("preview_post_msg_id"):
        values = [data.get("preview_post_msg_id")]
    result: list[int] = []
    for value in values:
        try:
            message_id = int(value)
        except (TypeError, ValueError):
            continue
        if message_id and message_id not in result:
            result.append(message_id)
    return result


async def _delete_msgs(bot, chat_id: int, message_ids: list[int]) -> None:
    for message_id in message_ids:
        await _delete_msg(bot, chat_id, message_id)


def _fmt_local(run_at_iso: str, tz: timezone | None = None) -> str:
    from datetime import datetime as _dt
    try:
        dt = _dt.fromisoformat(str(run_at_iso))
    except ValueError:
        return str(run_at_iso)[:16]
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    tz = tz or TZ_DISPLAY
    return f"{dt.astimezone(tz).strftime('%d.%m.%Y %H:%M')} {_tz_label(tz)}"


def _home_kb(channels: list, lang: str, admin_mode: bool = False, tz_label: str | None = None) -> InlineKeyboardMarkup:
    rows = []
    for ch in channels:
        title = str(ch.get("title") or ch.get("chat_id"))
        rows.append([_btn(f"{title}", callback_data=f"pstr:ch:{ch.get('chat_id')}", icon="send")])
    rows.append([_btn(t("poster_btn_add_channel", lang), callback_data="pstr:ch:add", icon="add", style="success")])
    rows.append([
        _btn(t("poster_btn_my_posts", lang), callback_data="pstr:posts", icon="clock"),
        _btn(t("poster_btn_sent_posts", lang), callback_data="pstr:sent", icon="file"),
    ])
    rows.append([_btn(t("poster_btn_tz", lang, value=tz_label or _tz_label(TZ_DISPLAY)), callback_data="pstr:tz", icon="clock")])
    back_cb = "adm:menu" if admin_mode else "profile"
    rows.append([_back(lang, back_cb)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _channel_kb(chat_id: int, lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [_btn(t("poster_btn_new_post", lang), callback_data=f"pstr:new:{chat_id}", icon="send", style="success")],
        [_btn(t("poster_btn_remove_channel", lang), callback_data=f"pstr:ch:{chat_id}:del", icon="delete", style="danger")],
        [_back(lang, "pstr:home")],
    ])


def _skip_kb(step: str, lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [_btn(t("btn_skip", lang), callback_data=f"pstr:skip:{step}", icon="forward")],
        [_cancel(lang, "pstr:home")],
    ])


def _cancel_only_kb(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [_cancel(lang, "pstr:home")],
    ])


def _time_kb(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            _btn(t("poster_time_1h", lang), callback_data="pstr:time:60"),
            _btn(t("poster_time_3h", lang), callback_data="pstr:time:180"),
            _btn(t("poster_time_24h", lang), callback_data="pstr:time:1440"),
        ],
        [_cancel(lang, "pstr:home")],
    ])


def _posts_kb(posts: list, lang: str, tz: timezone | None = None) -> InlineKeyboardMarkup:
    rows = []
    for p in posts:
        if p.get("status") != "scheduled":
            continue
        rows.append([_btn(
            f"{_fmt_local(p.get('run_at', ''), tz)} · {_channel_label(p.get('chat_id'))}",
            callback_data=f"pstr:post:{p.get('id')}", icon="clock",
        )])
    rows.append([_back(lang, "pstr:home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _sent_posts_kb(posts: list, lang: str, tz: timezone | None = None, page: int = 0) -> InlineKeyboardMarkup:
    sent = [p for p in posts if p.get("status") == "sent" and p.get("sent_message_id")]
    sent.sort(key=lambda p: str(p.get("run_at") or ""), reverse=True)
    total_pages = max((len(sent) + _SENT_POSTS_PER_PAGE - 1) // _SENT_POSTS_PER_PAGE, 1)
    page = min(max(int(page or 0), 0), total_pages - 1)
    chunk = sent[page * _SENT_POSTS_PER_PAGE : (page + 1) * _SENT_POSTS_PER_PAGE]
    rows = [
        [_btn(
            f"{_fmt_local(p.get('run_at', ''), tz)} · {_channel_label(p.get('chat_id'))}",
            callback_data=f"pstr:post:{p.get('id')}", icon="file",
        )]
        for p in chunk
    ]
    pager = pager_row(page, total_pages, "pstr:sent:p")
    if pager:
        rows.append(pager)
    rows.append([_back(lang, "pstr:home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _exit_screen(target, state: FSMContext, text: str, kb, image: str | None = None) -> None:
    data = await state.get_data()
    preview_ids = _preview_message_ids(data)
    had_preview = bool(preview_ids or data.get("preview_ctrl_msg_id"))
    await _delete_msgs(target.bot, _chat_id(target), preview_ids)
    await _delete_msg(target.bot, _chat_id(target), data.get("preview_ctrl_msg_id"))
    await state.update_data(
        preview_post_msg_id=None,
        preview_post_msg_ids=[],
        preview_ctrl_msg_id=None,
    )
    send_target = target.message if had_preview and isinstance(target, CallbackQuery) else target
    await answer(send_target, text, kb, image, lang=_lang(target))


async def render_home(target, state: FSMContext) -> None:
    lang = _lang(target)
    data = await state.get_data()
    admin_mode = bool(data.get("poster_admin_mode"))
    uid = target.from_user.id if target.from_user else 0
    channels = poster.list_channels(uid)
    text = t("poster_home" if channels else "poster_home_empty", lang)
    await state.set_state(None)
    await _exit_screen(target, state, text, _home_kb(channels, lang, admin_mode, _tz_label(_tz_of(target))), "poster")


@router.callback_query(F.data == "pstr:home")
async def on_home(cb: CallbackQuery, state: FSMContext) -> None:
    await render_home(cb, state)
    await ack(cb)


@router.callback_query(F.data == "pstr:start")
async def on_start_user(cb: CallbackQuery, state: FSMContext) -> None:
    await state.update_data(poster_admin_mode=False)
    await render_home(cb, state)
    await ack(cb)


@router.callback_query(F.data == "pstr:admin")
async def on_start_admin(cb: CallbackQuery, state: FSMContext) -> None:
    from bot.cache import get_admins

    if not (cb.from_user and cb.from_user.id in get_admins()):
        await ack(cb, t("admin_denied", _lang(cb)), show_alert=True)
        return
    await state.update_data(poster_admin_mode=True)
    await render_home(cb, state)
    await ack(cb)


@router.callback_query(F.data == "pstr:ch:add")
async def on_channel_add(cb: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(PosterFlow.entering_channel_ref)
    await answer(cb, t("poster_add_channel_prompt", _lang(cb)), _cancel_only_kb(_lang(cb)))
    await ack(cb)


def _admin_label(user) -> str:
    if getattr(user, "username", None):
        return f"@{user.username}"
    return (getattr(user, "full_name", None) or str(getattr(user, "id", "?")))


async def _verify_channel(bot, chat_ref, user_id: int):
    try:
        chat = await bot.get_chat(chat_ref)
    except Exception:
        return None, None, "poster_err_not_found"
    if getattr(chat, "type", None) != "channel":
        return None, None, "poster_err_not_channel"
    try:
        me = await bot.get_me()
        bot_member = await bot.get_chat_member(chat.id, me.id)
    except Exception:
        return None, None, "poster_err_bot_not_admin"
    if getattr(bot_member, "status", None) not in {"administrator", "creator"} or not getattr(bot_member, "can_post_messages", False):
        return None, None, "poster_err_bot_not_admin"
    try:
        chat_admins = await bot.get_chat_administrators(chat.id)
    except Exception:
        return None, None, "poster_err_bot_not_admin"

    admin_ids: list[int] = []
    admin_labels: list[str] = []
    requester_is_admin = False
    for member in chat_admins:
        member_user = getattr(member, "user", None)
        if not member_user or getattr(member_user, "is_bot", False):
            continue
        admin_ids.append(member_user.id)
        admin_labels.append(_admin_label(member_user))
        if member_user.id == user_id:
            requester_is_admin = True
    if not requester_is_admin:
        return None, None, "poster_err_user_not_admin"
    return chat, {"ids": admin_ids, "labels": admin_labels}, None


@router.message(PosterFlow.entering_channel_ref)
async def on_channel_ref(message: Message, state: FSMContext) -> None:
    lang = _lang(message)
    chat_ref = None
    if message.forward_from_chat is not None:
        chat_ref = message.forward_from_chat.id
    else:
        raw = (message.text or "").strip()
        if raw.lstrip("-").isdigit():
            chat_ref = int(raw)
        elif raw:
            chat_ref = raw if raw.startswith("@") else f"@{raw}"
    if chat_ref is None:
        await message.answer(t("poster_add_channel_prompt", lang), parse_mode=ParseMode.HTML)
        return

    chat, admins, err = await _verify_channel(message.bot, chat_ref, message.from_user.id)
    if err:
        await message.answer(t(err, lang), parse_mode=ParseMode.HTML)
        return
    poster.upsert_channel(
        chat.id, getattr(chat, "title", "") or str(chat.id),
        getattr(chat, "username", "") or "", message.from_user.id,
        admin_ids=admins["ids"], admin_labels=admins["labels"],
    )
    access = ", ".join(plain_html(x) for x in admins["labels"]) or "—"
    await message.answer(
        t("poster_channel_added", lang, title=plain_html(getattr(chat, "title", "") or chat.id))
        + "\n\n" + t("poster_channel_access", lang, admins=access),
        parse_mode=ParseMode.HTML,
    )
    await render_home(message, state)


@router.callback_query(F.data.regexp(r"^pstr:ch:-?\d+$"))
async def on_channel_detail(cb: CallbackQuery, state: FSMContext) -> None:
    chat_id = int(cb.data.split(":")[2])
    channel = poster.get_channel(chat_id)
    if not poster.can_manage(channel, cb.from_user.id):
        await cb.answer(t("poster_err_not_found", _lang(cb)), show_alert=True)
        return
    access = ", ".join(plain_html(x) for x in (channel.get("admin_labels") or [])) or "—"
    text = t("poster_channel_detail", _lang(cb),
             title=plain_html(channel.get("title")), username=plain_html(channel.get("username") or "—"))
    text += "\n\n" + t("poster_channel_access", _lang(cb), admins=access)
    await answer(cb, text, _channel_kb(chat_id, _lang(cb)))
    await ack(cb)


@router.callback_query(F.data.regexp(r"^pstr:ch:-?\d+:del$"))
async def on_channel_remove(cb: CallbackQuery, state: FSMContext) -> None:
    chat_id = int(cb.data.split(":")[2])
    poster.remove_channel(chat_id, cb.from_user.id)
    await render_home(cb, state)
    await cb.answer(t("poster_channel_removed", _lang(cb)), show_alert=True)


async def _can_post(target, chat_id) -> bool:
    channel = poster.get_channel(chat_id) if chat_id else None
    user_id = target.from_user.id
    if not poster.can_manage(channel, user_id):
        return False
    return bool(await poster.is_channel_admin(target.bot, chat_id, user_id))


@router.callback_query(F.data.regexp(r"^pstr:new:-?\d+$"))
async def on_new_post(cb: CallbackQuery, state: FSMContext) -> None:
    chat_id = int(cb.data.split(":")[2])
    if not await _can_post(cb, chat_id):
        await cb.answer(t("poster_err_user_not_admin", _lang(cb)), show_alert=True)
        return
    await state.set_state(PosterFlow.composing_text)
    await state.update_data(poster_chat_id=chat_id, poster_media=[], poster_buttons=[],
                            poster_html="", poster_delete_after=0, poster_delete_at_iso=None,
                            poster_repeat_days=0, editing_post_id=None, editing_post_status=None,
                            poster_rich=False)
    await answer(cb, t("poster_compose_text", _lang(cb)), _skip_kb("text", _lang(cb)))
    await ack(cb)


@router.callback_query(PosterFlow.previewing, F.data == "pstr:preview:upd")
async def on_preview_updated_plugins(cb: CallbackQuery, state: FSMContext) -> None:
    if cb.from_user.id not in get_admins():
        await cb.answer(t("admin_denied", _lang(cb)), show_alert=True)
        return
    block = poster.build_updated_plugins_text()
    if not block:
        await cb.answer(t("poster_updated_empty", _lang(cb)), show_alert=True)
        return
    data = await state.get_data()
    existing = (data.get("poster_html") or "").strip()
    title = poster.updated_block_title()
    if title and title in existing:
        await cb.answer(t("poster_updated_already", _lang(cb)), show_alert=True)
        return
    combined = f"{existing}\n\n{block}" if existing else block
    await state.update_data(poster_html=combined)
    await _render_preview(cb, state)
    await ack(cb)


async def _editing(state: FSMContext) -> bool:
    data = await state.get_data()
    return bool(data.get("from_preview"))


@router.callback_query(PosterFlow.composing_text, F.data == "pstr:skip:text")
async def on_skip_text(cb: CallbackQuery, state: FSMContext) -> None:
    if await _editing(state):
        await state.update_data(from_preview=False)
        await _render_preview(cb, state)
    else:
        await state.set_state(PosterFlow.composing_media)
        await answer(cb, t("poster_compose_media", _lang(cb)), _skip_kb("media", _lang(cb)))
    await ack(cb)


def _render_post_text(raw: str, rich: bool) -> str:
    return (rich_html(raw) if rich else telegram_html(raw)).strip()


@router.message(PosterFlow.composing_text)
async def on_compose_text(message: Message, state: FSMContext) -> None:
    raw = (message.html_text or message.text or "").strip()
    data = await state.get_data()
    html = _render_post_text(raw, bool(data.get("poster_rich")))
    if not html:
        await message.answer(t("need_text", _lang(message)))
        return
    await state.update_data(poster_html=html, poster_raw=raw)
    if await _editing(state):
        await state.update_data(from_preview=False)
        await _render_preview(message, state)
        return
    await state.set_state(PosterFlow.composing_media)
    await answer(message, t("poster_compose_media", _lang(message)), _skip_kb("media", _lang(message)))


@router.callback_query(PosterFlow.composing_media, F.data == "pstr:skip:media")
async def on_skip_media(cb: CallbackQuery, state: FSMContext) -> None:
    await _discard_pending_media_groups(cb)
    await state.update_data(poster_media=[])
    if await _editing(state):
        await state.update_data(from_preview=False)
        await _render_preview(cb, state)
        await cb.answer()
        return
    await state.set_state(PosterFlow.composing_buttons)
    await answer(cb, t("poster_compose_buttons", _lang(cb)), _skip_kb("buttons", _lang(cb)))
    await ack(cb)


def _extract_media(message: Message) -> dict | None:
    bot_id = getattr(message.bot, "id", None)
    if message.photo:
        return {
            "type": "photo",
            "file_id": message.photo[-1].file_id,
            "bot_id": int(bot_id) if bot_id else None,
        }
    for kind in ("video", "animation", "audio", "document"):
        item = getattr(message, kind, None)
        if item:
            return {
                "type": kind,
                "file_id": item.file_id,
                "name": getattr(item, "file_name", None) or "",
                "bot_id": int(bot_id) if bot_id else None,
            }
    return None


def _media_group_owner(target: Message | CallbackQuery) -> tuple[int, int]:
    message = target.message if isinstance(target, CallbackQuery) else target
    chat_id = int(message.chat.id) if message and message.chat else 0
    user_id = int(target.from_user.id) if target.from_user else 0
    return chat_id, user_id


async def _discard_pending_media_groups(target: Message | CallbackQuery) -> None:
    owner = _media_group_owner(target)
    for key in [key for key in _media_group_buffers if key[:2] == owner]:
        pending = _media_group_buffers.pop(key)
        task = pending.get("task")
        if task and not task.done():
            task.cancel()


async def _complete_media_selection(target: Message, state: FSMContext, media: list[dict]) -> None:
    if await state.get_state() != PosterFlow.composing_media.state:
        return
    await state.update_data(poster_media=media[: limits.ALBUM_ITEMS])
    if await _editing(state):
        await state.update_data(from_preview=False)
        await _render_preview(target, state)
        return
    await state.set_state(PosterFlow.composing_buttons)
    await answer(target, t("poster_compose_buttons", _lang(target)), _skip_kb("buttons", _lang(target)))


async def _queue_media_group(message: Message, state: FSMContext, media: dict) -> None:
    key = (*_media_group_owner(message), str(message.media_group_id))
    buffer = _media_group_buffers.setdefault(
        key,
        {"items": [], "target": message, "state": state, "task": None},
    )
    item_key = (str(media.get("type") or ""), str(media.get("file_id") or ""))
    existing = {
        (str(item.get("type") or ""), str(item.get("file_id") or ""))
        for item in buffer["items"]
        if isinstance(item, dict)
    }
    if item_key not in existing and len(buffer["items"]) < limits.ALBUM_ITEMS:
        buffer["items"].append(media)
    buffer["target"] = message
    buffer["state"] = state

    previous = buffer.get("task")
    if previous and not previous.done():
        previous.cancel()

    async def _settle() -> None:
        try:
            await asyncio.sleep(_MEDIA_GROUP_SETTLE_SECONDS)
        except asyncio.CancelledError:
            return
        current = _media_group_buffers.get(key)
        if not current or current.get("task") is not asyncio.current_task():
            return
        _media_group_buffers.pop(key, None)
        try:
            await _complete_media_selection(
                current["target"],
                current["state"],
                list(current["items"]),
            )
        except Exception:
            logger.exception("poster: media group finalize failed key=%s", key)

    buffer["task"] = asyncio.create_task(_settle())


@router.message(PosterFlow.composing_media)
async def on_compose_media(message: Message, state: FSMContext) -> None:
    media = _extract_media(message)
    if not media:
        await message.answer(t("poster_err_not_media", _lang(message)))
        return
    if message.media_group_id:
        await _queue_media_group(message, state, media)
        return
    await _complete_media_selection(message, state, [media])


MAX_BUTTONS_PER_ROW = 8
_BUTTON_STYLE_ORDER = [None, "primary", "success", "danger"]
_BUTTON_STYLE_ALIASES = {
    "red": "danger", "danger": "danger",
    "green": "success", "success": "success",
    "blue": "primary", "primary": "primary",
}
_BUTTON_ROW_SEP_RE = re.compile(r"&&|[ \t]+&[ \t]+")
_BUTTON_MOD_RE = re.compile(r"::([a-zA-Z0-9]+)\s*$")


def _utf16_to_py_offsets(text: str) -> list[int]:
    offsets = [0]
    for idx, ch in enumerate(text):
        if ord(ch) > 0xFFFF:
            offsets.append(idx)
        offsets.append(idx + 1)
    return offsets


def _extract_custom_emoji_spans(text: str, entities) -> list[tuple[int, int, str]]:
    if not text or not entities:
        return []
    offsets = _utf16_to_py_offsets(text)
    max_u16 = len(offsets) - 1
    spans: list[tuple[int, int, str]] = []
    for entity in entities:
        if getattr(entity, "type", None) != "custom_emoji":
            continue
        emoji_id = str(getattr(entity, "custom_emoji_id", "") or "").strip()
        if not emoji_id.isdigit():
            continue
        try:
            start_u16 = int(getattr(entity, "offset", -1))
            length_u16 = int(getattr(entity, "length", 0))
        except (TypeError, ValueError):
            continue
        end_u16 = start_u16 + length_u16
        if start_u16 < 0 or length_u16 <= 0 or end_u16 > max_u16:
            continue
        py_start = offsets[start_u16]
        py_end = offsets[end_u16]
        if py_end > py_start:
            spans.append((py_start, py_end, emoji_id))
    spans.sort(key=lambda item: item[0])
    return spans


def _strip_first_emoji(text: str, span_start: int, span_end: int, emoji_spans: list) -> tuple[str, str | None]:
    raw = text[span_start:span_end]
    for es, ee, eid in emoji_spans:
        if es >= span_start and ee <= span_end:
            cleaned = (raw[: es - span_start] + raw[ee - span_start :]).strip()
            if not cleaned:
                cleaned = raw.strip()
            return cleaned, eid
    return raw.strip(), None


def _split_button_modifiers(url: str) -> tuple[str, str | None, str | None]:
    clean_url = url.strip()
    style: str | None = None
    icon_id: str | None = None
    while True:
        match = _BUTTON_MOD_RE.search(clean_url)
        if not match:
            break
        token = match.group(1)
        lower = token.lower()
        if lower in _BUTTON_STYLE_ALIASES:
            if style is None:
                style = _BUTTON_STYLE_ALIASES[lower]
            clean_url = clean_url[: match.start()].strip()
        elif token.isdigit():
            if icon_id is None:
                icon_id = token
            clean_url = clean_url[: match.start()].strip()
        else:
            break
    return clean_url, style, icon_id


def _parse_buttons(text: str, entities=None) -> list:
    source = text or ""
    emoji_spans = _extract_custom_emoji_spans(source, entities)
    rows = []
    total = 0
    for line_match in re.finditer(r"[^\r\n]+", source):
        if total >= limits.INLINE_BUTTONS:
            break
        line_start = line_match.start()
        line_text = line_match.group(0)
        row = []
        segments = []
        pos = 0
        for sep_match in _BUTTON_ROW_SEP_RE.finditer(line_text):
            segments.append((line_start + pos, line_text[pos : sep_match.start()]))
            pos = sep_match.end()
        segments.append((line_start + pos, line_text[pos:]))
        for seg_start, seg_text in segments:
            if total >= limits.INLINE_BUTTONS:
                break
            if "|" in seg_text:
                sep_idx = seg_text.find("|")
                sep_len = 1
            elif " - " in seg_text:
                sep_idx = seg_text.find(" - ")
                sep_len = 3
            else:
                continue
            label_start = seg_start
            label_end = seg_start + sep_idx
            url_raw = seg_text[sep_idx + sep_len :]
            label, entity_icon = _strip_first_emoji(source, label_start, label_end, emoji_spans)
            url, style, suffix_icon = _split_button_modifiers(url_raw.strip())
            icon = suffix_icon or entity_icon
            if (
                label
                and url.startswith(("http://", "https://", "tg://"))
                and not any(ch.isspace() for ch in url)
            ):
                btn = {"text": label, "url": url}
                if style:
                    btn["style"] = style
                if icon:
                    btn["icon_custom_emoji_id"] = icon
                row.append(btn)
                total += 1
        for i in range(0, len(row), MAX_BUTTONS_PER_ROW):
            rows.append(row[i : i + MAX_BUTTONS_PER_ROW])
    return rows


def _parse_buttons_from_message(message: Message) -> list:
    return _parse_buttons(message.text or "", message.entities)


def _move_button(rows: list[list[dict]], r: int, c: int, action: str) -> tuple[list[list[dict]], int, int]:
    copied = [list(row) for row in rows]
    if not (0 <= r < len(copied)) or not (0 <= c < len(copied[r])):
        return copied, r, c
    if action == "l":
        if c > 0:
            copied[r][c], copied[r][c - 1] = copied[r][c - 1], copied[r][c]
            return copied, r, c - 1
    elif action == "r":
        if c < len(copied[r]) - 1:
            copied[r][c], copied[r][c + 1] = copied[r][c + 1], copied[r][c]
            return copied, r, c + 1
    elif action == "ju":
        if r > 0 and len(copied[r - 1]) < MAX_BUTTONS_PER_ROW:
            btn = copied[r].pop(c)
            copied[r - 1].append(btn)
            new_c = len(copied[r - 1]) - 1
            if not copied[r]:
                copied.pop(r)
            return copied, r - 1, new_c
    elif action == "jd":
        if r < len(copied) - 1 and len(copied[r + 1]) < MAX_BUTTONS_PER_ROW:
            btn = copied[r].pop(c)
            copied[r + 1].append(btn)
            new_c = len(copied[r + 1]) - 1
            if not copied[r]:
                copied.pop(r)
                new_r = r
            else:
                new_r = r + 1
            return copied, new_r, new_c
    elif action == "nu":
        if len(copied[r]) > 1:
            btn = copied[r].pop(c)
            copied.insert(r, [btn])
            return copied, r, 0
        if r > 0:
            copied[r], copied[r - 1] = copied[r - 1], copied[r]
            return copied, r - 1, 0
    elif action == "nd":
        if len(copied[r]) > 1:
            btn = copied[r].pop(c)
            copied.insert(r + 1, [btn])
            return copied, r + 1, 0
        if r < len(copied) - 1:
            copied[r], copied[r + 1] = copied[r + 1], copied[r]
            return copied, r + 1, 0
    return copied, r, c


def _button_style_label(style: str | None, lang: str) -> str:
    keys = {
        "primary": "poster_btn_style_blue",
        "success": "poster_btn_style_green",
        "danger": "poster_btn_style_red",
    }
    return t(keys.get(style, "poster_btn_style_default"), lang)


def _format_buttons_layout(rows: list, selected: tuple[int, int] | None = None) -> str:
    lines = []
    for r, row in enumerate(rows):
        parts = []
        for c, btn in enumerate(row):
            label = html.escape(str(btn.get("text") or ""))
            icon = str(btn.get("icon_custom_emoji_id") or "").strip()
            prefix = f'<tg-emoji emoji-id="{icon}">⭐</tg-emoji> ' if icon.isdigit() else ""
            chip = f"[{prefix}{label}]"
            if selected == (r, c):
                chip = f"<b>▸ {chip}</b>"
            parts.append(chip)
        lines.append(f"{r + 1}. " + "  ".join(parts))
    return "\n".join(lines)


def _buttons_manager_kb(rows: list, lang: str) -> InlineKeyboardMarkup:
    kb_rows = []
    shown = 0
    for r, row in enumerate(rows):
        if shown >= 80:
            break
        kb_row = []
        for c, btn in enumerate(row):
            if shown >= 80:
                break
            style = btn.get("style") if btn.get("style") in poster.VALID_BUTTON_STYLES else None
            raw_icon = str(btn.get("icon_custom_emoji_id") or "").strip()
            icon = raw_icon if raw_icon.isdigit() else None
            kb_row.append(_btn(
                str(btn.get("text") or ""),
                callback_data=f"pstr:btn:sel:{r}:{c}",
                style=style,
                icon=icon,
            ))
            shown += 1
        if kb_row:
            kb_rows.append(kb_row)
    kb_rows.append([
        _btn(t("poster_btn_add_button", lang), callback_data="pstr:btn:add", icon="add", style="success"),
        _btn(t("poster_btn_bulk_buttons", lang), callback_data="pstr:btn:bulk", icon="edit"),
    ])
    if rows:
        kb_rows.append([_btn(t("poster_btn_clear_buttons", lang), callback_data="pstr:btn:clear", icon="delete", style="danger")])
    kb_rows.append([_back(lang, "pstr:preview:back")])
    return InlineKeyboardMarkup(inline_keyboard=kb_rows)


def _button_editor_kb(rows: list, r: int, c: int, lang: str) -> InlineKeyboardMarkup:
    btn = rows[r][c]
    row = rows[r]
    kb_rows = []

    row_a = []
    if c > 0:
        row_a.append(_btn("⬅️", callback_data=f"pstr:btn:mv:l:{r}:{c}"))
    if c < len(row) - 1:
        row_a.append(_btn("➡️", callback_data=f"pstr:btn:mv:r:{r}:{c}"))
    if row_a:
        kb_rows.append(row_a)

    row_b = []
    if r > 0 and len(rows[r - 1]) < MAX_BUTTONS_PER_ROW:
        row_b.append(_btn(f'⬆️ {t("poster_btn_mv_join_up", lang)}', callback_data=f"pstr:btn:mv:ju:{r}:{c}"))
    if r < len(rows) - 1 and len(rows[r + 1]) < MAX_BUTTONS_PER_ROW:
        row_b.append(_btn(f'⬇️ {t("poster_btn_mv_join_down", lang)}', callback_data=f"pstr:btn:mv:jd:{r}:{c}"))
    if row_b:
        kb_rows.append(row_b)

    row_c = []
    if r > 0 or len(row) > 1:
        row_c.append(_btn(f'⤴️ {t("poster_btn_mv_row_up", lang)}', callback_data=f"pstr:btn:mv:nu:{r}:{c}"))
    if r < len(rows) - 1 or len(row) > 1:
        row_c.append(_btn(f'⤵️ {t("poster_btn_mv_row_down", lang)}', callback_data=f"pstr:btn:mv:nd:{r}:{c}"))
    if row_c:
        kb_rows.append(row_c)

    style = btn.get("style") if btn.get("style") in poster.VALID_BUTTON_STYLES else None
    kb_rows.append([
        _btn(t("poster_btn_edit_btn_text", lang), callback_data=f"pstr:btn:etext:{r}:{c}", icon="edit"),
        _btn(t("poster_btn_edit_btn_url", lang), callback_data=f"pstr:btn:eurl:{r}:{c}", icon="link"),
    ])
    kb_rows.append([
        _btn(t("poster_btn_edit_btn_emoji", lang), callback_data=f"pstr:btn:eemoji:{r}:{c}", icon="star"),
        _btn(
            t("poster_btn_edit_btn_style", lang, value=_button_style_label(style, lang)),
            callback_data=f"pstr:btn:estyle:{r}:{c}",
            icon="art",
            style=style,
        ),
    ])
    kb_rows.append([_btn(t("poster_btn_delete_button", lang), callback_data=f"pstr:btn:del:{r}:{c}", icon="delete", style="danger")])
    kb_rows.append([_back(lang, "pstr:btn:list")])
    return InlineKeyboardMarkup(inline_keyboard=kb_rows)


async def _get_button_rows(state: FSMContext) -> list[list[dict]]:
    data = await state.get_data()
    return [list(row) for row in (data.get("poster_buttons") or []) if row]


async def _render_buttons_manager(target, state: FSMContext) -> None:
    lang = _lang(target)
    rows = await _get_button_rows(state)
    await state.set_state(PosterFlow.editing_buttons)
    total = sum(len(row) for row in rows)
    if rows:
        text = t("poster_buttons_manager", lang, count=total, layout=_format_buttons_layout(rows))
    else:
        text = t("poster_buttons_manager_empty", lang)
    sent = await answer(target, text, _buttons_manager_kb(rows, lang), lang=lang)
    if sent and getattr(sent, "message_id", None):
        await state.update_data(preview_ctrl_msg_id=sent.message_id)


async def _render_button_editor(target, state: FSMContext, r: int, c: int) -> None:
    rows = await _get_button_rows(state)
    if not (0 <= r < len(rows) and 0 <= c < len(rows[r])):
        await _render_buttons_manager(target, state)
        return
    lang = _lang(target)
    btn = rows[r][c]
    await state.set_state(PosterFlow.editing_buttons)
    raw_icon = str(btn.get("icon_custom_emoji_id") or "").strip()
    icon = raw_icon if raw_icon.isdigit() else None
    emoji_value = f'<tg-emoji emoji-id="{icon}">⭐</tg-emoji> <code>{icon}</code>' if icon else "—"
    style = btn.get("style") if btn.get("style") in poster.VALID_BUTTON_STYLES else None
    text = t(
        "poster_button_editor",
        lang,
        text=html.escape(str(btn.get("text") or "")),
        url=html.escape(str(btn.get("url") or "")),
        style=_button_style_label(style, lang),
        emoji=emoji_value,
        row=r + 1,
        col=c + 1,
        layout=_format_buttons_layout(rows, selected=(r, c)),
    )
    sent = await answer(target, text, _button_editor_kb(rows, r, c, lang), lang=lang)
    if sent and getattr(sent, "message_id", None):
        await state.update_data(preview_ctrl_msg_id=sent.message_id)


_AUTODEL_PRESETS = [0, 60, 360, 1440, 10080]
_AUTODEL_SHORT = {0: "нет", 60: "1ч", 360: "6ч", 1440: "24ч", 10080: "7д"}
_AUTODEL_LABELS = {
    "ru": {0: "Не удалять", 60: "Через 1 час", 360: "Через 6 часов", 1440: "Через 24 часа", 10080: "Через 7 дней"},
    "en": {0: "Don't delete", 60: "After 1 hour", 360: "After 6 hours", 1440: "After 24 hours", 10080: "After 7 days"},
}

_REPEAT_PRESETS = [0, 1, 3, 7, 30]
_REPEAT_SHORT = {0: "нет", 1: "1д", 3: "3д", 7: "7д", 30: "30д"}
_REPEAT_LABELS = {
    "ru": {0: "Не повторять", 1: "Каждый день", 3: "Каждые 3 дня", 7: "Каждые 7 дней", 30: "Каждые 30 дней"},
    "en": {0: "No repeat", 1: "Every day", 3: "Every 3 days", 7: "Every 7 days", 30: "Every 30 days"},
}


def _preview_kb(lang: str, admin_mode: bool = False, autodel_label: str = "нет",
                repeat_label: str = "нет", rich: bool = False, editing: bool = False,
                editing_status: str | None = None) -> InlineKeyboardMarkup:
    if editing_status == "sent":
        return InlineKeyboardMarkup(inline_keyboard=[
            [_btn(t("btn_edit_text", lang), callback_data="pstr:edit:text", icon="edit")],
            [_btn(t("poster_btn_edit_buttons", lang), callback_data="pstr:edit:buttons", icon="link")],
            [_btn(t("poster_btn_save_live", lang), callback_data="pstr:save", icon="yes", style="success")],
            [_cancel(lang, "pstr:sent")],
        ])
    rows = [
        [_btn(t("btn_edit_text", lang), callback_data="pstr:edit:text", icon="edit")],
        [_btn(t("poster_btn_rich_on" if rich else "poster_btn_rich_off", lang),
              callback_data="pstr:preview:rich", icon="art",
              style="success" if rich else None)],
        [
            _btn(t("poster_btn_edit_media", lang), callback_data="pstr:edit:media", icon="art"),
            _btn(t("poster_btn_edit_buttons", lang), callback_data="pstr:edit:buttons", icon="link"),
        ],
        [
            _btn(t("poster_btn_autodel", lang, value=autodel_label),
                 callback_data="pstr:preview:autodelmenu", icon="clock"),
            _btn(t("poster_btn_repeat", lang, value=repeat_label),
                 callback_data="pstr:preview:repeatmenu", icon="updates"),
        ],
    ]
    if admin_mode:
        rows.append([_btn(t("poster_btn_updated_plugins", lang), callback_data="pstr:preview:upd", icon="updates")])
    if editing:
        rows.append([_btn(t("poster_btn_save_changes", lang), callback_data="pstr:save", icon="yes", style="success")])
    rows.append([_btn(t("btn_publish_now", lang), callback_data="pstr:publishnow", icon="send", style="success")])
    rows.append([_btn(t("btn_schedule", lang), callback_data="pstr:schedule", icon="clock", style="success")])
    rows.append([_cancel(lang, "pstr:home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _autodel_label(data: dict, lang: str, tz: timezone | None = None) -> str:
    iso = data.get("poster_delete_at_iso")
    if iso:
        return _fmt_local(iso, tz)
    return _AUTODEL_SHORT.get(int(data.get("poster_delete_after") or 0), "нет")


def _autodel_kb(lang: str) -> InlineKeyboardMarkup:
    labels = _AUTODEL_LABELS.get(lang, _AUTODEL_LABELS["en"])
    rows = [[_btn(labels[m], callback_data=f"pstr:autodel:{m}")] for m in _AUTODEL_PRESETS]
    rows.append([_btn(t("poster_autodel_custom_btn", lang), callback_data="pstr:autodel:custom", icon="clock")])
    rows.append([_back(lang, "pstr:preview:back")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _repeat_label(data: dict, lang: str) -> str:
    return _REPEAT_SHORT.get(int(data.get("poster_repeat_days") or 0), "нет")


def _repeat_kb(lang: str) -> InlineKeyboardMarkup:
    labels = _REPEAT_LABELS.get(lang, _REPEAT_LABELS["en"])
    rows = [[_btn(labels[d], callback_data=f"pstr:repeat:{d}")] for d in _REPEAT_PRESETS]
    rows.append([_back(lang, "pstr:preview:back")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _render_preview(target, state: FSMContext) -> None:
    lang = _lang(target)
    bot = target.bot
    chat_id = _chat_id(target)
    data = await state.get_data()

    await _delete_msgs(bot, chat_id, _preview_message_ids(data))
    await _delete_msg(bot, chat_id, data.get("preview_ctrl_msg_id"))

    content = {
        "html_text": data.get("poster_html") or "",
        "media": data.get("poster_media") or [],
        "buttons": data.get("poster_buttons") or [],
        "rich": bool(data.get("poster_rich")),
    }
    await state.set_state(PosterFlow.previewing)

    post_msg_id = None
    try:
        post_msg = await poster.send_content(bot, chat_id, content)
        post_msg_id = getattr(post_msg, "message_id", None)
        post_msg_ids = poster.sent_message_ids(post_msg)
    except Exception:
        logger.exception("poster: preview render failed")
        post_msg_ids = []

    admin_mode = bool(data.get("poster_admin_mode"))
    control_kb = _preview_kb(lang, admin_mode, _autodel_label(data, lang, _tz_of(target)), _repeat_label(data, lang),
                             bool(data.get("poster_rich")), bool(data.get("editing_post_id")),
                             editing_status=data.get("editing_post_status"))
    ctrl = await bot.send_message(chat_id, t("poster_preview_control", lang), reply_markup=control_kb,
                                  parse_mode=ParseMode.HTML)
    track_screen(target, ctrl, control_kb)
    await state.update_data(
        preview_post_msg_id=post_msg_id,
        preview_post_msg_ids=post_msg_ids,
        preview_ctrl_msg_id=getattr(ctrl, "message_id", None),
    )


@router.callback_query(PosterFlow.composing_buttons, F.data == "pstr:skip:buttons")
async def on_skip_buttons(cb: CallbackQuery, state: FSMContext) -> None:
    data = await state.get_data()
    from_manager = bool(data.get("from_buttons_manager"))
    await state.update_data(poster_buttons=[], from_preview=False, from_buttons_manager=False)
    if from_manager:
        await _render_buttons_manager(cb, state)
    else:
        await _render_preview(cb, state)
    await ack(cb)


@router.message(PosterFlow.composing_buttons)
async def on_compose_buttons(message: Message, state: FSMContext) -> None:
    buttons = _parse_buttons_from_message(message)
    if not buttons:
        await message.answer(t("poster_err_bad_buttons", _lang(message)), parse_mode=ParseMode.HTML)
        return
    data = await state.get_data()
    from_manager = bool(data.get("from_buttons_manager"))
    await state.update_data(poster_buttons=buttons, from_preview=False, from_buttons_manager=False)
    if from_manager:
        await _render_buttons_manager(message, state)
    else:
        await _render_preview(message, state)


@router.callback_query(PosterFlow.previewing, F.data == "pstr:edit:text")
async def on_edit_text(cb: CallbackQuery, state: FSMContext) -> None:
    await state.update_data(from_preview=True)
    await state.set_state(PosterFlow.composing_text)
    await answer(cb, t("poster_compose_text", _lang(cb)), _skip_kb("text", _lang(cb)))
    await ack(cb)


@router.callback_query(PosterFlow.previewing, F.data == "pstr:preview:rich")
async def on_toggle_rich(cb: CallbackQuery, state: FSMContext) -> None:
    lang = _lang(cb)
    data = await state.get_data()
    enabling = not bool(data.get("poster_rich"))

    if enabling:
        text = data.get("poster_html") or ""
        if len(text) > poster.RICH_TEXT_LIMIT:
            await cb.answer(t("poster_err_rich_too_long", lang, limit=poster.RICH_TEXT_LIMIT), show_alert=True)
            return
        skipped = poster.rich_unsupported_media({"media": data.get("poster_media") or []})
        if skipped:
            await cb.answer(t("poster_warn_rich_media", lang, types=", ".join(skipped)), show_alert=True)
            return

    raw = data.get("poster_raw")
    updates = {"poster_rich": enabling, "from_preview": False}
    if raw:
        updates["poster_html"] = _render_post_text(raw, enabling)
    await state.update_data(**updates)
    await _render_preview(cb, state)
    await ack(cb)


@router.callback_query(PosterFlow.previewing, F.data == "pstr:edit:media")
async def on_edit_media(cb: CallbackQuery, state: FSMContext) -> None:
    await state.update_data(from_preview=True)
    await state.set_state(PosterFlow.composing_media)
    await answer(cb, t("poster_compose_media", _lang(cb)), _skip_kb("media", _lang(cb)))
    await ack(cb)


@router.callback_query(PosterFlow.previewing, F.data == "pstr:edit:buttons")
async def on_edit_buttons(cb: CallbackQuery, state: FSMContext) -> None:
    await _render_buttons_manager(cb, state)
    await ack(cb)


@router.callback_query(
    StateFilter(
        PosterFlow.editing_buttons,
        PosterFlow.adding_button,
        PosterFlow.composing_buttons,
        PosterFlow.editing_button_text,
        PosterFlow.editing_button_url,
        PosterFlow.editing_button_emoji,
    ),
    F.data == "pstr:btn:list",
)
async def on_buttons_list(cb: CallbackQuery, state: FSMContext) -> None:
    await state.update_data(from_buttons_manager=False, editing_btn_pos=None)
    await _render_buttons_manager(cb, state)
    await ack(cb)


@router.callback_query(
    StateFilter(
        PosterFlow.editing_buttons,
        PosterFlow.editing_button_text,
        PosterFlow.editing_button_url,
        PosterFlow.editing_button_emoji,
    ),
    F.data.regexp(r"^pstr:btn:sel:\d+:\d+$"),
)
async def on_button_select(cb: CallbackQuery, state: FSMContext) -> None:
    _, _, _, rs, cs = cb.data.split(":")
    await state.update_data(editing_btn_pos=None)
    await _render_button_editor(cb, state, int(rs), int(cs))
    await ack(cb)


@router.callback_query(PosterFlow.editing_buttons, F.data.regexp(r"^pstr:btn:mv:(l|r|ju|jd|nu|nd):\d+:\d+$"))
async def on_button_move(cb: CallbackQuery, state: FSMContext) -> None:
    _, _, _, op, rs, cs = cb.data.split(":")
    rows = await _get_button_rows(state)
    new_rows, new_r, new_c = _move_button(rows, int(rs), int(cs), op)
    await state.update_data(poster_buttons=new_rows)
    await _render_button_editor(cb, state, new_r, new_c)
    await ack(cb)


@router.callback_query(PosterFlow.editing_buttons, F.data.regexp(r"^pstr:btn:estyle:\d+:\d+$"))
async def on_button_cycle_style(cb: CallbackQuery, state: FSMContext) -> None:
    _, _, _, rs, cs = cb.data.split(":")
    r, c = int(rs), int(cs)
    rows = await _get_button_rows(state)
    if not (0 <= r < len(rows) and 0 <= c < len(rows[r])):
        await _render_buttons_manager(cb, state)
        await ack(cb)
        return
    cur = rows[r][c].get("style")
    if cur not in _BUTTON_STYLE_ORDER:
        cur = None
    next_style = _BUTTON_STYLE_ORDER[(_BUTTON_STYLE_ORDER.index(cur) + 1) % len(_BUTTON_STYLE_ORDER)]
    btn = dict(rows[r][c])
    if next_style:
        btn["style"] = next_style
    else:
        btn.pop("style", None)
    rows[r][c] = btn
    await state.update_data(poster_buttons=rows)
    await _render_button_editor(cb, state, r, c)
    await ack(cb)


@router.callback_query(PosterFlow.editing_buttons, F.data.regexp(r"^pstr:btn:del:\d+:\d+$"))
async def on_button_delete(cb: CallbackQuery, state: FSMContext) -> None:
    _, _, _, rs, cs = cb.data.split(":")
    r, c = int(rs), int(cs)
    rows = await _get_button_rows(state)
    if 0 <= r < len(rows) and 0 <= c < len(rows[r]):
        rows[r].pop(c)
        if not rows[r]:
            rows.pop(r)
        await state.update_data(poster_buttons=rows)
    await _render_buttons_manager(cb, state)
    await ack(cb)


@router.callback_query(PosterFlow.editing_buttons, F.data == "pstr:btn:clear")
async def on_buttons_clear(cb: CallbackQuery, state: FSMContext) -> None:
    await state.update_data(poster_buttons=[])
    await _render_buttons_manager(cb, state)
    await ack(cb)


@router.callback_query(PosterFlow.editing_buttons, F.data == "pstr:btn:add")
async def on_button_add_start(cb: CallbackQuery, state: FSMContext) -> None:
    lang = _lang(cb)
    await state.set_state(PosterFlow.adding_button)
    kb = InlineKeyboardMarkup(inline_keyboard=[[_back(lang, "pstr:btn:list")]])
    await answer(cb, t("poster_btn_add_prompt", lang), kb, lang=lang)
    await ack(cb)


@router.message(PosterFlow.adding_button)
async def on_button_add_input(message: Message, state: FSMContext) -> None:
    lang = _lang(message)
    parsed = _parse_buttons_from_message(message)
    if not parsed:
        await message.answer(t("poster_err_bad_buttons", lang), parse_mode=ParseMode.HTML)
        return
    rows = await _get_button_rows(state)
    remaining = limits.INLINE_BUTTONS - sum(len(row) for row in rows)
    if remaining <= 0:
        await message.answer(t("poster_err_buttons_limit", lang, limit=limits.INLINE_BUTTONS), parse_mode=ParseMode.HTML)
        await _render_buttons_manager(message, state)
        return
    for row in parsed:
        if remaining <= 0:
            break
        chunk = row[:remaining]
        if chunk:
            rows.append(chunk)
            remaining -= len(chunk)
    await state.update_data(poster_buttons=rows)
    await _render_buttons_manager(message, state)


@router.callback_query(PosterFlow.editing_buttons, F.data == "pstr:btn:bulk")
async def on_buttons_bulk(cb: CallbackQuery, state: FSMContext) -> None:
    lang = _lang(cb)
    await state.update_data(from_buttons_manager=True)
    await state.set_state(PosterFlow.composing_buttons)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [_btn(t("btn_skip", lang), callback_data="pstr:skip:buttons", icon="forward")],
        [_back(lang, "pstr:btn:list")],
    ])
    await answer(cb, t("poster_compose_buttons", lang), kb, lang=lang)
    await ack(cb)


@router.callback_query(PosterFlow.editing_buttons, F.data.regexp(r"^pstr:btn:etext:\d+:\d+$"))
async def on_button_edit_text_start(cb: CallbackQuery, state: FSMContext) -> None:
    _, _, _, rs, cs = cb.data.split(":")
    r, c = int(rs), int(cs)
    rows = await _get_button_rows(state)
    if not (0 <= r < len(rows) and 0 <= c < len(rows[r])):
        await _render_buttons_manager(cb, state)
        await ack(cb)
        return
    lang = _lang(cb)
    await state.update_data(editing_btn_pos=[r, c])
    await state.set_state(PosterFlow.editing_button_text)
    kb = InlineKeyboardMarkup(inline_keyboard=[[_back(lang, f"pstr:btn:sel:{r}:{c}")]])
    await answer(cb, t("poster_btn_edit_text_prompt", lang), kb, lang=lang)
    await ack(cb)


@router.message(PosterFlow.editing_button_text)
async def on_button_edit_text_input(message: Message, state: FSMContext) -> None:
    lang = _lang(message)
    raw = message.text or ""
    if not raw.strip():
        await message.answer(t("poster_err_empty_btn_text", lang), parse_mode=ParseMode.HTML)
        return
    data = await state.get_data()
    pos = data.get("editing_btn_pos")
    rows = [list(row) for row in (data.get("poster_buttons") or []) if row]
    if not isinstance(pos, (list, tuple)) or len(pos) != 2:
        await _render_buttons_manager(message, state)
        return
    r, c = int(pos[0]), int(pos[1])
    if not (0 <= r < len(rows) and 0 <= c < len(rows[r])):
        await _render_buttons_manager(message, state)
        return
    emoji_spans = _extract_custom_emoji_spans(raw, message.entities)
    label, emoji_id = _strip_first_emoji(raw, 0, len(raw), emoji_spans)
    if not label:
        await message.answer(t("poster_err_empty_btn_text", lang), parse_mode=ParseMode.HTML)
        return
    btn = dict(rows[r][c])
    btn["text"] = label
    if emoji_id:
        btn["icon_custom_emoji_id"] = emoji_id
    rows[r][c] = btn
    await state.update_data(poster_buttons=rows, editing_btn_pos=None)
    await _render_button_editor(message, state, r, c)


@router.callback_query(PosterFlow.editing_buttons, F.data.regexp(r"^pstr:btn:eurl:\d+:\d+$"))
async def on_button_edit_url_start(cb: CallbackQuery, state: FSMContext) -> None:
    _, _, _, rs, cs = cb.data.split(":")
    r, c = int(rs), int(cs)
    rows = await _get_button_rows(state)
    if not (0 <= r < len(rows) and 0 <= c < len(rows[r])):
        await _render_buttons_manager(cb, state)
        await ack(cb)
        return
    lang = _lang(cb)
    await state.update_data(editing_btn_pos=[r, c])
    await state.set_state(PosterFlow.editing_button_url)
    kb = InlineKeyboardMarkup(inline_keyboard=[[_back(lang, f"pstr:btn:sel:{r}:{c}")]])
    await answer(cb, t("poster_btn_edit_url_prompt", lang), kb, lang=lang)
    await ack(cb)


@router.message(PosterFlow.editing_button_url)
async def on_button_edit_url_input(message: Message, state: FSMContext) -> None:
    lang = _lang(message)
    url = (message.text or "").strip()
    if not url.startswith(("http://", "https://", "tg://")) or any(ch.isspace() for ch in url):
        await message.answer(t("poster_err_bad_btn_url", lang), parse_mode=ParseMode.HTML)
        return
    data = await state.get_data()
    pos = data.get("editing_btn_pos")
    rows = [list(row) for row in (data.get("poster_buttons") or []) if row]
    if not isinstance(pos, (list, tuple)) or len(pos) != 2:
        await _render_buttons_manager(message, state)
        return
    r, c = int(pos[0]), int(pos[1])
    if not (0 <= r < len(rows) and 0 <= c < len(rows[r])):
        await _render_buttons_manager(message, state)
        return
    btn = dict(rows[r][c])
    btn["url"] = url
    rows[r][c] = btn
    await state.update_data(poster_buttons=rows, editing_btn_pos=None)
    await _render_button_editor(message, state, r, c)


@router.callback_query(PosterFlow.editing_buttons, F.data.regexp(r"^pstr:btn:eemoji:\d+:\d+$"))
async def on_button_edit_emoji_start(cb: CallbackQuery, state: FSMContext) -> None:
    _, _, _, rs, cs = cb.data.split(":")
    r, c = int(rs), int(cs)
    rows = await _get_button_rows(state)
    if not (0 <= r < len(rows) and 0 <= c < len(rows[r])):
        await _render_buttons_manager(cb, state)
        await ack(cb)
        return
    lang = _lang(cb)
    await state.update_data(editing_btn_pos=[r, c])
    await state.set_state(PosterFlow.editing_button_emoji)
    kb_rows = []
    if str(rows[r][c].get("icon_custom_emoji_id") or "").strip().isdigit():
        kb_rows.append([_btn(t("poster_btn_remove_emoji", lang), callback_data=f"pstr:btn:emoji:clear:{r}:{c}", icon="delete", style="danger")])
    kb_rows.append([_back(lang, f"pstr:btn:sel:{r}:{c}")])
    await answer(cb, t("poster_btn_edit_emoji_prompt", lang), InlineKeyboardMarkup(inline_keyboard=kb_rows), lang=lang)
    await ack(cb)


@router.callback_query(
    StateFilter(PosterFlow.editing_button_emoji, PosterFlow.editing_buttons),
    F.data.regexp(r"^pstr:btn:emoji:clear:\d+:\d+$"),
)
async def on_button_emoji_clear(cb: CallbackQuery, state: FSMContext) -> None:
    _, _, _, _, rs, cs = cb.data.split(":")
    r, c = int(rs), int(cs)
    rows = await _get_button_rows(state)
    if 0 <= r < len(rows) and 0 <= c < len(rows[r]):
        btn = dict(rows[r][c])
        btn.pop("icon_custom_emoji_id", None)
        rows[r][c] = btn
        await state.update_data(poster_buttons=rows, editing_btn_pos=None)
    await _render_button_editor(cb, state, r, c)
    await ack(cb)


@router.message(PosterFlow.editing_button_emoji)
async def on_button_edit_emoji_input(message: Message, state: FSMContext) -> None:
    lang = _lang(message)
    raw = message.text or ""
    emoji_spans = _extract_custom_emoji_spans(raw, message.entities)
    emoji_id = emoji_spans[0][2] if emoji_spans else None
    if not emoji_id and raw.strip().isdigit():
        emoji_id = raw.strip()
    if not emoji_id:
        await message.answer(t("poster_err_bad_btn_emoji", lang), parse_mode=ParseMode.HTML)
        return
    data = await state.get_data()
    pos = data.get("editing_btn_pos")
    rows = [list(row) for row in (data.get("poster_buttons") or []) if row]
    if not isinstance(pos, (list, tuple)) or len(pos) != 2:
        await _render_buttons_manager(message, state)
        return
    r, c = int(pos[0]), int(pos[1])
    if not (0 <= r < len(rows) and 0 <= c < len(rows[r])):
        await _render_buttons_manager(message, state)
        return
    btn = dict(rows[r][c])
    btn["icon_custom_emoji_id"] = emoji_id
    rows[r][c] = btn
    await state.update_data(poster_buttons=rows, editing_btn_pos=None)
    await _render_button_editor(message, state, r, c)


@router.callback_query(PosterFlow.previewing, F.data == "pstr:preview:autodelmenu")
async def on_preview_autodel_menu(cb: CallbackQuery, state: FSMContext) -> None:
    await answer(cb, t("poster_autodel_prompt", _lang(cb)), _autodel_kb(_lang(cb)))
    await ack(cb)


@router.callback_query(PosterFlow.previewing, F.data.regexp(r"^pstr:autodel:\d+$"))
async def on_preview_autodel_set(cb: CallbackQuery, state: FSMContext) -> None:
    minutes = int(cb.data.split(":")[2])
    if minutes not in _AUTODEL_PRESETS:
        minutes = 0
    await state.update_data(poster_delete_after=minutes, poster_delete_at_iso=None)
    await _render_preview(cb, state)
    await ack(cb)


@router.callback_query(PosterFlow.previewing, F.data == "pstr:autodel:custom")
async def on_preview_autodel_custom(cb: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(PosterFlow.entering_autodel_date)
    await answer(cb, t("poster_autodel_date_prompt", _lang(cb), tz=_tz_label(_tz_of(cb))), _cancel_only_kb(_lang(cb)))
    await ack(cb)


@router.message(PosterFlow.entering_autodel_date)
async def on_autodel_date_input(message: Message, state: FSMContext) -> None:
    lang = _lang(message)
    raw = (message.text or "").strip()
    try:
        naive = datetime.strptime(raw, "%d.%m.%Y %H:%M")
    except ValueError:
        await message.answer(t("poster_err_bad_time", lang))
        return
    tz = _tz_of(message)
    delete_at_utc = naive.replace(tzinfo=tz).astimezone(timezone.utc)
    if delete_at_utc <= datetime.now(timezone.utc):
        await message.answer(t("poster_err_past_time", lang))
        return
    await state.update_data(poster_delete_at_iso=delete_at_utc.isoformat(), poster_delete_after=0)
    await state.set_state(PosterFlow.previewing)
    await _render_preview(message, state)


@router.callback_query(PosterFlow.previewing, F.data == "pstr:preview:repeatmenu")
async def on_preview_repeat_menu(cb: CallbackQuery, state: FSMContext) -> None:
    await answer(cb, t("poster_repeat_prompt", _lang(cb)), _repeat_kb(_lang(cb)))
    await ack(cb)


@router.callback_query(PosterFlow.previewing, F.data.regexp(r"^pstr:repeat:\d+$"))
async def on_preview_repeat_set(cb: CallbackQuery, state: FSMContext) -> None:
    days = int(cb.data.split(":")[2])
    if days not in _REPEAT_PRESETS:
        days = 0
    await state.update_data(poster_repeat_days=days)
    await _render_preview(cb, state)
    await ack(cb)


@router.callback_query(
    StateFilter(PosterFlow.previewing, PosterFlow.editing_buttons, PosterFlow.composing_buttons),
    F.data == "pstr:preview:back",
)
async def on_preview_back(cb: CallbackQuery, state: FSMContext) -> None:
    await state.update_data(from_preview=False, from_buttons_manager=False)
    await state.set_state(PosterFlow.previewing)
    await _render_preview(cb, state)
    await ack(cb)


@router.callback_query(PosterFlow.previewing, F.data == "pstr:schedule")
async def on_preview_schedule(cb: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(PosterFlow.composing_time)
    await answer(cb, t("poster_compose_time", _lang(cb), tz=_tz_label(_tz_of(cb))), _time_kb(_lang(cb)))
    await ack(cb)


@router.callback_query(PosterFlow.previewing, F.data == "pstr:save")
async def on_preview_save(cb: CallbackQuery, state: FSMContext) -> None:
    lang = _lang(cb)
    data = await state.get_data()
    editing_id = data.get("editing_post_id")
    editing_status = data.get("editing_post_status")
    chat_id = data.get("poster_chat_id")
    post = poster.get_post(editing_id) if editing_id else None
    if not post or post.get("owner_user_id") != cb.from_user.id:
        await cb.answer(t("poster_err_not_found", lang), show_alert=True)
        return
    if not await _can_post(cb, chat_id):
        await cb.answer(t("poster_err_user_not_admin", lang), show_alert=True)
        return
    if editing_status == "sent":
        new_html = data.get("poster_html") or ""
        new_buttons = data.get("poster_buttons") or []
        try:
            ok = await poster.edit_sent_post(cb.bot, post, new_html, new_buttons)
        except Exception:
            logger.exception("poster: live edit failed post=%s", editing_id)
            await cb.answer(t("poster_edit_live_failed", lang), show_alert=True)
            return
        if not ok:
            await cb.answer(t("poster_edit_live_failed", lang), show_alert=True)
            return
        updated_content = dict(post.get("content") or {})
        updated_content["html_text"] = new_html
        updated_content["buttons"] = new_buttons
        if not poster.update_post(editing_id, cb.from_user.id, content=updated_content, allow_sent=True):
            await cb.answer(t("poster_err_not_found", lang), show_alert=True)
            return
        await state.update_data(editing_post_id=None, editing_post_status=None)
        await state.set_state(None)
        await cb.answer(t("poster_saved_live", lang))
        await _render_post_detail(cb, state, editing_id)
        return
    content = {
        "html_text": data.get("poster_html") or "",
        "media": data.get("poster_media") or [],
        "buttons": data.get("poster_buttons") or [],
        "rich": bool(data.get("poster_rich")),
        "delete_after_minutes": int(data.get("poster_delete_after") or 0),
        "delete_at_iso": data.get("poster_delete_at_iso") or None,
        "repeat_days": int(data.get("poster_repeat_days") or 0),
    }
    if not poster.update_post(editing_id, cb.from_user.id, content=content):
        await cb.answer(t("poster_err_not_found", lang), show_alert=True)
        return
    await state.update_data(editing_post_id=None, editing_post_status=None)
    await state.set_state(None)
    await cb.answer(t("poster_saved", lang))
    await _render_post_detail(cb, state, editing_id)


@router.callback_query(PosterFlow.previewing, F.data == "pstr:publishnow")
async def on_preview_publish_now(cb: CallbackQuery, state: FSMContext) -> None:
    lang = _lang(cb)
    data = await state.get_data()
    chat_id = data.get("poster_chat_id")
    if not await _can_post(cb, chat_id):
        await cb.answer(t("poster_err_user_not_admin", lang), show_alert=True)
        return

    content = {
        "html_text": data.get("poster_html") or "",
        "media": data.get("poster_media") or [],
        "buttons": data.get("poster_buttons") or [],
        "rich": bool(data.get("poster_rich")),
        "delete_after_minutes": int(data.get("poster_delete_after") or 0),
        "delete_at_iso": data.get("poster_delete_at_iso") or None,
        "repeat_days": int(data.get("poster_repeat_days") or 0),
    }
    now_iso = datetime.now(timezone.utc).isoformat()
    editing_id = data.get("editing_post_id")
    if editing_id:
        poster.update_post(editing_id, cb.from_user.id, content=content, run_at_iso=now_iso)
        post = poster.get_post(editing_id)
        await state.update_data(editing_post_id=None)
    else:
        post = poster.add_post(cb.from_user.id, chat_id, now_iso, content, kind="manual")

    ok = False
    try:
        ok = await poster.deliver_post(cb.bot, post)
    except Exception:
        logger.exception("poster: publish_now failed chat=%s", chat_id)

    if not ok:
        await cb.answer(t("poster_publish_now_failed", lang), show_alert=True)
        return

    await _exit_screen(
        cb, state,
        t("poster_publish_now_done", lang, channel=_channel_label(chat_id)),
        None,
    )
    uid = cb.from_user.id if cb.from_user else 0
    channels = poster.list_channels(uid)
    await state.set_state(None)
    await answer(
        cb.message,
        t("poster_home" if channels else "poster_home_empty", lang),
        _home_kb(channels, lang, bool(data.get("poster_admin_mode")), _tz_label(_tz_of(cb))),
        "poster", lang=lang,
    )
    await ack(cb)


@router.callback_query(F.data == "pstr:tz")
async def on_poster_tz(cb: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(PosterFlow.entering_utc_offset)
    await answer(cb, t("poster_tz_prompt", _lang(cb)), _cancel_only_kb(_lang(cb)))
    await ack(cb)


@router.message(PosterFlow.entering_utc_offset)
async def on_poster_tz_value(message: Message, state: FSMContext) -> None:
    lang = _lang(message)
    raw = (message.text or "").strip().replace(",", ".").replace("UTC", "").replace("utc", "").strip()
    try:
        offset = float(raw)
    except ValueError:
        await message.answer(t("poster_tz_bad", lang))
        return
    if not (-12 <= offset <= 14):
        await message.answer(t("poster_tz_bad", lang))
        return

    from core.user_store import update_user

    update_user(int(message.from_user.id), utc_offset=offset)
    await message.answer(
        t("poster_tz_saved", lang, value=_tz_label(_user_tz(message.from_user.id))),
        parse_mode=ParseMode.HTML,
    )
    await state.set_state(None)
    await render_home(message, state)


async def _finalize(target, state: FSMContext, run_at_utc: datetime) -> None:
    data = await state.get_data()
    chat_id = data.get("poster_chat_id")
    if not await _can_post(target, chat_id):
        await answer(target, t("poster_err_user_not_admin", _lang(target)), None)
        return
    content = {
        "html_text": data.get("poster_html") or "",
        "media": data.get("poster_media") or [],
        "buttons": data.get("poster_buttons") or [],
        "rich": bool(data.get("poster_rich")),
        "delete_after_minutes": int(data.get("poster_delete_after") or 0),
        "delete_at_iso": data.get("poster_delete_at_iso") or None,
        "repeat_days": int(data.get("poster_repeat_days") or 0),
    }
    editing_id = data.get("editing_post_id")
    if editing_id:
        poster.update_post(editing_id, target.from_user.id, content=content, run_at_iso=run_at_utc.isoformat())
        await state.update_data(editing_post_id=None)
    else:
        poster.add_post(target.from_user.id, chat_id, run_at_utc.isoformat(), content, kind="manual")
    tz = _tz_of(target)
    local = f"{run_at_utc.astimezone(tz).strftime('%d.%m.%Y %H:%M')} {_tz_label(tz)}"
    await _exit_screen(target, state, t(
        "poster_scheduled", _lang(target),
        datetime=local, channel=_channel_label(chat_id),
    ), None)
    uid = target.from_user.id if target.from_user else 0
    channels = poster.list_channels(uid)
    text = t("poster_home" if channels else "poster_home_empty", _lang(target))
    await state.set_state(None)
    send_target = target.message if isinstance(target, CallbackQuery) else target
    await answer(
        send_target, text,
        _home_kb(channels, _lang(target), bool(data.get("poster_admin_mode")), _tz_label(_tz_of(target))),
        "poster", lang=_lang(target),
    )


@router.callback_query(PosterFlow.composing_time, F.data.regexp(r"^pstr:time:\d+$"))
async def on_time_preset(cb: CallbackQuery, state: FSMContext) -> None:
    minutes = int(cb.data.split(":")[2])
    await _finalize(cb, state, datetime.now(timezone.utc) + timedelta(minutes=minutes))
    await ack(cb)


@router.message(PosterFlow.composing_time)
async def on_time_manual(message: Message, state: FSMContext) -> None:
    raw = (message.text or "").strip()
    try:
        naive = datetime.strptime(raw, "%d.%m.%Y %H:%M")
    except ValueError:
        await message.answer(t("poster_err_bad_time", _lang(message)))
        return
    run_at_utc = naive.replace(tzinfo=_tz_of(message)).astimezone(timezone.utc)
    if run_at_utc <= datetime.now(timezone.utc):
        await message.answer(t("poster_err_past_time", _lang(message)))
        return
    await _finalize(message, state, run_at_utc)


async def _render_posts_list(target, state: FSMContext) -> None:
    await state.set_state(None)
    posts = poster.list_user_posts(target.from_user.id, statuses=("scheduled",))
    text = t("poster_my_posts" if posts else "poster_my_posts_empty", _lang(target))
    await _exit_screen(target, state, text, _posts_kb(posts, _lang(target), _tz_of(target)))


@router.callback_query(F.data == "pstr:posts")
async def on_my_posts(cb: CallbackQuery, state: FSMContext) -> None:
    await _render_posts_list(cb, state)
    await ack(cb)


async def _render_sent_posts_list(target, state: FSMContext, page: int = 0) -> None:
    await state.set_state(None)
    posts = [
        p for p in poster.list_user_posts(target.from_user.id, statuses=("sent",))
        if p.get("sent_message_id")
    ]
    text = t("poster_sent_posts" if posts else "poster_sent_posts_empty", _lang(target))
    await _exit_screen(target, state, text, _sent_posts_kb(posts, _lang(target), _tz_of(target), page))


@router.callback_query(F.data == "pstr:sent")
async def on_sent_posts(cb: CallbackQuery, state: FSMContext) -> None:
    await _render_sent_posts_list(cb, state, 0)
    await ack(cb)


@router.callback_query(F.data.regexp(r"^pstr:sent:p:\d+$"))
async def on_sent_posts_page(cb: CallbackQuery, state: FSMContext) -> None:
    await _render_sent_posts_list(cb, state, int(cb.data.split(":")[3]))
    await ack(cb)


def _post_detail_kb(post_id: str, lang: str, status: str = "scheduled") -> InlineKeyboardMarkup:
    if status == "sent":
        return InlineKeyboardMarkup(inline_keyboard=[
            [_btn(t("poster_btn_post_inline", lang), switch_inline_query_current_chat=post_id, icon="send")],
            [
                _btn(t("btn_edit", lang), callback_data=f"pstr:postedit:{post_id}", icon="edit", style="success"),
                _btn(t("poster_btn_edit_buttons", lang), callback_data=f"pstr:postbtns:{post_id}", icon="link"),
            ],
            [_back(lang, "pstr:sent")],
        ])
    return InlineKeyboardMarkup(inline_keyboard=[
        [_btn(t("poster_btn_post_inline", lang), switch_inline_query_current_chat=post_id, icon="send")],
        [
            _btn(t("btn_edit", lang), callback_data=f"pstr:postedit:{post_id}", icon="edit", style="success"),
            _btn(t("poster_btn_edit_buttons", lang), callback_data=f"pstr:postbtns:{post_id}", icon="link"),
        ],
        [_btn(t("btn_delete_post", lang), callback_data=f"pstr:postdel:{post_id}", icon="delete", style="danger")],
        [_back(lang, "pstr:posts")],
    ])


async def _render_post_detail(target, state: FSMContext, post_id: str) -> bool:
    post = poster.get_post(post_id)
    msg = getattr(target, "message", None)
    if not post or post.get("owner_user_id") != target.from_user.id:
        if msg is not None:
            await target.answer(t("poster_err_not_found", _lang(target)), show_alert=True)
        return False
    bot = target.bot
    chat_id = _chat_id(target)
    lang = _lang(target)
    data = await state.get_data()
    prev_ctrl_id = data.get("preview_ctrl_msg_id")
    await _delete_msgs(bot, chat_id, _preview_message_ids(data))
    await _delete_msg(bot, chat_id, prev_ctrl_id)
    cb_msg_id = getattr(msg, "message_id", None)
    if cb_msg_id and cb_msg_id != prev_ctrl_id:
        await _delete_msg(bot, chat_id, cb_msg_id)
    post_msg_id = None
    try:
        post_msg = await poster.send_content(bot, chat_id, post.get("content") or {})
        post_msg_id = getattr(post_msg, "message_id", None)
        post_msg_ids = poster.sent_message_ids(post_msg)
    except Exception:
        logger.exception("poster: post detail render failed")
        post_msg_ids = []
    when = _fmt_local(post.get("run_at", ""), _tz_of(target))
    repeat = _REPEAT_SHORT.get(int((post.get("content") or {}).get("repeat_days") or 0), "нет")
    try:
        bot_username = (await bot.me()).username or ""
    except Exception:
        bot_username = ""
    status = str(post.get("status") or "scheduled")
    detail_key = "poster_sent_post_detail" if status == "sent" else "poster_post_detail"
    ctrl = await bot.send_message(
        chat_id, t(detail_key, lang, datetime=when, post_id=post_id,
                   bot=bot_username, repeat=repeat,
                   channel=_channel_label(post.get("chat_id"))),
        reply_markup=_post_detail_kb(post_id, lang, status=status), parse_mode=ParseMode.HTML)
    await state.update_data(
        preview_post_msg_id=post_msg_id,
        preview_post_msg_ids=post_msg_ids,
        preview_ctrl_msg_id=getattr(ctrl, "message_id", None),
    )
    return True


async def _load_post_into_state(state: FSMContext, post_id: str, post: dict) -> None:
    content = post.get("content") or {}
    await state.update_data(
        poster_chat_id=post.get("chat_id"),
        poster_html=content.get("html_text") or "",
        poster_media=list(content.get("media") or []),
        poster_buttons=[list(row) for row in (content.get("buttons") or []) if row],
        poster_delete_after=int(content.get("delete_after_minutes") or 0),
        poster_delete_at_iso=content.get("delete_at_iso") or None,
        poster_repeat_days=int(content.get("repeat_days") or 0),
        poster_rich=bool(content.get("rich")),
        poster_raw=None,
        editing_post_id=post_id,
        editing_post_status=str(post.get("status") or "scheduled"),
        editing_btn_pos=None,
        from_preview=False,
        from_buttons_manager=False,
    )


@router.callback_query(F.data.regexp(r"^pstr:post:\w+$"))
async def on_post_detail(cb: CallbackQuery, state: FSMContext) -> None:
    post_id = cb.data.split(":")[2]
    if not await _render_post_detail(cb, state, post_id):
        return
    await ack(cb)


@router.callback_query(F.data.regexp(r"^pstr:postedit:\w+$"))
async def on_post_edit(cb: CallbackQuery, state: FSMContext) -> None:
    post_id = cb.data.split(":")[2]
    post = poster.get_post(post_id)
    if not post or post.get("owner_user_id") != cb.from_user.id:
        await cb.answer(t("poster_err_not_found", _lang(cb)), show_alert=True)
        return
    await _load_post_into_state(state, post_id, post)
    await _render_preview(cb, state)
    await ack(cb)


@router.callback_query(F.data.regexp(r"^pstr:postbtns:\w+$"))
async def on_post_edit_buttons(cb: CallbackQuery, state: FSMContext) -> None:
    post_id = cb.data.split(":")[2]
    post = poster.get_post(post_id)
    if not post or post.get("owner_user_id") != cb.from_user.id:
        await cb.answer(t("poster_err_not_found", _lang(cb)), show_alert=True)
        return
    await _load_post_into_state(state, post_id, post)
    await _render_buttons_manager(cb, state)
    await ack(cb)


@router.callback_query(F.data.regexp(r"^pstr:postdel:\w+$"))
async def on_post_delete(cb: CallbackQuery, state: FSMContext) -> None:
    post_id = cb.data.split(":")[2]
    poster.cancel_post(post_id, cb.from_user.id)
    await _render_posts_list(cb, state)
    await cb.answer(t("poster_post_canceled", _lang(cb)), show_alert=True)


def _is_post_id_query(query: InlineQuery) -> bool:
    q = (query.query or "").strip()
    if not q or not query.from_user:
        return False
    post = poster.get_post(q)
    if not post:
        return False
    return poster.can_manage(post, query.from_user.id, is_super=query.from_user.id in get_admins_super())


def _inline_text_result(post_id: str, title: str, text: str, kb, rich_message=None) -> InlineQueryResultArticle:
    plain_text = html.unescape(re.sub(r"<[^>]+>", "", text))
    content = (
        InputRichMessageContent(rich_message=rich_message)
        if rich_message is not None else
        InputTextMessageContent(
            message_text=fit_inline_html(text, limits.MESSAGE_TEXT),
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )
    )
    return InlineQueryResultArticle(
        id=post_id,
        title=title,
        description=plain_text[:80],
        input_message_content=content,
        reply_markup=kb,
    )


@router.inline_query(_is_post_id_query)
async def on_inline_post(query: InlineQuery) -> None:
    post = poster.get_post((query.query or "").strip())
    if not post or not query.from_user or not poster.can_manage(
        post, query.from_user.id, is_super=query.from_user.id in get_admins_super()
    ):
        await answer_inline(query, [], cache_time=1, is_personal=True)
        return
    content = post.get("content") or {}
    text = poster.normalize_custom_emoji(content.get("html_text") or "") or "—"
    media = content.get("media") or []
    kb = poster._build_keyboard(content.get("buttons") or [])
    post_id = str(post.get("id"))
    title = t("poster_inline_title", get_lang(query.from_user.id if query.from_user else None))

    inline_media = media[0] if media else None
    current_bot_id = getattr(query.bot, "id", None)

    def media_for_bot(item):
        if not isinstance(item, dict) or not item.get("file_id"):
            return False
        try:
            return not item.get("bot_id") or int(item["bot_id"]) == int(current_bot_id)
        except (TypeError, ValueError):
            return False

    media_belongs_to_bot = media_for_bot(inline_media)
    inline_file_id = (
        str(inline_media.get("file_id") or "").strip()
        if isinstance(inline_media, dict)
        else ""
    )
    caption_fits = poster.visible_length(text) <= limits.CAPTION
    rich_message = None
    if content.get("rich") and not poster.rich_unsupported_media(content) and all(media_for_bot(item) for item in media):
        rich_message = poster.build_rich_message(content)
    fallback_text = telegram_html(text) if content.get("rich") else text

    uses_cached_media = bool(
        inline_media and inline_file_id and media_belongs_to_bot and caption_fits and rich_message is None
    )
    if uses_cached_media:
        item = inline_media
        kind = item.get("type")
        file_id = inline_file_id
        common = dict(id=post_id, caption=text, parse_mode=ParseMode.HTML, reply_markup=kb)
        if kind == "video":
            result = InlineQueryResultCachedVideo(video_file_id=file_id, title=title, **common)
        elif kind == "animation":
            result = InlineQueryResultCachedGif(gif_file_id=file_id, title=title, **common)
        elif kind == "audio":
            result = InlineQueryResultCachedAudio(audio_file_id=file_id, **common)
        elif kind == "document":
            result = InlineQueryResultCachedDocument(
                document_file_id=file_id, title=item.get("name") or title, **common)
        else:
            result = InlineQueryResultCachedPhoto(photo_file_id=file_id, **common)
    else:
        result = _inline_text_result(post_id, title, fallback_text, kb, rich_message)
    try:
        await answer_inline(query, [result], cache_time=1, is_personal=True)
        logger.info("event=poster.inline.answered post_id=%s mode=%s", post_id,
                    "rich" if rich_message is not None else "media" if uses_cached_media else "text")
    except TelegramBadRequest as exc:
        logger.warning("event=poster.inline.rejected post_id=%s reason=%s", post_id, exc.message)
        if not uses_cached_media and rich_message is None:
            raise
        logger.warning(
            "poster: inline media or rich message rejected, using formatted text fallback post=%s",
            post_id,
            exc_info=True,
        )
        await answer_inline(
            query,
            [_inline_text_result(post_id, title, fallback_text, kb)],
            cache_time=1,
            is_personal=True,
        )
