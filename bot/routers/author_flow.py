from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.enums import ParseMode
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InputMediaPhoto, InputMediaVideo, Message

from bot import limits
from bot.context import get_lang
from bot.helpers import ack
from bot.formatting import plain_html, strip_blockquote_tags, telegram_html, user_mention, visible_html_length
from bot.menu_owner import MenuOwnerMiddleware
from bot.services.audit import add_audit_event
from bot.services.dialogs import register_dialog_message, has_dialog_media
from bot.services.file_storage import file_available
from bot.services.moderation import moderation_config, request_title
from bot.services.plugin_files import send_plugin_document
from bot.states import UserFlow
from bot.texts import t
from core.request_store import get_request_by_id, update_request_payload, update_request_status
from core.user_store import is_user_banned

router = Router(name="author-flow")
router.callback_query.middleware(MenuOwnerMiddleware())
logger = logging.getLogger(__name__)

_APPEAL_MIN_LEN = 40


def _question_rejection_reason(entry: dict | None) -> str:
    if not isinstance(entry, dict):
        return "—"
    from bot.services import reason_templates
    from bot.services.moderation import rejection_reasons

    for item in reversed(entry.get("history") or []):
        if not isinstance(item, dict) or item.get("status") != "rejected":
            continue
        comment = str(item.get("comment") or "").strip()
        if comment:
            return strip_blockquote_tags(telegram_html(reason_templates.localize_reason(comment, "ru"))) or "—"
    votes_reasons = rejection_reasons(entry, lang="ru")
    if votes_reasons:
        return strip_blockquote_tags("\n".join(votes_reasons)) or "—"
    return "—"


def _question_plugin_context(entry: dict | None) -> tuple[str, dict, list, str]:
    payload = entry.get("payload") if isinstance(entry, dict) and isinstance(entry.get("payload"), dict) else {}
    item = payload.get("plugin") or payload.get("icon")
    plugin = dict(item) if isinstance(item, dict) else {}
    description = str(payload.get("description_ru") or payload.get("description_en") or plugin.get("description") or "—")
    plugin["file_id"] = str(payload.get("moderation_file_id") or plugin.get("file_id") or "").strip()
    example_media = [
        m for m in (payload.get("comment_media") or [])
        if isinstance(m, dict) and m.get("file_id")
    ][: limits.ALBUM_ITEMS]
    reason = _question_rejection_reason(entry)
    return description, plugin, example_media, reason


async def _send_example_media_with_caption(
    bot, chat_id: int, media: list, caption: str | None, *, topic_id: int | None = None,
) -> list[int]:
    if not media:
        return []
    kw = {"message_thread_id": topic_id} if topic_id else {}
    if len(media) == 1:
        item = media[0]
        send = bot.send_video if item.get("type") == "video" else bot.send_photo
        single_kw = dict(kw)
        if caption is not None:
            single_kw["caption"] = caption
            single_kw["parse_mode"] = ParseMode.HTML
        sent = await send(chat_id, item["file_id"], **single_kw)
        return [int(sent.message_id)]
    group = []
    for idx, item in enumerate(media):
        cls = InputMediaVideo if item.get("type") == "video" else InputMediaPhoto
        media_kw = {"media": item["file_id"]}
        if idx == 0 and caption is not None:
            media_kw["caption"] = caption
            media_kw["parse_mode"] = ParseMode.HTML
        group.append(cls(**media_kw))
    sent = await bot.send_media_group(chat_id, group, **kw)
    return [int(m.message_id) for m in sent]


async def _copy_author_media(bot, chat_id: int, source: Message, reply_to_message_id: int, message_thread_id: int | None):
    if not has_dialog_media(source):
        return None
    copy_kwargs = {
        "reply_to_message_id": reply_to_message_id,
        "allow_sending_without_reply": True,
    }
    if message_thread_id:
        copy_kwargs["message_thread_id"] = message_thread_id
    if any(getattr(source, kind, None) for kind in (
        "photo", "video", "animation", "document", "audio", "voice",
    )):
        copy_kwargs["caption"] = ""
    return await source.copy_to(chat_id, **copy_kwargs)


