"""Offline, self-contained HTML reports from a validated semantic model."""

from __future__ import annotations

import base64
import json
import os
import re
import secrets
import stat
import tempfile
from io import BytesIO
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape
from PIL import Image, UnidentifiedImageError
from pydantic import ValidationError

from pharmvalidate.projects import bundle_io
from pharmvalidate.projects.schema import validate_relative_locator

from .models import ReportImage, ReportModel

MAX_IMAGE_BYTES = 5_000_000
MAX_IMAGE_PIXELS = 20_000_000
MAX_IMAGE_DIMENSION = 5_000
MAX_HTML_BYTES = 20_000_000
_REMOTE_RESOURCE = re.compile(
    r"(?:src|href)\s*=\s*['\"]\s*(?:https?|ftp|file):|url\s*\(\s*['\"]?\s*(?:https?|ftp|file):",
    re.IGNORECASE,
)
_ACTIVE_HTML = re.compile(r"<(?:script|iframe|object|embed)\b", re.IGNORECASE)
# Capability belongs to the native operations, not a tracing/test wrapper's identity.
_NATIVE_PUBLICATION_OPERATIONS = (os.open, os.link, os.stat, os.unlink)


class ReportExportError(RuntimeError):
    """Raised when a report cannot be validated or safely exported."""


def render_report_html(
    report: ReportModel,
    *,
    include_full_provenance: bool = True,
) -> str:
    """Render a complete HTML document without external resources."""

    validated = validate_report(report)
    context = report_context(validated, include_full_provenance=include_full_provenance)
    try:
        rendered = _template_environment().get_template("report.html.j2").render(**context)
    except Exception as exc:
        raise ReportExportError("The HTML report template could not be rendered.") from exc
    _validate_rendered_html(rendered)
    return rendered


def export_html_report(
    report: ReportModel,
    destination: str | os.PathLike[str],
    *,
    include_full_provenance: bool = True,
) -> Path:
    """Atomically publish a self-contained report and refuse replacement."""

    html = render_report_html(report, include_full_provenance=include_full_provenance)
    return write_report_bytes(destination, html.encode("utf-8"), suffix=".html")


def export_report_provenance(
    report: ReportModel,
    destination: str | os.PathLike[str],
) -> Path:
    """Export full provenance independently of publication-report visibility."""

    validated = validate_report(report)
    payload = {
        "schema_version": "pharmvalidate.report-provenance.v1",
        "report_id": validated.report_id,
        "provenance_summary": [
            item.model_dump(mode="json") for item in validated.provenance_summary
        ],
        "full_provenance": [item.model_dump(mode="json") for item in validated.full_provenance],
    }
    encoded = json.dumps(payload, ensure_ascii=False, allow_nan=False, indent=2).encode("utf-8")
    return write_report_bytes(destination, encoded + b"\n", suffix=".json")


def validate_report(report: object) -> ReportModel:
    """Revalidate instances so construct/copy bypasses cannot cross the export boundary."""

    if not isinstance(report, ReportModel):
        raise ReportExportError("A typed ReportModel is required.")
    try:
        payload = report.model_dump(mode="json", round_trip=True)
        return ReportModel.model_validate(payload)
    except (TypeError, ValueError, ValidationError) as exc:
        raise ReportExportError("The report model is invalid.") from exc


def report_context(report: ReportModel, *, include_full_provenance: bool) -> dict[str, Any]:
    """Build the sole semantic context consumed by both report renderers."""

    return {
        "report": report,
        "counts": report.class_counts,
        "auc": report.roc_auc_ci,
        "warnings": report.warnings,
        "plots": [_normalized_plot(item) for item in report.plots],
        "provenance_summary": report.provenance_summary,
        "full_provenance": report.full_provenance if include_full_provenance else (),
        "include_full_provenance": include_full_provenance,
    }


