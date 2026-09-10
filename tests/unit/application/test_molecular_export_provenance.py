from pathlib import Path

from pharmvalidate.application.dataset_enrichment import assign_dataset_class
from pharmvalidate.application.dataset_tools import (
    DatasetToolCommand,
    dataset_result_snapshot,
    execute_dataset_tool,
)
from pharmvalidate.application.scaffold_audit import ScaffoldAuditCommand, execute_scaffold_audit
from pharmvalidate.datasets import preview_dataset
from pharmvalidate.domain import ColumnMapping


def test_dataset_and_scaffold_exports_retain_researcher_class_provenance(tmp_path: Path):
    source = tmp_path / "structures.csv"
    source.write_text("ID,smiles\nA,c1ccccc1\n", encoding="utf-8")
    dataset = assign_dataset_class(preview_dataset(source), "active", confirmed=True)
    mapping = ColumnMapping(
        molecule_id="ID",
        structure="smiles",
        experimental_class="pv_assigned_class",
        class_mapping_confirmed=True,
    )
    command = DatasetToolCommand(dataset=dataset, mapping=mapping, action="audit")
    result = dataset_result_snapshot(command, execute_dataset_tool(command))
    scaffold = execute_scaffold_audit(ScaffoldAuditCommand(dataset=dataset, mapping=mapping))
    for snapshot in (result, scaffold.export_snapshot()):
        payload = snapshot.document_json
        assert "researcher_confirmed_whole_dataset" in payload
        assert dataset.source_sha256 in payload
        assert "input_dataset" in payload
