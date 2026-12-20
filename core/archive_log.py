from __future__ import annotations

import hashlib
import json
import queue
import re
import sqlite3
import time
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from itertools import islice
from pathlib import Path
from threading import Event, Lock, Thread

from core.storage_layout import DATA_DIR


ARCHIVE_PATH = DATA_DIR / "archive.sqlite3"
_schema_lock = Lock()
_writer_lock = Lock()
_write_queue = queue.SimpleQueue()
_writer_thread = None
_ready_path = None
_BATCH_SIZE = 200
_BATCH_WAIT = 0.15
_FLUSH = object()
_STOP = object()
_token = re.compile(r"(?<![\w-])\d{7,12}:[A-Za-z0-9_-]{30,60}(?![\w-])")
_secret_fields = {"bot_token", "api_hash", "api_id", "session_string", "string_session", "password", "secret_token"}


def _safe(value):
    if isinstance(value, dict):
        return {str(key): "[redacted]" if str(key).lower() in _secret_fields else _safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_safe(item) for item in value]
    if isinstance(value, str):
        return _token.sub("[redacted]", value)
    return value


def _json(value):
    return json.dumps(_safe(value), ensure_ascii=False, sort_keys=True, default=str, separators=(",", ":"))


def _ensure_schema(path: Path):
    global _ready_path
    with _schema_lock:
        if _ready_path != path or not path.is_file():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch(mode=0o600, exist_ok=True)
            with closing(sqlite3.connect(path, timeout=15)) as conn:
                conn.execute("PRAGMA auto_vacuum=INCREMENTAL")
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA synchronous=NORMAL")
                conn.executescript("""
                    CREATE TABLE IF NOT EXISTS events (
                        id INTEGER PRIMARY KEY, event_key TEXT UNIQUE,
                        kind TEXT NOT NULL, recorded_at TEXT NOT NULL, payload TEXT NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS delivery (
                        channel_id INTEGER NOT NULL, stream TEXT NOT NULL, position INTEGER NOT NULL,
                        PRIMARY KEY (channel_id, stream)
                    );
                    CREATE TABLE IF NOT EXISTS files (
                        id INTEGER PRIMARY KEY, sha256 TEXT UNIQUE NOT NULL,
                        path TEXT NOT NULL, size INTEGER NOT NULL, retry_at REAL NOT NULL DEFAULT 0
                    );
                    CREATE TABLE IF NOT EXISTS media (
                        id INTEGER PRIMARY KEY, file_id TEXT UNIQUE NOT NULL,
                        kind TEXT NOT NULL, filename TEXT, size INTEGER,
                        path TEXT, retry_at REAL NOT NULL DEFAULT 0
                    );
                    CREATE TABLE IF NOT EXISTS request_cards (
                        channel_id INTEGER NOT NULL, request_id TEXT NOT NULL, state TEXT NOT NULL,
                        PRIMARY KEY (channel_id, request_id)
                    );
                    CREATE TABLE IF NOT EXISTS upload_paths (
                        path TEXT PRIMARY KEY, sha256 TEXT NOT NULL, size INTEGER NOT NULL, mtime_ns INTEGER NOT NULL,
                        signature TEXT NOT NULL, pending INTEGER NOT NULL DEFAULT 1, retry_at REAL NOT NULL DEFAULT 0
                    );
                    CREATE INDEX IF NOT EXISTS upload_paths_pending ON upload_paths (mtime_ns DESC, path) WHERE pending=1;
                    CREATE TABLE IF NOT EXISTS upload_copies (
                        channel_id INTEGER NOT NULL, sha256 TEXT NOT NULL, part_bytes INTEGER NOT NULL,
                        verified INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (channel_id, sha256)
                    );
                    CREATE INDEX IF NOT EXISTS upload_copies_verified ON upload_copies (sha256) WHERE verified=1;
                    CREATE TABLE IF NOT EXISTS upload_parts (
                        channel_id INTEGER NOT NULL, sha256 TEXT NOT NULL, part INTEGER NOT NULL,
                        size INTEGER NOT NULL, message_id INTEGER NOT NULL, file_id TEXT NOT NULL,
                        PRIMARY KEY (channel_id, sha256, part)
                    );
                """)
                if "source" not in {row[1] for row in conn.execute("PRAGMA table_info(media)")}:
                    conn.execute("ALTER TABLE media ADD COLUMN source TEXT")
            _ready_path = path


