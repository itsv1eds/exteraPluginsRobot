import asyncio
import logging
from datetime import datetime, timedelta, timezone

from aiogram import F, Router
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from bot.context import get_language
from bot.formatting import plain_html, telegram_html, user_mention
from bot.helpers import ack, blank_and_delete, spawn_background
from bot.keyboards import (
    _back,
    duplicate_features_page_kb,
    duplicate_results_kb,
    duplicate_target_menu_kb,
    moderation_vote_reason_kb,
    moderation_vote_template_kb,
)
from bot.routers.catalog_flow import BOT_USERNAME
from bot.services.audit import add_audit_event
from bot.services.reason_templates import (
    DUP_FEATURE_SCOPES,
    DUP_PAGE_SIZE,
    DUP_QUERY_PROMPTS,
    catalog_duplicate_choices,
    combine_template_reasons,
    duplicate_template_kind,
    feature_duplicate_choices,
    is_duplicate_template,
    normalize_duplicate_targets,
    parse_dup_browse,
    parse_template_numbers,
    selected_templates,
    template_page,
    templates_allowed,
    visible_reason_templates,
)
from bot.services.moderation import (
    can_accept_vote,
    can_vote_in_context,
    clear_pending_vote,
    commit_pending_vote,
    forum_text_with_votes,
    get_pending_vote,
    inline_cards,
    public_vote_counts,
    refresh_forum_vote_keyboard,
    vote_card_caption,
    request_title,
    require_vote_reason,
    start_pending_vote,
    update_pending_vote,
)
from bot.services.admin_notifications import (
    notify_superadmins_if_threshold,
    refresh_admin_notify_messages,
)
from bot.states import UserFlow
from bot.texts import t
from core.catalog import search_plugins_ranked
from core.client_features import list_client_features, search_client_features
from core.request_store import get_all_requests, get_request_by_callback_token, get_request_by_id
from core.user_store import moderation_preferences

router = Router(name="moderation-flow")
logger = logging.getLogger(__name__)

VOTE_PROMPT_TTL = 60
VOTE_REASON_INPUT_TTL = 1200
_prompt_timers: dict[str, asyncio.Task] = {}
_prompt_worker: asyncio.Task | None = None


def _vote_templates(vote: str | None, request_id: str | None = None, lang: str | None = None,
                    user_id: int | None = None) -> list[str]:
    from bot.routers.admin_flow import _load_templates

    entry = get_request_by_id(request_id) if request_id else None
    if request_id and not templates_allowed(entry, check_access=False):
        return []
    prefix = "update_" if isinstance(entry, dict) and entry.get("type") == "update" else ""
    kind = f"{prefix}{'approve' if str(vote) == 'yes' else 'reject'}"
    values = _load_templates(kind) if lang is None else _load_templates(kind, lang=lang)
    return visible_reason_templates(values, kind, user_id) if user_id is not None else values


async def refresh_inline_cards(bot, entry: dict | None, request_id: str, extra: str | None = None) -> None:
    from bot.keyboards import moderation_inline_vote_url_kb

    cards = inline_cards(entry)
    if extra and extra not in cards:
        cards.append(extra)
    if not cards or not entry:
        return
    try:
        bot_username = str((await bot.me()).username or "")
    except Exception:
        logger.warning("event=vote.inline_cards.no_username request_id=%s", request_id)
        return
    yes, no, _ = public_vote_counts(entry)
    text = forum_text_with_votes(entry)
    caption = vote_card_caption(entry)
    markup = moderation_inline_vote_url_kb(bot_username, request_id, yes, no)
    for inline_message_id in cards:
        try:
            await bot.edit_message_text(text, inline_message_id=inline_message_id, parse_mode="HTML",
                                        reply_markup=markup, disable_web_page_preview=True)
        except TelegramBadRequest as exc:
            error = str(exc).lower()
            if "not modified" in error:
                continue
            if "caption" not in error and "no text" not in error:
                logger.info("event=vote.inline_card_skipped request_id=%s error=%s", request_id, exc)
                continue
            try:
                await bot.edit_message_caption(inline_message_id=inline_message_id, caption=caption,
                                               parse_mode="HTML", reply_markup=markup)
            except TelegramBadRequest as caption_exc:
                if "not modified" not in str(caption_exc).lower():
                    logger.info("event=vote.inline_card_skipped request_id=%s error=%s", request_id, caption_exc)
        except Exception:
            logger.warning("event=vote.inline_card_failed request_id=%s", request_id, exc_info=True)


async def _refresh_vote_surfaces(bot, request_id: str, entry: dict, prompt: dict,
                                inline_message_id: str | None) -> None:
    calls = [
        ("prompt", _delete_prompt(bot, prompt)),
        ("forum", refresh_forum_vote_keyboard(bot, entry)),
        ("admin_notifications", refresh_admin_notify_messages(bot, entry)),
        ("threshold_notifications", notify_superadmins_if_threshold(bot, entry)),
    ]
    calls.append(("inline", refresh_inline_cards(bot, entry, request_id, inline_message_id)))
    results = await asyncio.gather(*(call for _, call in calls), return_exceptions=True)
    for (name, _), result in zip(calls, results):
        if isinstance(result, BaseException):
            logger.error(
                "event=vote.refresh_failed request_id=%s surface=%s",
                request_id,
                name,
                exc_info=(type(result), result, result.__traceback__),
            )


def _prompt_text(entry: dict | None, vote: str, lang: str, moderator: str) -> str:
    key = "vote_reason_title" if require_vote_reason() or not templates_allowed(entry) else "vote_reason_title_optional"
    return t(
        key, lang,
        vote=t(f"vote_value_{vote}", lang),
        name=plain_html(request_title(entry)),
        moderator=moderator,
    )


def _timer_key(request_id: str, user_id: int) -> str:
    return f"{request_id}:{user_id}"


def _reason_input_expires_at(now: datetime | None = None) -> str:
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return (current.astimezone(timezone.utc) + timedelta(seconds=VOTE_REASON_INPUT_TTL)).isoformat()


def _pending_vote_remaining(item: dict | None, now: datetime | None = None) -> float:
    if not isinstance(item, dict):
        return 0.0
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    current = current.astimezone(timezone.utc)
    raw_expires_at = item.get("expires_at")
    if raw_expires_at:
        try:
            expires_at = datetime.fromisoformat(str(raw_expires_at))
        except ValueError:
            return 0.0
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        else:
            expires_at = expires_at.astimezone(timezone.utc)
        return max(0.0, (expires_at - current).total_seconds())
    raw_started_at = item.get("started_at")
    if not raw_started_at:
        return 0.0
    try:
        started_at = datetime.fromisoformat(str(raw_started_at))
    except ValueError:
        return 0.0
    if started_at.tzinfo is None:
        started_at = started_at.replace(tzinfo=timezone.utc)
    else:
        started_at = started_at.astimezone(timezone.utc)
    age = (current - started_at).total_seconds()
    return max(0.0, float(VOTE_PROMPT_TTL) - max(0.0, age))


