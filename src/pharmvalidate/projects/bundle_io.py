"""Low-level, fail-closed filesystem operations for project bundles."""

from __future__ import annotations

import ctypes
import errno
import os
import shutil
import stat
import sys
import tempfile
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

_CHUNK_BYTES = 1024 * 1024
_AT_FDCWD = -100
_RENAME_NOREPLACE = 1
_RENAME_EXCL = 0x00000004
_NATIVE_OPEN = os.open
_NATIVE_STAT = os.stat

type FileIdentity = tuple[int, int]
type LockIdentity = tuple[int, int, int]


class BundleIoError(RuntimeError):
    pass


@dataclass(frozen=True)
class OwnedDirectory:
    identity: FileIdentity
    descriptor: int | None
    birth_ns: int | None = None


def create_owned_temp_directory(parent: Path, prefix: str) -> tuple[Path, OwnedDirectory]:
    path = Path(tempfile.mkdtemp(prefix=prefix, dir=parent))
    owner: OwnedDirectory | None = None
    try:
        owner = _pin_owned_directory(path)
        if path_identity(path) != owner.identity:
            raise BundleIoError("Temporary directory identity changed during creation.")
        return path, owner
    except Exception:
        if owner is not None:
            try:
                remove_owned_tree(path, owner)
            finally:
                release_owned_directory(owner)
        raise


def _pin_owned_directory(path: Path) -> OwnedDirectory:
    before = path.stat(follow_symlinks=False)
    _require_directory_metadata(before, str(path), require_attributes=os.name == "nt")
    if os.name == "nt":
        return OwnedDirectory(
            (before.st_dev, before.st_ino),
            None,
            getattr(before, "st_birthtime_ns", before.st_ctime_ns),
        )
    if not _posix_descriptor_traversal_supported() or not shutil.rmtree.avoids_symlink_attacks:
        raise BundleIoError("Safe descriptor-relative directory cleanup is unavailable.")
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        _require_same_file(before, os.fstat(descriptor), str(path))
        return OwnedDirectory((before.st_dev, before.st_ino), descriptor)
    except Exception:
        os.close(descriptor)
        raise


def release_owned_directory(owner: OwnedDirectory) -> None:
    if owner.descriptor is not None:
        os.close(owner.descriptor)


def snapshot_regular_source(
    root: Path,
    source_path: Path,
    label: str,
    snapshot: Path,
    *,
    max_bytes: int | None = None,
) -> tuple[str, int, FileIdentity]:
    _validate_optional_byte_limit(max_bytes)
    descriptor, opened = _open_verified_source(root, source_path, label)
    digest, size, after = _copy_verified_descriptor(
        descriptor,
        snapshot,
        label,
        max_bytes=max_bytes,
    )
    if _metadata_signature(opened) != _metadata_signature(after):
        raise BundleIoError(f"Bundle source '{label}' changed while being snapshotted.")
    return digest, size, (opened.st_dev, opened.st_ino)


def verified_source_identity(
    root: Path, source_path: Path, label: str, *, missing_ok: bool = False
) -> FileIdentity | None:
    try:
        descriptor, metadata = _open_verified_source(root, source_path, label)
    except BundleIoError as exc:
        if missing_ok and isinstance(exc.__cause__, FileNotFoundError):
            return None
        raise
    os.close(descriptor)
    return metadata.st_dev, metadata.st_ino


def _open_verified_source(root: Path, source: Path, label: str) -> tuple[int, os.stat_result]:
    root, parts = _source_components(root, source, label)
    try:
        if os.name == "nt":
            return _open_windows_source(root, parts, label)
        if os.name == "posix":
            return _open_posix_source(root, parts, label)
    except BundleIoError:
        raise
    except OSError as exc:
        raise BundleIoError(f"Bundle source '{label}' is unavailable: {exc}") from exc
    raise BundleIoError("Safe source verification is unavailable on this platform.")