@contextmanager
def connection():
    path = ARCHIVE_PATH
    _ensure_schema(path)
    with closing(sqlite3.connect(path, timeout=15)) as conn:
        conn.execute("PRAGMA synchronous=NORMAL")
        with conn:
            yield conn


def _prepare_row(kind, payload, key, now):
    value = _json(payload)
    if key is True:
        key = f"{kind}:{hashlib.sha256(value.encode()).hexdigest()}"
    return (key, kind, now, value)


def _writer_loop():
    conn = None
    conn_path = None
    try:
        while True:
            item = _write_queue.get()
            batch = []
            flushes = []
            stopping = False
            if item[0] is _STOP:
                stopping = True
            elif item[0] is _FLUSH:
                flushes.append(item[1])
            else:
                batch.append(item)
                deadline = time.monotonic() + _BATCH_WAIT
                while len(batch) < _BATCH_SIZE:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    try:
                        nxt = _write_queue.get(timeout=remaining)
                    except queue.Empty:
                        break
                    if nxt[0] is _STOP:
                        stopping = True
                        break
                    if nxt[0] is _FLUSH:
                        flushes.append(nxt[1])
                        break
                    batch.append(nxt)
            if flushes or stopping:
                while True:
                    try:
                        nxt = _write_queue.get_nowait()
                    except queue.Empty:
                        break
                    if nxt[0] is _STOP:
                        stopping = True
                    elif nxt[0] is _FLUSH:
                        flushes.append(nxt[1])
                    else:
                        batch.append(nxt)
            if batch:
                idx = 0
                while idx < len(batch):
                    target_path = batch[idx][0]
                    chunk = []
                    while idx < len(batch) and batch[idx][0] == target_path and len(chunk) < _BATCH_SIZE:
                        _, kind, payload, key, now = batch[idx]
                        chunk.append(_prepare_row(kind, payload, key, now))
                        idx += 1
                    try:
                        if conn is None or conn_path != target_path or not target_path.is_file():
                            if conn is not None:
                                conn.close()
                                conn = None
                                conn_path = None
                            _ensure_schema(target_path)
                            conn = sqlite3.connect(target_path, timeout=15)
                            conn.execute("PRAGMA journal_mode=WAL")
                            conn.execute("PRAGMA synchronous=NORMAL")
                            conn_path = target_path
                        with conn:
                            conn.executemany(
                                "INSERT OR IGNORE INTO events (event_key, kind, recorded_at, payload) VALUES (?,?,?,?)",
                                chunk,
                            )
                    except Exception:
                        if conn is not None:
                            try:
                                conn.close()
                            except Exception:
                                pass
                            conn = None
                            conn_path = None
            if flushes and conn is not None and conn_path != ARCHIVE_PATH:
                try:
                    conn.close()
                except Exception:
                    pass
                conn = None
                conn_path = None
            for event in flushes:
                event.set()
            if stopping:
                break
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def _ensure_writer():
    global _writer_thread
    if _writer_thread is not None and _writer_thread.is_alive():
        return
    with _writer_lock:
        if _writer_thread is None or not _writer_thread.is_alive():
            _writer_thread = Thread(target=_writer_loop, name="archive-log-writer", daemon=True)
            _writer_thread.start()


def enqueue_event(kind, payload, key=None):
    _ensure_writer()
    _write_queue.put((ARCHIVE_PATH, kind, payload, key, datetime.now(timezone.utc).isoformat()))


def flush_queue(timeout=5.0):
    thread = _writer_thread
    if thread is None or not thread.is_alive():
        if _write_queue.empty():
            return
        _ensure_writer()
    done = Event()
    _write_queue.put((_FLUSH, done))
    done.wait(timeout)


