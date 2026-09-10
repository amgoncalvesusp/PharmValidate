# PharmValidate user guide

This guide describes the `0.1.0` development package. See the
[scientific reference](../scientific-reference/index.md) before interpreting
metrics, and the [changelog](../../CHANGELOG.md) for changes. Author and inventor:
Adriano Marques Gonçalves, UNIARA.

## Start from source

Python 3.12 and the declared dependency groups are required. From the repository:

```bash
uv sync --all-groups
uv run python -m pharmvalidate.gui
```

The CLI entry point is `uv run pharmvalidate --help`. Its standalone `convert`,
`conformers`, `dataset-audit`, `decoys`, `import-pharmacophore`, `validate`, and
`report` commands execute with `--input` and the required output/configuration
options. Omitting all execution options returns an explicitly labeled `plan_only`
module plan, not scientific results. Partial execution options fail explicitly.

## Headless individual commands

Use `COMMAND --help` for its options. All seven commands support `--json` summaries
and errors; they do not require Qt. Output files must be new. `--output` means a
project directory for `conformers` and `validate`, and an export file otherwise.
Existing projects receive new UUID runs; prior run artifacts are retained.
The `validate` command requests ROC: if no-hit/binary evidence or insufficient
classes make ROC unavailable, it returns a nonzero exit code and an error, not a
successful null AUC. The diagnostic run remains saved; its run ID and project
path are included in the error so the original observations can be reviewed.

| Command | Input and configuration |
|---|---|
| `convert` | SDF/MOL2/PDB; output `.smi`, `.csv`, or `.xlsx`; optional JSON conversion limits |
| `conformers` | Strict `SMILES [ID]` lines without a header, or SDF/MOL2/PDB; optional JSON conformer settings; sequential `worker_policy=1` |
| `dataset-audit`, `decoys` | SDF/MOL2 or CSV/XLSX plus `--config` containing confirmed `ColumnMapping` (`molecule_id`, `structure`, `experimental_class`, `class_mapping_confirmed: true`); optional JSON output |
| `import-pharmacophore` | CSV/XLSX CrossMiner tables, or SDF/MOL2/CSV/XLSX with the generic adapter and explicit `ImportOptions` mapping, result-state/hit evidence and score direction; optional canonical JSON output |
| `validate` | Supported result sources plus JSON `import` and optional `validation` settings; explicit `--analysis-unit parent` or `microspecies`; project output required |
| `report` | Saved project plus `--format html`, `pdf`, `xlsx`, or `methods`; optional `--run-id` selects a stored run, otherwise the selected run is reopened |

The converter's `.smi` output is a tabular SMILES2Docking exchange file with a
header and provenance columns, not the strict two-column conformer input format.
Pass the original molecular file directly to `conformers`, or supply a valid
strict SMILES file. No experimental classes are inferred from molecular inputs.

For a minimal reproducible validation example, save this as `scores.csv`:

```csv
Molecule_ID,Microspecies_ID,Stereoisomer_ID,Conformer_ID,Class,Fit,Result_State
A1,A1-m,A1-s,A1-c,active,4,valid_score
A2,A2-m,A2-s,A2-c,active,2,valid_score
D1,D1-m,D1-s,D1-c,decoy,3,valid_score
D2,D2-m,D2-s,D2-c,decoy,1,valid_score
```

Save `validation.json` with these explicit import settings:

```json
{"import":{"adapter":"crossminer","score_field":"Fit"},"validation":{"bootstrap_replicates":20}}
```

```bash
uv run pharmvalidate validate --input scores.csv --output validation-project --config validation.json --analysis-unit parent --json
uv run pharmvalidate report --input validation-project --format html --output validation.html --json
```

This four-parent demonstration has ROC AUC 0.75 and is covered by fresh-process
tests, including saved-run HTML/PDF/XLSX/Methods export. Twenty bootstrap replicates
are a quick execution demonstration, not a recommended inferential analysis;
the normal default is 2000. Real analyses need sufficient independent samples
and review of warnings, missing evidence, and confidence-interval limitations.

## First desktop analysis

