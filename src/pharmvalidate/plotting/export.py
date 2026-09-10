from __future__ import annotations

import csv
import io
import os
import stat
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from threading import RLock
from typing import TYPE_CHECKING

import matplotlib

matplotlib.use("Agg", force=True)

from matplotlib.axes import Axes
from matplotlib.figure import Figure

from pharmvalidate.domain.plots import ExportFormat, PlotSpecification

if TYPE_CHECKING:
    from os import PathLike

_FORMAT_SUFFIXES: Mapping[ExportFormat, frozenset[str]] = {
    ExportFormat.TIFF: frozenset({".tif", ".tiff"}),
    ExportFormat.PNG: frozenset({".png"}),
    ExportFormat.SVG: frozenset({".svg"}),
    ExportFormat.PDF: frozenset({".pdf"}),
}
_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
_RISKY_FORMULA_PREFIXES = ("=", "+", "-", "@")
_SAVE_LOCK = RLock()


def create_figure(specification: PlotSpecification) -> tuple[Figure, Axes]:
    figure = Figure(figsize=specification.size_inches, facecolor=specification.background_color)
    axis = figure.subplots()
    axis.set_facecolor(specification.background_color)
    _apply_axis(axis, specification)
    return figure, axis


def finalize_figure(figure: Figure, axis: Axes, specification: PlotSpecification) -> None:
    if specification.title:
        axis.set_title(
            specification.title,
            fontsize=specification.title_font_size,
            fontfamily=specification.font_family,
        )
    for annotation in specification.annotations:
        axis.text(
            annotation.x,
            annotation.y,
            annotation.text,
            transform=axis.transAxes,
            fontsize=annotation.font_size or specification.font_size,
            fontfamily=specification.font_family,
        )
    handles, labels = axis.get_legend_handles_labels()
    if specification.legend.visible and handles:
        axis.legend(
            handles,
            labels,
            loc=specification.legend.location,
            title=specification.legend.title,
            prop={"family": specification.font_family, "size": specification.legend.font_size},
        )
    figure.tight_layout()


def export_figure(
    figure: Figure,
    specification: PlotSpecification,
    destination: str | PathLike[str],
    *,
    overwrite: bool = False,
) -> Path:
    path = _validated_destination(destination, _FORMAT_SUFFIXES[specification.export_format])
    temporary = _temporary_path(path)
    try:
        # ponytail: serialize global rc settings until per-canvas options exist.
        with _SAVE_LOCK, matplotlib.rc_context({"svg.fonttype": "none", "pdf.fonttype": 42}):
            figure.savefig(
                temporary,
                format=specification.export_format.value,
                dpi=specification.dpi,
                facecolor=specification.background_color,
            )
        _sync_file(temporary)
        _publish(temporary, path, overwrite=overwrite)
    finally:
        temporary.unlink(missing_ok=True)
        figure.clear()
    return path


def export_csv_rows(
    fieldnames: Sequence[str],
    rows: Sequence[Mapping[str, object]],
    destination: str | PathLike[str],
    *,
    overwrite: bool = False,
) -> Path:
    path = _validated_destination(destination, frozenset({".csv"}))
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(
        buffer, fieldnames=fieldnames, extrasaction="raise", lineterminator="\n"
    )
    writer.writeheader()
    writer.writerows(_sanitize_csv_rows(rows))
    _write_bytes(path, buffer.getvalue().encode("utf-8"), overwrite=overwrite)
    return path


def _apply_axis(axis: Axes, specification: PlotSpecification) -> None:
    x_axis, y_axis = specification.x_axis, specification.y_axis
    axis.set_xlabel(
        x_axis.label,
        fontsize=specification.font_size,
        fontfamily=specification.font_family,
    )
    axis.set_ylabel(
        y_axis.label,
        fontsize=specification.font_size,
        fontfamily=specification.font_family,
    )
    axis.set_xlim(left=x_axis.minimum, right=x_axis.maximum)
    axis.set_ylim(bottom=y_axis.minimum, top=y_axis.maximum)
    if x_axis.ticks:
        axis.set_xticks(x_axis.ticks)
    if y_axis.ticks:
        axis.set_yticks(y_axis.ticks)
    axis.tick_params(labelsize=specification.tick_font_size or specification.font_size)
    for label in (*axis.get_xticklabels(), *axis.get_yticklabels()):
        label.set_fontfamily(specification.font_family)
    axis.grid(specification.grid_visible)


def _validated_destination(destination: str | PathLike[str], suffixes: frozenset[str]) -> Path:
    path = Path(destination)
    if path.name in {"", ".", ".."}:
        raise ValueError("Export destination must name a file.")
    if path.suffix.lower() not in suffixes:
        expected = ", ".join(sorted(suffixes))
        raise ValueError(f"Export extension must match one of: {expected}.")
    parent = path.parent.resolve(strict=True)
    if not parent.is_dir():
        raise ValueError("Export parent must be an existing directory.")
    _reject_reparse_chain(path.parent)
    normalized = parent / path.name
    if normalized.exists() or normalized.is_symlink():
        _reject_reparse(normalized)
    return normalized


def _reject_reparse_chain(path: Path) -> None:
    current = path.absolute()
    for candidate in (current, *current.parents):
        if candidate.exists() or candidate.is_symlink():
            _reject_reparse(candidate)


def _reject_reparse(path: Path) -> None:
    metadata = path.lstat()
    attributes = getattr(metadata, "st_file_attributes", 0)
    if stat.S_ISLNK(metadata.st_mode) or attributes & _REPARSE_POINT:
        raise ValueError("Export paths cannot contain symbolic links or reparse points.")


def _temporary_path(destination: Path) -> Path:
    descriptor, name = tempfile.mkstemp(
        prefix=f".{destination.name}.", suffix=".tmp", dir=destination.parent
    )
    os.close(descriptor)
    return Path(name)


def _sync_file(path: Path) -> None:
    with path.open("r+b") as handle:
        os.fsync(handle.fileno())


def _publish(temporary: Path, destination: Path, *, overwrite: bool) -> None:
    if overwrite:
        if destination.exists() or destination.is_symlink():
            _reject_reparse(destination)
        os.replace(temporary, destination)
        return
    try:
        os.link(temporary, destination)
    except FileExistsError:
        raise FileExistsError(f"Export destination already exists: {destination}") from None


def _write_bytes(path: Path, content: bytes, *, overwrite: bool) -> None:
    temporary = _temporary_path(path)
    try:
        with temporary.open("wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        _publish(temporary, path, overwrite=overwrite)
    finally:
        temporary.unlink(missing_ok=True)


def _sanitize_csv_rows(
    rows: Sequence[Mapping[str, object]],
) -> tuple[dict[str, object], ...]:
    return tuple(
        {field: _sanitize_csv_value(value) for field, value in row.items()} for row in rows
    )


def _sanitize_csv_value(value: object) -> object:
    if not isinstance(value, str):
        return value
    stripped = value.lstrip()
    if stripped.startswith(_RISKY_FORMULA_PREFIXES):
        return f"'{value}"
    return value


__all__ = [
    "create_figure",
    "export_csv_rows",
    "export_figure",
    "finalize_figure",
]
