from __future__ import annotations

import re
import sqlite3
import threading
import time
from contextlib import closing
from typing import List, Tuple

from core.storage import DATA_DIR, load_stats, save_stats

_SAFE_TOKEN = re.compile(r"^[a-zA-Z0-9_~:/.-]{1,120}$")
_metrics_lock = threading.Lock()


def _record_web_metric(event: str, target: str, source: str) -> None:
    clean_target = str(target or "").strip()[:120]
    clean_source = str(source or "").strip()[:40]
    if clean_target and not _SAFE_TOKEN.fullmatch(clean_target):
        clean_target = re.sub(r"[^a-zA-Z0-9_~:/.-]+", "-", clean_target)[:120]
    if clean_source and not _SAFE_TOKEN.fullmatch(clean_source):
        clean_source = ""
    if not clean_target:
        return
    path = DATA_DIR / "web_metrics.sqlite3"
    now = int(time.time())
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with _metrics_lock, closing(sqlite3.connect(str(path), timeout=2)) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts INTEGER NOT NULL,
                    event TEXT NOT NULL,
                    target TEXT NOT NULL DEFAULT '',
                    source TEXT NOT NULL DEFAULT ''
                )
                """
            )
            conn.execute(
                "INSERT INTO events (ts, event, target, source) VALUES (?, ?, ?, ?)",
                (now, event, clean_target, clean_source),
            )
            conn.commit()
    except OSError:
        return
    except sqlite3.Error:
        return


def record_plugin_open(slug: str, source: str = "bot") -> None:
    slug = str(slug or "").strip()
    if not slug:
        return
    doc = load_stats()
    opens = doc.get("plugin_opens")
    if not isinstance(opens, dict):
        opens = {}
    opens[slug] = int(opens.get(slug, 0) or 0) + 1
    doc["plugin_opens"] = opens
    doc["total_opens"] = int(doc.get("total_opens", 0) or 0) + 1
    save_stats(doc)
    _record_web_metric("plugin_open", slug, source)


def record_plugin_inline(slug: str) -> None:
    slug = str(slug or "").strip()
    if not slug:
        return
    _record_web_metric("plugin_share", slug, "inline")


def top_plugin_opens(limit: int = 10) -> List[Tuple[str, int]]:
    opens = load_stats().get("plugin_opens") or {}
    items = [(str(k), int(v or 0)) for k, v in opens.items() if int(v or 0) > 0]
    items.sort(key=lambda kv: -kv[1])
    return items[:limit]


def total_plugin_opens() -> int:
    return int(load_stats().get("total_opens", 0) or 0)