def write_report_bytes(destination: str | os.PathLike[str], payload: bytes, *, suffix: str) -> Path:
    requested, resolved, parent_identity = _validated_destination(destination, suffix=suffix)
    directory_descriptor = _open_directory(resolved.parent, parent_identity)
    descriptor: int | None = None
    temporary_name = ""
    temporary = resolved.parent
    identity: os.stat_result | None = None
    try:
        temporary_name, temporary, descriptor = _create_owned_temp(
            resolved.parent, resolved.name, directory_descriptor
        )
        identity = os.fstat(descriptor)
        _write_and_verify(descriptor, identity, payload)
        _publish_no_replace(
            temporary_name,
            temporary,
            resolved,
            directory_descriptor,
            parent_identity,
            identity,
        )
        _sync_directory(resolved.parent, directory_descriptor)
    except ReportExportError:
        raise
    except Exception as exc:
        raise ReportExportError("The report could not be written atomically.") from exc
    finally:
        if descriptor is not None:
            os.close(descriptor)
        if identity is not None:
            _remove_owned_entry(temporary_name, temporary, directory_descriptor, identity)
        if directory_descriptor is not None:
            os.close(directory_descriptor)
    return requested


def _normalized_plot(image: ReportImage) -> dict[str, str]:
    payload = base64.b64decode(image.base64_data, validate=True)
    if len(payload) > MAX_IMAGE_BYTES:
        raise ReportExportError("A report image exceeds the configured byte limit.")
    normalized = _normalize_raster(payload, expected_media_type=image.media_type)
    return {
        "image_id": image.image_id,
        "alt_text": image.alt_text,
        "caption": image.caption,
        "data_uri": f"data:image/png;base64,{base64.b64encode(normalized).decode('ascii')}",
        "png_base64": base64.b64encode(normalized).decode("ascii"),
    }


def _normalize_raster(payload: bytes, *, expected_media_type: str) -> bytes:
    expected_format = "PNG" if expected_media_type == "image/png" else "TIFF"
    try:
        with Image.open(BytesIO(payload)) as candidate:
            candidate.verify()
        with Image.open(BytesIO(payload)) as candidate:
            _validate_image_properties(candidate, expected_format=expected_format)
            candidate.load()
            normalized = candidate.convert("RGBA" if candidate.mode == "RGBA" else "RGB")
            output = BytesIO()
            normalized.save(output, format="PNG", optimize=True)
    except (OSError, ValueError, UnidentifiedImageError) as exc:
        raise ReportExportError("A report image is malformed or unsupported.") from exc
    return output.getvalue()


def _validate_image_properties(image: Image.Image, *, expected_format: str) -> None:
    width, height = image.size
    if image.format != expected_format:
        raise ValueError("Image format mismatch.")
    if getattr(image, "n_frames", 1) != 1:
        raise ValueError("Animated or multipage images are unsupported.")
    if width < 1 or height < 1 or max(width, height) > MAX_IMAGE_DIMENSION:
        raise ValueError("Image dimensions are outside the configured bounds.")
    if width * height > MAX_IMAGE_PIXELS:
        raise ValueError("Image pixel count exceeds the configured bound.")


def _template_environment() -> Environment:
    template_root = Path(__file__).with_name("templates")
    return Environment(
        loader=FileSystemLoader(template_root),
        autoescape=select_autoescape(enabled_extensions=("html", "j2"), default=True),
        undefined=StrictUndefined,
        enable_async=False,
    )


def _validate_rendered_html(rendered: str) -> None:
    encoded = rendered.encode("utf-8")
    if len(encoded) > MAX_HTML_BYTES:
        raise ReportExportError("The HTML report exceeds the configured byte limit.")
    if _REMOTE_RESOURCE.search(rendered) or _ACTIVE_HTML.search(rendered):
        raise ReportExportError("The HTML report contains a forbidden active or remote resource.")


def _validated_destination(
    value: str | os.PathLike[str], *, suffix: str
) -> tuple[Path, Path, bundle_io.FileIdentity]:
    try:
        requested = Path(value)
    except TypeError as exc:
        raise ReportExportError("The report destination must be a filesystem path.") from exc
    if requested.suffix.casefold() != suffix or ".." in requested.parts:
        raise ReportExportError(f"The report destination must use the {suffix} extension.")
    try:
        validate_relative_locator(requested.name)
        parent = requested.parent if requested.parent != Path("") else Path(".")
        _require_safe_directory(parent)
        resolved_parent = parent.resolve(strict=True)
        resolved = resolved_parent / requested.name
        parent_identity = bundle_io.path_identity(resolved_parent)
    except (OSError, ValueError) as exc:
        raise ReportExportError("The report destination parent is invalid or unsafe.") from exc
    if os.path.lexists(resolved):
        raise ReportExportError("The report destination already exists.")
    return requested, resolved, parent_identity


