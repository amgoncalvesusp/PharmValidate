from __future__ import annotations

import csv
import math
import os
from collections.abc import Sequence
from pathlib import Path

import pytest
from PIL import Image
from pydantic import ValidationError

from pharmvalidate.domain import (
    ColumnMapping,
    DatasetClass,
    DatasetSourceFormat,
    HitStatus,
    PharmacophoreObservation,
    PharmacophoreSourceProvenance,
    ResultState,
    ScoreDirection,
)
from pharmvalidate.domain.plots import (
    AxisSpecification,
    ExportFormat,
    FigureUnit,
    LineSpecification,
    LineStyle,
    PlotSpecification,
    PlotType,
    StatisticalAnnotation,
)
from pharmvalidate.domain.validation import ValidationInput
from pharmvalidate.plotting import (
    export_enrichment_data,
    export_pr_data,
    export_roc_data,
    export_score_distribution_data,
    get_plot_preset,
    render_enrichment_plot,
    render_pr_plot,
    render_roc_plot,
    render_score_distributions,
)
from pharmvalidate.validation import AggregationPolicy, collapse_to_parent
from pharmvalidate.validation.enrichment import calculate_enrichment
from pharmvalidate.validation.pr import run_pr_analysis
from pharmvalidate.validation.roc import run_roc_analysis


def _input(
    labels: Sequence[int],
    scores: Sequence[float],
    *,
    parent_prefix: str = "P",
) -> ValidationInput:
    collapsed = []
    for index, (label, score) in enumerate(zip(labels, scores, strict=True)):
        observation = PharmacophoreObservation(
            parent_molecule_id=f"{parent_prefix}-{index:03d}",
            experimental_class=DatasetClass.ACTIVE if label else DatasetClass.DECOY,
            score=score,
            hit_status=HitStatus.HIT,
            result_state=ResultState.VALID_SCORE,
            score_direction=ScoreDirection.HIGHER_IS_BETTER,
            source_provenance=PharmacophoreSourceProvenance(
                source_path="results.csv",
                source_sha256=f"{index + 1:064x}",
                source_format=DatasetSourceFormat.CSV,
                header_row=1,
                source_row_number=index + 2,
                adapter_name="plot-test",
                adapter_version="1.0.0",
                adapter_schema_version="1",
                score_direction=ScoreDirection.HIGHER_IS_BETTER,
                column_mapping=ColumnMapping(
                    molecule_id="Molecule",
                    experimental_class="Class",
                    score="Score",
                    result_state="State",
                ),
            ),
        )
        collapsed.append(collapse_to_parent([observation], AggregationPolicy())[0])
    return ValidationInput.from_parent_results(collapsed)


