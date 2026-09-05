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
| `dataset-audit`, `decoys` | CSV/XLSX plus `--config` containing confirmed `ColumnMapping` (`molecule_id`, `structure`, `experimental_class`, `class_mapping_confirmed: true`); optional JSON output |
| `import-pharmacophore` | CSV/XLSX plus explicit `ImportOptions` JSON: CrossMiner adapter with Fit/RMSD, or generic adapter with mapping and direction; optional canonical JSON output |
| `validate` | CSV/XLSX plus JSON `import` and optional `validation` settings; explicit `--analysis-unit parent` or `microspecies`; project output required |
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

## Availability and prerequisites

| Workflow | Available behavior | Current boundary |
|---|---|---|
| Conformers only | Desktop molecular/SMILES input, project-bound job submission, progress, cancel/resume, and QC | Requires an active project and valid molecular inputs; no automatic microspecies/stereoisomer enumeration |
| 3D to SMILES handoff | Desktop molecular source picker and CSV/XLSX/SMI export | SMILES2Docking is external |
| Imported results to validation/report | Desktop result import, validation execution, persistence, result/plot display, report export | Requires experimental classes, explicit score semantics, and a project; unsupported statistical outputs stay unavailable |
| Dataset/decoy audit | Desktop CSV/XLSX mapping, dataset audit, active selection, and decoy audit with displayed results | Experimental classes and molecular columns must be confirmed; audit does not execute external pharmacophore searches |
| Full validation project | Project creation, imported-result analysis, save/reopen, run selection, reports | Molecular preparation and external pharmacophore searching remain separate stages |
| Batch recipe | Imported-table validation and optional report execution, one published project per successful dataset, failure records | Only the supported import → validation → optional report sequence executes; unsupported module sequences fail explicitly |

Public application/module APIs are also usable by Python integrations.
Automatic multi-model selection has a separate integration boundary; molecular,
conformer, and dataset/decoy operations are connected in the desktop.

## Conformers only

1. Create or open a project. In Molecular Conversion, select an SDF, MOL2, or PDB
   source and inspect charge, stereochemistry, confidence, and warnings. Valid
   converted records become conformer inputs with their original parent UUIDs.
2. Alternatively, open Conformer Generation and choose **Load SMILES for
   conformers**. Use a UTF-8 `.smi`, `.smiles`, or `.txt` file containing one
   `SMILES [molecule_ID]` record per line. Blank lines are ignored; missing IDs
   receive stable generated names. Headers, extra fields, invalid structures,
   unsafe IDs, and duplicate/colliding IDs are rejected for the whole import.
   Configure and submit the job. The host saves a unique run before dispatch.
3. The standard maximum is 500 conformers per molecule. Advanced controls start
   with master seed `20240517`, automatic workers, no optional RMS pruning or
   energy window, and automatic MMFF94s → MMFF94 → UFF minimization fallback.
4. Review the workload estimate and confirm a large job when prompted. Progress
   refreshes automatically. Review per-parent QC. Cancel requests cooperative termination;
   resume requires the matching persisted command and checkpoint. Exported
   ensembles and manifests retain molecule lineage and execution provenance.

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

## Standalone dataset/decoy audit

The audit does not require ROC execution. Open the Dataset, Active Selection, or
Decoy Audit tool. Choose **Import and map dataset…**, select CSV/XLSX, and confirm
ID, SMILES, and experimental-class columns. Inspect the imported data and choose
the policy controls shown for that tool. Select **Audit dataset**, **Select
actives**, or **Audit decoys**. Results and failures are displayed after the
background operation completes. Inspect duplicate, stereochemistry, charge,
similarity, and property-distribution issues before using a selected set.

Review the proposed selection before export. Default matching tolerances are HBA
±1, HBD ±1, molecular weight ±25, rotatable bonds ±1, and cLogP ±1. Maximum
similarity is 0.75, with one decoy per active and no candidate reuse. These are
configuration defaults, not universal evidence of an unbiased decoy set. The
[method reference](../scientific-reference/pharmacophore-validation.md) describes
the audit measures and limitations.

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