The workspace has **Início**, **Análise guiada**, **Ferramentas**, and **Sobre**
tabs. **Nova análise guiada** opens the existing import/validation tools with a
persistent guide: Importar → Conferir → Configurar → Validar → Interpretar →
Exportar. Create or open a project, confirm classes and score direction, then
validate. Actions requiring results remain disabled until current evidence is ready.
Molecular preparation is optional when score tables are already available.

**Explorar exemplo sintético** creates a separate project and loads two active
and two decoy parents. Review the table and click **Validar**; the demonstration
is not experimental evidence. **Configurar** sets bootstrap replicates, the
reproducible seed, and BEDROC alpha for the next execution, not a saved analysis.

Use **Ferramentas** for independent workflows. **Sobre** lists capabilities,
scientific limitations, version, and **Adriano Marques Gonçalves - UNIARA** as
author and inventor. Its license summary distinguishes the project's MIT license
from third-party obligations; it does not assert redistribution clearance.

## Availability and prerequisites

| Workflow | Available behavior | Current boundary |
|---|---|---|
| Conformers only | Desktop molecular/SMILES input, project-bound job submission, progress, cancel/resume, and QC | Requires an active project and valid molecular inputs; no automatic microspecies/stereoisomer enumeration |
| 3D to SMILES handoff | Desktop molecular source picker and CSV/XLSX/SMI export | SMILES2Docking is external |
| Imported results to validation/report | Desktop result import, validation execution, persistence, result/plot display, report export | Requires experimental classes, explicit score semantics, and a project; unsupported statistical outputs stay unavailable |
| Dataset/decoy audit | Direct SDF/MOL2/CSV/XLSX mapping in each tool, optional metadata join, dataset audit, active selection and decoy audit | Experimental classes and molecular columns must be confirmed; audit does not execute external pharmacophore searches |
| Full validation project | Project creation, imported-result analysis, save/reopen, run selection, reports | Molecular preparation and external pharmacophore searching remain separate stages |
| Batch recipe | Imported-table validation and optional report execution, one published project per successful dataset, failure records | Only the supported import → validation → optional report sequence executes; unsupported module sequences fail explicitly |

Public application/module APIs are also usable by Python integrations.
Automatic multi-model selection has a separate integration boundary; molecular,
conformer, and dataset/decoy operations are connected in the desktop.

## Conformers only

1. Open **Ferramentas → Conformer Generation** directly. Use **New project…**
   or **Open project…** if needed; a project stores structures, QC and resumable
   checkpoints. No previous Molecular Conversion step is required.
2. Choose **Load SDF / MOL2 / SMILES for conformers…** and select your source.
   SDF and MOL2 can contain multiple molecules; every record is checked. Inspect
   the input summary and **Export input conversion QC…** before running.
   Alternatively use a UTF-8 `.smi`, `.smiles`, or `.txt` file containing one
   `SMILES [molecule_ID]` record per line. Blank lines are ignored; missing IDs
   receive stable generated names. Headers, extra fields, invalid structures,
   unsafe IDs, and duplicate/colliding IDs are rejected for the whole import.
   Configure and submit the job. The host saves a unique run before dispatch.

These are newly generated conformers: source connectivity and supplied
stereochemistry are converted to isomeric SMILES; original coordinates are not
retained as an input ensemble. Invalid, partially failed, ambiguous or colliding
parent inputs block generation with an explanation; failed conversion QC remains
exportable. The earlier Molecular Conversion → Conformer Generation route remains
available, including PDB conversion with its confidence warnings.
3. The standard maximum is 500 conformers per molecule. Advanced controls start
   with master seed `20240517`, automatic workers, no optional RMS pruning or
   energy window, and automatic MMFF94s → MMFF94 → UFF minimization fallback.
4. Review the workload estimate and confirm a large job when prompted. Progress
   refreshes automatically. Review per-parent QC. Cancel requests cooperative termination;
   resume requires the matching persisted command and checkpoint. Exported
   ensembles and manifests retain molecule lineage and execution provenance.
5. After a completed job, or a cancelled job with a typed partial result, choose
   **Export structures and QC (ZIP)…**. The bundle copies generated output files,
   including structures, manifests and QC, plus the checkpoint and `result.json`
   with executed settings, job state, and file hashes. **Open generated output
   folder** locates the original files. Running jobs and superseded inputs cannot
   be exported through these actions.

