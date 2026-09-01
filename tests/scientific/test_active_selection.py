from __future__ import annotations

import math
from copy import deepcopy

import pytest
from pydantic import ValidationError
from rdkit import Chem, rdBase

from pharmvalidate.chemistry.descriptors import (
    DESCRIPTOR_DEFINITIONS,
    DescriptorName,
    DescriptorProvenance,
    MolecularDescriptorResult,
    calculate_descriptors,
)
from pharmvalidate.datasets.active_selection import (
    ActiveSelectionConfig,
    ActiveSelectionOutcome,
    ActiveSelectionResult,
    ActiveSelectionWarningCode,
    ActivityAssay,
    ActivityConversionError,
    ActivityScale,
    ConvertedActivity,
    convert_activity_to_negative_log,
    select_actives,
)
from pharmvalidate.domain.datasets import DatasetClass, DatasetRow


def _row(
    molecule_id: str | None,
    structure: str | None,
    value: object,
    unit: object,
    assay: object = "Ki",
    *,
    row_number: int,
    experimental_class: DatasetClass | None = DatasetClass.ACTIVE,
    scale: object = "concentration",
) -> DatasetRow:
    return DatasetRow(
        source_row_number=row_number,
        molecule_id=molecule_id,
        experimental_class=experimental_class,
        structure=structure,
        source_values={
            "activity_value": value,
            "activity_unit": unit,
            "assay_type": assay,
            "activity_scale": scale,
        },
    )


def _outcomes(result: ActiveSelectionResult) -> dict[str | None, ActiveSelectionOutcome]:
    return {item.molecule_id: item.outcome for item in result.trace}


def test_descriptor_oracle_for_ethanol_and_explicit_provenance() -> None:
    molecule = Chem.MolFromSmiles("CCO")
    assert molecule is not None
    before = Chem.MolToMolBlock(molecule)

    result = calculate_descriptors(molecule)

    assert result.values.hba == 1
    assert result.values.hbd == 1
    assert result.values.heavy_atoms == 3
    assert result.values.heteroatoms == 1
    assert result.values.molecular_weight == pytest.approx(46.069, abs=0.001)
    assert result.values.clogp == pytest.approx(-0.0014, abs=0.0001)
    assert result.values.tpsa == pytest.approx(20.23, abs=0.001)
    assert result.values.rotatable_bonds == 0
    assert result.values.formal_charge == 0
    assert result.provenance.rdkit_version == rdBase.rdkitVersion
    assert result.provenance.algorithm == "RDKit 2D molecular descriptors"
    assert result.provenance.definitions == DESCRIPTOR_DEFINITIONS
    assert "Strict" in result.provenance.definitions[DescriptorName.ROTATABLE_BONDS.value]
    assert set(type(result.values).model_fields) == {
        "hba",
        "hbd",
        "heavy_atoms",
        "heteroatoms",
        "molecular_weight",
        "clogp",
        "tpsa",
        "rotatable_bonds",
        "formal_charge",
    }
    assert Chem.MolToMolBlock(molecule) == before


def test_descriptor_result_is_immutable_json_safe_and_rejects_nonfinite() -> None:
    molecule = Chem.MolFromSmiles("CCO")
    assert molecule is not None
    result = calculate_descriptors(molecule)
    restored = MolecularDescriptorResult.model_validate_json(result.model_dump_json())
    assert restored == result
    with pytest.raises(ValidationError):
        type(result.values).model_validate(
            {**result.values.model_dump(), "molecular_weight": math.inf}
        )
    with pytest.raises(ValidationError):
        type(result.values)(**{**result.values.model_dump(), "clogp": math.nan})


