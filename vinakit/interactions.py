"""
Protein-ligand interaction analysis.

Two backends. ProLIF is primary because it produces a residue x ligand
fingerprint natively, which is exactly the shape the interaction-frequency
matrix needs. PLIP is the fallback and the cross-check.

Three things worth knowing about the output
-------------------------------------------

1. **The two backends will disagree, and that is mostly definitional.**
   ProLIF and PLIP use different distance and angle cutoffs for the same
   interaction names. A hydrophobic contact at 4.4 A is inside one tool's
   cutoff and outside the other's. Disagreement is therefore not evidence
   of a bug, and `cross_check` reports it as a definitional difference
   rather than an error.

2. **Both need correct bond orders and explicit hydrogens on the receptor.**
   Feeding either tool a PDBQT, or a receptor whose bonds were perceived
   from coordinates, makes charged-group perception fail -- and then salt
   bridges silently vanish from the results. The protonated PDB from the
   preparation step is the right input, never the PDBQT.

3. **The matrix describes docked poses.** It summarises what the scoring
   function favoured, not what is known to bind.
"""

from __future__ import annotations

import csv
import re
import tempfile
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Sequence

from . import deps
from .logging_setup import get_logger, log_decision

log = get_logger("interactions")

#: Canonical interaction-type names, so the two backends can be compared.
HBOND_DONOR = "hbond_donor"
HBOND_ACCEPTOR = "hbond_acceptor"
HYDROPHOBIC = "hydrophobic"
PI_STACKING = "pi_stacking"
PI_CATION = "pi_cation"
SALT_BRIDGE = "salt_bridge"
HALOGEN = "halogen"
WATER_BRIDGE = "water_bridge"
METAL = "metal"

#: ProLIF interaction class -> canonical name.
_PROLIF_MAP = {
    "HBDonor": HBOND_DONOR,
    "HBAcceptor": HBOND_ACCEPTOR,
    "Hydrophobic": HYDROPHOBIC,
    "PiStacking": PI_STACKING,
    "FaceToFace": PI_STACKING,
    "EdgeToFace": PI_STACKING,
    "PiCation": PI_CATION,
    "CationPi": PI_CATION,
    "Cationic": SALT_BRIDGE,
    "Anionic": SALT_BRIDGE,
    "XBDonor": HALOGEN,
    "XBAcceptor": HALOGEN,
    "MetalDonor": METAL,
    "MetalAcceptor": METAL,
    "WaterBridge": WATER_BRIDGE,
}

#: PLIP report section -> canonical name.
_PLIP_MAP = {
    "hydrophobic_contacts": HYDROPHOBIC,
    "hbonds_ldon": HBOND_DONOR,
    "hbonds_pdon": HBOND_ACCEPTOR,
    "pistacking": PI_STACKING,
    "pication_laro": PI_CATION,
    "pication_paro": PI_CATION,
    "saltbridge_lneg": SALT_BRIDGE,
    "saltbridge_pneg": SALT_BRIDGE,
    "halogen_bonds": HALOGEN,
    "water_bridges": WATER_BRIDGE,
    "metal_complexes": METAL,
}


class InteractionError(RuntimeError):
    """The analysis could not run, as distinct from finding nothing.

    The difference matters more here than the usual exception would
    suggest. A pose that touches no residue and a receptor that could not
    be parsed both yield an empty fingerprint, and reporting the second as
    the first produces an interaction plot that is blank, plausible and
    wrong. Anything that prevents the analysis from running raises; only a
    genuine absence of contacts returns empty.
    """


@dataclass
class InteractionSet:
    """Interactions for one pose."""

    ligand_name: str
    backend: str
    #: residue label -> set of canonical interaction types.
    by_residue: dict[str, set[str]] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    @property
    def n_residues(self) -> int:
        return len(self.by_residue)

    @property
    def n_interactions(self) -> int:
        return sum(len(types) for types in self.by_residue.values())

    def types_present(self) -> set[str]:
        out: set[str] = set()
        for types in self.by_residue.values():
            out |= types
        return out

    def summary(self) -> str:
        if not self.by_residue:
            return f"{self.ligand_name}: no interactions detected"
        parts = []
        for interaction_type in sorted(self.types_present()):
            residues = sorted(
                label
                for label, types in self.by_residue.items()
                if interaction_type in types
            )
            parts.append(f"{interaction_type}: {', '.join(residues)}")
        return f"{self.ligand_name} ({self.backend}) -- " + "; ".join(parts)


