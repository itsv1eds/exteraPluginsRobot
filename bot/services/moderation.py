from __future__ import annotations

from bot.services.plugin_files import send_plugin_document
from bot.services.request_context import archive_context

import logging

from datetime import datetime, timezone
from typing import Literal

from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramNetworkError, TelegramRetryAfter

from bot.cache import get_admins, get_config
from bot.formatting import code_html, quote_html, split_html, strip_blockquote_tags, telegram_html, user_mention
from bot.helpers import blank_and_delete, link_preview_options, message_is_too_old
from bot.icons import emoji_html
from bot.keyboards import moderation_appeal_kb, moderation_delete_kb, moderation_vote_kb
from bot.services.file_storage import file_available
from bot import limits

logger = logging.getLogger(__name__)


def _forum_reply_markup(entry: dict | None, request_id: str, yes: int, no: int):
    if isinstance(entry, dict) and entry.get("status") in {"approved", "published", "rejected", "deleted", "rework"}:
        return None
    if isinstance(entry, dict) and entry.get("type") == "unban_appeal":
        return moderation_appeal_kb(request_id, yes, no)
    if isinstance(entry, dict) and entry.get("type") == "delete":
        return moderation_delete_kb(request_id)
    return moderation_vote_kb(request_id, yes, no)
from core.request_store import get_request_by_id, update_request_payload

VoteValue = Literal["yes", "no"]
PUBLIC_VOTES_KEY = "moderation_public_votes"
VOTABLE_REQUEST_STATUSES = frozenset({"pending", "error", "scheduled"})


def can_accept_vote(entry: dict | None) -> bool:
    return bool(
        isinstance(entry, dict)
        and not entry.get("history_only")
        and entry.get("type") != "delete"
        and entry.get("status") in VOTABLE_REQUEST_STATUSES
        and not (entry.get("payload") or {}).get("update_notification_pending")
    )

def moderation_config() -> dict[str, int]:
    cfg = get_config()
    raw = cfg.get("moderation", {}) if isinstance(cfg, dict) else {}
    if not isinstance(raw, dict):
        raw = {}

    try:
        chat_id = int(raw["forum_chat_id"])
    except Exception as exc:
        raise RuntimeError("moderation.forum_chat_id is not configured in SQLite config") from exc
    if chat_id > 0:
        chat_id = int(f"-100{chat_id}")

    try:
        topic_id = int(raw["forum_topic_id"])
    except Exception as exc:
        raise RuntimeError("moderation.forum_topic_id is not configured in SQLite config") from exc

    try:
        threshold = max(1, int(raw["vote_threshold"]))
    except Exception as exc:
        raise RuntimeError("moderation.vote_threshold is not configured in SQLite config") from exc

    return {"chat_id": chat_id, "topic_id": topic_id, "threshold": threshold}


def is_moderation_forum_chat(chat_id: int | None) -> bool:
    return bool(chat_id and int(chat_id) == moderation_config()["chat_id"])


INLINE_CARDS_KEY = "moderation_inline_messages"
_INLINE_CARDS_LIMIT = 20


def public_vote_counts(entry: dict | None) -> tuple[int, int, int]:
    return vote_counts(entry, PUBLIC_VOTES_KEY)


def remember_inline_card(request_id: str, inline_message_id: str) -> None:
    entry = get_request_by_id(request_id)
    if not entry or not inline_message_id:
        return
    cards = (entry.get("payload") or {}).get(INLINE_CARDS_KEY)
    cards = [item for item in cards if isinstance(item, str) and item != inline_message_id] if isinstance(cards, list) else []
    cards.append(inline_message_id)
    update_request_payload(request_id, {INLINE_CARDS_KEY: cards[-_INLINE_CARDS_LIMIT:], "moderation_inline_public": True})


def inline_cards(entry: dict | None) -> list[str]:
    cards = ((entry or {}).get("payload") or {}).get(INLINE_CARDS_KEY)
    return [item for item in cards if isinstance(item, str) and item] if isinstance(cards, list) else []