def _open_posix_source(
    root: Path, parts: tuple[str, ...], label: str
) -> tuple[int, os.stat_result]:
    if not _posix_descriptor_traversal_supported():
        raise BundleIoError("Safe descriptor-relative source traversal is unavailable.")
    directory_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    root_before = root.stat(follow_symlinks=False)
    _require_directory_metadata(root_before, label)
    root_descriptor = os.open(root, directory_flags)
    current = root_descriptor
    try:
        _require_same_file(root_before, os.fstat(root_descriptor), label)
        for component in parts[:-1]:
            parent_before = _stat_posix_directory(component, current, label)
            next_descriptor = os.open(component, directory_flags, dir_fd=current)
            try:
                _require_directory_metadata(os.fstat(next_descriptor), label)
                _require_same_file(parent_before, os.fstat(next_descriptor), label)
            except Exception:
                os.close(next_descriptor)
                raise
            if current != root_descriptor:
                os.close(current)
            current = next_descriptor
        before = _stat_posix_leaf(parts[-1], current, label)
        descriptor = os.open(parts[-1], os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), dir_fd=current)
        try:
            metadata = os.fstat(descriptor)
            _require_regular_metadata(metadata, label, require_attributes=False)
            _require_same_file(before, metadata, label)
            return descriptor, metadata
        except Exception:
            os.close(descriptor)
            raise
    finally:
        if current != root_descriptor:
            os.close(current)
        os.close(root_descriptor)


def _posix_descriptor_traversal_supported() -> bool:
    return (
        hasattr(os, "O_DIRECTORY")
        and hasattr(os, "O_NOFOLLOW")
        and _NATIVE_OPEN in os.supports_dir_fd
        and _NATIVE_STAT in os.supports_dir_fd
        and _NATIVE_STAT in os.supports_follow_symlinks
    )


def _stat_posix_directory(component: str, directory: int, label: str) -> os.stat_result:
    metadata = os.stat(component, dir_fd=directory, follow_symlinks=False)
    _require_directory_metadata(metadata, label)
    return metadata


def _stat_posix_leaf(component: str, directory: int, label: str) -> os.stat_result:
    metadata = os.stat(component, dir_fd=directory, follow_symlinks=False)
    _require_regular_metadata(metadata, label, require_attributes=False)
    return metadata


def _open_windows_source(
    root: Path, parts: tuple[str, ...], label: str
) -> tuple[int, os.stat_result]:
    source = root.joinpath(*parts)
    before = _windows_component_state(root, parts, label)
    _require_within_root(root, source, label)
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
    descriptor = os.open(source, flags)
    try:
        opened = os.fstat(descriptor)
        _require_regular_metadata(opened, label, require_attributes=True)
        after = _windows_component_state(root, parts, label)
        _require_within_root(root, source, label)
        if before != after or before[-1][:2] != (opened.st_dev, opened.st_ino):
            raise BundleIoError(f"Bundle source '{label}' changed during verified traversal.")
        return descriptor, opened
    except Exception:
        os.close(descriptor)
        raise


def _windows_component_state(
    root: Path, parts: tuple[str, ...], label: str
) -> tuple[tuple[int, int, int], ...]:
    result: list[tuple[int, int, int]] = []
    paths = (root, *(root.joinpath(*parts[:index]) for index in range(1, len(parts) + 1)))
    for index, path in enumerate(paths):
        metadata = path.stat(follow_symlinks=False)
        if index == len(paths) - 1:
            _require_regular_metadata(metadata, label, require_attributes=True)
        else:
            _require_directory_metadata(metadata, label, require_attributes=True)
        result.append((metadata.st_dev, metadata.st_ino, metadata.st_ctime_ns))
    return tuple(result)


def _source_components(root: Path, source: Path, label: str) -> tuple[Path, tuple[str, ...]]:
    root = root.resolve(strict=True)
    raw = source if source.is_absolute() else root / source
    try:
        relative = raw.relative_to(root)
    except ValueError as exc:
        raise BundleIoError(f"Bundle source '{label}' escapes project root.") from exc
    if not relative.parts:
        raise BundleIoError(f"Bundle source '{label}' must name a file.")
    return root, relative.parts