@pytest.mark.parametrize(
    ("value", "unit", "expected"),
    [
        (1.0, "M", 0.0),
        (1.0, "mM", 3.0),
        (1.0, "uM", 6.0),
        (1.0, "µM", 6.0),
        (1.0, "μM", 6.0),
        (1.0, "microM", 6.0),
        (1.0, "nM", 9.0),
        (1.0, " nM ", 9.0),
        (1.0, "pM", 12.0),
        (25.0, "nM", 7.6020599913279625),
    ],
)
def test_activity_concentration_conversion_has_fixed_unit_semantics(
    value: float, unit: str, expected: float
) -> None:
    converted = convert_activity_to_negative_log(
        value=value,
        assay_type="ki",
        unit=unit,
        scale=ActivityScale.CONCENTRATION,
    )
    assert converted.assay_type is ActivityAssay.KI
    assert converted.negative_log_molar == pytest.approx(expected, abs=1e-12)


def test_negative_log_activity_requires_assay_identity_and_is_not_reconverted() -> None:
    converted = convert_activity_to_negative_log(
        value=8.25,
        assay_type="IC50",
        unit=None,
        scale=ActivityScale.NEGATIVE_LOG_MOLAR,
    )
    assert converted.assay_type is ActivityAssay.IC50
    assert converted.negative_log_molar == 8.25
    with pytest.raises(ActivityConversionError):
        convert_activity_to_negative_log(
            value=8.25,
            assay_type=None,
            unit=None,
            scale=ActivityScale.NEGATIVE_LOG_MOLAR,
        )


@pytest.mark.parametrize(
    ("value", "assay", "unit"),
    [
        (0.0, "Ki", "nM"),
        (-1.0, "Ki", "nM"),
        (math.inf, "Ki", "nM"),
        (math.nan, "Ki", "nM"),
        (1.0, "Kd", "nM"),
        (1.0, "Ki", "mg/L"),
        (1.0, "Ki", None),
        (1.0, "Ki", "m"),
        (1.0, "Ki", "mm"),
        (1.0, "Ki", "MM"),
        (1.0, "Ki", "NM"),
        (1.0, "Ki", "um"),
        (1.0, "Ki", "nm"),
        (1.0, "Ki", "pm"),
        (1.0, "Ki", "UM"),
        (1.0, "Ki", "PM"),
    ],
)
def test_activity_conversion_rejects_invalid_numeric_assay_and_unit(
    value: float, assay: str, unit: str | None
) -> None:
    with pytest.raises(ActivityConversionError):
        convert_activity_to_negative_log(
            value=value,
            assay_type=assay,
            unit=unit,
            scale=ActivityScale.CONCENTRATION,
        )


@pytest.mark.parametrize("unit", ["", " ", " nM "])
def test_negative_log_activity_rejects_every_supplied_unit(unit: str) -> None:
    with pytest.raises(ActivityConversionError):
        convert_activity_to_negative_log(
            value=8.0,
            assay_type="Ki",
            unit=unit,
            scale=ActivityScale.NEGATIVE_LOG_MOLAR,
        )


def test_config_rejects_conflicting_or_invalid_selection_controls() -> None:
    with pytest.raises(ValidationError):
        ActiveSelectionConfig(potency_cutoff=7.0, top_fraction=0.5)
    with pytest.raises(ValidationError):
        ActiveSelectionConfig(top_fraction=0.0)
    with pytest.raises(ValidationError):
        ActiveSelectionConfig(top_fraction=1.1)
    with pytest.raises(ValidationError):
        ActiveSelectionConfig(
            descriptor_subset=("made_up",),  # type: ignore[arg-type]
            diversity_count=1,
        )
    with pytest.raises(ValidationError):
        ActiveSelectionConfig(diversity_count=2)
    with pytest.raises(ValidationError):
        ActiveSelectionConfig(potency_cutoff="7")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        ActiveSelectionConfig(standard_scale=1)  # type: ignore[arg-type]


