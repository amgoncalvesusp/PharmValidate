from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from enum import Enum
from types import MappingProxyType
from typing import Any, Literal, cast

from pydantic import (
    ConfigDict,
    Field,
    PrivateAttr,
    ValidationInfo,
    field_serializer,
    field_validator,
    model_validator,
)
from rdkit import Chem
from rdkit.Chem import rdDistGeom, rdForceFieldHelpers, rdMolAlign
from rdkit.Chem.rdchem import Mol

from pharmvalidate.domain.ids import FrozenDomainModel, freeze_json_mapping, thaw_json_value

RDKitSeed = int
MinimizationMode = Literal["auto", "mmff94s", "mmff94", "uff", "none"]
ResolvedMinimizationMethod = Literal["mmff94s", "mmff94", "uff", "none"]

_RDKIT_SEED_MAX = 2**31 - 1
RDKIT_SEED_MAX = _RDKIT_SEED_MAX


class ConformerGenerationErrorCode(str, Enum):
    INVALID_MOLECULE = "INVALID_MOLECULE"
    MULTIFRAGMENT_NOT_ALLOWED = "MULTIFRAGMENT_NOT_ALLOWED"
    EMBEDDING_FAILED = "EMBEDDING_FAILED"
    ENERGY_WINDOW_REQUIRES_COMPARABLE_ENERGIES = "ENERGY_WINDOW_REQUIRES_COMPARABLE_ENERGIES"
    FORCE_FIELD_UNAVAILABLE = "FORCE_FIELD_UNAVAILABLE"
    MINIMIZATION_FAILED = "MINIMIZATION_FAILED"


class ConformerWarningCode(str, Enum):
    RETAINED_UNMINIMIZED_CONFORMERS = "RETAINED_UNMINIMIZED_CONFORMERS"


