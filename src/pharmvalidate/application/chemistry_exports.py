"""Portable copy of generated conformer outputs, using verified project-file snapshots."""

import json
import os
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from pharmvalidate.jobs.models import JobSnapshot, JobStatus
from pharmvalidate.projects import bundle_io
from pharmvalidate.projects.bundles import BundleLimits
from pharmvalidate.projects.schema import validate_relative_locator
from pharmvalidate.version import __version__

from .commands import ConformerBatchCommand, ConformerBatchOutcome


def export_conformer_results(
    command: ConformerBatchCommand,
    outcome: ConformerBatchOutcome,
    job: JobSnapshot,
    destination: Path,
) -> Path:
    command = ConformerBatchCommand.model_validate(command.model_dump(mode="json"))
    outcome = ConformerBatchOutcome.model_validate(outcome.model_dump(mode="json"))
    if job.status not in {JobStatus.COMPLETED, JobStatus.CANCELLED}:
        raise ValueError("Wait for the conformer job to finish before exporting.")
    if job.result_payload != outcome.model_dump(mode="json"):
        # Frozen domain mappings use tuples instead of JSON lists.
        if job.model_dump(mode="json")["result_payload"] != outcome.model_dump(mode="json"):
            raise ValueError("The result does not match the completed job.")
    root = Path(command.project_root).resolve(strict=True)
    output = root / command.output_locator
    result = outcome.result
    if (
        Path(result.output_dir) != output
        or Path(result.checkpoint_path) != root / command.checkpoint_locator
    ):
        raise ValueError("Result paths do not match the executed conformer command.")
    for value in (
        result.ensemble_sdf_path,
        result.manifest_parquet_path,
        result.manifest_xlsx_path,
        result.mol2_path,
    ):
        if value is not None:
            if not Path(value).is_relative_to(output):
                raise ValueError("Conformer result path escapes the executed output directory.")
            validate_relative_locator(Path(value).relative_to(output).as_posix())
            bundle_io.verified_source_identity(root, Path(value), value)
    destination = Path(destination).absolute()
    if destination.suffix.lower() != ".zip":
        raise ValueError("Conformer results must be exported as .zip.")
    if destination.is_relative_to(output):
        raise ValueError("Save the export outside its source output directory.")
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(f"Destination already exists: {destination}")
    limits = BundleLimits()
    files = {"checkpoint.json": root / command.checkpoint_locator}
    for path in output.rglob("*"):
        if path.is_symlink() or path.is_junction():
            raise ValueError("Conformer output links cannot be exported.")
        if path.is_file():
            files["outputs/" + path.relative_to(output).as_posix()] = path
        if len(files) >= limits.max_members:
            raise ValueError("Too many conformer files for one bundle; use the output folder.")
    temporary, owner = bundle_io.create_owned_temp_directory(
        destination.parent, ".conformer-export-"
    )
    try:
        evidence = {}
        total = 0
        archive_path = temporary / "export.zip"
        with ZipFile(archive_path, "x", compression=ZIP_DEFLATED) as archive:
            for index, (name, source) in enumerate(files.items()):
                copied = temporary / f"source-{index}"
                digest, size, _ = bundle_io.snapshot_regular_source(
                    root,
                    source,
                    name,
                    copied,
                    max_bytes=limits.max_member_bytes,
                )
                total += size
                if total > limits.max_total_uncompressed_bytes:
                    raise ValueError("Conformer bundle exceeds 4 GiB; use the output folder.")
                evidence[name] = {"sha256": digest, "size_bytes": size}
                archive.write(copied, name)
            archive.writestr(
                "result.json",
                json.dumps(
                    {
                        "software_version": __version__,
                        "command": command.model_dump(mode="json"),
                        "outcome": outcome.model_dump(mode="json"),
                        "job": job.model_dump(mode="json"),
                        "files": evidence,
                    },
                    ensure_ascii=False,
                    allow_nan=False,
                    indent=2,
                ),
            )
        os.link(archive_path, destination, follow_symlinks=False)
        bundle_io.fsync_directory(destination.parent)
        return destination
    finally:
        try:
            bundle_io.remove_owned_tree(temporary, owner)
        finally:
            bundle_io.release_owned_directory(owner)
