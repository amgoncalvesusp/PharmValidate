"""Portable ReportLab PDF rendering for validated scientific reports."""

from __future__ import annotations

import base64
import html
import os
import threading
from io import BytesIO
from pathlib import Path
from typing import Any

from matplotlib import get_data_path
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    Image,
    LongTable,
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from .html import (
    ReportExportError,
    report_context,
    validate_report,
    write_report_bytes,
)
from .models import ReportModel

MAX_PDF_BYTES = 25_000_000
_FONT_LOCK = threading.Lock()
_FONT_REGULAR = "PharmValidateDejaVuSans"
_FONT_BOLD = "PharmValidateDejaVuSansBold"


def export_pdf_report(
    report: ReportModel,
    destination: str | os.PathLike[str],
    *,
    include_full_provenance: bool = True,
) -> Path:
    """Render and atomically publish a PDF, refusing existing destinations."""

    validated = validate_report(report)
    context = report_context(validated, include_full_provenance=include_full_provenance)
    payload = _build_pdf_bytes(context)
    if len(payload) > MAX_PDF_BYTES:
        raise ReportExportError("The PDF report exceeds the configured byte limit.")
    return write_report_bytes(destination, payload, suffix=".pdf")


def _build_pdf_bytes(context: dict[str, Any]) -> bytes:
    _register_fonts()
    output = BytesIO()
    document = SimpleDocTemplate(
        output,
        pagesize=A4,
        rightMargin=18 * mm,
        leftMargin=18 * mm,
        topMargin=18 * mm,
        bottomMargin=18 * mm,
        title=str(context["report"].title),
        author=str(context["report"].author_name),
        subject="PharmValidate scientific validation report",
        creator=f"PharmValidate {context['report'].software_version}",
        pageCompression=1,
    )
    story = _build_story(context)
    try:
        document.build(story, onFirstPage=_decorate_page, onLaterPages=_decorate_page)
    except Exception as exc:
        raise ReportExportError("The PDF backend could not render the report.") from exc
    return output.getvalue()


def _build_story(context: dict[str, Any]) -> list[Any]:
    styles = _styles()
    report = context["report"]
    story: list[Any] = [
        Paragraph(_safe(report.title), styles["Title"]),
        Spacer(1, 4 * mm),
        _metadata_table(report, styles),
    ]
    story.extend(_dataset_and_auc(context, styles))
    story.extend(_warning_flowables(context["warnings"], styles))
    story.extend(_plot_flowables(context["plots"], styles))
    story.extend(_methods_flowables(report, styles))
    story.extend(_provenance_summary(context["provenance_summary"], styles))
    if context["include_full_provenance"]:
        story.extend(_full_provenance(context["full_provenance"], styles))
    return story


def _metadata_table(report: ReportModel, styles: dict[str, ParagraphStyle]) -> Table:
    rows = [
        (_paragraph("Project", styles["Body"]), _paragraph(report.project_name, styles["Body"])),
        (_paragraph("Author", styles["Body"]), _paragraph(report.author_name, styles["Body"])),
        (_paragraph("Affiliation", styles["Body"]), _paragraph(report.affiliation, styles["Body"])),
        (
            _paragraph("Software version", styles["Body"]),
            _paragraph(report.software_version, styles["Body"]),
        ),
    ]
    table = Table(rows, colWidths=(42 * mm, 116 * mm), hAlign="LEFT")
    table.setStyle(_grid_style(header=False))
    return table


def _dataset_and_auc(context: dict[str, Any], styles: dict[str, ParagraphStyle]) -> list[Any]:
    counts = context["counts"]
    auc = context["auc"]
    count_rows = [
        [_paragraph(item, styles["Body"]) for item in ("Class", "Count")],
        [_paragraph("Actives", styles["Body"]), str(counts.active_count)],
        [_paragraph("Decoys", styles["Body"]), str(counts.decoy_count)],
        [_paragraph("Total", styles["Body"]), str(counts.total_count)],
        [_paragraph("Active fraction", styles["Body"]), f"{counts.active_fraction:.3f}"],
    ]
    table = Table(count_rows, colWidths=(80 * mm, 45 * mm), repeatRows=1, hAlign="LEFT")
    table.setStyle(_grid_style(header=True))
    return [
        _heading("Dataset counts", styles),
        table,
        _heading("ROC performance", styles),
        _paragraph(
            f"ROC-AUC: {auc.point_estimate:.3f} (95% CI {auc.lower:.3f}–{auc.upper:.3f}).",
            styles["Body"],
        ),
    ]


def _warning_flowables(warnings: tuple[Any, ...], styles: dict[str, ParagraphStyle]) -> list[Any]:
    flowables: list[Any] = [_heading("Warnings", styles)]
    if not warnings:
        flowables.append(_paragraph("No scientific warnings were recorded.", styles["Body"]))
        return flowables
    for warning in warnings:
        flowables.append(_paragraph(f"{warning.code}: {warning.message}", styles["Warning"]))
    return flowables


def _plot_flowables(plots: list[dict[str, str]], styles: dict[str, ParagraphStyle]) -> list[Any]:
    flowables: list[Any] = [_heading("Generated plots", styles)]
    for plot in plots:
        image = Image(BytesIO(base64.b64decode(plot["png_base64"])), width=150 * mm, height=75 * mm)
        image.hAlign = "CENTER"
        flowables.extend([image, _paragraph(plot["caption"], styles["Caption"]), Spacer(1, 3 * mm)])
    return flowables