def choose_backend(preference: str = "auto") -> str:
    """Pick an interaction backend."""
    if preference in {"prolif", "plip"}:
        deps.require(preference, reason=f"analyse contacts with {preference}")
        return preference
    if preference == "both":
        return "both"

    if deps.have("prolif"):
        return "prolif"
    if deps.have("plip"):
        return "plip"

    raise deps.MissingDependency(
        "No interaction-analysis backend is available. Install one of:\n"
        "  ProLIF (preferred): python -m pip install prolif\n"
        "  PLIP              : python -m pip install plip\n"
        "ProLIF is preferred because it produces the residue x ligand "
        "fingerprint matrix directly."
    )


# ---------------------------------------------------------------------------
# ProLIF
# ---------------------------------------------------------------------------


def prolif_safe_receptor(
    receptor_pdb: Path, work_dir: Path
) -> tuple[Path, int]:
    """A copy of the receptor whose residue numbers ProLIF can store.

    ProLIF keeps residue numbers in a ``numpy.uint32`` array, so a
    negative one raises ``OverflowError: Python integer -16 out of bounds
    for uint32`` while the molecule is being built. Both perception
    routes build a ``prolif.Molecule``, so both fail, and the analysis
    then reports no interactions at all.

    Negative residue numbers are not a defect in the structure. They are
    how crystallographers number anything ahead of the native sequence,
    typically an expression tag: 6YUN numbers its His6 tag and linker -16
    to 0 on chain B. Such a tag is resolved in a large number of PDB
    entries, and in every one of them the whole interaction analysis
    would silently come back empty.

    Dropping those residues is not an option either. The tag is part of
    the crystal and can contact the ligand -- in the 6YUN blind-docking
    run the ligand sits at the dimer interface near chain B -- so
    discarding them would quietly change the answer.

    Instead every residue is shifted by one constant so the lowest
    becomes 1, and the shift is returned so reported labels can be moved
    back to the crystal numbering. The original file is handed back
    untouched when nothing needs shifting, which is the common case.
    """
    receptor_pdb = Path(receptor_pdb)
    lowest: Optional[int] = None
    for line in receptor_pdb.read_text().splitlines():
        if not line.startswith(("ATOM", "HETATM")):
            continue
        try:
            number = int(line[22:26])
        except ValueError:
            continue
        if lowest is None or number < lowest:
            lowest = number

    if lowest is None or lowest >= 1:
        return receptor_pdb, 0

    shift = 1 - lowest
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    shifted = work_dir / f"{receptor_pdb.stem}_renumbered.pdb"

    out = []
    for line in receptor_pdb.read_text().splitlines():
        if line.startswith(("ATOM", "HETATM")):
            try:
                number = int(line[22:26])
            except ValueError:
                out.append(line)
                continue
            # Column-exact: resSeq is columns 23-26, and a wider field
            # would run into the insertion code at 27.
            out.append(f"{line[:22]}{number + shift:>4}{line[26:]}")
        else:
            out.append(line)
    shifted.write_text("\n".join(out) + "\n")

    log.info(
        "renumbered %s residues by +%d for interaction analysis: the lowest "
        "was %d, and ProLIF cannot store a negative residue number "
        "(reported labels are shifted back to the crystal numbering)",
        receptor_pdb.name,
        shift,
        lowest,
    )
    return shifted, shift


def _unshift_label(label: str, shift: int) -> str:
    """Put a label back on the crystal's own numbering."""
    if not shift:
        return label
    match = re.match(r"^([A-Za-z0-9]+):(-?\d+)([A-Za-z]?)$", label)
    if not match:
        return label
    chain, number, icode = match.groups()
    return f"{chain}:{int(number) - shift}{icode}"


