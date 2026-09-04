from __future__ import annotations

import os
import secrets
import stat
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol
from uuid import UUID, uuid4

from pydantic import field_validator

from pharmvalidate.domain.ids import FrozenDomainModel
from pharmvalidate.projects import (
    BundleMode,
    ProjectBundle,
    ProjectManifest,
    ProjectMetadata,
    ProjectStore,
    create_project_bundle,
    validate_relative_locator,
)
from pharmvalidate.reports import (
    MethodsTextProject,
    ReportModel,
    WorkbookAnalysis,
    export_full_analysis_workbook,
    export_html_report,
    export_pdf_report,
    generate_methods_text,
)
from pharmvalidate.reports.html import write_report_bytes

INVENTOR_NAME = "Adriano Marques Gonçalves"
INVENTOR_AFFILIATION = "UNIARA"

ReportExportKind = Literal["pdf", "html", "workbook", "methods"]


class ProjectLifecycleError(RuntimeError):
    """A sanitized failure at the project/report application boundary."""


class InterruptedJobResumer(Protocol):
    def resume(self, project_root: Path, run_id: str) -> str: ...


@dataclass(frozen=True, slots=True)
class ProjectSession:
    root: Path
    manifest: ProjectManifest


class SaveProjectStateCommand(FrozenDomainModel):
    project_root: Path
    project_id: UUID
    manifest: ProjectManifest

    @field_validator("project_root")
    @classmethod
    def _nonempty_root(cls, value: Path) -> Path:
        if str(value).strip() in {"", "."}:
            raise ValueError("project_root must identify a project directory.")
        return value


@dataclass(frozen=True, slots=True)
class ReportExportInputs:
    report: ReportModel | None
    workbook: ProjectManifest | WorkbookAnalysis | None
    methods: MethodsTextProject | None


class ReportExportCommand(FrozenDomainModel):
    kind: ReportExportKind
    destination: Path
    include_full_provenance: bool = True


class ProjectLifecycleService:
    def __init__(self, *, job_resumer: InterruptedJobResumer | None = None) -> None:
        self._store: ProjectStore | None = None
        self._session: ProjectSession | None = None
        self._job_resumer = job_resumer

    @property
    def session(self) -> ProjectSession | None:
        return self._session

    def create_project(
        self,
        root: Path,
        *,
        name: str,
        description: str | None = None,
    ) -> ProjectSession:
        project_root = _safe_project_root(root, must_exist=False)
        try:
            manifest = ProjectManifest(
                metadata=ProjectMetadata(
                    name=name,
                    description=description,
                    inventor=INVENTOR_NAME,
                    affiliation=INVENTOR_AFFILIATION,
                )
            )
            store = ProjectStore.create(project_root, manifest)
        except Exception as exc:
            raise _operation_error("Project could not be created", exc) from exc
        return self._activate(store)

    def open_project(self, root: Path) -> ProjectSession:
        project_root = _safe_project_root(root, must_exist=True)
        try:
            store = ProjectStore.open(project_root)
        except Exception as exc:
            raise _operation_error("Project could not be opened", exc) from exc
        return self._activate(store)

    def save_project(self, command: SaveProjectStateCommand) -> ProjectSession:
        store, active = self._require_active()
        _require_same_project(command, active)
        try:
            saved = store.save(command.manifest)
        except Exception as exc:
            raise _operation_error("Project could not be saved", exc) from exc
        self._session = ProjectSession(store.root, saved)
        return self._session

    def save_portable_copy(
        self,
        destination: Path,
        *,
        input_artifact_ids: tuple[str, ...],
    ) -> ProjectBundle:
        store, _active = self._require_active()
        staged: Path | None = None
        staged_identity: os.stat_result | None = None
        try:
            requested, target, parent_identity = _safe_bundle_destination(destination)
            staged = target.parent / f".{target.name}.{secrets.token_hex(16)}.tmp"
            bundle = create_project_bundle(
                store, staged, mode=BundleMode.PORTABLE, input_artifact_ids=input_artifact_ids
            )
            staged_identity = staged.stat(follow_symlinks=False)
            _publish_bundle_no_replace(staged, target, parent_identity, staged_identity)
            return ProjectBundle(path=requested.resolve(), manifest=bundle.manifest)
        except Exception as exc:
            raise _operation_error("Portable copy could not be saved", exc) from exc
        finally:
            _remove_owned_file(staged, staged_identity)

    def duplicate_analysis(self, source_run_id: str) -> ProjectSession:
        store, active = self._require_active()
        manifest = active.manifest
        if source_run_id not in manifest.run_ids:
            raise ProjectLifecycleError(f"Unknown run ID '{source_run_id}'.")
        settings = manifest.model_dump(mode="python", round_trip=True)["settings"]
        configurations = _run_configurations(settings)
        if source_run_id not in configurations:
            raise ProjectLifecycleError("The selected run has no scientific configuration.")
        new_run_id = _new_run_id(manifest.run_ids)
        duplicated = _duplicate_settings(settings, configurations, source_run_id, new_run_id)
        updated = manifest.model_copy(
            update={"settings": duplicated, "run_ids": (*manifest.run_ids, new_run_id)}
        )
        try:
            saved = store.save(updated)
        except Exception as exc:
            raise _operation_error("Analysis could not be duplicated", exc) from exc
        self._session = ProjectSession(store.root, saved)
        return self._session

    def resume_interrupted_job(self, run_id: str) -> str:
        _store, active = self._require_active()
        if run_id not in active.manifest.run_ids:
            raise ProjectLifecycleError(f"Unknown run ID '{run_id}'.")
        if self._job_resumer is None:
            raise ProjectLifecycleError("No resumable job service is configured.")
        try:
            return self._job_resumer.resume(active.root, run_id)
        except Exception as exc:
            raise _operation_error("Interrupted job could not be resumed", exc) from exc

    def _activate(self, store: ProjectStore) -> ProjectSession:
        self._store = store
        self._session = ProjectSession(store.root, store.manifest)
        return self._session

    def _require_active(self) -> tuple[ProjectStore, ProjectSession]:
        if self._store is None or self._session is None:
            raise ProjectLifecycleError("No active project is open.")
        return self._store, self._session