def record_events(events):
    flush_queue()
    now = datetime.now(timezone.utc).isoformat()
    source = iter(events)
    while batch := list(islice(source, 200)):
        rows = [_prepare_row(kind, payload, key, now) for kind, payload, key in batch]
        with connection() as conn:
            conn.executemany("INSERT OR IGNORE INTO events (event_key, kind, recorded_at, payload) VALUES (?,?,?,?)", rows)


def record_event(kind, payload, key=None):
    record_events([(kind, payload, key)])


def record_file(path, digest, size):
    with connection() as conn:
        conn.execute("INSERT OR IGNORE INTO files (sha256, path, size) VALUES (?,?,?)", (digest, str(path), size))


def known_files():
    with connection() as conn:
        return {(path, size) for path, size in conn.execute("SELECT path, size FROM files")}


def upload_signatures():
    with connection() as conn:
        return dict(conn.execute("SELECT path, signature FROM upload_paths"))


def record_upload_paths(rows):
    with connection() as conn:
        conn.executemany("INSERT OR IGNORE INTO files (path, sha256, size) VALUES (?,?,?)", (row[:3] for row in rows))
        conn.executemany("""
            INSERT INTO upload_paths (path, sha256, size, mtime_ns, signature) VALUES (?,?,?,?,?)
            ON CONFLICT (path) DO UPDATE SET sha256=excluded.sha256, size=excluded.size, mtime_ns=excluded.mtime_ns,
                signature=excluded.signature, pending=1, retry_at=0
            WHERE upload_paths.signature<>excluded.signature
        """, rows)


def next_upload_path(now):
    with connection() as conn:
        return conn.execute("""
            SELECT files.id, uploads.path, uploads.sha256, uploads.size, uploads.signature
            FROM upload_paths AS uploads JOIN files ON files.sha256=uploads.sha256
            WHERE uploads.pending=1 AND uploads.retry_at<=? ORDER BY uploads.mtime_ns DESC, uploads.path LIMIT 1
        """, (now,)).fetchone()


def retry_upload_path(path, signature, when):
    with connection() as conn:
        conn.execute("UPDATE upload_paths SET retry_at=? WHERE path=? AND signature=?", (when, path, signature))


def finish_upload_path(path, signature):
    with connection() as conn:
        conn.execute("UPDATE upload_paths SET pending=0 WHERE path=? AND signature=?", (path, signature))


def begin_upload_copy(channel_id, digest, part_bytes):
    with connection() as conn:
        conn.execute("INSERT OR IGNORE INTO upload_copies (channel_id, sha256, part_bytes) VALUES (?,?,?)",
                     (channel_id, digest, part_bytes))
        return conn.execute("SELECT part_bytes, verified FROM upload_copies WHERE channel_id=? AND sha256=?",
                            (channel_id, digest)).fetchone()


def record_upload_part(channel_id, digest, part, size, message_id, file_id):
    with connection() as conn:
        conn.execute("""
            INSERT OR IGNORE INTO upload_parts (channel_id, sha256, part, size, message_id, file_id) VALUES (?,?,?,?,?,?)
        """, (channel_id, digest, part, size, message_id, file_id))


def _upload_parts(conn, channel_id, digest):
    return conn.execute("""
        SELECT part, size, message_id, file_id FROM upload_parts WHERE channel_id=? AND sha256=? ORDER BY part
    """, (channel_id, digest)).fetchall()


def upload_parts(channel_id, digest):
    with connection() as conn:
        return _upload_parts(conn, channel_id, digest)


def verify_upload_copy(channel_id, digest):
    with connection() as conn:
        conn.execute("UPDATE upload_copies SET verified=1 WHERE channel_id=? AND sha256=?", (channel_id, digest))


def discard_unverified_upload_copy(channel_id, digest):
    with connection() as conn:
        if conn.execute("DELETE FROM upload_copies WHERE channel_id=? AND sha256=? AND verified=0",
                        (channel_id, digest)).rowcount:
            conn.execute("DELETE FROM upload_parts WHERE channel_id=? AND sha256=?", (channel_id, digest))


def verified_upload_path(path):
    with connection() as conn:
        return conn.execute("""
            SELECT path.sha256, path.size, path.mtime_ns, path.signature FROM upload_paths AS path
            WHERE path.path=? AND EXISTS (SELECT 1 FROM upload_copies AS copy WHERE copy.sha256=path.sha256 AND copy.verified=1)
        """, (path,)).fetchone()