def _require_within_root(root: Path, source: Path, label: str) -> None:
    try:
        source.resolve(strict=True).relative_to(root)
    except (OSError, ValueError) as exc:
        raise BundleIoError(
            f"Bundle source '{label}' failed safe reparse-point verification."
        ) from exc


def _require_regular_metadata(
    metadata: os.stat_result, label: str, *, require_attributes: bool
) -> None:
    _require_not_reparse(metadata, label, require_attributes=require_attributes)
    if not stat.S_ISREG(metadata.st_mode):
        raise BundleIoError(f"Bundle source '{label}' must be a regular file.")


def _require_directory_metadata(
    metadata: os.stat_result, label: str, *, require_attributes: bool = False
) -> None:
    _require_not_reparse(metadata, label, require_attributes=require_attributes)
    if not stat.S_ISDIR(metadata.st_mode):
        raise BundleIoError(f"Bundle source '{label}' parent must be a directory.")


def _require_not_reparse(metadata: os.stat_result, label: str, *, require_attributes: bool) -> None:
    attributes = getattr(metadata, "st_file_attributes", None)
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    if require_attributes and (attributes is None or not reparse_flag):
        raise BundleIoError("Safe Windows reparse-point verification is unavailable.")
    if attributes is not None and attributes & reparse_flag:
        raise BundleIoError(f"Bundle source '{label}' must not contain reparse points.")


def _require_same_file(before: os.stat_result, after: os.stat_result, label: str) -> None:
    if not os.path.samestat(before, after) or _metadata_signature(before) != _metadata_signature(
        after
    ):
        raise BundleIoError(f"Bundle source '{label}' changed during verified traversal.")


def _metadata_signature(metadata: os.stat_result) -> tuple[int, int, int, int, int]:
    return (
        metadata.st_dev,
        metadata.st_ino,
        metadata.st_size,
        metadata.st_mtime_ns,
        metadata.st_ctime_ns,
    )


def _copy_verified_descriptor(
    descriptor: int,
    snapshot: Path,
    label: str,
    *,
    max_bytes: int | None,
) -> tuple[str, int, os.stat_result]:
    digest = sha256()
    size = 0
    snapshot_identity: os.stat_result | None = None
    try:
        with os.fdopen(descriptor, "rb") as source, snapshot.open("xb") as target:
            snapshot_identity = os.fstat(target.fileno())
            for chunk in iter(lambda: source.read(_CHUNK_BYTES), b""):
                size += len(chunk)
                if max_bytes is not None and size > max_bytes:
                    raise BundleIoError(
                        f"Bundle source '{label}' exceeds the {max_bytes}-byte limit."
                    )
                digest.update(chunk)
                target.write(chunk)
            target.flush()
            os.fsync(target.fileno())
            after = os.fstat(source.fileno())
    except OSError as exc:
        _remove_owned_snapshot(snapshot, snapshot_identity)
        raise BundleIoError(f"Failed to snapshot bundle source '{label}': {exc}") from exc
    except Exception:
        _remove_owned_snapshot(snapshot, snapshot_identity)
        raise
    return digest.hexdigest(), size, after


def _validate_optional_byte_limit(max_bytes: int | None) -> None:
    if max_bytes is not None and (isinstance(max_bytes, bool) or max_bytes <= 0):
        raise ValueError("max_bytes must be a positive integer when provided.")


def _remove_owned_snapshot(path: Path, identity: os.stat_result | None) -> None:
    if identity is None:
        return
    try:
        if os.path.samestat(identity, path.stat(follow_symlinks=False)) and not path.is_symlink():
            path.unlink()
    except OSError:
        pass


def publish_directory_no_replace(source: Path, destination: Path) -> None:
    if source.parent.resolve() != destination.parent.resolve():
        raise BundleIoError("Bundle publication requires sibling source and destination paths.")
    if os.name == "nt":
        _publish_windows(source, destination)
    elif sys.platform.startswith("linux"):
        _publish_linux(source, destination)
    elif sys.platform == "darwin":
        _publish_macos(source, destination)
    else:
        raise BundleIoError("Atomic no-replace directory publication is unsupported here.")