def vote_counts(entry: dict | None, key: str = "moderation_votes") -> tuple[int, int, int]:
    payload = entry.get("payload", {}) if isinstance(entry, dict) else {}
    votes = payload.get(key) if isinstance(payload, dict) else {}
    if not isinstance(votes, dict):
        return 0, 0, 0
    yes = 0
    no = 0
    for item in votes.values():
        if not isinstance(item, dict):
            continue
        if item.get("vote") == "yes":
            yes += 1
        elif item.get("vote") == "no":
            no += 1
    return yes, no, yes + no


def rejection_reasons(entry: dict | None, lang: str = "ru") -> list[str]:
    from bot.services.reason_templates import linkify_rule_references, localize_reason
    from bot.texts import t

    payload = entry.get("payload", {}) if isinstance(entry, dict) else {}
    votes = payload.get("moderation_votes") if isinstance(payload, dict) else {}
    out: list[str] = []
    if not isinstance(votes, dict):
        return out
    for item in votes.values():
        if not isinstance(item, dict) or item.get("vote") != "no":
            continue
        reason = str(item.get("reason") or "").strip()
        if reason:
            if item.get("anonymous"):
                author = t("vote_anonymous_name", lang)
            else:
                try:
                    author = user_mention(int(item.get("user_id") or 0), str(item.get("username") or ""))
                except (TypeError, ValueError):
                    author = ""
                if not author:
                    author = telegram_html(str(item.get("name") or t("vote_moderator_name", lang)))
            out.append(f"{author} — {strip_blockquote_tags(telegram_html(linkify_rule_references(localize_reason(reason, lang))))}")
    return out


def _format_votes_block(votes: dict, header_label: str | None = None, lang: str = "ru", *, compact: bool = False) -> str:
    from bot.services.reason_templates import linkify_rule_references, localize_reason
    from bot.texts import t

    header_label = header_label or t("vote_summary_label", lang)
    if not isinstance(votes, dict) or not votes:
        return f"<b>{header_label}:</b> 0"
    yes = sum(1 for v in votes.values() if isinstance(v, dict) and v.get("vote") == "yes")
    no = sum(1 for v in votes.values() if isinstance(v, dict) and v.get("vote") == "no")
    total = yes + no
    yes_label, no_label = t("vote_value_yes", lang), t("vote_value_no", lang)
    header = f"<b>{header_label}:</b> {total}  |  {yes_label}: {yes}  |  {no_label}: {no}"
    if compact:
        return header
    details: list[str] = []
    for item in votes.values():
        if not isinstance(item, dict):
            continue
        mark = yes_label if item.get("vote") == "yes" else no_label
        if item.get("anonymous"):
            display = t("vote_anonymous_name", lang)
        else:
            username = str(item.get("username") or "").strip()
            display = f"@{username}" if username else str(item.get("name") or item.get("user_id") or "?")
        reason = str(item.get("reason") or "").strip()
        reason_text = strip_blockquote_tags(telegram_html(linkify_rule_references(localize_reason(reason, lang)))) if reason else t("vote_no_reason", lang)
        details.append(f"• <b>{mark}</b> — {code_html(display)}:\n{reason_text}")
    if not details:
        return header
    if total > 3:
        return f"{header}\n{quote_html(chr(10).join(details), expandable=True)}"
    return "\n".join([header, *details])


def vote_summary(entry: dict | None, lang: str = "ru") -> str:
    payload = entry.get("payload", {}) if isinstance(entry, dict) else {}
    votes = payload.get("moderation_votes") if isinstance(payload, dict) else {}
    return _format_votes_block(votes if isinstance(votes, dict) else {}, lang=lang)


def public_vote_summary(entry: dict | None, lang: str = "ru") -> str:
    from bot.texts import t as _t

    payload = entry.get("payload", {}) if isinstance(entry, dict) else {}
    votes = payload.get(PUBLIC_VOTES_KEY) if isinstance(payload, dict) else None
    if not isinstance(votes, dict) or not votes:
        return ""
    return _format_votes_block(votes, header_label=_t("vote_public_label", lang), lang=lang)