def _own_request(cb: CallbackQuery, request_id: str) -> dict | None:
    entry = get_request_by_id(request_id)
    if not isinstance(entry, dict):
        return None
    payload = entry.get("payload", {}) if isinstance(entry.get("payload"), dict) else {}
    if payload.get("user_id") != (cb.from_user.id if cb.from_user else None):
        return None
    return entry


async def _reject_banned(cb: CallbackQuery, lang: str) -> bool:
    if cb.from_user and is_user_banned(cb.from_user.id):
        await ack(cb, t("user_banned_short", lang), show_alert=True)
        return True
    return False


@router.callback_query(F.data.startswith("usr:modcontact:"))
async def on_contact_moderation(cb: CallbackQuery, state: FSMContext) -> None:
    request_id = cb.data.split(":", 2)[2]
    lang = get_lang(cb.from_user.id if cb.from_user else None)
    if await _reject_banned(cb, lang):
        return
    entry = _own_request(cb, request_id)
    if not entry:
        await cb.answer(t("not_found", lang), show_alert=True)
        return
    await state.set_state(UserFlow.entering_moderation_contact)
    await state.update_data(modcontact_request_id=request_id)
    try:
        await cb.message.answer(
            t("modcontact_prompt", lang, name=plain_html(request_title(entry))),
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )
    except Exception:
        pass
    await ack(cb)


