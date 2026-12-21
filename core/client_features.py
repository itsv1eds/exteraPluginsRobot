import html
import os
import re
import sqlite3
import stat
from contextlib import closing
from pathlib import Path
from threading import Lock

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_DEFAULT_DATA_DIR = _PROJECT_ROOT / "data"
_DB_FILENAME = "client_features.sqlite3"
_TABLE_NAME = "client_features"
_CACHE_LOCK = Lock()
_FEATURES_CACHE: dict[str, tuple[tuple[str, int, int], dict]] = {}
_CYRILLIC_MAP = {
    "а": "a", "б": "b", "в": "v", "г": "g", "ґ": "g", "д": "d", "е": "e", "ё": "e",
    "є": "ye", "ж": "zh", "з": "z", "и": "i", "і": "i", "ї": "yi", "й": "y", "к": "k",
    "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t",
    "у": "u", "ф": "f", "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}


def invalidate_client_features_cache(db_path: Path | None = None) -> None:
    with _CACHE_LOCK:
        if db_path is not None:
            _FEATURES_CACHE.pop(str(Path(db_path).resolve()), None)
        else:
            _FEATURES_CACHE.clear()


def _writable_client_features_db_path(db_path: Path | None = None) -> Path:
    if db_path is not None:
        return Path(db_path)
    env_path = os.environ.get("CLIENT_FEATURES_SQLITE_PATH", "").strip()
    if env_path:
        return Path(env_path)
    data_dir = os.environ.get("DATA_DIR", "").strip()
    if data_dir:
        return Path(data_dir) / _DB_FILENAME
    return _DEFAULT_DATA_DIR / _DB_FILENAME


def client_features_db_path() -> Path:
    env_path = os.environ.get("CLIENT_FEATURES_SQLITE_PATH", "").strip()
    if env_path:
        return Path(env_path)
    data_dir = Path(os.environ.get("DATA_DIR") or _DEFAULT_DATA_DIR)
    candidate = data_dir / _DB_FILENAME
    if candidate.exists():
        return candidate
    return _DEFAULT_DATA_DIR / _DB_FILENAME


def init_client_features_db(db_path: Path) -> sqlite3.Connection:
    resolved = Path(db_path)
    resolved.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(resolved))
    conn.row_factory = sqlite3.Row
    conn.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {_TABLE_NAME} (
            id TEXT PRIMARY KEY,
            client TEXT NOT NULL,
            category_ru TEXT NOT NULL,
            category_en TEXT NOT NULL,
            title_ru TEXT NOT NULL,
            title_en TEXT NOT NULL,
            description_ru TEXT NOT NULL,
            description_en TEXT NOT NULL,
            link TEXT NOT NULL,
            link_alias TEXT NOT NULL DEFAULT '',
            keywords TEXT NOT NULL DEFAULT '',
            is_hidden INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    conn.execute(
        f"CREATE INDEX IF NOT EXISTS idx_client_features_client ON {_TABLE_NAME}(client)"
    )
    conn.execute(
        f"CREATE INDEX IF NOT EXISTS idx_client_features_hidden ON {_TABLE_NAME}(is_hidden)"
    )
    conn.commit()
    return conn


def _connect_readonly(db_path: Path | None = None) -> sqlite3.Connection | None:
    resolved = Path(db_path) if db_path is not None else client_features_db_path()
    if not resolved.exists() or not resolved.is_file():
        return None
    try:
        conn = sqlite3.connect(f"{resolved.resolve().as_uri()}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (_TABLE_NAME,),
        ).fetchone()
        if row is None:
            conn.close()
            return None
        return conn
    except sqlite3.Error:
        return None


def _row_to_dict(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "client": row["client"],
        "category_ru": row["category_ru"],
        "category_en": row["category_en"],
        "title_ru": row["title_ru"],
        "title_en": row["title_en"],
        "description_ru": row["description_ru"],
        "description_en": row["description_en"],
        "link": row["link"],
        "link_alias": row["link_alias"],
        "keywords": row["keywords"],
        "is_hidden": int(row["is_hidden"]),
    }


def _normalize(text: str) -> str:
    return (text or "").casefold().replace("ё", "е").strip()


def _load_features_cache(db_path: Path | None = None) -> dict | None:
    target = Path(db_path) if db_path is not None else client_features_db_path()
    try:
        resolved = target.resolve()
        st = resolved.stat()
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode):
        return None
    resolved_str = str(resolved)
    key = (resolved_str, st.st_mtime_ns, st.st_size)
    cached = _FEATURES_CACHE.get(resolved_str)
    if cached is not None and cached[0] == key:
        return cached[1]
    with _CACHE_LOCK:
        cached = _FEATURES_CACHE.get(resolved_str)
        if cached is not None and cached[0] == key:
            return cached[1]
        conn = _connect_readonly(resolved)
        if conn is None:
            return None
        with closing(conn):
            rows = conn.execute(
                f"SELECT * FROM {_TABLE_NAME} "
                "ORDER BY is_hidden DESC, client ASC, category_en ASC, title_en ASC, id ASC"
            ).fetchall()
        items = [_row_to_dict(row) for row in rows]
        by_id = {item["id"]: item for item in items}
        entries = [
            (
                item,
                _normalize(item["title_ru"]),
                _normalize(item["title_en"]),
                _normalize(item["category_ru"]),
                _normalize(item["category_en"]),
                _normalize(item["description_ru"]),
                _normalize(item["description_en"]),
                _normalize(item["keywords"]),
                _normalize(item["link_alias"]),
                _normalize(item["client"]),
                _normalize(item["link"]),
            )
            for item in items
        ]
        bundle = {"items": items, "by_id": by_id, "entries": entries}
        if len(_FEATURES_CACHE) >= 16:
            _FEATURES_CACHE.clear()
        _FEATURES_CACHE[resolved_str] = (key, bundle)
        return bundle