def vote_card_caption(entry: dict | None) -> str:
    import html as _html
    from bot.formatting import utf16_length
    from bot.texts import t as _t

    payload = entry.get("payload", {}) if isinstance(entry, dict) else {}
    payload = payload if isinstance(payload, dict) else {}
    title = f"<b>{_html.escape(request_title(entry))}</b>\nID: {code_html(str((entry or {}).get('id') or ''))}"
    moderators = payload.get("moderation_votes") if isinstance(payload.get("moderation_votes"), dict) else {}
    public = payload.get(PUBLIC_VOTES_KEY) if isinstance(payload.get(PUBLIC_VOTES_KEY), dict) else {}
    for compact in (False, True):
        parts = [title, _format_votes_block(moderators, compact=compact)]
        if public:
            parts.append(_format_votes_block(public, header_label=_t("vote_public_label", "ru"), compact=compact))
        text = "\n\n".join(parts)
        if utf16_length(text) <= limits.CAPTION:
            return text
    return title


def with_author_vote_summary(text: str, entry: dict | None, lang: str = "ru") -> str:
    from bot.texts import t

    if not vote_counts(entry)[2] or not send_reasons_to_author_default():
        return text
    payload = entry.get("payload") or {}
    summary = _format_votes_block(payload["moderation_votes"], t("author_moderation_reasons_label", lang), lang)
    return text + "\n\n" + summary


def previous_rounds_text(entry: dict | None, lang: str = "ru") -> str:
    from bot.texts import t

    payload = entry.get("payload", {}) if isinstance(entry, dict) else {}
    rounds = payload.get("previous_vote_rounds") if isinstance(payload, dict) else None
    if not isinstance(rounds, list) or not rounds:
        return ""
    blocks: list[str] = []
    for rnd in rounds:
        if not isinstance(rnd, dict):
            continue
        votes = rnd.get("votes")
        if not isinstance(votes, dict) or (not votes and not rnd.get("public_votes")):
            continue
        n = rnd.get("round") or (len(blocks) + 1)
        blocks.append(_format_votes_block(votes, header_label=t("vote_previous_round", lang, number=n), lang=lang))
        public_votes = rnd.get("public_votes")
        if isinstance(public_votes, dict) and public_votes:
            blocks.append(_format_votes_block(public_votes, header_label=t("vote_public_label", lang), lang=lang))
    if not blocks:
        return ""
    return t("vote_previous_title", lang) + "\n" + "\n\n".join(blocks)


def reset_vote_round_fields(payload: dict, *, after_rework: bool) -> dict:
    votes = payload.get("moderation_votes")
    rounds = payload.get("previous_vote_rounds")
    rounds = list(rounds) if isinstance(rounds, list) else []
    public_votes = payload.get(PUBLIC_VOTES_KEY)
    if (isinstance(votes, dict) and votes) or (isinstance(public_votes, dict) and public_votes):
        rounds.append({
            "round": len(rounds) + 1,
            "votes": votes if isinstance(votes, dict) else {},
            "public_votes": public_votes if isinstance(public_votes, dict) else {},
            "archived_at": datetime.now(timezone.utc).isoformat(),
        })
    return {
        "moderation_votes": {},
        PUBLIC_VOTES_KEY: {},
        "previous_vote_rounds": rounds,
        "resubmitted_after_rework": after_rework or bool(payload.get("resubmitted_after_rework")),
        "moderation_pending_votes": {},
    }


def forum_text_with_votes(entry: dict | None) -> str:
    payload = entry.get("payload", {}) if isinstance(entry, dict) else {}
    base = ""
    if isinstance(payload, dict):
        base = str(payload.get("moderation_forum_text") or "").strip()
    if not base:
        base = f"<b>Заявка:</b> {telegram_html(request_title(entry))}"

    parts = [base]
    if isinstance(entry, dict) and entry.get("status") in {"approved", "scheduled"}:
        from bot.services.approval import approval_status_text

        parts.append(approval_status_text(entry, "ru"))
    archive = archive_context(payload.get("plugin") or {}) if isinstance(payload, dict) else ""
    if archive and archive not in base:
        parts.append(archive)
    from bot.texts import t as _t

    extras = []
    if is_unban_appeal(entry):
        extras.append(_t("appeal_forum_badge", "ru"))
    if isinstance(payload, dict) and payload.get("is_appeal"):
        extras.append(_t(
            "admin_appeal_badge", "ru",
            comment=strip_blockquote_tags(telegram_html(str(payload.get("appeal_comment") or "—"))),
        ))
    if isinstance(payload, dict) and payload.get("resubmitted_after_rework"):
        extras.append(f"{emoji_html('updates')} <b>Отправлено после доработки</b> (плагин уже был на модерации)")
    parts.extend(extra for extra in extras if extra not in base)
    if isinstance(entry, dict) and entry.get("type") == "delete":
        return "\n\n".join(parts)
    parts.append(vote_summary(entry))
    public = public_vote_summary(entry)
    if public:
        parts.append(public)
    prev = previous_rounds_text(entry)
    if prev:
        parts.append(prev)
    return "\n\n".join(parts)


