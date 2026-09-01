# PharmValidate v1.0 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a modular desktop and CLI platform for pharmacophore-validation workflows that can start and stop at any stage, including molecular conversion, SMILES2Docking interoperability, conformer generation, dataset/decoy preparation, pharmacophore-result import, ROC/enrichment statistics, publication-grade figures, reproducible project bundles, and scientific PDF/HTML reports.

**Architecture:** Use a strict Scientific Core / Application / Presentation split. Every scientific engine must be callable independently from both GUI and CLI and exchange typed, versioned data contracts rather than GUI state. External pharmacophore programs such as CSD CrossMiner remain external and are integrated through adapters. Projects persist only open, documented formats and provenance; long-running jobs are checkpointable and resumable.

**Tech Stack:** Python 3.12; PySide6/Qt6; RDKit; NumPy; SciPy; scikit-learn where appropriate; Polars and/or pandas; PyArrow/Parquet; openpyxl; Pydantic v2; Matplotlib; Jinja2; PDF backend selected only after cross-platform/license spike; pytest; Hypothesis; Ruff; Pyright; uv; GitHub Actions; CycloneDX or SPDX tooling for SBOM.

**Spec:** This plan implements the approved seven-section design developed in chat from the methodological workflow of Batista, Gonçalves & Nascimento-Júnior (2022), without reproducing historical spreadsheet behavior or historical results. The source article describes pharmacophore validation using active/decoy sets, ionization-state preparation, up to 500 conformers per molecule, pharmacophore hit searching, and ROC analysis.

## Global Constraints

- The software is modular: any engine may be used independently; the user explicitly chooses where a workflow starts and ends.
- GUI code must never contain scientific calculations; GUI and CLI consume the same core/application interfaces.
- CrossMiner, GOLD, Origin, Marvin, and other proprietary third-party applications must not be bundled; only import/export adapters may be included.
- The application must preserve and expose the licenses of every bundled dependency; release builds must fail for unknown or unapproved dependency licenses.
- Provide Windows x86-64 installer and Linux AppImage; a `.deb` package is preferred for v1.0 if CI remains maintainable.
- Project files must remain portable and open: JSON for configuration/provenance, Parquet for large tables, SDF/MOL2 for molecular ensembles, and standard image/document formats for outputs.
- Project state must use schema versioning and migration; scientific analyses are never silently recalculated when algorithms change between software versions.
- Molecular lineage must be preserved as `Parent molecule -> Microspecies -> Stereoisomer -> Conformer` with stable internal UUIDs plus user-facing IDs.
- Conformers of the same parent molecule are never treated as independent ROC samples.
- Defined stereochemistry and formal charge must be preserved during conformer generation unless the user explicitly selects a transformation step.
- PDB-to-SMILES conversion must never claim chemical certainty when bond-order inference is ambiguous; confidence/warnings are required.
- Default maximum conformers per molecule is 500, but the program must report requested, embedded, unique, minimized, failed, and final counts separately.
- Default conformer generator is RDKit ETKDGv3. Minimization preference is MMFF94s -> MMFF94 -> UFF fallback, with an explicit no-minimization option.
- Energy-window filtering is available but disabled by default for pharmacophore-validation workflows.
- Dataset input must explicitly distinguish valid score, pharmacophore no-hit, and genuine missing/failed computation.
- Score direction (`higher_is_better` / `lower_is_better`) is explicit and never silently inverted.
- If only hit/no-hit data are available, the software may calculate classification metrics but must not represent the result as a multi-threshold ROC ranking analysis.
- Required validation metrics: ROC curve, ROC-AUC with 95% CI, PR curve, average precision/PR-AUC, TP/TN/FP/FN, sensitivity, specificity, precision, NPV, accuracy, balanced accuracy, F1, MCC, Youden J, EF1/2/5/10%, BEDROC, YA, GH, and AAC after the exact definition is frozen and independently validated.
- Required threshold modes: user-defined, Youden J, maximum balanced accuracy, maximum F1. Additional threshold rules require new tests and documentation.
- Required robustness: bootstrap uncertainty; pharmacophore robustness analysis; model-comparison support including paired DeLong where applicable and multiple-testing correction.
- Plot exports must include TIFF 300/600/1200/custom DPI, PNG, SVG, and PDF; plot data must always be exportable.
- Report outputs: reproducible PDF and self-contained HTML. Interpretation must be deterministic/rule-based, evidence-linked, and conservative.
- Provide `Export Methods Text`, `CITATION.cff`, `THIRD_PARTY_LICENSES`, SBOM, SHA256 checksums, and a scientific/methodological changelog section.
- CI must test Windows and Ubuntu and enforce unit, scientific-oracle, integration, project round-trip, license, and package smoke checks.
- No native pharmacophore matcher, docking engine, MD/FEP, online ChEMBL/ZINC downloader, cloud service, authentication system, PyMOL plugin, or LLM-dependent interpretation in v1.0.
- Use TDD for every scientific behavior. Every metric implementation must have a formula/reference record, independent oracle fixture, and numerical tolerance.
- Commit after each independently reviewable task.

---

## Planned Repository Structure

```text
pharmvalidate/
├── pyproject.toml
├── uv.lock
├── README.md
├── CHANGELOG.md
├── CITATION.cff
├── LICENSE
├── THIRD_PARTY_LICENSES.txt          # generated in release workflow
├── docs/
│   ├── user-guide/
│   ├── scientific-reference/
│   ├── architecture/
│   └── superpowers/
│       ├── specs/
│       └── plans/
├── src/pharmvalidate/
│   ├── __init__.py
│   ├── version.py
│   ├── domain/
│   │   ├── ids.py
│   │   ├── molecules.py
│   │   ├── datasets.py
│   │   ├── pharmacophore.py
│   │   ├── validation.py
│   │   ├── plots.py
│   │   ├── provenance.py
│   │   └── warnings.py
│   ├── chemistry/
│   │   ├── io.py
│   │   ├── conversion.py
│   │   ├── descriptors.py
│   │   ├── stereochemistry.py
│   │   ├── conformers.py
│   │   ├── coverage.py
│   │   └── lineage.py
│   ├── datasets/
│   │   ├── importers.py
│   │   ├── mapping.py
│   │   ├── active_selection.py
│   │   ├── decoys.py
│   │   ├── audit.py
│   │   └── overlap.py
│   ├── adapters/
│   │   ├── base.py
│   │   ├── generic_csv.py
│   │   ├── generic_xlsx.py
│   │   ├── crossminer.py
│   │   └── smiles2docking.py
│   ├── validation/
│   │   ├── roc.py
│   │   ├── pr.py
│   │   ├── classification.py
│   │   ├── thresholds.py
│   │   ├── enrichment.py
│   │   ├── bedroc.py
│   │   ├── pharmacophore_metrics.py
│   │   ├── delong.py
│   │   ├── bootstrap.py
│   │   ├── robustness.py
│   │   └── comparison.py
│   ├── projects/
│   │   ├── schema.py
│   │   ├── store.py
│   │   ├── migrations.py
│   │   ├── bundles.py
│   │   ├── checkpoints.py
│   │   ├── recipes.py
│   │   └── audit_log.py
│   ├── jobs/
│   │   ├── models.py
│   │   ├── manager.py
│   │   ├── cancellation.py
│   │   └── workers.py
│   ├── plotting/
│   │   ├── specs.py
│   │   ├── roc_plot.py
│   │   ├── pr_plot.py
│   │   ├── enrichment_plot.py
│   │   ├── distributions.py
│   │   └── export.py
│   ├── reports/
│   │   ├── models.py
│   │   ├── interpretation.py
│   │   ├── methods_text.py
│   │   ├── html.py
│   │   ├── pdf.py
│   │   └── templates/
│   ├── application/
│   │   ├── workflows.py
│   │   ├── services.py
│   │   └── commands.py
│   ├── cli/
│   │   └── main.py
│   └── gui/
│       ├── app.py
│       ├── main_window.py
│       ├── workspace.py
│       ├── workflow_builder.py
│       ├── help_panels.py
│       ├── spreadsheet_mapper.py
│       ├── plot_editor.py
│       └── modules/
├── tests/
│   ├── unit/
│   ├── scientific/
│   ├── integration/
│   ├── gui/
│   ├── packaging/
│   └── fixtures/
├── scripts/
│   ├── generate_third_party_licenses.py
│   ├── generate_sbom.py
│   └── verify_release.py
└── .github/workflows/
    ├── ci.yml
    ├── license-audit.yml
    └── release.yml
```

The implementer may alter filenames only if an architectural review documents why the replacement improves a responsibility boundary. Do not collapse unrelated modules into giant files.

---

### Task 1: Bootstrap the typed Python project and quality gates

**Files:**
- Create: `pyproject.toml`
- Create: `src/pharmvalidate/__init__.py`
- Create: `src/pharmvalidate/version.py`
- Create: `tests/unit/test_package_import.py`
- Create: `.github/workflows/ci.yml`
- Create: `README.md`

**Interfaces:**
- Produces: importable package `pharmvalidate`; `pharmvalidate.__version__: str`
- Produces: CI commands that all later tasks inherit.

- [ ] **Step 1: Write the failing import/version test**

```python
# tests/unit/test_package_import.py
import pharmvalidate


def test_package_exposes_semantic_version() -> None:
    parts = pharmvalidate.__version__.split(".")
    assert len(parts) == 3
    assert all(part.isdigit() for part in parts)
```

- [ ] **Step 2: Run the isolated test and verify failure**

Run:

```bash
uv run pytest tests/unit/test_package_import.py -v
```

Expected: FAIL because the package/version does not exist.

- [ ] **Step 3: Create the minimal package implementation**

```python
# src/pharmvalidate/version.py
__version__ = "0.1.0"
```

```python
# src/pharmvalidate/__init__.py
from .version import __version__

__all__ = ["__version__"]
```

Configure `pyproject.toml` with Python `>=3.12,<3.13` for the first supported release line and dependency groups for `dev`, `gui`, `chemistry`, `reports`, and `packaging`. Include Ruff, Pyright, pytest, pytest-cov, and Hypothesis in `dev`.

- [ ] **Step 4: Add base quality commands and CI**

CI must run:

```bash
uv sync --all-groups
uv run ruff check .
uv run ruff format --check .
uv run pyright
uv run pytest -q
```

