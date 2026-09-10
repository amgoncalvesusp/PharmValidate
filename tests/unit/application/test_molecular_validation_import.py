from hashlib import sha256
from pathlib import Path

import pytest

from pharmvalidate.application.data_quality import (
    GenericPharmacophoreImportCommand,
    run_generic_pharmacophore_import,
)
from pharmvalidate.datasets.importers import preview_dataset
from pharmvalidate.domain import ColumnMapping, ScoreDirection


def test_confirmed_snapshot_is_used_without_rereading_source(tmp_path: Path) -> None:
    source = tmp_path / "results.csv"
    source.write_text(
        "ID,Class,Score,State\na,active,0.9,valid_score\nb,decoy,0.1,valid_score\n",
        encoding="utf-8",
    )
    dataset = preview_dataset(source)
    mapping = ColumnMapping(
        molecule_id="ID",
        experimental_class="Class",
        score="Score",
        class_mapping_confirmed=True,
        result_state="State",
    )
    command = GenericPharmacophoreImportCommand(
        source_path=str(source),
        mapping=mapping,
        score_direction=ScoreDirection.HIGHER_IS_BETTER,
        dataset=dataset,
    )
    source.unlink()  # Confirmed immutable evidence, not a second potentially changed import.
    result = run_generic_pharmacophore_import(command).result
    assert [item.score for item in result.observations] == [0.9, 0.1]
    assert result.provenance.source_sha256 == dataset.source_sha256
    expected = sha256(dataset.model_dump_json().encode("utf-8")).hexdigest()
    assert result.provenance.metadata["confirmed_dataset_sha256"] == expected


def test_snapshot_cannot_claim_a_different_source_or_exceed_limit(tmp_path: Path) -> None:
    source = tmp_path / "results.csv"
    source.write_text("ID,Class,Score\na,active,1\nb,decoy,0\n", encoding="utf-8")
    dataset = preview_dataset(source)
    mapping = ColumnMapping(molecule_id="ID", experimental_class="Class", score="Score")
    for options in ({"source_path": str(tmp_path / "other.csv")}, {"max_rows": 1}):
        with pytest.raises(ValueError):
            command = GenericPharmacophoreImportCommand.model_validate(
                {
                    "source_path": str(source),
                    "max_rows": 100,
                    "mapping": mapping,
                    "score_direction": "higher_is_better",
                    "dataset": dataset,
                    **options,
                }
            )
            run_generic_pharmacophore_import(command)
