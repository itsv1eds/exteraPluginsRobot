from __future__ import annotations

import argparse
import json
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any


RETIRED_DOC_KEYS = ("meta:quiz", "init:quiz", "meta:stenka", "meta:snowflake")
POSTER_RETENTION_DAYS = 90
DRAFT_RETENTION_DAYS = 14


def _parse_dt(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (table,),
        ).fetchone()
        is not None
    )


def _open_readonly(path: Path) -> sqlite3.Connection:
    resolved = path.resolve()
    try:
        conn = sqlite3.connect(resolved.as_uri() + "?mode=ro", uri=True, timeout=15)
    except sqlite3.OperationalError:
        conn = sqlite3.connect(resolved, timeout=15)
        conn.execute("PRAGMA query_only=ON")
    return conn


def _delivery_upto(conn: sqlite3.Connection) -> int | None:
    if not _table_exists(conn, "delivery"):
        return None
    rows = conn.execute(
        "SELECT position FROM delivery WHERE channel_id<>0 AND stream IN ('events', 'readable')"
    ).fetchall()
    if not rows:
        return None
    return min(int(row[0]) for row in rows)


def _events_filter(
    api_cutoff: str,
    update_cutoff: str,
    other_cutoff: str,
    upto: int | None,
    ignore_delivery: bool,
) -> tuple[str, tuple[Any, ...]]:
    if upto is None:
        return (
            "((kind IN ('telegram.api', 'log') AND recorded_at < ?) "
            "OR (kind = 'telegram.update' AND recorded_at < ?) "
            "OR (kind NOT IN ('telegram.api', 'log', 'telegram.update') AND recorded_at < ?))",
            (api_cutoff, update_cutoff, other_cutoff),
        )
    if ignore_delivery:
        return (
            "((kind IN ('telegram.api', 'log') AND recorded_at < ?) "
            "OR (kind = 'telegram.update' AND recorded_at < ?) "
            "OR (kind NOT IN ('telegram.api', 'log', 'telegram.update') AND recorded_at < ? AND id <= ?))",
            (api_cutoff, update_cutoff, other_cutoff, upto),
        )
    return (
        "(id <= ? AND ("
        "(kind IN ('telegram.api', 'log') AND recorded_at < ?) "
        "OR (kind = 'telegram.update' AND recorded_at < ?) "
        "OR (kind NOT IN ('telegram.api', 'log', 'telegram.update') AND recorded_at < ?)"
        "))",
        (upto, api_cutoff, update_cutoff, other_cutoff),
    )


def _archive_file_size(path: Path) -> int:
    total = path.stat().st_size if path.is_file() else 0
    wal = Path(str(path) + "-wal")
    if wal.is_file():
        total += wal.stat().st_size
    return total


