from __future__ import annotations

import math
from collections.abc import Mapping
from enum import Enum
from types import MappingProxyType

from pydantic import field_serializer, field_validator
from rdkit import Chem, rdBase
from rdkit.Chem import Crippen, Descriptors, Lipinski, rdMolDescriptors

from pharmvalidate.domain.ids import FrozenDomainModel, freeze_string_mapping


class DescriptorCalculationError(ValueError):
    """Raised when a molecule cannot produce the frozen descriptor panel."""


class DescriptorName(str, Enum):
    HBA = "hba"
    HBD = "hbd"
    HEAVY_ATOMS = "heavy_atoms"
    HETEROATOMS = "heteroatoms"
    MOLECULAR_WEIGHT = "molecular_weight"
    CLOGP = "clogp"
    TPSA = "tpsa"
    ROTATABLE_BONDS = "rotatable_bonds"
    FORMAL_CHARGE = "formal_charge"


DESCRIPTOR_DEFINITIONS: Mapping[str, str] = MappingProxyType(
    {
        DescriptorName.HBA.value: "rdkit.Chem.Lipinski.NumHAcceptors",
        DescriptorName.HBD.value: "rdkit.Chem.Lipinski.NumHDonors",
        DescriptorName.HEAVY_ATOMS.value: "rdkit.Chem.rdchem.Mol.GetNumHeavyAtoms",
        DescriptorName.HETEROATOMS.value: "rdkit.Chem.Lipinski.NumHeteroatoms",
        DescriptorName.MOLECULAR_WEIGHT.value: "rdkit.Chem.Descriptors.MolWt",
        DescriptorName.CLOGP.value: "rdkit.Chem.Crippen.MolLogP",
        DescriptorName.TPSA.value: "rdkit.Chem.rdMolDescriptors.CalcTPSA",
        DescriptorName.ROTATABLE_BONDS.value: (
            "rdkit.Chem.rdMolDescriptors.CalcNumRotatableBonds with "
            "NumRotatableBondsOptions.Strict"
        ),
        DescriptorName.FORMAL_CHARGE.value: "rdkit.Chem.GetFormalCharge",
    }
)

_num_h_acceptors = getattr(Lipinski, "NumHAcceptors")
_num_h_donors = getattr(Lipinski, "NumHDonors")
_num_heteroatoms = getattr(Lipinski, "NumHeteroatoms")
_molecular_weight = getattr(Descriptors, "MolWt")
_clogp = getattr(Crippen, "MolLogP")


class MolecularDescriptorValues(FrozenDomainModel):
    hba: int
    hbd: int
    heavy_atoms: int
    heteroatoms: int
    molecular_weight: float
    clogp: float
    tpsa: float
    rotatable_bonds: int
    formal_charge: int

    @field_validator("hba", "hbd", "heavy_atoms", "heteroatoms", "rotatable_bonds")
    @classmethod
    def _require_nonnegative_counts(cls, value: int) -> int:
        if value < 0:
            raise ValueError("Descriptor counts cannot be negative.")
        return value

    @field_validator("molecular_weight", "clogp", "tpsa")
    @classmethod
    def _require_finite_values(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("Descriptor values must be finite JSON numbers.")
        return value

    def value_for(self, descriptor: DescriptorName) -> float:
        value = getattr(self, descriptor.value)
        return float(value)


class DescriptorProvenance(FrozenDomainModel):
    rdkit_version: str
    algorithm: str = "RDKit 2D molecular descriptors"
    algorithm_version: str = "1"
    definitions: Mapping[str, str]

    @field_validator("definitions", mode="before")
    @classmethod
    def _freeze_definitions(cls, value: object) -> Mapping[str, str]:
        return freeze_string_mapping(
            value,
            field_name="definitions",
            value_name="strings",
        )

    @field_validator("definitions", mode="after")
    @classmethod
    def _refreeze_definitions(cls, value: Mapping[str, str]) -> Mapping[str, str]:
        return freeze_string_mapping(
            value,
            field_name="definitions",
            value_name="strings",
        )

    @field_serializer("definitions")
    def _serialize_definitions(self, value: Mapping[str, str]) -> dict[str, str]:
        return dict(value)


class MolecularDescriptorResult(FrozenDomainModel):
    values: MolecularDescriptorValues
    provenance: DescriptorProvenance


def calculate_descriptors(molecule: Chem.Mol) -> MolecularDescriptorResult:
    """Calculate the v1 descriptor panel from a defensive RDKit molecule copy."""

    if molecule is None or molecule.GetNumAtoms() == 0:
        raise DescriptorCalculationError("A nonempty RDKit molecule is required.")
    working = Chem.Mol(molecule)
    if len(Chem.GetMolFrags(working)) != 1:
        raise DescriptorCalculationError("Descriptors require exactly one molecular fragment.")
    try:
        values = MolecularDescriptorValues(
            hba=int(_num_h_acceptors(working)),
            hbd=int(_num_h_donors(working)),
            heavy_atoms=int(working.GetNumHeavyAtoms()),
            heteroatoms=int(_num_heteroatoms(working)),
            molecular_weight=float(_molecular_weight(working)),
            clogp=float(_clogp(working)),
            tpsa=float(rdMolDescriptors.CalcTPSA(working)),
            rotatable_bonds=int(
                rdMolDescriptors.CalcNumRotatableBonds(
                    working,
                    rdMolDescriptors.NumRotatableBondsOptions.Strict,
                )
            ),
            formal_charge=int(Chem.GetFormalCharge(working)),
        )
    except (RuntimeError, ValueError) as exc:
        raise DescriptorCalculationError(f"RDKit descriptor calculation failed: {exc}") from exc
    return MolecularDescriptorResult(
        values=values,
        provenance=DescriptorProvenance(
            rdkit_version=rdBase.rdkitVersion,
            definitions=DESCRIPTOR_DEFINITIONS,
        ),
    )


__all__ = [
    "DESCRIPTOR_DEFINITIONS",
    "DescriptorCalculationError",
    "DescriptorName",
    "DescriptorProvenance",
    "MolecularDescriptorResult",
    "MolecularDescriptorValues",
    "calculate_descriptors",
]
