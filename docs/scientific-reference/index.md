# Scientific reference

PharmValidate package `0.1.0` uses versioned scientific contracts. Formula changes
require new method/metric identifiers and independent reference evidence. Saved
results are not silently recalculated after software changes.

- [Pharmacophore validation: foundation, methods, defaults, and limitations](pharmacophore-validation.md)
- [Metric registry, schema 1](metrics.md): exact formulas, aliases, ranges,
  parameters, missing-data behavior, oracle tolerances, and stable `*.v1` IDs.
- [Bibliography](references.bib): methodological and implementation references.
- [User workflows and current integration boundaries](../user-guide/index.md).

## Cite the software and the methods separately

Software citation: Bruna Flôres Negrisoli (FMVZ-USP), Isabel Cristina Conceição
Periquito (FMVZ-USP), and Adriano Marques Gonçalves (UNIARA and FMVZ-USP).
*PharmValidate*. Cite the version used in your analysis. Machine-readable author
and version metadata are in [CITATION.cff](../../CITATION.cff).
No software DOI, publication year, repository URL, or release date is asserted
without owner-supplied metadata. The source package version does not establish
a published release.

Cite the foundation paper when explaining the motivating validation workflow;
cite the individual numerical/chemical methods actually used. The foundation
paper is not a substitute for citing this software, and the software is not a
substitute for the underlying scientific references. Use the authors' affiliations
listed above when citing the software.

## Reproducibility record

Retain source hashes and column mappings; explicit experimental classes and score
direction; parent/microspecies/conformer lineage; algorithm/dependency versions;
random seeds; aggregation and threshold choices; counts/exclusions/warnings;
bootstrap settings and intervals; and project/run identifiers. For comparisons,
retain molecule alignment and the multiple-testing correction. Use workbook and
report provenance alongside the source project.

Missing scientific evidence is unavailable, not zero. Independent validation
uses the frozen reference values and tolerances documented in the metric registry.
Production calculations must not be their own sole oracle. Local test success
does not establish native acceptance on an untested platform.