class ReportExportService:
    def __init__(self, inputs: ReportExportInputs) -> None:
        self._inputs = inputs

    def export(self, command: ReportExportCommand) -> Path:
        try:
            return self._dispatch(command)
        except ProjectLifecycleError:
            raise
        except Exception as exc:
            raise _operation_error("Report could not be exported", exc) from exc

    def _dispatch(self, command: ReportExportCommand) -> Path:
        if command.kind == "pdf":
            report = _required(self._inputs.report, "PDF report")
            return export_pdf_report(
                report,
                command.destination,
                include_full_provenance=command.include_full_provenance,
            )
        if command.kind == "html":
            report = _required(self._inputs.report, "HTML report")
            return export_html_report(
                report,
                command.destination,
                include_full_provenance=command.include_full_provenance,
            )
        if command.kind == "workbook":
            workbook = _required(self._inputs.workbook, "full workbook")
            return export_full_analysis_workbook(workbook, command.destination)
        methods = _required(self._inputs.methods, "Methods Text")
        return _export_methods(methods, command.destination)


def _require_same_project(command: SaveProjectStateCommand, active: ProjectSession) -> None:
    requested = _safe_project_root(command.project_root, must_exist=True)
    if requested != active.root or command.project_id != active.manifest.metadata.project_id:
        raise ProjectLifecycleError("Save command does not target the active project.")
    if command.manifest.metadata.project_id != active.manifest.metadata.project_id:
        raise ProjectLifecycleError("Saved state does not belong to the active project.")
    if (
        command.manifest.metadata.inventor != active.manifest.metadata.inventor
        or command.manifest.metadata.affiliation != active.manifest.metadata.affiliation
    ):
        raise ProjectLifecycleError("Project inventor attribution must be preserved.")


def _run_configurations(settings: object) -> Mapping[str, object]:
    if not isinstance(settings, Mapping):
        raise ProjectLifecycleError("Project settings are invalid.")
    value = settings.get("run_configurations")
    if not isinstance(value, Mapping):
        raise ProjectLifecycleError("Project has no run configuration history.")
    if not all(isinstance(key, str) for key in value):
        raise ProjectLifecycleError("Run configuration keys are invalid.")
    return value


def _duplicate_settings(
    settings: Mapping[str, object],
    configurations: Mapping[str, object],
    source_run_id: str,
    new_run_id: str,
) -> dict[str, object]:
    payload = {key: value for key, value in settings.items()}
    payload["run_configurations"] = {
        **{key: value for key, value in configurations.items()},
        new_run_id: configurations[source_run_id],
    }
    payload["selected_run_id"] = new_run_id
    return payload


def _new_run_id(existing: tuple[str, ...]) -> str:
    known = set(existing)
    while True:
        candidate = str(uuid4())
        if candidate not in known:
            return candidate


def _safe_project_root(value: Path, *, must_exist: bool) -> Path:
    requested = Path(value)
    if str(requested).strip() in {"", "."}:
        raise ProjectLifecycleError("Project root must identify a dedicated directory.")
    if any(part == ".." for part in requested.parts):
        raise ProjectLifecycleError("Project paths must not contain parent traversal.")
    _reject_link_like_chain(requested, must_exist=must_exist)
    resolved = requested.resolve(strict=must_exist)
    if must_exist and not resolved.is_dir():
        raise ProjectLifecycleError("Project root must be an existing directory.")
    return resolved


