from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import stat
import tempfile
from contextlib import asynccontextmanager
from contextvars import ContextVar
from pathlib import Path
from weakref import WeakValueDictionary

from bot.helpers import get_uploads_dir
from core import archive_log
from core.plugin_formats import plugin_extension
from core.storage_layout import StorageError


logger = logging.getLogger(__name__)
_path_locks = WeakValueDictionary()
_leased_paths = ContextVar("leased_upload_paths", default=frozenset())
_reserved_upload_parts = {"media", "private", "sessions", "secrets", "backups", "bot_sessions"}


class ArchiveIntegrityError(OSError):
    pass


def is_managed_upload(relative: Path) -> bool:
    return (
        bool(relative.parts)
        and not _reserved_upload_parts.intersection(part.lower() for part in relative.parts)
        and not any(part.startswith((".", "submission-")) for part in relative.parts)
        and bool(plugin_extension(relative) or relative.suffix.lower() == ".icons")
    )


def _managed_path(path) -> tuple[Path, str] | None:
    if not path or not is_managed_upload(Path(Path(path).name)):
        return None
    try:
        uploads = get_uploads_dir().absolute()
    except (OSError, StorageError):
        return None
    root = uploads.resolve()
    absolute = Path(os.path.abspath(path))
    if absolute.is_relative_to(uploads):
        relative = absolute.relative_to(uploads)
    elif absolute.is_relative_to(root):
        relative = absolute.relative_to(root)
    else:
        return None
    if not is_managed_upload(relative):
        return None
    canonical = root / relative
    if canonical.resolve() != canonical:
        return None
    return canonical, str(relative)


def stat_signature(value: os.stat_result) -> str:
    return f"{value.st_dev}:{value.st_ino}:{value.st_size}:{value.st_mtime_ns}:{value.st_ctime_ns}"


def file_available(path: str | Path | None) -> bool:
    return bool(path and Path(path).is_file()) or file_is_archived(path)


def file_is_archived(path: str | Path | None) -> bool:
    if not archive_log.ARCHIVE_PATH.is_file():
        return False
    managed = _managed_path(path)
    if not managed or not (reference := archive_log.verified_upload_path(managed[1])):
        return False
    try:
        return stat_signature(managed[0].stat()).rsplit(":", 1)[0] == reference[3].rsplit(":", 1)[0]
    except FileNotFoundError:
        return True


def file_fingerprint(path: str | Path | None) -> tuple[int, int] | None:
    if not path:
        return None
    try:
        value = Path(path).stat()
        if stat.S_ISREG(value.st_mode):
            return value.st_size, value.st_mtime_ns
    except FileNotFoundError:
        managed = _managed_path(path) if archive_log.ARCHIVE_PATH.is_file() else None
        if managed and (reference := archive_log.verified_upload_path(managed[1])):
            return reference[1], reference[2]
    return None


@asynccontextmanager
async def preserve_local_file(path: str | Path):
    key = Path(path).resolve()
    lease = (key, asyncio.current_task())
    leased = _leased_paths.get()
    if lease in leased:
        yield
        return
    lock = _path_locks.get(key)
    if lock is None:
        lock = _path_locks[key] = asyncio.Lock()
    async with lock:
        token = _leased_paths.set(leased | {lease})
        try:
            yield
        finally:
            _leased_paths.reset(token)


class _DownloadSink:
    def __init__(self, stream):
        self.stream = stream
        self.digest = hashlib.sha256()
        self.remaining = 0

    def write(self, data):
        self.remaining -= len(data)
        if self.remaining < 0:
            raise ArchiveIntegrityError("archive part exceeds recorded size")
        self.digest.update(data)
        if self.stream is not None:
            self.stream.write(data)
        return len(data)

    def flush(self):
        pass


async def _download_parts(download, parts, digest, size, stream=None):
    if not parts or sum(part[1] for part in parts) != size:
        raise ArchiveIntegrityError("archive parts do not match recorded size")
    sink = _DownloadSink(stream)
    for expected, (ordinal, part_size, message_id, file_id) in enumerate(parts):
        if ordinal != expected:
            raise ArchiveIntegrityError("archive parts are incomplete")
        sink.remaining = part_size
        await download(message_id, file_id, sink)
        if sink.remaining:
            raise ArchiveIntegrityError("archive part is shorter than recorded size")
    if sink.digest.hexdigest() != digest:
        raise ArchiveIntegrityError("archive SHA-256 mismatch")


async def download_verified_parts(bot, parts, digest, size, stream=None):
    async def download(message_id, file_id, sink):
        await bot.download(file_id, destination=sink, timeout=120, seek=False)

    await _download_parts(download, parts, digest, size, stream)


async def download_verified_message_parts(bot, channel, parts, digest, size, stream=None):
    from bot.services.bot_mtproto import get_file_client
    from bot.services.plugin_files import _file_entity

    async with asyncio.timeout(600):
        client = await get_file_client()
        entity = await _file_entity(client, bot, channel)
        if (not getattr(entity, "broadcast", False) or getattr(entity, "username", None)
                or any(username.active for username in getattr(entity, "usernames", None) or ())):
            raise ArchiveIntegrityError("archive channel is not private")

        async def download(message_id, file_id, sink):
            message = await client.get_messages(entity, ids=message_id)
            if not message or not message.document:
                raise ArchiveIntegrityError("archive document is missing")
            async for chunk in client.iter_download(message.document):
                sink.write(chunk)

        await _download_parts(download, parts, digest, size, stream)


async def _restore_file(bot, reference, destination):
    from bot.services.archive import channel_ids, is_private_archive_channel, restore_journal, suppress_journal

    digest, size, _, _ = reference
    _, current = channel_ids()
    copies = await asyncio.to_thread(archive_log.verified_upload_copies, digest)
    token = suppress_journal()
    try:
        for channel, parts in sorted(copies, key=lambda copy: copy[0] != current):
            try:
                if channel != current and not is_private_archive_channel(await bot.get_chat(channel)):
                    continue
                with destination.open("wb") as stream:
                    await download_verified_parts(bot, parts, digest, size, stream)
                return True
            except Exception:
                try:
                    with destination.open("wb") as stream:
                        await download_verified_message_parts(bot, channel, parts, digest, size, stream)
                    return True
                except Exception as exc:
                    logger.warning("event=archive.restore_failed channel_id=%s type=%s", channel, type(exc).__name__)
    finally:
        restore_journal(token)
    return False


@asynccontextmanager
async def materialize_file(bot, path: str | Path | None):
    original = str(path or "")
    if original and Path(original).is_file():
        async with preserve_local_file(original):
            if Path(original).is_file():
                yield original
                return
    if bot is None or not archive_log.ARCHIVE_PATH.is_file():
        yield original
        return
    managed = _managed_path(path)
    if not managed:
        yield original
        return
    canonical, relative = managed
    async with preserve_local_file(canonical):
        if canonical.is_file():
            yield original
            return
        reference = await asyncio.to_thread(archive_log.verified_upload_path, relative)
    if not reference:
        yield original
        return
    with tempfile.TemporaryDirectory(prefix="extera-archive-") as directory:
        destination = Path(directory) / canonical.name
        if not await _restore_file(bot, reference, destination):
            raise ArchiveIntegrityError("verified archive file could not be restored")
        yield str(destination)