def _pending_vote_is_active(item: dict | None, now: datetime | None = None) -> bool:
    return _pending_vote_remaining(item, now) > 0


async def _leave_vote_reason_state(state: FSMContext) -> None:
    current = await state.get_state()
    states = (
        UserFlow.entering_moderation_vote_reason,
        UserFlow.choosing_moderation_vote_templates,
        UserFlow.entering_duplicate_query,
    )
    if any(current == value or current == value.state for value in states):
        await state.set_state(UserFlow.idle)


def _cancel_prompt_timer(request_id: str, user_id: int) -> None:
    task = _prompt_timers.pop(_timer_key(request_id, user_id), None)
    if task and not task.done():
        task.cancel()


def _schedule_prompt_expiry(bot, request_id: str, user_id: int) -> None:
    _cancel_prompt_timer(request_id, user_id)
    item = get_pending_vote(request_id, user_id)
    if item and item.get("reason_in_progress"):
        return
    remaining = _pending_vote_remaining(item)
    if remaining <= 0:
        return

    async def _expire() -> None:
        try:
            await asyncio.sleep(remaining)
            item = get_pending_vote(request_id, int(user_id))
            if not item or _pending_vote_is_active(item):
                return
            await _delete_prompt(bot, item)
            clear_pending_vote(request_id, int(user_id))
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("vote prompt expiry failed request_id=%s user_id=%s", request_id, user_id)
        finally:
            _prompt_timers.pop(_timer_key(request_id, user_id), None)

    try:
        _prompt_timers[_timer_key(request_id, user_id)] = asyncio.create_task(_expire())
    except RuntimeError:
        pass


async def expire_pending_vote_prompts(bot) -> int:
    expired = 0
    for entry in get_all_requests():
        if entry.get("history_only"):
            continue
        payload = entry.get("payload") if isinstance(entry.get("payload"), dict) else {}
        pending = payload.get("moderation_pending_votes") if isinstance(payload, dict) else None
        if not isinstance(pending, dict):
            continue
        request_id = str(entry.get("id") or "")
        if not request_id:
            continue
        for raw_user_id, item in list(pending.items()):
            try:
                user_id = int(raw_user_id)
            except (TypeError, ValueError):
                continue
            if _pending_vote_is_active(item):
                continue
            _cancel_prompt_timer(request_id, user_id)
            await _delete_prompt(bot, item)
            clear_pending_vote(request_id, user_id)
            expired += 1
    return expired


async def _prompt_cleanup_worker(bot) -> None:
    while True:
        try:
            await expire_pending_vote_prompts(bot)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("event=vote_prompt.cleanup_failed")
        await asyncio.sleep(5)


def start_vote_prompt_worker(bot) -> None:
    global _prompt_worker
    if _prompt_worker and not _prompt_worker.done():
        return
    _prompt_worker = asyncio.create_task(_prompt_cleanup_worker(bot))


async def stop_vote_prompt_worker() -> None:
    global _prompt_worker
    task = _prompt_worker
    _prompt_worker = None
    if not task:
        return
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


async def _delete_prompt(bot, item: dict | None) -> None:
    if not isinstance(item, dict):
        return
    chat_id = int(item.get("prompt_chat_id") or 0)
    message_id = int(item.get("prompt_message_id") or 0)
    if not chat_id or not message_id:
        return
    await blank_and_delete(bot, chat_id, message_id)


_DUP_FEATURE_SCOPES = DUP_FEATURE_SCOPES
_DUP_PAGE_SIZE = DUP_PAGE_SIZE
_DUP_QUERY_PROMPTS = DUP_QUERY_PROMPTS


def _request_token(request_id: str, fallback: str = "") -> str:
    try:
        from bot import keyboards

        return keyboards.request_callback_token(request_id)
    except Exception:
        return fallback or request_id


async def _edit_prompt_text(
    message: Message,
    text: str,
    reply_markup: InlineKeyboardMarkup | None = None,
) -> None:
    try:
        await message.edit_text(
            text,
            parse_mode=ParseMode.HTML,
            reply_markup=reply_markup,
            disable_web_page_preview=True,
        )
    except TelegramBadRequest as exc:
        if "message is not modified" not in str(exc).lower() and "message_not_modified" not in str(exc).lower():
            raise


def _duplicate_kind_for_index(templates: list[str], dup_idx: int | None) -> str:
    if dup_idx is not None and 0 <= dup_idx < len(templates):
        return duplicate_template_kind(templates[dup_idx]) or "both"
    return "both"


def _duplicate_title_key(kind: str) -> str:
    if kind == "plugin":
        return "dup_picker_title_plugin"
    if kind == "feature":
        return "dup_picker_title_feature"
    return "dup_picker_title"


def _duplicate_targets_for(dup_targets: dict | None, idx: int | None) -> list[str]:
    if not isinstance(dup_targets, dict) or idx is None:
        return []
    raw = dup_targets.get(str(idx))
    if raw is None:
        raw = dup_targets.get(idx)
    return normalize_duplicate_targets(raw)


def _format_targets_inline(targets: list[str]) -> str:
    return ", ".join(telegram_html(entry) for entry in targets)


async def _render_duplicate_menu(
    message: Message,
    state: FSMContext,
    request_id: str,
    user_id: int,
    lang: str,
    token_fallback: str = "",
) -> None:
    token = _request_token(request_id, token_fallback)
    update_pending_vote(
        request_id,
        user_id,
        reason_in_progress=True,
        reason_mode="duplicate_menu",
        expires_at=_reason_input_expires_at(),
    )
    item = get_pending_vote(request_id, user_id) or {}
    templates = _vote_templates(item.get("vote"), request_id, "ru", user_id)
    dup_idx = _resolve_duplicate_index(item, request_id, user_id)
    kind = _duplicate_kind_for_index(templates, dup_idx)
    targets = _duplicate_targets_for(item.get("duplicate_targets"), dup_idx)
    text = t(_duplicate_title_key(kind), lang)
    if targets:
        text += "\n\n" + t("dup_current_target", lang, target=_format_targets_inline(targets))
    await state.set_state(UserFlow.choosing_moderation_vote_templates)
    await state.update_data(
        moderation_vote_request_id=request_id,
        moderation_vote_request_token=token,
        moderation_vote_prompt_message_id=message.message_id,
        moderation_vote_prompt_chat_id=message.chat.id,
        dup_mode=None,
        dup_view="menu",
    )
    await _edit_prompt_text(
        message,
        text,
        duplicate_target_menu_kb(user_id, token, lang=lang, kind=kind, selected_count=len(targets)),
    )


