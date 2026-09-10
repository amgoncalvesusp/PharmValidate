import json
import os
import subprocess
import sys
from pathlib import Path


def test_distribution_entrypoint_runs_actual_source_smoke(tmp_path):
    proof = tmp_path / "proof.json"
    result = subprocess.run(
        [sys.executable, "packaging/desktop_entry.py", "--self-test", "--output", str(proof)],
        cwd=Path(__file__).resolve().parents[2],
        env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    evidence = json.loads(proof.read_text(encoding="utf-8"))
    assert evidence["checks"] == {
        "gui": True,
        "chemistry": True,
        "molecular_imports": True,
        "reports": True,
        "licenses": True,
    }
    assert evidence["runtime_is_frozen"] is False