def _rows(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def test_roc_svg_has_editable_text_and_preserves_scientific_coordinates(tmp_path):
    import xml.etree.ElementTree as ET

    source = run_roc_analysis(_input([1, 0, 1, 0], [0.9, 0.8, 0.7, 0.2]))
    original = source.model_dump(mode="json")
    spec = get_plot_preset("publication_single_column", PlotType.ROC).model_copy(
        update={
            "export_format": "svg",
            "title": "Editable ROC",
            "font_family": "DejaVu Serif",
            "font_size": 12,
            "title_font_size": 17,
            "tick_font_size": 10,
            "grid_visible": True,
        }
    )
    path = render_roc_plot(source, spec, tmp_path / "roc.svg")
    root = ET.parse(path).getroot()
    texts = root.findall(".//{http://www.w3.org/2000/svg}text")
    assert any(element.text == "Editable ROC" for element in texts)
    assert any("17px" in element.attrib.get("style", "") for element in texts)
    assert source.model_dump(mode="json") == original


def test_typography_applied_consistently_to_figure():
    from pharmvalidate.plotting.export import create_figure, finalize_figure

    spec = get_plot_preset("publication_single_column", PlotType.ROC).model_copy(
        update={
            "title": "ROC",
            "font_family": "DejaVu Serif",
            "font_size": 12,
            "title_font_size": 17,
            "tick_font_size": 10,
            "grid_visible": True,
            "legend": {"font_size": 11},
        }
    )
    figure, axis = create_figure(spec)
    axis.plot([0, 1], [0, 1], label="Model")
    finalize_figure(figure, axis, spec)
    assert axis.title.get_fontsize() == 17
    assert axis.xaxis.label.get_fontsize() == 12
    assert axis.get_xticklabels()[0].get_fontsize() == 10
    assert axis.get_xticklabels()[0].get_fontfamily() == ["DejaVu Serif"]
    legend = axis.get_legend()
    assert legend is not None
    assert legend.get_texts()[0].get_fontsize() == 11
    assert axis.get_xgridlines()[0].get_visible()
    figure.clear()


def test_plot_specification_is_serializable_complete_and_matplotlib_independent() -> None:
    spec = PlotSpecification(
        plot_type=PlotType.ROC,
        width=8.9,
        height=7.0,
        unit=FigureUnit.CENTIMETER,
        x_axis=AxisSpecification(
            minimum=0,
            maximum=1,
            ticks=(0, 0.5, 1),
            label="False positive rate",
        ),
        y_axis=AxisSpecification(
            minimum=0,
            maximum=1,
            ticks=(0, 0.5, 1),
            label="True positive rate",
        ),
        line=LineSpecification(color="#0B5AA5", width=1.5, style=LineStyle.SOLID, alpha=0.9),
        title="ROC validation",
        font_family="DejaVu Sans",
        font_size=9,
        title_font_size=11,
        annotations=(StatisticalAnnotation(text="AUC = 1.00", x=0.62, y=0.08),),
        dpi=600,
        export_format=ExportFormat.TIFF,
    )

    restored = PlotSpecification.model_validate_json(spec.model_dump_json())

    assert restored == spec
    assert restored.model_dump(mode="json")["plot_type"] == "roc"
    assert "matplotlib" not in repr(restored).lower()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("width", 0.0),
        ("height", math.inf),
        ("dpi", 20),
        ("font_size", math.nan),
        ("background_color", "not/a/color"),
    ],
)
def test_plot_specification_rejects_invalid_numeric_and_color_inputs(
    field: str, value: object
) -> None:
    payload = get_plot_preset("publication_single_column", PlotType.ROC).model_dump(mode="json")
    payload[field] = value

    with pytest.raises(ValidationError):
        PlotSpecification.model_validate(payload)


def test_axis_and_line_boundaries_reject_invalid_ranges_ticks_and_styles() -> None:
    with pytest.raises(ValidationError, match="minimum"):
        AxisSpecification(minimum=1, maximum=0, label="x")
    with pytest.raises(ValidationError, match="increasing"):
        AxisSpecification(minimum=0, maximum=1, ticks=(0.5, 0.25), label="x")
    with pytest.raises(ValidationError, match="bounds"):
        AxisSpecification(minimum=0, maximum=1, ticks=(0, 2), label="x")
    for invalid_color in ("#xyz", "#abcde"):
        with pytest.raises(ValidationError):
            LineSpecification(color=invalid_color, width=1, style=LineStyle.SOLID, alpha=1)
    with pytest.raises(ValidationError):
        LineSpecification(color="#123456", width=-1, style=LineStyle.SOLID, alpha=1)


def test_plot_specification_rejects_resource_exhausting_raster_size() -> None:
    payload = get_plot_preset("poster", PlotType.ROC).model_dump(mode="json")
    payload.update({"width": 40.0, "height": 40.0, "dpi": 2400})

    with pytest.raises(ValidationError, match="pixel"):
        PlotSpecification.model_validate(payload)


def test_publication_presets_have_exact_ids_and_remain_editable() -> None:
    preset_ids = {
        "publication_single_column",
        "publication_double_column",
        "presentation",
        "poster",
    }

    presets = {preset_id: get_plot_preset(preset_id, PlotType.PR) for preset_id in preset_ids}
    edited = presets["publication_single_column"].model_copy(
        update={"width": 4.25, "title": "Custom title"}
    )

    assert {spec.preset_id for spec in presets.values()} == preset_ids
    assert edited.width == 4.25
    assert edited.title == "Custom title"
    assert presets["publication_single_column"].width != edited.width
    with pytest.raises(ValueError, match="Unknown"):
        get_plot_preset("journal_locked", PlotType.ROC)


@pytest.mark.parametrize("dpi", [300, 600, 1200])
def test_tiff_export_preserves_requested_dpi_and_pixel_dimensions(tmp_path: Path, dpi: int) -> None:
    result = run_roc_analysis(_input([1, 1, 0, 0], [4.0, 3.0, 2.0, 1.0]))
    spec = get_plot_preset("publication_single_column", PlotType.ROC).model_copy(
        update={
            "width": 1.0,
            "height": 0.75,
            "dpi": dpi,
            "export_format": ExportFormat.TIFF,
        }
    )
    destination = tmp_path / f"roc-{dpi}.tiff"

    assert render_roc_plot(result, spec, destination) == destination

    with Image.open(destination) as image:
        actual_dpi = image.info.get("dpi")
        assert actual_dpi is not None
        assert actual_dpi[0] == pytest.approx(dpi, abs=1.0)
        assert actual_dpi[1] == pytest.approx(dpi, abs=1.0)
        assert image.size == pytest.approx((dpi, round(0.75 * dpi)), abs=1)


