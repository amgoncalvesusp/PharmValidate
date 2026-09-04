from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from pharmvalidate.adapters import CrossMinerScoreField
from pharmvalidate.application.commands import (
    BuildWorkflowResult,
    CrossMinerArtifactExposureCommand,
    DecoyAuditCommand,
    MoleculeImportCommand,
    ParentCollapseCommand,
    PharmacophoreImportCommand,
    RocAnalysisCommand,
    expose_crossminer_artifacts,
    run_decoy_audit_command,
    run_molecule_import_command,
    run_parent_collapse_command,
    run_pharmacophore_import_command,
    run_roc_analysis_command,
)
from pharmvalidate.application.workflows import (
    DataContract,
    WorkflowDependencyError,
    WorkflowPlan,
    build_workflow,
    execute_workflow,
)
from pharmvalidate.datasets import DecoyAuditConfig
from pharmvalidate.domain import (
    ColumnMapping,
    DatasetClass,
    DatasetRow,
    DatasetSourceFormat,
    HitStatus,
    PharmacophoreImportProvenance,
    PharmacophoreImportResult,
    PharmacophoreObservation,
    PharmacophoreSourceProvenance,
    ResultState,
    ScoreDirection,
)
from pharmvalidate.domain.validation import ValidationInput
from pharmvalidate.jobs.models import ConformerBatchResult
from pharmvalidate.projects import ArtifactReference
from pharmvalidate.validation import AggregationPolicy, collapse_to_parent


def _observation(parent: str, row: int, label: DatasetClass, score: float):
    direction = ScoreDirection.HIGHER_IS_BETTER
    return PharmacophoreObservation(
        parent_molecule_id=parent,
        experimental_class=label,
        score=score,
        hit_status=HitStatus.HIT,
        result_state=ResultState.VALID_SCORE,
        score_direction=direction,
        source_provenance=PharmacophoreSourceProvenance(
            source_path="results.csv",
            source_sha256="a" * 64,
            source_format=DatasetSourceFormat.CSV,
            header_row=1,
            source_row_number=row,
            adapter_name="test",
            adapter_version="1.0.0",
            adapter_schema_version="1",
            score_direction=direction,
            column_mapping=ColumnMapping(
                molecule_id="Molecule",
                experimental_class="Class",
                score="Score",
                result_state="State",
            ),
        ),
    )


def _validation_input() -> ValidationInput:
    observations = (
        _observation("active-1", 2, DatasetClass.ACTIVE, 4.0),
        _observation("active-2", 3, DatasetClass.ACTIVE, 3.0),
        _observation("decoy-1", 4, DatasetClass.DECOY, 2.0),
        _observation("decoy-2", 5, DatasetClass.DECOY, 1.0),
    )
    collapsed = tuple(collapse_to_parent((item,), AggregationPolicy())[0] for item in observations)
    return ValidationInput.from_parent_results(collapsed)


def _pharmacophore_import_result() -> PharmacophoreImportResult:
    observations = tuple(
        sample.source_result.source_observations[0] for sample in _validation_input().samples
    )
    source = observations[0].source_provenance.model_dump(mode="json")
    source.pop("source_row_number")
    provenance = PharmacophoreImportProvenance.model_validate(source)
    row_numbers = tuple(item.source_row_number for item in observations)
    return PharmacophoreImportResult(
        provenance=provenance,
        source_row_numbers=row_numbers,
        observations=observations,
        source_row_count=len(observations),
        observation_count=len(observations),
        issue_count=0,
    )


def _dataset_row(
    molecule_id: str,
    structure: str,
    row: int,
    dataset_class: DatasetClass,
) -> DatasetRow:
    return DatasetRow(
        source_row_number=row,
        molecule_id=molecule_id,
        experimental_class=dataset_class,
        structure=structure,
    )


def test_contracts_use_real_domain_field_paths_and_are_canonical() -> None:
    roc_contract = DataContract.for_id("roc_result")

    assert roc_contract.model_type == "pharmvalidate.domain.validation.RocResult"
    assert roc_contract.required_fields == (
        "points",
        "requested_direction_auc",
        "input_data.input_evidence_sha256",
    )
    with pytest.raises(ValidationError, match="canonical"):
        DataContract.model_validate(
            {
                **roc_contract.model_dump(mode="json"),
                "required_fields": ["roc_points", "input_evidence_sha256"],
            }
        )


def test_crossminer_route_generates_conformers_then_exposes_existing_artifacts() -> None:
    plan = build_workflow("prepared_molecules", "pharmacophore_export_table")
    active = tuple(node.node_id for node in plan.nodes if node.state != "skip")

    assert active == ("conformer_generation", "crossminer_artifact_exposure")
    assert plan.node("crossminer_artifact_exposure").required_contract_ids == (
        "conformer_ensembles",
    )


