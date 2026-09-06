from __future__ import annotations

import base64
import json
import os
import re
import socket
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image
from pydantic import ValidationError
from pypdf import PdfReader

from pharmvalidate.reports import (
    ClassCountEvidence,
    IntervalEvidence,
    ReportImage,
    ReportModel,
    ReportProvenanceItem,
    WarningEvidence,
    export_html_report,
    export_pdf_report,
    export_report_provenance,
    render_report_html,
)
from pharmvalidate.reports.html import ReportExportError


def _image_payload(image_format: str = "PNG") -> str:
    stream = BytesIO()
    Image.new("RGB", (96, 48), color=(24, 95, 132)).save(stream, format=image_format)
    return base64.b64encode(stream.getvalue()).decode("ascii")


def _report(*, image_format: str = "PNG", full_rows: int = 2) -> ReportModel:
    media_type = "image/png" if image_format == "PNG" else "image/tiff"
    return ReportModel(
        report_id="report.validation.v1",
        title="Validação α/β — Adriano Marques Gonçalves <script>alert(1)</script>",
        project_name="PharmValidate UNIARA",
        author_name="Adriano Marques Gonçalves",
        affiliation="UNIARA",
        software_version="0.1.0",
        methodological_reference=(
            "Batista, Gonçalves & Nascimento-Júnior (2022), methodological foundation."
        ),
        class_counts=ClassCountEvidence(
            evidence_id="dataset.counts",
            active_count=20,
            decoy_count=80,
            total_count=100,
            active_fraction=0.2,
        ),
        roc_auc_ci=IntervalEvidence(
            evidence_id="roc.interval",
            metric_id="pharmvalidate.metric.roc_auc_ci95.v1",
            display_label="ROC-AUC 95% CI",
            point_estimate=0.82,
            lower=0.74,
            upper=0.90,
        ),
        warnings=(
            WarningEvidence(
                evidence_id="warning.imbalance",
                code="CLASS_IMBALANCE",
                message="Review class imbalance before publication.",
            ),
        ),
        provenance_summary=(
            ReportProvenanceItem(
                provenance_id="prov.dataset",
                label="Dataset SHA-256",
                value="a" * 64,
            ),
        ),
        full_provenance=tuple(
            ReportProvenanceItem(
                provenance_id=f"prov.full.{index}",
                label=f"Processing step {index}",
                value=f"offline deterministic evidence {index}",
            )
            for index in range(full_rows)
        ),
        plots=(
            ReportImage(
                image_id="plot.roc",
                media_type=media_type,
                base64_data=_image_payload(image_format),
                alt_text="ROC curve α/β",
                caption="ROC curve generated offline.",
            ),
        ),
    )


def test_report_model_is_frozen_and_copy_revalidates_nested_values() -> None:
    report = _report()

    with pytest.raises(ValidationError):
        report.model_copy(update={"software_version": "x" * 129})
    with pytest.raises(ValidationError):
        report.roc_auc_ci.model_copy(update={"point_estimate": float("nan")})
    with pytest.raises(ValidationError):
        report.title = "changed"  # type: ignore[misc]


def test_html_is_self_contained_escaped_and_contains_required_semantics() -> None:
    html = render_report_html(_report(), include_full_provenance=True)

    required = (
        "20",
        "80",
        "100",
        "0.820",
        "0.740",
        "0.900",
        "CLASS_IMBALANCE",
        "0.1.0",
        "Batista, Gonçalves &amp; Nascimento-Júnior (2022)",
        "Dataset SHA-256",
        "Processing step 1",
        "data:image/png;base64,",
        "Validação α/β",
    )
    assert all(marker in html for marker in required)
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert not re.search(r"(?:src|href)\s*=\s*['\"]https?://", html, re.IGNORECASE)
    assert not re.search(r"url\s*\(\s*['\"]?https?://", html, re.IGNORECASE)


def test_tiff_is_validated_and_normalized_to_embedded_png() -> None:
    html = render_report_html(_report(image_format="TIFF"))

    assert "data:image/png;base64," in html
    assert "data:image/tiff" not in html


def test_renderers_complete_offline_without_network_access(tmp_path: Path, monkeypatch) -> None:
    def reject_network(*args, **kwargs):
        del args, kwargs
        raise AssertionError("Report rendering attempted network access.")

    monkeypatch.setattr(socket, "create_connection", reject_network)

    assert "data:image/png;base64," in render_report_html(_report())
    assert export_pdf_report(_report(), tmp_path / "offline.pdf").is_file()


def test_full_provenance_can_be_excluded_but_exported_separately(tmp_path: Path) -> None:
    report = _report()
    html = render_report_html(report, include_full_provenance=False)
    provenance_path = export_report_provenance(report, tmp_path / "provenance.json")

    assert "Processing step 1" not in html
    assert "Dataset SHA-256" in html
    payload = json.loads(provenance_path.read_text(encoding="utf-8"))
    assert payload["report_id"] == "report.validation.v1"
    assert payload["full_provenance"][1]["label"] == "Processing step 1"


def test_html_and_pdf_exports_refuse_overwrite_and_use_exact_extensions(tmp_path: Path) -> None:
    report = _report()
    html_path = export_html_report(report, tmp_path / "report.html")
    pdf_path = export_pdf_report(report, tmp_path / "report.pdf")

    assert html_path.read_bytes().startswith(b"<!doctype html>")
    assert pdf_path.read_bytes().startswith(b"%PDF-")
    with pytest.raises(ReportExportError):
        export_html_report(report, html_path)
    with pytest.raises(ReportExportError):
        export_pdf_report(report, pdf_path)
    with pytest.raises(ReportExportError):
        export_html_report(report, tmp_path / "report.htm")
    with pytest.raises(ReportExportError):
        export_pdf_report(report, tmp_path / "report.txt")


