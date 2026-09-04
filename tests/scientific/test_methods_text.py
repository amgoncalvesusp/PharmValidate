from __future__ import annotations

import re
from pathlib import Path

import pytest
from pydantic import ValidationError

from pharmvalidate.reports.methods_text import (
    BootstrapMethods,
    ConformerMethods,
    EnrichmentMethods,
    HitListMethods,
    ImportedPharmacophoreMethods,
    MethodsTextProject,
    RocMethods,
    generate_methods_text,
)

REFERENCE_FILE = Path("docs/scientific-reference/references.bib")


def _complete_project() -> MethodsTextProject:
    return MethodsTextProject(
        title="α4β2 validation",
        conformers=ConformerMethods(
            algorithm="ETKDGv3",
            max_conformers=500,
            master_seed=20220517,
            prune_rms_threshold=0.35,
        ),
        pharmacophore_results=ImportedPharmacophoreMethods(
            source_software="CSD CrossMiner",
            adapter="crossminer",
        ),
        roc=RocMethods(delong_confidence_level=0.95),
        enrichment=EnrichmentMethods(
            ef_percentages=(1, 5),
            bedroc_alpha=20.0,
        ),
        bootstrap=BootstrapMethods(
            replicates=2000,
            master_seed=20220518,
            confidence_level=0.95,
        ),
        hit_list=HitListMethods(metrics=("YA", "GH"), top_fraction=0.01),
    )


def test_methods_text_reports_exact_parameters_only_for_executed_modules() -> None:
    text = generate_methods_text(_complete_project(), format="markdown")

    for expected in (
        "ETKDGv3",
        "500",
        "20220517",
        "0.35 Å",
        "DeLong",
        "95% confidence interval",
        "EF1%",
        "EF5%",
        "alpha=20",
        "2,000 stratified bootstrap replicates",
        "20220518",
        "YA",
        "GH",
        "top 1%",
    ):
        assert expected in text

    assert "EF2%" not in text
    assert "EF10%" not in text
    assert "AAC" not in text
    assert "minimization" not in text.casefold()


def test_imported_pharmacophore_results_are_never_claimed_as_calculated() -> None:
    text = generate_methods_text(_complete_project(), format="text")

    assert "generated externally with CSD CrossMiner" in text
    assert "imported into PharmValidate" in text
    assert "PharmValidate did not calculate pharmacophore matches or scores" in text
    assert "calculated by PharmValidate" not in text


def test_absent_modules_do_not_leak_into_output_and_formats_are_readable() -> None:
    project = MethodsTextProject(
        title="ROC-only analysis",
        roc=RocMethods(delong_confidence_level=None),
    )

    markdown = generate_methods_text(project, format="markdown")
    plain = generate_methods_text(project, format="text")

    assert markdown.startswith("# Methods — ROC-only analysis\n\n")
    assert "## ROC analysis" in markdown
    assert plain.startswith("METHODS — ROC-only analysis\n\n")
    assert "ROC ANALYSIS\n" in plain
    for skipped in ("ETKDG", "DeLong", "EF1%", "BEDROC", "bootstrap", "CrossMiner"):
        assert skipped not in markdown
        assert skipped not in plain


def test_output_is_deterministic_and_markdown_metacharacters_are_escaped() -> None:
    project = MethodsTextProject(
        title="Model *A* [draft] <unsafe>",
        pharmacophore_results=ImportedPharmacophoreMethods(
            source_software="Tool_[x] *v1* <tag>",
            adapter="generic_csv",
        ),
    )

    first = generate_methods_text(project, format="markdown")
    second = generate_methods_text(project, format="markdown")

    assert first == second
    assert r"Model \*A\* \[draft\] &lt;unsafe&gt;" in first
    assert r"Tool\_\[x\] \*v1\* &lt;tag&gt;" in first
    assert "<tag>" not in first


@pytest.mark.parametrize("output_format", ["html", "Markdown", "", None])
def test_unknown_output_formats_are_rejected(output_format: object) -> None:
    with pytest.raises(ValueError, match="format must be 'markdown' or 'text'"):
        generate_methods_text(_complete_project(), format=output_format)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("model", "update"),
    [
        (ConformerMethods(master_seed=1), {"max_conformers": 0}),
        (ConformerMethods(master_seed=1), {"master_seed": True}),
        (ConformerMethods(master_seed=1), {"prune_rms_threshold": float("nan")}),
        (RocMethods(), {"delong_confidence_level": float("inf")}),
        (EnrichmentMethods(ef_percentages=(1,)), {"bedroc_alpha": 0}),
        (BootstrapMethods(replicates=1, master_seed=1), {"replicates": True}),
        (MethodsTextProject(title="valid", roc=RocMethods()), {"title": "bad\ntext"}),
    ],
)
def test_model_copy_cannot_bypass_boundary_validation(
    model: object, update: dict[str, object]
) -> None:
    with pytest.raises(ValidationError):
        model.model_copy(update=update)  # type: ignore[attr-defined]


def test_missing_and_contradictory_method_parameters_are_rejected() -> None:
    with pytest.raises(ValidationError):
        ConformerMethods()  # type: ignore[call-arg]
    with pytest.raises(ValidationError, match="at least one method"):
        MethodsTextProject(title="empty")
    with pytest.raises(ValidationError, match="at least one enrichment metric"):
        EnrichmentMethods(ef_percentages=(), bedroc_alpha=None)
    with pytest.raises(ValidationError, match="unique"):
        EnrichmentMethods(ef_percentages=(1, 1))
    with pytest.raises(ValidationError, match="AAC remains blocked"):
        HitListMethods(metrics=("AAC",), top_fraction=0.01)  # type: ignore[arg-type]
    with pytest.raises(ValidationError, match="at most one"):
        HitListMethods(metrics=("YA",), top_fraction=1.01)
    with pytest.raises(ValidationError):
        ImportedPharmacophoreMethods(source_software="tool\x00name", adapter="generic_csv")


def test_hit_list_accepts_the_core_full_ranked_set_boundary() -> None:
    project = MethodsTextProject(
        title="full ranked set",
        hit_list=HitListMethods(metrics=("YA",), top_fraction=1.0),
    )

    assert "top 100% cutoff" in generate_methods_text(project, format="text")


def test_models_are_frozen() -> None:
    project = _complete_project()

    with pytest.raises(ValidationError):
        project.title = "changed"


def test_every_generated_citation_key_exists_in_bibtex() -> None:
    output = generate_methods_text(_complete_project(), format="markdown")
    bibliography = REFERENCE_FILE.read_text(encoding="utf-8")
    defined_keys = set(re.findall(r"(?m)^@\w+\{([^,]+),", bibliography))
    cited_keys = set(re.findall(r"@([a-z0-9]+)", output))

    assert cited_keys
    assert cited_keys <= defined_keys
    assert {
        "batista2022pharmacophore",
        "rdkit",
        "riniker2015etkdg",
        "wang2020etkdgv3",
        "fawcett2006roc",
        "delong1988roc",
        "truchon2007bedroc",
        "seidel2010pharmacophore",
        "efron1993bootstrap",
    } <= defined_keys
    assert "10.3390/molecules27238236" in bibliography
    assert "10.1021/acs.jcim.0c00025" in bibliography
    assert "10.2307/2531595" in bibliography
    assert "10.1021/ci600426e" in bibliography
    assert "10.1016/j.ddtec.2010.11.004" in bibliography