def cleanup_archive(
    archive_path: Path,
    *,
    apply: bool = False,
    api_log_days: int = 7,
    update_days: int = 14,
    other_days: int = 60,
    batch_size: int = 5000,
    sleep_ms: int = 25,
    ignore_delivery: bool = False,
    offline_vacuum: bool = False,
) -> dict[str, Any]:
    stats: dict[str, Any] = {
        "exists": archive_path.is_file(),
        "api_log": 0,
        "updates": 0,
        "other": 0,
        "deleted_total": 0,
        "estimated_freed_bytes": 0,
        "freed_bytes": 0,
        "delivery_upto": None,
        "auto_vacuum_before": None,
        "auto_vacuum_after": None,
    }
    if not stats["exists"]:
        return stats

    now = datetime.now(timezone.utc)
    api_cutoff = (now - timedelta(days=api_log_days)).isoformat()
    update_cutoff = (now - timedelta(days=update_days)).isoformat()
    other_cutoff = (now - timedelta(days=other_days)).isoformat()
    size_before = _archive_file_size(archive_path)

    conn = sqlite3.connect(archive_path, timeout=30) if apply else _open_readonly(archive_path)
    try:
        if apply:
            conn.execute("PRAGMA synchronous=NORMAL")
        stats["auto_vacuum_before"] = conn.execute("PRAGMA auto_vacuum").fetchone()[0]
        freelist = conn.execute("PRAGMA freelist_count").fetchone()[0]
        page_size = conn.execute("PRAGMA page_size").fetchone()[0]
        stats["estimated_freed_bytes"] += freelist * page_size
        if not _table_exists(conn, "events"):
            return stats

        upto = _delivery_upto(conn)
        stats["delivery_upto"] = upto
        where_sql, where_params = _events_filter(
            api_cutoff, update_cutoff, other_cutoff, upto, ignore_delivery
        )
        bounds = conn.execute("SELECT MIN(id), MAX(id) FROM events").fetchone()
        if bounds and bounds[0] is not None:
            min_id, max_id = bounds
            scan_max = min(max_id, upto) if (upto is not None and not ignore_delivery) else max_id
            lo = min_id if min_id <= scan_max else None
            batches = 0
            scanned = 0
            last_report = 0
            while lo is not None:
                hi = min(lo + batch_size - 1, scan_max)
                counts = conn.execute(
                    f"""
                    SELECT
                        COALESCE(SUM(CASE WHEN kind IN ('telegram.api', 'log') THEN 1 ELSE 0 END), 0),
                        COALESCE(SUM(CASE WHEN kind = 'telegram.update' THEN 1 ELSE 0 END), 0),
                        COALESCE(SUM(CASE WHEN kind NOT IN ('telegram.api', 'log', 'telegram.update') THEN 1 ELSE 0 END), 0),
                        COALESCE(SUM(length(payload) + length(COALESCE(event_key, '')) + length(kind) + length(recorded_at) + 64), 0)
                    FROM events
                    WHERE id BETWEEN ? AND ? AND {where_sql}
                    """,
                    (lo, hi, *where_params),
                ).fetchone()
                stats["api_log"] += int(counts[0])
                stats["updates"] += int(counts[1])
                stats["other"] += int(counts[2])
                stats["estimated_freed_bytes"] += int(counts[3])
                if apply and (counts[0] or counts[1] or counts[2]):
                    with conn:
                        deleted = conn.execute(
                            f"DELETE FROM events WHERE id BETWEEN ? AND ? AND {where_sql}",
                            (lo, hi, *where_params),
                        ).rowcount
                    stats["deleted_total"] += deleted
                batches += 1
                scanned += hi - lo + 1
                if apply and batches % 10 == 0:
                    conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
                if scanned // 100_000 > last_report:
                    last_report = scanned // 100_000
                    print(
                        f"[archive] scanned~={scanned} matched={stats['api_log'] + stats['updates'] + stats['other']} deleted={stats['deleted_total']}",
                        flush=True,
                    )
                next_lo = conn.execute(
                    "SELECT MIN(id) FROM events WHERE id>? AND id<=?",
                    (hi, scan_max),
                ).fetchone()[0]
                lo = next_lo
                if apply and lo is not None and sleep_ms > 0:
                    time.sleep(sleep_ms / 1000.0)
    finally:
        conn.close()

    if apply:
        with closing(sqlite3.connect(archive_path, timeout=30, isolation_level=None)) as vconn:
            if offline_vacuum:
                if vconn.execute("PRAGMA auto_vacuum").fetchone()[0] != 2:
                    vconn.execute("PRAGMA auto_vacuum=INCREMENTAL")
                vconn.execute("VACUUM")
                vconn.execute("CREATE INDEX IF NOT EXISTS idx_events_recorded_at ON events(recorded_at)")
                vconn.execute("PRAGMA wal_checkpoint(PASSIVE)")
            else:
                auto_vac = vconn.execute("PRAGMA auto_vacuum").fetchone()[0]
                if auto_vac == 2:
                    freelist = vconn.execute("PRAGMA freelist_count").fetchone()[0]
                    while freelist > 0:
                        vconn.execute("PRAGMA incremental_vacuum(2000)").fetchall()
                        new_freelist = vconn.execute("PRAGMA freelist_count").fetchone()[0]
                        if new_freelist >= freelist:
                            break
                        freelist = new_freelist
                        if sleep_ms > 0:
                            time.sleep(sleep_ms / 1000.0)
                vconn.execute("PRAGMA wal_checkpoint(PASSIVE)")
            stats["auto_vacuum_after"] = vconn.execute("PRAGMA auto_vacuum").fetchone()[0]
        size_after = _archive_file_size(archive_path)
        stats["freed_bytes"] = max(0, size_before - size_after)
    else:
        stats["auto_vacuum_after"] = stats["auto_vacuum_before"]
    return stats


def _is_prunable_post(post: Any, cutoff: datetime) -> bool:
    if not isinstance(post, dict):
        return False
    status = post.get("status")
    if status not in ("deleted", "canceled", "failed") and not (status == "sent" and not post.get("delete_at")):
        return False
    moment = _parse_dt(post.get("run_at") or post.get("created_at"))
    return moment is not None and moment < cutoff