def test_atomic_publication_preserves_racing_destination_and_cleans_owned_temp(
    tmp_path: Path, monkeypatch
) -> None:
    import pharmvalidate.reports.html as html_module

    destination = tmp_path / "racing.html"

    def racing_link(source, target, **kwargs):
        del source
        directory = kwargs.get("dst_dir_fd")
        if directory is None:
            Path(target).write_text("other process", encoding="utf-8")
        else:
            descriptor = os.open(
                target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory
            )
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                stream.write("other process")
        raise FileExistsError

    monkeypatch.setattr(html_module.os, "link", racing_link)

    with pytest.raises(ReportExportError, match="already exists"):
        export_html_report(_report(), destination)
    assert destination.read_text(encoding="utf-8") == "other process"
    assert not tuple(tmp_path.glob(".racing.html.*.tmp"))


def test_instrumented_link_keeps_native_descriptor_capability(monkeypatch) -> None:
    import pharmvalidate.reports.html as html_module

    operations = (
        html_module.os.open,
        html_module.os.link,
        html_module.os.stat,
        html_module.os.unlink,
    )
    monkeypatch.setattr(html_module.os, "supports_dir_fd", set(operations))
    monkeypatch.setattr(html_module.os, "link", lambda *args, **kwargs: None)
    assert html_module._descriptor_publication_supported()


def test_parent_swap_cannot_redirect_publication_or_leave_owned_files(
    tmp_path: Path, monkeypatch
) -> None:
    import pharmvalidate.reports.html as html_module

    parent = tmp_path / "reports"
    moved_parent = tmp_path / "reports-moved"
    parent.mkdir()
    real_link = html_module.os.link

    def swapping_link(source, target, **kwargs):
        parent.rename(moved_parent)
        parent.mkdir()
        if kwargs.get("src_dir_fd") is not None:
            return real_link(source, target, **kwargs)
        return real_link(
            moved_parent / Path(source).name,
            parent / Path(target).name,
            follow_symlinks=kwargs.get("follow_symlinks", True),
        )

    monkeypatch.setattr(html_module.os, "link", swapping_link)

    with pytest.raises(ReportExportError):
        export_html_report(_report(), parent / "report.html")
    assert not (parent / "report.html").exists()
    assert not (moved_parent / "report.html").exists()
    assert not tuple(parent.glob(".report.html.*.tmp"))
    assert not tuple(moved_parent.glob(".report.html.*.tmp"))


def test_pdf_is_multipage_and_semantically_equivalent_when_extractor_available(
    tmp_path: Path,
) -> None:
    report = _report(full_rows=160)
    output = export_pdf_report(report, tmp_path / "long-report.pdf")
    reader = PdfReader(output)
    text = "\n".join(page.extract_text() or "" for page in reader.pages)

    assert len(reader.pages) >= 2
    for marker in (
        "PharmValidate UNIARA",
        "Adriano Marques Gonçalves",
        "20",
        "80",
        "0.200",
        "0.820",
        "0.740",
        "0.900",
        "CLASS_IMBALANCE",
        "Batista, Gonçalves & Nascimento-Júnior (2022)",
        "Validação α/β",
        "Processing step 159",
    ):
        assert marker in text


def test_malformed_oversized_and_svg_images_are_rejected(monkeypatch) -> None:
    report = _report()
    broken_image = report.plots[0].model_copy(
        update={"base64_data": base64.b64encode(b"\x89PNG\r\n\x1a\ntruncated").decode("ascii")}
    )
    broken = report.model_copy(update={"plots": (broken_image,)})
    with pytest.raises(ReportExportError, match="image") as malformed_error:
        render_report_html(broken)
    assert "truncated" not in str(malformed_error.value)

    import pharmvalidate.reports.html as html_module

    monkeypatch.setattr(html_module, "MAX_IMAGE_BYTES", 16)
    with pytest.raises(ReportExportError, match="image"):
        render_report_html(report)

    with pytest.raises(ValidationError):
        report.plots[0].model_copy(update={"media_type": "image/svg+xml"})
    with pytest.raises(ValidationError):
        report.plots[0].model_copy(update={"base64_data": "https://example.invalid/plot.png"})


def test_report_limits_and_construct_bypass_are_revalidated() -> None:
    report = _report()
    with pytest.raises(ValidationError):
        report.model_copy(update={"full_provenance": report.full_provenance * 600})

    bypassed = ReportModel.model_construct(**{**report.__dict__, "title": "sensitive" * 1000})
    with pytest.raises(ReportExportError):
        render_report_html(bypassed)


def test_destinations_reject_parent_traversal_and_symlinks(tmp_path: Path) -> None:
    report = _report()
    nested = tmp_path / "nested"
    nested.mkdir()
    with pytest.raises(ReportExportError):
        export_html_report(report, nested / ".." / "report.html")

    target = tmp_path / "target"
    target.mkdir()
    link = tmp_path / "linked"
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip("Directory symlinks are not available on this Windows host.")
    with pytest.raises(ReportExportError):
        export_pdf_report(report, link / "report.pdf")


def test_destination_rejects_parent_reported_as_reparse_point(tmp_path: Path, monkeypatch) -> None:
    original = Path.is_symlink

    def report_parent_as_reparse(path: Path) -> bool:
        return path == tmp_path or original(path)

    monkeypatch.setattr(Path, "is_symlink", report_parent_as_reparse)

    with pytest.raises(ReportExportError, match="unsafe"):
        export_html_report(_report(), tmp_path / "report.html")
