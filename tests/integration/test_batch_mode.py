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


def _write_recipe(path: Path) -> Path:
    recipe = AnalysisRecipe(
        name="ROC validation recipe",
        module_ids=("datasets.import", "validation.roc"),
        config={"scoring": {"direction": "higher_is_better"}},
    )
    save_recipe(path, recipe)
    assert load_recipe(path) == recipe
    return path


def test_run_recipe_creates_isolated_project_and_json_summary(tmp_path: Path) -> None:
    recipe_path = _write_recipe(tmp_path / "recipe.json")
    input_path = tmp_path / "screen.csv"
    input_path.write_text("Molecule_ID,Fit\nmol-1,1.0\n", encoding="utf-8")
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
    (input_root / "10-good.csv").write_text("Molecule_ID,Fit\nmol-1,1.0\n", encoding="utf-8")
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
