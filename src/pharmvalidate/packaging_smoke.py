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
            _molecular_imports(root)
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
            "checks": {
                "gui": True,
                "chemistry": True,
                "molecular_imports": True,
                "reports": True,
                "licenses": True,
            },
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


def _molecular_imports(root: Path) -> None:
    """Exercise packaged import adapters, not an external chemistry installation."""
    from rdkit import Chem

    from .application.data_quality import (
        GenericPharmacophoreImportCommand,
        run_generic_pharmacophore_import,
    )
    from .application.molecular_inputs import (
        conformer_parents_from_conversion,
        load_conformer_molecular,
    )
    from .chemistry.conformers import ConformerGenerationConfig, generate_conformers
    from .datasets.importers import preview_dataset
    from .domain import ColumnMapping, ScoreDirection

    sdf = root / "tagged.sdf"
    with Chem.SDWriter(str(sdf)) as writer:
        for name, label, score in (("A", "active", "0.9"), ("D", "decoy", "0.1")):
            molecule = Chem.MolFromSmiles("CCO")
            assert molecule is not None
            for key, value in (
                ("_Name", name),
                ("Class", label),
                ("Score", score),
                ("State", "valid_score"),
            ):
                molecule.SetProp(key, value)
            writer.write(molecule)
    mapping = ColumnMapping(
        molecule_id="molecule_id",
        experimental_class="Class",
        score="Score",
        result_state="State",
        class_mapping_confirmed=True,
    )
    imported = run_generic_pharmacophore_import(
        GenericPharmacophoreImportCommand(
            source_path=str(sdf),
            mapping=mapping,
            score_direction=ScoreDirection.HIGHER_IS_BETTER,
        )
    ).result
    assert [row.score for row in imported.observations] == [0.9, 0.1]
    mol2 = root / "two-molecules.mol2"
    block = (
        "@<TRIPOS>MOLECULE\n{name}\n5 4 0 0 0\nSMALL\nNO_CHARGES\n\n"
        "@<TRIPOS>ATOM\n1 C 0 0 0 C.3 1 MOL 0\n2 H 1 0 0 H 1 MOL 0\n"
        "3 H -1 0 0 H 1 MOL 0\n4 H 0 1 0 H 1 MOL 0\n5 H 0 0 1 H 1 MOL 0\n"
        "@<TRIPOS>BOND\n1 1 2 1\n2 1 3 1\n3 1 4 1\n4 1 5 1\n"
    )
    mol2.write_text(block.format(name="M1") + block.format(name="M2"), encoding="utf-8")
    for path in (sdf, mol2):
        assert preview_dataset(path).row_count == 2
        parents = conformer_parents_from_conversion(load_conformer_molecular(path))
        assert len(parents) == 2
        for parent in parents:
            molecule = Chem.MolFromMolBlock(parent.variants[0].structure_block, removeHs=False)
            assert molecule is not None
            generated = generate_conformers(
                molecule, ConformerGenerationConfig(max_conformers=2, master_seed=17)
            )
            assert generated.final_count > 0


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
