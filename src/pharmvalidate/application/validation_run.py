"""Execute and reopen immutable, project-bound scientific validation runs."""

from __future__ import annotations

from base64 import b64encode
from collections.abc import Mapping
from dataclasses import dataclass
from hashlib import sha256
from hmac import compare_digest
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

from pydantic import Field, model_validator

from pharmvalidate.domain.pharmacophore import PharmacophoreImportResult
from pharmvalidate.domain.plots import PlotPresetId, PlotSpecification, PlotType
from pharmvalidate.domain.validation import RevalidatedFrozenModel, ThresholdResult, ValidationInput
from pharmvalidate.plotting.specs import get_plot_preset
from pharmvalidate.projects import ProjectStore
from pharmvalidate.projects.schema import ArtifactReference
from pharmvalidate.reports import MethodsTextProject, ReportModel, WorkbookAnalysis
from pharmvalidate.reports.html import write_report_bytes
from pharmvalidate.reports.methods_text import (
    BootstrapMethods,
    EnrichmentMethods,
    ImportedPharmacophoreMethods,
    RocMethods,
)
from pharmvalidate.reports.models import (
    ClassCountEvidence,
    IntervalEvidence,
    ReportImage,
    ReportProvenanceItem,
    WarningEvidence,
)
from pharmvalidate.validation.bedroc import calculate_bedroc
from pharmvalidate.validation.bootstrap import bootstrap_metrics
from pharmvalidate.validation.classification import classify_by_hit_status
from pharmvalidate.validation.collapse import AggregationPolicy, AggregationUnit, collapse_to_parent
from pharmvalidate.validation.delong import (
    DeLongInputError,
    DeLongRocAucCiResult,
    auc_confidence_interval,
)
from pharmvalidate.validation.enrichment import calculate_enrichment
from pharmvalidate.validation.pr import run_pr_analysis
from pharmvalidate.validation.roc import InsufficientRankingDataError, run_roc_analysis

from .plot_editor import PlotApplicationService, PlotPreviewCommand, PlotSource
from .project_lifecycle import ProjectSession, _safe_project_root
from .report_session import EvidenceEnvelope, ReportEvidenceBinding
from .validation_workspace import ValidationWorkspaceCommand


class ValidationRunPolicy(RevalidatedFrozenModel):
    """Recorded execution settings; score direction comes from explicit input evidence."""

    bootstrap_seed: int = Field(default=1, gt=0, strict=True)
    bootstrap_replicates: int = Field(default=2000, gt=0, le=100000, strict=True)
    bedroc_alpha: float = Field(default=20.0, gt=0, allow_inf_nan=False)


class _RunEvidence(RevalidatedFrozenModel):
    schema_version: Literal["1"] = "1"
    project_id: UUID
    run_id: UUID
    aggregation_policy: AggregationPolicy
    scoring_policy: ValidationRunPolicy
    imported: PharmacophoreImportResult | None
    workspace_command: ValidationWorkspaceCommand
    auc_interval: DeLongRocAucCiResult | None
    report: ReportModel | None
    methods: MethodsTextProject
    workbook: WorkbookAnalysis
    plot_specification: PlotSpecification | None
    limitations: tuple[str, ...]

    @model_validator(mode="after")
    def _coherent_context(self) -> _RunEvidence:
        if self.workbook.project.metadata.project_id != self.project_id:
            raise ValueError("Persisted workbook belongs to another project.")
        if str(self.run_id) not in self.workbook.project.run_ids:
            raise ValueError("Persisted workbook does not contain this run.")
        if self.workbook.validation_input != self.workspace_command.input_data:
            raise ValueError("Persisted workbook and workspace inputs differ.")
        pairs = (
            (self.workbook.roc, self.workspace_command.roc_result),
            (self.workbook.pr, self.workspace_command.pr_result),
            (self.workbook.enrichment, self.workspace_command.enrichment_result),
            (self.workbook.bootstrap, self.workspace_command.robustness_result),
        )
        if any(left != right for left, right in pairs):
            raise ValueError("Persisted workbook and workspace metrics differ.")
        threshold = self.workspace_command.threshold_result
        if self.workbook.thresholds != (() if threshold is None else (threshold,)):
            raise ValueError("Persisted workbook and workspace thresholds differ.")
        if threshold is not None and self.report is not None:
            configurations = _mapping(
                self.workbook.project.settings.get("run_configurations"), "run configurations"
            )
            configuration = _mapping(configurations.get(str(self.run_id)), "run configuration")
            expected_report = _revised_report(
                self.report,
                str(self.run_id),
                configuration["parent_run_id"],
                self.workspace_command,
            )
            if self.report != expected_report:
                raise ValueError(
                    "Persisted report classification differs from the selected threshold."
                )
        if (
            self.auc_interval is not None
            and self.auc_interval.input_data != self.workspace_command.input_data
        ):
            raise ValueError("Persisted confidence interval input differs.")
        if self.report is not None and (
            self.auc_interval is None
            or self.report.roc_auc_ci.point_estimate != self.auc_interval.auc
            or self.report.roc_auc_ci.lower != self.auc_interval.lower_ci
            or self.report.roc_auc_ci.upper != self.auc_interval.upper_ci
        ):
            raise ValueError("Persisted report confidence interval differs.")
        expected_methods = _methods(
            self.workbook.project,
            self.workspace_command.input_data,
            self.imported,
            self.workspace_command,
            self.auc_interval,
        )
        if self.methods != expected_methods:
            raise ValueError("Persisted methods differ from executed evidence.")
        return self


