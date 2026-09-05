from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from pharmvalidate.cli.main import main

SOURCE = (
    "Molecule_ID,Microspecies_ID,Stereoisomer_ID,Conformer_ID,Class,Fit,Result_State\n"
    "A1,A1-m,A1-s,A1-c,active,4,valid_score\n"
    "A2,A2-m,A2-s,A2-c,active,2,valid_score\n"
    "D1,D1-m,D1-s,D1-c,decoy,3,valid_score\n"
    "D2,D2-m,D2-s,D2-c,decoy,1,valid_score\n"
)


def _config(tmp_path: Path, name: str, payload: dict) -> str:
    path = tmp_path / name
    path.write_text(json.dumps(payload), encoding="utf-8")
    return str(path)


def _call(capsys, *args: str) -> tuple[int, dict]:
    code = main([*args, "--json"])
    return code, json.loads(capsys.readouterr().out)


def test_plan_is_explicitly_not_execution(capsys):
    code, result = _call(capsys, "convert")
    assert code == 0
    assert result["data"]["mode"] == "plan_only"


@pytest.mark.parametrize("command", ["convert", "conformers", "validate", "report"])
def test_partial_execution_arguments_are_not_silently_planned(command, capsys, tmp_path):
    code, result = _call(capsys, command, "--output", str(tmp_path / "out"))
    assert code != 0
    assert "input" in result["error"]["message"].lower()


def test_import_requires_explicit_adapter_and_preserves_all_observations(capsys, tmp_path):
    source = tmp_path / "screen.csv"
    source.write_text(SOURCE, encoding="utf-8")
    code, _ = _call(capsys, "import-pharmacophore", "--input", str(source))
    assert code != 0
    config = _config(tmp_path, "import.json", {"adapter": "crossminer", "score_field": "Fit"})
    output = tmp_path / "canonical.json"
    code, result = _call(
        capsys,
        "import-pharmacophore",
        "--input",
        str(source),
        "--config",
        config,
        "--output",
        str(output),
    )
    assert code == 0, result
    assert len(json.loads(output.read_text())["observations"]) == 4
    code, _ = _call(
        capsys,
        "import-pharmacophore",
        "--input",
        str(source),
        "--config",
        config,
        "--output",
        str(output),
    )
    assert code != 0


@pytest.mark.parametrize("command", ["dataset-audit", "decoys"])
def test_dataset_tools_require_confirmed_mapping_and_execute(command, capsys, tmp_path):
    source = tmp_path / "dataset.csv"
    source.write_text("id,class,smiles\nA,active,CCO\nD,decoy,CCCC\n", encoding="utf-8")
    config = _config(
        tmp_path,
        "mapping.json",
        {
            "molecule_id": "id",
            "experimental_class": "class",
            "structure": "smiles",
            "class_mapping_confirmed": True,
        },
    )
    code, _ = _call(capsys, command, "--input", str(source))
    assert code != 0
    code, result = _call(capsys, command, "--input", str(source), "--config", config)
    assert code == 0, result
    assert result["data"]["result"]["audit"]["active_count"] == 1
    assert result["data"]["result"]["audit"]["decoy_count"] == 1