Configure a matrix for `ubuntu-latest` and `windows-latest` on Python 3.12.

- [ ] **Step 5: Verify locally**

Run all four commands above. Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add pyproject.toml uv.lock src tests .github README.md
git commit -m "build: bootstrap pharmvalidate project"
```

---

### Task 2: Define domain identifiers, molecular lineage, warning types, and provenance contracts

**Files:**
- Create: `src/pharmvalidate/domain/ids.py`
- Create: `src/pharmvalidate/domain/molecules.py`
- Create: `src/pharmvalidate/domain/provenance.py`
- Create: `src/pharmvalidate/domain/warnings.py`
- Test: `tests/unit/domain/test_molecular_lineage.py`
- Test: `tests/unit/domain/test_provenance.py`

**Interfaces:**
- Produces: `EntityId`, `MoleculeRecord`, `MicrospeciesRecord`, `StereoisomerRecord`, `ConformerRecord`.
- Produces: `ScientificWarning`, `WarningCode`, `ProvenanceRecord`.
- Later chemistry, adapters, projects, and reports depend on these names.

- [ ] **Step 1: Write failing lineage tests**

```python
from pharmvalidate.domain.molecules import (
    ConformerRecord,
    MicrospeciesRecord,
    MoleculeRecord,
    StereoisomerRecord,
)


def test_conformer_retains_full_parent_lineage() -> None:
    mol = MoleculeRecord(user_id="CHEMBL1", canonical_smiles="CCN")
    ms = MicrospeciesRecord(parent_uuid=mol.uuid, user_id="CHEMBL1__ms01", formal_charge=1)
    st = StereoisomerRecord(parent_uuid=ms.uuid, user_id="CHEMBL1__ms01__st01")
    conf = ConformerRecord(parent_uuid=st.uuid, user_id="CHEMBL1__ms01__st01__conf0001")
    assert conf.parent_uuid == st.uuid
    assert ms.parent_uuid == mol.uuid
```

- [ ] **Step 2: Run and verify failure**

```bash
uv run pytest tests/unit/domain/test_molecular_lineage.py -v
```

Expected: FAIL on missing modules/classes.

- [ ] **Step 3: Implement Pydantic models with immutable UUID identity**

Requirements:
- UUID4 generated by default.
- User-facing ID is separate and may be duplicated temporarily during import, but dataset audit will flag duplicates.
- `formal_charge` is integer.
- Molecule stores original, canonical, and isomeric SMILES when known.
- Conformer stores optional energy, delta energy, generator metadata, and coordinates-file locator; never store large coordinate arrays in the project JSON model.

- [ ] **Step 4: Add warning codes**

At minimum:

```python
class WarningCode(str, Enum):
    LOW_ACTIVE_COUNT = "LOW_ACTIVE_COUNT"
    DECOY_PROPERTY_IMBALANCE = "DECOY_PROPERTY_IMBALANCE"
    OVERLAPPING_DEVELOPMENT_SET = "OVERLAPPING_DEVELOPMENT_SET"
    MISSING_SCORE = "MISSING_SCORE"
    NO_PHARMACOPHORE_HIT = "NO_PHARMACOPHORE_HIT"
    AMBIGUOUS_BOND_ORDER = "AMBIGUOUS_BOND_ORDER"
    DUPLICATE_ID = "DUPLICATE_ID"
    CLASS_CONFLICT = "CLASS_CONFLICT"
    SCORE_DIRECTION_SUSPECT = "SCORE_DIRECTION_SUSPECT"
```

- [ ] **Step 5: Implement provenance contract**

`ProvenanceRecord` must include:
- engine name/version;
- algorithm;
- normalized parameters dictionary;
- input SHA-256 hashes;
- random seed if applicable;
- dependency versions;
- platform;
- UTC timestamp.

- [ ] **Step 6: Run tests and type checker**

```bash
uv run pytest tests/unit/domain -v
uv run pyright src/pharmvalidate/domain
```

Expected: PASS.

- [ ] **Step 7: Commit**

```bash
git add src/pharmvalidate/domain tests/unit/domain
git commit -m "feat: add molecular lineage and provenance models"
```

---

### Task 3: Implement chemistry input parsing and conversion confidence model

**Files:**
- Create: `src/pharmvalidate/chemistry/io.py`
- Create: `src/pharmvalidate/chemistry/conversion.py`
- Create: `src/pharmvalidate/chemistry/stereochemistry.py`
- Test: `tests/unit/chemistry/test_conversion.py`
- Fixtures: `tests/fixtures/molecules/`

**Interfaces:**
- Produces: `parse_molecules(path: Path) -> list[MoleculeRecord]`
- Produces: `convert_to_smiles(record, source_format) -> ConversionResult`
- `ConversionResult` contains `canonical_smiles`, `isomeric_smiles`, `confidence: high|warning|ambiguous`, and warning records.

- [ ] **Step 1: Add fixtures**

Create small chemically explicit fixtures:
- valid SDF with bond orders;
- valid MOL2;
- charged molecule;
- one defined stereocenter;
- PDB ligand with CONECT/bond information sufficient for a high-confidence case;
- ambiguous PDB requiring inferred bond orders.

- [ ] **Step 2: Write failing tests for confidence behavior**

```python
def test_sdf_to_smiles_is_high_confidence(valid_sdf_path):
    result = convert_file_to_smiles(valid_sdf_path)[0]
    assert result.confidence == "high"
    assert not any(w.code == WarningCode.AMBIGUOUS_BOND_ORDER for w in result.warnings)


def test_ambiguous_pdb_never_reports_high_confidence(ambiguous_pdb_path):
    result = convert_file_to_smiles(ambiguous_pdb_path)[0]
    assert result.confidence in {"warning", "ambiguous"}
```

- [ ] **Step 3: Implement SDF/MOL/MOL2 parsing with RDKit**

Preserve:
- atom count;
- formal charge;
- chirality tags;
- source ID/property fields.

Fail a record, not the entire batch, when one molecule is unparsable. Return structured per-record errors.

- [ ] **Step 4: Implement conservative PDB conversion**

Use RDKit sanitization and explicit confidence classification. Do not guess a high-confidence result solely because RDKit returns a molecule. If bond-order/aromaticity inference is required, add `AMBIGUOUS_BOND_ORDER` warning and confidence `warning` or `ambiguous`.

- [ ] **Step 5: Add chemistry-preservation tests**

Assert for lossless formats:
- atom count unchanged;
- total formal charge unchanged;
- defined stereocenter retained after SDF -> SMILES -> RDKit molecule round-trip.

- [ ] **Step 6: Run tests**

```bash
uv run pytest tests/unit/chemistry/test_conversion.py -v
```

Expected: PASS.

- [ ] **Step 7: Commit**

```bash
git add src/pharmvalidate/chemistry tests/unit/chemistry tests/fixtures/molecules
git commit -m "feat: add conservative molecular conversion"
```

---

### Task 4: Add SMILES/CSV/XLSX exports and SMILES2Docking bridge

**Files:**
- Create: `src/pharmvalidate/adapters/smiles2docking.py`
- Create: `src/pharmvalidate/chemistry/lineage.py`
- Test: `tests/unit/adapters/test_smiles2docking.py`

**Interfaces:**
- Produces: `export_smiles2docking_input(records, output_path, format)`
- Produces: `import_smiles2docking_results(path) -> list[MicrospeciesRecord]`
- Consumes molecular lineage models from Task 2.

- [ ] **Step 1: Write failing export test**

```python
def test_smiles2docking_csv_contains_id_and_smiles(tmp_path, molecule_records):
    output = tmp_path / "input.csv"
    export_smiles2docking_input(molecule_records, output, "csv")
    rows = list(csv.DictReader(output.open()))
    assert list(rows[0])[:2] == ["Molecule_ID", "SMILES"]