def author_reply_kwargs(entry: dict | None) -> dict:
    payload = entry.get("payload") if isinstance(entry, dict) else None
    message_id = (payload or {}).get("author_message_id") if isinstance(payload, dict) else None
    try:
        message_id = int(message_id or 0)
    except (TypeError, ValueError):
        message_id = 0
    if not message_id:
        return {}
    return {"reply_to_message_id": message_id, "allow_sending_without_reply": True}


def is_unban_appeal(entry: dict | None) -> bool:
    return isinstance(entry, dict) and entry.get("type") == "unban_appeal"


def request_title(entry: dict | None) -> str:
    payload = entry.get("payload", {}) if isinstance(entry, dict) else {}
    if not isinstance(payload, dict):
        return str((entry or {}).get("id") or "—")
    if is_unban_appeal(entry):
        from bot.texts import t as _t

        username = str(payload.get("username") or "").strip()
        who = f"@{username}" if username else str(payload.get("user_id") or "—")
        return _t("appeal_request_title", "ru", user=who)
    plugin = payload.get("plugin") if isinstance(payload.get("plugin"), dict) else {}
    icon = payload.get("icon") if isinstance(payload.get("icon"), dict) else {}
    return (
        plugin.get("name")
        or icon.get("name")
        or payload.get("delete_slug")
        or str((entry or {}).get("id") or "—")
    )


def send_reasons_to_author_default() -> bool:
    cfg = get_config()
    raw = (cfg.get("moderation") or {}) if isinstance(cfg, dict) else {}
    value = raw.get("send_reasons_to_author")
    return True if value is None else bool(value)


def require_vote_reason() -> bool:
    cfg = get_config()
    raw = (cfg.get("moderation") or {}) if isinstance(cfg, dict) else {}
    value = raw.get("require_vote_reason")
    return True if value is None else bool(value)


def _pending_map(entry: dict | None) -> dict:
    payload = entry.get("payload", {}) if isinstance(entry, dict) else {}
    pending = payload.get("moderation_pending_votes") if isinstance(payload, dict) else None
    return pending if isinstance(pending, dict) else {}


def get_pending_vote(request_id: str, user_id: int) -> dict | None:
    item = _pending_map(get_request_by_id(request_id)).get(str(user_id))
    return item if isinstance(item, dict) else None


def start_pending_vote(
    request_id: str,
    user_id: int,
    username: str,
    name: str,
    vote: VoteValue,
    *,
    public: bool = False,
) -> dict | None:
    entry = get_request_by_id(request_id)
    if not entry:
        return None
    pending = dict(_pending_map(entry))
    prev = pending.get(str(user_id)) if isinstance(pending.get(str(user_id)), dict) else {}
    pending[str(user_id)] = {
        "user_id": int(user_id),
        "username": username or prev.get("username", ""),
        "name": name or prev.get("name", ""),
        "vote": vote,
        "public": bool(public),
        "anonymous": bool(prev.get("anonymous")),
        "prompt_chat_id": int(prev.get("prompt_chat_id") or 0),
        "prompt_message_id": int(prev.get("prompt_message_id") or 0),
        "started_at": datetime.now(timezone.utc).isoformat(),
    }
    return update_request_payload(request_id, {"moderation_pending_votes": pending})


def update_pending_vote(request_id: str, user_id: int, **fields) -> dict | None:
    entry = get_request_by_id(request_id)
    if not entry:
        return None
    pending = dict(_pending_map(entry))
    item = pending.get(str(user_id))
    if not isinstance(item, dict):
        return None
    item.update(fields)
    pending[str(user_id)] = item
    return update_request_payload(request_id, {"moderation_pending_votes": pending})