def verified_upload_copies(digest):
    with connection() as conn:
        channels = conn.execute("SELECT channel_id FROM upload_copies WHERE sha256=? AND verified=1", (digest,)).fetchall()
        return [(channel, _upload_parts(conn, channel, digest)) for channel, in channels]


def position(channel_id, stream):
    with connection() as conn:
        row = conn.execute("SELECT position FROM delivery WHERE channel_id=? AND stream=?", (channel_id, stream)).fetchone()
    return row[0] if row else 0


def advance(channel_id, stream, value):
    with connection() as conn:
        conn.execute("""
            INSERT INTO delivery (channel_id, stream, position) VALUES (?,?,?)
            ON CONFLICT (channel_id, stream) DO UPDATE SET position=max(position,excluded.position)
        """, (channel_id, stream, value))


def next_events(after, limit=3000):
    flush_queue()
    with connection() as conn:
        return conn.execute("SELECT id, kind, recorded_at, payload FROM events WHERE id>? ORDER BY id LIMIT ?", (after, limit)).fetchall()


def prune_events(upto, batch_size=5000):
    flush_queue()
    total = 0
    cursor = 0
    while True:
        with connection() as conn:
            ids = [row[0] for row in conn.execute(
                "SELECT id FROM events WHERE id>? AND id<=? AND payload<>'' ORDER BY id LIMIT ?",
                (cursor, upto, batch_size),
            )]
            if not ids:
                break
            cursor = ids[-1]
            total += conn.execute(
                "UPDATE events SET payload='' WHERE id BETWEEN ? AND ? AND payload<>''",
                (ids[0], ids[-1]),
            ).rowcount
    return total


def purge_old_events(
    api_log_days: int = 7,
    update_days: int = 14,
    other_days: int = 60,
    max_upto: int | None = None,
    batch_size: int = 5000,
    max_batches: int = 20,
) -> int:
    flush_queue()
    if batch_size <= 0 or max_batches <= 0 or not ARCHIVE_PATH.is_file():
        return 0
    _ensure_schema(ARCHIVE_PATH)
    now = datetime.now(timezone.utc)
    api_cutoff = (now - timedelta(days=api_log_days)).isoformat()
    update_cutoff = (now - timedelta(days=update_days)).isoformat()
    other_cutoff = (now - timedelta(days=other_days)).isoformat()
    total = 0
    with closing(sqlite3.connect(ARCHIVE_PATH, timeout=15)) as conn:
        conn.execute("PRAGMA synchronous=NORMAL")
        row = conn.execute("SELECT position FROM delivery WHERE channel_id=0 AND stream='purge_cursor'").fetchone()
        cursor = row[0] if row else 0
        bounds = conn.execute("SELECT MIN(id), MAX(id) FROM events").fetchone()
        if not bounds or bounds[0] is None:
            return 0
        min_id, max_id = bounds
        lo = conn.execute("SELECT MIN(id) FROM events WHERE id>?", (cursor,)).fetchone()[0]
        if lo is None:
            lo = min_id
        for batch_num in range(1, max_batches + 1):
            hi = min(lo + batch_size - 1, max_id)
            with conn:
                if max_upto is None:
                    deleted = conn.execute(
                        """
                        DELETE FROM events
                        WHERE id BETWEEN ? AND ?
                          AND (
                              (kind IN ('telegram.api', 'log') AND recorded_at < ?)
                              OR (kind = 'telegram.update' AND recorded_at < ?)
                              OR (kind NOT IN ('telegram.api', 'log', 'telegram.update') AND recorded_at < ?)
                          )
                        """,
                        (lo, hi, api_cutoff, update_cutoff, other_cutoff),
                    ).rowcount
                else:
                    deleted = conn.execute(
                        """
                        DELETE FROM events
                        WHERE id BETWEEN ? AND ?
                          AND (
                              (kind IN ('telegram.api', 'log') AND recorded_at < ?)
                              OR (kind = 'telegram.update' AND recorded_at < ?)
                              OR (kind NOT IN ('telegram.api', 'log', 'telegram.update') AND recorded_at < ? AND id <= ?)
                          )
                        """,
                        (lo, hi, api_cutoff, update_cutoff, other_cutoff, max_upto),
                    ).rowcount
                total += deleted
                next_lo = conn.execute("SELECT MIN(id) FROM events WHERE id>?", (hi,)).fetchone()[0]
                next_cursor = 0 if next_lo is None else hi
                conn.execute(
                    "INSERT OR REPLACE INTO delivery (channel_id, stream, position) VALUES (0, 'purge_cursor', ?)",
                    (next_cursor,),
                )
            if batch_num % 10 == 0:
                conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
            if next_lo is None:
                break
            lo = next_lo
    return total