def count_client_features(db_path: Path | None = None) -> int:
    bundle = _load_features_cache(db_path)
    return len(bundle["items"]) if bundle is not None else 0


def get_client_feature(feature_id: str, db_path: Path | None = None) -> dict | None:
    if not feature_id:
        return None
    bundle = _load_features_cache(db_path)
    if bundle is None:
        return None
    item = bundle["by_id"].get(feature_id)
    return dict(item) if item is not None else None


def list_client_features(
    client: str | None = None,
    hidden_only: bool = False,
    offset: int = 0,
    limit: int = 20,
    db_path: Path | None = None,
) -> tuple[list[dict], int]:
    bundle = _load_features_cache(db_path)
    if bundle is None:
        return [], 0
    items = bundle["items"]
    client_norm = client.strip().lower() if client and client.strip() else ""
    if client_norm or hidden_only:
        filtered = [
            item
            for item in items
            if (not client_norm or item["client"].lower() == client_norm)
            and (not hidden_only or item["is_hidden"] == 1)
        ]
    else:
        filtered = items
    safe_offset = max(0, int(offset))
    safe_limit = max(1, int(limit))
    return [dict(item) for item in filtered[safe_offset : safe_offset + safe_limit]], len(filtered)


def _score_entry(entry: tuple, q_norm: str, tokens: list[str]) -> int:
    _, t_ru, t_en, c_ru, c_en, d_ru, d_en, kw, alias, cl, lnk = entry

    if t_ru == q_norm or t_en == q_norm:
        return 6000
    if t_ru.startswith(q_norm) or t_en.startswith(q_norm):
        return 5000
    if q_norm in t_ru or q_norm in t_en:
        return 4000
    if alias and alias == q_norm:
        return 3500
    if (
        q_norm in kw
        or q_norm in alias
        or q_norm in c_ru
        or q_norm in c_en
        or q_norm in cl
        or q_norm in lnk
    ):
        return 3000
    if q_norm in d_ru or q_norm in d_en:
        return 2000

    if len(tokens) > 1:
        combined = " ".join((t_ru, t_en, kw, alias, c_ru, c_en, cl, d_ru, d_en, lnk))
        if all(tok in combined for tok in tokens):
            title_hits = sum(1 for tok in tokens if tok in t_ru or tok in t_en)
            kw_hits = sum(
                1
                for tok in tokens
                if tok in kw or tok in alias or tok in c_ru or tok in c_en or tok in cl
            )
            return 1000 + title_hits * 100 + kw_hits * 20

    return 0


def _score_feature(item: dict, q_norm: str, tokens: list[str]) -> int:
    return _score_entry(
        (
            item,
            _normalize(item["title_ru"]),
            _normalize(item["title_en"]),
            _normalize(item["category_ru"]),
            _normalize(item["category_en"]),
            _normalize(item["description_ru"]),
            _normalize(item["description_en"]),
            _normalize(item["keywords"]),
            _normalize(item["link_alias"]),
            _normalize(item["client"]),
            _normalize(item["link"]),
        ),
        q_norm,
        tokens,
    )


def search_client_features(
    query: str,
    client: str | None = None,
    limit: int = 30,
    db_path: Path | None = None,
) -> list[dict]:
    q_norm = _normalize(query)
    if not q_norm:
        return []
    bundle = _load_features_cache(db_path)
    if bundle is None:
        return []
    tokens = [tok for tok in re.split(r"\s+", q_norm) if tok]
    safe_limit = max(1, int(limit))
    client_norm = client.strip().lower() if client and client.strip() else ""
    scored: list[tuple[int, dict]] = []
    for entry in bundle["entries"]:
        item = entry[0]
        if client_norm and item["client"].lower() != client_norm:
            continue
        score = _score_entry(entry, q_norm, tokens)
        if score > 0:
            scored.append((score, item))
    scored.sort(
        key=lambda pair: (
            -pair[0],
            pair[1]["client"],
            pair[1]["title_en"].casefold(),
            pair[1]["id"],
        )
    )
    return [dict(item) for _, item in scored[:safe_limit]]