@dataclass(frozen=True, slots=True)
class ValidationRunOutcome:
    session: ProjectSession
    run_id: str
    workspace_command: ValidationWorkspaceCommand
    plot_source: PlotSource | None
    plot_specification: PlotSpecification | None
    report_binding: ReportEvidenceBinding
    workbook: WorkbookAnalysis
    methods: MethodsTextProject
    report: ReportModel | None
    auc_interval: DeLongRocAucCiResult | None
    limitations: tuple[str, ...]


def execute_validation_run(
    project_root: Path,
    imported: PharmacophoreImportResult | ValidationInput,
    *,
    aggregation_policy: AggregationPolicy,
    scoring_policy: ValidationRunPolicy | None = None,
) -> ValidationRunOutcome:
    """Calculate canonical metrics, then publish a unique artifact without replacing runs."""
    root = _safe_project_root(project_root, must_exist=True)
    store = ProjectStore.open(root)
    policy = AggregationPolicy.model_validate(aggregation_policy.model_dump(mode="json"))
    scoring = ValidationRunPolicy.model_validate(
        (scoring_policy or ValidationRunPolicy()).model_dump(mode="json")
    )
    input_data, canonical_import = _validation_input(imported, policy)
    run_id = str(uuid4())
    configuration = {
        "aggregation_policy": policy.model_dump(mode="json"),
        "scoring_policy": scoring.model_dump(mode="json"),
        "score_direction": input_data.score_direction.value,
    }
    settings = store.manifest.model_dump(mode="json")["settings"]
    configurations = _mapping(settings.get("run_configurations", {}), "run configurations")
    snapshot = store.manifest.model_copy(
        update={
            "run_ids": (*store.manifest.run_ids, run_id),
            "settings": {
                **settings,
                "run_configurations": {**configurations, run_id: configuration},
            },
        }
    )
    evidence = _calculate(snapshot, run_id, input_data, canonical_import, policy, scoring)
    return _publish(store, snapshot, evidence)


def _publish(store, snapshot, evidence):
    root, run_id = store.root, str(evidence.run_id)
    artifact_id = f"validation-{run_id}"
    locator = f"validation-runs/{run_id}/evidence.json"
    payload = evidence.model_dump_json(indent=2).encode("utf-8")
    runs = _mapping(snapshot.settings.get("validation_runs", {}), "validation run history")
    descriptor = {"artifact_id": artifact_id, "sha256": sha256(payload).hexdigest()}
    updated = snapshot.model_copy(
        update={
            "artifacts": (
                *snapshot.artifacts,
                ArtifactReference(
                    artifact_id=artifact_id,
                    kind="validation_run",
                    locator=locator,
                    run_id=run_id,
                ),
            ),
            "settings": {
                **snapshot.model_dump(mode="json")["settings"],
                "validation_runs": {**runs, run_id: descriptor},
                "selected_run_id": run_id,
            },
        }
    )
    destination = root / locator
    _require_unchanged_project(store)
    _safe_project_root(destination.parent, must_exist=False)
    destination.parent.mkdir(parents=True, exist_ok=False)
    _safe_project_root(destination.parent, must_exist=True)
    write_report_bytes(destination, payload, suffix=".json")
    _require_unchanged_project(store)
    saved = store.save(updated)
    return _outcome(ProjectSession(root, saved), evidence)


def _require_unchanged_project(store):
    if ProjectStore.open(store.root).manifest != store.manifest:
        raise ValueError("Project changed during validation; retry with the current project state.")


