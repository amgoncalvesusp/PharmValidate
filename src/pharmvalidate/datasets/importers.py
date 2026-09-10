from __future__ import annotations

import csv
import math
import re
from collections import Counter
from collections.abc import Sequence
from datetime import date, datetime
from hashlib import sha256
from pathlib import Path
from typing import Literal

import pandas as pd
from openpyxl import load_workbook

from pharmvalidate.datasets.molecular_import import molecular_table
from pharmvalidate.domain.datasets import (
    DatasetColumn,
    DatasetRecord,
    DatasetSourceFormat,
)


class DatasetImportError(ValueError):
    """Raised when a tabular dataset cannot be previewed safely."""


def preview_dataset(
    path: Path | str,
    *,
    sheet_name: str | None = None,
    header_row: int = 1,
    sample_size: int = 5,
    max_rows: int = 100_000,
    max_file_size_bytes: int = 25_000_000,
    max_source_rows_scanned: int = 250_000,
    candidate_id_column: str | None = None,
    class_column: str | None = None,
) -> DatasetRecord:
    """Read bounded CSV/XLSX/SDF/MOL2 into an immutable, auditable preview.

    Cell values remain text/typed workbook values; type inference is metadata only.
    The source file is opened read-only and its SHA-256 digest is recorded.
    """

    source = Path(path)
    _validate_options(
        header_row=header_row,
        sample_size=sample_size,
        max_rows=max_rows,
        max_file_size_bytes=max_file_size_bytes,
        max_source_rows_scanned=max_source_rows_scanned,
    )
    payload = _read_regular_file(source, max_file_size_bytes=max_file_size_bytes)
    source_format = _source_format(source)

    if source_format in {DatasetSourceFormat.SDF, DatasetSourceFormat.MOL2}:
        if sheet_name is not None:
            raise DatasetImportError("Molecular datasets do not contain worksheets.")
        if header_row != 1:
            raise DatasetImportError("Molecular datasets do not have a configurable header row.")
        try:
            headers, molecular_rows = molecular_table(
                source,
                payload,
                max_records=min(max_rows, max_source_rows_scanned, 1_000),
            )
        except (ValueError, OSError) as exc:
            raise DatasetImportError(str(exc)) from exc
        selected_sheet = None
        frame = pd.DataFrame(molecular_rows, columns=pd.Index(headers), dtype=object)
        source_row_numbers = tuple(range(1, len(molecular_rows) + 1))
    elif source_format is DatasetSourceFormat.CSV:
        if sheet_name is not None:
            raise DatasetImportError("CSV datasets do not contain worksheets.")
        headers = _csv_headers(source, header_row=header_row)
        selected_sheet = None
        frame, source_row_numbers = _read_csv(
            source,
            headers=headers,
            header_row=header_row,
            max_rows=max_rows,
            max_source_rows_scanned=max_source_rows_scanned,
        )
    else:
        headers, selected_sheet = _xlsx_headers(
            source,
            sheet_name=sheet_name,
            header_row=header_row,
        )
        frame, source_row_numbers = _read_xlsx(
            source,
            headers=headers,
            sheet_name=selected_sheet,
            header_row=header_row,
            max_rows=max_rows,
            max_source_rows_scanned=max_source_rows_scanned,
        )

    if len(frame.index) > max_rows:
        raise DatasetImportError(f"Dataset row limit exceeded ({max_rows} rows).")

    rows = tuple(
        {header: _json_safe_cell(value) for header, value in zip(headers, values, strict=True)}
        for values in frame.itertuples(index=False, name=None)
    )
    missing_counts = {header: sum(_is_missing(row[header]) for row in rows) for header in headers}
    columns = tuple(
        DatasetColumn(
            name=header,
            inferred_type=_infer_column_type(tuple(row[header] for row in rows)),
        )
        for header in headers
    )

    id_column = _resolve_summary_column(
        headers,
        explicit=candidate_id_column
        or (
            "molecule_id"
            if source_format in {DatasetSourceFormat.SDF, DatasetSourceFormat.MOL2}
            else None
        ),
        aliases=("moleculeid", "compound", "molecule", "identifier", "id"),
        role="candidate ID",
    )
    inferred_class_column = _resolve_summary_column(
        headers,
        explicit=class_column,
        aliases=("class", "knownactive", "experimentalclass", "activityclass", "label"),
        role="class",
    )

    return DatasetRecord(
        source_path=str(source.resolve()),
        source_sha256=sha256(payload).hexdigest(),
        source_format=source_format,
        sheet_name=selected_sheet,
        header_row=header_row,
        row_count=len(rows),
        columns=columns,
        source_rows=rows,
        source_row_numbers=source_row_numbers,
        sample_rows=rows[:sample_size],
        missing_counts=missing_counts,
        duplicate_candidate_ids=_duplicate_values(rows, id_column),
        unique_class_values=_unique_values(rows, inferred_class_column),
    )