def format_feature_title(item: dict, lang: str = "ru") -> str:
    code = (lang or "ru").strip().lower().split("-")[0].split("_")[0]
    title_ru = (item.get("title_ru") or "").strip()
    title_en = (item.get("title_en") or "").strip()
    if code in ("ru", "ua", "uk"):
        return title_ru or title_en
    return title_en or title_ru


def format_feature_link(item: dict, lang: str = "ru") -> str:
    title = format_feature_title(item, lang)
    link = (item.get("link") or "").strip()
    client = (item.get("client") or "").strip()
    escaped_title = html.escape(title)
    escaped_link = html.escape(link, quote=True)
    escaped_client = html.escape(client)
    return f'<a href="{escaped_link}">{escaped_title}</a> ({escaped_client})'


def _client_tag(client: str) -> str:
    low = (client or "").strip().lower()
    if "extera" in low:
        return "extera_"
    if "ayu" in low:
        return "ayu_"
    if low == "tg" or "telegram" in low:
        return "tg_"
    return "feat_"


def make_client_feature_id(client: str, title: str, existing_ids: set[str]) -> str:
    tag = _client_tag(client)
    translit = "".join(_CYRILLIC_MAP.get(ch, ch) for ch in str(title or "").lower())
    slug = re.sub(r"[^a-z0-9]+", "_", translit)
    slug = re.sub(r"_+", "_", slug).strip("_")
    max_body = 32 - len(tag)
    body = (slug[:max_body].rstrip("_") if slug else "") or "item"
    base = f"{tag}{body}"[:32]
    if base not in existing_ids:
        return base
    idx = 2
    while True:
        suffix = f"_{idx}"
        prefix_len = max(1, 32 - len(suffix))
        head = base[:prefix_len].rstrip("_") or "f"
        candidate = f"{head}{suffix}"[:32]
        if candidate not in existing_ids:
            return candidate
        idx += 1


def _ensure_writable_conn(target: Path) -> sqlite3.Connection:
    if target.exists() and target.is_file():
        conn = sqlite3.connect(str(target))
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (_TABLE_NAME,),
        ).fetchone()
        if row is not None:
            return conn
        conn.close()
    return init_client_features_db(target)


def add_client_feature(
    client: str,
    title_ru: str,
    title_en: str = "",
    link: str = "",
    category_ru: str = "Другое",
    category_en: str = "Other",
    description_ru: str = "",
    description_en: str = "",
    keywords: str = "",
    is_hidden: bool = False,
    db_path: Path | None = None,
) -> dict:
    target = _writable_client_features_db_path(db_path)
    clean_client = (client or "").strip()
    clean_title_en = (title_en or "").strip() or (title_ru or "").strip()
    clean_title_ru = (title_ru or "").strip() or clean_title_en
    clean_category_ru = (category_ru or "").strip() or "Другое"
    clean_category_en = (category_en or "").strip() or "Other"
    clean_description_ru = (description_ru or "").strip()
    clean_description_en = (description_en or "").strip()
    clean_link = (link or "").strip()
    clean_keywords = (keywords or "").strip()
    hidden_int = 1 if is_hidden else 0

    with closing(_ensure_writable_conn(target)) as conn:
        existing_ids = {
            row[0] for row in conn.execute(f"SELECT id FROM {_TABLE_NAME}").fetchall()
        }
        feature_id = make_client_feature_id(
            clean_client,
            clean_title_en or clean_title_ru,
            existing_ids,
        )
        conn.execute(
            f"INSERT INTO {_TABLE_NAME} "
            "(id, client, category_ru, category_en, title_ru, title_en, "
            "description_ru, description_en, link, link_alias, keywords, is_hidden) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                feature_id,
                clean_client,
                clean_category_ru,
                clean_category_en,
                clean_title_ru,
                clean_title_en,
                clean_description_ru,
                clean_description_en,
                clean_link,
                "",
                clean_keywords,
                hidden_int,
            ),
        )
        conn.commit()

    invalidate_client_features_cache(target)
    return {
        "id": feature_id,
        "client": clean_client,
        "category_ru": clean_category_ru,
        "category_en": clean_category_en,
        "title_ru": clean_title_ru,
        "title_en": clean_title_en,
        "description_ru": clean_description_ru,
        "description_en": clean_description_en,
        "link": clean_link,
        "link_alias": "",
        "keywords": clean_keywords,
        "is_hidden": hidden_int,
    }


def delete_client_feature(feature_id: str, db_path: Path | None = None) -> bool:
    if not feature_id:
        return False
    target = _writable_client_features_db_path(db_path)
    if not target.exists() or not target.is_file():
        return False
    with closing(sqlite3.connect(str(target))) as conn:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (_TABLE_NAME,),
        ).fetchone()
        if row is None:
            return False
        cursor = conn.execute(f"DELETE FROM {_TABLE_NAME} WHERE id = ?", (feature_id,))
        conn.commit()
        deleted = cursor.rowcount > 0
    invalidate_client_features_cache(target)
    return deleted