def reopen_validation_run(project_root: Path, run_id: str | None = None) -> ValidationRunOutcome:
    """Verify bytes and exact project/run identity before restoring typed evidence."""
    store, evidence = _read_validation_evidence(project_root, run_id)
    return _outcome(ProjectSession(store.root, store.manifest), evidence)


def _read_validation_evidence(project_root, run_id):
    root = _safe_project_root(project_root, must_exist=True)
    store = ProjectStore.open(root)
    selected = run_id or store.manifest.settings.get("selected_run_id")
    if not isinstance(selected, str) or selected not in store.manifest.run_ids:
        raise ValueError("No persisted validation run is selected.")
    runs = _mapping(store.manifest.settings.get("validation_runs", {}), "validation run history")
    descriptor = _mapping(runs.get(selected), "validation run descriptor")
    artifact_id, digest = descriptor.get("artifact_id"), descriptor.get("sha256")
    if not isinstance(artifact_id, str) or not isinstance(digest, str):
        raise ValueError("Validation run integrity descriptor is invalid.")
    reference = next(
        (item for item in store.manifest.artifacts if item.artifact_id == artifact_id), None
    )
    if reference is None or reference.run_id != selected or reference.kind != "validation_run":
        raise ValueError("Validation run artifact binding is invalid.")
    path = store.resolve_artifact(artifact_id)
    _safe_project_root(path.parent, must_exist=True)
    if path.is_symlink():
        raise ValueError("Validation run artifact must not be a symbolic link.")
    payload = path.read_bytes()
    if not compare_digest(sha256(payload).hexdigest(), digest):
        raise ValueError("Validation run artifact integrity check failed.")
    evidence = _RunEvidence.model_validate_json(payload)
    if (
        evidence.project_id != store.manifest.metadata.project_id
        or str(evidence.run_id) != selected
    ):
        raise ValueError("Validation evidence belongs to another project or run.")
    return store, evidence


def revise_validation_threshold(
    expected_session: ProjectSession, run_id: str, threshold: ThresholdResult
) -> ValidationRunOutcome:
    """Persist a new classification revision; retain the original ranking and run bytes."""
    store, previous = _read_validation_evidence(expected_session.root, run_id)
    if store.manifest != expected_session.manifest:
        raise ValueError("Project changed before threshold revision; reload the selected run.")
    selected = ThresholdResult.model_validate(threshold.model_dump(mode="json"))
    if selected.roc_result != previous.workspace_command.roc_result:
        raise ValueError("Threshold must reference the selected run's exact ROC evidence.")
    revision_id = str(uuid4())
    settings = store.manifest.model_dump(mode="json")["settings"]
    configurations = _mapping(settings.get("run_configurations", {}), "run configurations")
    configuration = _mapping(configurations.get(run_id), "source run configuration")
    snapshot = store.manifest.model_copy(
        update={
            "run_ids": (*store.manifest.run_ids, revision_id),
            "settings": {
                **settings,
                "run_configurations": {
                    **configurations,
                    revision_id: {
                        **configuration,
                        "parent_run_id": run_id,
                        "revision_kind": "classification_threshold",
                        "threshold_mode": selected.mode.value,
                        "threshold": selected.threshold,
                    },
                },
            },
        }
    )
    command = previous.workspace_command.model_copy(
        update={
            "threshold_result": selected,
            "classification_result": selected.metrics,
        }
    )
    workbook = previous.workbook.model_copy(
        update={
            "project": snapshot,
            "thresholds": (selected,),
            "validation_warnings": selected.metrics.warnings,
        }
    )
    report = _revised_report(previous.report, revision_id, run_id, command)
    evidence = previous.model_copy(
        update={
            "run_id": revision_id,
            "workspace_command": command,
            "workbook": workbook,
            "methods": _methods(
                snapshot, command.input_data, previous.imported, command, previous.auc_interval
            ),
            "report": report,
        }
    )
    return _publish(store, snapshot, evidence)


