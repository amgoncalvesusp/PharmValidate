from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from pharmvalidate.projects import AnalysisRecipe, load_recipe, save_recipe


def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "pharmvalidate.cli.main", *args],
        capture_output=True,
        check=False,
        text=True,
    )


_VALID_SOURCE = (
    "Molecule_ID,Microspecies_ID,Stereoisomer_ID,Conformer_ID,Class,Fit,Result_State\n"
    "A1,A1-m,A1-s,A1-c,active,4,valid_score\n"
    "A2,A2-m,A2-s,A2-c,active,2,valid_score\n"
    "D1,D1-m,D1-s,D1-c,decoy,3,valid_score\n"
    "D2,D2-m,D2-s,D2-c,decoy,1,valid_score\n"
)


def _write_recipe(path: Path) -> Path:
    recipe = AnalysisRecipe(
        name="ROC validation recipe",
        module_ids=("datasets.import", "validation.roc"),
        config={
            "import": {"adapter": "crossminer", "score_field": "Fit"},
            "validation": {"bootstrap_replicates": 20},
        },
    )
    save_recipe(path, recipe)
    assert load_recipe(path) == recipe
    return path


def test_run_recipe_creates_isolated_project_and_json_summary(tmp_path: Path) -> None:
    recipe_path = _write_recipe(tmp_path / "recipe.json")
    input_path = tmp_path / "screen.csv"
    input_path.write_text(_VALID_SOURCE, encoding="utf-8")
    output_root = tmp_path / "results"

    completed = _run_cli(
        "run-recipe",
        "--recipe",
        str(recipe_path),
        "--input-root",
        str(input_path),
        "--output-root",
        str(output_root),
        "--json",
    )

    assert completed.returncode == 0, completed.stdout or completed.stderr
    payload = json.loads(completed.stdout)
    project_root = Path(payload["data"]["project_root"])

    assert payload["ok"] is True
    assert payload["data"]["dataset_name"] == "screen"
    assert (project_root / "project.json").is_file()
    assert (project_root / "audit.ndjson").is_file()
    assert (project_root / "inputs" / "source.csv").is_file()
    assert (project_root / "artifacts" / "workflow-plan.json").is_file()
    assert Path(project_root / payload["data"]["artifact_locators"]["recipe"]).is_file()
    manifest = json.loads((project_root / "project.json").read_text(encoding="utf-8"))
    assert manifest["metadata"]["inventor"] == "Adriano Marques Gonçalves"
    assert manifest["metadata"]["affiliation"] == "UNIARA"


def test_batch_mode_records_failures_without_aborting_later_datasets(tmp_path: Path) -> None:
    recipe_path = _write_recipe(tmp_path / "recipe.json")
    input_root = tmp_path / "datasets"
    input_root.mkdir()
    (input_root / "00-bad.txt").write_text("not a supported table", encoding="utf-8")
    (input_root / "10-good.csv").write_text(_VALID_SOURCE, encoding="utf-8")
    output_root = tmp_path / "results"

    completed = _run_cli(
        "batch",
        "--recipe",
        str(recipe_path),
        "--input-root",
        str(input_root),
        "--output-root",
        str(output_root),
        "--json",
    )

    assert completed.returncode == 1
    payload = json.loads(completed.stdout)

    assert payload["ok"] is True
    assert payload["data"]["dataset_count"] == 2
    assert payload["data"]["success_count"] == 1
    assert payload["data"]["failure_count"] == 1
    completed_result = next(
        item for item in payload["data"]["datasets"] if item["status"] == "completed"
    )
    failed_result = next(item for item in payload["data"]["datasets"] if item["status"] == "failed")
    assert (Path(completed_result["project_root"]) / "project.json").is_file()
    assert Path(failed_result["failure_record"]).is_file()


def test_cli_executes_report_recipe_without_importing_qt(tmp_path: Path) -> None:
    recipe = AnalysisRecipe(
        name="Headless report",
        module_ids=("pharmacophore.import", "validation.roc", "reporting.report"),
        config={
            "import": {"adapter": "crossminer", "score_field": "Fit"},
            "validation": {"bootstrap_replicates": 20},
            "report": {"formats": ["html", "workbook", "methods"]},
        },
    )
    recipe_path = save_recipe(tmp_path / "report.json", recipe)
    source = tmp_path / "screen.csv"
    source.write_text(_VALID_SOURCE, encoding="utf-8")
    script = (
        "import sys; from pharmvalidate.cli.main import main; "
        "code = main(sys.argv[1:]); "
        "assert not any(name.startswith('PySide6') for name in sys.modules); sys.exit(code)"
    )
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            script,
            "run-recipe",
            "--recipe",
            str(recipe_path),
            "--input-root",
            str(source),
            "--output-root",
            str(tmp_path / "output"),
            "--json",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    result = json.loads(completed.stdout)["data"]
    root = Path(result["project_root"])
    for kind in ("html", "workbook", "methods"):
        assert (root / result["artifact_locators"][kind]).is_file()
    assert "0.75" in (root / result["artifact_locators"]["html"]).read_text(encoding="utf-8")
