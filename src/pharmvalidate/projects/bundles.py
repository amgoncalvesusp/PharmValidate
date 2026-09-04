from __future__ import annotations

import json
import os
import tempfile
import zipfile
from collections.abc import Mapping
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Literal, cast

from pydantic import field_validator, model_validator

from pharmvalidate.domain.ids import FrozenDomainModel
from pharmvalidate.version import __version__

from .schema import validate_relative_locator
from .store import PROJECT_MANIFEST_FILENAME, ProjectStore

BUNDLE_MANIFEST_FILENAME = "bundle_manifest.json"
BUNDLE_SCHEMA_VERSION = 1
_ZIP_TIMESTAMP = (1980, 1, 1, 0, 0, 0)
_MAX_BUNDLE_MEMBERS = 4096
_MAX_BUNDLE_TOTAL_BYTES = 2 * 1024 * 1024 * 1024


class ProjectBundleError(RuntimeError):
    pass


class BundleMember(FrozenDomainModel):
    path: str
    sha256: str
    size_bytes: int
    member_kind: Literal["project_manifest", "artifact", "provenance"]
    artifact_id: str | None = None
    provenance_id: str | None = None

    @field_validator("path")
    @classmethod
    def _validate_path(cls, value: str) -> str:
        if value == PROJECT_MANIFEST_FILENAME:
            return value
        return validate_relative_locator(value)

    @field_validator("sha256")
    @classmethod
    def _validate_sha256(cls, value: str) -> str:
        normalized = value.strip().lower()
        if len(normalized) != 64 or any(char not in "0123456789abcdef" for char in normalized):
            raise ValueError("sha256 must be a 64-character lowercase hexadecimal digest.")
        return normalized

    @field_validator("size_bytes")
    @classmethod
    def _validate_size(cls, value: int) -> int:
        if value < 0:
            raise ValueError("size_bytes must be non-negative.")
        return value

    @model_validator(mode="after")
    def _validate_identity(self) -> BundleMember:
        if self.member_kind == "project_manifest":
            if self.path != PROJECT_MANIFEST_FILENAME:
                raise ValueError("project_manifest member must use 'project.json'.")
            if self.artifact_id is not None or self.provenance_id is not None:
                raise ValueError(
                    "project_manifest member must not carry artifact or provenance IDs."
                )
        if self.member_kind == "artifact":
            if self.artifact_id is None or self.provenance_id is not None:
                raise ValueError("artifact members require artifact_id only.")
        if self.member_kind == "provenance":
            if self.provenance_id is None or self.artifact_id is not None:
                raise ValueError("provenance members require provenance_id only.")
        return self