def cleanup_admin(
    admin_path: Path,
    *,
    apply: bool = False,
    offline_vacuum: bool = False,
) -> dict[str, Any]:
    stats: dict[str, Any] = {
        "exists": admin_path.is_file(),
        "moderation_weeks_keys": 0,
        "templates_archive_trimmed": 0,
        "retired_docs": 0,
        "poster_posts_pruned": 0,
        "drafts_pruned": 0,
        "estimated_freed_bytes": 0,
        "freed_bytes": 0,
    }
    if not stats["exists"]:
        return stats

    now = datetime.now(timezone.utc)
    now_iso = now.isoformat()
    poster_cutoff = now - timedelta(days=POSTER_RETENTION_DAYS)
    draft_cutoff = now - timedelta(days=DRAFT_RETENTION_DAYS)
    size_before = _archive_file_size(admin_path)

    conn = sqlite3.connect(admin_path, timeout=30) if apply else _open_readonly(admin_path)
    try:
        if apply:
            conn.execute("PRAGMA synchronous=NORMAL")
        if _table_exists(conn, "documents"):
            row = conn.execute("SELECT CAST(value AS BLOB) FROM documents WHERE key='meta:stats'").fetchone()
            if row:
                try:
                    doc = json.loads(row[0])
                except Exception:
                    doc = None
                if isinstance(doc, dict) and isinstance(doc.get("moderation_weeks"), dict) and doc["moderation_weeks"]:
                    weeks = doc["moderation_weeks"]
                    stats["moderation_weeks_keys"] = len(weeks)
                    stats["estimated_freed_bytes"] += len(json.dumps(weeks, ensure_ascii=False).encode("utf-8"))
                    if apply:
                        doc["moderation_weeks"] = {}
                        with conn:
                            conn.execute(
                                "UPDATE documents SET value=?, updated_at=? WHERE key='meta:stats'",
                                (json.dumps(doc, ensure_ascii=False), now_iso),
                            )

            row = conn.execute("SELECT CAST(value AS BLOB) FROM documents WHERE key='app_config'").fetchone()
            if row:
                try:
                    doc = json.loads(row[0])
                except Exception:
                    doc = None
                if isinstance(doc, dict) and isinstance(doc.get("templates_archive"), list) and len(doc["templates_archive"]) > 1:
                    archive = doc["templates_archive"]
                    trimmed = archive[:-1]
                    stats["templates_archive_trimmed"] = len(trimmed)
                    stats["estimated_freed_bytes"] += len(json.dumps(trimmed, ensure_ascii=False).encode("utf-8"))
                    if apply:
                        doc["templates_archive"] = archive[-1:]
                        with conn:
                            conn.execute(
                                "UPDATE documents SET value=?, updated_at=? WHERE key='app_config'",
                                (json.dumps(doc, ensure_ascii=False), now_iso),
                            )

            placeholders = ",".join("?" for _ in RETIRED_DOC_KEYS)
            retired_rows = conn.execute(
                f"SELECT key, length(CAST(value AS BLOB)) FROM documents WHERE key IN ({placeholders})",
                RETIRED_DOC_KEYS,
            ).fetchall()
            if retired_rows:
                stats["retired_docs"] = len(retired_rows)
                stats["estimated_freed_bytes"] += sum(len(k.encode("utf-8")) + int(sz or 0) for k, sz in retired_rows)
                if apply:
                    with conn:
                        conn.execute(
                            f"DELETE FROM documents WHERE key IN ({placeholders})",
                            RETIRED_DOC_KEYS,
                        )

            row = conn.execute("SELECT CAST(value AS BLOB) FROM documents WHERE key='meta:poster'").fetchone()
            if row:
                try:
                    doc = json.loads(row[0])
                except Exception:
                    doc = None
                if isinstance(doc, dict) and isinstance(doc.get("posts"), list):
                    kept = []
                    pruned = []
                    for post in doc["posts"]:
                        if _is_prunable_post(post, poster_cutoff):
                            pruned.append(post)
                        else:
                            kept.append(post)
                    if pruned:
                        stats["poster_posts_pruned"] = len(pruned)
                        stats["estimated_freed_bytes"] += len(json.dumps(pruned, ensure_ascii=False).encode("utf-8"))
                        if apply:
                            doc["posts"] = kept
                            with conn:
                                conn.execute(
                                    "UPDATE documents SET value=?, updated_at=? WHERE key='meta:poster'",
                                    (json.dumps(doc, ensure_ascii=False), now_iso),
                                )

        if _table_exists(conn, "requests_items"):
            draft_ids: list[int] = []
            draft_rows = conn.execute(
                "SELECT sort_order, submitted_at, updated_at, CAST(payload AS BLOB) FROM requests_items WHERE status='deleted'"
            ).fetchall()
            for sort_order, submitted_at, updated_at, raw_payload in draft_rows:
                if submitted_at:
                    continue
                try:
                    entry = json.loads(raw_payload)
                except Exception:
                    continue
                if not isinstance(entry, dict):
                    continue
                if entry.get("status") != "deleted" or entry.get("archived_status") != "draft" or entry.get("submitted_at"):
                    continue
                moment = _parse_dt(entry.get("archived_at") or entry.get("updated_at") or updated_at)
                if moment is not None and moment < draft_cutoff:
                    draft_ids.append(int(sort_order))
                    stats["estimated_freed_bytes"] += len(raw_payload) + 64
            stats["drafts_pruned"] = len(draft_ids)
            if apply and draft_ids:
                for idx in range(0, len(draft_ids), 500):
                    chunk = draft_ids[idx : idx + 500]
                    placeholders = ",".join("?" for _ in chunk)
                    with conn:
                        conn.execute(
                            f"DELETE FROM requests_items WHERE sort_order IN ({placeholders})",
                            chunk,
                        )
    finally:
        conn.close()

    if apply:
        with closing(sqlite3.connect(admin_path, timeout=30, isolation_level=None)) as vconn:
            if offline_vacuum:
                vconn.execute("VACUUM")
            else:
                auto_vac = vconn.execute("PRAGMA auto_vacuum").fetchone()[0]
                if auto_vac == 2:
                    freelist = vconn.execute("PRAGMA freelist_count").fetchone()[0]
                    while freelist > 0:
                        vconn.execute("PRAGMA incremental_vacuum(2000)").fetchall()
                        new_freelist = vconn.execute("PRAGMA freelist_count").fetchone()[0]
                        if new_freelist >= freelist:
                            break
                        freelist = new_freelist
            vconn.execute("PRAGMA wal_checkpoint(PASSIVE)")
        size_after = _archive_file_size(admin_path)
        stats["freed_bytes"] = max(0, size_before - size_after)
    return stats