def test_cutoff_has_inclusive_boundary_and_stable_trace_for_every_row() -> None:
    rows = (
        _row("boundary", "CCO", 100.0, "nM", row_number=2),
        _row("weak", "CCN", 101.0, "nM", row_number=3),
        _row("decoy", "CCC", 1.0, "nM", row_number=4, experimental_class=DatasetClass.DECOY),
        _row(None, "CCCl", 1.0, "nM", row_number=5),
        _row("bad", "not-smiles", 1.0, "nM", row_number=6),
        _row("multi", "CC.O", 1.0, "nM", row_number=7),
        _row("invalid-activity", "CO", "abc", "nM", row_number=8),
    )
    result = select_actives(rows, ActiveSelectionConfig(potency_cutoff=7.0))

    assert result.included_molecule_ids == ("boundary",)
    assert len(result.trace) == len(rows)
    assert len({item.source_row_number for item in result.trace}) == len(rows)
    assert _outcomes(result) == {
        "boundary": ActiveSelectionOutcome.INCLUDED,
        "weak": ActiveSelectionOutcome.EXCLUDED_BELOW_POTENCY_CUTOFF,
        "decoy": ActiveSelectionOutcome.EXCLUDED_NOT_ACTIVE,
        None: ActiveSelectionOutcome.EXCLUDED_MISSING_ID,
        "bad": ActiveSelectionOutcome.EXCLUDED_INVALID_STRUCTURE,
        "multi": ActiveSelectionOutcome.EXCLUDED_NON_SINGLE_STRUCTURE,
        "invalid-activity": ActiveSelectionOutcome.EXCLUDED_INVALID_ACTIVITY,
    }
    assert result.input_count == len(rows)
    assert sum(result.outcome_counts.values()) == len(rows)


def test_top_fraction_and_potency_ties_are_order_independent() -> None:
    rows = (
        _row("c", "CCC", 10.0, "nM", row_number=2),
        _row("a", "CCO", 10.0, "nM", row_number=3),
        _row("b", "CCN", 10.0, "nM", row_number=4),
        _row("d", "CCCl", 100.0, "nM", row_number=5),
    )
    config = ActiveSelectionConfig(top_fraction=0.5)
    forward = select_actives(rows, config)
    reverse = select_actives(tuple(reversed(rows)), config)

    assert forward.included_molecule_ids == ("a", "b")
    assert reverse == forward
    assert _outcomes(forward)["c"] is ActiveSelectionOutcome.EXCLUDED_OUTSIDE_TOP_FRACTION


def test_unique_activity_retains_stable_smallest_molecule_identifier() -> None:
    rows = (
        _row("zeta", "CCC", 10.0, "nM", row_number=2),
        _row("alpha", "CCO", 10.0, "nM", row_number=3),
        _row("beta", "CCN", 100.0, "nM", row_number=4),
    )
    result = select_actives(
        rows,
        ActiveSelectionConfig(unique_experimental_activity=True),
    )
    assert result.included_molecule_ids == ("alpha", "beta")
    assert _outcomes(result)["zeta"] is ActiveSelectionOutcome.EXCLUDED_DUPLICATE_ACTIVITY


def test_duplicate_ids_are_all_excluded_before_downstream_rules() -> None:
    rows = (
        _row("duplicate", "CCO", 1.0, "nM", row_number=2),
        _row(
            "duplicate",
            "CCN",
            2.0,
            "IC50",
            row_number=3,
            experimental_class=DatasetClass.DECOY,
        ),
        _row("unique", "CCC", 3.0, "nM", row_number=4),
    )
    forward = select_actives(rows, ActiveSelectionConfig())
    reverse = select_actives(tuple(reversed(rows)), ActiveSelectionConfig())

    assert reverse == forward
    duplicate_trace = [item for item in forward.trace if item.molecule_id == "duplicate"]
    assert len(duplicate_trace) == 2
    assert {item.outcome for item in duplicate_trace} == {
        ActiveSelectionOutcome.EXCLUDED_DUPLICATE_ID
    }
    assert {item.details["occurrence_count"] for item in duplicate_trace} == {2}
    assert forward.included_molecule_ids == ("unique",)