def _protein_molecule(receptor_pdb: Path, result: "InteractionSet"):
    """Build a ProLIF protein molecule, with bonds from residue templates.

    A PDB carries no bond records for standard residues, so something has to
    supply them. The three available routes are not equivalent, and the
    difference is silent:

    ``MDAnalysis default inferrer``
        Guesses bonds from interatomic distances, then infers bond orders
        and formal charges. The distance guess is unsafe on a protonated
        receptor: on 1M17 it produced a hydrogen bonded to three heavy atoms
        and RDKit raised ``AtomValenceException``, aborting the analysis.

    ``MDAnalysis with inferrer=None``
        Skips inference, so it never crashes -- and never perceives
        anything. Measured on this receptor: **0 aromatic atoms and 0 formal
        charges**, against 158 and 99 from the template route. Pi-stacking,
        pi-cation and every salt bridge would be absent from the results
        with no error to say so. This is the trap the module docstring warns
        about, so it is used only as a last resort and the caller is told.

    ``RDKit's PDB reader`` (preferred)
        Assigns bonds from its built-in residue templates rather than from
        distances, which is both correct for standard residues and immune to
        the valence failure above. Formal charges come from the PDB's own
        charge columns, which Open Babel writes.

    Sanitisation deliberately skips ``SANITIZE_PROPERTIES``: a receptor
    straight out of a protonation tool routinely has one or two residues
    whose valences do not satisfy RDKit, and failing the whole analysis for
    them would be worse than perceiving the other 300 correctly.
    """
    receptor_pdb = Path(receptor_pdb)

    try:
        import prolif  # noqa: PLC0415
        from rdkit import Chem  # noqa: PLC0415

        mol = Chem.MolFromPDBFile(
            str(receptor_pdb), removeHs=False, sanitize=False
        )
        if mol is not None and mol.GetNumAtoms():
            Chem.SanitizeMol(
                mol,
                Chem.SanitizeFlags.SANITIZE_ALL
                ^ Chem.SanitizeFlags.SANITIZE_PROPERTIES,
            )
            return prolif.Molecule.from_rdkit(mol), "rdkit-templates"
    except Exception as exc:
        log.debug("RDKit template perception failed: %s", exc)

    try:
        import MDAnalysis as mda  # noqa: PLC0415
        import prolif  # noqa: PLC0415

        universe = mda.Universe(str(receptor_pdb))
        protein = universe.select_atoms("protein")
        if protein.n_atoms == 0:
            result.notes.append("no protein atoms found by MDAnalysis")
            return None, "none"
        molecule = prolif.Molecule.from_mda(protein, inferrer=None)
        result.notes.append(
            "Bond orders could not be perceived from residue templates, so "
            "the receptor was read without chemical inference. Aromatic "
            "rings and formal charges are NOT perceived on this path: "
            "pi-stacking, pi-cation and salt-bridge interactions are "
            "missing from these results rather than absent from the pose."
        )
        log.warning(
            "receptor read without bond-order inference: aromatic and ionic "
            "interactions will not be detected for %s",
            receptor_pdb.name,
        )
        return molecule, "mda-no-inference"
    except Exception as exc:
        result.notes.append(f"receptor could not be read for analysis: {exc}")
        return None, "none"