def cleanup_data_dir(
    data_dir: Path,
    *,
    apply: bool = False,
    api_log_days: int = 7,
    update_days: int = 14,
    other_days: int = 60,
    batch_size: int = 5000,
    sleep_ms: int = 25,
    ignore_delivery: bool = False,
    offline_vacuum: bool = False,
) -> dict[str, dict[str, Any]]:
    archive_stats = cleanup_archive(
        data_dir / "archive.sqlite3",
        apply=apply,
        api_log_days=api_log_days,
        update_days=update_days,
        other_days=other_days,
        batch_size=batch_size,
        sleep_ms=sleep_ms,
        ignore_delivery=ignore_delivery,
        offline_vacuum=offline_vacuum,
    )
    admin_stats = cleanup_admin(
        data_dir / "admin.sqlite3",
        apply=apply,
        offline_vacuum=offline_vacuum,
    )
    return {"archive": archive_stats, "admin": admin_stats}


def _fmt_bytes(num: int) -> str:
    value = float(num)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if value < 1024.0 or unit == "GiB":
            return f"{int(value)} B" if unit == "B" else f"{value:.2f} {unit}"
        value /= 1024.0
    return f"{num} B"


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", default="data")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--dry-run", action="store_false", dest="apply")
    parser.add_argument("--api-log-days", type=int, default=7)
    parser.add_argument("--update-days", type=int, default=14)
    parser.add_argument("--other-days", type=int, default=60)
    parser.add_argument("--batch-size", type=int, default=5000)
    parser.add_argument("--sleep-ms", type=int, default=25)
    parser.add_argument("--ignore-delivery", action="store_true")
    parser.add_argument("--offline-vacuum", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    data_dir = Path(args.data_dir)
    mode = "APPLY" if args.apply else "DRY-RUN"
    result = cleanup_data_dir(
        data_dir,
        apply=args.apply,
        api_log_days=args.api_log_days,
        update_days=args.update_days,
        other_days=args.other_days,
        batch_size=args.batch_size,
        sleep_ms=args.sleep_ms,
        ignore_delivery=args.ignore_delivery,
        offline_vacuum=args.offline_vacuum,
    )
    arc = result["archive"]
    adm = result["admin"]
    print(f"Mode: {mode} | data_dir={data_dir}")
    if arc["exists"]:
        arc_total = arc["api_log"] + arc["updates"] + arc["other"]
        print(
            "archive.sqlite3: "
            f"api/log={arc['api_log']} updates={arc['updates']} other={arc['other']} "
            f"total={arc_total} deleted={arc['deleted_total']} "
            f"delivery_upto={arc['delivery_upto']} auto_vacuum={arc['auto_vacuum_before']}->{arc['auto_vacuum_after']} "
            f"est_freed={_fmt_bytes(arc['estimated_freed_bytes'])} freed={_fmt_bytes(arc['freed_bytes'])}"
        )
    else:
        print("archive.sqlite3: missing")
    if adm["exists"]:
        print(
            "admin.sqlite3: "
            f"moderation_weeks_keys={adm['moderation_weeks_keys']} "
            f"templates_archive_trimmed={adm['templates_archive_trimmed']} "
            f"retired_docs={adm['retired_docs']} "
            f"poster_posts_pruned={adm['poster_posts_pruned']} "
            f"drafts_pruned={adm['drafts_pruned']} "
            f"est_freed={_fmt_bytes(adm['estimated_freed_bytes'])} freed={_fmt_bytes(adm['freed_bytes'])}"
        )
    else:
        print("admin.sqlite3: missing")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