def test_mixed_assays_require_explicit_filter_and_emit_structured_warning() -> None:
    rows = (
        _row("ki", "CCO", 10.0, "nM", "Ki", row_number=2),
        _row("ic50", "CCN", 10.0, "nM", "IC50", row_number=3),
    )
    blocked = select_actives(rows, ActiveSelectionConfig())
    assert blocked.included_molecule_ids == ()
    assert {item.outcome for item in blocked.trace} == {
        ActiveSelectionOutcome.EXCLUDED_MIXED_ASSAY_REQUIRES_FILTER
    }
    assert blocked.warnings[0].code is ActiveSelectionWarningCode.MIXED_ASSAY_TYPES

    filtered = select_actives(rows, ActiveSelectionConfig(assay_type_filter=ActivityAssay.KI))
    assert filtered.included_molecule_ids == ("ki",)
    assert _outcomes(filtered)["ic50"] is ActiveSelectionOutcome.EXCLUDED_ASSAY_TYPE
    assert filtered.warnings[0].code is ActiveSelectionWarningCode.MIXED_ASSAY_TYPES


def test_diversity_is_deterministic_order_independent_and_seeded_by_potency() -> None:
    rows = (
        _row("seed", "CCO", 1.0, "nM", row_number=2),
        _row("near", "CCN", 10.0, "nM", row_number=3),
        _row("far", "CCCCCCCC", 20.0, "nM", row_number=4),
    )
    config = ActiveSelectionConfig(
        descriptor_subset=(DescriptorName.MOLECULAR_WEIGHT, DescriptorName.TPSA),
        diversity_count=2,
        standard_scale=True,
    )
    forward = select_actives(rows, config)
    reverse = select_actives(tuple(reversed(rows)), config)

    assert forward.included_molecule_ids == ("far", "seed")
    assert reverse == forward
    assert forward.diversity_selection_order[0] == "seed"
    assert forward.diversity_selection_order == reverse.diversity_selection_order
    assert _outcomes(forward)["near"] is ActiveSelectionOutcome.EXCLUDED_DIVERSITY


def test_standard_scaling_zero_variance_dimension_does_not_divide_by_zero() -> None:
    rows = (
        _row("b", "CCO", 2.0, "nM", row_number=2),
        _row("a", "CCN", 1.0, "nM", row_number=3),
    )
    result = select_actives(
        rows,
        ActiveSelectionConfig(
            descriptor_subset=(DescriptorName.FORMAL_CHARGE,),
            diversity_count=1,
            standard_scale=True,
        ),
    )
    assert result.included_molecule_ids == ("a",)
    assert result.diversity_selection_order == ("a",)


def test_negative_log_rows_require_explicit_assay_and_are_selected_directly() -> None:
    rows = (
        _row(
            "direct",
            "CCO",
            8.0,
            None,
            "EC50",
            row_number=2,
            scale="negative_log_molar",
        ),
    )
    result = select_actives(rows, ActiveSelectionConfig(potency_cutoff=8.0))
    assert result.included_molecule_ids == ("direct",)
    assert result.trace[0].negative_log_molar == 8.0


def test_selection_result_round_trip_is_immutable_and_rejects_nonfinite_trace() -> None:
    rows = (_row("a", "CCO", 1.0, "nM", row_number=2),)
    source_snapshot = rows[0].model_dump_json()
    result = select_actives(rows, ActiveSelectionConfig())
    restored = ActiveSelectionResult.model_validate_json(result.model_dump_json())
    assert restored == result
    with pytest.raises(ValidationError):
        type(result.trace[0]).model_validate(
            {**result.trace[0].model_dump(), "negative_log_molar": math.nan}
        )
    payload = result.model_dump(mode="json")
    payload["trace"][0]["negative_log_molar"] = "9"
    with pytest.raises(ValidationError):
        ActiveSelectionResult.model_validate(payload)
    payload = result.model_dump(mode="json")
    payload["input_count"] = True
    with pytest.raises(ValidationError):
        ActiveSelectionResult.model_validate(payload)
    assert rows[0].model_dump_json() == source_snapshot


