from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

import pytest

from pharmvalidate.application.project_lifecycle import (
    ProjectLifecycleError,
    ProjectLifecycleService,
)


def test_portable_copy_rejects_symlink_parent_before_creating_external_directories(
    tmp_path: Path,
) -> None:
    service = ProjectLifecycleService()
    service.create_project(tmp_path / "project", name="Safe destination")
    outside = tmp_path / "outside"
    outside.mkdir()
    linked = tmp_path / "linked"
    try:
        linked.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("Directory symlinks are unavailable on this Windows host.")

    with pytest.raises(ProjectLifecycleError, match="reparse|links"):
        service.save_portable_copy(linked / "created" / "bundle.zip", input_artifact_ids=())
    assert not (outside / "created").exists()


def test_project_gui_modules_keep_scientific_layers_behind_application() -> None:
    gui_root = Path(__file__).parents[2] / "src" / "pharmvalidate" / "gui"
    for name in ("modules/projects.py", "modules/reports.py"):
        tree = ast.parse((gui_root / name).read_text(encoding="utf-8"))
        imports = {
            node.module
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.module is not None
        }
        assert not {
            "pharmvalidate.projects",
            "pharmvalidate.reports",
            "pharmvalidate.plotting",
            "pharmvalidate.validation",
        }.intersection(imports)


def test_default_main_window_startup_does_not_import_project_or_report_layers() -> None:
    script = """
import os
import sys
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
from PySide6.QtCore import QCoreApplication, QEvent
from pharmvalidate.gui.app import create_main_window, ensure_application
app = ensure_application([])
window = create_main_window()
for name in ('pharmvalidate.application.project_lifecycle', 'pharmvalidate.reports.pdf'):
    assert name not in sys.modules, name
window.close()
QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
app.processEvents()
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).parents[2],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