def test_imported_node_declares_and_requires_typed_external_evidence() -> None:
    plan = build_workflow(
        "pharmacophore_results_table",
        "pharmacophore_import_result",
        imported_nodes=("pharmacophore_results_import",),
    )
    imported = plan.node("pharmacophore_results_import")

    assert imported.required_import_contracts == ("pharmacophore_import_result",)
    assert imported.required_import_artifacts == ("pharmacophore_results_table",)
    with pytest.raises(WorkflowDependencyError, match="imported evidence"):
        execute_workflow(plan, initial_evidence={}, imported_evidence={}, handlers={})
    with pytest.raises(WorkflowDependencyError, match="PharmacophoreImportResult"):
        execute_workflow(
            plan,
            initial_evidence={},
            imported_evidence={"pharmacophore_import_result": object()},
            handlers={},
        )

    imported_result = run_pharmacophore_import_command(
        PharmacophoreImportCommand(
            source_path="tests/fixtures/crossminer/project_generated_fit_results.csv",
            score_field=CrossMinerScoreField.FIT,
        )
    ).result
    imported_evidence = {"pharmacophore_import_result": imported_result}
    with pytest.raises(WorkflowDependencyError, match="imported artifact"):
        execute_workflow(
            plan,
            initial_evidence={},
            imported_evidence=imported_evidence,
            handlers={"pharmacophore_results_import": lambda _: pytest.fail("handler ran")},
        )
    with pytest.raises(WorkflowDependencyError, match="ArtifactReference"):
        execute_workflow(
            plan,
            initial_evidence={"pharmacophore_results_table": object()},
            imported_evidence=imported_evidence,
            handlers={"pharmacophore_results_import": lambda _: pytest.fail("handler ran")},
        )

    source_artifact = ArtifactReference(
        artifact_id="crossminer-results",
        kind="pharmacophore_results_table",
        locator="inputs/results.csv",
        run_id="run-1",
    )
    executed = execute_workflow(
        plan,
        initial_evidence={"pharmacophore_results_table": source_artifact},
        imported_evidence=imported_evidence,
        handlers={"pharmacophore_results_import": lambda _: pytest.fail("handler ran")},
    )
    assert executed["pharmacophore_import_result"] == imported_result
    assert executed["pharmacophore_results_table"] == source_artifact


def test_plan_and_command_results_reject_coordinated_persisted_tampering() -> None:
    plan = build_workflow("roc_ready_table", "figure_artifacts")
    round_trip = WorkflowPlan.model_validate_json(plan.model_dump_json())
    assert round_trip == plan

    payload = plan.model_dump(mode="json")
    payload["active_node_ids"] = ["figure_generation"]
    payload["output_contracts"] = ["report_artifact"]
    payload["nodes"][0]["state"] = "run"
    with pytest.raises(ValidationError, match="canonical"):
        WorkflowPlan.model_validate(payload)
    with pytest.raises(ValidationError, match="canonical|requires contract fields"):
        plan.model_copy(update={"end": "report_artifact", "output_contracts": ("report_artifact",)})

    result = BuildWorkflowResult(plan=plan, output_contracts=plan.output_contracts)
    with pytest.raises(ValidationError, match="output_contracts"):
        result.model_copy(update={"output_contracts": ("report_artifact",)})


def test_imported_pharmacophore_evidence_executes_roc_report_path_with_provenance() -> None:
    plan = build_workflow(
        "pharmacophore_results_table",
        "report_artifact",
        imported_nodes=("pharmacophore_results_import",),
    )
    imported_result = _pharmacophore_import_result()
    source_artifact = ArtifactReference(
        artifact_id="crossminer-results",
        kind="pharmacophore_results_table",
        locator="inputs/results.csv",
        run_id="run-1",
    )

    def collapse_handler(evidence):
        imported = PharmacophoreImportResult.model_validate(evidence["pharmacophore_import_result"])
        return {
            "roc_ready_table": tuple(collapse_to_parent(imported.observations, AggregationPolicy()))
        }

    def roc_handler(evidence):
        ready = evidence["roc_ready_table"]
        command = RocAnalysisCommand(input_data=ValidationInput.from_parent_results(ready))
        return {"roc_result": run_roc_analysis_command(command).result}

    report_artifact = ArtifactReference(
        artifact_id="report",
        kind="scientific_report",
        locator="reports/report.html",
        run_id="run-1",
    )
    handlers = {
        "parent_results_collapse": collapse_handler,
        "roc_analysis": roc_handler,
        "report_generation": lambda _: {"report_artifact": report_artifact},
    }
    with pytest.raises(WorkflowDependencyError, match="imported artifact"):
        execute_workflow(
            plan,
            initial_evidence={},
            imported_evidence={"pharmacophore_import_result": imported_result},
            handlers=handlers,
        )
    executed = execute_workflow(
        plan,
        initial_evidence={"pharmacophore_results_table": source_artifact},
        imported_evidence={"pharmacophore_import_result": imported_result},
        handlers=handlers,
    )

    assert executed["pharmacophore_results_table"] == source_artifact
    assert executed["pharmacophore_import_result"] == imported_result
    assert executed["report_artifact"] == report_artifact


