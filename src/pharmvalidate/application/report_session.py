"""Lazy report sessions with explicit provenance for every scientific payload."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import UUID

if TYPE_CHECKING:
    from pharmvalidate.application.project_lifecycle import (
        ProjectSession,
        ReportExportCommand,
        ReportExportInputs,
    )
    from pharmvalidate.projects import ProjectManifest
    from pharmvalidate.reports import MethodsTextProject, ReportModel, WorkbookAnalysis


@dataclass(frozen=True, slots=True)
class EvidenceEnvelope[T]:
    """Producer-assigned origin travels with a payload, independently of selection."""

    project_id: UUID
    run_id: str
    payload: T

    def __post_init__(self) -> None:
        _validate_origin(self.project_id, self.run_id)


@dataclass(frozen=True, slots=True)
class ReportEvidenceBinding:
    project_id: UUID
    run_id: str
    report: EvidenceEnvelope[ReportModel] | None = None
    methods: EvidenceEnvelope[MethodsTextProject] | None = None
    workbook: EvidenceEnvelope[ProjectManifest | WorkbookAnalysis] | None = None

    def __post_init__(self) -> None:
        from pharmvalidate.projects import ProjectManifest
        from pharmvalidate.reports import MethodsTextProject, ReportModel, WorkbookAnalysis

        _validate_origin(self.project_id, self.run_id)
        for envelope, expected in (
            (self.report, ReportModel),
            (self.methods, MethodsTextProject),
            (self.workbook, (ProjectManifest, WorkbookAnalysis)),
        ):
            if envelope is None:
                continue
            if not isinstance(envelope, EvidenceEnvelope):
                raise TypeError("Scientific evidence requires a typed provenance envelope.")
            if (envelope.project_id, envelope.run_id) != (self.project_id, self.run_id):
                raise ValueError(
                    "Scientific evidence envelope has a different project/run context."
                )
            if not isinstance(envelope.payload, expected):
                raise TypeError("Scientific evidence envelope contains the wrong payload type.")
        # The existing boundary independently validates workbook manifest identity.
        self.export_inputs()

    def export_inputs(self) -> ReportExportInputs:
        from pharmvalidate.application.project_lifecycle import ReportExportInputs

        return ReportExportInputs(
            project_id=self.project_id,
            run_id=self.run_id,
            report=None if self.report is None else self.report.payload,
            methods=None if self.methods is None else self.methods.payload,
            workbook=None if self.workbook is None else self.workbook.payload,
        )


class ReportSessionService:
    """Resolve current evidence at export time; construction imports no renderers."""

    def __init__(
        self,
        *,
        context_provider: Callable[[], tuple[object, str] | None] | None,
        session_provider: Callable[[], ProjectSession | None] | None = None,
        evidence_source: Callable[[ProjectSession, str], ReportEvidenceBinding | None]
        | None = None,
    ) -> None:
        self._context_provider = context_provider
        self._session_provider = session_provider
        self._evidence_source = evidence_source
        self._binding: ReportEvidenceBinding | None = None

    def bind_evidence(self, binding: ReportEvidenceBinding) -> None:
        if not isinstance(binding, ReportEvidenceBinding):
            raise TypeError("Bind a ReportEvidenceBinding with typed provenance envelopes.")
        self._require_context(binding.project_id, binding.run_id)
        self._binding = binding

    def clear_evidence(self) -> None:
        self._binding = None

    def export(self, command: ReportExportCommand) -> Path:
        from pharmvalidate.application.project_lifecycle import ReportExportService

        self._require_context(command.project_id, command.run_id)
        inputs = self._export_inputs(command)
        # Providers may load artifacts or process events: check selection again afterwards.
        self._require_context(command.project_id, command.run_id)
        return ReportExportService(inputs).export(command)

    def _export_inputs(self, command: ReportExportCommand) -> ReportExportInputs:
        from pharmvalidate.application.project_lifecycle import ReportExportInputs

        session = None if self._session_provider is None else self._session_provider()
        if session is not None:
            if (
                session.manifest.metadata.project_id != command.project_id
                or command.run_id not in session.manifest.run_ids
            ):
                raise RuntimeError("Active project session does not match report export context.")
        binding = self._binding
        if binding is not None:
            if (binding.project_id, binding.run_id) != (command.project_id, command.run_id):
                raise RuntimeError(
                    "Bound report evidence belongs to another project/run context. "
                    "Bind validated evidence for the current selection."
                )
        elif session is not None and self._evidence_source is not None:
            binding = self._evidence_source(session, command.run_id)
            if binding is not None:
                self._require_context(binding.project_id, binding.run_id)
        inputs = (
            binding.export_inputs()
            if binding is not None
            else ReportExportInputs(
                project_id=command.project_id,
                run_id=command.run_id,
                report=None,
                workbook=None,
                methods=None,
            )
        )
        if command.kind == "workbook" and inputs.workbook is None and session is not None:
            return ReportExportInputs(
                project_id=command.project_id,
                run_id=command.run_id,
                report=inputs.report,
                methods=inputs.methods,
                workbook=session.manifest,
            )
        available = {
            "pdf": inputs.report,
            "html": inputs.report,
            "methods": inputs.methods,
            "workbook": inputs.workbook,
        }
        if available[command.kind] is None:
            raise RuntimeError(
                f"No validated evidence is available for {command.kind}. "
                "Bind validated report evidence for the selected project and run."
            )
        return inputs

    def _require_context(self, project_id: UUID, run_id: str) -> None:
        context = None if self._context_provider is None else self._context_provider()
        if context is None:
            raise RuntimeError("No active project/run context is available.")
        if context != (project_id, run_id):
            raise RuntimeError("Report evidence does not match the active project/run context.")


def _validate_origin(project_id: UUID, run_id: str) -> None:
    if not isinstance(project_id, UUID):
        raise TypeError("Evidence project_id must be a UUID.")
    if not isinstance(run_id, str) or not run_id.strip() or run_id != run_id.strip():
        raise ValueError("Evidence run_id must be a nonempty canonical run ID.")


__all__ = ["EvidenceEnvelope", "ReportEvidenceBinding", "ReportSessionService"]