@router.message(UserFlow.entering_moderation_contact)
async def on_moderation_contact_text(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    request_id = str(data.get("modcontact_request_id") or "")
    slug = str(data.get("modcontact_slug") or "")
    user = message.from_user
    if not user or (not request_id and not slug):
        await state.set_state(UserFlow.idle)
        return

    entry = get_request_by_id(request_id) if request_id else None
    if request_id and not isinstance(entry, dict):
        await state.set_state(UserFlow.idle)
        return

    lang = get_lang(user.id)
    if is_user_banned(user.id):
        await state.set_state(UserFlow.idle)
        await message.answer(t("user_banned_short", lang), disable_web_page_preview=True)
        return
    text = telegram_html(message.html_text or message.html_caption or message.text or message.caption or "").strip()
    if not text and not has_dialog_media(message):
        await message.answer(t("dialog_need_text", lang), disable_web_page_preview=True)
        return

    cfg = moderation_config()
    description, plugin, example_media, reason = _question_plugin_context(entry)
    body = t(
        "modcontact_forum", "ru",
        name=plain_html(request_title(entry) if entry else slug),
        sender=user_mention(user.id, user.username),
        description=strip_blockquote_tags(telegram_html(description)),
        reason=reason,
        text=strip_blockquote_tags(text) or t("dialog_media_body", "ru"),
    )
    has_plugin_file = bool(plugin.get("file_id") or file_available(plugin.get("file_path")))
    delivered_ids: list[int] = []
    primary_msg_id: int | None = None
    try:
        if example_media and visible_html_length(body) <= limits.CAPTION:
            try:
                media_ids = await _send_example_media_with_caption(
                    message.bot, cfg["chat_id"], example_media, body, topic_id=cfg["topic_id"],
                )
                if media_ids:
                    delivered_ids.extend(media_ids)
                    primary_msg_id = media_ids[0]
            except Exception:
                logger.warning(
                    "event=modcontact.example_media_failed user_id=%s request_id=%s",
                    user.id, request_id, exc_info=True,
                )
        elif example_media:
            media_ids: list[int] = []
            try:
                media_ids = await _send_example_media_with_caption(
                    message.bot, cfg["chat_id"], example_media, None, topic_id=cfg["topic_id"],
                )
                delivered_ids.extend(media_ids)
            except Exception:
                logger.warning(
                    "event=modcontact.example_media_failed user_id=%s request_id=%s",
                    user.id, request_id, exc_info=True,
                )
            text_kw = {
                "parse_mode": ParseMode.HTML,
                "disable_web_page_preview": True,
                "message_thread_id": cfg["topic_id"],
            }
            if media_ids:
                text_kw["reply_to_message_id"] = media_ids[0]
                text_kw["allow_sending_without_reply"] = True
            text_msg = await message.bot.send_message(cfg["chat_id"], body, **text_kw)
            primary_msg_id = int(text_msg.message_id)
            delivered_ids.append(primary_msg_id)
        if primary_msg_id is None:
            text_msg = await message.bot.send_message(
                cfg["chat_id"], body,
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
                message_thread_id=cfg["topic_id"],
            )
            primary_msg_id = int(text_msg.message_id)
            delivered_ids.append(primary_msg_id)
    except Exception:
        logger.exception("event=modcontact.deliver_failed user_id=%s request_id=%s", user.id, request_id)
        await message.answer(t("modcontact_failed", lang), disable_web_page_preview=True)
        await state.set_state(UserFlow.idle)
        return

    if has_dialog_media(message):
        try:
            copied = await _copy_author_media(
                message.bot, cfg["chat_id"], message,
                primary_msg_id, cfg["topic_id"],
            )
            if copied is not None and getattr(copied, "message_id", None):
                delivered_ids.append(int(copied.message_id))
        except Exception:
            logger.warning(
                "event=modcontact.author_media_failed user_id=%s request_id=%s",
                user.id, request_id, exc_info=True,
            )

    if has_plugin_file:
        try:
            plugin_msg = await send_plugin_document(
                message.bot, cfg["chat_id"], plugin,
                message_thread_id=cfg["topic_id"],
                reply_to_message_id=primary_msg_id,
                allow_sending_without_reply=True,
            )
            if plugin_msg is not None and getattr(plugin_msg, "message_id", None):
                delivered_ids.append(int(plugin_msg.message_id))
        except Exception:
            logger.exception("event=modcontact.plugin_file_failed user_id=%s request_id=%s", user.id, request_id)

    for msg_id in dict.fromkeys(delivered_ids):
        register_dialog_message(
            int(cfg["chat_id"]), int(msg_id),
            peer_id=int(user.id), request_id=str(request_id or slug),
            author_id=int(user.id), admin_id=0,
        )
    try:
        from bot.services.admin_notifications import notify_admins_event

        await notify_admins_event(
            message.bot, "author_replies",
            t("admin_notify_author_reply", "ru",
              name=plain_html(request_title(entry) if entry else slug),
              sender=user_mention(user.id, user.username),
              text=strip_blockquote_tags(text)),
        )
    except Exception:
        logger.exception("event=modcontact.notify_admins_failed user_id=%s", user.id)

    add_audit_event(
        "moderation.author_question",
        actor_id=int(user.id),
        actor=user.username or user.full_name or "",
        request_id=str(request_id or slug),
    )
    await message.answer(t("modcontact_sent", lang), disable_web_page_preview=True)
    await state.set_state(UserFlow.idle)


@router.callback_query(F.data.startswith("usr:modremoved:"))
async def on_contact_moderation_removed(cb: CallbackQuery, state: FSMContext) -> None:
    slug = cb.data.split(":", 2)[2]
    lang = get_lang(cb.from_user.id if cb.from_user else None)
    if await _reject_banned(cb, lang):
        return
    await state.set_state(UserFlow.entering_moderation_contact)
    await state.update_data(modcontact_request_id="", modcontact_slug=slug)
    try:
        await cb.message.answer(
            t("modremoved_prompt", lang, name=plain_html(slug)),
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )
    except Exception:
        pass
    await ack(cb)


@router.callback_query(F.data.startswith("usr:appeal:"))
async def on_request_appeal(cb: CallbackQuery, state: FSMContext) -> None:
    request_id = cb.data.split(":", 2)[2]
    lang = get_lang(cb.from_user.id if cb.from_user else None)
    if await _reject_banned(cb, lang):
        return
    entry = _own_request(cb, request_id)
    if not entry:
        await cb.answer(t("not_found", lang), show_alert=True)
        return
    payload = entry.get("payload", {}) if isinstance(entry.get("payload"), dict) else {}
    if payload.get("is_appeal"):
        await cb.answer(t("appeal_already_used", lang), show_alert=True)
        return
    if entry.get("status") != "rejected":
        await cb.answer(t("not_found", lang), show_alert=True)
        return

    await state.set_state(UserFlow.entering_request_appeal)
    await state.update_data(appeal_request_id=request_id)
    try:
        await cb.message.answer(
            t("appeal_prompt_comment", lang, name=plain_html(request_title(entry))),
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )
    except Exception:
        pass
    await ack(cb)


@router.message(UserFlow.entering_request_appeal)
async def on_request_appeal_text(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    request_id = str(data.get("appeal_request_id") or "")
    user = message.from_user
    if not request_id or not user:
        await state.set_state(UserFlow.idle)
        return

    lang = get_lang(user.id)
    entry = get_request_by_id(request_id)
    if not isinstance(entry, dict) or entry.get("status") != "rejected":
        await state.set_state(UserFlow.idle)
        return

    text = telegram_html(message.html_text or message.text or "").strip()
    if len(strip_blockquote_tags(text)) < _APPEAL_MIN_LEN:
        await message.answer(
            t("appeal_comment_too_short", lang, min=_APPEAL_MIN_LEN),
            disable_web_page_preview=True,
        )
        return

    update_request_payload(request_id, {
        "is_appeal": True,
        "appeal_comment": text,
        "moderation_votes": {},
    })
    update_request_status(request_id, "pending", comment="Апелляция автора")
    entry = get_request_by_id(request_id)

    from bot.routers.user_flow import notify_admins_request

    try:
        await notify_admins_request(message.bot, entry)
    except Exception:
        logger.exception("event=appeal.notify_failed request_id=%s", request_id)

    try:
        from bot.services.admin_notifications import notify_admins_event

        await notify_admins_event(
            message.bot, "appeals",
            t("admin_notify_appeal", "ru",
              name=plain_html(request_title(entry)),
              sender=user_mention(user.id, user.username),
              comment=strip_blockquote_tags(text)),
        )
    except Exception:
        logger.exception("event=appeal.notify_admins_failed request_id=%s", request_id)

    add_audit_event(
        "moderation.appeal_submitted",
        actor_id=int(user.id),
        actor=user.username or user.full_name or "",
        request_id=str(request_id),
    )
    await message.answer(t("appeal_sent", lang), disable_web_page_preview=True)
    await state.set_state(UserFlow.idle)


@router.callback_query(F.data.startswith("dlg:"))
async def on_dialog_moderation_action(cb: CallbackQuery, state: FSMContext) -> None:
    from bot.cache import get_admins_super
    from core.user_store import ban_user

    parts = (cb.data or "").split(":")
    if len(parts) < 4:
        await cb.answer()
        return
    action = parts[1]
    actor = cb.from_user
    if not actor or actor.id not in get_admins_super():
        await cb.answer(t("admin_denied", "ru"), show_alert=True)
        return

    try:
        author_id = int(parts[2])
    except ValueError:
        await cb.answer()
        return
    request_id = ":".join(parts[3:])

    if action == "ban":
        ban_user(author_id, reason="Нарушение в диалоге с модерацией")
        add_audit_event(
            "moderation.author_banned",
            actor_id=actor.id, actor=actor.username or actor.full_name or "",
            request_id=request_id, details={"user_id": author_id},
        )
        await cb.answer(t("dialog_author_banned", "ru"), show_alert=True)
    else:
        await cb.answer()
        return

    try:
        await cb.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
