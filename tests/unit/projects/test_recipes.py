from __future__ import annotations

import math
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

import pharmvalidate.projects.recipes as recipes_module
from pharmvalidate.projects.recipes import AnalysisRecipe, load_recipe, save_recipe


def _recipe() -> AnalysisRecipe:
    return AnalysisRecipe(
        name="ROC validation recipe",
        module_ids=("datasets.import", "validation.roc"),
        config={
            "scoring": {"direction": "higher_is_better"},
            "thresholds": [0.1, 0.5, 1.0],
        },
    )


def test_analysis_recipe_json_and_real_yaml_roundtrip_is_deterministic(tmp_path: Path) -> None:
    recipe = _recipe()
    json_path = tmp_path / "recipe.json"
    yaml_path = tmp_path / "recipe.yaml"

    save_recipe(json_path, recipe)
    save_recipe(yaml_path, recipe)

    assert load_recipe(json_path) == recipe
    assert load_recipe(yaml_path) == recipe
    assert AnalysisRecipe.from_json(recipe.to_json()) == recipe
    assert AnalysisRecipe.from_yaml(recipe.to_yaml()) == recipe
    assert recipe.to_json() == recipe.to_json()
    assert recipe.to_yaml() == recipe.to_yaml()
    assert not recipe.to_yaml().lstrip().startswith("{")
    assert yaml.safe_load(recipe.to_yaml())["module_ids"] == [
        "datasets.import",
        "validation.roc",
    ]


@pytest.mark.parametrize(
    ("config", "message"),
    [
        ({"input_root": "C:/Users/adria/datasets"}, "absolute path"),
        ({"input_root": "/tmp/datasets"}, "absolute path"),
        ({"input_root": "\\\\server\\share"}, "absolute path"),
        ({"input_root": "file:///tmp/datasets"}, "file URI"),
        ({"value": "00000000-0000-4000-8000-000000000018"}, "UUID"),
        ({"artifact_id": "portable-looking"}, "identity key"),
        ({"nested": {"run_ids": ["run-1"]}}, "identity key"),
        ({"input_artifact_id": "portable-looking"}, "identity key"),
        ({"source_run_ids": ["run-1"]}, "identity key"),
        ({"selected_project_id": "project-1"}, "identity key"),
        ({"output_warning_uuids": ["warning-1"]}, "identity key"),
        ({"selectedProjectId": "project-1"}, "identity key"),
        ({"artifactIDs": ["artifact-1"]}, "identity key"),
        ({"sourceRunIds": ["run-1"]}, "identity key"),
        ({"value": "123e4567-e89b-12d3-a456-426614174000"}, "UUID"),
        ({"value": "123e4567-e89b-22d3-a456-426614174000"}, "UUID"),
        ({"value": "123e4567-e89b-32d3-a456-426614174000"}, "UUID"),
        ({"value": "123e4567-e89b-52d3-a456-426614174000"}, "UUID"),
        ({"value": "123e4567-e89b-62d3-a456-426614174000"}, "UUID"),
        ({"value": "123e4567-e89b-72d3-a456-426614174000"}, "UUID"),
        ({"value": "123e4567-e89b-82d3-a456-426614174000"}, "UUID"),
    ],
)
def test_analysis_recipe_rejects_project_paths_uris_uuids_and_identity_keys(
    config: dict[str, object],
    message: str,
) -> None:
    with pytest.raises(ValidationError, match=message):
        AnalysisRecipe(name="Unsafe recipe", module_ids=("datasets.import",), config=config)


def test_analysis_recipe_rejects_nonfinite_and_model_copy_bypass() -> None:
    with pytest.raises(ValidationError, match="finite"):
        AnalysisRecipe(name="Unsafe", module_ids=("datasets.import",), config={"x": math.nan})

    recipe = _recipe()
    with pytest.raises(ValidationError, match="absolute path"):
        recipe.model_copy(update={"config": {"input_root": "/tmp/bypass"}})
    with pytest.raises(ValidationError, match="identity key"):
        recipe.copy(update={"config": {"selected_project_id": "project-1"}})


def test_analysis_recipe_allows_nonidentity_scientific_id_endings() -> None:
    recipe = AnalysisRecipe(
        name="Scientific keys",
        module_ids=("validation.roc",),
        config={"grid": 0.1, "lipids": ["PC", "PE"]},
    )

    assert recipe.config["grid"] == 0.1


def test_analysis_recipe_rejects_duplicate_keys_in_json_and_yaml() -> None:
    with pytest.raises(ValueError, match="duplicate JSON key 'a'"):
        AnalysisRecipe.from_json(
            '{"name":"x","module_ids":["datasets.import"],"config":{"a":1,"a":2}}'
        )
    with pytest.raises(ValueError, match="duplicate YAML key 'a'"):
        AnalysisRecipe.from_yaml(
            "name: x\nmodule_ids: [datasets.import]\nconfig:\n  a: 1\n  a: 2\n"
        )


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        ("!!python/object/apply:os.system ['echo unsafe']\n", "explicit YAML tags"),
        (
            "name: x\nmodule_ids: [datasets.import]\nconfig: &cfg {a: 1}\ncopy: *cfg\n",
            "anchors or aliases",
        ),
        (
            "name: x\nmodule_ids: [datasets.import]\nbase: &base {a: 1}\nconfig:\n  <<: *base\n",
            "anchors or aliases|merge keys",
        ),
        ("- name\n- modules\n", "mapping root"),
    ],
)
def test_analysis_recipe_yaml_rejects_unsafe_features(payload: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        AnalysisRecipe.from_yaml(payload)


def test_analysis_recipe_yaml_rejects_excessive_depth() -> None:
    nested = "value"
    for _index in range(70):
        nested = f"[{nested}]"
    payload = f"name: x\nmodule_ids: [datasets.import]\nconfig:\n  deep: {nested}\n"

    with pytest.raises(ValueError, match="depth limit"):
        AnalysisRecipe.from_yaml(payload)


def test_save_recipe_is_atomic_when_replace_fails(tmp_path: Path, monkeypatch) -> None:
    destination = tmp_path / "recipe.json"
    destination.write_text("original", encoding="utf-8")

    def _fail_replace(_source: Path, _destination: Path) -> None:
        raise OSError("simulated replace failure")

    monkeypatch.setattr(recipes_module.os, "replace", _fail_replace)
    with pytest.raises(OSError, match="simulated replace failure"):
        save_recipe(destination, _recipe())

    assert destination.read_text(encoding="utf-8") == "original"
    assert not tuple(tmp_path.glob(".recipe_*"))


def test_analysis_recipe_rejects_boolean_schema_version() -> None:
    with pytest.raises(ValidationError, match="schema_version"):
        AnalysisRecipe(
            schema_version=True,
            name="Unsafe recipe",
            module_ids=("datasets.import",),
            config={},
        )