def _revised_report(report, revision_id, parent_run_id, command):
    if report is None:
        return None
    retained = tuple(
        item
        for item in report.provenance_summary
        if item.provenance_id != "run-id" and not item.provenance_id.startswith("classification-")
    )
    threshold = command.threshold_result
    metrics = threshold.metrics
    values = (
        ("run-id", "Run ID", revision_id),
        ("classification-parent", "Previous analysis run", parent_run_id),
        ("classification-mode", "Threshold selection mode", threshold.mode.value),
        ("classification-threshold", "Selected score threshold", str(threshold.threshold)),
        *(
            (f"classification-{name}", label, str(getattr(metrics, name)))
            for name, label in (
                ("tp", "True positives"),
                ("fp", "False positives"),
                ("tn", "True negatives"),
                ("fn", "False negatives"),
                ("sensitivity", "Sensitivity"),
                ("specificity", "Specificity"),
                ("precision", "Precision"),
                ("negative_predictive_value", "Negative predictive value"),
                ("accuracy", "Accuracy"),
                ("balanced_accuracy", "Balanced accuracy"),
                ("f1", "F1"),
                ("matthews_correlation_coefficient", "Matthews correlation coefficient"),
            )
        ),
    )
    return report.model_copy(
        update={
            "report_id": f"validation-{revision_id}",
            "warnings": _report_warnings(command),
            "provenance_summary": (
                *retained,
                *(
                    ReportProvenanceItem(
                        provenance_id=key,
                        label=label,
                        value="Unavailable" if value == "None" else value,
                    )
                    for key, label, value in values
                ),
            ),
        }
    )


def _validation_input(imported, policy):
    if policy.analysis_unit is not AggregationUnit.PARENT:
        raise ValueError(
            "Validation requires parent-molecule aggregation; microspecies is unsupported."
        )
    if isinstance(imported, ValidationInput):
        validated = ValidationInput.model_validate(imported.model_dump(mode="json"))
        if any(sample.source_result.aggregation_policy != policy for sample in validated.samples):
            raise ValueError("Input evidence does not match the explicit aggregation policy.")
        return validated, None
    if not isinstance(imported, PharmacophoreImportResult):
        raise TypeError("A canonical PharmacophoreImportResult or ValidationInput is required.")
    canonical = PharmacophoreImportResult.model_validate(imported.model_dump(mode="json"))
    if canonical.issues:
        raise ValueError(
            "Resolve all import issues before validation; source rows cannot be dropped."
        )
    collapsed = collapse_to_parent(canonical.observations, policy)
    return ValidationInput.from_parent_results(collapsed), canonical


def _calculate(manifest, run_id, input_data, imported, policy, scoring):
    limitations = []
    roc = pr = enrichment = bedroc = bootstrap = interval = None
    try:
        roc = run_roc_analysis(input_data)
    except InsufficientRankingDataError as exc:
        limitations.append(str(exc))
    if roc is not None:
        pr = run_pr_analysis(input_data)
        enrichment = calculate_enrichment(input_data)
        bedroc = calculate_bedroc(input_data, scoring.bedroc_alpha)
        bootstrap = bootstrap_metrics(
            input_data,
            seed=scoring.bootstrap_seed,
            replicates=scoring.bootstrap_replicates,
            bedroc_alpha=scoring.bedroc_alpha,
        )
        try:
            interval = auc_confidence_interval(input_data)
        except DeLongInputError as exc:
            limitations.append(f"DeLong confidence interval unavailable: {exc}")
    classification = classify_by_hit_status(input_data)
    command = ValidationWorkspaceCommand(
        input_data=input_data,
        roc_result=roc,
        pr_result=pr,
        enrichment_result=enrichment,
        bedroc_result=bedroc,
        robustness_result=bootstrap,
        classification_result=classification,
    )
    methods = _methods(manifest, input_data, imported, command, interval)
    specification = (
        get_plot_preset(PlotPresetId.PUBLICATION_SINGLE_COLUMN, PlotType.ROC) if roc else None
    )
    report = _report(manifest, run_id, command, interval, specification) if interval else None
    workbook = WorkbookAnalysis(
        project=manifest,
        validation_input=input_data,
        roc=roc,
        pr=pr,
        enrichment=enrichment,
        bootstrap=bootstrap,
        validation_warnings=classification.warnings,
    )
    return _RunEvidence(
        project_id=manifest.metadata.project_id,
        run_id=run_id,
        aggregation_policy=policy,
        scoring_policy=scoring,
        imported=imported,
        workspace_command=command,
        auc_interval=interval,
        report=report,
        methods=methods,
        workbook=workbook,
        plot_specification=specification,
        limitations=tuple(limitations),
    )