def _require_safe_directory(directory: Path) -> None:
    absolute = directory.absolute()
    for candidate in (absolute, *absolute.parents):
        metadata = candidate.stat(follow_symlinks=False)
        attributes = getattr(metadata, "st_file_attributes", 0)
        reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
        if candidate.is_symlink() or (attributes & reparse):
            raise ValueError("The destination path contains a symlink or reparse point.")
        if not stat.S_ISDIR(metadata.st_mode):
            raise ValueError("The destination path contains a non-directory parent.")


def _open_directory(parent: Path, identity: bundle_io.FileIdentity) -> int | None:
    if not _descriptor_publication_supported():
        return None
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(parent, flags)
    observed = os.fstat(descriptor)
    if (observed.st_dev, observed.st_ino) != identity:
        os.close(descriptor)
        raise ReportExportError("The report destination parent changed identity.")
    return descriptor


def _descriptor_publication_supported() -> bool:
    return all(operation in os.supports_dir_fd for operation in _NATIVE_PUBLICATION_OPERATIONS)


def _create_owned_temp(
    parent: Path, destination_name: str, directory: int | None
) -> tuple[str, Path, int]:
    if directory is None:
        descriptor, path = tempfile.mkstemp(
            prefix=f".{destination_name}.", suffix=".tmp", dir=parent
        )
        return Path(path).name, Path(path), descriptor
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    for _ in range(10):
        name = f".{destination_name}.{secrets.token_hex(16)}.tmp"
        try:
            return name, parent / name, os.open(name, flags, 0o600, dir_fd=directory)
        except FileExistsError:
            continue
    raise ReportExportError("A unique temporary report file could not be allocated.")


def _write_and_verify(descriptor: int, identity: os.stat_result, payload: bytes) -> None:
    with os.fdopen(os.dup(descriptor), "wb") as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
    observed = os.fstat(descriptor)
    if not stat.S_ISREG(observed.st_mode):
        raise ReportExportError("The temporary report file changed type.")
    if not os.path.samestat(identity, observed):
        raise ReportExportError("The temporary report file changed identity.")


def _publish_no_replace(
    source_name: str,
    source_path: Path,
    destination: Path,
    directory: int | None,
    parent_identity: bundle_io.FileIdentity,
    source_identity: os.stat_result,
) -> None:
    _require_parent_identity(destination.parent, parent_identity)
    try:
        if directory is None:
            os.link(source_path, destination, follow_symlinks=False)
            observed = destination.stat(follow_symlinks=False)
        else:
            os.link(
                source_name,
                destination.name,
                src_dir_fd=directory,
                dst_dir_fd=directory,
                follow_symlinks=False,
            )
            observed = os.stat(destination.name, dir_fd=directory, follow_symlinks=False)
    except FileExistsError as exc:
        raise ReportExportError("The report destination already exists.") from exc
    except OSError as exc:
        raise ReportExportError("Atomic no-replace report publication failed.") from exc
    if not os.path.samestat(source_identity, observed):
        _remove_owned_entry(destination.name, destination, directory, observed)
        raise ReportExportError("Published report identity verification failed.")
    try:
        _require_parent_identity(destination.parent, parent_identity)
    except ReportExportError:
        _remove_owned_entry(destination.name, destination, directory, observed)
        raise


def _require_parent_identity(parent: Path, expected: bundle_io.FileIdentity) -> None:
    try:
        _require_safe_directory(parent)
        observed = bundle_io.path_identity(parent)
    except (OSError, ValueError) as exc:
        raise ReportExportError("The report destination parent became unsafe.") from exc
    if observed != expected:
        raise ReportExportError("The report destination parent changed identity.")


def _remove_owned_entry(
    name: str, path: Path, directory: int | None, identity: os.stat_result
) -> None:
    try:
        if directory is None:
            observed = path.stat(follow_symlinks=False)
            if not path.is_symlink() and os.path.samestat(identity, observed):
                path.unlink()
            return
        observed = os.stat(name, dir_fd=directory, follow_symlinks=False)
        if os.path.samestat(identity, observed):
            os.unlink(name, dir_fd=directory)
    except OSError:
        pass


def _sync_directory(parent: Path, directory: int | None) -> None:
    if directory is None:
        bundle_io.fsync_directory(parent)
        return
    try:
        os.fsync(directory)
    except OSError:
        pass


__all__ = [
    "ReportExportError",
    "export_html_report",
    "export_report_provenance",
    "render_report_html",
]