Conformer ZIP export uses the existing bundle limits: fewer than 4096 source
members, at most 2 GiB per source file and 4 GiB total uncompressed source data.
It rejects links and paths outside the executed output tree, and never replaces
an existing destination. For larger outputs, use the output folder. Export is a
copy of generated evidence; it does not regenerate conformers.

ETKDGv3, enforced chirality, and one intra-molecule thread are recorded policies.
The maximum is a request, not a guarantee that every molecule yields 500 valid
conformers. Unsupported or failed chemistry remains explicit.

The SMILES loader is bounded to 5 MB, 1000 records, 16384 characters per line,
and 5000 atoms per structure. It preserves supplied charge, isotopes, and assigned
stereochemistry. It creates one supplied microspecies/stereoisomer variant per
parent and does not infer missing variants. Failed or ambiguous conversions
must be resolved before conformer submission; warning-bearing conversions remain
visible for review. Project switching invalidates pending source/job context.

## 3D → SMILES → SMILES2Docking handoff

Open Molecular Conversion, select the SDF/MOL2/PDB source, and inspect each
converted record and its failures/warnings. Use **Export SMI**, **Export CSV**, or
**Export XLSX** and choose a destination according to the recipient. The XLSX
handoff includes README and Molecules
sheets with molecule ID, SMILES variants, and formal charge.

**Export complete conversion QC…** additionally saves the complete conversion
outcome, including rejected records and warnings, as JSON, XLSX, or a CSV-table
ZIP. This is separate from the successful-molecule handoff file.

Open the exported file in SMILES2Docking separately. PharmValidate does not launch
SMILES2Docking or certify its processing. SMILES represents molecular connectivity
and stereochemistry; it does not preserve the original 3D coordinates. Check the
recipient's protonation and stereochemistry settings and retain the source file.

## Imported CrossMiner results → ROC/report

1. Create or open a project, then open Pharmacophore Results.
2. Import a CrossMiner result table and select the intended score column: Fit or
   RMSD. Inspect the detected header, warnings, source rows, and explicit score
   direction. Fit and RMSD have different direction semantics.
3. For a generic table, map molecule ID, experimental class, and score; confirm
   the mapping and whether lower scores indicate better matches. Do not infer
   experimental activity from a hit, score, or filename.
4. Select **Validate imported results (one sample per parent)**. The calculation
   collapses related observations to parent units, stores a new run, and opens
   the validation workspace. It also binds the resulting plot and report evidence.
5. Review class balance, unavailable values, warnings, ROC/PR, early recognition,
   thresholds, and robustness. A binary-only result does not supply continuous
   ranking evidence. A missing DeLong interval prevents a report that requires it.
6. Export a full workbook, Methods Text (`.md`/`.txt`), self-contained HTML, or PDF
   from Reports. PDF/HTML require validated report evidence; Methods Text requires
   executed-method evidence. A manifest-only workbook documents project metadata
   and explicit unavailable results rather than fabricating scientific outputs.

The provenance appendix is enabled by default. Export destinations must use the
matching extension and must not already exist. Choose a new filename to retain
prior exports. Changing project/run selection clears or rejects stale evidence.

**Exportar análise completa (ZIP)** packages the selected validation run: available
HTML/PDF reports, workbook, Methods Text, full `evidence.json`, and ROC PNG/SVG,
point CSV and editable `roc.plot.json`. `manifest.json` records identifiers, file
hashes and unavailable outputs. It uses the current edited ROC when bound to that
analysis, otherwise the default publication style. Separate PDF/HTML reports keep
their saved report style. This package does not include independent dataset,
scaffold or chemistry tool results, nor replace a portable project backup.

## Editable ROC figures

After validation, choose **Editar curva ROC** in the guide or open the plot
editor. Appearance controls change the font family; separate title, axis-label,
tick-label and legend sizes; line color, width and style; legend position and
visibility; grid; and physical width/height. Axes controls set labels, limits and
tick intervals. These are presentation settings, not changes to the source scores.

