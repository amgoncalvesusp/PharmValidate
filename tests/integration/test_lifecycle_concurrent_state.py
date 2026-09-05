from pathlib import Path

import pytest

from pharmvalidate.application.project_lifecycle import (
    ProjectLifecycleError,
    ProjectLifecycleService,
    SaveProjectStateCommand,
)
from pharmvalidate.projects import ProjectStore


def test_stale_autosave_cannot_erase_externally_registered_job(tmp_path: Path):
    service = ProjectLifecycleService()
    session = service.create_project(tmp_path / "study", name="State")
    external = ProjectStore.open(session.root)
    changed = external.manifest.model_copy(update={"settings": {"interrupted_jobs": {"r": {}}}})
    external.save(changed)
    command = SaveProjectStateCommand(
        project_root=session.root,
        project_id=session.manifest.metadata.project_id,
        manifest=session.manifest.model_copy(update={"settings": {"ui_state": "changed"}}),
    )
    with pytest.raises(ProjectLifecycleError, match="changed on disk"):
        service.save_project(command)
    assert ProjectStore.open(session.root).manifest == changed