def _validate_options(
    *,
    header_row: int,
    sample_size: int,
    max_rows: int,
    max_file_size_bytes: int,
    max_source_rows_scanned: int,
) -> None:
    if header_row < 1:
        raise ValueError("header_row must be at least 1.")
    if sample_size < 0:
        raise ValueError("sample_size cannot be negative.")
    if max_rows < 1:
        raise ValueError("max_rows must be at least 1.")
    if max_file_size_bytes < 1:
        raise ValueError("max_file_size_bytes must be at least 1.")
    if max_source_rows_scanned < 1:
        raise ValueError("max_source_rows_scanned must be at least 1.")


def _read_regular_file(path: Path, *, max_file_size_bytes: int) -> bytes:
    if not path.is_file():
        raise DatasetImportError(f"Dataset source must be a readable regular file: {path}")
    try:
        size = path.stat().st_size
        if size > max_file_size_bytes:
            raise DatasetImportError(
                f"Dataset size limit exceeded ({size} > {max_file_size_bytes} bytes)."
            )
        with path.open("rb") as handle:
            payload = handle.read(max_file_size_bytes + 1)
        if len(payload) > max_file_size_bytes:
            raise DatasetImportError("Dataset size limit exceeded while reading source.")
        return payload
    except DatasetImportError:
        raise
    except OSError as exc:
        raise DatasetImportError(f"Dataset source is not readable: {path}") from exc


def _source_format(path: Path) -> DatasetSourceFormat:
    suffix = path.suffix.casefold()
    if suffix == ".csv":
        return DatasetSourceFormat.CSV
    if suffix == ".xlsx":
        return DatasetSourceFormat.XLSX
    if suffix == ".sdf":
        return DatasetSourceFormat.SDF
    if suffix == ".mol2":
        return DatasetSourceFormat.MOL2
    raise DatasetImportError(
        f"Unsupported dataset format {path.suffix!r}; expected .csv, .xlsx, .sdf or .mol2."
    )


def _csv_headers(path: Path, *, header_row: int) -> tuple[str, ...]:
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.reader(handle)
            row: list[str] | None = None
            for _ in range(header_row):
                row = next(reader, None)
            if row is None:
                raise DatasetImportError(f"CSV does not contain header row {header_row}.")
    except UnicodeDecodeError as exc:
        raise DatasetImportError("CSV must be UTF-8 encoded.") from exc
    except csv.Error as exc:
        raise DatasetImportError(f"CSV header could not be parsed: {exc}") from exc
    return _validate_headers(row)


def _xlsx_headers(
    path: Path,
    *,
    sheet_name: str | None,
    header_row: int,
) -> tuple[tuple[str, ...], str]:
    try:
        workbook = load_workbook(path, read_only=True, data_only=False)
    except Exception as exc:
        raise DatasetImportError(f"XLSX workbook could not be opened: {exc}") from exc
    try:
        selected = sheet_name or workbook.sheetnames[0]
        if selected not in workbook.sheetnames:
            raise DatasetImportError(
                f"XLSX worksheet {selected!r} was not found; available worksheets: "
                f"{', '.join(workbook.sheetnames)}."
            )
        sheet = workbook[selected]
        values = next(
            sheet.iter_rows(min_row=header_row, max_row=header_row, values_only=True),
            None,
        )
        if values is None:
            raise DatasetImportError(f"XLSX does not contain header row {header_row}.")
        headers = _validate_headers(list(values))
    finally:
        workbook.close()
    return headers, selected


def _validate_headers(values: Sequence[object]) -> tuple[str, ...]:
    if not values:
        raise DatasetImportError("Dataset contains a blank header row.")
    headers: list[str] = []
    for position, value in enumerate(values, start=1):
        if value is None or not str(value).strip():
            raise DatasetImportError(f"Dataset contains a blank header at column {position}.")
        if not isinstance(value, str):
            raise DatasetImportError(
                f"Dataset header at column {position} must be text, not {type(value).__name__}."
            )
        headers.append(value)
    normalized = [header.strip().casefold() for header in headers]
    duplicates = sorted(
        {headers[index] for index, item in enumerate(normalized) if normalized.count(item) > 1}
    )
    if duplicates:
        raise DatasetImportError(f"Dataset contains a duplicate header: {', '.join(duplicates)}.")
    return tuple(headers)


def _read_csv(
    path: Path,
    *,
    headers: tuple[str, ...],
    header_row: int,
    max_rows: int,
    max_source_rows_scanned: int,
) -> tuple[pd.DataFrame, tuple[int, ...]]:
    try:
        values: list[list[str]] = []
        source_row_numbers: list[int] = []
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.reader(handle, strict=True)
            for _ in range(header_row):
                next(reader, None)
            for physical_row_number, row in enumerate(reader, start=header_row + 1):
                if physical_row_number - header_row > max_source_rows_scanned:
                    raise DatasetImportError(
                        "Dataset source-row scan limit exceeded "
                        f"({max_source_rows_scanned} rows)."
                    )
                if not row or all(not value.strip() for value in row):
                    continue
                if len(row) != len(headers):
                    raise DatasetImportError(
                        f"CSV row {physical_row_number} contains {len(row)} fields; "
                        f"expected {len(headers)}."
                    )
                values.append(row)
                source_row_numbers.append(physical_row_number)
                if len(values) > max_rows:
                    break
        return (
            pd.DataFrame(values, columns=pd.Index(headers), dtype=object),
            tuple(source_row_numbers),
        )
    except DatasetImportError:
        raise
    except (UnicodeDecodeError, csv.Error, OSError) as exc:
        raise DatasetImportError(f"CSV data could not be parsed: {exc}") from exc