class ConformerGenerationError(ValueError):
    def __init__(
        self,
        code: ConformerGenerationErrorCode,
        message: str,
        *,
        details: Mapping[str, object] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.details = freeze_json_mapping(details or {}, field_name="details")


class ConformerGenerationWarning(FrozenDomainModel):
    code: ConformerWarningCode
    message: str
    details: Mapping[str, object] = Field(default_factory=dict)

    @field_validator("details", mode="before")
    @classmethod
    def _freeze_details(cls, value: object) -> Mapping[str, object]:
        return freeze_json_mapping(value, field_name="details")

    @field_validator("details", mode="after")
    @classmethod
    def _refreeze_details(cls, value: Mapping[str, object]) -> Mapping[str, object]:
        return freeze_json_mapping(value, field_name="details")

    @field_serializer("details")
    def _serialize_details(self, value: Mapping[str, object]) -> object:
        return thaw_json_value(value)


class ConformerGenerationConfig(FrozenDomainModel):
    max_conformers: int = 500
    master_seed: RDKitSeed
    prune_rms_threshold: float | None = None
    minimization: MinimizationMode = "auto"
    energy_window_kcal: float | None = None
    num_threads: int = 1
    allow_multifragment: bool = False
    retain_unminimized_if_force_field_fails: bool = False

    @field_validator("max_conformers")
    @classmethod
    def _validate_max_conformers(cls, value: int) -> int:
        if isinstance(value, bool) or value <= 0:
            raise ValueError("max_conformers must be a positive integer.")
        return value

    @field_validator("master_seed")
    @classmethod
    def _validate_master_seed(cls, value: int) -> int:
        if isinstance(value, bool) or not 1 <= value <= _RDKIT_SEED_MAX:
            raise ValueError(f"master_seed must be an integer between 1 and {_RDKIT_SEED_MAX}.")
        return value

    @field_validator("prune_rms_threshold", "energy_window_kcal")
    @classmethod
    def _validate_optional_positive_finite_float(
        cls,
        value: float | None,
        info: ValidationInfo,
    ) -> float | None:
        if value is None:
            return None
        if not math.isfinite(value) or value <= 0:
            field_name = info.field_name or "value"
            raise ValueError(f"{field_name} must be a finite positive number.")
        return float(value)

    @field_validator("num_threads")
    @classmethod
    def _validate_num_threads(cls, value: int) -> int:
        if isinstance(value, bool) or value != 1:
            raise ValueError("num_threads must be 1 for deterministic single-molecule generation.")
        return value

    @model_validator(mode="after")
    def _validate_energy_window_requires_energies(self) -> ConformerGenerationConfig:
        if self.energy_window_kcal is not None and self.minimization == "none":
            raise ValueError(
                "energy_window_kcal requires a minimization mode that produces energies."
            )
        return self


class ConformerGenerationResult(FrozenDomainModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        populate_by_name=True,
        arbitrary_types_allowed=True,
    )

    requested_count: int
    embedded_count: int
    unique_count: int
    minimized_count: int
    minimization_failure_count: int
    final_count: int
    minimization_method: ResolvedMinimizationMethod | None
    energy_window_kcal: float | None = None
    energy_kcal_mol: tuple[float, ...] | None = None
    delta_energy_kcal_mol: tuple[float, ...] | None = None
    conformer_ids: tuple[int, ...] = ()
    warnings: tuple[ConformerGenerationWarning, ...] = ()
    metadata: Mapping[str, object] = Field(default_factory=dict)
    _ensemble_molecule: Mol | None = PrivateAttr(default=None)

    @property
    def molecule(self) -> Mol | None:
        if self._ensemble_molecule is None:
            return None
        return Chem.Mol(self._ensemble_molecule)

    @field_validator(
        "requested_count",
        "embedded_count",
        "unique_count",
        "minimized_count",
        "minimization_failure_count",
        "final_count",
    )
    @classmethod
    def _validate_non_negative_counts(cls, value: int) -> int:
        if isinstance(value, bool) or value < 0:
            raise ValueError("count fields must be non-negative integers.")
        return value

    @field_validator("energy_window_kcal")
    @classmethod
    def _validate_optional_energy_window(cls, value: float | None) -> float | None:
        if value is None:
            return None
        if not math.isfinite(value) or value <= 0:
            raise ValueError("energy_window_kcal must be a finite positive number.")
        return float(value)

    @field_validator("energy_kcal_mol", "delta_energy_kcal_mol", mode="before")
    @classmethod
    def _freeze_optional_float_tuple(
        cls,
        value: object | None,
        info: ValidationInfo,
    ) -> tuple[float, ...] | None:
        if value is None:
            return None
        if not isinstance(value, Sequence) or isinstance(value, str | bytes | bytearray):
            field_name = info.field_name or "value"
            raise ValueError(f"{field_name} must be a sequence of finite floats.")
        normalized: list[float] = []
        for item in value:
            if isinstance(item, bool) or not isinstance(item, int | float):
                field_name = info.field_name or "value"
                raise ValueError(f"{field_name} must contain only floats.")
            item_float = float(item)
            if not math.isfinite(item_float):
                field_name = info.field_name or "value"
                raise ValueError(f"{field_name} must contain only finite floats.")
            normalized.append(item_float)
        return tuple(normalized)

    @field_validator("conformer_ids", mode="before")
    @classmethod
    def _freeze_conformer_ids(cls, value: object) -> tuple[int, ...]:
        if not isinstance(value, Sequence) or isinstance(value, str | bytes | bytearray):
            raise ValueError("conformer_ids must be a sequence of integers.")
        normalized: list[int] = []
        for item in value:
            if isinstance(item, bool) or not isinstance(item, int):
                raise ValueError("conformer_ids must contain only integers.")
            normalized.append(item)
        return tuple(normalized)

    @field_validator("warnings", mode="before")
    @classmethod
    def _freeze_warnings(cls, value: object) -> tuple[ConformerGenerationWarning, ...]:
        if value is None:
            return ()
        if not isinstance(value, Iterable) or isinstance(value, str | bytes | bytearray):
            raise ValueError("warnings must be a sequence of ConformerGenerationWarning entries.")
        return tuple(cast(Iterable[ConformerGenerationWarning], value))

    @field_validator("metadata", mode="before")
    @classmethod
    def _freeze_metadata(cls, value: object) -> Mapping[str, object]:
        return freeze_json_mapping(value, field_name="metadata")

    @field_validator("metadata", mode="after")
    @classmethod
    def _refreeze_metadata(cls, value: Mapping[str, object]) -> Mapping[str, object]:
        return freeze_json_mapping(value, field_name="metadata")

    @field_serializer("metadata")
    def _serialize_metadata(self, value: Mapping[str, object]) -> object:
        return thaw_json_value(value)

    @model_validator(mode="after")
    def _validate_invariants(self) -> ConformerGenerationResult:
        if not (
            self.requested_count
            >= self.embedded_count
            >= self.unique_count
            >= self.final_count
            >= 0
        ):
            raise ValueError("conformer count invariants were violated.")

        if len(self.conformer_ids) != self.final_count:
            raise ValueError("final_count must match conformer_ids length.")

        if len(set(self.conformer_ids)) != len(self.conformer_ids):
            raise ValueError("conformer_ids must be unique.")

        if self.minimization_method == "none":
            if self.minimized_count != 0 or self.minimization_failure_count != 0:
                raise ValueError("minimization='none' cannot report minimization activity.")
            if self.energy_kcal_mol is not None or self.delta_energy_kcal_mol is not None:
                raise ValueError("minimization='none' cannot report energies.")
            if self.final_count != self.unique_count:
                raise ValueError("minimization='none' must keep all unique conformers.")
            return self

        if self.minimized_count + self.minimization_failure_count != self.unique_count:
            raise ValueError("minimization counts must partition unique conformers.")

        if self.energy_kcal_mol is None:
            if self.delta_energy_kcal_mol is not None:
                raise ValueError("delta energies require energies.")
            return self

        if self.delta_energy_kcal_mol is None:
            raise ValueError("energy_kcal_mol requires delta_energy_kcal_mol.")

        if (
            len(self.energy_kcal_mol) != self.final_count
            or len(self.delta_energy_kcal_mol) != self.final_count
        ):
            raise ValueError("energy vectors must match final_count.")

        return self


class _ForceFieldSelection:
    def __init__(
        self,
        method: Literal["mmff94s", "mmff94", "uff"],
        molecule: Mol,
    ) -> None:
        self.method = method
        self._molecule = molecule
        self._mmff_properties = (
            rdForceFieldHelpers.MMFFGetMoleculeProperties(
                molecule,
                mmffVariant="MMFF94s" if method == "mmff94s" else "MMFF94",
            )
            if method in {"mmff94s", "mmff94"}
            else None
        )

    def create_force_field(self, conformer_id: int) -> Any | None:
        if self.method == "uff":
            return rdForceFieldHelpers.UFFGetMoleculeForceField(
                self._molecule,
                confId=conformer_id,
            )
        if self._mmff_properties is None:
            return None
        return rdForceFieldHelpers.MMFFGetMoleculeForceField(
            self._molecule,
            self._mmff_properties,
            confId=conformer_id,
        )


def generate_conformers(
    molecule: Mol,
    config: ConformerGenerationConfig,
) -> ConformerGenerationResult:
    working_molecule = _validate_input_molecule(molecule, config)
    embedded_ids = _embed_conformers(working_molecule, config)
    unique_ids = _prune_conformers(working_molecule, embedded_ids, config.prune_rms_threshold)

    if config.minimization == "none":
        output_molecule = _copy_with_selected_conformers(working_molecule, unique_ids)
        return _attach_ensemble_molecule(
            ConformerGenerationResult(
                requested_count=config.max_conformers,
                embedded_count=len(embedded_ids),
                unique_count=len(unique_ids),
                minimized_count=0,
                minimization_failure_count=0,
                final_count=len(unique_ids),
                minimization_method="none",
                energy_window_kcal=config.energy_window_kcal,
                energy_kcal_mol=None,
                delta_energy_kcal_mol=None,
                conformer_ids=_collect_conformer_ids(output_molecule),
                warnings=(),
                metadata=_result_metadata(
                    config,
                    len(embedded_ids),
                    len(unique_ids),
                    0,
                    0,
                    len(unique_ids),
                ),
            ),
            output_molecule,
        )

    selected_force_field = _select_force_field(working_molecule, config.minimization)
    if selected_force_field is None:
        if config.energy_window_kcal is not None:
            raise ConformerGenerationError(
                ConformerGenerationErrorCode.ENERGY_WINDOW_REQUIRES_COMPARABLE_ENERGIES,
                "energy_window_kcal requires a single comparable force-field method.",
                details={"minimization": config.minimization},
            )
        return _handle_force_field_unavailable(working_molecule, unique_ids, embedded_ids, config)

    minimized_ids: list[int] = []
    minimized_energies: list[float] = []
    minimization_failures = 0

    for conformer_id in unique_ids:
        try:
            force_field = selected_force_field.create_force_field(conformer_id)
            if force_field is None:
                minimization_failures += 1
                continue
            force_field.Minimize()
            energy = float(force_field.CalcEnergy())
            if not math.isfinite(energy):
                minimization_failures += 1
                continue
            minimized_ids.append(conformer_id)
            minimized_energies.append(energy)
        except RuntimeError:
            minimization_failures += 1

    if not minimized_ids:
        return _handle_force_field_unavailable(working_molecule, unique_ids, embedded_ids, config)

    retained_ids = minimized_ids
    retained_energies = minimized_energies
    retained_delta_energies = _delta_energies(minimized_energies)

    if config.energy_window_kcal is not None:
        filtered_ids: list[int] = []
        filtered_energies: list[float] = []
        filtered_delta_energies: list[float] = []
        for conformer_id, energy, delta in zip(
            minimized_ids,
            minimized_energies,
            retained_delta_energies,
            strict=True,
        ):
            if delta <= config.energy_window_kcal:
                filtered_ids.append(conformer_id)
                filtered_energies.append(energy)
                filtered_delta_energies.append(delta)
        retained_ids = filtered_ids
        retained_energies = filtered_energies
        retained_delta_energies = filtered_delta_energies

    output_molecule = _copy_with_selected_conformers(working_molecule, retained_ids)
    final_count = len(retained_ids)

    return _attach_ensemble_molecule(
        ConformerGenerationResult(
            requested_count=config.max_conformers,
            embedded_count=len(embedded_ids),
            unique_count=len(unique_ids),
            minimized_count=len(minimized_ids),
            minimization_failure_count=minimization_failures,
            final_count=final_count,
            minimization_method=cast(ResolvedMinimizationMethod, selected_force_field.method),
            energy_window_kcal=config.energy_window_kcal,
            energy_kcal_mol=tuple(retained_energies),
            delta_energy_kcal_mol=tuple(retained_delta_energies),
            conformer_ids=_collect_conformer_ids(output_molecule),
            warnings=(),
            metadata=_result_metadata(
                config,
                len(embedded_ids),
                len(unique_ids),
                len(minimized_ids),
                minimization_failures,
                final_count,
            ),
        ),
        output_molecule,
    )


def _validate_input_molecule(molecule: Mol, config: ConformerGenerationConfig) -> Mol:
    if molecule is None or molecule.GetNumAtoms() == 0:
        raise ConformerGenerationError(
            ConformerGenerationErrorCode.INVALID_MOLECULE,
            "generate_conformers requires a non-empty RDKit molecule.",
        )

    working_molecule = Chem.Mol(molecule)
    fragment_count = len(Chem.GetMolFrags(working_molecule, asMols=False, sanitizeFrags=False))
    if fragment_count > 1 and not config.allow_multifragment:
        raise ConformerGenerationError(
            ConformerGenerationErrorCode.MULTIFRAGMENT_NOT_ALLOWED,
            "Multifragment molecules are rejected unless allow_multifragment=True.",
            details={"fragment_count": fragment_count},
        )
    return working_molecule


def _embed_conformers(molecule: Mol, config: ConformerGenerationConfig) -> list[int]:
    embed_params = rdDistGeom.ETKDGv3()
    embed_params.randomSeed = config.master_seed
    embed_params.numThreads = config.num_threads
    embed_params.clearConfs = True
    embed_params.pruneRmsThresh = -1.0
    embed_params.enforceChirality = True

    embedded_ids = list(
        rdDistGeom.EmbedMultipleConfs(
            molecule,
            numConfs=config.max_conformers,
            params=embed_params,
        )
    )
    if not embedded_ids:
        raise ConformerGenerationError(
            ConformerGenerationErrorCode.EMBEDDING_FAILED,
            "RDKit ETKDGv3 failed to embed any conformers.",
            details={"requested_count": config.max_conformers},
        )
    return embedded_ids


def _prune_conformers(
    molecule: Mol,
    conformer_ids: Sequence[int],
    threshold: float | None,
) -> list[int]:
    if threshold is None:
        return list(conformer_ids)

    retained_ids: list[int] = []
    for candidate_id in conformer_ids:
        is_duplicate = False
        for retained_id in retained_ids:
            rmsd = rdMolAlign.GetBestRMS(molecule, molecule, prbId=candidate_id, refId=retained_id)
            if rmsd <= threshold:
                is_duplicate = True
                break
        if not is_duplicate:
            retained_ids.append(candidate_id)
    return retained_ids


def _select_force_field(
    molecule: Mol,
    minimization: MinimizationMode,
) -> _ForceFieldSelection | None:
    candidate_methods: tuple[Literal["mmff94s", "mmff94", "uff"], ...]
    if minimization == "auto":
        candidate_methods = ("mmff94s", "mmff94", "uff")
    elif minimization == "mmff94s":
        candidate_methods = ("mmff94s",)
    elif minimization == "mmff94":
        candidate_methods = ("mmff94",)
    elif minimization == "uff":
        candidate_methods = ("uff",)
    else:
        return None

    for method in candidate_methods:
        if method in {"mmff94s", "mmff94"}:
            if not rdForceFieldHelpers.MMFFHasAllMoleculeParams(molecule):
                continue
            variant = "MMFF94s" if method == "mmff94s" else "MMFF94"
            properties = rdForceFieldHelpers.MMFFGetMoleculeProperties(
                molecule,
                mmffVariant=variant,
            )
            if properties is not None:
                return _ForceFieldSelection(method, molecule)
            continue
        if rdForceFieldHelpers.UFFHasAllMoleculeParams(molecule):
            return _ForceFieldSelection("uff", molecule)
    return None


def _handle_force_field_unavailable(
    molecule: Mol,
    unique_ids: Sequence[int],
    embedded_ids: Sequence[int],
    config: ConformerGenerationConfig,
) -> ConformerGenerationResult:
    if not config.retain_unminimized_if_force_field_fails:
        raise ConformerGenerationError(
            ConformerGenerationErrorCode.FORCE_FIELD_UNAVAILABLE,
            "No requested force field could generate comparable energies for this molecule.",
            details={"minimization": config.minimization},
        )

    output_molecule = _copy_with_selected_conformers(molecule, unique_ids)
    warning = ConformerGenerationWarning(
        code=ConformerWarningCode.RETAINED_UNMINIMIZED_CONFORMERS,
        message=(
            "All force-field minimizations failed; retaining embedded conformers "
            "without energies."
        ),
        details={"minimization": config.minimization, "retained_count": len(unique_ids)},
    )

    return _attach_ensemble_molecule(
        ConformerGenerationResult(
            requested_count=config.max_conformers,
            embedded_count=len(embedded_ids),
            unique_count=len(unique_ids),
            minimized_count=0,
            minimization_failure_count=len(unique_ids),
            final_count=len(unique_ids),
            minimization_method=None,
            energy_window_kcal=config.energy_window_kcal,
            energy_kcal_mol=None,
            delta_energy_kcal_mol=None,
            conformer_ids=_collect_conformer_ids(output_molecule),
            warnings=(warning,),
            metadata=_result_metadata(
                config,
                len(embedded_ids),
                len(unique_ids),
                0,
                len(unique_ids),
                len(unique_ids),
            ),
        ),
        output_molecule,
    )


def _delta_energies(energies: Sequence[float]) -> list[float]:
    minimum_energy = min(energies)
    return [energy - minimum_energy for energy in energies]


def _attach_ensemble_molecule(
    result: ConformerGenerationResult,
    molecule: Mol | None,
) -> ConformerGenerationResult:
    if molecule is not None:
        object.__setattr__(result, "_ensemble_molecule", Chem.Mol(molecule))
    return result


def _copy_with_selected_conformers(molecule: Mol, selected_ids: Sequence[int]) -> Mol:
    output_molecule = Chem.Mol(molecule)
    output_molecule.RemoveAllConformers()
    for conformer_id in selected_ids:
        conformer = molecule.GetConformer(conformer_id)
        output_molecule.AddConformer(Chem.Conformer(conformer), assignId=True)
    return output_molecule


def _collect_conformer_ids(molecule: Mol) -> tuple[int, ...]:
    return tuple(conformer.GetId() for conformer in molecule.GetConformers())


def _result_metadata(
    config: ConformerGenerationConfig,
    embedded_count: int,
    unique_count: int,
    minimized_count: int,
    minimization_failure_count: int,
    final_count: int,
) -> Mapping[str, object]:
    return MappingProxyType(
        {
            "requested_count": config.max_conformers,
            "embedded_count": embedded_count,
            "unique_count": unique_count,
            "minimized_count": minimized_count,
            "minimization_failure_count": minimization_failure_count,
            "final_count": final_count,
            "master_seed": config.master_seed,
            "prune_rms_threshold": config.prune_rms_threshold,
            "minimization": config.minimization,
            "energy_window_kcal": config.energy_window_kcal,
        }
    )


__all__ = [
    "ConformerGenerationConfig",
    "ConformerGenerationError",
    "ConformerGenerationErrorCode",
    "ConformerGenerationResult",
    "ConformerGenerationWarning",
    "ConformerWarningCode",
    "RDKIT_SEED_MAX",
    "generate_conformers",
]