async def _render_vote_templates(message: Message, state: FSMContext, request_id: str, user_id: int,
                                 item: dict, lang: str, page: int = 0) -> None:
    templates = _vote_templates(item.get("vote"), request_id, lang, user_id)
    body, _, page, total = template_page(templates, page)
    selected = selected_templates(item.get("template_selected"), len(templates))
    mode = moderation_preferences(user_id)["template_input"]
    moderator = user_mention(user_id, str(item.get("username") or ""))
    text = t("vote_reason_pick_tpl", lang, moderator=moderator) + "\n" + body
    text += "\n\n" + t("reason_templates_page", lang, page=page + 1, total=total)
    if selected:
        text += "\n" + t("reason_templates_selected", lang, numbers=", ".join(str(index + 1) for index in selected))
    dup_targets = item.get("duplicate_targets") if isinstance(item.get("duplicate_targets"), dict) else {}
    target_lines = [
        t("dup_current_target", lang, target=_format_targets_inline(targets))
        for index in selected
        if (targets := _duplicate_targets_for(dup_targets, index))
    ]
    if target_lines:
        text += "\n" + "\n".join(target_lines)
    text += "\n\n" + t(f"vote_reason_template_hint_{mode}", lang)
    update_pending_vote(
        request_id,
        user_id,
        reason_in_progress=True,
        reason_mode="templates",
        template_page=page,
        expires_at=_reason_input_expires_at(),
    )
    await state.set_state(UserFlow.choosing_moderation_vote_templates)
    await state.update_data(moderation_vote_request_id=request_id,
                            moderation_vote_prompt_message_id=message.message_id,
                            moderation_vote_prompt_chat_id=message.chat.id,
                            dup_mode=None)
    await _edit_prompt_text(
        message,
        text,
        moderation_vote_template_kb(
            request_id, user_id, templates, lang=lang, page=page, selected=selected, mode=mode,
        ),
    )


async def cancel_vote_input(bot, state: FSMContext, user_id: int) -> None:
    current = await state.get_state()
    states = (
        UserFlow.entering_moderation_vote_reason,
        UserFlow.choosing_moderation_vote_templates,
        UserFlow.entering_duplicate_query,
    )
    if not any(current == value or current == value.state for value in states):
        return
    data = await state.get_data()
    request_id = str(data.get("moderation_vote_request_id") or "")
    if request_id:
        item = get_pending_vote(request_id, user_id)
        _cancel_prompt_timer(request_id, user_id)
        clear_pending_vote(request_id, user_id)
        await _delete_prompt(bot, item)


async def start_vote_prompt(
    bot,
    request_id: str,
    user_id: int,
    username: str,
    name: str,
    vote: str,
    lang: str,
    target_chat_id: int,
    *,
    message_thread_id: int | None = None,
    public: bool = False,
) -> bool:
    previous = get_pending_vote(request_id, user_id)
    if previous:
        await _delete_prompt(bot, previous)

    entry = start_pending_vote(request_id, user_id, username, name, vote, public=public)
    if not entry:
        return False
    stored_pending = get_pending_vote(request_id, user_id) or {}

    thread_kwargs = {}
    if message_thread_id:
        thread_kwargs["message_thread_id"] = int(message_thread_id)
    try:
        prompt = await bot.send_message(
            int(target_chat_id),
            _prompt_text(entry, vote, lang, user_mention(user_id, username)),
            parse_mode=ParseMode.HTML,
            reply_markup=moderation_vote_reason_kb(
                request_id,
                user_id,
                anonymous=bool(stored_pending.get("anonymous")),
                has_templates=bool(_vote_templates(vote, request_id, lang, user_id)),
                allow_no_reason=not require_vote_reason() and templates_allowed(entry),
                lang=lang,
            ),
            disable_web_page_preview=True,
            **thread_kwargs,
        )
    except Exception:
        clear_pending_vote(request_id, user_id)
        logger.exception(
            "vote prompt send failed request_id=%s user_id=%s chat_id=%s",
            request_id,
            user_id,
            target_chat_id,
        )
        return False

    updated = update_pending_vote(
        request_id,
        user_id,
        prompt_chat_id=int(prompt.chat.id),
        prompt_message_id=int(prompt.message_id),
    )
    if not updated:
        await _delete_prompt(bot, {
            "prompt_chat_id": int(prompt.chat.id),
            "prompt_message_id": int(prompt.message_id),
        })
        return False
    _schedule_prompt_expiry(bot, request_id, user_id)
    return True


async def _finish_vote(bot, request_id: str, user_id: int, reason: str, cb: CallbackQuery | None = None) -> bool:
    item = get_pending_vote(request_id, user_id)
    if not item:
        return False
    if not _pending_vote_is_active(item):
        _cancel_prompt_timer(request_id, int(user_id))
        clear_pending_vote(request_id, user_id)
        await _delete_prompt(bot, item)
        return False
    if not can_accept_vote(get_request_by_id(request_id)):
        _cancel_prompt_timer(request_id, int(user_id))
        clear_pending_vote(request_id, user_id)
        await _delete_prompt(bot, item)
        return False
    _cancel_prompt_timer(request_id, int(user_id))
    entry = commit_pending_vote(request_id, user_id, reason)
    if not entry:
        return False
    add_audit_event(
        "moderation.vote",
        actor_id=int(user_id),
        actor=str(item.get("username") or item.get("name") or ""),
        request_id=request_id,
        details={"vote": item.get("vote"), "anonymous": bool(item.get("anonymous")), "reason": reason,
                 "public": bool(item.get("public"))},
    )
    spawn_background(_refresh_vote_surfaces(
        bot,
        request_id,
        entry,
        item,
        cb.inline_message_id if cb is not None else None,
    ))
    return True


