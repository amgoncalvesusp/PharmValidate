from __future__ import annotations

import re
import tomllib
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
GUIDES = (
    "docs/user-guide/index.md",
    "docs/scientific-reference/index.md",
    "docs/scientific-reference/pharmacophore-validation.md",
)


def test_software_citation_matches_supplied_author_and_package_version() -> None:
    citation = yaml.safe_load((ROOT / "CITATION.cff").read_text(encoding="utf-8"))
    package = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert citation["cff-version"] == "1.2.0"
    assert citation["message"].strip()
    assert citation["title"] == "PharmValidate"
    assert citation["type"] == "software"
    assert citation["version"] == package["version"]
    assert citation["authors"] == [
        {
            "given-names": "Adriano Marques",
            "family-names": "Gonçalves",
            "affiliation": "UNIARA",
        }
    ]
    assert "doi" not in citation  # No software DOI has been supplied.
    assert "date-released" not in citation  # Package version alone is not a release date.


def test_guide_relative_links_resolve_to_existing_repository_files() -> None:
    for filename in GUIDES:
        path = ROOT / filename
        text = path.read_text(encoding="utf-8")
        links = re.findall(r"\[[^\]]+\]\(([^)]+)\)", text)
        assert links, filename
        for link in links:
            if "://" in link or link.startswith("#"):
                continue
            target = (path.parent / link.split("#", 1)[0]).resolve()
            assert target.is_relative_to(ROOT), (filename, link)
            assert target.is_file(), (filename, link)


def test_scientific_changes_and_software_citation_are_separate_from_foundation() -> None:
    changes = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "## [Unreleased]" in changes
    assert "### Scientific/Methodological Changes" in changes
    reference = (ROOT / GUIDES[2]).read_text(encoding="utf-8")
    assert "10.3390/molecules27238236" in reference
    assert "not a historical reproduction engine" in reference
    assert "AAC" in reference and "blocked" in reference


def test_documented_recipe_validates_and_produces_a_workflow_plan() -> None:
    from pharmvalidate.application.batch_execution import validate_recipe_execution
    from pharmvalidate.application.workflows import build_workflow_for_modules
    from pharmvalidate.projects import AnalysisRecipe

    guide = (ROOT / GUIDES[0]).read_text(encoding="utf-8")
    example = re.search(r"```yaml\n(.*?)\n```", guide, re.DOTALL)
    assert example is not None
    recipe = AnalysisRecipe.model_validate(yaml.safe_load(example.group(1)))
    plan = build_workflow_for_modules(recipe.module_ids)
    assert plan.nodes
    options = validate_recipe_execution(recipe)
    assert options.import_options.adapter == "crossminer"
    assert options.report.formats == ("html", "workbook", "methods", "pdf")