Export **SVG/PDF** for vector artwork or **PNG/TIFF** for raster images. Set
dimensions and DPI for the intended publication; **Export Plot Data** saves the
curve points as CSV. Use **Save editable plot…** to save a JSON document containing
both the scientific plot source and its aesthetic specification. **Open editable
plot…** restores that document for further editing; a PNG alone cannot do so.
Editable documents are bounded to 20 MiB. Existing image/document replacement
requires the editor's explicit overwrite confirmation.

## Standalone dataset/decoy audit

The audit does not require ROC execution. Open the Dataset, Active Selection, or
Decoy Audit tool. Choose **1. Import SDF / MOL2 / CSV / XLSX…** and confirm
ID, SMILES, and experimental-class columns. Inspect the imported data and choose
the policy controls shown for that tool. Select **Audit dataset**, **Select
actives**, or **Audit decoys**. Results and failures are displayed after the
background operation completes. Inspect duplicate, stereochemistry, charge,
similarity, and property-distribution issues before using a selected set.

Active Selection supports a minimum pActivity **or** a top potency fraction, not
both. Optional diversity selection uses the existing deterministic farthest-first
method: enable it, choose the requested count and at least one descriptor.
Descriptor standardization and unique experimental activity are explicit options.
The controls expose existing descriptor-space diversity, not fingerprint diversity
or numeric descriptor-range filters. Mixed assays require an explicit assay filter.

The decoy audit's ASMD, KS, and similarity controls set warning thresholds; they
do not run a new decoy search or automatically select a candidate pool. The
[method reference](../scientific-reference/pharmacophore-validation.md) describes
the audit measures and limitations.

Choose **Export complete results…** after reviewing the completed operation.
JSON preserves the full typed evidence; XLSX provides tables and a `result_json`
sheet containing the complete JSON in ordered parts; ZIP includes individual CSV
tables plus `result.json`. Exports include all rows, issues and rejection reasons,
not just visible previews, with executed configuration, source hash and software
version. CSV cells that could be interpreted as formulas are escaped; the original
text remains in JSON. Missing values remain unavailable, not zero. A changed
dataset, tool or configuration disables export until it is executed again.

## Scaffold audit

Open **Scaffold audit** in Ferramentas, import SDF/MOL2 or CSV/XLSX and confirm parent ID,
SMILES and active/decoy classes. Select **Audit scaffolds**, then inspect both
**Every parent / exclusions** and **Scaffold composition**. The bounded workflow
accepts up to 10,000 rows / 5 MB and records RDKit version, mapping and source hash.
Molecular imports additionally use the limits described below.

The audit groups cyclic parents by Bemis-Murcko scaffold, retaining atom/bond types
but omitting chirality. Acyclic molecules remain separate; every repeated parent ID
is excluded for review. No tautomer, protonation or salt standardization is inferred.
Shared scaffolds alone do not establish data leakage, and absence of overlap does
not demonstrate generalization. **Export complete audit…** saves every parent,
exclusion, aggregate and limitation through the same JSON/XLSX/CSV-ZIP formats.

Standalone dataset, scaffold, molecular and conformer exports are separate from
the validation workbook and validation-result package: export each tool's evidence
from that tool. A project portable copy is a different, project-level operation.

## SDF/MOL2 in independent modules

Each molecular, dataset, scaffold and generic-results module has its own source
picker. Open the desired tool directly; do not convert a molecular file to CSV
just to use another module. Mapping dialogs scroll to remain usable on laptops.

SDF/MOL2 imports expose generated `molecule_id`, `smiles`, `record_index` and
`molecule_name` columns, plus original source properties. Name collisions receive
a `source:` prefix; no property is overwritten. Molecular record indices start
at 1, not at a fictitious spreadsheet row. Raw property precision is preserved.
Limits are 5 MB/file, 1,000 molecules, 1,000 atoms/molecule, 1 MB/record and 256
source properties. Correct invalid or ambiguous records before reimporting;
dataset imports do not silently discard failed molecules.

