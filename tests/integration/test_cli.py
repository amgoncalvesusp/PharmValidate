from __future__ import annotations

import json
import subprocess
import sys
import tomllib
from pathlib import Path


def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "pharmvalidate.cli.main", *args],
        capture_output=True,
        check=False,
        text=True,
    )


def test_cli_entrypoint_and_help_expose_required_commands() -> None:
    pyproject = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))

    assert pyproject["project"]["scripts"]["pharmvalidate"] == "pharmvalidate.cli.main:main"
    completed = _run_cli("--help")

    assert completed.returncode == 0
    for command in (
        "convert",
        "conformers",
        "dataset-audit",
        "decoys",
        "import-pharmacophore",
        "validate",
        "report",
        "run-recipe",
        "batch",
    ):
        assert command in completed.stdout


def test_cli_json_mode_returns_machine_readable_workflow_plan() -> None:
    completed = _run_cli("report", "--json")

    assert completed.returncode == 0, completed.stdout or completed.stderr
    payload = json.loads(completed.stdout)

    assert payload["ok"] is True
    assert payload["data"]["module_id"] == "reporting.report"
    assert payload["data"]["plan"]["start"] == "roc_result"
    assert payload["data"]["plan"]["end"] == "report_artifact"


def test_cli_default_mode_returns_human_summary() -> None:
    completed = _run_cli("report")

    assert completed.returncode == 0, completed.stdout or completed.stderr
    assert completed.stdout.startswith("Module: reporting.report\n")
    assert '"ok"' not in completed.stdout


def test_cli_json_mode_returns_machine_readable_errors(tmp_path: Path) -> None:
    missing_output = tmp_path / "results"
    completed = _run_cli(
        "run-recipe",
        "--recipe",
        str(tmp_path / "missing.json"),
        "--input-root",
        str(tmp_path / "missing.csv"),
        "--output-root",
        str(missing_output),
        "--json",
    )

    assert completed.returncode == 1
    payload = json.loads(completed.stdout)

    assert payload["ok"] is False
    assert payload["error"]["type"] == "FileNotFoundError"


def test_cli_json_mode_owns_argparse_errors_without_stderr() -> None:
    completed = _run_cli("batch", "--json")

    assert completed.returncode == 2
    assert completed.stderr == ""
    assert completed.stdout.count('"ok"') == 1
    payload = json.loads(completed.stdout)
    assert payload["ok"] is False
    assert payload["error"] == {
        "code": "cli_usage_error",
        "message": "the following arguments are required: --recipe, --input-root, --output-root",
        "type": "CliUsageError",
    }