class ProjectBundleManifest(FrozenDomainModel):
    schema_version: Literal[1] = BUNDLE_SCHEMA_VERSION
    application_version: str = __version__
    portable_input_artifact_ids: tuple[str, ...] = ()
    members: tuple[BundleMember, ...]

    @field_validator("schema_version", mode="before")
    @classmethod
    def _validate_schema_version(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError("schema_version must be integer 1, not boolean.")
        return value

    @field_validator("application_version")
    @classmethod
    def _validate_application_version(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("application_version must not be empty.")
        return normalized

    @field_validator("portable_input_artifact_ids")
    @classmethod
    def _validate_portable_input_ids(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        normalized = tuple(item.strip() for item in value)
        if any(not item for item in normalized):
            raise ValueError("portable_input_artifact_ids must not contain empty values.")
        if len(set(normalized)) != len(normalized):
            raise ValueError("portable_input_artifact_ids must be unique.")
        return normalized

    @model_validator(mode="after")
    def _validate_members(self) -> ProjectBundleManifest:
        if not self.members:
            raise ValueError("Bundle manifest must describe at least one member.")
        if len(self.members) > _MAX_BUNDLE_MEMBERS:
            raise ValueError("Bundle manifest exceeds the allowed member count.")
        paths = tuple(member.path for member in self.members)
        if len(set(paths)) != len(paths):
            raise ValueError("Bundle manifest member paths must be unique.")

        project_members = tuple(
            member for member in self.members if member.member_kind == "project_manifest"
        )
        if len(project_members) != 1:
            raise ValueError("Bundle manifest must contain exactly one project manifest member.")

        artifact_ids = tuple(
            member.artifact_id
            for member in self.members
            if member.member_kind == "artifact" and member.artifact_id is not None
        )
        provenance_ids = tuple(
            member.provenance_id
            for member in self.members
            if member.member_kind == "provenance" and member.provenance_id is not None
        )
        if len(set(artifact_ids)) != len(artifact_ids):
            raise ValueError("Bundle artifact IDs must be unique.")
        if len(set(provenance_ids)) != len(provenance_ids):
            raise ValueError("Bundle provenance IDs must be unique.")
        missing_inputs = set(self.portable_input_artifact_ids) - set(artifact_ids)
        if missing_inputs:
            missing = ", ".join(sorted(missing_inputs))
            raise ValueError(
                f"portable_input_artifact_ids reference unknown bundle artifacts: {missing}."
            )
        total_size = sum(member.size_bytes for member in self.members)
        if total_size > _MAX_BUNDLE_TOTAL_BYTES:
            raise ValueError("Bundle manifest exceeds the allowed total payload size.")
        return self


@dataclass(frozen=True)
class ProjectBundle:
    path: Path
    manifest: ProjectBundleManifest


def create_project_bundle(
    store: ProjectStore,
    destination: Path,
    *,
    portable_input_artifact_ids: tuple[str, ...] = (),
) -> ProjectBundle:
    try:
        artifact_ids = {item.artifact_id for item in store.manifest.artifacts}
        unknown_inputs = set(portable_input_artifact_ids) - artifact_ids
        if unknown_inputs:
            missing = ", ".join(sorted(unknown_inputs))
            raise ProjectBundleError(f"Unknown portable_input_artifact_ids: {missing}.")

        archive_entries = _collect_archive_entries(store)
        members = tuple(
            BundleMember(
                path=cast(str, entry["path"]),
                sha256=_sha256_hex(cast(bytes, entry["payload"])),
                size_bytes=len(cast(bytes, entry["payload"])),
                member_kind=cast(
                    Literal["project_manifest", "artifact", "provenance"],
                    entry["kind"],
                ),
                artifact_id=cast(str | None, entry.get("artifact_id")),
                provenance_id=cast(str | None, entry.get("provenance_id")),
            )
            for entry in archive_entries
        )
        manifest = ProjectBundleManifest(
            portable_input_artifact_ids=portable_input_artifact_ids,
            members=members,
        )
        destination_path = Path(destination).resolve()
        destination_path.parent.mkdir(parents=True, exist_ok=True)
        _write_archive(destination_path, manifest, archive_entries)
        return ProjectBundle(path=destination_path, manifest=manifest)
    except OSError as exc:
        raise ProjectBundleError(f"Failed to read bundle member: {exc}") from exc


def import_project_bundle(bundle_path: Path, destination_root: Path) -> ProjectStore:
    archive_path = Path(bundle_path).resolve()
    destination = Path(destination_root).resolve()
    if destination.exists() and any(destination.iterdir()):
        raise ProjectBundleError(f"Import destination '{destination}' must be empty.")
    destination.mkdir(parents=True, exist_ok=True)

    try:
        with zipfile.ZipFile(archive_path) as archive:
            manifest = _read_bundle_manifest(archive)
            expected_names = {
                BUNDLE_MANIFEST_FILENAME,
                *(member.path for member in manifest.members),
            }
            actual_names = set(archive.namelist())
            if actual_names != expected_names:
                missing = sorted(expected_names - actual_names)
                extra = sorted(actual_names - expected_names)
                raise ProjectBundleError(
                    f"Bundle members do not match manifest (missing={missing}, extra={extra})."
                )
            for member in manifest.members:
                payload = archive.read(member.path)
                _verify_member(member, payload)
                target = _resolve_destination(destination, member.path)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(payload)
    except OSError as exc:
        raise ProjectBundleError(f"Failed to import bundle '{archive_path}': {exc}") from exc
    except zipfile.BadZipFile as exc:
        raise ProjectBundleError(f"Bundle '{archive_path}' is not a valid ZIP archive.") from exc

    try:
        return ProjectStore.open(destination)
    except Exception as exc:
        raise ProjectBundleError(
            f"Imported bundle '{archive_path}' is not a valid project."
        ) from exc


def _collect_archive_entries(store: ProjectStore) -> tuple[dict[str, object], ...]:
    entries: list[dict[str, object]] = [
        {
            "path": PROJECT_MANIFEST_FILENAME,
            "payload": store.manifest_path.read_bytes(),
            "kind": "project_manifest",
        }
    ]
    for artifact in store.manifest.artifacts:
        payload = store.resolve_artifact(artifact.artifact_id).read_bytes()
        entries.append(
            {
                "path": artifact.locator,
                "payload": payload,
                "kind": "artifact",
                "artifact_id": artifact.artifact_id,
            }
        )
    for provenance in store.manifest.provenance_references:
        payload = store.resolve_provenance(provenance.provenance_id).read_bytes()
        entries.append(
            {
                "path": provenance.locator,
                "payload": payload,
                "kind": "provenance",
                "provenance_id": provenance.provenance_id,
            }
        )
    return tuple(sorted(entries, key=lambda item: cast(str, item["path"])))


def _write_archive(
    destination: Path,
    manifest: ProjectBundleManifest,
    entries: tuple[dict[str, object], ...],
) -> None:
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w+b",
            delete=False,
            dir=destination.parent,
            prefix=f".{destination.stem}_",
            suffix=destination.suffix,
        ) as handle:
            temp_path = Path(handle.name)
        with zipfile.ZipFile(temp_path, mode="w", compression=zipfile.ZIP_DEFLATED) as archive:
            for entry in entries:
                _writestr(archive, cast(str, entry["path"]), cast(bytes, entry["payload"]))
            manifest_payload = _serialize_json_bytes(manifest.model_dump(mode="json"))
            _writestr(archive, BUNDLE_MANIFEST_FILENAME, manifest_payload)
        os.replace(temp_path, destination)
    except OSError as exc:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
        raise ProjectBundleError(f"Failed to write bundle '{destination}': {exc}") from exc
    except Exception:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
        raise


def _writestr(archive: zipfile.ZipFile, path: str, payload: bytes) -> None:
    info = zipfile.ZipInfo(filename=path, date_time=_ZIP_TIMESTAMP)
    info.compress_type = zipfile.ZIP_DEFLATED
    archive.writestr(info, payload)


def _read_bundle_manifest(archive: zipfile.ZipFile) -> ProjectBundleManifest:
    try:
        payload = archive.read(BUNDLE_MANIFEST_FILENAME)
    except KeyError as exc:
        raise ProjectBundleError("Bundle does not contain bundle_manifest.json.") from exc
    try:
        data = _strict_json_object(payload.decode("utf-8", errors="strict"))
        return ProjectBundleManifest.model_validate(data)
    except Exception as exc:
        raise ProjectBundleError(f"Bundle manifest is invalid: {exc}") from exc


def _verify_member(member: BundleMember, payload: bytes) -> None:
    observed_digest = _sha256_hex(payload)
    if observed_digest != member.sha256:
        raise ProjectBundleError(
            f"SHA-256 mismatch for bundle member '{member.path}': "
            f"expected {member.sha256}, observed {observed_digest}."
        )
    if len(payload) != member.size_bytes:
        raise ProjectBundleError(
            f"Size mismatch for bundle member '{member.path}': "
            f"expected {member.size_bytes}, observed {len(payload)}."
        )


def _resolve_destination(root: Path, relative_path: str) -> Path:
    target = (root / Path(*relative_path.split("/"))).resolve(strict=False)
    try:
        target.relative_to(root)
    except ValueError as exc:
        raise ProjectBundleError(f"Bundle member '{relative_path}' escapes import root.") from exc
    return target


def _serialize_json_bytes(payload: object) -> bytes:
    text = json.dumps(
        payload,
        ensure_ascii=False,
        allow_nan=False,
        indent=2,
        sort_keys=True,
    )
    return f"{text}\n".encode()


def _strict_json_object(text: str) -> dict[str, object]:
    def _reject_constant(value: str) -> object:
        raise ValueError(f"non-standard JSON constant '{value}' is forbidden")

    def _reject_duplicates(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON key '{key}'")
            result[key] = value
        return result

    decoded = json.loads(
        text,
        parse_constant=_reject_constant,
        object_pairs_hook=_reject_duplicates,
    )
    if not isinstance(decoded, Mapping):
        raise TypeError("bundle payload must be a JSON object")
    return cast(dict[str, object], decoded)


def _sha256_hex(payload: bytes) -> str:
    return sha256(payload).hexdigest()


__all__ = [
    "BUNDLE_MANIFEST_FILENAME",
    "BUNDLE_SCHEMA_VERSION",
    "BundleMember",
    "ProjectBundle",
    "ProjectBundleError",
    "ProjectBundleManifest",
    "create_project_bundle",
    "import_project_bundle",
]
