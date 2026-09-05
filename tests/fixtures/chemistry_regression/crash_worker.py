"""Fresh-process harness for the real conformer worker and persisted project state."""

from __future__ import annotations

import sys
from pathlib import Path

from pharmvalidate.application.job_persistence import load_conformer_command
from pharmvalidate.application.molecular import run_conformer_job_command
from pharmvalidate.jobs.cancellation import CancellationToken
from pharmvalidate.projects import ProjectStore
from pharmvalidate.projects.checkpoints import atomic_write_bytes


def main() -> None:
    root = Path(sys.argv[1])
    pause = sys.argv[2] == "pause"
    store = ProjectStore.open(root)
    command = load_conformer_command(store.root, store.manifest, "regression-crash-run")

    def report(**event: object) -> None:
        if pause and event.get("completed_units") == 2:
            atomic_write_bytes(root / "checkpoint-ready.json", b'{"completed_parent_count":2}')
            # The parent kills this process. A cancellation token is never set.
            sys.stdin.buffer.read(1)
            raise RuntimeError("Crash harness was released without being killed.")

    outcome = run_conformer_job_command(CancellationToken(), report, command)
    atomic_write_bytes(root / "finished.json", outcome.result.model_dump_json().encode("utf-8"))


if __name__ == "__main__":
    main()