@router.callback_query(F.data.startswith("modvote:"))
async def on_moderation_vote(cb: CallbackQuery, state: FSMContext) -> None:
    parts = (cb.data or "").split(":", 2)
    if len(parts) != 3 or parts[1] not in {"yes", "no"}:
        await cb.answer()
        return

    vote = parts[1]
    request_token = parts[2]
    chat_id = cb.message.chat.id if cb.message and cb.message.chat else None
    user = cb.from_user
    if not user:
        await cb.answer()
        return
    entry = get_request_by_callback_token(request_token)
    if not entry:
        await cb.answer(t("not_found", "ru"), show_alert=True)
        return
    request_id = str(entry.get("id") or "")
    if not request_id:
        await cb.answer(t("not_found", "ru"), show_alert=True)
        return
    if not can_accept_vote(entry):
        await cb.answer(t("vote_expired", "ru"), show_alert=True)
        return
    from_inline_card = bool(cb.inline_message_id)
    moderator = can_vote_in_context(user.id if user else None, chat_id)
    if not from_inline_card and not moderator:
        await cb.answer(t("admin_denied", "ru"), show_alert=True)
        return

    lang = await get_language(cb, state)
    name = (user.full_name if user else "") or ""
    username = (user.username if user else "") or ""
    target_chat = chat_id or (user.id if user else None)
    if not target_chat:
        await cb.answer()
        return
    thread_id = getattr(cb.message, "message_thread_id", None) if cb.message else None
    ok = await start_vote_prompt(
        cb.bot,
        request_id,
        int(user.id),
        username,
        name,
        vote,
        lang,
        int(target_chat),
        message_thread_id=int(thread_id) if thread_id else None,
        public=not moderator,
    )
    if not ok:
        await cb.answer(t("vote_expired", lang), show_alert=True)
        return
    try:
        await cb.answer()
    except Exception:
        pass


@router.callback_query(F.data.startswith("mvr:"))
async def on_vote_reason_action(cb: CallbackQuery, state: FSMContext) -> None:
    parts = (cb.data or "").split(":")
    if len(parts) < 4:
        await cb.answer()
        return
    action = parts[1]
    user = cb.from_user
    if not user:
        await cb.answer()
        return
    lang = await get_language(cb, state)
    try:
        owner_id = int(parts[2])
    except ValueError:
        await cb.answer()
        return

    if action in {"t", "p"}:
        if len(parts) < 5:
            await cb.answer()
            return
        tpl_idx_raw, request_token = parts[3], ":".join(parts[4:])
    else:
        tpl_idx_raw, request_token = "", ":".join(parts[3:])

    entry = get_request_by_callback_token(request_token)
    request_id = str(entry.get("id") or "") if entry else ""
    if not request_id:
        await _leave_vote_reason_state(state)
        await cb.answer(t("vote_expired", lang), show_alert=True)
        return

    if int(user.id) != owner_id:
        owner = get_pending_vote(request_id, owner_id) or {}
        owner_name = str(owner.get("username") or "").strip()
        owner_label = f"@{owner_name}" if owner_name else (str(owner.get("name") or "").strip() or str(owner_id))
        await cb.answer(t("vote_not_yours", lang, moderator=owner_label), show_alert=True)
        return

    allowed = templates_allowed(entry)
    template_actions = {"tpl", "t", "p", "go", "clear"}
    if action in template_actions | {"none"} and not allowed:
        if cb.message:
            try:
                await cb.message.edit_reply_markup(reply_markup=moderation_vote_reason_kb(
                    request_id, owner_id, lang=lang,
                ))
            except Exception:
                pass
        await cb.answer(t("reason_templates_forbidden", lang), show_alert=True)
        return
    prefs = moderation_preferences(owner_id)
    if action in template_actions and not prefs["show_templates"]:
        await cb.answer(t("vote_reason_templates_hidden", lang), show_alert=True)
        return

    item = get_pending_vote(request_id, int(user.id))
    if not item or not _pending_vote_is_active(item):
        await _leave_vote_reason_state(state)
        if item:
            _cancel_prompt_timer(request_id, int(user.id))
            clear_pending_vote(request_id, int(user.id))
            await _delete_prompt(cb.bot, item)
        await cb.answer(t("vote_timeout", lang), show_alert=True)
        if not item and cb.message:
            try:
                await blank_and_delete(cb.bot, cb.message.chat.id, cb.message.message_id)
            except Exception:
                pass
        return

    if cb.message and item.get("prompt_message_id") and (
        cb.message.message_id != item["prompt_message_id"] or cb.message.chat.id != item.get("prompt_chat_id")
    ):
        await cb.answer(t("vote_expired", lang), show_alert=True)
        return

    if action == "cancel":
        _cancel_prompt_timer(request_id, int(user.id))
        await _delete_prompt(cb.bot, item)
        clear_pending_vote(request_id, int(user.id))
        await _leave_vote_reason_state(state)
        await cb.answer(t("vote_cancelled", lang), show_alert=True)
        return

    if action == "anon":
        new_value = not bool(item.get("anonymous"))
        update_pending_vote(request_id, int(user.id), anonymous=new_value)
        if item.get("reason_mode") == "templates" and prefs["show_templates"] and allowed:
            await _render_vote_templates(cb.message, state, request_id, owner_id, item, lang, item.get("template_page", 0))
        else:
            try:
                await cb.message.edit_reply_markup(reply_markup=moderation_vote_reason_kb(
                    request_id,
                    owner_id,
                    anonymous=new_value,
                    has_templates=bool(_vote_templates(item.get("vote"), request_id, lang, owner_id)),
                    allow_no_reason=not require_vote_reason() and allowed,
                    lang=lang,
                ))
            except Exception:
                pass
        _schedule_prompt_expiry(cb.bot, request_id, int(user.id))
        await cb.answer(t("vote_anon_on_alert" if new_value else "vote_anon_off_alert", lang))
        return

    if action in {"tpl", "p"}:
        templates = _vote_templates(item.get("vote"), request_id, "ru", owner_id)
        if not templates:
            await cb.answer(t("admin_rejtpl_empty", lang), show_alert=True)
            return
        _cancel_prompt_timer(request_id, int(user.id))
        try:
            page = int(tpl_idx_raw) if action == "p" else 0
        except ValueError:
            await cb.answer(t("vote_expired", lang), show_alert=True)
            return
        if action == "p" and item.get("template_options") != templates:
            await cb.answer(t("reason_templates_changed", lang), show_alert=True)
            return
        selected = selected_templates(item.get("template_selected"), len(templates)) if item.get("template_options") == templates else []
        dup_targets = dict(item.get("duplicate_targets") or {}) if item.get("template_options") == templates else {}
        update_pending_vote(
            request_id, owner_id,
            template_options=templates, template_selected=selected, duplicate_targets=dup_targets,
        )
        item = get_pending_vote(request_id, owner_id) or item
        await _render_vote_templates(cb.message, state, request_id, owner_id, item, lang, page)
        await cb.answer()
        return

    if action == "back":
        update_pending_vote(
            request_id, int(user.id), reason_in_progress=False,
            reason_mode=None,
            started_at=datetime.now(timezone.utc).isoformat(),
            expires_at=None,
        )
        await _leave_vote_reason_state(state)
        entry = get_request_by_id(request_id)
        try:
            await cb.message.edit_text(
                _prompt_text(entry, str(item.get("vote") or "no"), lang,
                             user_mention(user.id, user.username or "")),
                parse_mode=ParseMode.HTML,
                reply_markup=moderation_vote_reason_kb(
                    request_id,
                    owner_id,
                    anonymous=bool(item.get("anonymous")),
                    has_templates=bool(_vote_templates(item.get("vote"), request_id, lang, owner_id)),
                    allow_no_reason=not require_vote_reason() and allowed,
                    lang=lang,
                ),
            )
        except Exception:
            pass
        _schedule_prompt_expiry(cb.bot, request_id, int(user.id))
        await cb.answer()
        return

    if action in {"t", "go", "clear"}:
        templates = _vote_templates(item.get("vote"), request_id, "ru", owner_id)
        if item.get("template_options") != templates:
            await cb.answer(t("reason_templates_changed", lang), show_alert=True)
            return
        selected = selected_templates(item.get("template_selected"), len(templates))
        dup_targets = dict(item.get("duplicate_targets") or {}) if isinstance(item.get("duplicate_targets"), dict) else {}
        if action == "go":
            if not selected:
                await cb.answer(t("vote_reason_templates_empty", lang), show_alert=True)
                return
            missing_idx = next(
                (idx for idx in selected if is_duplicate_template(templates[idx]) and not _duplicate_targets_for(dup_targets, idx)),
                None,
            )
            if missing_idx is not None:
                update_pending_vote(request_id, owner_id, duplicate_index=missing_idx)
                if cb.message:
                    await _render_duplicate_menu(cb.message, state, request_id, owner_id, lang, request_token)
                await cb.answer(t("dup_target_required", lang), show_alert=True)
                return
            reason = combine_template_reasons(
                _vote_templates(item.get("vote"), request_id, lang, owner_id),
                selected,
                duplicate_targets=dup_targets,
            )
            ok = await _finish_vote(cb.bot, request_id, owner_id, reason, cb)
            await _leave_vote_reason_state(state)
            await cb.answer(t("vote_saved" if ok else "vote_expired", lang), show_alert=True)
            return
        if action == "clear":
            selected = []
            dup_targets = {}
            update_pending_vote(
                request_id, owner_id,
                template_selected=selected, duplicate_targets=dup_targets, duplicate_index=None,
            )
        else:
            if prefs["template_input"] != "buttons":
                await cb.answer(t("vote_reason_numbers_invalid", lang, count=len(templates)), show_alert=True)
                return
            try:
                idx = int(tpl_idx_raw)
            except ValueError:
                await cb.answer()
                return
            if not 0 <= idx < len(templates):
                await cb.answer(t("vote_expired", lang), show_alert=True)
                return
            if idx in selected:
                selected.remove(idx)
                dup_targets.pop(str(idx), None)
                dup_idx = None if item.get("duplicate_index") == idx else item.get("duplicate_index")
                update_pending_vote(
                    request_id, owner_id,
                    template_selected=selected, duplicate_targets=dup_targets, duplicate_index=dup_idx,
                )
            else:
                selected.append(idx)
                if is_duplicate_template(templates[idx]) and not _duplicate_targets_for(dup_targets, idx):
                    update_pending_vote(
                        request_id, owner_id,
                        template_selected=selected, duplicate_targets=dup_targets, duplicate_index=idx,
                    )
                    if cb.message:
                        await _render_duplicate_menu(cb.message, state, request_id, owner_id, lang, request_token)
                    await cb.answer()
                    return
                update_pending_vote(request_id, owner_id, template_selected=selected, duplicate_targets=dup_targets)
        item = get_pending_vote(request_id, owner_id) or item
        await _render_vote_templates(cb.message, state, request_id, owner_id, item, lang, item.get("template_page", 0))
        await cb.answer()
        return

    if action == "none":
        if require_vote_reason():
            await cb.answer(t("vote_expired", lang), show_alert=True)
            return
        ok = await _finish_vote(cb.bot, request_id, int(user.id), "", cb)
        await _leave_vote_reason_state(state)
        await cb.answer(t("vote_saved" if ok else "vote_expired", lang), show_alert=True)
        return

    if action == "own":
        _cancel_prompt_timer(request_id, int(user.id))
        update_pending_vote(
            request_id,
            int(user.id),
            reason_in_progress=True,
            reason_mode="own",
            expires_at=_reason_input_expires_at(),
        )
        entry = get_request_by_id(request_id)
        try:
            await cb.message.edit_text(
                t(
                    "vote_reason_own_prompt", lang,
                    moderator=user_mention(user.id, user.username or ""),
                    vote=t(f"vote_value_{item.get('vote') or 'no'}", lang),
                    name=plain_html(request_title(entry)),
                ),
                parse_mode=ParseMode.HTML,
                reply_markup=moderation_vote_reason_kb(
                    request_id,
                    owner_id,
                    anonymous=bool(item.get("anonymous")),
                    has_templates=bool(_vote_templates(item.get("vote"), request_id, lang, owner_id)),
                    allow_no_reason=not require_vote_reason() and allowed,
                    lang=lang,
                ),
            )
        except Exception:
            pass
        await state.set_state(UserFlow.entering_moderation_vote_reason)
        await state.update_data(
            moderation_vote_request_id=request_id,
            moderation_vote_inline_message_id=cb.inline_message_id or "",
            moderation_vote_prompt_message_id=cb.message.message_id if cb.message else 0,
        )
        _schedule_prompt_expiry(cb.bot, request_id, int(user.id))
        await cb.answer(t("vote_reason_enter_own", lang), show_alert=True)
        return

    await cb.answer()


