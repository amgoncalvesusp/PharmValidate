from __future__ import annotations

import os
import shutil
import stat
from hashlib import sha256
from pathlib import Path

_CHUNK_BYTES = 1024 * 1024

type FileIdentity = tuple[int, int]
type LockIdentity = tuple[int, int, int]


class BundleIoError(RuntimeError):
    pass


def snapshot_regular_source(
    root: Path,
    source_path: Path,
    label: str,
    snapshot: Path,
) -> tuple[str, int, FileIdentity]:
    source_path = _source_path(root, source_path, label)
    try:
        before = source_path.stat(follow_symlinks=False)
        _require_regular_metadata(before, label)
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(source_path, flags)
        try:
            opened = os.fstat(descriptor)
            _require_regular_metadata(opened, label)
            unchanged = os.path.samestat(before, opened) and (
                before.st_size,
                before.st_mtime_ns,
            ) == (opened.st_size, opened.st_mtime_ns)
        except Exception:
            os.close(descriptor)
            raise
        if not unchanged:
            os.close(descriptor)
            raise BundleIoError(f"Bundle source '{label}' changed during verified open.")
    except OSError as exc:
        raise BundleIoError(f"Bundle source '{label}' is unavailable: {exc}") from exc
    digest, size, after = _copy_verified_descriptor(descriptor, snapshot, label)
    if (opened.st_size, opened.st_mtime_ns, opened.st_ctime_ns) != (
        after.st_size,
        after.st_mtime_ns,
        after.st_ctime_ns,
    ):
        raise BundleIoError(f"Bundle source '{label}' changed while being snapshotted.")
    return digest, size, (opened.st_dev, opened.st_ino)


def _copy_verified_descriptor(
    descriptor: int, snapshot: Path, label: str
) -> tuple[str, int, os.stat_result]:
    digest = sha256()
    size = 0
    with os.fdopen(descriptor, "rb") as source, snapshot.open("xb") as target:
        try:
            for chunk in iter(lambda: source.read(_CHUNK_BYTES), b""):
                size += len(chunk)
                digest.update(chunk)
                target.write(chunk)
            target.flush()
            os.fsync(target.fileno())
            after = os.fstat(source.fileno())
        except OSError as exc:
            raise BundleIoError(f"Failed to snapshot bundle source '{label}': {exc}") from exc
    return digest.hexdigest(), size, after


def _source_path(root: Path, source: Path, label: str) -> Path:
    root = root.resolve()
    raw = source if source.is_absolute() else root / source
    try:
        relative = raw.relative_to(root)
    except ValueError as exc:
        raise BundleIoError(f"Bundle source '{label}' escapes project root.") from exc
    cursor = root
    for part in relative.parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise BundleIoError(f"Bundle source '{label}' must not be symlinked.")
    return raw


def _require_regular_metadata(metadata: os.stat_result, label: str) -> None:
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    if not stat.S_ISREG(metadata.st_mode) or (
        getattr(metadata, "st_file_attributes", 0) & reparse_flag
    ):
        raise BundleIoError(f"Bundle source '{label}' must be a regular file, not reparse data.")


def acquire_import_lock(destination: Path) -> tuple[Path, LockIdentity]:
    lock_path = destination.parent / f".{destination.name}.import.lock"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    try:
        descriptor = os.open(lock_path, flags, 0o600)
    except FileExistsError as exc:
        raise BundleIoError(f"Import to '{destination}' is already in progress.") from exc
    try:
        metadata = os.fstat(descriptor)
        return lock_path, (metadata.st_dev, metadata.st_ino, metadata.st_ctime_ns)
    finally:
        os.close(descriptor)


def release_import_lock(path: Path, identity: LockIdentity) -> None:
    try:
        metadata = path.stat(follow_symlinks=False)
        observed = (metadata.st_dev, metadata.st_ino, metadata.st_ctime_ns)
        if observed == identity and metadata.st_size == 0:
            path.unlink(missing_ok=True)
    except OSError:
        pass


def path_identity(path: Path) -> FileIdentity:
    metadata = path.stat(follow_symlinks=False)
    return metadata.st_dev, metadata.st_ino


def remove_owned_tree(path: Path, identity: FileIdentity) -> None:
    try:
        if path_identity(path) == identity and not path.is_symlink():
            shutil.rmtree(path)
    except OSError:
        pass


def remove_temp_tree(path: Path) -> None:
    if path.exists():
        shutil.rmtree(path)


def fsync_directory(directory: Path) -> None:
    try:
        descriptor = os.open(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    except OSError:
        return
    try:
        os.fsync(descriptor)
    except OSError:
        pass
    finally:
        os.close(descriptor)


__all__ = [
    "BundleIoError",
    "acquire_import_lock",
    "fsync_directory",
    "path_identity",
    "release_import_lock",
    "remove_owned_tree",
    "remove_temp_tree",
    "snapshot_regular_source",
]
