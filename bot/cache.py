import asyncio
import time
from typing import Any, Callable, Dict, List, Optional

from core.storage import load_config, load_icons, load_plugins
from core.categories import CATEGORY_KEYS
from bot.icons import CATEGORY_ICONS
from bot.languages import SUPPORTED_LANGUAGES
from bot.texts import t

_cache: Dict[str, Any] = {}
_cache_time: Dict[str, float] = {}
_TTL = 30.0
_lock = asyncio.Lock()


def _get_cached_sync(key: str, loader: Callable, ttl: float = _TTL) -> Any:
    now = time.time()
    if key in _cache and (now - _cache_time.get(key, 0)) < ttl:
        return _cache[key]
    
    data = loader()
    _cache[key] = data
    _cache_time[key] = now
    return data


async def _get_cached_async(key: str, loader: Callable, ttl: float = _TTL) -> Any:
    now = time.time()
    
    if key in _cache and (now - _cache_time.get(key, 0)) < ttl:
        return _cache[key]
    
    async with _lock:
        if key in _cache and (now - _cache_time.get(key, 0)) < ttl:
            return _cache[key]
        
        data = await asyncio.to_thread(loader)
        _cache[key] = data
        _cache_time[key] = now
        return data


def invalidate(key: Optional[str] = None) -> None:
    if key:
        _cache.pop(key, None)
        _cache_time.pop(key, None)
    else:
        _cache.clear()
        _cache_time.clear()


def get_config() -> Dict[str, Any]:
    return _get_cached_sync("config", load_config, ttl=300)


def get_icons() -> List[Dict[str, Any]]:
    from core.catalog import list_published_icons

    return list_published_icons()


def get_categories() -> List[Dict[str, Any]]:
    categories: List[Dict[str, Any]] = []
    for key in CATEGORY_KEYS:
        categories.append(
            {
                "key": key,
                **{lang: t(f"category_{key}_label_btn", lang) for lang in SUPPORTED_LANGUAGES},
                **{f"tag_{lang}": t(f"category_{key}_tag", lang) for lang in SUPPORTED_LANGUAGES},
                "emoji_id": CATEGORY_ICONS[key],
            }
        )
    return categories


def _get_admin_list(key: str) -> set:
    out: set = set()
    for raw in get_config().get(key, []) or []:
        try:
            out.add(int(raw))
        except (TypeError, ValueError):
            continue
    return out


ROLE_SUPER = "super"
ROLE_ADMIN = "admin"


def get_owners() -> set:
    return _get_admin_list("owners")


def get_admins_super() -> set:
    return _get_admin_list("admins_super") | get_owners()


def get_admins_regular() -> set:
    return (
        _get_admin_list("admins")
        | _get_admin_list("admins_plugins")
        | _get_admin_list("admins_icons")
    )


def get_admins() -> set:
    return get_admins_super() | get_admins_regular()


def get_admins_plugins() -> set:
    return get_admins()


def get_admins_icons() -> set:
    return get_admins()


def get_admin_role(user_id: int) -> Optional[str]:
    try:
        uid = int(user_id)
    except (TypeError, ValueError):
        return None
    if uid in get_admins_super():
        return ROLE_SUPER
    if uid in get_admins_regular():
        return ROLE_ADMIN
    return None


async def get_config_async() -> Dict[str, Any]:
    return await _get_cached_async("config", load_config, ttl=300)


async def get_plugins_async() -> List[Dict[str, Any]]:
    data = await _get_cached_async("plugins", load_plugins)
    return data.get("plugins", [])


async def get_icons_async() -> List[Dict[str, Any]]:
    data = await _get_cached_async("icons", load_icons)
    return data.get("iconpacks", [])


async def preload_cache() -> None:
    await get_config_async()
    await get_plugins_async()
    await get_icons_async()