@router.message(UserFlow.choosing_moderation_vote_templates)
async def on_vote_template_numbers(message: Message, state: FSMContext) -> None:
    if not message.from_user or (message.text or "").lstrip().startswith("/"):
        return
    data = await state.get_data()
    request_id = str(data.get("moderation_vote_request_id") or "")
    user_id = message.from_user.id
    item = get_pending_vote(request_id, user_id) if request_id else None
    if not item or not _pending_vote_is_active(item) or item.get("reason_mode") != "templates":
        await _leave_vote_reason_state(state)
        return
    prompt_id = int(item.get("prompt_message_id") or data.get("moderation_vote_prompt_message_id") or 0)
    prompt_chat = int(item.get("prompt_chat_id") or data.get("moderation_vote_prompt_chat_id") or 0)
    if not prompt_id or (prompt_chat and prompt_chat != message.chat.id):
        return
    reply = message.reply_to_message
    if reply and reply.message_id != prompt_id:
        return
    if message.chat.type != "private" and not reply:
        return
    lang = await get_language(message, state)
    entry = get_request_by_id(request_id)
    if not can_accept_vote(entry):
        await _leave_vote_reason_state(state)
        return
    if not templates_allowed(entry):
        await message.answer(t("reason_templates_forbidden", lang))
        await _leave_vote_reason_state(state)
        return
    prefs = moderation_preferences(user_id)
    if not prefs["show_templates"] or prefs["template_input"] != "reply":
        return
    templates = _vote_templates(item.get("vote"), request_id, "ru", user_id)
    if item.get("template_options") != templates:
        await message.answer(t("reason_templates_changed", lang))
        return
    try:
        selected = parse_template_numbers(message.text, len(templates))
    except ValueError:
        await message.answer(t("vote_reason_numbers_invalid", lang, count=len(templates)))
        return
    dup_targets = {
        key: value
        for key, value in (item.get("duplicate_targets") or {}).items()
        if str(key).isdigit() and int(key) in selected
    } if isinstance(item.get("duplicate_targets"), dict) else {}
    update_pending_vote(request_id, user_id, template_selected=selected, duplicate_targets=dup_targets)
    item = get_pending_vote(request_id, user_id) or item
    prompt = reply or message.model_copy(update={"message_id": prompt_id})
    await _render_vote_templates(prompt.as_(message.bot), state, request_id, user_id, item, lang, item.get("template_page", 0))
    try:
        await message.delete()
    except Exception:
        pass


