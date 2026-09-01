from __future__ import annotations

from pathlib import Path

import pytest
from rdkit import Chem

from pharmvalidate.chemistry.conformers import ConformerGenerationConfig, generate_conformers

FIXTURES_ROOT = Path(__file__).resolve().parents[1] / "fixtures" / "molecules"


def _load_molecule(path: Path) -> Chem.Mol:
    if path.suffix.lower() == ".sdf":
        supplier = Chem.SDMolSupplier(str(path), removeHs=False)
        molecule = supplier[0]
    else:
        molecule = Chem.MolFromMolFile(str(path), removeHs=False)
    assert molecule is not None
    return molecule


def _molecule_from_smiles(smiles: str) -> Chem.Mol:
    molecule = Chem.MolFromSmiles(smiles)
    assert molecule is not None
    return molecule


def _bond_signature(molecule: Chem.Mol) -> tuple[tuple[int, int, int, bool], ...]:
    signature: list[tuple[int, int, int, bool]] = []
    for bond in molecule.GetBonds():
        signature.append(
            (
                bond.GetBeginAtomIdx(),
                bond.GetEndAtomIdx(),
                int(bond.GetBondTypeAsDouble()),
                bond.GetIsAromatic(),
            )
        )
    return tuple(sorted(signature))


def _atom_charge_signature(molecule: Chem.Mol) -> tuple[int, ...]:
    return tuple(atom.GetFormalCharge() for atom in molecule.GetAtoms())


def _stereo_signature(molecule: Chem.Mol) -> tuple[tuple[str, int, str], ...]:
    working = Chem.Mol(molecule)
    Chem.AssignStereochemistry(working, cleanIt=False, force=True)

    entries: list[tuple[str, int, str]] = []
    for atom in working.GetAtoms():
        if atom.HasProp("_CIPCode"):
            entries.append(("atom", atom.GetIdx(), atom.GetProp("_CIPCode")))
        elif atom.GetChiralTag() is not Chem.rdchem.ChiralType.CHI_UNSPECIFIED:
            entries.append(("atom", atom.GetIdx(), str(atom.GetChiralTag())))
    for bond in working.GetBonds():
        stereo = bond.GetStereo()
        if stereo is not Chem.rdchem.BondStereo.STEREONONE:
            entries.append(("bond", bond.GetIdx(), str(stereo)))
    for element in Chem.FindPotentialStereo(working):
        entries.append(
            (
                "potential",
                int(element.centeredOn),
                f"{element.type}:{element.descriptor}:{element.specified}",
            )
        )
    return tuple(sorted(entries))


@pytest.mark.parametrize(
    ("molecule", "label"),
    [
        (_load_molecule(FIXTURES_ROOT / "lactic_acid_chiral.sdf"), "chiral"),
        (_load_molecule(FIXTURES_ROOT / "methylammonium_charged.sdf"), "charged"),
        (_molecule_from_smiles("CC(F)Cl"), "undefined-tetrahedral"),
        (_molecule_from_smiles("F/C=C/F"), "defined-ez"),
        (_molecule_from_smiles("FC=CF"), "undefined-ez"),
    ],
)
def test_conformer_generation_preserves_graph_charge_and_stereochemistry(
    molecule: Chem.Mol,
    label: str,
) -> None:
    result = generate_conformers(
        molecule,
        ConformerGenerationConfig(
            master_seed=17,
            max_conformers=12,
            prune_rms_threshold=0.1,
        ),
    )

    output = result.molecule
    assert output is not None

    assert result.final_count >= 1, label
    assert output.GetNumAtoms() == molecule.GetNumAtoms(), label
    assert _bond_signature(output) == _bond_signature(molecule), label
    assert _atom_charge_signature(output) == _atom_charge_signature(molecule), label
    assert _stereo_signature(output) == _stereo_signature(molecule), label
