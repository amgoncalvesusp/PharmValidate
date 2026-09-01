from __future__ import annotations

from rdkit import Chem
from rdkit.Chem.rdchem import ChiralType, Mol


def count_defined_stereocenters(molecule: Mol) -> int:
    working_molecule = Chem.Mol(molecule)
    Chem.AssignStereochemistry(working_molecule, cleanIt=False, force=True)
    try:
        stereocenters = Chem.FindMolChiralCenters(
            working_molecule,
            includeUnassigned=False,
            includeCIP=False,
            useLegacyImplementation=False,
        )
        return len(stereocenters)
    except RuntimeError:
        count = 0
        for atom in working_molecule.GetAtoms():
            if atom.HasProp("_CIPCode"):
                count += 1
                continue
            if atom.GetChiralTag() is not ChiralType.CHI_UNSPECIFIED and atom.GetDegree() == 4:
                count += 1
        return count


def has_defined_stereochemistry(molecule: Mol) -> bool:
    return count_defined_stereocenters(molecule) > 0


__all__ = ["count_defined_stereocenters", "has_defined_stereochemistry"]