@router.message(UserFlow.entering_moderation_vote_reason)
async def on_moderation_vote_reason(message: Message, state: FSMContext) -> None:
    if (message.text or message.caption or "").lstrip().startswith("/"):
        return
    data = await state.get_data()
    request_id = str(data.get("moderation_vote_request_id") or "")
    user = message.from_user
    if not request_id or not user:
        await _leave_vote_reason_state(state)
        return

    item = get_pending_vote(request_id, int(user.id))
    if not item or not _pending_vote_is_active(item):
        if item:
            _cancel_prompt_timer(request_id, int(user.id))
            clear_pending_vote(request_id, int(user.id))
            await _delete_prompt(message.bot, item)
        await _leave_vote_reason_state(state)
        return

    prompt_id = int(data.get("moderation_vote_prompt_message_id") or 0)
    reply_to = message.reply_to_message
    if prompt_id and message.chat.type != "private":
        if not reply_to or int(reply_to.message_id) != prompt_id:
            return

    text = telegram_html(message.html_text or message.text or "").strip()
    if not text:
        return

    ok = await _finish_vote(message.bot, request_id, int(user.id), text)
    await _leave_vote_reason_state(state)
    if ok:
        try:
            await message.delete()
        except Exception:
            pass


def _parse_dup_browse(parts: list[str]) -> tuple[str, int, int, str] | None:
    return parse_dup_browse(parts, get_request_by_callback_token)


async def _validate_duplicate_callback(
    cb: CallbackQuery,
    state: FSMContext,
    owner_id: int,
    request_token: str,
    lang: str,
) -> tuple[str, dict] | None:
    user = cb.from_user
    if not user:
        await cb.answer()
        return None
    entry = get_request_by_callback_token(request_token)
    request_id = str(entry.get("id") or "") if entry else ""
    if not request_id:
        await _leave_vote_reason_state(state)
        await cb.answer(t("vote_expired", lang), show_alert=True)
        return None
    if int(user.id) != owner_id:
        owner = get_pending_vote(request_id, owner_id) or {}
        owner_name = str(owner.get("username") or "").strip()
        owner_label = f"@{owner_name}" if owner_name else (str(owner.get("name") or "").strip() or str(owner_id))
        await cb.answer(t("vote_not_yours", lang, moderator=owner_label), show_alert=True)
        return None
    if not templates_allowed(entry):
        if cb.message:
            try:
                await cb.message.edit_reply_markup(reply_markup=moderation_vote_reason_kb(
                    request_id, owner_id, lang=lang,
                ))
            except Exception:
                pass
        await cb.answer(t("reason_templates_forbidden", lang), show_alert=True)
        return None
    prefs = moderation_preferences(owner_id)
    if not prefs["show_templates"]:
        await cb.answer(t("vote_reason_templates_hidden", lang), show_alert=True)
        return None
    item = get_pending_vote(request_id, int(user.id))
    if not item or not _pending_vote_is_active(item):
        await _leave_vote_reason_state(state)
        if item:
            _cancel_prompt_timer(request_id, int(user.id))
            clear_pending_vote(request_id, int(user.id))
            await _delete_prompt(cb.bot, item)
        await cb.answer(t("vote_timeout", lang), show_alert=True)
        if not item and cb.message:
            try:
                await blank_and_delete(cb.bot, cb.message.chat.id, cb.message.message_id)
            except Exception:
                pass
        return None
    if cb.message and item.get("prompt_message_id") and (
        cb.message.message_id != item["prompt_message_id"] or cb.message.chat.id != item.get("prompt_chat_id")
    ):
        await cb.answer(t("vote_expired", lang), show_alert=True)
        return None
    return request_id, item


def _resolve_duplicate_index(item: dict, request_id: str, owner_id: int) -> int | None:
    templates = _vote_templates(item.get("vote"), request_id, "ru", owner_id)
    dup_idx = item.get("duplicate_index")
    if isinstance(dup_idx, int) and not isinstance(dup_idx, bool) and 0 <= dup_idx < len(templates):
        return dup_idx
    selected = selected_templates(item.get("template_selected"), len(templates))
    dup_targets = item.get("duplicate_targets") if isinstance(item.get("duplicate_targets"), dict) else {}
    return next(
        (idx for idx in selected if is_duplicate_template(templates[idx]) and not _duplicate_targets_for(dup_targets, idx)),
        None,
    )