def _subprocess(*args: str) -> dict:
    script = (
        "import sys; from pharmvalidate.cli.main import main; code = main(sys.argv[1:]); "
        "assert not any(name.startswith('PySide6') for name in sys.modules); raise SystemExit(code)"
    )
    completed = subprocess.run(
        [sys.executable, "-c", script, *args, "--json"],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    return json.loads(completed.stdout)["data"]


@pytest.mark.parametrize("fresh_process", [True, False])
def test_fresh_headless_convert_conformers_validate_reopen_report(tmp_path, capsys, fresh_process):
    def run(*args):
        if fresh_process:
            return _subprocess(*args)
        code, payload = _call(capsys, *args)
        assert code == 0, payload
        return payload["data"]

    source = Path("tests/fixtures/molecules/ethanol_explicit.sdf").resolve()
    smiles = tmp_path / "converted.smi"
    converted = run("convert", "--input", str(source), "--output", str(smiles))
    assert converted["result"]["record_count"] == 1
    conformer_input = tmp_path / "parents.smi"
    conformer_input.write_text("CCO ethanol\n", encoding="utf-8")
    setup = _config(
        tmp_path,
        "conformers.json",
        {"max_conformers": 2, "master_seed": 137, "minimization": "none", "worker_policy": 1},
    )
    generated = run(
        "conformers",
        "--input",
        str(conformer_input),
        "--config",
        setup,
        "--output",
        str(tmp_path / "conformer-project"),
    )
    assert generated["result"]["result"]["total_conformer_count"] == 2
    project = tmp_path / "validation-project"
    scores = tmp_path / "scores.csv"
    scores.write_text(SOURCE, encoding="utf-8")
    config = _config(
        tmp_path,
        "validation.json",
        {
            "import": {"adapter": "crossminer", "score_field": "Fit"},
            "validation": {"bootstrap_replicates": 20},
        },
    )
    validated = run(
        "validate",
        "--input",
        str(scores),
        "--output",
        str(project),
        "--config",
        config,
        "--analysis-unit",
        "parent",
    )
    assert validated["auc"] == pytest.approx(0.75)
    for kind, suffix in (("html", "html"), ("pdf", "pdf"), ("xlsx", "xlsx"), ("methods", "txt")):
        destination = tmp_path / f"report.{suffix}"
        exported = run(
            "report",
            "--input",
            str(project),
            "--output",
            str(destination),
            "--run-id",
            validated["run_id"],
            "--format",
            kind,
        )
        assert exported["run_id"] == validated["run_id"]
        assert destination.stat().st_size > 100


def test_conformer_native_input_creates_immutable_runs(capsys, tmp_path):
    from pharmvalidate.projects import ProjectStore

    config = _config(tmp_path, "setup.json", {"max_conformers": 1, "minimization": "none"})
    root = tmp_path / "project"
    args = (
        "conformers",
        "--input",
        "tests/fixtures/molecules/ethanol_explicit.sdf",
        "--config",
        config,
        "--output",
        str(root),
    )
    code, first = _call(capsys, *args)
    assert code == 0, first
    artifact = Path(first["data"]["result"]["result"]["ensemble_sdf_path"])
    saved = artifact.read_bytes()
    code, second = _call(capsys, *args)
    assert code == 0, second
    assert first["data"]["run_id"] != second["data"]["run_id"]
    assert artifact.read_bytes() == saved
    manifest = ProjectStore.open(root).manifest
    assert len(manifest.run_ids) == 2
    assert not manifest.settings["interrupted_jobs"]


@pytest.mark.parametrize("payload", [[], {"source_path": "override.sdf"}, {"unknown": 1}])
def test_invalid_conversion_configuration_is_rejected(payload, capsys, tmp_path):
    config = _config(tmp_path, "invalid.json", payload)
    code, _ = _call(
        capsys,
        "convert",
        "--input",
        "tests/fixtures/molecules/ethanol_explicit.sdf",
        "--output",
        str(tmp_path / "out.smi"),
        "--config",
        config,
    )
    assert code != 0
    assert not (tmp_path / "out.smi").exists()


def test_execution_preflights_required_policy_and_output(capsys, tmp_path):
    for args in (
        ("validate", "--input", "x.csv"),
        ("report", "--input", "project"),
        ("report", "--input", "project", "--output", str(tmp_path / "out.html")),
    ):
        code, _ = _call(capsys, *args)
        assert code != 0


def test_conformer_nonsequential_policy_is_explicitly_rejected(capsys, tmp_path):
    source = tmp_path / "source.smi"
    source.write_text("CCO ethanol\n", encoding="utf-8")
    config = _config(tmp_path, "workers.json", {"worker_policy": 2})
    code, result = _call(
        capsys,
        "conformers",
        "--input",
        str(source),
        "--config",
        config,
        "--output",
        str(tmp_path / "project"),
    )
    assert code != 0
    assert "worker_policy=1" in result["error"]["message"]


@pytest.mark.parametrize("scenario", ["all_no_hit", "one_class"])
def test_validate_unavailable_roc_fails_but_preserves_diagnostic_run(scenario, capsys, tmp_path):
    from pharmvalidate.application.validation_run import reopen_validation_run
    from pharmvalidate.projects import ProjectStore

    source = tmp_path / "scores.csv"
    rows = SOURCE.splitlines()
    if scenario == "all_no_hit":
        rows = [rows[0], *[",".join([*row.split(",")[:5], "", "no_hit"]) for row in rows[1:]]]
    else:
        rows = [row.replace(",decoy,", ",active,") for row in rows]
    source.write_text("\n".join(rows) + "\n", encoding="utf-8")
    config = _config(
        tmp_path,
        "config.json",
        {
            "import": {"adapter": "crossminer", "score_field": "Fit"},
            "validation": {"bootstrap_replicates": 20},
        },
    )
    root = tmp_path / "project"
    code, payload = _call(
        capsys,
        "validate",
        "--input",
        str(source),
        "--output",
        str(root),
        "--config",
        config,
        "--analysis-unit",
        "parent",
    )
    assert code != 0, payload
    assert payload["ok"] is False
    store = ProjectStore.open(root)
    assert len(store.manifest.run_ids) == 1
    run_id = store.manifest.run_ids[0]
    assert run_id in payload["error"]["message"]
    assert str(store.root) in payload["error"]["message"]
    reopened = reopen_validation_run(root, run_id)
    assert reopened.workspace_command.roc_result is None
    assert len(reopened.workspace_command.input_data.samples) == 4
