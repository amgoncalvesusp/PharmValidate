"""Executable acceptance exercise using real chemistry and scientific report services."""

import json
import platform
import tempfile
from pathlib import Path
from typing import Any


def run_smoke(output: Path, *, runtime_is_frozen: bool) -> int:
    from .gui.app import create_main_window, ensure_application
    from .gui.licenses import load_compliance_documents

    application = ensure_application([])
    window = create_main_window()
    try:
        window.show()
        application.processEvents()
        assert window.isVisible() and not window.grab().isNull()
        with tempfile.TemporaryDirectory(prefix="pharmvalidate-native-") as directory:
            root = Path(directory)
            _chemistry(root)
            _reports(window, root)
        documents = load_compliance_documents()
        assert "Adriano Marques" in documents.citation_text
        assert "MIT License" in documents.license_text
        assert "Adriano Marques" in documents.license_text
        assert "pyside6" in documents.notices_text.lower() and len(documents.notices_text) > 1000
        payload = {
            "schema_version": 1,
            "platform": platform.system(),
            "runtime_is_frozen": runtime_is_frozen,
            "checks": {"gui": True, "chemistry": True, "reports": True, "licenses": True},
        }
        # A proof is never published unless every real operation above succeeded.
        with output.open("x", encoding="utf-8") as stream:
            json.dump(payload, stream, indent=2)
        return 0
    finally:
        window.close()
        application.processEvents()


def _chemistry(root: Path) -> None:
    from rdkit import Chem

    from .application.molecular import MolecularConversionCommand, MolecularWorkflowService
    from .chemistry.conformers import ConformerGenerationConfig, generate_conformers

    molecule = Chem.MolFromSmiles("C[C@H](O)CC")
    assert molecule is not None
    source = root / "input.sdf"
    with Chem.SDWriter(str(source)) as writer:
        writer.write(molecule)
    outcome = MolecularWorkflowService().convert(
        MolecularConversionCommand(source_path=str(source))
    )
    assert len(outcome.result.results) == 1
    generated = generate_conformers(
        Chem.AddHs(molecule), ConformerGenerationConfig(max_conformers=3, master_seed=17)
    )
    assert generated.final_count > 0


def _reports(window: Any, root: Path) -> None:
    from .adapters import CrossMinerAdapter
    from .application.validation_run import ValidationRunPolicy, execute_validation_run
    from .domain import ColumnMapping, ScoreDirection
    from .validation.collapse import AggregationPolicy

    source = root / "scores.csv"
    source.write_text(
        "ID,Class,Fit,State\nA1,active,4,valid_score\nA2,active,2,valid_score\n"
        "D1,decoy,3,valid_score\nD2,decoy,1,valid_score\n",
        encoding="utf-8",
    )
    imported = CrossMinerAdapter(
        mapping=ColumnMapping(
            molecule_id="ID", experimental_class="Class", score="Fit", result_state="State"
        ),
        score_direction=ScoreDirection.HIGHER_IS_BETTER,
    ).read(source)
    project = root / "project"
    assert window.project_manager.create_project(project, name="Native acceptance") is not None
    result = execute_validation_run(
        project,
        imported,
        aggregation_policy=AggregationPolicy(),
        scoring_policy=ValidationRunPolicy(bootstrap_replicates=20),
    )
    roc = result.workspace_command.roc_result
    assert roc is not None and roc.requested_direction_auc == 0.75
    assert window.project_manager.open_project(project) is not None
    window.validation_flow.present(result)
    for kind, suffix in (
        ("html", ".html"),
        ("pdf", ".pdf"),
        ("workbook", ".xlsx"),
        ("methods", ".md"),
    ):
        destination = root / ("report" + suffix)
        assert window.report_exporter.export_report(kind, destination) == destination
        assert destination.stat().st_size > 50
    assert (root / "report.pdf").read_bytes().startswith(b"%PDF")
    _plot(result, root)


def _plot(result: Any, root: Path) -> None:
    from .application.plot_editor import PlotApplicationService, PlotExportCommand

    destination = root / "roc.tiff"
    specification = result.plot_specification.model_copy(update={"export_format": "tiff"})
    PlotApplicationService().export_plot(
        PlotExportCommand(
            source=result.plot_source,
            specification=specification,
            destination=destination,
        )
    )
    assert destination.stat().st_size > 100
