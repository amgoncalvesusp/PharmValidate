"""Opt-in source provenance for release evidence; normal tests have no Git overhead."""

import os
import subprocess
from pathlib import Path

import pytest


def _identity() -> tuple[str, bool]:
    root = Path(__file__).resolve().parents[1]
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
    clean = not subprocess.check_output(
        ["git", "status", "--porcelain"], cwd=root, text=True
    ).strip()
    return revision, clean


@pytest.fixture(scope="session", autouse=True)
def release_evidence_provenance(record_testsuite_property):
    if os.environ.get("PHARMVALIDATE_RELEASE_EVIDENCE") != "1":
        yield
        return
    before = _identity()
    yield
    after = _identity()
    record_testsuite_property("revision", before[0])
    record_testsuite_property("tree_clean", str(before == after and before[1]).lower())
