# Task 2 Report — Domain Identifiers, Molecular Lineage, Warnings, and Provenance

Date: 2026-08-31
Branch: `feat/pharmvalidate-v1`
Base HEAD provided in brief: `f53ff51`

## Scope Delivered

Implemented immutable Pydantic domain contracts for:

- `EntityId`
- `MoleculeRecord`
- `MicrospeciesRecord`
- `StereoisomerRecord`
- `ConformerRecord`
- `LineageIndex`
- `WarningCode`
- `ScientificWarning`
- `ProvenanceRecord`

Added package export surface required for `pharmvalidate.domain`.

## Files

Created:

- `src/pharmvalidate/domain/__init__.py`
- `src/pharmvalidate/domain/ids.py`
- `src/pharmvalidate/domain/molecules.py`
- `src/pharmvalidate/domain/provenance.py`
- `src/pharmvalidate/domain/warnings.py`
- `tests/unit/domain/test_molecular_lineage.py`
- `tests/unit/domain/test_provenance.py`

## TDD Evidence

### RED

Commands:

```powershell
uv run pytest tests/unit/domain/test_molecular_lineage.py -v
uv run pytest tests/unit/domain/test_provenance.py -v
```

Observed failures:

- `ModuleNotFoundError: No module named 'pharmvalidate.domain'`
- Both new test modules failed during collection because the domain package and contracts did not yet exist.

### GREEN

Commands:

```powershell
uv run pytest tests/unit/domain -v
uv run pytest -v
uv run ruff format src tests
uv run ruff format --check src tests
uv run ruff check src tests
uv run pyright src/pharmvalidate/domain tests/unit/domain
```

Observed results:

- `tests/unit/domain`: `7 passed`
- full test suite: `8 passed`
- `ruff format --check`: `10 files already formatted`
- `ruff check`: `All checks passed!`
- `pyright`: `0 errors, 0 warnings, 0 informations`

## Implementation Notes

- All persisted contracts use immutable Pydantic configuration with `frozen=True` and `extra="forbid"`.
- `EntityId` generates a UUID4 by default and keeps `user_id` separate from internal identity.
- `LineageIndex` validates:
  - parent existence;
  - correct parent record type;
  - cycle absence across UUID references.
- `ConformerRecord` stores only a coordinate locator plus optional energies and metadata; no large coordinate matrix field was introduced.
- `ProvenanceRecord` includes explicit engine/version, algorithm/version, schema version, deterministic parameter normalization, validated SHA-256 input hashes, dependency versions, platform map, optional seed, and UTC-aware timestamp serialization ending in `Z`.
- Warning contracts are typed, immutable records with the minimum warning codes required by the brief.

## Self-Review

- Verified no filesystem, Qt, Matplotlib, or large-array concerns were introduced in these contracts.
- Kept instance contracts free of inventor metadata.
- Chose dictionary sorting normalization for deterministic JSON serialization of provenance payloads.
- Cycle detection runs before parent-type validation so explicit cyclic UUID graphs are surfaced as cycles rather than masked by downstream type mismatch.
- No additional package `__init__.py` files were added beyond the domain package entrypoint required for imports.

## Commit

Planned conventional commit:

```powershell
git add src/pharmvalidate/domain tests/unit/domain .superpowers/sdd/PharmValidate_implementation_plan/task-2-report.md
git commit -m "feat: add molecular lineage and provenance models"
```
