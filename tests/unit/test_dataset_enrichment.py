from pathlib import Path

import pytest

from pharmvalidate.application.dataset_enrichment import assign_dataset_class, join_metadata
from pharmvalidate.datasets import preview_dataset


def records(tmp_path: Path, metadata: str = "id,score,class\nB,2,decoy\nA,9,active\n"):
    source = tmp_path / "source.csv"
    source.write_text("id,smiles\nA,CCO\nB,CCN\n", encoding="utf-8")
    extra = tmp_path / "metadata.csv"
    extra.write_text(metadata, encoding="utf-8")
    return preview_dataset(source), preview_dataset(extra)


def test_join_preserves_original_order_and_exportable_provenance(tmp_path):
    source, metadata = records(tmp_path)
    joined = join_metadata(source, metadata, source_id_column="id", metadata_id_column="id")
    assert [row["score"] for row in joined.source_rows] == ["9", "2"]
    assert "score" not in source.source_rows[0]
    assert joined.source_sha256 == source.source_sha256
    assert joined.source_rows[0]["pv_metadata_sha256"] == metadata.source_sha256
    assert joined.source_rows[0]["pv_source_sha256"] == source.source_sha256
    assert joined.source_rows[0]["metadata_id"] == "A"
    with pytest.raises(TypeError):
        joined.source_rows[0]["score"] = 1  # pyright: ignore[reportIndexIssue]


@pytest.mark.parametrize(
    "metadata",
    [
        "id,score\nA,1\nA,2\n",
        "id,score\nA,1\nC,2\n",
        "id,score\nA,1\n",
        "id,score\n,1\nB,2\n",
        "id,score\nA,1\nB,2\nC,3\n",
    ],
)
def test_join_rejects_non_bijective_ids(tmp_path, metadata):
    source, extra = records(tmp_path, metadata)
    with pytest.raises(ValueError, match="ID"):
        join_metadata(source, extra, source_id_column="id", metadata_id_column="id")


def test_join_collision_preserves_both_values(tmp_path):
    source, extra = records(tmp_path, "id,smiles\nA,CCC\nB,CCCC\n")
    joined = join_metadata(source, extra, source_id_column="id", metadata_id_column="id")
    assert joined.source_rows[0]["smiles"] == "CCO"
    assert joined.source_rows[0]["metadata_smiles"] == "CCC"


def test_assignment_requires_deliberate_confirmation_and_never_overwrites(tmp_path):
    source, _ = records(tmp_path)
    with pytest.raises(ValueError, match="confirm"):
        assign_dataset_class(source, "active")
    assigned = assign_dataset_class(source, "active", confirmed=True)
    assert assigned.source_rows[0]["pv_assigned_class"] == "active"
    assert assigned.source_rows[0]["pv_class_assignment"] == "researcher_confirmed_whole_dataset"
    assert "pv_assigned_class" not in source.source_rows[0]
    with pytest.raises(ValueError, match="already"):
        assign_dataset_class(assigned, "decoy", confirmed=True)


def test_join_rejects_second_join_and_unknown_id_column(tmp_path):
    source, extra = records(tmp_path)
    with pytest.raises(ValueError, match="ID column"):
        join_metadata(source, extra, source_id_column="absent", metadata_id_column="id")
    joined = join_metadata(source, extra, source_id_column="id", metadata_id_column="id")
    with pytest.raises(ValueError, match="already"):
        join_metadata(joined, extra, source_id_column="id", metadata_id_column="id")


def test_assignment_and_join_reject_empty_dataset(tmp_path):
    source, extra = records(tmp_path)
    empty = source.model_validate(
        {
            **source.model_dump(),
            "row_count": 0,
            "source_rows": (),
            "sample_rows": (),
            "source_row_numbers": (),
        }
    )
    with pytest.raises(ValueError, match="empty"):
        join_metadata(empty, extra, source_id_column="id", metadata_id_column="id")
    with pytest.raises(ValueError, match="nonempty"):
        assign_dataset_class(empty, "active", confirmed=True)


def test_join_rejects_ambiguous_prefixed_columns(tmp_path):
    source, extra = records(tmp_path, "id,smiles\nA,CCC\nB,CCCC\n")
    Path(source.source_path).write_text(
        "id,smiles,metadata_smiles\nA,CCO,CCO\nB,CCN,CCN\n", encoding="utf-8"
    )
    source = preview_dataset(source.source_path)
    with pytest.raises(ValueError, match="collide"):
        join_metadata(source, extra, source_id_column="id", metadata_id_column="id")