def analyse_prolif(
    receptor_pdb: Path,
    pose_sdf: Path,
    ligand_name: str,
) -> InteractionSet:
    """Analyse one pose with ProLIF.

    `receptor_pdb` must be the **protonated PDB**, not the PDBQT: ProLIF
    needs real bond orders and explicit hydrogens to perceive charged groups,
    and without them salt bridges disappear silently.
    """
    deps.require("prolif", reason="compute an interaction fingerprint")
    import MDAnalysis as mda  # noqa: PLC0415
    import prolif  # noqa: PLC0415

    result = InteractionSet(ligand_name=ligand_name, backend="prolif")

    safe_pdb, shift = prolif_safe_receptor(
        receptor_pdb, Path(pose_sdf).parent
    )
    protein_mol, how = _protein_molecule(safe_pdb, result)
    if protein_mol is None:
        # Not an empty result. The receptor could not be read at all, and
        # returning a bare InteractionSet here would be indistinguishable
        # from a pose that genuinely touches nothing -- the caller would
        # write "no interactions to tabulate" and no output file would
        # carry any sign that the analysis never ran. Raising puts it in
        # front of the caller's warning handler instead.
        reason = result.notes[-1] if result.notes else "reason not recorded"
        # The note already reads "receptor could not be read for
        # analysis: ...", so do not say it twice.
        raise InteractionError(reason)
    log.debug("protein perceived via %s", how)

    supplier = prolif.sdf_supplier(str(pose_sdf))
    fingerprint = prolif.Fingerprint()
    # n_jobs=1 forces the in-process path. ProLIF's parallel path pickles
    # work through dill, which reads CPython's `co_lnotab` code attribute --
    # removed in Python 3.12 -- so on a newer interpreter the multiprocess
    # route fails with "'code' object has no attribute 'co_lnotab'". One
    # pose at a time is cheap anyway; parallelism here is across ligands.
    fingerprint.run_from_iterable(
        supplier, protein_mol, progress=False, n_jobs=1
    )

    frame = fingerprint.to_dataframe()
    # Columns are a MultiIndex of (ligand, protein_residue, interaction).
    for column in frame.columns:
        try:
            _ligand, residue, interaction = column
        except ValueError:
            continue
        if not frame[column].any():
            continue
        canonical = _PROLIF_MAP.get(str(interaction), str(interaction).lower())
        label = _unshift_label(_normalise_residue_label(str(residue)), shift)
        result.by_residue.setdefault(label, set()).add(canonical)

    return result


def _normalise_residue_label(raw: str) -> str:
    """Turn a backend's residue label into the canonical 'CHAIN:RESNUM'.

    ProLIF emits 'TYR38.A', PLIP emits '38A' or ('38', 'A'). Both become
    'A:38' so the two can be compared and so labels match the rest of the
    toolkit.
    """
    text = raw.strip()

    # ProLIF: RESNAME<resid>.<chain>
    match = re.match(r"^([A-Za-z]{1,3})?(-?\d+)([A-Za-z]?)\.?([A-Za-z0-9])?$", text)
    if match:
        _resname, number, icode, chain = match.groups()
        chain = chain or "A"
        return f"{chain}:{number}{icode or ''}"

    if ":" in text:
        return text

    return text


# ---------------------------------------------------------------------------
# PLIP
# ---------------------------------------------------------------------------


def analyse_plip(
    complex_pdb: Path,
    ligand_name: str,
    *,
    ligand_resname: str = "LIG",
) -> InteractionSet:
    """Analyse one pose with PLIP.

    PLIP takes a single PDB containing both receptor and ligand, with the
    ligand as HETATM.
    """
    deps.require("plip", reason="profile protein-ligand interactions")
    from plip.structure.preparation import PDBComplex  # noqa: PLC0415

    result = InteractionSet(ligand_name=ligand_name, backend="plip")

    complex_structure = PDBComplex()
    complex_structure.load_pdb(str(complex_pdb))
    complex_structure.analyze()

    for key, site in complex_structure.interaction_sets.items():
        if ligand_resname not in key:
            continue

        for attribute, canonical in _PLIP_MAP.items():
            for interaction in getattr(site, attribute, []) or []:
                residue_number = getattr(interaction, "resnr", None)
                chain = getattr(interaction, "reschain", None) or "A"
                if residue_number is None:
                    continue
                label = f"{chain}:{residue_number}"
                result.by_residue.setdefault(label, set()).add(canonical)

    return result


# ---------------------------------------------------------------------------
# Format conversion for the analysis tools
# ---------------------------------------------------------------------------


