"""Portable project bundles with bounded, defensive ZIP handling.

SHA-256 digests provide accidental/casual tamper detection. They are not an
authentication mechanism because a party replacing an archive can replace its
payloads and digest metadata together.
"""

from __future__ import annotations

import hmac
import json
import os
import stat
import tempfile
import unicodedata
import zipfile
from dataclasses import dataclass
from enum import StrEnum
from hashlib import sha256
from pathlib import Path
from typing import BinaryIO, Literal, cast

from pydantic import Field, field_validator, model_validator

from pharmvalidate.domain.ids import FrozenDomainModel
from pharmvalidate.version import __version__

from . import bundle_io
from .audit_log import AUDIT_LOG_FILENAME
from .schema import ProjectManifest, validate_relative_locator
from .store import PROJECT_MANIFEST_FILENAME, ProjectStore, _strict_json_loads

BUNDLE_MANIFEST_FILENAME = "bundle_manifest.json"
BUNDLE_SCHEMA_VERSION = 1
_COMMENT_PREFIX = b"PHARMVALIDATE-MANIFEST-SHA256:"
_CHUNK_BYTES = 1024 * 1024
_MAX_IDENTIFIER_BYTES = 256
_MAX_MANIFEST_BYTES = 1024 * 1024
_MAX_PATH_BYTES = 1024
_MAX_VERSION_BYTES = 128
_ZIP_TIMESTAMP = (1980, 1, 1, 0, 0, 0)
_SUPPORTED_COMPRESSION = frozenset({zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED})


class ProjectBundleError(RuntimeError):
    pass


class BundleMode(StrEnum):
    PORTABLE = "portable"
    REFERENCED = "referenced"


class BundleLimits(FrozenDomainModel):
    max_archive_bytes: int = Field(default=4 * 1024**3, gt=0, strict=True)
    max_members: int = Field(default=4096, gt=0, strict=True)
    max_member_bytes: int = Field(default=2 * 1024**3, gt=0, strict=True)
    max_total_uncompressed_bytes: int = Field(default=4 * 1024**3, gt=0, strict=True)
    max_path_bytes: int = Field(default=1024, gt=0, strict=True)
    max_compression_ratio: float = Field(default=1000.0, gt=0, strict=True, allow_inf_nan=False)


class BundleMember(FrozenDomainModel):
    path: str
    sha256: str
    size_bytes: int = Field(ge=0, strict=True)
    member_kind: Literal["project_manifest", "artifact", "provenance", "audit"]
    artifact_id: str | None = None
    provenance_id: str | None = None

    @field_validator("path")
    @classmethod
    def _validate_path(cls, value: str) -> str:
        return _validate_bundle_path(value)

    @field_validator("artifact_id", "provenance_id")
    @classmethod
    def _validate_optional_id(cls, value: str | None, info) -> str | None:
        if value is None:
            return None
        return _bounded_text(value, label=info.field_name or "identifier")

    @field_validator("sha256")
    @classmethod
    def _validate_sha256(cls, value: str) -> str:
        normalized = value.strip().lower()
        if len(normalized) != 64 or any(item not in "0123456789abcdef" for item in normalized):
            raise ValueError("sha256 must be a 64-character hexadecimal digest.")
        return normalized

    @model_validator(mode="after")
    def _validate_identity(self) -> BundleMember:
        if self.member_kind == "artifact":
            if self.artifact_id is None or self.provenance_id is not None:
                raise ValueError("artifact members require artifact_id only.")
        elif self.member_kind == "provenance":
            if self.provenance_id is None or self.artifact_id is not None:
                raise ValueError("provenance members require provenance_id only.")
        elif self.artifact_id is not None or self.provenance_id is not None:
            raise ValueError("project and audit members must not carry reference IDs.")
        if self.member_kind == "project_manifest" and self.path != PROJECT_MANIFEST_FILENAME:
            raise ValueError("project manifest member must use project.json.")
        if self.member_kind == "audit" and self.path != AUDIT_LOG_FILENAME:
            raise ValueError("audit member must use audit.ndjson.")
        return self