def _read_xlsx(
    path: Path,
    *,
    headers: tuple[str, ...],
    sheet_name: str,
    header_row: int,
    max_rows: int,
    max_source_rows_scanned: int,
) -> tuple[pd.DataFrame, tuple[int, ...]]:
    try:
        workbook = load_workbook(path, read_only=True, data_only=False)
        try:
            sheet = workbook[sheet_name]
            maximum_scanned_row = min(
                sheet.max_row,
                header_row + max_source_rows_scanned,
            )
            values: list[tuple[object, ...]] = []
            source_row_numbers: list[int] = []
            if maximum_scanned_row > header_row:
                for physical_row_number, row in enumerate(
                    sheet.iter_rows(
                        min_row=header_row + 1,
                        max_row=maximum_scanned_row,
                        max_col=len(headers),
                        values_only=True,
                    ),
                    start=header_row + 1,
                ):
                    if _is_blank_source_row(row):
                        continue
                    values.append(row)
                    source_row_numbers.append(physical_row_number)
                    if len(values) > max_rows:
                        break
            if len(values) <= max_rows and sheet.max_row > maximum_scanned_row:
                raise DatasetImportError(
                    "Dataset source-row scan limit exceeded " f"({max_source_rows_scanned} rows)."
                )
        finally:
            workbook.close()
        return (
            pd.DataFrame(values, columns=pd.Index(headers), dtype=object),
            tuple(source_row_numbers),
        )
    except DatasetImportError:
        raise
    except Exception as exc:
        raise DatasetImportError(f"XLSX data could not be parsed: {exc}") from exc


def _json_safe_cell(value: object) -> object:
    if value is None:
        return None
    if hasattr(value, "item") and not isinstance(value, str | bytes):
        try:
            value = value.item()  # type: ignore[union-attr]
        except (TypeError, ValueError):
            pass
    if isinstance(value, float):
        if math.isnan(value):
            return None
        if not math.isfinite(value):
            return str(value)
        return value
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, bool | int | str):
        return value
    return str(value)


def _is_blank_source_row(values: tuple[object, ...]) -> bool:
    return all(value is None or (isinstance(value, str) and not value.strip()) for value in values)


def _is_missing(value: object) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _infer_column_type(
    values: tuple[object, ...],
) -> Literal["empty", "boolean", "integer", "number", "string", "mixed"]:
    kinds = {_infer_cell_type(value) for value in values if not _is_missing(value)}
    if not kinds:
        return "empty"
    if kinds <= {"integer"}:
        return "integer"
    if kinds <= {"integer", "number"}:
        return "number"
    if kinds == {"boolean"}:
        return "boolean"
    if kinds == {"string"}:
        return "string"
    return "mixed"


def _infer_cell_type(value: object) -> Literal["boolean", "integer", "number", "string"]:
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.casefold() in {"true", "false"}:
            return "boolean"
        if re.fullmatch(r"[+-]?\d+", stripped):
            return "integer"
        try:
            parsed = float(stripped)
        except ValueError:
            return "string"
        return "number" if math.isfinite(parsed) else "string"
    return "string"


def _normalized_header(value: str) -> str:
    return "".join(character for character in value.casefold() if character.isalnum())


def _resolve_summary_column(
    headers: tuple[str, ...],
    *,
    explicit: str | None,
    aliases: tuple[str, ...],
    role: str,
) -> str | None:
    if explicit is not None:
        if explicit not in headers:
            raise DatasetImportError(f"Requested {role} column {explicit!r} was not found.")
        return explicit
    matches = [header for header in headers if _normalized_header(header) in aliases]
    return matches[0] if len(matches) == 1 else None


def _duplicate_values(
    rows: tuple[dict[str, object], ...],
    column: str | None,
) -> tuple[str, ...]:
    if column is None:
        return ()
    values = [str(row[column]).strip() for row in rows if not _is_missing(row[column])]
    counts = Counter(values)
    return tuple(sorted(value for value, count in counts.items() if count > 1))


def _unique_values(
    rows: tuple[dict[str, object], ...],
    column: str | None,
) -> tuple[str, ...]:
    if column is None:
        return ()
    seen: set[str] = set()
    ordered: list[str] = []
    for row in rows:
        value = row[column]
        if _is_missing(value):
            continue
        text = str(value).strip()
        if text not in seen:
            seen.add(text)
            ordered.append(text)
    return tuple(ordered)


__all__ = ["DatasetImportError", "preview_dataset"]
