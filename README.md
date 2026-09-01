# PharmValidate

PharmValidate is a typed Python project for pharmacophore-validation workflows with a strict `src/` layout and a minimal scientific core bootstrap.

## Project metadata

- Author and inventor: Adriano Marques Gonçalves
- Affiliation: UNIARA
- Supported Python line: `>=3.12,<3.13`
- Current package version: `0.1.0`

## Dependency groups

- Core runtime: `pydantic`
- `dev`: Ruff, Pyright, pytest, pytest-cov, Hypothesis
- `gui`: PySide6
- `chemistry`: RDKit, NumPy, SciPy, scikit-learn, pandas, Polars, PyArrow, openpyxl
- `reports`: Jinja2, Matplotlib
- `packaging`: build, CycloneDX SBOM tooling

This bootstrap declares the dependency surface in `pyproject.toml` so later license and SBOM tasks can audit from the manifest. It does not yet ship a project license file, third-party notices bundle, or the Task 35 compliance gate.

## Quick start

```bash
uv sync --all-groups
uv run ruff check .
uv run ruff format --check .
uv run pyright
uv run pytest -q
```