@router.callback_query(F.data.startswith("mvd:"))
async def on_duplicate_action(cb: CallbackQuery, state: FSMContext) -> None:
    parts = (cb.data or "").split(":")
    if len(parts) < 4:
        await cb.answer()
        return
    action = parts[1]
    lang = await get_language(cb, state)

    if action == "f":
        parsed = _parse_dup_browse(parts)
        if not parsed:
            await cb.answer()
            return
        scope, page, owner_id, request_token = parsed
        ctx = await _validate_duplicate_callback(cb, state, owner_id, request_token, lang)
        if not ctx:
            return
        request_id, item = ctx
        templates = _vote_templates(item.get("vote"), request_id, "ru", owner_id)
        dup_idx = _resolve_duplicate_index(item, request_id, owner_id)
        if _duplicate_kind_for_index(templates, dup_idx) not in {"feature", "both"}:
            if cb.message:
                await _render_duplicate_menu(cb.message, state, request_id, owner_id, lang, request_token)
            await cb.answer()
            return
        client, hidden_only, section_key = _DUP_FEATURE_SCOPES[scope]
        page = max(0, page)
        items, total = list_client_features(
            client=client, hidden_only=hidden_only, offset=page * _DUP_PAGE_SIZE, limit=_DUP_PAGE_SIZE,
        )
        total_pages = max(1, (total + _DUP_PAGE_SIZE - 1) // _DUP_PAGE_SIZE)
        if page >= total_pages and total > 0:
            page = total_pages - 1
            items, total = list_client_features(
                client=client, hidden_only=hidden_only, offset=page * _DUP_PAGE_SIZE, limit=_DUP_PAGE_SIZE,
            )
        choices = feature_duplicate_choices(items, lang)
        targets = _duplicate_targets_for(item.get("duplicate_targets"), dup_idx)
        selected_indices = {i for i, (_, target_html) in enumerate(choices) if str(target_html).strip() in targets}
        token = _request_token(request_id, request_token)
        update_pending_vote(
            request_id, owner_id,
            reason_in_progress=True, reason_mode="duplicate_browse", duplicate_choices=choices,
            expires_at=_reason_input_expires_at(),
        )
        await state.set_state(UserFlow.choosing_moderation_vote_templates)
        await state.update_data(
            moderation_vote_request_id=request_id,
            moderation_vote_request_token=token,
            moderation_vote_prompt_message_id=cb.message.message_id if cb.message else 0,
            moderation_vote_prompt_chat_id=cb.message.chat.id if cb.message else 0,
            dup_mode=None,
            dup_view="browse",
            dup_browse_scope=scope,
            dup_browse_page=page,
            dup_browse_total=total,
            dup_browse_total_pages=total_pages,
        )
        if cb.message:
            await _edit_prompt_text(
                cb.message,
                t("dup_browse_title", lang, section=t(section_key, lang), count=total),
                duplicate_features_page_kb(
                    [label for label, _ in choices],
                    page, total_pages, scope, owner_id, token, lang=lang,
                    selected_indices=selected_indices, selected_count=len(targets),
                ),
            )
        await cb.answer()
        return

    if action == "pick":
        if len(parts) < 5:
            await cb.answer()
            return
        try:
            idx = int(parts[2])
            owner_id = int(parts[3])
        except ValueError:
            await cb.answer()
            return
        request_token = ":".join(parts[4:])
        ctx = await _validate_duplicate_callback(cb, state, owner_id, request_token, lang)
        if not ctx:
            return
        request_id, item = ctx
        choices = item.get("duplicate_choices") if isinstance(item.get("duplicate_choices"), list) else []
        if not 0 <= idx < len(choices):
            await cb.answer(t("vote_expired", lang), show_alert=True)
            return
        dup_idx = _resolve_duplicate_index(item, request_id, owner_id)
        if dup_idx is None:
            await cb.answer(t("vote_expired", lang), show_alert=True)
            return
        target_html = str(choices[idx][1]).strip()
        dup_targets = dict(item.get("duplicate_targets") or {}) if isinstance(item.get("duplicate_targets"), dict) else {}
        targets = _duplicate_targets_for(dup_targets, dup_idx)
        if target_html in targets:
            targets = [entry for entry in targets if entry != target_html]
            feedback_key = "dup_target_removed"
        else:
            targets.append(target_html)
            feedback_key = "dup_target_selected"
        if targets:
            dup_targets[str(dup_idx)] = targets
        else:
            dup_targets.pop(str(dup_idx), None)
        update_pending_vote(
            request_id, owner_id,
            duplicate_targets=dup_targets, duplicate_index=dup_idx,
        )
        selected_indices = {i for i, (_, item_html) in enumerate(choices) if str(item_html).strip() in targets}
        data = await state.get_data()
        dup_view = data.get("dup_view")
        token = _request_token(request_id, request_token)
        if cb.message:
            if dup_view == "browse" and data.get("dup_browse_scope") in _DUP_FEATURE_SCOPES:
                scope = str(data["dup_browse_scope"])
                page = int(data.get("dup_browse_page") or 0)
                total = int(data.get("dup_browse_total") or len(choices))
                total_pages = int(data.get("dup_browse_total_pages") or 1)
                _, _, section_key = _DUP_FEATURE_SCOPES[scope]
                await _edit_prompt_text(
                    cb.message,
                    t("dup_browse_title", lang, section=t(section_key, lang), count=total),
                    duplicate_features_page_kb(
                        [label for label, _ in choices],
                        page, total_pages, scope, owner_id, token, lang=lang,
                        selected_indices=selected_indices, selected_count=len(targets),
                    ),
                )
            elif dup_view == "results":
                search_mode = data.get("dup_last_search_mode") or "catalog"
                search_cb = f"mvd:fs:{owner_id}:{token}" if search_mode == "feature" else f"mvd:cat:{owner_id}:{token}"
                await _edit_prompt_text(
                    cb.message,
                    t("dup_search_results", lang, count=len(choices)),
                    duplicate_results_kb(
                        [label for label, _ in choices],
                        owner_id, token, search_cb, lang=lang,
                        selected_indices=selected_indices, selected_count=len(targets),
                    ),
                )
            else:
                await _render_duplicate_menu(cb.message, state, request_id, owner_id, lang, request_token)
        await ack(cb, t(feedback_key, lang))
        return

    try:
        owner_id = int(parts[2])
    except ValueError:
        await cb.answer()
        return
    request_token = ":".join(parts[3:])
    ctx = await _validate_duplicate_callback(cb, state, owner_id, request_token, lang)
    if not ctx:
        return
    request_id, item = ctx

    if action == "menu":
        if cb.message:
            await _render_duplicate_menu(cb.message, state, request_id, owner_id, lang, request_token)
        await cb.answer()
        return

    if action == "clr":
        dup_idx = _resolve_duplicate_index(item, request_id, owner_id)
        if dup_idx is not None:
            dup_targets = dict(item.get("duplicate_targets") or {}) if isinstance(item.get("duplicate_targets"), dict) else {}
            dup_targets.pop(str(dup_idx), None)
            update_pending_vote(request_id, owner_id, duplicate_targets=dup_targets, duplicate_index=dup_idx)
        if cb.message:
            await _render_duplicate_menu(cb.message, state, request_id, owner_id, lang, request_token)
        await ack(cb, t("dup_target_removed", lang))
        return

    if action == "done":
        update_pending_vote(request_id, owner_id, duplicate_index=None, duplicate_choices=[])
        await state.update_data(dup_mode=None, dup_view=None)
        item = get_pending_vote(request_id, owner_id) or item
        if cb.message:
            await _render_vote_templates(cb.message, state, request_id, owner_id, item, lang, item.get("template_page", 0))
        await cb.answer()
        return

    if action == "back":
        dup_idx = _resolve_duplicate_index(item, request_id, owner_id)
        templates = _vote_templates(item.get("vote"), request_id, "ru", owner_id)
        selected = selected_templates(item.get("template_selected"), len(templates))
        dup_targets = dict(item.get("duplicate_targets") or {}) if isinstance(item.get("duplicate_targets"), dict) else {}
        if dup_idx is not None and not _duplicate_targets_for(dup_targets, dup_idx) and dup_idx in selected:
            selected = [idx for idx in selected if idx != dup_idx]
            dup_targets.pop(str(dup_idx), None)
        update_pending_vote(
            request_id, owner_id,
            template_selected=selected, duplicate_targets=dup_targets,
            duplicate_index=None, duplicate_choices=[],
        )
        await state.update_data(dup_mode=None, dup_view=None)
        item = get_pending_vote(request_id, owner_id) or item
        if cb.message:
            await _render_vote_templates(cb.message, state, request_id, owner_id, item, lang, item.get("template_page", 0))
        await cb.answer()
        return

    if action in _DUP_QUERY_PROMPTS:
        templates = _vote_templates(item.get("vote"), request_id, "ru", owner_id)
        dup_idx = _resolve_duplicate_index(item, request_id, owner_id)
        kind = _duplicate_kind_for_index(templates, dup_idx)
        if (action == "cat" and kind not in {"plugin", "both"}) or (action == "fs" and kind not in {"feature", "both"}):
            if cb.message:
                await _render_duplicate_menu(cb.message, state, request_id, owner_id, lang, request_token)
            await cb.answer()
            return
        dup_mode, prompt_key = _DUP_QUERY_PROMPTS[action]
        token = _request_token(request_id, request_token)
        update_pending_vote(
            request_id,
            owner_id,
            reason_in_progress=True,
            reason_mode="duplicate_query",
            expires_at=_reason_input_expires_at(),
        )
        await state.set_state(UserFlow.entering_duplicate_query)
        await state.update_data(
            moderation_vote_request_id=request_id,
            moderation_vote_request_token=token,
            moderation_vote_prompt_message_id=cb.message.message_id if cb.message else 0,
            moderation_vote_prompt_chat_id=cb.message.chat.id if cb.message else 0,
            dup_mode=dup_mode,
        )
        if cb.message:
            await _edit_prompt_text(
                cb.message,
                t(prompt_key, lang),
                InlineKeyboardMarkup(inline_keyboard=[[_back(lang, f"mvd:menu:{owner_id}:{token}")]]),
            )
        await cb.answer()
        return

    await cb.answer()


@router.message(UserFlow.entering_duplicate_query)
async def on_duplicate_query_input(message: Message, state: FSMContext) -> None:
    if (message.text or message.caption or "").lstrip().startswith("/"):
        return
    data = await state.get_data()
    request_id = str(data.get("moderation_vote_request_id") or "")
    user = message.from_user
    if not request_id or not user:
        await _leave_vote_reason_state(state)
        return
    owner_id = int(user.id)
    item = get_pending_vote(request_id, owner_id)
    if not item or not _pending_vote_is_active(item):
        if item:
            _cancel_prompt_timer(request_id, owner_id)
            clear_pending_vote(request_id, owner_id)
            await _delete_prompt(message.bot, item)
        await _leave_vote_reason_state(state)
        return

    prompt_id = int(item.get("prompt_message_id") or data.get("moderation_vote_prompt_message_id") or 0)
    prompt_chat = int(item.get("prompt_chat_id") or data.get("moderation_vote_prompt_chat_id") or 0)
    if not prompt_id or (prompt_chat and prompt_chat != message.chat.id):
        return
    reply_to = message.reply_to_message
    if reply_to and int(reply_to.message_id) != prompt_id:
        return
    if message.chat.type != "private" and not reply_to:
        return

    lang = await get_language(message, state)
    entry = get_request_by_id(request_id)
    if not can_accept_vote(entry) or not templates_allowed(entry):
        await _leave_vote_reason_state(state)
        return

    dup_mode = data.get("dup_mode")
    raw_query = (message.text or message.caption or "").strip()
    if not raw_query:
        return

    try:
        await message.delete()
    except Exception:
        pass

    prompt = reply_to or message.model_copy(update={"message_id": prompt_id})
    if message.bot:
        prompt = prompt.as_(message.bot)
    token = _request_token(request_id, str(data.get("moderation_vote_request_token") or ""))

    if dup_mode == "custom":
        raw_html = telegram_html(message.html_text or message.text or message.caption or "").strip()
        if not raw_html:
            return
        dup_idx = _resolve_duplicate_index(item, request_id, owner_id)
        if dup_idx is None:
            await _render_vote_templates(prompt, state, request_id, owner_id, item, lang, item.get("template_page", 0))
            return
        dup_targets = dict(item.get("duplicate_targets") or {}) if isinstance(item.get("duplicate_targets"), dict) else {}
        targets = _duplicate_targets_for(dup_targets, dup_idx)
        if raw_html not in targets:
            targets.append(raw_html)
        dup_targets[str(dup_idx)] = targets
        update_pending_vote(
            request_id, owner_id,
            duplicate_targets=dup_targets, duplicate_index=dup_idx, duplicate_choices=[],
        )
        await _render_duplicate_menu(prompt, state, request_id, owner_id, lang, token)
        return

    if dup_mode == "catalog":
        plugins, _ = search_plugins_ranked(raw_query, limit=10)
        choices = catalog_duplicate_choices(plugins, lang, BOT_USERNAME)
        search_cb = f"mvd:cat:{owner_id}:{token}"
    elif dup_mode == "feature":
        features = search_client_features(raw_query, limit=10)
        choices = feature_duplicate_choices(features, lang, include_client=True)
        search_cb = f"mvd:fs:{owner_id}:{token}"
    else:
        return

    dup_idx = _resolve_duplicate_index(item, request_id, owner_id)
    targets = _duplicate_targets_for(item.get("duplicate_targets"), dup_idx)
    selected_indices = {i for i, (_, item_html) in enumerate(choices) if str(item_html).strip() in targets}
    update_pending_vote(request_id, owner_id, duplicate_choices=choices)
    if choices:
        await state.set_state(UserFlow.choosing_moderation_vote_templates)
        await state.update_data(
            dup_mode=None,
            dup_view="results",
            dup_last_query=raw_query,
            dup_last_search_mode=dup_mode,
        )
        await _edit_prompt_text(
            prompt,
            t("dup_search_results", lang, count=len(choices)),
            duplicate_results_kb(
                [label for label, _ in choices],
                owner_id, token, search_cb, lang=lang,
                selected_indices=selected_indices, selected_count=len(targets),
            ),
        )
        return

    await _edit_prompt_text(
        prompt,
        t("dup_search_empty", lang),
        duplicate_results_kb([], owner_id, token, search_cb, lang=lang, selected_count=len(targets)),
    )
