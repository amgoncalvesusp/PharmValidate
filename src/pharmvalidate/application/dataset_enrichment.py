"""Explicit, lossless enrichment of immutable dataset snapshots."""

from collections.abc import Mapping

from pharmvalidate.datasets.importers import (
    _infer_column_type,
    _is_missing,
    _resolve_summary_column,
    _unique_values,
)
from pharmvalidate.domain import DatasetClass, DatasetRecord
from pharmvalidate.domain.datasets import DatasetColumn, DatasetSourceFormat


def _rebuild(source: DatasetRecord, rows: tuple[Mapping[str, object], ...]) -> DatasetRecord:
    headers = tuple(rows[0]) if rows else tuple(column.name for column in source.columns)
    class_column = _resolve_summary_column(
        headers,
        explicit=None,
        aliases=("class", "knownactive", "experimentalclass", "activityclass", "label"),
        role="class",
    )
    return DatasetRecord(
        **{
            **source.model_dump(),
            "columns": tuple(
                DatasetColumn(
                    name=name,
                    inferred_type=_infer_column_type(tuple(row[name] for row in rows)),
                )
                for name in headers
            ),
            "source_rows": rows,
            "sample_rows": rows[: len(source.sample_rows)],
            "missing_counts": {
                name: sum(_is_missing(row[name]) for row in rows) for name in headers
            },
            "unique_class_values": _unique_values(tuple(dict(row) for row in rows), class_column),
        }
    )


def _id_index(dataset: DatasetRecord, column: str) -> dict[str, Mapping[str, object]]:
    if column not in {item.name for item in dataset.columns}:
        raise ValueError("Select an existing ID column in each dataset.")
    if not dataset.row_count:
        raise ValueError("An empty dataset has no IDs to join.")
    result: dict[str, Mapping[str, object]] = {}
    for row in dataset.source_rows:
        value = row[column]
        # Exact textual comparison: no stripping, case folding or chemical inference.
        if value is None or isinstance(value, bool) or not str(value).strip():
            raise ValueError("Every record must have a nonempty ID before joining metadata.")
        key = str(value)
        if key in result:
            raise ValueError("Duplicate IDs prevent a one-to-one metadata join.")
        result[key] = row
    return result


def join_metadata(
    source: DatasetRecord,
    metadata: DatasetRecord,
    *,
    source_id_column: str,
    metadata_id_column: str,
) -> DatasetRecord:
    """Join matching ID sets only; preserve all rows, columns, order and provenance."""
    if metadata.source_format not in {DatasetSourceFormat.CSV, DatasetSourceFormat.XLSX}:
        raise ValueError("Experimental metadata must be a CSV or XLSX table.")
    original = _id_index(source, source_id_column)
    extra = _id_index(metadata, metadata_id_column)
    if original.keys() != extra.keys():
        raise ValueError("Unmatched IDs: source and metadata must contain exactly the same IDs.")
    provenance = {
        "pv_source_sha256": source.source_sha256,
        "pv_metadata_path": metadata.source_path,
        "pv_metadata_sha256": metadata.source_sha256,
        "pv_metadata_source_id_column": source_id_column,
        "pv_metadata_id_column": metadata_id_column,
        "pv_metadata_join": "exact_one_to_one_id",
    }
    existing = {item.name for item in source.columns}
    if existing.intersection(provenance):
        raise ValueError(
            "Metadata provenance already exists; reload the source to join another file."
        )
    available = existing | set(provenance)
    names: dict[str, str] = {}
    for column in metadata.columns:
        target = column.name if column.name not in available else f"metadata_{column.name}"
        if target in available:
            raise ValueError("Metadata column names collide even after the metadata_ prefix.")
        names[column.name] = target
        available.add(target)
    rows = tuple(
        {
            **row,
            **{names[name]: value for name, value in extra[str(row[source_id_column])].items()},
            **provenance,
        }
        for row in source.source_rows
    )
    return _rebuild(source, rows)


def assign_dataset_class(
    source: DatasetRecord, value: DatasetClass | str, *, confirmed: bool = False
) -> DatasetRecord:
    """Record a researcher's explicit whole-dataset class, never inferred activity."""
    if confirmed is not True:
        raise ValueError("Explicitly confirm that every molecule has the selected class.")
    selected = DatasetClass(value)
    if not source.row_count:
        raise ValueError("Load a nonempty dataset before assigning its class.")
    additions = {
        "pv_assigned_class": selected.value,
        "pv_class_assignment": "researcher_confirmed_whole_dataset",
        "pv_class_assignment_source_sha256": source.source_sha256,
    }
    if {column.name for column in source.columns}.intersection(additions):
        raise ValueError("A class assignment already exists; reload the source to change it.")
    result = _rebuild(source, tuple({**row, **additions} for row in source.source_rows))
    return DatasetRecord(**{**result.model_dump(), "unique_class_values": (selected.value,)})