def pose_to_sdf(pose_pdbqt: Path, out_sdf: Path) -> Optional[Path]:
    """Convert a pose PDBQT to SDF with bond orders intact.

    Meeko's reader carries the templates assigned at preparation time, so it
    is tried first. Open Babel is the fallback and re-perceives bonds from
    geometry, which is less reliable for charged groups -- recorded in the
    log when it happens.
    """
    out_sdf = Path(out_sdf)
    out_sdf.parent.mkdir(parents=True, exist_ok=True)

    if deps.have("meeko") and deps.have("rdkit"):
        try:
            from rdkit import Chem  # noqa: PLC0415
            from meeko import PDBQTMolecule, RDKitMolCreate  # noqa: PLC0415

            pdbqt_mol = PDBQTMolecule.from_file(
                str(pose_pdbqt), skip_typing=True
            )
            mols = RDKitMolCreate.from_pdbqt_mol(pdbqt_mol)
            for mol in mols:
                if mol is None:
                    continue
                writer = Chem.SDWriter(str(out_sdf))
                writer.write(mol)
                writer.close()
                return out_sdf
        except Exception as exc:
            log.debug(
                "Meeko could not convert %s to SDF (%s); falling back to "
                "Open Babel",
                pose_pdbqt.name,
                exc,
            )

    import shutil  # noqa: PLC0415
    import subprocess  # noqa: PLC0415

    if shutil.which("obabel"):
        proc = subprocess.run(
            ["obabel", str(pose_pdbqt), "-O", str(out_sdf)],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0 and out_sdf.exists():
            log.debug(
                "converted %s with Open Babel; bond orders were re-perceived "
                "from geometry, so charged-group detection may be less "
                "reliable than via Meeko",
                pose_pdbqt.name,
            )
            return out_sdf

    return None


def build_complex_pdb(
    receptor_pdb: Path,
    pose_pdbqt: Path,
    out_pdb: Path,
    *,
    ligand_resname: str = "LIG",
) -> Path:
    """Concatenate receptor and pose into one PDB for PLIP."""
    out_pdb = Path(out_pdb)
    out_pdb.parent.mkdir(parents=True, exist_ok=True)

    lines: list[str] = []
    for line in Path(receptor_pdb).read_text().splitlines():
        if line[:6] in ("ATOM  ", "HETATM") or line[:3] == "TER":
            lines.append(line)

    serial = 90000
    for line in Path(pose_pdbqt).read_text().splitlines():
        if line[:6] not in ("ATOM  ", "HETATM"):
            continue
        serial += 1
        # PDBQT carries AutoDock types in the element columns, which a PDB
        # reader misinterprets, so the record is rebuilt with the ligand
        # residue name and a distinct chain.
        name = line[12:16]
        element = line[12:16].strip().lstrip("0123456789")[:1]
        lines.append(
            f"HETATM{serial:5d} {name}{' '}{ligand_resname:>3s} Z"
            f"{1:4d}{' '}   {line[30:38]}{line[38:46]}{line[46:54]}"
            f"{1.00:6.2f}{0.00:6.2f}          {element:>2s}"
        )

    lines.append("END")
    out_pdb.write_text("\n".join(lines) + "\n")
    return out_pdb


# ---------------------------------------------------------------------------
# Driver
# ---------------------------------------------------------------------------


def analyse_poses(
    receptor_pdb: Path,
    poses: Sequence[tuple[str, Path]],
    outdir: Path,
    *,
    backend: str = "auto",
) -> tuple[dict[str, dict[str, set[str]]], list[InteractionSet]]:
    """Analyse several poses.

    `poses` is a sequence of (ligand_name, pose_pdbqt).

    Returns (matrix_input, per_pose_results) where matrix_input maps ligand
    name -> residue label -> interaction types, ready for
    report.interaction_matrix.
    """
    chosen = choose_backend(backend)
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)

    log_decision(
        log,
        f"interaction backend = {chosen}",
        {
            "prolif": "ProLIF produces a residue x ligand fingerprint "
            "natively, which is what the frequency matrix needs",
            "plip": "PLIP is used because ProLIF is unavailable; the matrix "
            "is assembled from its per-interaction output",
            "both": "both backends are run so their results can be compared",
        }[chosen],
    )

    matrix: dict[str, dict[str, set[str]]] = {}
    results: list[InteractionSet] = []

    for ligand_name, pose_path in poses:
        backends = ["prolif", "plip"] if chosen == "both" else [chosen]
        per_pose: list[InteractionSet] = []

        for one in backends:
            try:
                if one == "prolif":
                    sdf = pose_to_sdf(
                        pose_path, outdir / f"{Path(pose_path).stem}.sdf"
                    )
                    if sdf is None:
                        log.warning(
                            "could not convert %s to SDF; skipping ProLIF",
                            Path(pose_path).name,
                        )
                        continue
                    analysis = analyse_prolif(receptor_pdb, sdf, ligand_name)
                else:
                    complex_pdb = build_complex_pdb(
                        receptor_pdb,
                        pose_path,
                        outdir / f"{Path(pose_path).stem}_complex.pdb",
                    )
                    analysis = analyse_plip(complex_pdb, ligand_name)
                per_pose.append(analysis)
                results.append(analysis)
            except Exception as exc:
                log.warning(
                    "%s analysis failed for %s: %s", one, ligand_name, exc
                )

        if not per_pose:
            continue

        # When both ran, the union is reported and the disagreement noted.
        combined: dict[str, set[str]] = defaultdict(set)
        for analysis in per_pose:
            for label, types in analysis.by_residue.items():
                combined[label] |= types
        matrix[ligand_name] = dict(combined)

        if len(per_pose) == 2:
            _log_cross_check(per_pose[0], per_pose[1])

    return matrix, results