class ProjectBundleManifest(FrozenDomainModel):
    schema_version: Literal[1] = BUNDLE_SCHEMA_VERSION
    application_version: str = __version__
    mode: BundleMode
    input_artifact_ids: tuple[str, ...]
    unresolved_input_artifact_ids: tuple[str, ...]
    members: tuple[BundleMember, ...]

    @field_validator("schema_version", mode="before")
    @classmethod
    def _reject_boolean_version(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError("schema_version must be integer 1, not boolean.")
        return value

    @field_validator("application_version")
    @classmethod
    def _nonempty_version(cls, value: str) -> str:
        return _bounded_text(value, label="application_version", maximum=_MAX_VERSION_BYTES)

    @field_validator("input_artifact_ids", "unresolved_input_artifact_ids")
    @classmethod
    def _normalize_ids(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        normalized = tuple(_bounded_text(item, label="input artifact ID") for item in value)
        if len(set(normalized)) != len(normalized):
            raise ValueError("bundle input artifact IDs must be non-empty and unique.")
        return normalized

    @model_validator(mode="after")
    def _validate_manifest(self) -> ProjectBundleManifest:
        if not self.members:
            raise ValueError("bundle manifest must describe payload members.")
        if len(self.members) > 4095:
            raise ValueError("bundle manifest exceeds the member-count limit.")
        paths = tuple(item.path for item in self.members)
        if paths != tuple(sorted(paths)):
            raise ValueError("bundle manifest members must use deterministic path order.")
        _reject_path_collisions((BUNDLE_MANIFEST_FILENAME, *paths))
        project_count = sum(item.member_kind == "project_manifest" for item in self.members)
        if project_count != 1:
            raise ValueError("bundle must contain exactly one project manifest.")
        artifact_ids = tuple(
            cast(str, item.artifact_id) for item in self.members if item.member_kind == "artifact"
        )
        if len(set(artifact_ids)) != len(artifact_ids):
            raise ValueError("bundle artifact IDs must be unique.")
        provenance_ids = tuple(
            cast(str, item.provenance_id)
            for item in self.members
            if item.member_kind == "provenance"
        )
        if len(set(provenance_ids)) != len(provenance_ids):
            raise ValueError("bundle provenance IDs must be unique.")
        if self.mode is BundleMode.PORTABLE and self.unresolved_input_artifact_ids:
            raise ValueError("portable bundles cannot declare unresolved inputs.")
        if self.mode is BundleMode.PORTABLE and not set(self.input_artifact_ids) <= set(
            artifact_ids
        ):
            raise ValueError("portable bundles must contain every explicit input artifact.")
        if self.mode is BundleMode.REFERENCED and (
            self.unresolved_input_artifact_ids != self.input_artifact_ids
        ):
            raise ValueError("referenced bundles must report every explicit input for relinking.")
        if self.mode is BundleMode.REFERENCED and set(self.input_artifact_ids) & set(artifact_ids):
            raise ValueError("referenced bundles must omit every explicit input artifact.")
        return self


@dataclass(frozen=True)
class ProjectBundle:
    path: Path
    manifest: ProjectBundleManifest


@dataclass(frozen=True)
class ImportedProjectBundle:
    store: ProjectStore
    mode: BundleMode
    unresolved_input_artifact_ids: tuple[str, ...]

    @property
    def relink_required(self) -> bool:
        return bool(self.unresolved_input_artifact_ids)

    @property
    def manifest(self) -> ProjectManifest:
        return self.store.manifest

    def resolve_artifact(self, artifact_id: str) -> Path:
        return self.store.resolve_artifact(artifact_id)

    def resolve_provenance(self, provenance_id: str) -> Path:
        return self.store.resolve_provenance(provenance_id)


@dataclass(frozen=True)
class _SourceEntry:
    path: str
    source: Path
    member_kind: Literal["project_manifest", "artifact", "provenance", "audit"]
    sha256: str
    size_bytes: int
    artifact_id: str | None = None
    provenance_id: str | None = None

    def to_member(self) -> BundleMember:
        payload = {key: value for key, value in vars(self).items() if key != "source"}
        return BundleMember.model_validate(payload)


type _SourceSpec = tuple[str, Path, str, str | None, str | None, bool]


def create_project_bundle(
    store: ProjectStore,
    destination: Path,
    *,
    mode: BundleMode,
    input_artifact_ids: tuple[str, ...],
) -> ProjectBundle:
    if not isinstance(mode, BundleMode):
        raise ProjectBundleError("mode must be an explicit BundleMode value.")
    destination_path = Path(destination).resolve()
    destination_path.parent.mkdir(parents=True, exist_ok=True)
    normalized_inputs = _validate_explicit_inputs(store, input_artifact_ids)
    snapshot_root, snapshot_identity = bundle_io.create_owned_temp_directory(
        destination_path.parent, f".{destination_path.stem}-snapshot-"
    )
    try:
        entries = _collect_source_entries(store, mode, normalized_inputs, snapshot_root)
        manifest = ProjectBundleManifest(
            mode=mode,
            input_artifact_ids=normalized_inputs,
            unresolved_input_artifact_ids=(
                normalized_inputs if mode is BundleMode.REFERENCED else ()
            ),
            members=tuple(entry.to_member() for entry in entries),
        )
        _write_archive(destination_path, manifest, entries)
        return ProjectBundle(path=destination_path, manifest=manifest)
    finally:
        try:
            bundle_io.remove_owned_tree(snapshot_root, snapshot_identity)
        finally:
            bundle_io.release_owned_directory(snapshot_identity)


def import_project_bundle(
    bundle_path: Path,
    destination_root: Path,
    *,
    limits: BundleLimits | None = None,
) -> ImportedProjectBundle:
    active_limits = limits or BundleLimits()
    archive_path = _require_archive_source(Path(bundle_path), active_limits)
    destination = Path(destination_root).resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    lock_path, lock_identity = _lock_destination(destination)
    temp_root: Path | None = None
    temp_identity: bundle_io.OwnedDirectory | None = None
    published = False
    succeeded = False
    try:
        if destination.exists():
            raise ProjectBundleError(f"Import destination '{destination}' must not exist.")
        temp_root, temp_identity = _temporary_import_directory(destination)
        manifest = _extract_validated_archive(archive_path, temp_root, active_limits)
        store = ProjectStore.open(temp_root)
        _validate_extracted_project(store, manifest)
        if destination.exists():
            raise ProjectBundleError(f"Import destination '{destination}' appeared during import.")
        bundle_io.publish_directory_no_replace(temp_root, destination)
        published = True
        bundle_io.fsync_directory(destination.parent)
        imported_store = ProjectStore.open(destination)
        succeeded = True
        return _import_result(imported_store, manifest)
    except ProjectBundleError:
        raise
    except bundle_io.BundleIoError as exc:
        raise ProjectBundleError(str(exc)) from exc
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        raise ProjectBundleError(f"Failed to import bundle '{archive_path}': {exc}") from exc
    except Exception as exc:
        raise ProjectBundleError(
            f"Imported bundle '{archive_path}' is not a valid project."
        ) from exc
    finally:
        try:
            if temp_root is not None and temp_identity is not None and not succeeded:
                cleanup_path = destination if published else temp_root
                bundle_io.remove_owned_tree(cleanup_path, temp_identity)
        finally:
            try:
                if temp_identity is not None:
                    bundle_io.release_owned_directory(temp_identity)
            finally:
                bundle_io.release_import_lock(lock_path, lock_identity)


def _validate_explicit_inputs(store: ProjectStore, values: tuple[str, ...]) -> tuple[str, ...]:
    normalized = tuple(_bounded_text(item, label="input artifact ID") for item in values)
    if len(set(normalized)) != len(normalized):
        raise ProjectBundleError("input_artifact_ids must be non-empty unique values.")
    known = {item.artifact_id for item in store.manifest.artifacts}
    unknown = set(normalized) - known
    if unknown:
        raise ProjectBundleError(f"Unknown input_artifact_ids: {', '.join(sorted(unknown))}.")
    return normalized


def _temporary_import_directory(destination: Path) -> tuple[Path, bundle_io.OwnedDirectory]:
    return bundle_io.create_owned_temp_directory(destination.parent, f".{destination.name}-import-")


def _import_result(store: ProjectStore, manifest: ProjectBundleManifest) -> ImportedProjectBundle:
    return ImportedProjectBundle(
        store=store,
        mode=manifest.mode,
        unresolved_input_artifact_ids=manifest.unresolved_input_artifact_ids,
    )


def _collect_source_entries(
    store: ProjectStore,
    mode: BundleMode,
    inputs: tuple[str, ...],
    snapshot_root: Path,
) -> tuple[_SourceEntry, ...]:
    specs = _source_specs(store, mode, inputs)
    entries: list[_SourceEntry] = []
    identities: dict[tuple[int, int], str] = {}
    for index, spec in enumerate(specs):
        path, source, kind, artifact_id, provenance_id, included = spec
        if included:
            entry, identity = _source_entry(
                store.root,
                path,
                source,
                kind,
                artifact_id,
                provenance_id,
                snapshot_root / f"{index:06d}.payload",
            )
        else:
            entry = None
            identity = _source_identity(store.root, source, path)
            if identity is None:
                continue
        prior = identities.get(identity)
        if prior is not None:
            raise ProjectBundleError(
                f"Bundle sources '{prior}' and '{path}' resolve to the same physical file."
            )
        identities[identity] = path
        if entry is not None:
            entries.append(entry)
    return tuple(sorted(entries, key=lambda item: item.path))


def _source_specs(
    store: ProjectStore, mode: BundleMode, inputs: tuple[str, ...]
) -> list[_SourceSpec]:
    specs: list[_SourceSpec] = [
        (PROJECT_MANIFEST_FILENAME, store.manifest_path, "project_manifest", None, None, True)
    ]
    omitted = set(inputs) if mode is BundleMode.REFERENCED else set()
    for item in store.manifest.artifacts:
        specs.append(
            (
                item.locator,
                store.root / item.locator,
                "artifact",
                item.artifact_id,
                None,
                item.artifact_id not in omitted,
            )
        )
    for item in store.manifest.provenance_references:
        specs.append(
            (item.locator, store.root / item.locator, "provenance", None, item.provenance_id, True)
        )
    audit_path = store.root / AUDIT_LOG_FILENAME
    if audit_path.exists() or audit_path.is_symlink():
        specs.append((AUDIT_LOG_FILENAME, audit_path, "audit", None, None, True))
    try:
        locators = tuple(item.locator for item in store.manifest.artifacts) + tuple(
            item.locator for item in store.manifest.provenance_references
        )
        if BUNDLE_MANIFEST_FILENAME in locators:
            raise ValueError("bundle_manifest.json is reserved for bundle envelope metadata.")
        _reject_path_collisions(
            (BUNDLE_MANIFEST_FILENAME, PROJECT_MANIFEST_FILENAME, AUDIT_LOG_FILENAME, *locators)
        )
    except ValueError as exc:
        raise ProjectBundleError(str(exc)) from exc
    return specs


def _source_entry(
    root: Path,
    path: str,
    source: Path,
    kind: str,
    artifact_id: str | None,
    provenance_id: str | None,
    snapshot: Path,
) -> tuple[_SourceEntry, tuple[int, int]]:
    _validate_bundle_path(path)
    digest, size_bytes, identity = _snapshot_source(root, source, path, snapshot)
    entry = _SourceEntry(
        path=path,
        source=snapshot,
        member_kind=cast(Literal["project_manifest", "artifact", "provenance", "audit"], kind),
        sha256=digest,
        size_bytes=size_bytes,
        artifact_id=artifact_id,
        provenance_id=provenance_id,
    )
    return entry, identity


def _snapshot_source(
    root: Path, source_path: Path, label: str, snapshot: Path
) -> tuple[str, int, tuple[int, int]]:
    try:
        return bundle_io.snapshot_regular_source(root, source_path, label, snapshot)
    except bundle_io.BundleIoError as exc:
        raise ProjectBundleError(str(exc)) from exc


def _source_identity(root: Path, source_path: Path, label: str) -> tuple[int, int] | None:
    try:
        return bundle_io.verified_source_identity(root, source_path, label, missing_ok=True)
    except bundle_io.BundleIoError as exc:
        raise ProjectBundleError(str(exc)) from exc


def _write_archive(
    destination: Path,
    manifest: ProjectBundleManifest,
    entries: tuple[_SourceEntry, ...],
) -> None:
    manifest = ProjectBundleManifest.model_validate(manifest.model_dump(mode="json"))
    manifest_payload = _canonical_json_bytes(manifest.model_dump(mode="json"))
    if len(manifest_payload) > _MAX_MANIFEST_BYTES:
        raise ProjectBundleError("Bundle manifest exceeds the dedicated manifest byte limit.")
    manifest_digest = sha256(manifest_payload).hexdigest().encode("ascii")
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w+b",
            delete=False,
            dir=destination.parent,
            prefix=f".{destination.stem}_",
            suffix=destination.suffix,
        ) as handle:
            temp_path = Path(handle.name)
            _populate_archive(cast(BinaryIO, handle), entries, manifest_payload, manifest_digest)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, destination)
        bundle_io.fsync_directory(destination.parent)
    except OSError as exc:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
        raise ProjectBundleError(f"Failed to write bundle '{destination}': {exc}") from exc
    except Exception:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
        raise