```

- [ ] **Step 2: Implement `.smi`, `.csv`, `.xlsx` exports**

XLSX must include a `README` sheet explaining mandatory columns and a `Molecules` sheet containing at least `Molecule_ID`, `SMILES`, `Canonical_SMILES`, `Isomeric_SMILES`, `Formal_Charge`.

- [ ] **Step 3: Write failing microspecies import test**

A fixture must contain one parent with two microspecies and distinct charges. Assert both import with the same parent UUID and separate microspecies UUIDs.

- [ ] **Step 4: Implement result import with configurable column mapping**

Do not hardcode one specific version of SMILES2Docking output. Define a mapping model that can be prefilled for known outputs and overridden by the Spreadsheet Mapper later.

- [ ] **Step 5: Verify charge and parent identity preservation**

Run:

```bash
uv run pytest tests/unit/adapters/test_smiles2docking.py -v
```

- [ ] **Step 6: Commit**

```bash
git add src/pharmvalidate/adapters/smiles2docking.py src/pharmvalidate/chemistry/lineage.py tests/unit/adapters
git commit -m "feat: add smiles2docking interoperability"
```

---

### Task 5: Implement deterministic conformer generation core

**Files:**
- Create: `src/pharmvalidate/chemistry/conformers.py`
- Test: `tests/unit/chemistry/test_conformers.py`
- Scientific test: `tests/scientific/test_conformer_integrity.py`

**Interfaces:**
- Produces: `ConformerGenerationConfig`
- Produces: `ConformerGenerationResult`
- Produces: `generate_conformers(molecule, config) -> ConformerGenerationResult`

- [ ] **Step 1: Write failing deterministic-generation test**

Use a small flexible molecule and fixed seed. Assert two executions produce the same conformer count and matching coordinate hashes within a documented tolerance/order-normalization rule.

- [ ] **Step 2: Implement `ConformerGenerationConfig`**

Required fields:
- `max_conformers: int = 500`
- `master_seed: int`
- `prune_rms_threshold: float | None`
- `minimization: Literal["auto", "mmff94s", "mmff94", "uff", "none"] = "auto"`
- `energy_window_kcal: float | None = None`
- `num_threads: int = 1` at single-molecule engine boundary.

- [ ] **Step 3: Implement ETKDGv3 embedding**

Report separately:
- requested;
- embedded;
- unique after pruning;
- minimized;
- minimization failures;
- final retained.

Never duplicate conformers to reach requested count.

- [ ] **Step 4: Implement force-field fallback**

For `auto`:
1. MMFF94s when parameters available;
2. MMFF94;
3. UFF;
4. preserve embedded conformer with warning only if all minimizers fail and policy allows retention.

- [ ] **Step 5: Verify chemical integrity**

Tests must compare each conformer's:
- atom count;
- bond graph;
- formal charge;
- assigned stereochemistry
against input.

- [ ] **Step 6: Verify energy filtering is off by default**

Test that a high-energy conformer is not dropped unless `energy_window_kcal` is explicitly set.

- [ ] **Step 7: Run focused tests**

```bash
uv run pytest tests/unit/chemistry/test_conformers.py tests/scientific/test_conformer_integrity.py -v
```

- [ ] **Step 8: Commit**

```bash
git add src/pharmvalidate/chemistry/conformers.py tests/unit/chemistry tests/scientific
git commit -m "feat: add deterministic conformer engine"
```

---

### Task 6: Add ensemble writer, manifest, CrossMiner-ready export, and resumable batch conformer jobs

**Files:**
- Create: `src/pharmvalidate/jobs/models.py`
- Create: `src/pharmvalidate/jobs/cancellation.py`
- Create: `src/pharmvalidate/jobs/workers.py`
- Create: `src/pharmvalidate/projects/checkpoints.py`
- Modify: `src/pharmvalidate/chemistry/conformers.py`
- Test: `tests/integration/test_conformer_batch_resume.py`

**Interfaces:**
- Produces: `run_conformer_batch(records, config, output_dir, checkpoint, cancellation_token)`.
- Output: multi-record SDF, optional MOL2 export, Parquet/XLSX manifest, checkpoint JSON.

- [ ] **Step 1: Write failing interrupted-run test**

Use five molecules; inject cancellation after two complete parent molecules. Assert:
- first two results exist;
- checkpoint records exactly those two parent UUIDs;
- output ensemble remains readable.

- [ ] **Step 2: Implement incremental ensemble writer**

Write one complete parent molecule batch at a time. Flush and fsync before checkpoint advancement. Manifest row must include parent, microspecies, stereoisomer, conformer ID, energy, delta energy, minimizer, seed, and ensemble record index.

- [ ] **Step 3: Implement checkpoint hash guard**

Store SHA-256 hashes of source files/config. Resume must fail with a typed error if input hash or scientific config changed.

- [ ] **Step 4: Implement deterministic per-parent seed derivation**

Derive seed from `(master_seed, parent UUID)` rather than worker order so multiprocessing does not alter results.

- [ ] **Step 5: Implement CrossMiner-ready export adapter**

Ensure every conformer has a unique deterministic user-facing code such as `PARENT__msNN__stNN__confNNNN`. This replaces prefix-dependent enumeration scripts.

- [ ] **Step 6: Test cancellation/resume**

Resume the interrupted fixture and assert:
- exactly five parents completed;
- no duplicate conformer IDs;
- previously completed records were not recomputed or appended twice.

- [ ] **Step 7: Commit**

```bash
git add src/pharmvalidate/jobs src/pharmvalidate/projects/checkpoints.py src/pharmvalidate/chemistry/conformers.py tests/integration
git commit -m "feat: add resumable conformer batch jobs"
```

---

### Task 7: Implement conformer coverage analysis

**Files:**
- Create: `src/pharmvalidate/chemistry/coverage.py`
- Test: `tests/scientific/test_conformer_coverage.py`

**Interfaces:**
- Produces: `analyze_conformer_coverage(mol, conformer_ids, thresholds) -> ConformerCoverageResult`
- Result includes pairwise/aligned RMSD clustering summary and coverage-growth series.

- [ ] **Step 1: Write synthetic clustering test**

Construct conformers with two known geometry groups and assert cluster count = 2 at selected RMSD threshold.

- [ ] **Step 2: Implement heavy-atom RMSD matrix computation**

Document atom-mapping policy and symmetry handling. Do not include hydrogens by default.

- [ ] **Step 3: Implement clustering and coverage growth**

Output:
- total conformers;
- unique conformers;
- number of clusters;
- cluster sizes;
- largest-cluster fraction;
- cumulative number of discovered clusters after N conformers.

- [ ] **Step 4: Add scaling guard**

For very large ensembles, avoid unbounded O(N²) memory. Implement a documented sampling/streaming strategy above a configurable threshold and mark the result as approximate.

- [ ] **Step 5: Run scientific tests and commit**

```bash
uv run pytest tests/scientific/test_conformer_coverage.py -v
git add src/pharmvalidate/chemistry/coverage.py tests/scientific/test_conformer_coverage.py
git commit -m "feat: add conformer coverage analysis"
```

---

### Task 8: Implement dataset schema, spreadsheet mapping, and data-quality audit core

**Files:**
- Create: `src/pharmvalidate/domain/datasets.py`
- Create: `src/pharmvalidate/datasets/importers.py`
- Create: `src/pharmvalidate/datasets/mapping.py`
- Create: `src/pharmvalidate/datasets/audit.py`
- Test: `tests/unit/datasets/test_import_and_audit.py`

**Interfaces:**
- Produces: `DatasetRecord`, `DatasetRow`, `ColumnMapping`, `DatasetAuditResult`.
- Canonical class values: `active`, `decoy`.
- Canonical result states later: `valid_score`, `no_hit`, `missing_failed`.

- [ ] **Step 1: Write failing flexible-column-mapping test**

Fixture columns: `Compound`, `Known active`, `Fit value`. Map to `Molecule_ID`, `Class`, `Score`. Assert normalization without modifying the source file.

- [ ] **Step 2: Implement CSV/XLSX import preview**

Return:
- row count;
- column names/types;
- sample rows;
- missing counts;
- duplicate candidate IDs;
- unique class values.

- [ ] **Step 3: Implement class normalization**

Accept configurable aliases such as `Active`, `ACT`, `1`, `TRUE`; require user-confirmed mapping when ambiguous.

- [ ] **Step 4: Implement audit rules**

Detect:
- duplicate IDs;
- same canonical structure under multiple IDs when structures exist;
- active/decoy class conflict for same structure;
- missing experimental class;
- missing score;
- unexpected active:decoy ratio only as warning, not failure.

- [ ] **Step 5: Add template generators**

Generate documented XLSX templates for:
- ROC input;
- activity dataset;
- actives/decoys;
- pharmacophore results.

Each workbook includes `README` and example rows.

- [ ] **Step 6: Run tests and commit**

```bash
uv run pytest tests/unit/datasets -v
git add src/pharmvalidate/domain/datasets.py src/pharmvalidate/datasets tests/unit/datasets
git commit -m "feat: add dataset import mapping and audit"
```

---

### Task 9: Implement molecular descriptors and active-selection engine

**Files:**
- Create: `src/pharmvalidate/chemistry/descriptors.py`
- Create: `src/pharmvalidate/datasets/active_selection.py`
- Test: `tests/scientific/test_active_selection.py`

**Interfaces:**
- Produces descriptor columns: HBA, HBD, heavy atoms, heteroatoms, MW, cLogP, TPSA, rotatable bonds, formal charge.
- Produces: `select_actives(dataset, config) -> ActiveSelectionResult` including exclusion reason per molecule.

- [ ] **Step 1: Write descriptor-oracle tests**

For a small fixture set, independently calculate/check RDKit descriptors and freeze expected values/tolerances.

- [ ] **Step 2: Implement descriptor calculation**

Store algorithm/version provenance. Never call a derived quantity `NP` without a documented definition.

- [ ] **Step 3: Write failing active-selection trace test**

Use a dataset where molecules are removed by different rules. Assert every row ends with `Included` or a machine-readable exclusion reason.

- [ ] **Step 4: Implement configurable selection pipeline**

Support:
- potency fraction/cutoff;
- Euclidean descriptor diversity;
- configurable descriptor subset;
- optional standard scaling;
- unique experimental-activity filtering;
- deterministic tie handling.

Do not reproduce historical spreadsheet formulas automatically.

- [ ] **Step 5: Add activity-unit conversion utility**

Support conversion of Ki/IC50/EC50 to negative-log scale only when units are known. Never merge Ki, IC50, and EC50 silently. Emit warning for mixed assay types.

- [ ] **Step 6: Run tests and commit**

```bash
uv run pytest tests/scientific/test_active_selection.py -v
git add src/pharmvalidate/chemistry/descriptors.py src/pharmvalidate/datasets/active_selection.py tests/scientific
git commit -m "feat: add descriptor-based active selection"
```

---

### Task 10: Implement Decoy Builder & Auditor and development-set overlap audit

**Files:**
- Create: `src/pharmvalidate/datasets/decoys.py`
- Create: `src/pharmvalidate/datasets/overlap.py`
- Test: `tests/scientific/test_decoy_audit.py`
- Test: `tests/scientific/test_development_overlap.py`

**Interfaces:**
- Produces: `audit_decoys(actives, decoys, config) -> DecoyAuditResult`
- Produces: `select_decoys(actives, candidate_pool, config) -> DecoySelectionResult`
- Produces: `detect_development_overlap(development, validation) -> OverlapResult`

- [ ] **Step 1: Write a biased-decoy test**

Create active and decoy fixtures with intentionally separated MW/logP distributions. Assert `DECOY_PROPERTY_IMBALANCE` warning and distribution statistics are present.

- [ ] **Step 2: Implement property-distribution audit**

For MW, cLogP, TPSA, HBA, HBD, rotatable bonds, formal charge, heavy atoms, return descriptive statistics and an effect-size/distribution-comparison measure with documented interpretation. Avoid making a single p-value the quality criterion.

- [ ] **Step 3: Implement candidate-library decoy selection**

Configurable constraints must include at least:
- donor/acceptor tolerance;
- MW tolerance;
- rotatable-bond tolerance;
- cLogP tolerance;
- maximum similarity constraints;
- number of decoys per active.

The user supplies the candidate library; no online retrieval in v1.0.

- [ ] **Step 4: Prevent leakage/conflicts**

Exclude exact structure matches with actives and detect unusually high similarity. Record the source active for each selected decoy when decoys are matched per active.

- [ ] **Step 5: Implement development/validation overlap**

Report exact-ID overlap and structure overlap separately. Add `OVERLAPPING_DEVELOPMENT_SET` warning; never label a set independent when overlap exists.

- [ ] **Step 6: Run tests and commit**

```bash
uv run pytest tests/scientific/test_decoy_audit.py tests/scientific/test_development_overlap.py -v
git add src/pharmvalidate/datasets/decoys.py src/pharmvalidate/datasets/overlap.py tests/scientific
git commit -m "feat: add decoy builder and validation-set audit"
```

---

### Task 11: Define pharmacophore result adapter protocol and generic adapters

**Files:**
- Create: `src/pharmvalidate/domain/pharmacophore.py`
- Create: `src/pharmvalidate/adapters/base.py`
- Create: `src/pharmvalidate/adapters/generic_csv.py`
- Create: `src/pharmvalidate/adapters/generic_xlsx.py`
- Test: `tests/unit/adapters/test_generic_pharmacophore_results.py`

**Interfaces:**
- Produces: `ScoreDirection = higher_is_better|lower_is_better`
- Produces: `PharmacophoreObservation` with parent/microspecies/stereo/conformer IDs, `score`, `hit_status`, `result_state`, and source provenance.
- Produces: `PharmacophoreResultAdapter` protocol.

- [ ] **Step 1: Write adapter contract tests**

Every adapter must return the same canonical observation model regardless of source column names.

- [ ] **Step 2: Implement explicit result-state model**

Use exactly:
- `valid_score`
- `no_hit`
- `missing_failed`

A blank score plus an explicit no-hit marker maps to `no_hit`; a blank score with no evidence of a completed search maps to `missing_failed`.

- [ ] **Step 3: Implement generic CSV/XLSX adapters using ColumnMapping**

Require or infer with confirmation:
- molecule ID;
- class if present;
- score;
- hit/no-hit;
- conformer ID;
- score direction.

- [ ] **Step 4: Add directionality-sanity metadata**

Adapters never invert scores. They only attach explicit direction.

- [ ] **Step 5: Run tests and commit**

```bash
uv run pytest tests/unit/adapters/test_generic_pharmacophore_results.py -v
git add src/pharmvalidate/domain/pharmacophore.py src/pharmvalidate/adapters tests/unit/adapters
git commit -m "feat: add pharmacophore result adapter protocol"
```

---

### Task 12: Implement CrossMiner adapter and molecule-level conformer collapsing

**Files:**
- Create: `src/pharmvalidate/adapters/crossminer.py`
- Create: `src/pharmvalidate/validation/collapse.py`
- Test: `tests/integration/test_crossminer_import.py`
- Scientific test: `tests/scientific/test_conformer_collapsing.py`

**Interfaces:**
- Produces: `CrossMinerAdapter.read(...)` canonical observations.
- Produces: `collapse_to_parent(observations, aggregation_policy) -> list[ParentPharmacophoreResult]`.

- [ ] **Step 1: Add a small exported CrossMiner fixture**

Store only a minimal, redistributable test fixture generated by the project; do not bundle proprietary CrossMiner binaries/content.

- [ ] **Step 2: Implement CrossMiner parser**

Map its reported fit/RMSD fields explicitly and document whether lower/higher is better for each recognized field. Unknown columns require user mapping.

- [ ] **Step 3: Write pseudoreplication failure test**

One active parent with 500 conformers must remain one positive ROC sample. Assert collapsed output length equals unique parent count, not conformer count.

- [ ] **Step 4: Implement collapse policies**

At minimum:
- best score per parent according to direction;
- optional per-microspecies analysis without collapsing across microspecies;
- parent-level result retaining `best_conformer_id`, `best_microspecies_id`, and `best_stereoisomer_id`.

- [ ] **Step 5: Define no-hit collapse behavior**

If every conformer is a completed `no_hit`, parent is `no_hit`. If at least one valid score exists, choose best valid score. If no valid score exists and at least one `missing_failed` exists with no proof that the parent was fully evaluated, parent is `missing_failed` rather than `no_hit`.

- [ ] **Step 6: Run tests and commit**

```bash
uv run pytest tests/integration/test_crossminer_import.py tests/scientific/test_conformer_collapsing.py -v
git add src/pharmvalidate/adapters/crossminer.py src/pharmvalidate/validation/collapse.py tests
git commit -m "feat: add crossminer import and parent-level collapsing"
```

---

### Task 13: Freeze metric definitions and scientific reference registry

**Files:**
- Create: `docs/scientific-reference/metrics.md`
- Create: `src/pharmvalidate/validation/reference_registry.py`
- Create: `tests/scientific/reference_values/metrics_reference.json`
- Test: `tests/scientific/test_reference_registry.py`

**Interfaces:**
- Produces immutable identifiers for every metric and its formula/reference metadata.

- [ ] **Step 1: Create the metric registry schema**

Each metric entry must include:
- canonical name;
- mathematical formula;
- symbol definitions;
- valid input type (continuous ranking or binary classification);
- reference citation/DOI or authoritative implementation;
- edge-case behavior;
- numerical oracle source;
- tolerance.

- [ ] **Step 2: Freeze definitions before implementation**

Explicitly freeze YA, GH, AAC, BEDROC, EF, AP/PR-AUC nomenclature. AAC must not be implemented until its exact intended definition is documented unambiguously. If literature uses conflicting names, choose one definition and state it in UI/report output.

- [ ] **Step 3: Add independent oracle reference values**

Generate/freeze small datasets and expected metric values from independent tools/manual calculation, documenting the oracle and version.

- [ ] **Step 4: Add registry-completeness test**

Test that every required metric from Global Constraints has a registry entry and oracle fixture.

- [ ] **Step 5: Commit**

```bash
git add docs/scientific-reference/metrics.md src/pharmvalidate/validation/reference_registry.py tests/scientific/reference_values tests/scientific/test_reference_registry.py
git commit -m "docs: freeze validation metric definitions"
```

---

### Task 14: Implement ROC, classification metrics, thresholds, and score-direction diagnostics

**Files:**
- Create: `src/pharmvalidate/domain/validation.py`
- Create: `src/pharmvalidate/validation/roc.py`
- Create: `src/pharmvalidate/validation/classification.py`
- Create: `src/pharmvalidate/validation/thresholds.py`
- Test: `tests/scientific/test_roc_metrics.py`
- Test: `tests/scientific/test_thresholds.py`

**Interfaces:**
- Produces: `ValidationInput`, `RocResult`, `ThresholdResult`, `ConfusionMetrics`.
- `run_roc_analysis(input) -> RocResult` only accepts rankable continuous scores.

- [ ] **Step 1: Write property tests**

Using Hypothesis or deterministic fixtures:
- perfect separation -> AUC 1.0;
- complete reverse -> AUC 0.0;
- positive monotonic score transform -> identical AUC;
- input row permutation -> identical result;
- roughly random rankings over many seeds -> mean AUC near 0.5.

- [ ] **Step 2: Implement ROC points and trapezoidal AUC**

Cross-check against `sklearn.metrics.roc_curve` and `roc_auc_score` in tests. Export every threshold with TP/FP/TN/FN, TPR, FPR, specificity, precision.

- [ ] **Step 3: Implement score-direction diagnostic**

Compute requested-direction AUC and opposite-direction diagnostic AUC. If requested AUC is very low and opposite AUC is high, emit `SCORE_DIRECTION_SUSPECT`; never alter the result automatically.

- [ ] **Step 4: Implement binary classification metrics**

Return sensitivity, specificity, precision, NPV, accuracy, balanced accuracy, F1, MCC, FPR, FNR.

- [ ] **Step 5: Implement threshold selectors**

Exact modes:
- `user_defined`
- `youden_j`
- `max_balanced_accuracy`
- `max_f1`

Document deterministic tie-breaking.

- [ ] **Step 6: Block fake ROC from binary-only input**

Test that hit/no-hit only input raises a typed `InsufficientRankingDataError` for ROC, while classification metrics remain available.

- [ ] **Step 7: Run tests and commit**

```bash
uv run pytest tests/scientific/test_roc_metrics.py tests/scientific/test_thresholds.py -v
git add src/pharmvalidate/domain/validation.py src/pharmvalidate/validation tests/scientific
git commit -m "feat: add ROC and threshold validation core"
```

---

### Task 15: Implement PR analysis, enrichment, BEDROC, YA, GH, and AAC

**Files:**
- Create: `src/pharmvalidate/validation/pr.py`
- Create: `src/pharmvalidate/validation/enrichment.py`
- Create: `src/pharmvalidate/validation/bedroc.py`
- Create: `src/pharmvalidate/validation/pharmacophore_metrics.py`
- Test: `tests/scientific/test_pr_metrics.py`
- Test: `tests/scientific/test_enrichment_metrics.py`

**Interfaces:**
- Produces `PrResult`, `EnrichmentResult`, `PharmacophoreMetricResult`.

- [ ] **Step 1: Implement PR curve and Average Precision against sklearn oracle**

Tests must distinguish trapezoidal PR-AUC from Average Precision; UI/report terminology must state which is shown.

- [ ] **Step 2: Implement EF at configurable fractions**

Defaults: 1%, 2%, 5%, 10%. Define behavior when the fraction contains fewer than one molecule by a deterministic minimum-count policy documented in metric registry.

- [ ] **Step 3: Implement BEDROC from frozen definition**

Test perfect, reverse, random, and literature/reference fixtures. `alpha` is configurable and included in result/provenance.

- [ ] **Step 4: Implement YA, GH, and AAC exactly from Task 13 registry**

Do not use alternate formulas. Add the formula identifier/version to each result.

- [ ] **Step 5: Add no-hit/tie tests**

Multiple no-hits sharing worst rank must be handled with the registry-defined tie policy and not dropped.

- [ ] **Step 6: Run scientific tests and commit**

```bash
uv run pytest tests/scientific/test_pr_metrics.py tests/scientific/test_enrichment_metrics.py -v
git add src/pharmvalidate/validation tests/scientific
git commit -m "feat: add precision recall and enrichment metrics"
```

---

### Task 16: Implement DeLong CI/tests, bootstrap uncertainty, robustness, and model comparison

**Files:**
- Create: `src/pharmvalidate/validation/delong.py`
- Create: `src/pharmvalidate/validation/bootstrap.py`
- Create: `src/pharmvalidate/validation/robustness.py`
- Create: `src/pharmvalidate/validation/comparison.py`
- Test: `tests/scientific/test_delong.py`
- Test: `tests/scientific/test_bootstrap_robustness.py`
- Test: `tests/scientific/test_model_comparison.py`

**Interfaces:**
- Produces: `auc_confidence_interval`, `paired_delong_test`, `bootstrap_metrics`, `run_robustness_analysis`, `compare_models`.

- [ ] **Step 1: Add DeLong oracle fixture**

Use independently computed paired ROC values and freeze expected covariance, CI, and p-value within explicit tolerance.

- [ ] **Step 2: Implement DeLong AUC CI and paired comparison**

Guard unsupported cases (e.g. insufficient classes) with typed errors.

- [ ] **Step 3: Implement deterministic stratified bootstrap**

Default 2000 replicates, configurable confidence level and seed. Resample actives and decoys within class. Return distributions/percentile CIs for selected metrics.

- [ ] **Step 4: Implement robustness summary**

At minimum return distributions for ROC-AUC, EF1%, EF5%, BEDROC, PR metric. Include median, CI, and replicate failure count.

- [ ] **Step 5: Implement multi-model comparison**

Same molecules across models -> paired comparison. Produce comparative table and support corrections:
- Holm;
- Benjamini-Hochberg.

- [ ] **Step 6: Add input-alignment test**

Comparison must fail if model rows cannot be aligned unambiguously by parent molecule ID.

- [ ] **Step 7: Run tests and commit**

```bash
uv run pytest tests/scientific/test_delong.py tests/scientific/test_bootstrap_robustness.py tests/scientific/test_model_comparison.py -v
git add src/pharmvalidate/validation tests/scientific
git commit -m "feat: add uncertainty robustness and model comparison"
```

---

### Task 17: Implement project schema, atomic persistence, migrations, and audit log

**Files:**
- Create: `src/pharmvalidate/projects/schema.py`
- Create: `src/pharmvalidate/projects/store.py`
- Create: `src/pharmvalidate/projects/migrations.py`
- Create: `src/pharmvalidate/projects/audit_log.py`
- Test: `tests/integration/test_project_roundtrip.py`
- Test: `tests/integration/test_atomic_project_save.py`

**Interfaces:**
- Produces: `ProjectManifest`, `ProjectStore.create/open/save`, migration registry.

- [ ] **Step 1: Define schema v1**

Project JSON must contain only metadata, relative artifact locators, run IDs, schema version, application version, project settings, warnings, and provenance references; never molecular coordinate blobs.

- [ ] **Step 2: Write relocation test**

Create a project, save, physically move the whole project directory, reopen, and assert relative paths resolve.

- [ ] **Step 3: Implement atomic save**

Write temporary file, fsync, validate Pydantic schema, atomic replace. Simulate failure before rename and prove original project file remains valid.

- [ ] **Step 4: Add migration framework**

Provide `migrate_project(data, from_version, to_version)`. Add a synthetic v0 -> v1 migration fixture so the mechanism is tested before real migrations exist.

- [ ] **Step 5: Implement append-only audit log**

Record UTC timestamp, action code, run ID, user-facing summary, and related artifact. Mark warnings reviewed but never delete historical warning entries.

- [ ] **Step 6: Run tests and commit**

```bash
uv run pytest tests/integration/test_project_roundtrip.py tests/integration/test_atomic_project_save.py -v
git add src/pharmvalidate/projects tests/integration
git commit -m "feat: add portable versioned project persistence"
```

---

### Task 18: Implement project bundles and Analysis Recipes

**Files:**
- Create: `src/pharmvalidate/projects/bundles.py`
- Create: `src/pharmvalidate/projects/recipes.py`
- Test: `tests/integration/test_project_bundle.py`
- Test: `tests/unit/projects/test_recipes.py`

**Interfaces:**
- Produces portable archive export/import.
- Produces `AnalysisRecipe` JSON/YAML serialization.

- [ ] **Step 1: Implement portable bundle manifest**

Bundle must include project JSON, referenced inputs when portable mode is selected, analysis artifacts, provenance, and a bundle manifest with SHA-256 for every member.

- [ ] **Step 2: Write tamper-detection test**

Modify one member after bundle creation and assert import rejects or clearly flags the mismatched hash.

- [ ] **Step 3: Implement recipe schema**

Recipe stores workflow module IDs and scientific configs but no absolute paths or project-specific UUIDs.

- [ ] **Step 4: Add round-trip test**

Save recipe, reload, compare normalized configuration exactly.

- [ ] **Step 5: Commit**

```bash
git add src/pharmvalidate/projects tests/integration/test_project_bundle.py tests/unit/projects
git commit -m "feat: add portable bundles and analysis recipes"
```

---

### Task 19: Implement application workflow graph and independent module commands

**Files:**
- Create: `src/pharmvalidate/application/workflows.py`
- Create: `src/pharmvalidate/application/commands.py`
- Create: `src/pharmvalidate/application/services.py`
- Test: `tests/unit/application/test_workflow_selection.py`

**Interfaces:**
- Produces `WorkflowNode`, `WorkflowPlan`, `build_workflow(start, end, skipped/imported nodes)`.
- Every command consumes typed inputs and returns typed result/artifact references.

- [ ] **Step 1: Write arbitrary-start/end tests**

Cover examples:
- SDF -> conformers only;
- prepared molecules -> CrossMiner export;
- pharmacophore XLSX -> ROC -> report;
- ROC-ready table -> figures only;
- standalone decoy audit.

- [ ] **Step 2: Implement dependency validation**

Dependencies are data contracts, not previous GUI screens. For example, ROC requires parent ID, class, and continuous ranking score; it must not require a conformer-run record.

- [ ] **Step 3: Implement node states**

Exact states:
- `run`
- `imported`
- `skip`

Validate impossible graphs with explanatory errors listing missing contract fields.

- [ ] **Step 4: Add no-GUI dependency test**

Import and execute workflow/application services in an environment where `PySide6` is not imported. Assert Scientific Core remains callable.

- [ ] **Step 5: Commit**

```bash
git add src/pharmvalidate/application tests/unit/application
git commit -m "feat: add modular workflow orchestration"
```

---

### Task 20: Implement CLI and headless batch mode

**Files:**
- Create: `src/pharmvalidate/cli/main.py`
- Modify: `pyproject.toml`
- Test: `tests/integration/test_cli.py`
- Test: `tests/integration/test_batch_mode.py`

**Interfaces:**
- Produces CLI executable `pharmvalidate`.

- [ ] **Step 1: Add CLI smoke test**

Commands must include at least:

```text
pharmvalidate convert
pharmvalidate conformers
pharmvalidate dataset-audit
pharmvalidate decoys
pharmvalidate import-pharmacophore
pharmvalidate validate
pharmvalidate report
pharmvalidate run-recipe
pharmvalidate batch
```

- [ ] **Step 2: Implement commands as thin wrappers**

CLI must call `application.commands` only; do not duplicate scientific logic.

- [ ] **Step 3: Add machine-readable output mode**

Provide `--json` for summaries/errors so external pipelines can consume results.

- [ ] **Step 4: Implement headless batch**

`pharmvalidate batch --recipe recipe.json --input-root datasets/ --output-root results/`

Each dataset gets an isolated project/output directory and independent failure record. One failed dataset must not abort all later datasets unless `--fail-fast` is set.

- [ ] **Step 5: Run integration tests and commit**

```bash
uv run pytest tests/integration/test_cli.py tests/integration/test_batch_mode.py -v
git add src/pharmvalidate/cli pyproject.toml tests/integration
git commit -m "feat: add cli and headless batch workflows"
```

---

### Task 21: Implement Job Manager, CPU limits, cancellation, and GUI-safe execution API

**Files:**
- Create: `src/pharmvalidate/jobs/manager.py`
- Modify: `src/pharmvalidate/jobs/models.py`
- Modify: `src/pharmvalidate/jobs/workers.py`
- Test: `tests/unit/jobs/test_job_manager.py`

**Interfaces:**
- Produces `JobManager.submit/cancel/status`.
- Jobs expose queued/running/completed/failed/cancelled states and progress events.

- [ ] **Step 1: Write queue/cancel tests**

Assert cancellation token is observed between parent-molecule units and partial results are preserved.

- [ ] **Step 2: Implement global worker policy**

`Auto` default uses a conservative policy such as `max(1, os.cpu_count() - 1)`. Permit explicit user override.

- [ ] **Step 3: Implement process vs thread dispatch**

CPU-heavy conformer/bootstrap tasks use processes where serialization is safe; I/O parsing may use threads. Keep policy isolated so it can change without touching scientific functions.

- [ ] **Step 4: Emit progress events**

Events carry job ID, completed units, total units when known, human message, and optional current entity ID.

- [ ] **Step 5: Commit**

```bash
git add src/pharmvalidate/jobs tests/unit/jobs
git commit -m "feat: add cancellable resource-aware job manager"
```

---

### Task 22: Implement publication plot specifications and rendering engine

**Files:**
- Create: `src/pharmvalidate/domain/plots.py`
- Create: `src/pharmvalidate/plotting/specs.py`
- Create: `src/pharmvalidate/plotting/roc_plot.py`
- Create: `src/pharmvalidate/plotting/pr_plot.py`
- Create: `src/pharmvalidate/plotting/enrichment_plot.py`
- Create: `src/pharmvalidate/plotting/distributions.py`
- Create: `src/pharmvalidate/plotting/export.py`
- Test: `tests/integration/test_plot_exports.py`

**Interfaces:**
- Produces serializable `PlotSpecification`, independent of Matplotlib objects.
- Produces TIFF/PNG/SVG/PDF files and plot-data tables.

- [ ] **Step 1: Define serializable plot spec**

Include:
- plot type;
- figure width/height and units;
- axis min/max/ticks/labels;
- line color/width/style/alpha;
- legend settings;
- title/font settings;
- statistical annotations;
- DPI/export format.

- [ ] **Step 2: Implement ROC and PR renderers**

Renderer consumes scientific result + plot spec; no recalculation of metrics inside plotting code.

- [ ] **Step 3: Implement enrichment and score-distribution plots**

Add model-comparison overlays where multiple result sets are supplied.

- [ ] **Step 4: Implement TIFF validation test**

Export at 300, 600, and 1200 DPI and inspect image metadata to assert requested DPI and dimensions within backend tolerance.

- [ ] **Step 5: Implement plot-data export**

ROC workbook includes threshold, TP, FP, TN, FN, TPR, FPR, specificity, precision. Analogous raw series for other plot types.

- [ ] **Step 6: Add publication presets**

Exact preset IDs:
- `publication_single_column`
- `publication_double_column`
- `presentation`
- `poster`

Presets initialize values but never lock user editing.

- [ ] **Step 7: Commit**

```bash
git add src/pharmvalidate/domain/plots.py src/pharmvalidate/plotting tests/integration/test_plot_exports.py
git commit -m "feat: add publication plot engine"
```

---

### Task 23: Implement scientific workbook export

**Files:**
- Create: `src/pharmvalidate/reports/workbook.py`
- Test: `tests/integration/test_workbook_export.py`

**Interfaces:**
- Produces `export_full_analysis_workbook(project_or_analysis, path)`.

- [ ] **Step 1: Write required-sheet test**

Workbook must include when applicable:
- `Project_Info`
- `Input_Data`
- `Dataset_QC`
- `ROC_Points`
- `PR_Points`
- `Metrics`
- `Thresholds`
- `Enrichment`
- `Bootstrap`
- `Warnings`
- `Provenance`

- [ ] **Step 2: Implement workbook formatting with openpyxl**

Use frozen header rows, filters, sensible widths, explicit units, and numeric formats. Do not hide raw values behind formulas that differ by Excel locale.

- [ ] **Step 3: Verify workbook reopens and values match in-memory results**

Use openpyxl to reload and compare frozen cells for a fixture analysis.

- [ ] **Step 4: Commit**

```bash
git add src/pharmvalidate/reports/workbook.py tests/integration/test_workbook_export.py
git commit -m "feat: add full scientific workbook export"
```

---

### Task 24: Implement deterministic interpretation engine and evidence tags

**Files:**
- Create: `src/pharmvalidate/reports/models.py`
- Create: `src/pharmvalidate/reports/interpretation.py`
- Test: `tests/scientific/test_interpretation.py`

**Interfaces:**
- Produces `InterpretationStatement(text, severity, evidence_refs, limitation_refs)`.

- [ ] **Step 1: Write evidence-link tests**

Every interpretive sentence must cite at least one metric/warning evidence ID. Test that a statement cannot be instantiated without evidence.

- [ ] **Step 2: Implement deterministic rule evaluation**

Rules must consider combinations of:
- ROC-AUC + CI;
- PR metric;
- EF/BEDROC;
- sample counts/class ratio;
- robustness interval width;
- dataset warnings.

Do not define a single AUC threshold as equivalent to “validated”.

- [ ] **Step 3: Add conservative wording tests**

For small active count/high AUC, expected text must mention uncertainty. For decoy imbalance, interpretation must not claim discrimination without also surfacing dataset-quality limitation.

- [ ] **Step 4: Commit**

```bash
git add src/pharmvalidate/reports/models.py src/pharmvalidate/reports/interpretation.py tests/scientific/test_interpretation.py
git commit -m "feat: add evidence-linked interpretation engine"
```

---

### Task 25: Implement Export Methods Text and references

**Files:**
- Create: `src/pharmvalidate/reports/methods_text.py`
- Create: `docs/scientific-reference/references.bib`
- Test: `tests/scientific/test_methods_text.py`

**Interfaces:**
- Produces `generate_methods_text(project, format="markdown|text")`.

- [ ] **Step 1: Write parameter-fidelity test**

Given ETKDGv3, max 500, seed, pruning threshold, DeLong CI, EF1/5, BEDROC alpha, and 2000 bootstrap replicates, assert every executed method appears with exact parameters and skipped methods do not appear.

- [ ] **Step 2: Implement modular methods paragraphs**

Paragraphs are assembled only for modules actually run inside the software. Imported external pharmacophore results must be described as imported, not calculated by PharmValidate.

- [ ] **Step 3: Add methodological references**

Include the Batista, Gonçalves & Nascimento-Júnior 2022 paper as methodological foundation where relevant, plus authoritative references for ETKDG/RDKit, ROC/DeLong, BEDROC, GH/YA/AAC definitions selected in Task 13.

- [ ] **Step 4: Export plain text and Markdown**

Ensure copy/paste into word processors preserves readable prose.

- [ ] **Step 5: Commit**

```bash
git add src/pharmvalidate/reports/methods_text.py docs/scientific-reference tests/scientific/test_methods_text.py
git commit -m "feat: add reproducible methods text export"
```

---

### Task 26: Select PDF backend through a license/cross-platform spike, then implement HTML/PDF reports

**Files:**
- Create: `docs/architecture/pdf-backend-decision.md`
- Create: `src/pharmvalidate/reports/html.py`
- Create: `src/pharmvalidate/reports/pdf.py`
- Create: `src/pharmvalidate/reports/templates/report.html.j2`
- Test: `tests/integration/test_reports.py`

**Interfaces:**
- Produces self-contained HTML and PDF from a `ReportModel`.

- [ ] **Step 1: Evaluate candidate backends**

Compare at least WeasyPrint and ReportLab for:
- Windows packaging;
- Ubuntu packaging;
- license compatibility;
- Unicode;
- tables/page breaks;
- embedded SVG/PNG/TIFF behavior;
- offline operation;
- installer size/complexity.

Write decision with exact versions/licenses. Do not select a backend whose redistribution requirements conflict with project policy.

- [ ] **Step 2: Write report-content test**

Fixture report must contain:
- dataset counts;
- AUC value/CI;
- warning summary;
- software version;
- methodological reference;
- provenance section;
- generated plot.

- [ ] **Step 3: Implement self-contained HTML**

Embed CSS and local images/data; no internet CDN dependencies.

- [ ] **Step 4: Implement PDF conversion/rendering**

Keep HTML and PDF outputs semantically equivalent. Test on Windows and Ubuntu CI.

- [ ] **Step 5: Add optional full-provenance appendix**

User can include/exclude it from publication report, but provenance remains separately exportable.

- [ ] **Step 6: Commit**

```bash
git add docs/architecture/pdf-backend-decision.md src/pharmvalidate/reports tests/integration/test_reports.py
git commit -m "feat: add html and pdf scientific reports"
```

---

### Task 27: Build the PySide6 application shell and module launcher

**Files:**
- Create: `src/pharmvalidate/gui/app.py`
- Create: `src/pharmvalidate/gui/main_window.py`
- Create: `src/pharmvalidate/gui/workspace.py`
- Test: `tests/gui/test_main_window.py`

**Interfaces:**
- GUI consumes application services only.

- [ ] **Step 1: Write GUI smoke test**

Instantiate application/window offscreen and assert navigation entries exist:
- New Validation Project;
- Open Existing Project;
- Run Individual Tool;
- Import Existing Results.

- [ ] **Step 2: Implement main shell**

Use Qt actions, central workspace, status area, job progress area, and Help menu. No scientific calculations in Qt classes.

- [ ] **Step 3: Add individual-tool launcher**

Expose molecular conversion, conformers, dataset, active selection, decoy audit, result import, validation, plot editor, report generator.

- [ ] **Step 4: Run GUI test offscreen and commit**

```bash
QT_QPA_PLATFORM=offscreen uv run pytest tests/gui/test_main_window.py -v
git add src/pharmvalidate/gui tests/gui
git commit -m "feat: add desktop application shell"
```

---

### Task 28: Implement visual workflow builder with Start/End/Run/Imported/Skip states

**Files:**
- Create: `src/pharmvalidate/gui/workflow_builder.py`
- Test: `tests/gui/test_workflow_builder.py`

**Interfaces:**
- GUI edits an `application.workflows.WorkflowPlan`; it does not create a separate graph model.

- [ ] **Step 1: Write state mapping test**

Select `Start=Pharmacophore Results`, `End=Report`; mark Conformer/Dataset nodes skipped/imported as appropriate. Assert resulting `WorkflowPlan` matches the domain workflow plan exactly.

- [ ] **Step 2: Implement visual node states**

Show `Run`, `Imported/Already available`, `Skip` clearly and display unmet input-contract explanations inline.

- [ ] **Step 3: Add examples/presets**

One-click examples:
- molecules -> conformers;
- pharmacophore results -> validation/report;
- ROC-ready dataset -> figures;
- standalone tool.

- [ ] **Step 4: Commit**

```bash
git add src/pharmvalidate/gui/workflow_builder.py tests/gui/test_workflow_builder.py
git commit -m "feat: add modular workflow builder ui"
```

---

### Task 29: Implement self-explanatory help panels, templates, data preview, and Spreadsheet Mapper GUI

**Files:**
- Create: `src/pharmvalidate/gui/help_panels.py`
- Create: `src/pharmvalidate/gui/spreadsheet_mapper.py`
- Test: `tests/gui/test_spreadsheet_mapper.py`

**Interfaces:**
- Consumes `ColumnMapping` and dataset preview APIs from Task 8.

- [ ] **Step 1: Add mapper interaction test**

Load fixture with `Compound`, `Known active`, `Fit value`; map fields and assert application receives canonical mapping without source-file modification.

- [ ] **Step 2: Implement per-module help schema**

Every module exposes:
- what it does;
- required input;
- optional input;
- example;
- download template;
- expected output;
- common problems.

- [ ] **Step 3: Implement data preview**

Show row count, sample rows, inferred types, missing values, duplicate candidates, classes, and import warnings before confirmation.

- [ ] **Step 4: Implement actionable validation messages**

For missing `Class`, display expected role and offer template download rather than generic parse error.

- [ ] **Step 5: Commit**

```bash
git add src/pharmvalidate/gui/help_panels.py src/pharmvalidate/gui/spreadsheet_mapper.py tests/gui
git commit -m "feat: add guided spreadsheet import ui"
```

---

### Task 30: Implement GUI modules for molecular conversion and conformer generation

**Files:**
- Create: `src/pharmvalidate/gui/modules/molecular_conversion.py`
- Create: `src/pharmvalidate/gui/modules/conformers.py`
- Test: `tests/gui/test_molecular_modules.py`

**Interfaces:**
- GUI submits application commands/jobs; renders typed results/progress only.

- [ ] **Step 1: Add molecular-conversion GUI test**

Assert user can select SDF/MOL2/PDB input, preview 2D structure metadata, see PDB confidence warning, and export SMI/CSV/XLSX.

- [ ] **Step 2: Implement conformer Standard/Advanced modes**

Standard shows max conformers and scientifically safe defaults. Advanced exposes seed, pruning, force field/minimization, energy window, workers, and ring/embedding options supported by core.

- [ ] **Step 3: Add workload estimate**

Before run, display estimated structure count from molecules × microspecies × stereoisomers × max conformers and estimated storage from a sampled/heuristic size model. Require confirmation for configurable large-job threshold.

- [ ] **Step 4: Add cancel/resume controls**

Connect only to Job Manager/checkpoint APIs.

- [ ] **Step 5: Add ensemble QC viewer**

Provide lightweight conformer navigation/metadata/2D-or-basic-3D preview sufficient for QC; do not build a PyMOL replacement.

- [ ] **Step 6: Commit**

```bash
git add src/pharmvalidate/gui/modules tests/gui/test_molecular_modules.py
git commit -m "feat: add molecular and conformer gui modules"
```

---

### Task 31: Implement GUI modules for datasets, decoys, pharmacophore import, and Data Quality Gate

**Files:**
- Create: `src/pharmvalidate/gui/modules/datasets.py`
- Create: `src/pharmvalidate/gui/modules/decoys.py`
- Create: `src/pharmvalidate/gui/modules/pharmacophore_results.py`
- Test: `tests/gui/test_dataset_validation_flow.py`

**Interfaces:**
- Consumes Tasks 8–12 services.

- [ ] **Step 1: Implement dataset audit dashboard**

Show counts, class ratio, duplicates, conflicts, missing values, and per-row inclusion/exclusion reason.

- [ ] **Step 2: Implement active-selection flow visualization**

Display stage counts such as `93 -> 71 -> 28 -> 25` and allow user to inspect excluded rows/reasons.

- [ ] **Step 3: Implement decoy audit visualizations**

Show descriptor distribution comparisons and warnings, plus selected-decoy traceability to source active/candidate.

- [ ] **Step 4: Implement pharmacophore result import**

Support CrossMiner and generic spreadsheet modes, explicit score direction, and mapping of no-hit vs missing/failed.

- [ ] **Step 5: Implement pre-ROC Data Quality Gate**

Show totals such as active/decoy counts, hits/no-hits, missing failed, duplicate IDs, conflicts, warnings. Block only critical invalid states; allow reviewed warnings to proceed with audit record.

- [ ] **Step 6: Commit**

```bash
git add src/pharmvalidate/gui/modules tests/gui/test_dataset_validation_flow.py
git commit -m "feat: add dataset decoy and pharmacophore gui"
```

---

### Task 32: Implement Validation Workspace GUI and model comparison views

**Files:**
- Create: `src/pharmvalidate/gui/modules/validation.py`
- Test: `tests/gui/test_validation_workspace.py`

**Interfaces:**
- Consumes validation result objects; does not compute metrics itself.

- [ ] **Step 1: Implement validation summary sections**

Exact top-level groups:
- Discrimination;
- Precision under imbalance;
- Early recognition;
- Classification at selected threshold;
- Dataset quality;
- Robustness.

- [ ] **Step 2: Add threshold controls**

Expose user-defined, Youden J, maximum balanced accuracy, maximum F1. Updating threshold recomputes through core service and updates confusion metrics.

- [ ] **Step 3: Add model comparison table**

Columns at least: model, ROC-AUC + CI, PR metric, EF1, EF5, BEDROC, comparison p-values/adjusted values where applicable.

- [ ] **Step 4: Add binary-only guidance**

When only hit/no-hit input exists, disable ROC/PR ranking panels and explain why while retaining confusion-matrix metrics.

- [ ] **Step 5: Commit**

```bash
git add src/pharmvalidate/gui/modules/validation.py tests/gui/test_validation_workspace.py
git commit -m "feat: add validation and comparison workspace"
```

---

### Task 33: Implement Plot Editor GUI and export controls

**Files:**
- Create: `src/pharmvalidate/gui/plot_editor.py`
- Test: `tests/gui/test_plot_editor.py`

**Interfaces:**
- GUI edits `PlotSpecification`; preview renderer consumes it.

- [ ] **Step 1: Write serialization test through GUI controls**

Change line color, width, axis limits, tick interval, legend position, dimensions, and DPI; assert resulting `PlotSpecification` serializes those exact values.

- [ ] **Step 2: Implement live preview**

Debounce redraws; do not regenerate statistical results.

- [ ] **Step 3: Add export panel**

Formats: TIFF, PNG, SVG, PDF. TIFF offers 300/600/1200/custom DPI and dimensions.

- [ ] **Step 4: Add Export Plot Data action**

Route through plotting/data export service.

- [ ] **Step 5: Commit**

```bash
git add src/pharmvalidate/gui/plot_editor.py tests/gui/test_plot_editor.py
git commit -m "feat: add publication plot editor"
```

---

### Task 34: Implement Project Manager GUI, autosave, run history, duplicate analysis, and report UI

**Files:**
- Create: `src/pharmvalidate/gui/modules/projects.py`
- Create: `src/pharmvalidate/gui/modules/reports.py`
- Modify: `src/pharmvalidate/gui/main_window.py`
- Test: `tests/gui/test_project_lifecycle.py`

**Interfaces:**
- Consumes project/report/application APIs.

- [ ] **Step 1: Implement project lifecycle actions**

Create, open, save, Save Portable Copy/Bundle, autosave project state, resume interrupted job.

- [ ] **Step 2: Add run history**

Show separate analysis runs without overwriting. Provide `Duplicate analysis` to clone scientific config into a new run ID.

- [ ] **Step 3: Add report export controls**

PDF, self-contained HTML, full workbook, Methods Text, provenance appendix toggle.

- [ ] **Step 4: Verify autosave never overwrites exported scientific artifacts**

GUI test exports TIFF, changes project state, triggers autosave, then verifies TIFF hash unchanged.

- [ ] **Step 5: Commit**

```bash
git add src/pharmvalidate/gui tests/gui/test_project_lifecycle.py
git commit -m "feat: add project lifecycle and reporting ui"
```

---

### Task 35: Implement license compliance gate, third-party notices, SBOM, and About UI

**Files:**
- Create: `scripts/generate_third_party_licenses.py`
- Create: `scripts/generate_sbom.py`
- Create: `.github/workflows/license-audit.yml`
- Create: `src/pharmvalidate/gui/licenses.py`
- Create: `docs/architecture/license-policy.md`
- Test: `tests/packaging/test_license_inventory.py`

**Interfaces:**
- Produces `THIRD_PARTY_LICENSES.txt` and SBOM artifact.

- [ ] **Step 1: Define license policy**

Document allowed/review-required/forbidden rules based on redistribution obligations. Record dependency version + license, not only package name.

- [ ] **Step 2: Write unknown-license failure test**

Inject a fake dependency with unknown license into inventory fixture; release-verification command must exit nonzero.

- [ ] **Step 3: Generate license inventory and notices**

Capture package name/version/license/source URL and include full license text when required. Preserve original notices.

- [ ] **Step 4: Generate CycloneDX or SPDX SBOM**

Validate schema using available validator in CI.

- [ ] **Step 5: Add Help -> Third-party licenses**

GUI shows bundled dependency licenses and software citation separately.

- [ ] **Step 6: Commit**

```bash
git add scripts .github/workflows/license-audit.yml src/pharmvalidate/gui/licenses.py docs/architecture/license-policy.md tests/packaging
git commit -m "build: enforce third party license compliance"
```

---

### Task 36: Add CITATION.cff, software/reference documentation, and user/scientific guides

**Files:**
- Create: `CITATION.cff`
- Create: `docs/user-guide/index.md`
- Create: `docs/scientific-reference/index.md`
- Create: `docs/scientific-reference/pharmacophore-validation.md`
- Modify: `README.md`
- Modify: `CHANGELOG.md`

**Interfaces:**
- Documentation must match actual UI/defaults and metric registry.

- [ ] **Step 1: Add software citation**

Populate `CITATION.cff` only from repository-owner-supplied bibliographic metadata. If any mandatory bibliographic field has not been supplied, make release verification fail and request that field before v1.0. Do not invent author lists or affiliations.

- [ ] **Step 2: Document methodological foundation**

Cite Batista, V.S.; Gonçalves, A.M.; Nascimento-Júnior, N.M. *Molecules* 2022, 27, 8236 as the methodological foundation, while making clear PharmValidate is not a historical reproduction engine.

- [ ] **Step 3: Write user workflows**

Document at least:
- conformers only;
- 3D -> SMILES -> SMILES2Docking handoff;
- imported CrossMiner results -> ROC/report;
- standalone dataset/decoy audit;
- full validation project;
- batch recipe.

- [ ] **Step 4: Write scientific-reference sections**

For each metric/method, include formula, reference, default, limitations, and implementation version.

- [ ] **Step 5: Add changelog category**

Use `Scientific/Methodological Changes` distinct from UI/build changes.

- [ ] **Step 6: Commit**

```bash
git add CITATION.cff docs README.md CHANGELOG.md
git commit -m "docs: add user and scientific documentation"
```

---

### Task 37: Build golden scientific validation suite with independent oracles

**Files:**
- Create: `tests/scientific/golden/`
- Create: `tests/scientific/test_golden_validation_suite.py`
- Create: `docs/scientific-reference/validation-oracles.md`

**Interfaces:**
- Blocks release if critical scientific outputs deviate from frozen references.

- [ ] **Step 1: Create golden datasets**

Include at minimum:
- perfect ranking;
- reverse ranking;
- deterministic random ranking;
- tied scores/no-hits;
- strongly imbalanced active/decoy set;
- multiple models on identical molecules;
- binary-only hit/no-hit set.

- [ ] **Step 2: Freeze oracle outputs from independent sources**

Store expected ROC-AUC, CI where defined, AP/PR value, EF values, BEDROC, classification metrics, GH/YA/AAC with source/command/version used to compute each.

- [ ] **Step 3: Add no-self-oracle policy**

Test documentation must state a metric implementation cannot be validated solely against output generated by PharmValidate itself.

- [ ] **Step 4: Run suite on both platforms in CI**

```bash
uv run pytest tests/scientific/golden tests/scientific/test_golden_validation_suite.py -v
```

- [ ] **Step 5: Commit**

```bash
git add tests/scientific/golden tests/scientific/test_golden_validation_suite.py docs/scientific-reference/validation-oracles.md
git commit -m "test: add independent golden scientific oracles"
```

---

### Task 38: Add chemistry regression corpus and project/crash recovery regression suite

**Files:**
- Add: `tests/fixtures/chemistry_regression/`
- Create: `tests/scientific/test_chemistry_regression_corpus.py`
- Create: `tests/integration/test_crash_recovery_regression.py`

**Interfaces:**
- Guards charge, connectivity, chirality, fallback minimization, ID lineage, and resume semantics.

- [ ] **Step 1: Build fixture corpus**

Include rigid, flexible, ring, charged, chiral, multi-chiral, salt/multifragment, MMFF-unsupported/UFF-fallback, and intentionally invalid molecules.

- [ ] **Step 2: Freeze expected chemical invariants**

Store source SMILES/InChIKey where appropriate and expected charge/stereochemistry assertions.

- [ ] **Step 3: Simulate interrupted batch and resume**

Kill job/process after checkpoint; reopen project and verify no duplicate/lost completed parent records.

- [ ] **Step 4: Commit**

```bash
git add tests/fixtures/chemistry_regression tests/scientific/test_chemistry_regression_corpus.py tests/integration/test_crash_recovery_regression.py
git commit -m "test: add chemistry and recovery regression corpus"
```

---

### Task 39: Benchmark critical workloads and enforce memory-safe behavior

**Files:**
- Create: `tests/benchmarks/`
- Create: `docs/architecture/performance-baseline.md`

**Interfaces:**
- Establishes non-functional acceptance baselines, not strict cross-hardware absolute timings.

- [ ] **Step 1: Add benchmark scenarios**

At minimum:
- 10 molecules × 500 conformers;
- 100 molecules × 500 conformers;
- 1,000-molecule dataset audit;
- 10,000 ranking scores ROC/PR;
- 2,000 bootstrap replicates on medium fixture.

- [ ] **Step 2: Measure peak memory and throughput**

Confirm molecule batches/ensemble writing do not retain all conformer coordinates in Python memory unnecessarily.

- [ ] **Step 3: Document baseline and regression thresholds**

Use relative thresholds against stored benchmark baseline on controlled CI runner where possible; otherwise keep benchmark workflow informational but visible.

- [ ] **Step 4: Commit**

```bash
git add tests/benchmarks docs/architecture/performance-baseline.md
git commit -m "perf: add scientific workload benchmarks"
```

---

### Task 40: Evaluate Windows/Linux packaging backend and produce release installers

**Files:**
- Create: `docs/architecture/packaging-decision.md`
- Create: `packaging/windows/`
- Create: `packaging/linux/`
- Create: `.github/workflows/release.yml`
- Test: `tests/packaging/test_installed_app_smoke.py`

**Interfaces:**
- Produces Windows x64 installer, Linux AppImage, and preferred `.deb` if stable.

- [ ] **Step 1: Compare PyInstaller and Nuitka**

Build minimal real application containing PySide6 + RDKit + report backend. Compare startup, missing dynamic libraries, installer size, runtime correctness, and licensing implications. Record decision.

- [ ] **Step 2: Build Windows package**

Acceptance:
- no system Python required;
- GUI starts;
- CLI works;
- RDKit conversion/conformer smoke test passes;
- report/plot export passes;
- licenses accessible;
- uninstall supported.

- [ ] **Step 3: Build Linux AppImage**

Run on supported Ubuntu runner/container and verify same smoke scenario.

- [ ] **Step 4: Add `.deb` only if maintainable**

If dependency/runtime behavior is stable in CI, include Debian package. Otherwise document deferral rather than shipping an unreliable package.

- [ ] **Step 5: Produce release metadata**

Assets include:
- installer/AppImage/deb;
- `SHA256SUMS.txt`;
- SBOM;
- `THIRD_PARTY_LICENSES.txt`;
- user guide;
- source archive generated by GitHub.

- [ ] **Step 6: Commit**

```bash
git add docs/architecture/packaging-decision.md packaging .github/workflows/release.yml tests/packaging
git commit -m "build: add cross platform release packaging"
```

---

### Task 41: Add release verification script and v1.0 acceptance gate

**Files:**
- Create: `scripts/verify_release.py`
- Create: `docs/architecture/v1-acceptance-checklist.md`
- Modify: `.github/workflows/release.yml`

**Interfaces:**
- One command decides whether a release candidate satisfies v1.0 gates.

- [ ] **Step 1: Encode acceptance checks**

`verify_release.py` must fail if any are missing/failing:
- complete unit/scientific/integration suites;
- golden oracles;
- Windows/Linux package smoke tests;
- license inventory;
- SBOM;
- citation metadata;
- metric registry completeness;
- schema migration test;
- project relocation/bundle test;
- TIFF export test;
- PDF/HTML report test;
- CLI/GUI core-independence test.

- [ ] **Step 2: Add scientific behavior acceptance checks**

Explicitly verify:
- perfect AUC = 1;
- reverse AUC = 0;
- random mean ~0.5 in frozen simulation tolerance;
- monotonic score transform invariant;
- row-order invariant;
- conformer duplication does not increase ROC sample count;
- no-hit rows remain represented according to policy.

- [ ] **Step 3: Add release artifact inventory check**

Require hashes and required legal/doc files adjacent to binaries.

- [ ] **Step 4: Run full RC verification locally/CI**

```bash
uv run python scripts/verify_release.py
```

Expected: exit 0 only when all gates pass.

- [ ] **Step 5: Commit**

```bash
git add scripts/verify_release.py docs/architecture/v1-acceptance-checklist.md .github/workflows/release.yml
git commit -m "release: add pharmvalidate v1 acceptance gate"
```

---

## Recommended Milestone Sequence

Do not wait until the end to produce a usable application. Tag internal milestones after verification:

1. **v0.1.0-alpha — Scientific core foundation**
   - Tasks 1–5, 8, 11, 13–15.
   - Can import a score table and calculate validated ROC/PR/core metrics from CLI/tests.

2. **v0.2.0-alpha — Molecular workflow**
   - Tasks 6–7, 9–12.
   - Conversion, SMILES2Docking bridge, conformers, decoy audit, CrossMiner adapter.

3. **v0.3.0-alpha — Reproducible projects**
   - Tasks 16–21.
   - Uncertainty, model comparison, projects, recipes, CLI/batch, jobs.

4. **v0.5.0-beta — Scientific outputs**
   - Tasks 22–26.
   - Publication plots, workbooks, deterministic interpretation, Methods Text, PDF/HTML.

5. **v0.7.0-beta — Desktop workflow**
   - Tasks 27–34.
   - Full self-explanatory GUI and arbitrary Start/End workflow.

6. **v0.9.0-rc — Validation and distribution**
   - Tasks 35–40.
   - License/SBOM, documentation, golden tests, regression/performance, installers.

7. **v1.0.0 — Production release**
   - Task 41 passes in full on release commit.

---

## Scientific Acceptance Matrix

| Requirement | Primary implementation task | Independent validation |
|---|---:|---|
| 3D -> SMILES with ambiguity warnings | 3 | chemistry round-trip fixtures |
| SMILES2Docking handoff/import | 4 | adapter fixtures |
| ETKDGv3 conformers / max 500 default | 5 | RDKit chemistry/integrity tests |
| Resumable conformer jobs | 6 | interruption/resume integration test |
| Conformer coverage | 7 | synthetic known clusters |
| Dataset mapping/audit | 8 | malformed/ambiguous spreadsheet fixtures |
| Descriptor diversity / active selection | 9 | independent descriptor values |
| Decoy Builder & Auditor | 10 | deliberately biased/control datasets |
| CrossMiner results | 12 | redistributable exported fixture |
| No conformer pseudoreplication | 12/41 | parent-count scientific test |
| ROC/AUC | 14 | sklearn + golden datasets |
| Classification/thresholds | 14 | manual confusion matrices |
| PR/AP | 15 | sklearn oracle |
| EF/BEDROC/YA/GH/AAC | 13/15 | independent oracle registry |
| DeLong / bootstrap | 16 | independent R/reference fixtures |
| Robustness analysis | 16 | deterministic seeded bootstrap fixtures |
| Multi-model comparison | 16 | paired known dataset/oracle |
| Project portability | 17–18 | physical relocation/bundle tests |
| Start/End modularity | 19 | workflow graph tests |
| CLI/headless batch | 20 | subprocess integration tests |
| TIFF/publication figures | 22 | metadata/dimension tests |
| PDF/HTML reports | 26 | content/round-trip checks |
| Evidence-linked interpretation | 24 | deterministic statement tests |
| Export Methods Text | 25 | exact-parameter fidelity tests |
| License preservation | 35 | unknown-license build failure |
| Windows/Linux delivery | 40 | installed-app smoke tests |

---

## Requirements Explicitly Deferred Beyond v1.0

Do not implement these while executing this plan unless the project owner opens a separately approved design/spec:

- Native pharmacophore matching engine.
- Pharmacophore construction/editor.
- Molecular docking.
- Molecular dynamics or FEP.
- Automatic online ZINC/ChEMBL retrieval.
- Embedded CrossMiner/GOLD/Origin/Marvin execution or redistribution.
- Cloud compute/service architecture.
- User authentication/multi-user collaboration.
- PyMOL plugin.
- LLM-generated scientific interpretation.
- GPU-specific conformer generator.

Preserve extension protocols (`PharmacophoreResultAdapter`, future `PharmacophoreMatcherProtocol`) so these can be added later without changing validation/project contracts.

---

## Final Self-Review Checklist for the Implementing Agent

Before declaring the implementation complete:

- [ ] Search for `TODO`, `TBD`, `pass`, `NotImplementedError`, and placeholder UI copy in production code; resolve or justify every occurrence.
- [ ] Verify every engine can run without importing `pharmvalidate.gui`.
- [ ] Verify every scientific metric appears in `reference_registry.py`, scientific docs, and independent-oracle tests.
- [ ] Verify the same fixed validation input produces numerically identical scientific results via GUI, CLI, and direct Core call.
- [ ] Verify project relocation and portable bundle on both Windows and Linux.
- [ ] Verify no proprietary software binary/file is bundled.
- [ ] Verify dependency license inventory and SBOM match release binary environment.
- [ ] Verify generated PDF/HTML distinguishes imported external calculations from calculations performed by PharmValidate.
- [ ] Verify no no-hit observation is silently dropped as a missing value.
- [ ] Verify defined charge/stereochemistry survive conformer generation fixtures.
- [ ] Verify plots can be regenerated from serialized `PlotSpecification` and exported plot-data tables.
- [ ] Verify methods text is based on executed provenance/config, not UI defaults that were not run.
- [ ] Run `uv run python scripts/verify_release.py` and require exit code 0.

