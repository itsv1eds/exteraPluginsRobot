from typing import Any, Dict, Optional, Tuple

from core.catalog import find_plugin_by_slug, has_official_plugin_id
from bot.services.approval import can_edit_request
from bot.services.publish import make_slug
from bot.services.versioning import compare_versions, meets_min_supported
from core.categories import categories_for

REQUIRED_DRAFT_FIELDS = (
    "description_ru",
    "description_en",
    "usage_ru",
    "usage_en",
    "category_key",
)

_FINGERPRINT_KEYS = (
    "description_ru",
    "description_en",
    "usage_ru",
    "usage_en",
    "category_key",
    "changelog",
    "changelog_ru",
    "changelog_en",
)


def missing_draft_fields(payload: Dict[str, Any]) -> list[str]:
    missing = []
    for key in REQUIRED_DRAFT_FIELDS:
        if key == "category_key":
            if not categories_for(payload):
                missing.append(key)
            continue
        if not str(payload.get(key) or "").strip():
            missing.append(key)
    plugin = payload.get("plugin") if isinstance(payload.get("plugin"), dict) else {}
    for key in ("name", "version", "min_version"):
        if not str(plugin.get(key) or "").strip():
            missing.append(f"plugin.{key}")
    return missing


def submission_fingerprint(payload: Dict[str, Any]) -> str:
    import hashlib
    import json

    plugin = payload.get("plugin") if isinstance(payload.get("plugin"), dict) else {}
    parts: Dict[str, Any] = {k: str(payload.get(k) or "").strip() for k in _FINGERPRINT_KEYS}
    parts["category_keys"] = categories_for(payload)
    for k in ("name", "version", "min_version", "description", "author", "file_id"):
        parts[f"plugin.{k}"] = str(plugin.get(k) or "").strip()
    parts["plugin.has_ui_settings"] = bool(plugin.get("has_ui_settings"))
    blob = json.dumps(parts, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def validate_new_submission(plugin: Dict[str, Any]) -> Tuple[bool, Optional[str]]:
    plugin_id = plugin.get("id", "")
    plugin_name = plugin.get("name", "")

    if not plugin_id or not plugin_name:
        return False, "missing_plugin_info"

    if is_plugin_blocked(plugin_id):
        return False, "plugin_blocked"

    if not meets_min_supported(plugin.get("min_version")):
        return False, "min_version_too_low"

    slug = make_slug(plugin_name)
    existing = find_plugin_by_slug(slug)
    
    if existing:
        return False, "plugin_already_exists"
    
    if has_official_plugin_id(plugin_id):
        return False, "plugin_id_exists"
    
    return True, None


def validate_update_submission(
    plugin: Dict[str, Any],
    old_plugin: Dict[str, Any],
) -> Tuple[bool, Optional[str]]:
    old_id = str(old_plugin.get("plugin_id") or (old_plugin.get("ru") or {}).get("id") or "").strip()
    if old_id and plugin.get("id") != old_id:
        return False, "pending_file_id_mismatch"
    new_version = plugin.get("version", "")
    old_version = old_plugin.get("ru", {}).get("version") or old_plugin.get("en", {}).get("version") or ""
    
    if not new_version:
        return False, "missing_version"

    if not meets_min_supported(plugin.get("min_version")):
        return False, "min_version_too_low"

    if not old_version:
        return True, None

    cmp = compare_versions(new_version, old_version)
    if cmp == 0:
        return False, "version_same"
    if cmp < 0:
        return False, "version_lower"

    return True, None


def check_duplicate_pending(
    plugin_id: str,
    plugin_name: str,
    exclude_user_id: Optional[int] = None,
) -> Tuple[bool, Optional[str]]:
    from core.request_store import get_requests

    pending = [req for status in ("pending", "draft", "rework", "approved", "scheduled") for req in get_requests(status=status)]

    slug = make_slug(plugin_name)
    target_id = (plugin_id or "").lower()

    for req in pending:
        payload = req.get("payload", {})

        if (
            req.get("status") == "draft"
            and exclude_user_id is not None
            and payload.get("user_id") == exclude_user_id
        ):
            continue

        req_plugin = payload.get("plugin", {})
        req_id = req_plugin.get("id", "")
        req_name = req_plugin.get("name", "")
        req_slug = make_slug(req_name)

        if req_id and req_id.lower() == target_id:
            return True, req.get("id")

        if req_slug == slug:
            return True, req.get("id")

    return False, None




def _blocklist() -> list[str]:
    from bot.cache import get_config

    cfg = get_config()
    raw = cfg.get("plugin_blocklist") if isinstance(cfg, dict) else None
    return [str(x).strip().lower() for x in raw if str(x).strip()] if isinstance(raw, list) else []


def is_plugin_blocked(plugin_id: str) -> bool:
    target = str(plugin_id or "").strip().lower()
    return bool(target) and target in _blocklist()


def block_plugin(plugin_id: str) -> bool:
    from core.storage import load_config, save_config
    from bot.cache import invalidate

    target = str(plugin_id or "").strip()
    if not target or is_plugin_blocked(target):
        return False
    cfg = load_config()
    items = cfg.get("plugin_blocklist")
    items = list(items) if isinstance(items, list) else []
    items.append(target)
    cfg["plugin_blocklist"] = items
    save_config(cfg)
    invalidate("config")
    return True


def validate_request_replacement(entry: Dict[str, Any], plugin: Dict[str, Any]) -> Tuple[bool, Optional[str]]:
    if not can_edit_request(entry):
        return False, "resubmit_expired"
    payload = entry.get("payload") or {}
    expected_id = str((payload.get("plugin") or {}).get("id") or "").strip()
    if not expected_id or str(plugin.get("id") or "").strip() != expected_id:
        return False, "pending_file_id_mismatch"
    if is_plugin_blocked(expected_id):
        return False, "plugin_blocked"
    if not meets_min_supported(plugin.get("min_version")):
        return False, "min_version_too_low"
    if entry.get("type") == "update":
        old_plugin = find_plugin_by_slug(payload.get("update_slug")) if payload.get("update_slug") else None
        return validate_update_submission(plugin, old_plugin or payload.get("old_plugin") or {})
    return True, None