def test_roc_renderer_uses_existing_points_and_exports_complete_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = run_roc_analysis(_input([0, 0, 1, 1], [0.1, 0.4, 0.35, 0.8]))
    spec = get_plot_preset("publication_double_column", PlotType.ROC).model_copy(
        update={"export_format": ExportFormat.PNG, "dpi": 150}
    )
    image_path = tmp_path / "roc.png"
    data_path = tmp_path / "roc.csv"
    monkeypatch.setattr(
        "pharmvalidate.validation.roc.run_roc_analysis",
        lambda *_args, **_kwargs: pytest.fail("plotting recalculated ROC"),
    )

    render_roc_plot(result, spec, image_path)
    export_roc_data(result, data_path)

    rows = _rows(data_path)
    assert image_path.read_bytes().startswith(b"\x89PNG")
    assert list(rows[0]) == [
        "threshold",
        "TP",
        "FP",
        "TN",
        "FN",
        "TPR",
        "FPR",
        "specificity",
        "precision",
    ]
    assert rows[0] == {
        "threshold": "",
        "TP": "0",
        "FP": "0",
        "TN": "2",
        "FN": "2",
        "TPR": "0.0",
        "FPR": "0.0",
        "specificity": "1.0",
        "precision": "",
    }


@pytest.mark.parametrize(
    ("export_format", "suffix"),
    [
        (ExportFormat.PNG, ".png"),
        (ExportFormat.SVG, ".svg"),
        (ExportFormat.PDF, ".pdf"),
        (ExportFormat.TIFF, ".tif"),
    ],
)
def test_pr_renderer_supports_all_required_formats_and_raw_data(
    tmp_path: Path, export_format: ExportFormat, suffix: str
) -> None:
    result = run_pr_analysis(_input([0, 0, 1, 1], [0.1, 0.4, 0.35, 0.8]))
    spec = get_plot_preset("publication_single_column", PlotType.PR).model_copy(
        update={"export_format": export_format, "dpi": 150}
    )
    destination = tmp_path / f"pr{suffix}"

    render_pr_plot(result, spec, destination)
    data_path = export_pr_data(result, tmp_path / f"pr-{export_format.value}.csv")

    assert destination.stat().st_size > 100
    assert list(_rows(data_path)[0]) == [
        "threshold",
        "threshold_kind",
        "TP",
        "FP",
        "FN",
        "precision",
        "recall",
    ]


def test_enrichment_and_score_distributions_support_multiple_overlays(
    tmp_path: Path,
) -> None:
    input_a = _input([1, 0, 1, 0], [4.0, 3.0, 2.0, 1.0], parent_prefix="A")
    input_b = _input([0, 1, 0, 1], [4.0, 3.0, 2.0, 1.0], parent_prefix="B")
    enrichments = {
        "model-a": calculate_enrichment(input_a, fractions=(0.25, 0.5, 1.0)),
        "model-b": calculate_enrichment(input_b, fractions=(0.25, 0.5, 1.0)),
    }
    enrichment_spec = get_plot_preset("publication_double_column", PlotType.ENRICHMENT).model_copy(
        update={"export_format": ExportFormat.SVG}
    )
    distribution_spec = get_plot_preset("presentation", PlotType.SCORE_DISTRIBUTION).model_copy(
        update={"export_format": ExportFormat.PDF}
    )

    enrichment_plot = render_enrichment_plot(
        enrichments, enrichment_spec, tmp_path / "enrichment.svg"
    )
    enrichment_data = export_enrichment_data(enrichments, tmp_path / "enrichment.csv")
    distribution_plot = render_score_distributions(
        {"model-a": input_a, "model-b": input_b},
        distribution_spec,
        tmp_path / "scores.pdf",
    )
    distribution_data = export_score_distribution_data(
        {"model-a": input_a, "model-b": input_b}, tmp_path / "scores.csv"
    )

    assert enrichment_plot.read_text(encoding="utf-8").lstrip().startswith("<?xml")
    assert distribution_plot.read_bytes().startswith(b"%PDF")
    enrichment_rows = _rows(enrichment_data)
    distribution_rows = _rows(distribution_data)
    assert {row["series"] for row in enrichment_rows} == {"model-a", "model-b"}
    assert {row["series"] for row in distribution_rows} == {"model-a", "model-b"}
    assert {row["experimental_class"] for row in distribution_rows} == {"active", "decoy"}