def _populate_archive(
    handle: BinaryIO,
    entries: tuple[_SourceEntry, ...],
    manifest_payload: bytes,
    manifest_digest: bytes,
) -> None:
    by_path = {item.path: item for item in entries}
    names = sorted((*by_path, BUNDLE_MANIFEST_FILENAME))
    with zipfile.ZipFile(handle, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for name in names:
            if name == BUNDLE_MANIFEST_FILENAME:
                _write_bytes_member(archive, name, manifest_payload)
            else:
                _write_file_member(archive, by_path[name])
        archive.comment = _COMMENT_PREFIX + manifest_digest


def _zip_info(path: str) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(path, _ZIP_TIMESTAMP)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.create_system = 0
    info.external_attr = 0
    return info


def _write_bytes_member(archive: zipfile.ZipFile, path: str, payload: bytes) -> None:
    with archive.open(_zip_info(path), "w") as target:
        target.write(payload)


def _write_file_member(archive: zipfile.ZipFile, entry: _SourceEntry) -> None:
    digest = sha256()
    size = 0
    with entry.source.open("rb") as source, archive.open(_zip_info(entry.path), "w") as target:
        for chunk in iter(lambda: source.read(_CHUNK_BYTES), b""):
            target.write(chunk)
            digest.update(chunk)
            size += len(chunk)
    if size != entry.size_bytes or not hmac.compare_digest(digest.hexdigest(), entry.sha256):
        raise ProjectBundleError(f"Bundle source '{entry.path}' changed during export.")


def _require_archive_source(path: Path, limits: BundleLimits) -> Path:
    archive = path.resolve()
    if path.is_symlink() or not archive.is_file():
        raise ProjectBundleError(f"Bundle '{path}' must be a regular, non-symlink file.")
    if archive.stat().st_size > limits.max_archive_bytes:
        raise ProjectBundleError("Bundle exceeds configured archive byte limit.")
    return archive


def _extract_validated_archive(
    archive_path: Path,
    temp_root: Path,
    limits: BundleLimits,
) -> ProjectBundleManifest:
    try:
        with zipfile.ZipFile(archive_path) as archive:
            infos = _validate_archive_table(archive.infolist(), limits)
            manifest_payload = _read_manifest_payload(archive, infos, limits)
            manifest = _parse_manifest(manifest_payload, archive.comment)
            _require_exact_member_set(infos, manifest)
            for member in manifest.members:
                _extract_member(archive, infos[member.path], member, temp_root, limits)
            return manifest
    except zipfile.BadZipFile as exc:
        raise ProjectBundleError(f"Bundle '{archive_path}' is not a valid ZIP archive.") from exc


def _validate_archive_table(
    info_list: list[zipfile.ZipInfo], limits: BundleLimits
) -> dict[str, zipfile.ZipInfo]:
    if len(info_list) > limits.max_members:
        raise ProjectBundleError("Bundle exceeds configured member-count limit.")
    names = tuple(item.filename for item in info_list)
    if len(set(names)) != len(names):
        raise ProjectBundleError("Bundle contains duplicate member names.")
    try:
        _reject_path_collisions(names)
    except ValueError as exc:
        raise ProjectBundleError(f"Bundle contains an invalid portable path: {exc}") from exc
    total = 0
    for info in info_list:
        _validate_zip_info(info, limits)
        total += info.file_size
        if total > limits.max_total_uncompressed_bytes:
            raise ProjectBundleError("Bundle exceeds total uncompressed-byte limit.")
    return {item.filename: item for item in info_list}


def _validate_zip_info(info: zipfile.ZipInfo, limits: BundleLimits) -> None:
    if "\x00" in info.orig_filename or info.orig_filename != info.filename:
        raise ProjectBundleError("Bundle member name contains a forbidden NUL character.")
    try:
        _validate_bundle_path(info.filename, allow_manifest=True)
    except ValueError as exc:
        raise ProjectBundleError(
            f"Bundle member '{info.filename}' has an invalid portable path."
        ) from exc
    if len(info.filename.encode("utf-8")) > limits.max_path_bytes:
        raise ProjectBundleError(f"Bundle member '{info.filename}' exceeds the path-length limit.")
    if info.is_dir():
        raise ProjectBundleError(f"Bundle member '{info.filename}' must not be a directory.")
    if info.flag_bits & 0x1:
        raise ProjectBundleError(f"Bundle member '{info.filename}' must not be encrypted.")
    if info.compress_type not in _SUPPORTED_COMPRESSION:
        raise ProjectBundleError(f"Bundle member '{info.filename}' uses unsupported compression.")
    unix_mode = info.external_attr >> 16
    file_type = stat.S_IFMT(unix_mode)
    if file_type not in {0, stat.S_IFREG}:
        raise ProjectBundleError(f"Bundle member '{info.filename}' is not a regular file.")
    if info.file_size > limits.max_member_bytes:
        raise ProjectBundleError(f"Bundle member '{info.filename}' exceeds its byte limit.")
    if info.filename == BUNDLE_MANIFEST_FILENAME and (
        info.file_size > _MAX_MANIFEST_BYTES or info.compress_size > _MAX_MANIFEST_BYTES
    ):
        raise ProjectBundleError("Bundle manifest exceeds the dedicated manifest byte limit.")
    ratio = info.file_size / max(info.compress_size, 1)
    if ratio > limits.max_compression_ratio:
        raise ProjectBundleError(
            f"Bundle member '{info.filename}' exceeds compression-ratio limit."
        )


def _read_manifest_payload(
    archive: zipfile.ZipFile,
    infos: dict[str, zipfile.ZipInfo],
    limits: BundleLimits,
) -> bytes:
    info = infos.get(BUNDLE_MANIFEST_FILENAME)
    if info is None:
        raise ProjectBundleError("Bundle does not contain bundle_manifest.json.")
    return _read_bounded(archive, info, min(limits.max_member_bytes, _MAX_MANIFEST_BYTES))


def _parse_manifest(payload: bytes, comment: bytes) -> ProjectBundleManifest:
    expected_comment = _COMMENT_PREFIX + sha256(payload).hexdigest().encode("ascii")
    if not hmac.compare_digest(comment, expected_comment):
        raise ProjectBundleError("Bundle manifest SHA-256 mismatch.")
    try:
        data = _strict_json_loads(payload.decode("utf-8", errors="strict"))
        return ProjectBundleManifest.model_validate(data)
    except ProjectBundleError:
        raise
    except Exception as exc:
        raise ProjectBundleError(f"Bundle manifest is invalid: {exc}") from exc


def _require_exact_member_set(
    infos: dict[str, zipfile.ZipInfo], manifest: ProjectBundleManifest
) -> None:
    expected = {BUNDLE_MANIFEST_FILENAME, *(item.path for item in manifest.members)}
    actual = set(infos)
    if actual != expected:
        missing = sorted(expected - actual)
        extra = sorted(actual - expected)
        raise ProjectBundleError(
            f"Bundle has missing or unlisted members: missing={missing}, unlisted={extra}."
        )


def _extract_member(
    archive: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    member: BundleMember,
    root: Path,
    limits: BundleLimits,
) -> None:
    target = root.joinpath(*member.path.split("/"))
    target.parent.mkdir(parents=True, exist_ok=True)
    digest = sha256()
    observed = 0
    try:
        with archive.open(info) as source, target.open("xb") as output:
            for chunk in iter(lambda: source.read(_CHUNK_BYTES), b""):
                observed += len(chunk)
                if observed > member.size_bytes or observed > limits.max_member_bytes:
                    raise ProjectBundleError(
                        f"Bundle member '{member.path}' exceeded declared size."
                    )
                output.write(chunk)
                digest.update(chunk)
            output.flush()
            os.fsync(output.fileno())
    except zipfile.BadZipFile as exc:
        raise ProjectBundleError(f"Bundle member '{member.path}' failed CRC validation.") from exc
    if observed != member.size_bytes:
        raise ProjectBundleError(f"Size mismatch for bundle member '{member.path}'.")
    if not hmac.compare_digest(digest.hexdigest(), member.sha256):
        raise ProjectBundleError(f"SHA-256 mismatch for bundle member '{member.path}'.")


def _read_bounded(archive: zipfile.ZipFile, info: zipfile.ZipInfo, maximum: int) -> bytes:
    chunks: list[bytes] = []
    observed = 0
    try:
        with archive.open(info) as source:
            for chunk in iter(lambda: source.read(min(_CHUNK_BYTES, maximum + 1)), b""):
                observed += len(chunk)
                if observed > maximum:
                    raise ProjectBundleError(
                        f"Bundle member '{info.filename}' exceeds its byte limit."
                    )
                chunks.append(chunk)
    except zipfile.BadZipFile as exc:
        raise ProjectBundleError(f"Bundle member '{info.filename}' failed CRC validation.") from exc
    return b"".join(chunks)


def _validate_extracted_project(store: ProjectStore, manifest: ProjectBundleManifest) -> None:
    project_artifacts = {item.artifact_id: item for item in store.manifest.artifacts}
    declared_artifacts = {
        cast(str, item.artifact_id): item
        for item in manifest.members
        if item.member_kind == "artifact"
    }
    input_ids = set(manifest.input_artifact_ids)
    if not input_ids <= set(project_artifacts):
        raise ProjectBundleError("Bundle input IDs are not declared by project.json.")
    expected_artifacts = set(project_artifacts)
    if manifest.mode is BundleMode.REFERENCED:
        expected_artifacts -= input_ids
    if set(declared_artifacts) != expected_artifacts:
        raise ProjectBundleError("Bundle artifact membership does not match project.json.")
    for artifact_id, member in declared_artifacts.items():
        if member.path != project_artifacts[artifact_id].locator:
            raise ProjectBundleError("Bundle artifact path does not match project.json.")
    _validate_provenance_members(store, manifest)
    if manifest.mode is BundleMode.PORTABLE:
        for artifact_id in manifest.input_artifact_ids:
            path = store.resolve_artifact(artifact_id)
            if not path.is_file() or path.is_symlink():
                raise ProjectBundleError(f"Portable input '{artifact_id}' is missing after import.")
    else:
        for artifact_id in manifest.input_artifact_ids:
            path = store.resolve_artifact(artifact_id)
            if path.exists() or path.is_symlink():
                raise ProjectBundleError(
                    f"Referenced input '{artifact_id}' unexpectedly exists after import."
                )


def _validate_provenance_members(store: ProjectStore, manifest: ProjectBundleManifest) -> None:
    expected = {item.provenance_id: item.locator for item in store.manifest.provenance_references}
    observed = {
        cast(str, item.provenance_id): item.path
        for item in manifest.members
        if item.member_kind == "provenance"
    }
    if observed != expected:
        raise ProjectBundleError("Bundle provenance membership does not match project.json.")


def _reject_path_collisions(paths: tuple[str, ...]) -> None:
    observed: dict[str, str] = {}
    for path in paths:
        _validate_bundle_path(path, allow_manifest=True)
        key = unicodedata.normalize("NFC", path).casefold()
        prior = observed.get(key)
        if prior is not None:
            raise ValueError(f"portable path collision between '{prior}' and '{path}'.")
        observed[key] = path


def _validate_bundle_path(value: str, *, allow_manifest: bool = False) -> str:
    normalized = validate_relative_locator(value)
    if unicodedata.normalize("NFC", normalized) != normalized:
        raise ValueError("bundle paths must use Unicode NFC normalization.")
    if len(normalized.encode("utf-8")) > _MAX_PATH_BYTES:
        raise ValueError("bundle path exceeds the maximum portable path length.")
    if normalized == BUNDLE_MANIFEST_FILENAME and not allow_manifest:
        raise ValueError("bundle_manifest.json is reserved for bundle envelope metadata.")
    return normalized


def _bounded_text(value: str, *, label: str, maximum: int = _MAX_IDENTIFIER_BYTES) -> str:
    normalized = value.strip()
    if not normalized:
        raise ValueError(f"{label} must not be empty.")
    if len(normalized.encode("utf-8")) > maximum:
        raise ValueError(f"{label} exceeds the maximum length of {maximum} bytes.")
    return normalized


def _canonical_json_bytes(payload: object) -> bytes:
    return (
        json.dumps(
            payload, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        + b"\n"
    )


def _lock_destination(destination: Path) -> tuple[Path, tuple[int, int, int]]:
    try:
        return bundle_io.acquire_import_lock(destination)
    except bundle_io.BundleIoError as exc:
        raise ProjectBundleError(str(exc)) from exc


__all__ = [
    "BUNDLE_MANIFEST_FILENAME",
    "BUNDLE_SCHEMA_VERSION",
    "BundleLimits",
    "BundleMember",
    "BundleMode",
    "ImportedProjectBundle",
    "ProjectBundle",
    "ProjectBundleError",
    "ProjectBundleManifest",
    "create_project_bundle",
    "import_project_bundle",
]