When class, activity or screening evidence is absent, expand **Show metadata /
class options** in the mapper and **Attach experimental metadata (CSV / XLSX)…**.
Choose the ID column from each source. Both files must have exactly matching,
unique ID sets (including case and leading zeros); unmatched or duplicate IDs
are rejected. Metadata column collisions receive `metadata_` or fail explicitly.
Select the intended resulting columns and confirm their meaning. Original and
metadata hashes, join columns and all values remain in exported evidence.

For a known all-active or all-decoy set, explicitly select that whole-dataset
class and check the confirmation before applying it. The application adds
`pv_assigned_class` with researcher-declared provenance, without replacing source
classes. It never infers experimental activity from structure or score. A single
class is not sufficient for ROC; provide both classes for validation.

For ROC, use **Import SDF / MOL2 / CSV / XLSX…** in Pharmacophore Results and map
experimental class, score and `result_state` (`valid_score`, `no_hit`,
`missing_failed`) or explicit hit evidence. The source file or attached metadata
must contain those observations. Choose score direction deliberately. This is
an import of existing screening results, not execution of a pharmacophore search.
CrossMiner's dedicated import continues to accept its result tables.

## Full validation project and recovery

Create a dedicated project directory. Prepare molecules/conformers separately as
needed, perform the external pharmacophore search, and use the imported-results
workflow above. Save the project; reopening a persisted validation run reloads
its saved evidence rather than recalculating it. Select a run in project history
to inspect the corresponding stored results.

Autosave updates project state. Explicit save, project switching, and shutdown
flush pending changes; a save failure is shown to the user. Duplicate Analysis
copies scientific settings into a new run and does not copy old scientific
results. Run the intended analysis before expecting its reports. Resume Interrupted
Job requires a supported recorded conformer command and an existing checkpoint.

Save Portable Copy writes a new ZIP containing the validated portable project
content. Keep original input sources and check which inputs/artifacts your bundle
contains before sharing it. Report exports are separate from project autosave.

## Batch recipe

A recipe records settings, not project UUIDs, output evidence, or private absolute
paths. This schema-1 example executes imported-result validation and reports:

```yaml
schema_version: 1
application_version: "0.1.0"
name: imported-validation
module_ids:
  - pharmacophore.import
  - validation.roc
  - reporting.report
config:
  import:
    adapter: crossminer
    score_field: Fit
  aggregation:
    analysis_unit: parent
  validation:
    bootstrap_replicates: 2000
    bootstrap_seed: 1
    bedroc_alpha: 20.0
  report:
    formats: [html, workbook, methods, pdf]
    include_full_provenance: true
```

Save that text as `recipe.yaml`, then use dedicated input/output directories:

```bash
uv run pharmvalidate run-recipe --recipe recipe.yaml --input-root inputs --output-root analyses --json
uv run pharmvalidate batch --recipe recipe.yaml --input-root inputs --output-root batches --json
```

`run-recipe` requires exactly one supported input. `batch` executes a separate
project per discovered dataset and records failures; add `--fail-fast` to stop at
the first failure. Supported-input and size limits are validated. A project is
published only after every requested scientific step and report export succeeds.
`completed` means **requested workflow steps executed and scientific artifacts
saved**. Failed input does not leave a partially published project or phantom run.

Supported sequences start with `pharmacophore.import` or `datasets.import`, then
`validation.roc`, optionally `reporting.report`. These import steps consume result
tables, not raw molecular structure preparation. Unsupported sequences fail
explicitly. Conformer generation and molecular conversion are available through
their desktop/application workflows and individual CLI commands, not through
scientific batch handlers.

For generic tables, replace the `import` block with `adapter: generic`, an explicit
`mapping` containing `molecule_id`, `experimental_class`, and `score` column names,
and `score_direction: higher_is_better` or `lower_is_better`. CrossMiner uses Fit
or RMSD with canonical direction. Optional `sheet_name` applies only to workbook
input; specifying it for CSV is an error. `header_row` defaults to 1, and `max_rows`
to 100000. If `reporting.report` is requested without report options, HTML is the
default format with full provenance. Explicit report options require that step.
If continuous ROC or a requested PDF/HTML report cannot be supported by the
evidence, the dataset fails instead of reporting scientific completion.