def test_score_distribution_overlays_share_histogram_bins(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured_bins: list[tuple[float, ...]] = []
    original_hist = __import__("matplotlib.axes").axes.Axes.hist

    def _record_hist(self, *args: object, **kwargs: object) -> tuple[object, object, object]:
        bins = kwargs.get("bins")
        if not isinstance(bins, list | tuple):
            pytest.fail("score distribution renderer must pass explicit shared histogram bins")
        captured_bins.append(tuple(float(value) for value in bins))
        return original_hist(self, *args, **kwargs)

    monkeypatch.setattr("matplotlib.axes.Axes.hist", _record_hist)
    distribution_spec = get_plot_preset("presentation", PlotType.SCORE_DISTRIBUTION).model_copy(
        update={"export_format": ExportFormat.PNG}
    )

    render_score_distributions(
        {
            "model-a": _input([1, 1, 0, 0], [1.0, 1.1, 1.2, 1.3], parent_prefix="A"),
            "model-b": _input([1, 1, 0, 0], [10.0, 10.1, 10.2, 10.3], parent_prefix="B"),
        },
        distribution_spec,
        tmp_path / "scores.png",
    )

    assert len(captured_bins) == 4
    assert len({bins for bins in captured_bins}) == 1
    assert captured_bins[0][0] <= 1.0
    assert captured_bins[0][-1] >= 10.3


def test_plot_data_exports_sanitize_formula_like_text_cells(tmp_path: Path) -> None:
    result = _input([1, 0], [2.0, 1.0], parent_prefix="=series")

    data_path = export_score_distribution_data({"=series": result}, tmp_path / "scores.csv")

    rows = _rows(data_path)
    assert rows[0]["series"] == "'=series"
    assert rows[0]["parent_molecule_id"] == "'=series-000"
    assert rows[1]["score"] == "1.0"


def test_export_boundaries_require_matching_extension_and_explicit_overwrite(
    tmp_path: Path,
) -> None:
    result = run_roc_analysis(_input([1, 0], [2.0, 1.0]))
    spec = get_plot_preset("publication_single_column", PlotType.ROC).model_copy(
        update={"export_format": ExportFormat.PNG, "dpi": 150}
    )
    destination = tmp_path / "roc.png"
    destination.write_bytes(b"user-owned")

    with pytest.raises(FileExistsError):
        render_roc_plot(result, spec, destination)
    assert destination.read_bytes() == b"user-owned"
    assert render_roc_plot(result, spec, destination, overwrite=True) == destination
    with pytest.raises(ValueError, match="extension"):
        render_roc_plot(result, spec, tmp_path / "roc.pdf")


def test_export_rejects_symlink_destination(tmp_path: Path) -> None:
    if not hasattr(os, "symlink"):
        pytest.skip("symbolic links are unavailable")
    target = tmp_path / "target.png"
    target.write_bytes(b"outside")
    link = tmp_path / "link.png"
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("symbolic-link creation is not permitted")
    result = run_roc_analysis(_input([1, 0], [2.0, 1.0]))
    spec = get_plot_preset("publication_single_column", PlotType.ROC).model_copy(
        update={"export_format": ExportFormat.PNG, "dpi": 150}
    )

    with pytest.raises(ValueError, match="symbolic|reparse"):
        render_roc_plot(result, spec, link, overwrite=True)
    assert target.read_bytes() == b"outside"


def test_renderer_rejects_wrong_plot_type_and_empty_overlay(tmp_path: Path) -> None:
    result = run_roc_analysis(_input([1, 0], [2.0, 1.0]))
    wrong_spec = get_plot_preset("presentation", PlotType.PR).model_copy(
        update={"export_format": ExportFormat.PNG}
    )
    enrichment_spec = get_plot_preset("presentation", PlotType.ENRICHMENT).model_copy(
        update={"export_format": ExportFormat.PNG}
    )

    with pytest.raises(ValueError, match="plot type"):
        render_roc_plot(result, wrong_spec, tmp_path / "wrong.png")
    with pytest.raises(ValueError, match="at least one"):
        render_enrichment_plot({}, enrichment_spec, tmp_path / "empty.png")
