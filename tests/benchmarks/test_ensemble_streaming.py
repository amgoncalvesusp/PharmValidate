"""Small always-on memory-shape regression for the real batch writer."""

from pathlib import Path

import pytest
from rdkit import Chem
from workloads import _parent

from pharmvalidate.chemistry.conformers import ConformerGenerationConfig
from pharmvalidate.jobs.cancellation import CancellationToken
from pharmvalidate.jobs.models import ConformerBatchConfig
from pharmvalidate.jobs.workers import run_conformer_batch


def test_batch_ensemble_never_slurps_sdf_coordinates_into_python_text(tmp_path, monkeypatch):
    original_read = Path.read_text

    def guarded_read(path, *args, **kwargs):
        assert path.suffix != ".sdf", "Coordinates must stream; never accumulate SDF text."
        return original_read(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", guarded_read)
    result = run_conformer_batch(
        tuple(_parent(index, "CCO") for index in range(3)),
        ConformerBatchConfig(
            conformer_config=ConformerGenerationConfig(
                master_seed=137, max_conformers=3, minimization="none"
            ),
            write_manifest_xlsx=False,
        ),
        tmp_path / "output",
        tmp_path / "checkpoint.json",
        CancellationToken(),
    )
    assert result.total_conformer_count == 9
    supplier = Chem.SDMolSupplier(result.ensemble_sdf_path, removeHs=False)
    assert sum(molecule is not None for molecule in supplier) == 9
    assert not list((tmp_path / "output").glob(".conformers.sdf.*.tmp"))


def test_failed_stream_preserves_previous_ensemble_and_removes_temporary(tmp_path, monkeypatch):
    import pharmvalidate.jobs.workers as workers

    parents = (_parent(0, "CCO"),)
    config = ConformerBatchConfig(
        conformer_config=ConformerGenerationConfig(
            master_seed=137, max_conformers=2, minimization="none"
        ),
        write_manifest_xlsx=False,
    )
    result = run_conformer_batch(
        parents, config, tmp_path / "output", tmp_path / "checkpoint.json", CancellationToken()
    )
    previous = Path(result.ensemble_sdf_path).read_bytes()

    def fail_copy(source, destination, **kwargs):
        destination.write(source.read(64))
        raise OSError("injected stream failure")

    monkeypatch.setattr(workers.shutil, "copyfileobj", fail_copy)
    with pytest.raises(OSError, match="injected stream failure"):
        run_conformer_batch(
            parents, config, tmp_path / "output", tmp_path / "checkpoint.json", CancellationToken()
        )
    assert Path(result.ensemble_sdf_path).read_bytes() == previous
    assert not list((tmp_path / "output").glob(".conformers.sdf.*.tmp"))