def test_scientific_commands_are_typed_thin_executable_wrappers() -> None:
    validation_input = _validation_input()
    roc = run_roc_analysis_command(RocAnalysisCommand(input_data=validation_input))
    collapsed = run_parent_collapse_command(
        ParentCollapseCommand(
            observations=tuple(
                sample.source_result.source_observations[0] for sample in validation_input.samples
            ),
            aggregation_policy=AggregationPolicy(),
        )
    )
    decoys = run_decoy_audit_command(
        DecoyAuditCommand(
            actives=(
                _dataset_row("a1", "CCO", 2, DatasetClass.ACTIVE),
                _dataset_row("a2", "CCN", 3, DatasetClass.ACTIVE),
            ),
            decoys=(
                _dataset_row("d1", "CCC", 10, DatasetClass.DECOY),
                _dataset_row("d2", "CCCl", 11, DatasetClass.DECOY),
            ),
            config=DecoyAuditConfig(),
        )
    )

    assert roc.result.input_data.input_evidence_sha256 == validation_input.input_evidence_sha256
    assert roc.result.points
    assert len(collapsed.results) == 4
    assert decoys.result.active_count == 2
    assert decoys.result.decoy_count == 2


def test_file_import_commands_and_crossminer_exposure_use_existing_core_artifacts(
    tmp_path: Path,
) -> None:
    molecule_fixture = Path("tests/fixtures/molecules/ethanol_explicit.sdf")
    crossminer_fixture = Path("tests/fixtures/crossminer/project_generated_fit_results.csv")
    molecule_import = run_molecule_import_command(
        MoleculeImportCommand(source_path=str(molecule_fixture))
    )
    pharmacophore_import = run_pharmacophore_import_command(
        PharmacophoreImportCommand(
            source_path=str(crossminer_fixture),
            score_field=CrossMinerScoreField.FIT,
        )
    )

    output = tmp_path / "artifacts"
    output.mkdir()
    ensemble = output / "conformers.sdf"
    manifest = output / "conformers_manifest.parquet"
    ensemble.write_text("existing ensemble", encoding="utf-8")
    manifest.write_bytes(b"existing manifest")
    batch = ConformerBatchResult(
        output_dir=str(output),
        checkpoint_path=str(tmp_path / "checkpoint.json"),
        ensemble_sdf_path=str(ensemble),
        manifest_parquet_path=str(manifest),
        completed_parent_count=0,
        generated_parent_count=0,
        total_conformer_count=0,
    )
    exposed = expose_crossminer_artifacts(
        CrossMinerArtifactExposureCommand(
            batch_result=batch,
            project_root=str(tmp_path),
            run_id="run-1",
        )
    )

    assert molecule_import.result.success_count == 1
    assert pharmacophore_import.result.observation_count == 3
    assert tuple(item.locator for item in exposed.artifacts) == (
        "artifacts/conformers.sdf",
        "artifacts/conformers_manifest.parquet",
    )


def test_fresh_process_executes_scientific_command_with_gui_import_blocked(tmp_path: Path) -> None:
    script = tmp_path / "no_gui_command.py"
    script.write_text(
        """
import importlib.abc
import sys

class BlockGui(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        forbidden = (
            fullname == 'PySide6'
            or fullname.startswith('PySide6.')
            or fullname == 'pharmvalidate.gui'
            or fullname.startswith('pharmvalidate.gui.')
        )
        if forbidden:
            raise AssertionError(f'forbidden GUI import: {fullname}')
        return None

sys.meta_path.insert(0, BlockGui())
from pharmvalidate.application.commands import DecoyAuditCommand, run_decoy_audit_command
from pharmvalidate.datasets import DecoyAuditConfig
from pharmvalidate.domain import DatasetClass, DatasetRow

def row(identifier, structure, number, kind):
    return DatasetRow(
        source_row_number=number,
        molecule_id=identifier,
        experimental_class=kind,
        structure=structure,
    )

result = run_decoy_audit_command(DecoyAuditCommand(
    actives=(row('a1', 'CCO', 2, DatasetClass.ACTIVE),),
    decoys=(row('d1', 'CCC', 3, DatasetClass.DECOY),),
    config=DecoyAuditConfig(),
))
print(result.result.active_count, result.result.decoy_count)
""".strip(),
        encoding="utf-8",
    )

    completed = subprocess.run(
        [sys.executable, str(script)],
        capture_output=True,
        check=False,
        text=True,
    )

    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert completed.stdout.strip() == "1 1"
    assert json.loads("{}") == {}