def compact(min_waste_bytes=32 * 1024 * 1024):
    flush_queue()
    if not ARCHIVE_PATH.is_file():
        return False
    with closing(sqlite3.connect(ARCHIVE_PATH, timeout=15, isolation_level=None)) as conn:
        auto_vac = conn.execute("PRAGMA auto_vacuum").fetchone()[0]
        freelist = conn.execute("PRAGMA freelist_count").fetchone()[0]
        page_size = conn.execute("PRAGMA page_size").fetchone()[0]
        if auto_vac != 2 or freelist <= 0 or freelist * page_size < min_waste_bytes:
            conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
            return False
        conn.execute("PRAGMA incremental_vacuum(2000)").fetchall()
        conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
    return True


def initialize_readable_feed(channel_id, previous_channel_id=0):
    flush_queue()
    with connection() as conn:
        conn.execute("""
            INSERT OR IGNORE INTO delivery (channel_id, stream, position)
            VALUES (?, 'readable', COALESCE(
                (SELECT position FROM delivery WHERE channel_id=? AND stream='readable'),
                (SELECT MAX(id) FROM events), 0
            ))
        """, (channel_id, previous_channel_id))


def load_request_card(channel_id, request_id):
    with connection() as conn:
        row = conn.execute("SELECT state FROM request_cards WHERE channel_id=? AND request_id=?", (channel_id, request_id)).fetchone()
    return json.loads(row[0]) if row else {}


def save_request_card(channel_id, request_id, state):
    with connection() as conn:
        conn.execute("""
            INSERT INTO request_cards (channel_id, request_id, state) VALUES (?,?,?)
            ON CONFLICT (channel_id, request_id) DO UPDATE SET state=excluded.state
        """, (channel_id, request_id, _json(state)))


def next_file(channel_id, chunk_size, now):
    with connection() as conn:
        return conn.execute("""
            SELECT files.id, sha256, path, size, COALESCE(delivery.position, 0)
            FROM files LEFT JOIN delivery ON delivery.channel_id=? AND delivery.stream='file:' || files.id
            WHERE retry_at<=? AND path NOT LIKE 'media/%' AND COALESCE(delivery.position, 0)<max(1,(size+?-1)/?)
            ORDER BY files.id LIMIT 1
        """, (channel_id, now, chunk_size, chunk_size)).fetchone()


def retry_file(file_id, now):
    with connection() as conn:
        conn.execute("UPDATE files SET retry_at=? WHERE id=?", (now, file_id))


def record_media(rows):
    rows = [tuple(row) + (None,) * (5 - len(row)) for row in rows]
    with connection() as conn:
        conn.executemany("INSERT OR IGNORE INTO media (file_id, kind, filename, size, source) VALUES (?,?,?,?,?)", rows)


def next_media(now):
    with connection() as conn:
        return conn.execute("SELECT id, file_id, kind, path, source FROM media WHERE kind<>'sticker' AND (path IS NULL OR path NOT LIKE 'channel:%') AND retry_at<=? ORDER BY id LIMIT 1", (now,)).fetchone()


def update_media(media_id, path=None, retry_at=0):
    with connection() as conn:
        conn.execute("UPDATE media SET path=?,retry_at=? WHERE id=?", (path, retry_at, media_id))


def snapshot_archive(destination: Path):
    flush_queue()
    if not ARCHIVE_PATH.is_file():
        return None
    with connection() as source, closing(sqlite3.connect(destination)) as target:
        source.backup(target)
    return destination