def clear_pending_vote(request_id: str, user_id: int) -> dict | None:
    entry = get_request_by_id(request_id)
    if not entry:
        return None
    pending = dict(_pending_map(entry))
    if pending.pop(str(user_id), None) is None:
        return entry
    return update_request_payload(request_id, {"moderation_pending_votes": pending})


def commit_pending_vote(request_id: str, user_id: int, reason: str) -> dict | None:
    entry = get_request_by_id(request_id)
    if not entry:
        return None
    payload = entry.get("payload") if isinstance(entry.get("payload"), dict) else {}
    pending_source = payload.get("moderation_pending_votes")
    pending = dict(pending_source) if isinstance(pending_source, dict) else {}
    user_key = str(int(user_id))
    item = pending.pop(user_key, None)
    if not isinstance(item, dict):
        return None
    votes_key = PUBLIC_VOTES_KEY if item.get("public") else "moderation_votes"
    votes_source = payload.get(votes_key)
    votes = dict(votes_source) if isinstance(votes_source, dict) else {}
    current = votes.get(user_key) if isinstance(votes.get(user_key), dict) else {}
    vote_record = {
        **current,
        "user_id": int(user_id),
        "username": str(item.get("username") or current.get("username") or ""),
        "name": str(item.get("name") or current.get("name") or ""),
        "vote": item.get("vote"),
        "reason": reason,
        "anonymous": bool(item.get("anonymous")),
        "voted_at": datetime.now(timezone.utc).isoformat(),
    }
    votes[user_key] = vote_record
    updated = update_request_payload(request_id, {
        votes_key: votes,
        "moderation_pending_votes": pending,
    })
    if updated and not item.get("public"):
        from bot.services.moderation_stats import record_vote

        try:
            record_vote(updated, vote_record)
        except Exception:
            logger.exception("Failed to record moderation vote request_id=%s user_id=%s", request_id, user_id)
    return updated


_FORUM_IMG_BY_TYPE = {"unban_appeal": "appeal", "update": "update", "delete": "delete"}


def request_image_key(entry: dict | None) -> str:
    entry = entry or {}
    if (entry.get("payload") or {}).get("is_appeal"):
        return "appeal"
    return _FORUM_IMG_BY_TYPE.get(str(entry.get("type")), "new")


async def send_media_group(bot, chat_id: int, media: list, *, topic_id: int | None = None,
                           reply_to: int | None = None, caption: str | None = None,
                           raise_errors: bool = False) -> list:
    from aiogram.types import InputMediaPhoto, InputMediaVideo

    items = [m for m in (media or []) if isinstance(m, dict) and m.get("file_id")][: limits.ALBUM_ITEMS]
    if not items:
        return []
    group = []
    for idx, item in enumerate(items):
        cls = InputMediaVideo if item.get("type") == "video" else InputMediaPhoto
        kwargs = {"media": item["file_id"]}
        if idx == 0 and caption:
            kwargs["caption"] = caption[: limits.CAPTION]
            kwargs["parse_mode"] = ParseMode.HTML
        group.append(cls(**kwargs))
    kw = {}
    if topic_id:
        kw["message_thread_id"] = topic_id
    if reply_to:
        kw["reply_to_message_id"] = reply_to
        kw["allow_sending_without_reply"] = True
    try:
        if len(items) == 1:
            item = items[0]
            send = bot.send_video if item.get("type") == "video" else bot.send_photo
            single_kw = dict(kw)
            if caption:
                single_kw["caption"] = caption[: limits.CAPTION]
                single_kw["parse_mode"] = ParseMode.HTML
            sent = await send(chat_id, item["file_id"], **single_kw)
            return [int(sent.message_id)]
        sent = await bot.send_media_group(chat_id, group, **kw)
        return [int(m.message_id) for m in sent]
    except TelegramRetryAfter:
        raise
    except Exception:
        logger.exception("send_media_group failed chat_id=%s count=%s", chat_id, len(group))
        if raise_errors:
            raise
        return []


