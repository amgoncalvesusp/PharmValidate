"""Persist resumable commands before dispatch without embedding structures in project.json.

The sidecar and manifest are individually atomic, not a cross-file transaction.
A failed manifest save can leave an unreferenced sidecar. The in-process lock
serializes this writer only; other ProjectStore writers require coordination.
"""

from __future__ import annotations

import json
import stat
from collections.abc import Mapping
from hashlib import sha256
from pathlib import Path
from threading import RLock

from pharmvalidate.projects import (
    ArtifactReference,
    ProjectManifest,
    ProjectStore,
    validate_relative_locator,
)
from pharmvalidate.projects.checkpoints import atomic_write_bytes

from .commands import ConformerBatchCommand

_PERSISTENCE_LOCK = RLock()


class JobPersistenceError(ValueError):
    """A persisted command does not safely identify its project and run."""


def persist_conformer_command(command: ConformerBatchCommand) -> None:
    """Publish a resumable descriptor when an existing project owns the command."""
    root = Path(command.project_root)
    manifest_path = root / "project.json"
    if not manifest_path.exists() and not manifest_path.is_symlink():
        return
    with _PERSISTENCE_LOCK:
        _safe_path(manifest_path)
        command = ConformerBatchCommand.model_validate(command.model_dump(mode="json"))
        store = ProjectStore.open(root)
        _validate_command(command, store.root, store.manifest)
        _jobs(store.manifest)
        payload = command.model_dump_json().encode("utf-8")
        digest = sha256(payload).hexdigest()
        locator = f"artifacts/job-commands/{digest}.json"
        destination = _resolve_locator(store.root, locator)
        atomic_write_bytes(destination, payload)
        # Refresh after the potentially larger sidecar write to retain newer settings.
        latest = ProjectStore.open(root)
        if latest.manifest.metadata.project_id != store.manifest.metadata.project_id:
            raise JobPersistenceError("Project identity changed while persisting the job.")
        _validate_command(command, latest.root, latest.manifest)
        descriptor = {
            "kind": "conformer_batch",
            "project_id": str(latest.manifest.metadata.project_id),
            "command_locator": locator,
            "command_sha256": digest,
        }
        reference = ArtifactReference(
            artifact_id=f"conformer-job-command-{digest}",
            kind="conformer_job_command",
            locator=locator,
            run_id=command.run_id,
        )
        artifacts = tuple(
            item for item in latest.manifest.artifacts if item.artifact_id != reference.artifact_id
        ) + (reference,)
        settings = {
            **latest.manifest.settings,
            "interrupted_jobs": {**_jobs(latest.manifest), command.run_id: descriptor},
        }
        updated = latest.manifest.model_copy(update={"settings": settings, "artifacts": artifacts})
        _safe_path(manifest_path)
        latest.save(updated)


def load_conformer_command(
    project_root: Path, manifest: ProjectManifest, run_id: str
) -> ConformerBatchCommand:
    """Load and verify a sidecar command, accepting older inline descriptors too."""
    _safe_path(project_root / "project.json")
    descriptor = _jobs(manifest).get(run_id)
    if not isinstance(descriptor, Mapping) or descriptor.get("kind") != "conformer_batch":
        raise JobPersistenceError("Run has no supported interrupted-job descriptor.")
    if "command_locator" in descriptor:
        if descriptor.get("project_id") != str(manifest.metadata.project_id):
            raise JobPersistenceError("Persisted command targets another project identity.")
        locator = descriptor.get("command_locator")
        if not isinstance(locator, str):
            raise JobPersistenceError("Persisted command locator is invalid.")
        path = _resolve_locator(project_root, locator)
        payload = path.read_bytes()
        if sha256(payload).hexdigest() != descriptor.get("command_sha256"):
            raise JobPersistenceError("Persisted command hash does not match its artifact.")
        raw_command = json.loads(payload)
    else:
        raw_command = descriptor.get("command")
        if not isinstance(raw_command, Mapping):
            raise JobPersistenceError("Persisted resume descriptor has no command payload.")
    command = ConformerBatchCommand.model_validate(raw_command)
    if command.run_id != run_id:
        raise JobPersistenceError("Persisted command targets another run.")
    _validate_command(command, project_root, manifest)
    return command


def _jobs(manifest: ProjectManifest) -> Mapping[str, object]:
    value = manifest.settings.get("interrupted_jobs", {})
    if not isinstance(value, Mapping) or not all(isinstance(key, str) for key in value):
        raise JobPersistenceError("Project interrupted-job descriptors must be a mapping.")
    return value


def _validate_command(
    command: ConformerBatchCommand, root: Path, manifest: ProjectManifest
) -> None:
    _safe_path(Path(command.project_root))
    if Path(command.project_root).resolve() != root.resolve():
        raise JobPersistenceError("Persisted command targets another project root.")
    if command.run_id not in manifest.run_ids:
        raise JobPersistenceError("Conformer command run is not registered in the project.")
    output = _resolve_locator(root, command.output_locator)
    checkpoint = _resolve_locator(root, command.checkpoint_locator)
    if output.exists() and not output.is_dir():
        raise JobPersistenceError("Conformer output must be a directory.")
    if checkpoint == root.resolve() / "project.json" or output == checkpoint:
        raise JobPersistenceError("Checkpoint must not replace project metadata or output.")
    if checkpoint.exists() and not checkpoint.is_file():
        raise JobPersistenceError("Conformer checkpoint must be a file.")


def _resolve_locator(root: Path, locator: str) -> Path:
    candidate = root / Path(*validate_relative_locator(locator).split("/"))
    _safe_path(candidate)
    resolved = candidate.resolve()
    if not resolved.is_relative_to(root.resolve()):
        raise JobPersistenceError("Command artifact locator escapes its project root.")
    return resolved


def _safe_path(path: Path) -> None:
    if ".." in path.parts:
        raise JobPersistenceError("Project paths must not contain parent traversal.")
    absolute = path.absolute()
    for candidate in (absolute, *absolute.parents):
        try:
            metadata = candidate.stat(follow_symlinks=False)
        except FileNotFoundError:
            continue
        attributes = getattr(metadata, "st_file_attributes", 0)
        reparse = attributes & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
        if stat.S_ISLNK(metadata.st_mode) or reparse:
            raise JobPersistenceError("Project paths must not traverse links or reparse points.")