def _publish_windows(source: Path, destination: Path) -> None:
    try:
        os.rename(source, destination)
    except FileExistsError as exc:
        raise BundleIoError(f"Import destination '{destination}' already exists.") from exc
    except OSError as exc:
        if getattr(exc, "winerror", None) in {80, 183}:
            raise BundleIoError(f"Import destination '{destination}' already exists.") from exc
        raise BundleIoError(f"Atomic bundle publication failed: {exc}") from exc


def _publish_linux(source: Path, destination: Path) -> None:
    libc = ctypes.CDLL(None, use_errno=True)
    renameat2 = getattr(libc, "renameat2", None)
    if renameat2 is None:
        raise BundleIoError("Linux renameat2 no-replace publication is unavailable.")
    renameat2.argtypes = [
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_uint,
    ]
    renameat2.restype = ctypes.c_int
    result = renameat2(
        _AT_FDCWD,
        os.fsencode(source),
        _AT_FDCWD,
        os.fsencode(destination),
        _RENAME_NOREPLACE,
    )
    if result != 0:
        _raise_publish_errno(destination, ctypes.get_errno(), "Linux renameat2")


def _publish_macos(source: Path, destination: Path) -> None:
    libc = ctypes.CDLL(None, use_errno=True)
    renamex = getattr(libc, "renamex_np", None)
    if renamex is None:
        raise BundleIoError("macOS renamex_np exclusive publication is unavailable.")
    renamex.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
    renamex.restype = ctypes.c_int
    result = renamex(os.fsencode(source), os.fsencode(destination), _RENAME_EXCL)
    if result != 0:
        _raise_publish_errno(destination, ctypes.get_errno(), "macOS renamex_np")


def _raise_publish_errno(destination: Path, error: int, operation: str) -> None:
    if error in {errno.EEXIST, errno.ENOTEMPTY}:
        raise BundleIoError(f"Import destination '{destination}' already exists.")
    if error in {errno.ENOSYS, errno.ENOTSUP, errno.EINVAL}:
        raise BundleIoError(f"{operation} no-replace publication is unsupported.")
    raise BundleIoError(f"Atomic bundle publication failed: {os.strerror(error)}")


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


def remove_owned_tree(path: Path, owner: OwnedDirectory) -> None:
    """Delete only a still-owned root; POSIX content deletion is descriptor-anchored.

    Keeping the descriptor open throughout the operation prevents inode reuse.
    A renamed/replaced pathname can never redirect recursive removal elsewhere.
    """
    try:
        if not _matches_owned_directory(path, owner):
            return
        if owner.descriptor is not None:
            _remove_posix_contents(owner.descriptor)
            if _matches_owned_directory(path, owner):
                path.rmdir()
        else:
            shutil.rmtree(path)
    except OSError:
        pass


def _matches_owned_directory(path: Path, owner: OwnedDirectory) -> bool:
    metadata = path.stat(follow_symlinks=False)
    try:
        _require_directory_metadata(metadata, str(path), require_attributes=os.name == "nt")
    except BundleIoError:
        return False
    if (metadata.st_dev, metadata.st_ino) != owner.identity:
        return False
    if owner.descriptor is not None:
        return os.path.samestat(metadata, os.fstat(owner.descriptor))
    return getattr(metadata, "st_birthtime_ns", metadata.st_ctime_ns) == owner.birth_ns


def _remove_posix_contents(descriptor: int) -> None:
    with os.scandir(descriptor) as entries:
        for entry in entries:
            if entry.is_dir(follow_symlinks=False):
                shutil.rmtree(entry.name, dir_fd=descriptor)
            else:
                os.unlink(entry.name, dir_fd=descriptor)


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
    "OwnedDirectory",
    "acquire_import_lock",
    "create_owned_temp_directory",
    "fsync_directory",
    "path_identity",
    "publish_directory_no_replace",
    "release_import_lock",
    "release_owned_directory",
    "remove_owned_tree",
    "snapshot_regular_source",
    "verified_source_identity",
]
