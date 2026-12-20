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