def _methods_flowables(report: ReportModel, styles: dict[str, ParagraphStyle]) -> list[Any]:
    return [
        _heading("Methodological reference", styles),
        _paragraph(report.methodological_reference, styles["Body"]),
    ]


def _provenance_summary(items: tuple[Any, ...], styles: dict[str, ParagraphStyle]) -> list[Any]:
    rows = [[_paragraph("Item", styles["Body"]), _paragraph("Value", styles["Body"])]]
    rows.extend(
        [_paragraph(item.label, styles["Body"]), _paragraph(item.value, styles["Body"])]
        for item in items
    )
    table = LongTable(rows, colWidths=(52 * mm, 106 * mm), repeatRows=1, hAlign="LEFT")
    table.setStyle(_grid_style(header=True))
    return [_heading("Provenance summary", styles), table]


def _full_provenance(items: tuple[Any, ...], styles: dict[str, ParagraphStyle]) -> list[Any]:
    flowables: list[Any] = [PageBreak(), _heading("Full provenance appendix", styles)]
    if not items:
        flowables.append(
            _paragraph("No additional provenance records were supplied.", styles["Body"])
        )
        return flowables
    rows = [
        [_paragraph(label, styles["Body"]) for label in ("ID", "Item", "Value")],
        *[
            [
                _paragraph(item.provenance_id, styles["Small"]),
                _paragraph(item.label, styles["Small"]),
                _paragraph(item.value, styles["Small"]),
            ]
            for item in items
        ],
    ]
    table = LongTable(rows, colWidths=(42 * mm, 48 * mm, 68 * mm), repeatRows=1, hAlign="LEFT")
    table.setStyle(_grid_style(header=True))
    flowables.append(table)
    return flowables


def _styles() -> dict[str, ParagraphStyle]:
    sample = getSampleStyleSheet()
    return {
        "Title": ParagraphStyle(
            "PharmValidateTitle",
            parent=sample["Title"],
            fontName=_FONT_BOLD,
            fontSize=18,
            leading=22,
            textColor=colors.HexColor("#185F84"),
            alignment=TA_CENTER,
        ),
        "Heading": ParagraphStyle(
            "PharmValidateHeading",
            parent=sample["Heading2"],
            fontName=_FONT_BOLD,
            textColor=colors.HexColor("#185F84"),
            spaceBefore=10,
            spaceAfter=6,
        ),
        "Body": ParagraphStyle(
            "PharmValidateBody", parent=sample["BodyText"], fontName=_FONT_REGULAR
        ),
        "Small": ParagraphStyle(
            "PharmValidateSmall",
            parent=sample["BodyText"],
            fontName=_FONT_REGULAR,
            fontSize=7,
            leading=9,
        ),
        "Warning": ParagraphStyle(
            "PharmValidateWarning",
            parent=sample["BodyText"],
            fontName=_FONT_REGULAR,
            leftIndent=6,
            borderColor=colors.HexColor("#B36B00"),
            borderWidth=1,
            borderPadding=5,
        ),
        "Caption": ParagraphStyle(
            "PharmValidateCaption",
            parent=sample["BodyText"],
            fontName=_FONT_REGULAR,
            fontSize=8,
            alignment=TA_CENTER,
        ),
    }


def _grid_style(*, header: bool) -> TableStyle:
    commands: list[tuple[Any, ...]] = [
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#BFD1DC")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 5),
        ("RIGHTPADDING", (0, 0), (-1, -1), 5),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]
    if header:
        commands.extend(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#185F84")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ]
        )
    return TableStyle(commands)


def _register_fonts() -> None:
    with _FONT_LOCK:
        if _FONT_REGULAR in pdfmetrics.getRegisteredFontNames():
            return
        font_root = Path(get_data_path()) / "fonts" / "ttf"
        try:
            pdfmetrics.registerFont(TTFont(_FONT_REGULAR, font_root / "DejaVuSans.ttf"))
            pdfmetrics.registerFont(TTFont(_FONT_BOLD, font_root / "DejaVuSans-Bold.ttf"))
            pdfmetrics.registerFontFamily(
                "PharmValidateDejaVuSans",
                normal=_FONT_REGULAR,
                bold=_FONT_BOLD,
                italic=_FONT_REGULAR,
                boldItalic=_FONT_BOLD,
            )
        except Exception as exc:
            raise ReportExportError("The bundled Unicode report font is unavailable.") from exc


def _decorate_page(canvas: Any, document: Any) -> None:
    canvas.saveState()
    canvas.setFont(_FONT_REGULAR, 7)
    canvas.setFillColor(colors.HexColor("#526574"))
    canvas.drawString(18 * mm, 10 * mm, "PharmValidate scientific report")
    canvas.drawRightString(A4[0] - 18 * mm, 10 * mm, f"Page {document.page}")
    canvas.restoreState()


def _heading(value: str, styles: dict[str, ParagraphStyle]) -> Paragraph:
    return Paragraph(_safe(value), styles["Heading"])


def _paragraph(value: str, style: ParagraphStyle) -> Paragraph:
    return Paragraph(_safe(str(value)), style)


def _safe(value: str) -> str:
    return html.escape(str(value), quote=True)


__all__ = ["export_pdf_report"]