async def send_request_to_forum(bot, entry: dict, text: str, file_path: str | None = None) -> None:
    cfg = moderation_config()
    request_id = str(entry.get("id") or "")
    if not request_id:
        return

    entry = get_request_by_id(request_id) or entry
    render_payload = {**(entry.get("payload") or {}), "moderation_forum_text": text}
    rendered_text = forum_text_with_votes({**entry, "payload": render_payload})
    yes, no, _ = vote_counts(entry)
    reply_markup = _forum_reply_markup(entry, request_id, yes, no)
    chat_id = cfg["chat_id"]
    topic_id = cfg["topic_id"]
    img_key = request_image_key(entry)

    parts = split_html(rendered_text, limits.MESSAGE_TEXT)
    sent_message_ids: list[int] = []
    msg = None
    file_msg = None
    try:
        for index, part in enumerate(parts):
            last = index == len(parts) - 1
            msg = await bot.send_message(
                chat_id,
                part,
                parse_mode=ParseMode.HTML,
                reply_markup=reply_markup if last else None,
                disable_web_page_preview=False,
                link_preview_options=link_preview_options(img_key, lang="ru") if last else None,
                message_thread_id=topic_id,
            )
            sent_message_ids.append(int(msg.message_id))
        if msg is None:
            return
        if len(parts) > 1:
            logger.info("forum request sent in parts request_id=%s parts=%s", request_id, len(parts))
        payload_now = entry.get("payload") or {}
        item = payload_now.get("plugin") or payload_now.get("icon") or {}
        moderation_file_id = payload_now.get("moderation_file_id")
        if file_path and (moderation_file_id or item.get("file_id") or file_available(file_path)):
            try:
                file_msg = await send_plugin_document(
                    bot,
                    chat_id,
                    {**item, "file_path": file_path},
                    file_id=moderation_file_id,
                    message_thread_id=topic_id,
                    reply_to_message_id=msg.message_id,
                    allow_sending_without_reply=True,
                )
                sent_message_ids.append(int(file_msg.message_id))
            except TelegramNetworkError:
                logger.warning("event=forum.file_timeout request_id=%s; keeping the card, file treated as delivered", request_id)

        comment_media = payload_now.get("comment_media")
        media_ids = []
        if comment_media:
            media_ids = await send_media_group(
                bot, chat_id, comment_media,
                topic_id=topic_id, reply_to=msg.message_id,
            )
            if media_ids:
                sent_message_ids.extend(media_ids)
            else:
                logger.error(
                    "event=submission.forum_media.failed request_id=%s count=%s",
                    request_id,
                    len(comment_media),
                )

        actual_topic_id = int(getattr(msg, "message_thread_id", None) or topic_id)
        info = {
            "chat_id": chat_id,
            "message_thread_id": actual_topic_id,
            "message_id": int(msg.message_id),
            "sent_at": datetime.now(timezone.utc).isoformat(),
        }
        payload_update: dict[str, object] = {"moderation_forum_message": info, "moderation_forum_text": text}
        if render_payload.get("update_notification_pending"):
            payload_update["update_notification_pending"] = False
        if render_payload.get("forum_resend_pending"):
            payload_update["forum_resend_pending"] = False
        head_ids = [i for i in sent_message_ids if i != int(msg.message_id)]
        if head_ids:
            info["extra_message_ids"] = head_ids
        if media_ids:
            info["comment_media_message_ids"] = media_ids
        if file_msg:
            info["file_message_id"] = int(file_msg.message_id)
            document = getattr(file_msg, "document", None)
            file_id = str(getattr(document, "file_id", "") or "").strip()
            file_name = str(getattr(document, "file_name", "") or "").strip()
            if file_id:
                info["file_id"] = file_id
                payload_update["moderation_file_id"] = file_id
            if file_name:
                info["file_name"] = file_name
                payload_update["moderation_file_name"] = file_name
        update_request_payload(request_id, payload_update)
    except Exception:
        for message_id in reversed(sent_message_ids):
            try:
                await blank_and_delete(
                    bot, chat_id, message_id,
                    is_media=bool(file_msg and message_id == file_msg.message_id),
                )
            except Exception:
                logger.warning(
                    "forum delivery rollback failed request_id=%s message_id=%s",
                    request_id,
                    message_id,
                    exc_info=True,
                )
        raise


