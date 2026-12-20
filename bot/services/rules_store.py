from __future__ import annotations

from copy import deepcopy
import re
from typing import Any, Optional

from bot.constants import RULES_ITEMS
from bot.texts import t
from core.storage import load_rules_doc, save_rules_doc

RULE_LANGS = ("ru", "en", "ua", "zh")
_RULES_CACHE: Optional[list[dict]] = None
_RULE_FIELDS = ("btn", "short", "body")
_CYRILLIC_MAP = {
    "а": "a", "б": "b", "в": "v", "г": "g", "ґ": "g", "д": "d", "е": "e", "ё": "e",
    "є": "ye", "ж": "zh", "з": "z", "и": "i", "і": "i", "ї": "yi", "й": "y", "к": "k",
    "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t",
    "у": "u", "ф": "f", "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}


def _normalize_rule(raw: Any) -> Optional[dict]:
    if not isinstance(raw, dict):
        return None
    rule_id = str(raw.get("id") or "").strip()
    if not rule_id:
        return None
    icon = str(raw.get("icon") or "file").strip() or "file"
    item: dict[str, Any] = {"id": rule_id, "icon": icon}
    for lang in RULE_LANGS:
        entry = raw.get(lang)
        lang_data = entry if isinstance(entry, dict) else {}
        item[lang] = {
            "btn": str(lang_data.get("btn") or ""),
            "short": str(lang_data.get("short") or ""),
            "body": str(lang_data.get("body") or ""),
        }
    return item


def _normalize_rules(raw_rules: list[dict]) -> list[dict]:
    normalized: list[dict] = []
    for raw in raw_rules:
        item = _normalize_rule(raw)
        if item is not None:
            normalized.append(item)
    return normalized


def default_rules() -> list[dict]:
    items: list[dict] = []
    for rule_id, icon in RULES_ITEMS:
        entry: dict[str, Any] = {"id": rule_id, "icon": icon}
        for lang in RULE_LANGS:
            entry[lang] = {
                "btn": t(f"rule_{rule_id}_btn", lang),
                "short": t(f"rule_{rule_id}_short", lang),
                "body": t(f"rule_{rule_id}_body", lang),
            }
        items.append(entry)
    return items


def invalidate_rules_cache() -> None:
    global _RULES_CACHE
    _RULES_CACHE = None


def load_rules() -> list[dict]:
    global _RULES_CACHE
    if _RULES_CACHE is not None:
        return deepcopy(_RULES_CACHE)
    stored = load_rules_doc()
    rules = _normalize_rules(default_rules() if stored is None else stored)
    _RULES_CACHE = deepcopy(rules)
    return rules


def save_rules(rules: list[dict]) -> list[dict]:
    global _RULES_CACHE
    normalized = _normalize_rules(rules)
    save_rules_doc(normalized)
    _RULES_CACHE = deepcopy(normalized)
    return deepcopy(normalized)


def get_rule(rule_id: str) -> Optional[dict]:
    target = str(rule_id or "").strip()
    if not target:
        return None
    for rule in load_rules():
        if rule.get("id") == target:
            return rule
    return None


def rule_text(rule: dict, field: str, lang: str) -> str:
    if not isinstance(rule, dict):
        return ""
    order = [lang] + [code for code in RULE_LANGS if code != lang]
    for code in order:
        entry = rule.get(code)
        if isinstance(entry, dict):
            value = str(entry.get(field) or "")
            if value:
                return value
    return ""


def make_rule_id(title: str, existing_ids: set[str]) -> str:
    translit = "".join(_CYRILLIC_MAP.get(ch, ch) for ch in str(title or "").lower())
    slug = re.sub(r"[^a-z0-9]+", "_", translit)
    slug = re.sub(r"_+", "_", slug).strip("_")[:20].strip("_")
    base = slug or "rule"
    if base not in existing_ids:
        return base
    idx = 2
    while True:
        suffix = f"_{idx}"
        prefix = base[: max(1, 20 - len(suffix))].rstrip("_") or "r"
        candidate = f"{prefix}{suffix}"[:20]
        if candidate not in existing_ids:
            return candidate
        idx += 1


def add_rule(btn: str, short: str, body: str, lang: str = "ru", icon: str = "file") -> dict:
    rules = load_rules()
    existing_ids = {str(rule.get("id") or "") for rule in rules}
    rule_id = make_rule_id(btn, existing_ids)
    icon_name = str(icon or "file").strip() or "file"
    target_lang = lang if lang in RULE_LANGS else "ru"
    new_rule: dict[str, Any] = {"id": rule_id, "icon": icon_name}
    payload = {"btn": str(btn or ""), "short": str(short or ""), "body": str(body or "")}
    new_rule[target_lang] = dict(payload)
    for code in RULE_LANGS:
        if code != target_lang:
            new_rule[code] = dict(payload)
    rules.append(new_rule)
    saved = save_rules(rules)
    return next((rule for rule in saved if rule.get("id") == rule_id), new_rule)


def update_rule_field(rule_id: str, lang: str, field: str, value: str) -> Optional[dict]:
    if lang not in RULE_LANGS or field not in _RULE_FIELDS:
        return None
    rules = load_rules()
    updated = False
    for rule in rules:
        if rule.get("id") == rule_id:
            entry = rule.setdefault(lang, {"btn": "", "short": "", "body": ""})
            entry[field] = str(value or "")
            updated = True
            break
    if not updated:
        return None
    saved = save_rules(rules)
    return next((rule for rule in saved if rule.get("id") == rule_id), None)


def delete_rule(rule_id: str) -> bool:
    rules = load_rules()
    remaining = [rule for rule in rules if rule.get("id") != rule_id]
    if len(remaining) == len(rules):
        return False
    save_rules(remaining)
    return True


def restore_default_rules() -> list[dict]:
    return save_rules(default_rules())
