# Chemistry regression corpus

These small, synthetic fixtures specify chemical graphs directly in SMILES. They
are not measured compounds or proprietary screening data. The expected graph
counts, formal charges and assigned CIP labels are fixed assertions; tests do
not regenerate them from the conformer output. Source SMILES are the authoritative
identity for these fixtures, so a second generated InChIKey is unnecessary.

The corpus covers aromatic rigidity, flexibility, aliphatic rings, a charged
ammonium ion, one and multiple assigned stereocentres, disconnected salt,
MMFF-unsupported boron with real UFF fallback, unsupported helium force fields,
invalid valence, and invalid ring syntax. "Supported" means the requested local
conformer workflow succeeds, not a general scientific suitability judgement.

The crash regression uses these supported records with stable UUID5 lineage and
fixed seeds. A child reports its second completed parent only after the production
worker commits its checkpoint and derived files. The parent forcibly kills this
blocked process, verifies it did not finish, then launches a fresh process to
reopen the project and resume. Retained shard bytes and modification times must
remain unchanged; final SDF/Parquet identities, parent coverage, energies and
coordinates must match an uninterrupted run. No cross-RDKit-version coordinate
golden file is assumed.

`crash_worker.py` is only the subprocess harness. Its stop point uses a progress
callback and a blocked stdin read; no production worker or checkpoint writer is
mocked. The second process reads only project-persisted command state.