async def refresh_forum_vote_keyboard(bot, entry: dict) -> None:
    payload = entry.get("payload", {}) if isinstance(entry.get("payload"), dict) else {}
    info = payload.get("moderation_forum_message")
    if not isinstance(info, dict):
        return
    yes, no, _ = vote_counts(entry)
    request_id = str(entry.get("id") or "")
    if not request_id:
        return
    chat_id = int(info["chat_id"])
    message_id = int(info["message_id"])
    reply_markup = _forum_reply_markup(entry, request_id, yes, no)
    text_message_id = info.get("text_message_id")
    has_base_text = bool(str(payload.get("moderation_forum_text") or "").strip())
    if not has_base_text:
        try:
            await bot.edit_message_reply_markup(chat_id=chat_id, message_id=message_id, reply_markup=reply_markup)
        except Exception:
            pass
        return

    rendered_text = forum_text_with_votes(entry)

    if text_message_id:
        try:
            await bot.edit_message_text(
                rendered_text,
                chat_id=chat_id,
                message_id=int(text_message_id),
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=False,
                link_preview_options=link_preview_options(request_image_key(entry), lang="ru"),
            )
        except Exception:
            pass
        try:
            await bot.edit_message_reply_markup(chat_id=chat_id, message_id=message_id, reply_markup=reply_markup)
        except Exception:
            pass
        return

    try:
        await bot.edit_message_text(
            rendered_text,
            chat_id=chat_id,
            message_id=message_id,
            parse_mode=ParseMode.HTML,
            reply_markup=reply_markup,
            disable_web_page_preview=False,
            link_preview_options=link_preview_options(request_image_key(entry), lang="ru"),
        )
        return
    except Exception:
        pass

    if len(rendered_text) <= limits.CAPTION:
        try:
            await bot.edit_message_caption(
                chat_id=chat_id,
                message_id=message_id,
                caption=rendered_text,
                parse_mode=ParseMode.HTML,
                reply_markup=reply_markup,
            )
            return
        except Exception:
            pass

    try:
        await bot.edit_message_reply_markup(chat_id=chat_id, message_id=message_id, reply_markup=reply_markup)
    except Exception:
        pass


async def delete_forum_request_message(bot, entry: dict | None) -> None:
    payload = entry.get("payload", {}) if isinstance(entry, dict) else {}
    info = payload.get("moderation_forum_message") if isinstance(payload, dict) else None
    if not isinstance(info, dict):
        return

    chat_id = info.get("chat_id")
    if not chat_id:
        return

    message_ids: list[int] = []
    for key in ("text_message_id", "file_message_id", "message_id"):
        try:
            message_id = int(info.get(key) or 0)
        except Exception:
            message_id = 0
        if message_id and message_id not in message_ids:
            message_ids.append(message_id)
    for raw in (info.get("extra_message_ids") or []):
        try:
            message_id = int(raw or 0)
        except Exception:
            continue
        if message_id and message_id not in message_ids:
            message_ids.append(message_id)

    if message_is_too_old(info.get("sent_at") or entry.get("submitted_at")):
        try:
            await bot.edit_message_reply_markup(
                chat_id=int(chat_id), message_id=int(info.get("message_id") or message_ids[0]),
                reply_markup=None,
            )
        except Exception:
            pass
    else:
        media_ids = set()
        for value in [info.get("file_message_id"), *(info.get("comment_media_message_ids") or [])]:
            try:
                media_ids.add(int(value))
            except (TypeError, ValueError):
                pass
        for message_id in message_ids:
            try:
                await blank_and_delete(bot, int(chat_id), message_id, is_media=message_id in media_ids)
            except Exception:
                pass

    request_id = str(entry.get("id") or "")
    current = get_request_by_id(request_id) if request_id else None
    if current and (current.get("payload") or {}).get("moderation_forum_message") == info:
        update_request_payload(request_id, {"moderation_forum_message": None})


def can_vote_in_context(user_id: int | None, chat_id: int | None) -> bool:
    if not user_id:
        return False
    if is_moderation_forum_chat(chat_id):
        return True
    return int(user_id) in get_admins()
