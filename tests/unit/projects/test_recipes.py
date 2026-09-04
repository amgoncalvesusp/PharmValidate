from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from pharmvalidate.projects.recipes import AnalysisRecipe, load_recipe, save_recipe


def _recipe() -> AnalysisRecipe:
    return AnalysisRecipe(
        name="ROC validation recipe",
        module_ids=("datasets.import", "validation.roc"),
        input_artifact_ids=("input-dataset", "roc-results"),
        config={
            "scoring": {"direction": "higher_is_better"},
            "thresholds": [0.1, 0.5, 1.0],
        },
    )


def test_analysis_recipe_json_and_yaml_roundtrip_preserves_normalized_config(
    tmp_path: Path,
) -> None:
    recipe = _recipe()
    json_path = tmp_path / "recipe.json"
    yaml_path = tmp_path / "recipe.yaml"

    save_recipe(json_path, recipe)
    save_recipe(yaml_path, recipe)

    from_json = load_recipe(json_path)
    from_yaml = load_recipe(yaml_path)

    assert from_json == recipe
    assert from_yaml == recipe
    assert AnalysisRecipe.from_json(recipe.to_json()) == recipe
    assert AnalysisRecipe.from_yaml(recipe.to_yaml()) == recipe


@pytest.mark.parametrize(
    ("config", "message"),
    [
        ({"input_root": "C:/Users/adria/datasets"}, "absolute path"),
        ({"input_root": "/tmp/datasets"}, "absolute path"),
        ({"run_id": "00000000-0000-4000-8000-000000000018"}, "UUID"),
    ],
)
def test_analysis_recipe_rejects_absolute_paths_and_project_specific_uuids(
    config: dict[str, object],
    message: str,
) -> None:
    with pytest.raises(ValidationError, match=message):
        AnalysisRecipe(
            name="Unsafe recipe",
            module_ids=("datasets.import",),
            input_artifact_ids=("input-dataset",),
            config=config,
        )


def test_analysis_recipe_rejects_duplicate_keys_on_load(tmp_path: Path) -> None:
    path = tmp_path / "recipe.json"
    path.write_text(
        '{"name":"x","module_ids":["datasets.import"],"config":{"a":1,"a":2}}',
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="duplicate JSON key 'a'"):
        load_recipe(path)


def test_analysis_recipe_rejects_boolean_schema_version() -> None:
    with pytest.raises(ValidationError, match="schema_version"):
        AnalysisRecipe(
            schema_version=True,
            name="Unsafe recipe",
            module_ids=("datasets.import",),
            config={},
        )