def _methods(manifest, input_data, imported, command, interval):
    provenance = (
        imported.provenance
        if imported
        else input_data.samples[0].source_result.selected_source_provenance
    )
    bootstrap = command.robustness_result
    return MethodsTextProject(
        title=f"{manifest.metadata.name} validation methods",
        pharmacophore_results=ImportedPharmacophoreMethods(
            source_software=provenance.adapter_name, adapter=provenance.adapter_name
        ),
        roc=RocMethods(delong_confidence_level=interval.confidence_level if interval else None)
        if command.roc_result
        else None,
        enrichment=EnrichmentMethods(
            ef_percentages=(1, 2, 5, 10), bedroc_alpha=command.bedroc_result.alpha
        )
        if command.enrichment_result
        else None,
        bootstrap=BootstrapMethods(
            replicates=bootstrap.replicates,
            master_seed=bootstrap.seed,
            confidence_level=bootstrap.confidence_level,
        )
        if bootstrap
        else None,
        threshold=command.threshold_result,
    )


def _report_warnings(command):
    warnings = tuple(
        dict.fromkeys(
            (warning.code.value, warning.message)
            for result in (
                command.roc_result,
                command.pr_result,
                command.enrichment_result,
                command.bedroc_result,
                command.classification_result,
            )
            for warning in result.warnings
        )
    )
    return tuple(
        WarningEvidence(evidence_id=f"warning-{index}", code=code, message=message)
        for index, (code, message) in enumerate(warnings)
    )


def _report(manifest, run_id, command, interval, specification):
    source = PlotSource.roc(command.roc_result)
    preview = PlotApplicationService().preview_plot(PlotPreviewCommand(source, specification))
    input_data = command.input_data
    return ReportModel(
        report_id=f"validation-{run_id}",
        title=f"{manifest.metadata.name} validation",
        project_name=manifest.metadata.name,
        author_name=manifest.metadata.inventor or "Unspecified",
        affiliation=manifest.metadata.affiliation or "Unspecified",
        software_version=manifest.application_version,
        methodological_reference=(
            "DeLong et al. (1988), Biometrics 44:837-845; "
            "parent-level ROC-AUC with a 95% normal confidence interval."
        ),
        class_counts=ClassCountEvidence(
            evidence_id="class-counts",
            active_count=interval.positive_count,
            decoy_count=interval.negative_count,
            total_count=interval.positive_count + interval.negative_count,
            active_fraction=interval.positive_count
            / (interval.positive_count + interval.negative_count),
        ),
        roc_auc_ci=IntervalEvidence(
            evidence_id="roc-ci95",
            metric_id="pharmvalidate.metric.roc_auc_ci95.v1",
            display_label="ROC-AUC 95% CI",
            point_estimate=interval.auc,
            lower=interval.lower_ci,
            upper=interval.upper_ci,
        ),
        warnings=_report_warnings(command),
        provenance_summary=(
            ReportProvenanceItem(
                provenance_id="project-id",
                label="Project ID",
                value=str(manifest.metadata.project_id),
            ),
            ReportProvenanceItem(provenance_id="run-id", label="Run ID", value=run_id),
            ReportProvenanceItem(
                provenance_id="input-sha256",
                label="Input evidence SHA256",
                value=input_data.input_evidence_sha256,
            ),
            ReportProvenanceItem(
                provenance_id="score-direction",
                label="Score direction",
                value=input_data.score_direction.value,
            ),
        ),
        plots=(
            ReportImage(
                image_id="roc",
                media_type="image/png",
                base64_data=b64encode(preview.png_bytes).decode("ascii"),
                alt_text="Calculated ROC curve",
                caption="ROC from the persisted parent-level validation evidence.",
            ),
        ),
    )


def _outcome(session, evidence):
    project_id, run_id = evidence.project_id, str(evidence.run_id)
    binding = ReportEvidenceBinding(
        project_id=project_id,
        run_id=run_id,
        report=EvidenceEnvelope(project_id, run_id, evidence.report) if evidence.report else None,
        workbook=EvidenceEnvelope(project_id, run_id, evidence.workbook),
        methods=EvidenceEnvelope(project_id, run_id, evidence.methods),
    )
    roc = evidence.workspace_command.roc_result
    return ValidationRunOutcome(
        session=session,
        run_id=run_id,
        workspace_command=evidence.workspace_command,
        plot_source=PlotSource.roc(roc) if roc else None,
        plot_specification=evidence.plot_specification,
        report_binding=binding,
        workbook=evidence.workbook,
        methods=evidence.methods,
        report=evidence.report,
        auc_interval=evidence.auc_interval,
        limitations=evidence.limitations,
    )


def _mapping(value: object, label: str) -> dict[str, object]:
    if not isinstance(value, Mapping) or any(not isinstance(key, str) for key in value):
        raise ValueError(f"Invalid {label}.")
    return dict(value)