def analyse_pose_series(
    receptor_pdb: Path,
    poses: "Sequence[tuple[str, int, Path]]",
    outdir: Path,
    *,
    backend: str = "auto",
) -> "list[tuple[str, int, InteractionSet]]":
    """Analyse several poses of the same ligands, keeping them apart.

    `analyse_poses` collapses everything it is given into one row per
    ligand, which is what the frequency matrix wants: that matrix asks
    which residues a compound engages, and the answer is about the
    compound. The 2D diagram asks a different question -- what *this*
    pose touches -- and answering it from the matrix would draw the
    top pose's contacts under every pose's label, which is worse than
    drawing nothing, because it looks like an answer.

    `poses` is a sequence of (ligand_name, pose_number, pose_pdbqt).
    """
    chosen = choose_backend(backend)
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)

    found: list[tuple[str, int, InteractionSet]] = []
    for ligand_name, pose_number, pose_path in poses:
        try:
            if chosen == "plip":
                complex_pdb = build_complex_pdb(
                    receptor_pdb,
                    pose_path,
                    outdir / f"{Path(pose_path).stem}_complex.pdb",
                )
                analysis = analyse_plip(complex_pdb, ligand_name)
            else:
                sdf = pose_to_sdf(
                    pose_path, outdir / f"{Path(pose_path).stem}.sdf"
                )
                if sdf is None:
                    log.warning(
                        "could not convert %s to SDF; skipping",
                        Path(pose_path).name,
                    )
                    continue
                analysis = analyse_prolif(receptor_pdb, sdf, ligand_name)
        except Exception as exc:
            # One bad pose must not cost the run the other eight.
            log.warning(
                "interaction analysis failed for %s pose %d: %s",
                ligand_name, pose_number, exc,
            )
            continue
        found.append((ligand_name, pose_number, analysis))
    return found


def write_pose_interactions(
    rows: "Sequence[tuple[str, int, InteractionSet]]", path: Path
) -> Path:
    """Write per-pose contacts as ligand, pose, residue, types.

    Long rather than wide: a pose engages a handful of residues out of
    hundreds, so a pose x residue grid would be mostly empty, and the
    set of residues differs from pose to pose anyway.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["ligand", "pose", "residue", "types"])
        for ligand_name, pose_number, analysis in rows:
            for label in sorted(analysis.by_residue):
                writer.writerow([
                    ligand_name,
                    pose_number,
                    label,
                    ",".join(sorted(analysis.by_residue[label])),
                ])
    return path


def _log_cross_check(first: InteractionSet, second: InteractionSet) -> None:
    """Report backend disagreement as definitional, not as a bug."""
    only_first = set(first.by_residue) - set(second.by_residue)
    only_second = set(second.by_residue) - set(first.by_residue)
    shared = set(first.by_residue) & set(second.by_residue)

    if not only_first and not only_second:
        log.info(
            "%s: %s and %s agree on all %d engaged residue(s)",
            first.ligand_name,
            first.backend,
            second.backend,
            len(shared),
        )
        return

    log.info(
        "%s: %s and %s agree on %d residue(s); %s found %d more, %s found "
        "%d more. ProLIF and PLIP use different distance and angle cutoffs "
        "for the same interaction names, so some disagreement is a "
        "definitional difference rather than an error.",
        first.ligand_name,
        first.backend,
        second.backend,
        len(shared),
        first.backend,
        len(only_first),
        second.backend,
        len(only_second),
    )
