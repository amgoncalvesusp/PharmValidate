# PharmValidate

PharmValidate is a scientific desktop and Python toolkit for pharmacophore validation, molecular preparation, dataset auditing, and reproducible reports. The current development version is not a validated v1.0 release.

## Authors

- Bruna Flôres Negrisoli (FMVZ-USP)
- Isabel Cristina Conceição Periquito (FMVZ-USP)
- Adriano Marques Gonçalves (UNIARA and FMVZ-USP)

## Project metadata

- Inventor: Adriano Marques Gonçalves
- Supported Python line: `>=3.12,<3.13`
- Current package version: `0.3.0`

## Dependency groups

- Core runtime: Pydantic, PyYAML
- `dev`: Ruff, Pyright, pytest, pytest-cov, Hypothesis
- `gui`: PySide6
- `chemistry`: RDKit, NumPy, SciPy, scikit-learn, pandas, Polars, PyArrow, openpyxl
- `reports`: Jinja2, Matplotlib, ReportLab
- `packaging`: build, CycloneDX SBOM tooling

PharmValidate's own code is available under the [MIT License](LICENSE), copyright
2026 Adriano Marques Gonçalves. Third-party dependencies retain their original
licenses and redistribution conditions; PharmValidate's MIT license does not
relicense Qt, scientific libraries, fonts, or other bundled components.
The [redistribution guide](src/pharmvalidate/resources/compliance/REDISTRIBUTION.md)
explains the selected alternatives, Qt library replacement and source obligations.
It is also available in the installed About dialog.

Third-party notices, license inventory and CycloneDX SBOM are generated from the
installed runtime. Unresolved dependency reviews block release; see the
[license policy](docs/architecture/license-policy.md). In the desktop, About shows
the software license and citation; Third-party licenses shows dependency notices.

## Quick start

```bash
uv sync --all-groups
uv run ruff check .
uv run ruff format --check .
uv run pyright
uv run pytest -q
```

Start the desktop with `uv run python -m pharmvalidate.gui`, or inspect the CLI with
`uv run pharmvalidate --help`. In the desktop, create a project, open **Result Import**,
import CrossMiner or mapped CSV/XLSX evidence, and run the explicitly parent-level
validation. Saved runs can be reopened and exported as HTML/PDF, workbook or Methods text.

Molecular Conversion opens SDF/MOL2/PDB and exports SMI/CSV/XLSX. Conformer Generation
accepts these converted records or a strict SMILES file, registers a project-owned
run, and provides progress, cancel/resume, and QC. Supplied charge, isotope and
stereochemistry are retained; the input bridge does not enumerate new molecular states.

Dataset, Active Selection, and Decoy Audit tools import mapped CSV/XLSX inputs,
apply the selected audit/selection policies, and display results without requiring
a ROC run.

`run-recipe` and `batch` execute supported imported-table → validation → optional
report workflows, publishing successful projects only after the requested outputs
exist. Their required adapter/mapping options and executable recipe example are in
the user guide. The seven standalone CLI commands execute when supplied with
`--input` and their required output/configuration options. With no execution
options they retain explicitly labeled `plan_only` behavior. Unsupported
scientific batch sequences are rejected.

For example, from the repository, export the included molecular fixture to a new
SMILES2Docking exchange file (the destination must not already exist):

```bash
uv run pharmvalidate convert --input tests/fixtures/molecules/ethanol_explicit.sdf --output ethanol.smi --json
```

See the [user guide](docs/user-guide/index.md),
[scientific reference](docs/scientific-reference/index.md),
[software citation](CITATION.cff) and [change log](CHANGELOG.md). Planning-only commands
must not be interpreted as completed scientific analyses. Native Windows/Linux release
acceptance and legal review are separate gates, not implied by passing Python tests.
