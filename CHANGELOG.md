# Changelog

The package version is `0.1.0`. The entries below describe development work;
they do not declare a published release or release date.

## [Unreleased]

### Scientific/Methodological Changes

- Preserve parent-molecule lineage, explicit score direction, completed no-hits,
  and missing/failed observations as distinct evidence states.
- Provide versioned ROC, DeLong, AP, PR-AUC, threshold classification, enrichment,
  BEDROC, YA, and GH calculations with independent scientific references.
- Add stratified bootstrap robustness and aligned model comparison with
  multiplicity correction. AAC remains blocked until its definition is approved.
- Persist validation-run evidence, methods, and reporting provenance with project
  and run identity; refuse evidence from a different selected context.

### User Interface

- Add molecular, conformer, dataset/decoy, pharmacophore-import, validation,
  plot-editing, project-management, and report modules.
- Connect imported results to saved validation runs, display canonical results,
  and export bound reports. Provide autosave, run history, and portable copies.
- Connect molecular source/export dialogs and SMILES input to registered conformer
  jobs with progress polling, cancellation, resume, and preserved chemical lineage.
- Distinguish available application APIs from remaining standalone GUI wiring
  and batch scientific execution in the user guide.

### Documentation and Build

- Add the software citation for Adriano Marques Gonçalves, UNIARA, separately
  from the Batista, Gonçalves, and Nascimento-Júnior methodological foundation.
- Add user workflows and scientific method/default/limitation references.
- Execute supported import/validation/report recipes transactionally; reject
  unsupported scientific batch sequences instead of reporting planned work as complete.
- Document dependency groups and license review policy. Release artifacts and
  native-platform acceptance require their respective release checks.
