from __future__ import annotations

import json
from pathlib import Path

from pharmvalidate.cli.main import main
from pharmvalidate.projects import AnalysisRecipe, save_recipe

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
    return path


def test_main_returns_human_module_summary(capsys) -> None:
    exit_code = main(["report"])
    captured = capsys.readouterr()

    assert exit_code == 0
    assert captured.err == ""
    assert captured.out.startswith("Module: reporting.report\n")


def test_main_returns_human_error_to_stderr(capsys, tmp_path: Path) -> None:
    exit_code = main(
        [
            "run-recipe",
            "--recipe",
            str(tmp_path / "missing.json"),
            "--input-root",
            str(tmp_path / "missing.csv"),
            "--output-root",
            str(tmp_path / "results"),
        ]
    )
    captured = capsys.readouterr()

    assert exit_code == 1
    assert captured.out == ""
    assert captured.err.startswith("FileNotFoundError: ")


def test_main_returns_json_recipe_summary(capsys, tmp_path: Path) -> None:
    recipe_path = _write_recipe(tmp_path / "recipe.json")
    input_path = tmp_path / "screen.csv"
    input_path.write_text(_VALID_SOURCE, encoding="utf-8")

    exit_code = main(
        [
            "run-recipe",
            "--recipe",
            str(recipe_path),
            "--input-root",
            str(input_path),
            "--output-root",
            str(tmp_path / "results"),
            "--json",
        ]
    )
    captured = capsys.readouterr()
    payload = json.loads(captured.out)

    assert exit_code == 0
    assert captured.err == ""
    assert payload["ok"] is True
    assert payload["data"]["dataset_name"] == "screen"


def test_main_returns_exit_one_for_partial_batch_failure(capsys, tmp_path: Path) -> None:
    recipe_path = _write_recipe(tmp_path / "recipe.json")
    input_root = tmp_path / "datasets"
    input_root.mkdir()
    (input_root / "00-bad.txt").write_text("bad", encoding="utf-8")
    (input_root / "10-good.csv").write_text(_VALID_SOURCE, encoding="utf-8")

    exit_code = main(
        [
            "batch",
            "--recipe",
            str(recipe_path),
            "--input-root",
            str(input_root),
            "--output-root",
            str(tmp_path / "results"),
            "--json",
        ]
    )
    captured = capsys.readouterr()
    payload = json.loads(captured.out)

    assert exit_code == 1
    assert captured.err == ""
    assert payload["ok"] is True
    assert payload["data"]["success_count"] == 1
    assert payload["data"]["failure_count"] == 1


def test_main_returns_json_envelope_for_argparse_usage_errors(capsys) -> None:
    exit_code = main(["run-recipe", "--json"])
    captured = capsys.readouterr()
    payload = json.loads(captured.out)

    assert exit_code == 2
    assert captured.err == ""
    assert payload == {
        "error": {
            "code": "cli_usage_error",
            "message": (
                "the following arguments are required: --recipe, --input-root, --output-root"
            ),
            "type": "CliUsageError",
        },
        "ok": False,
    }


def test_main_validates_positive_batch_limits_as_json_usage_errors(capsys) -> None:
    exit_code = main(
        [
            "batch",
            "--recipe",
            "recipe.json",
            "--input-root",
            "inputs",
            "--output-root",
            "results",
            "--max-datasets",
            "0",
            "--max-input-bytes",
            "100",
            "--json",
        ]
    )
    captured = capsys.readouterr()
    payload = json.loads(captured.out)

    assert exit_code == 2
    assert captured.err == ""
    assert payload["error"]["code"] == "cli_usage_error"
    assert "positive integer" in payload["error"]["message"]