def _safe_bundle_destination(value: Path) -> tuple[Path, Path, tuple[int, int]]:
    requested = Path(value)
    if requested.suffix.casefold() != ".zip" or ".." in requested.parts:
        raise ProjectLifecycleError("Portable copy destination must use the .zip extension.")
    try:
        validate_relative_locator(requested.name)
    except ValueError as exc:
        raise ProjectLifecycleError("Portable copy file name is not portable.") from exc
    parent = requested.parent if requested.parent != Path("") else Path(".")
    parent.mkdir(parents=True, exist_ok=True)
    _reject_link_like_chain(parent, must_exist=True)
    resolved_parent = parent.resolve(strict=True)
    destination = resolved_parent / requested.name
    if os.path.lexists(destination):
        raise ProjectLifecycleError("Portable copy destination already exists.")
    metadata = resolved_parent.stat(follow_symlinks=False)
    return requested, destination, (metadata.st_dev, metadata.st_ino)


def _publish_bundle_no_replace(
    staged: Path,
    destination: Path,
    parent_identity: tuple[int, int],
    source_identity: os.stat_result,
) -> None:
    _require_parent_identity(destination.parent, parent_identity)
    try:
        os.link(staged, destination, follow_symlinks=False)
    except FileExistsError as exc:
        raise ProjectLifecycleError("Portable copy destination already exists.") from exc
    except OSError as exc:
        raise ProjectLifecycleError("Portable copy could not be published atomically.") from exc
    observed = destination.stat(follow_symlinks=False)
    if not os.path.samestat(source_identity, observed):
        _remove_owned_file(destination, observed)
        raise ProjectLifecycleError("Published portable copy failed identity verification.")
    try:
        _require_parent_identity(destination.parent, parent_identity)
    except ProjectLifecycleError:
        _remove_owned_file(destination, observed)
        raise


def _require_parent_identity(parent: Path, expected: tuple[int, int]) -> None:
    _reject_link_like_chain(parent, must_exist=True)
    observed = parent.stat(follow_symlinks=False)
    if (observed.st_dev, observed.st_ino) != expected:
        raise ProjectLifecycleError("Portable copy destination parent changed identity.")


def _remove_owned_file(path: Path | None, identity: os.stat_result | None) -> None:
    if path is None or identity is None:
        return
    try:
        observed = path.stat(follow_symlinks=False)
        if not path.is_symlink() and os.path.samestat(identity, observed):
            path.unlink()
    except OSError:
        pass


def _reject_link_like_chain(path: Path, *, must_exist: bool) -> None:
    probe = path.absolute()
    candidates = (probe, *probe.parents)
    for candidate in reversed(candidates):
        if not candidate.exists() and not candidate.is_symlink():
            continue
        try:
            metadata = candidate.stat(follow_symlinks=False)
        except OSError as exc:
            raise ProjectLifecycleError("Project path could not be inspected safely.") from exc
        if stat.S_ISLNK(metadata.st_mode) or _is_reparse(metadata):
            raise ProjectLifecycleError("Project paths must not traverse links or reparse points.")
    if must_exist and not probe.exists():
        raise ProjectLifecycleError("Project root does not exist.")


def _is_reparse(metadata: os.stat_result) -> bool:
    attributes = getattr(metadata, "st_file_attributes", 0)
    return bool(attributes & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))


def _export_methods(project: MethodsTextProject, destination: Path) -> Path:
    suffix = Path(destination).suffix.casefold()
    if suffix == ".md":
        output_format = "markdown"
    elif suffix == ".txt":
        output_format = "text"
    else:
        raise ProjectLifecycleError("Methods Text destination must use .md or .txt.")
    text = generate_methods_text(project, format=output_format)
    return write_report_bytes(destination, f"{text.rstrip()}\n".encode(), suffix=suffix)


def _required(value, label: str):
    if value is None:
        raise ProjectLifecycleError(f"No validated evidence is available for the {label}.")
    return value


def _operation_error(prefix: str, error: Exception) -> ProjectLifecycleError:
    detail = str(error).replace("\n", " ").strip()
    if len(detail) > 300:
        detail = detail[:297] + "..."
    return ProjectLifecycleError(f"{prefix}: {detail or 'operation failed'}")


__all__ = [
    "INVENTOR_AFFILIATION",
    "INVENTOR_NAME",
    "ProjectLifecycleError",
    "ProjectLifecycleService",
    "ProjectSession",
    "ReportExportCommand",
    "ReportExportInputs",
    "ReportExportKind",
    "ReportExportService",
    "SaveProjectStateCommand",
]