@pytest.mark.parametrize(
    ("field", "bad_value"),
    [
        ("hba", True),
        ("hbd", "1"),
        ("heavy_atoms", 3.0),
        ("formal_charge", False),
        ("molecular_weight", "46.069"),
        ("clogp", True),
        ("tpsa", math.inf),
    ],
)
def test_descriptor_persisted_numbers_reject_coercion_and_nonfinite(
    field: str, bad_value: object
) -> None:
    molecule = Chem.MolFromSmiles("CCO")
    assert molecule is not None
    payload = calculate_descriptors(molecule).model_dump(mode="json")
    payload["values"][field] = bad_value
    with pytest.raises(ValidationError):
        MolecularDescriptorResult.model_validate(payload)


def test_descriptor_provenance_requires_exact_frozen_panel_but_allows_old_rdkit() -> None:
    valid = {
        "rdkit_version": "2020.09.1",
        "algorithm": "RDKit 2D molecular descriptors",
        "algorithm_version": "1",
        "definitions": dict(DESCRIPTOR_DEFINITIONS),
    }
    assert DescriptorProvenance.model_validate(valid).rdkit_version == "2020.09.1"
    for mutation in (
        {"algorithm": "other"},
        {"algorithm_version": "2"},
        {"rdkit_version": "   "},
        {"definitions": {"hba": "wrong"}},
    ):
        with pytest.raises(ValidationError):
            DescriptorProvenance.model_validate({**valid, **mutation})


def test_selection_provenance_freezes_formula_aliases_and_normalized_config() -> None:
    result = select_actives(
        (_row("a", "CCO", 1.0, "nM", row_number=2),),
        ActiveSelectionConfig(),
    )
    provenance = result.provenance
    assert provenance.activity_formula == "pActivity = -log10(concentration in mol/L)"
    assert provenance.unit_to_molar == {
        "M": "1",
        "mM": "0.001",
        "uM": "1e-06",
        "µM": "1e-06",
        "μM": "1e-06",
        "microM": "1e-06",
        "nM": "1e-09",
        "pM": "1e-12",
    }

    payload = provenance.model_dump(mode="json")
    mutations = []
    for key, value in (
        ("algorithm", "other"),
        ("algorithm_version", "2"),
        ("activity_formula", "wrong"),
        ("rdkit_version", " "),
        ("unit_to_molar", {"nM": "1e-9"}),
        ("allowed_assays", ["Ki"]),
        ("descriptor_definitions", {"hba": "wrong"}),
    ):
        changed = deepcopy(payload)
        changed[key] = value
        mutations.append(changed)
    invalid_config = deepcopy(payload)
    invalid_config["normalized_config"]["top_fraction"] = 0.0
    mutations.append(invalid_config)
    incomplete_config = deepcopy(payload)
    del incomplete_config["normalized_config"]["standard_scale"]
    mutations.append(incomplete_config)
    for mutation in mutations:
        with pytest.raises(ValidationError):
            type(provenance).model_validate(mutation)


def test_persisted_activity_values_reject_coercion_and_scale_inconsistency() -> None:
    valid = convert_activity_to_negative_log(
        value=1.0,
        assay_type="Ki",
        unit="nM",
        scale=ActivityScale.CONCENTRATION,
    ).model_dump(mode="json")
    for mutation in (
        {"negative_log_molar": "9"},
        {"original_value": True},
        {"negative_log_molar": 8.0},
        {"original_unit": "NM"},
    ):
        with pytest.raises(ValidationError):
            ConvertedActivity.model_validate({**valid, **mutation})
