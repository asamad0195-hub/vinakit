"""
Pose inspection: every binding mode, and how it compares to the crystal pose.

This module answers three questions the ranked table cannot:

1. **What did Vina actually produce for this ligand?** Not just the best
   affinity, but every mode, its score, and how far apart the modes are.
2. **Where is each mode, relative to the co-crystal ligand?** Expressed as a
   symmetry-corrected, *non-superimposed* RMSD -- the only kind that means
   anything here.
3. **Is the mode-1 score trustworthy for this ligand?** A ligand whose modes
   are scattered in space but within ~0.5 kcal/mol of each other has not
   been discriminated by the scoring function, however confident rank 1
   looks in the table.

On RMSD, again
--------------

The engine already makes this distinction and this module inherits it: RMSD
is computed with ``CalcRMS``, which enumerates symmetry-equivalent atom
mappings but does **not** superimpose. An *aligning* RMSD (``GetBestRMS``,
``obrms -m``) answers "is this the same shape?", which is never the question
when comparing a docked pose to a crystal pose -- a correctly-shaped ligand
docked into the wrong subsite scores near zero. Only the in-place value
tells you whether the pose is in the right place.

On the 2.0 A convention
-----------------------

2.0 A is the conventional threshold for "recovered the crystal pose", and it
is reported here, but it is a convention and not a law. It is also
**size-dependent**: for a small fragment 2.0 A can be most of the molecule,
and for a large flexible ligand a 2.1 A pose may have every pharmacophore
feature right while a 1.9 A pose has the hinge-binder flipped. The per-mode
table therefore reports the number, the verdict, and the ligand's heavy-atom
count together, so the reader can judge rather than read a tick.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any, Optional

from . import docking, validate
from .logging_setup import get_logger

log = get_logger("poses")


#: Conventional "pose recovered" cutoff, in Angstrom. See the module
#: docstring for why this is reported rather than enforced.
RECOVERY_RMSD = 2.0

#: A mode is "spatially distinct" from mode 1 beyond this RMSD. Vina's own
#: clustering already merges modes closer than ~1 A, so this is mainly a
#: label for the UI.
DISTINCT_MODE_RMSD = 2.0

#: If several modes sit within this affinity window, the scoring function has
#: not meaningfully separated them. 0.5 kcal/mol is well inside Vina's own
#: reported standard error (~2.5 kcal/mol on its training set), so treating
#: a 0.2 kcal/mol gap as a ranking is reading noise.
DEGENERATE_SCORE_WINDOW = 0.5


@dataclass
class ModeRecord:
    """One binding mode of one ligand."""

    mode: int
    affinity: float
    #: Vina's own RMSD of this mode from mode 1 (lower/upper bound).
    rmsd_from_mode1_lb: float = 0.0
    rmsd_from_mode1_ub: float = 0.0
    #: Symmetry-corrected, non-superimposed RMSD from the crystal ligand.
    #: ``None`` when there is no crystal ligand to compare against, which is
    #: the normal case for a prospective target.
    rmsd_from_crystal: Optional[float] = None
    #: Independent obrms cross-check of the same quantity.
    rmsd_from_crystal_obrms: Optional[float] = None
    #: True only when ``rmsd_from_crystal`` is below RECOVERY_RMSD.
    recovers_crystal_pose: Optional[bool] = None
    #: Path to this single-model pose file, for the 3D viewer.
    pose_file: Optional[str] = None
    #: Centre of geometry, for "did it drift out of the box" checks.
    centroid: Optional[tuple[float, float, float]] = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class LigandPoses:
    """Every mode produced for one ligand, plus what they collectively mean."""

    ligand: str
    out_pdbqt: Optional[str] = None
    heavy_atoms: int = 0
    modes: list[ModeRecord] = field(default_factory=list)
    #: Set when the modes are spatially scattered but energetically tied.
    score_degenerate: bool = False
    #: Human-readable notes to show beside this ligand's pose list.
    notes: list[str] = field(default_factory=list)
    error: str = ""

    @property
    def best_affinity(self) -> Optional[float]:
        return self.modes[0].affinity if self.modes else None

    @property
    def best_rmsd_from_crystal(self) -> Optional[float]:
        """Best-of-modes RMSD: tests *sampling*, not ranking."""
        values = [
            m.rmsd_from_crystal for m in self.modes if m.rmsd_from_crystal is not None
        ]
        return min(values) if values else None

    @property
    def mode1_rmsd_from_crystal(self) -> Optional[float]:
        """Mode-1 RMSD: tests *scoring*. The stricter and more honest test."""
        for mode in self.modes:
            if mode.mode == 1:
                return mode.rmsd_from_crystal
        return None

    def as_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["best_affinity"] = self.best_affinity
        data["best_rmsd_from_crystal"] = self.best_rmsd_from_crystal
        data["mode1_rmsd_from_crystal"] = self.mode1_rmsd_from_crystal
        return data


# ---------------------------------------------------------------------------
# Loading poses
# ---------------------------------------------------------------------------


def _load_pdbqt_mol(path: Path):
    """Read a PDBQT pose as an RDKit mol.

    Meeko's reader is preferred because it restores the bond orders that
    PDBQT throws away; RDKit's plain PDB reader guesses them from geometry,
    which is good enough for an RMSD over heavy atoms but not for anything
    chemical. The caller is told which path was used.
    """
    path = Path(path)
    try:
        from meeko import PDBQTMolecule, RDKitMolCreate

        pdbqt = PDBQTMolecule.from_file(str(path), skip_typing=True)
        mols = RDKitMolCreate.from_pdbqt_mol(pdbqt)
        mols = [m for m in mols if m is not None]
        if mols:
            return mols[0], "meeko"
    except Exception as exc:
        log.debug("meeko could not read %s: %s", path.name, exc)

    # Fall back to stripping PDBQT's trailing columns and reading as PDB.
    try:
        from rdkit import Chem

        lines = []
        for line in path.read_text().splitlines():
            if line.startswith(("ATOM", "HETATM")):
                lines.append(line[:66])
            elif line.startswith(("MODEL", "ENDMDL", "TER", "END")):
                lines.append(line)
        block = "\n".join(lines) + "\nEND\n"
        mol = Chem.MolFromPDBBlock(block, removeHs=False, sanitize=False)
        if mol is not None:
            return mol, "rdkit-pdb"
    except Exception as exc:
        log.debug("RDKit could not read %s: %s", path.name, exc)

    return None, "none"


def _centroid(mol) -> Optional[tuple[float, float, float]]:
    """Centre of geometry over heavy atoms."""
    try:
        conf = mol.GetConformer()
    except Exception:
        return None
    xs = ys = zs = 0.0
    n = 0
    for atom in mol.GetAtoms():
        if atom.GetAtomicNum() == 1:
            continue
        pos = conf.GetAtomPosition(atom.GetIdx())
        xs += pos.x
        ys += pos.y
        zs += pos.z
        n += 1
    if n == 0:
        return None
    return (round(xs / n, 3), round(ys / n, 3), round(zs / n, 3))


def _heavy_atom_count(mol) -> int:
    try:
        return sum(1 for a in mol.GetAtoms() if a.GetAtomicNum() != 1)
    except Exception:
        return 0


def analyse_ligand(
    out_pdbqt: Path,
    pose_dir: Path,
    *,
    crystal_sdf: Optional[Path] = None,
    ligand_name: Optional[str] = None,
    max_modes: Optional[int] = None,
) -> LigandPoses:
    """Expand one Vina output into per-mode records.

    ``crystal_sdf`` is the reference co-crystal ligand. When absent -- the
    normal case for a prospective target -- RMSD columns stay ``None`` and
    nothing pretends otherwise.
    """
    out_pdbqt = Path(out_pdbqt)
    name = ligand_name or out_pdbqt.stem.replace("_out", "")
    result = LigandPoses(ligand=name, out_pdbqt=str(out_pdbqt))

    if not out_pdbqt.exists():
        result.error = f"docked output not found: {out_pdbqt}"
        return result

    poses = docking.parse_out_pdbqt(out_pdbqt)
    if not poses:
        result.error = "no binding modes in the output PDBQT"
        return result

    pose_files = docking.split_poses(
        out_pdbqt, Path(pose_dir), stem=out_pdbqt.stem, max_poses=max_modes
    )

    reference = None
    if crystal_sdf is not None and Path(crystal_sdf).exists():
        reference = _load_reference(Path(crystal_sdf))
        if reference is None:
            result.notes.append(
                f"crystal reference {Path(crystal_sdf).name} could not be read; "
                "RMSD columns are unavailable for this ligand"
            )

    for index, pose in enumerate(poses):
        if max_modes is not None and index >= max_modes:
            break
        record = ModeRecord(
            mode=pose.mode,
            affinity=pose.affinity,
            rmsd_from_mode1_lb=pose.rmsd_lb,
            rmsd_from_mode1_ub=pose.rmsd_ub,
        )

        pose_file = pose_files[index] if index < len(pose_files) else None
        if pose_file is not None:
            record.pose_file = str(pose_file)
            mol, _reader = _load_pdbqt_mol(pose_file)
            if mol is not None:
                record.centroid = _centroid(mol)
                if not result.heavy_atoms:
                    result.heavy_atoms = _heavy_atom_count(mol)
                if reference is not None:
                    record.rmsd_from_crystal = validate.rmsd_rdkit(mol, reference)
                    if record.rmsd_from_crystal is not None:
                        record.recovers_crystal_pose = (
                            record.rmsd_from_crystal <= RECOVERY_RMSD
                        )
                    # An independent second opinion on the same number,
                    # from a different implementation of symmetry
                    # correction. RDKit's CalcRMS and Open Babel's obrms
                    # agree closely when both read the molecules the same
                    # way, so a disagreement is a signal that one of them
                    # has mis-perceived a bond order or a symmetry class.
                    # Silence here would be worse than a missing number: it
                    # is reported as None when obrms cannot be run, and the
                    # verdict is drawn from the RDKit value either way.
                    if crystal_sdf is not None:
                        record.rmsd_from_crystal_obrms = validate.rmsd_obrms(
                            pose_file, Path(crystal_sdf)
                        )
                        _note_rmsd_disagreement(result, record)

        result.modes.append(record)

    _annotate_degeneracy(result)
    return result


#: How far the two RMSD implementations may differ before it is worth
#: saying so. Rounding and hydrogen handling account for a few hundredths of
#: an Angstrom; anything near a tenth means they are not measuring the same
#: thing.
RMSD_AGREEMENT_TOLERANCE = 0.1


def _note_rmsd_disagreement(result: "LigandPoses", record: "ModeRecord") -> None:
    """Record it when RDKit and obrms do not agree on a pose's RMSD."""
    a = record.rmsd_from_crystal
    b = record.rmsd_from_crystal_obrms
    if a is None or b is None:
        return
    if abs(a - b) <= RMSD_AGREEMENT_TOLERANCE:
        return
    result.notes.append(
        f"mode {record.mode}: RDKit reports {a:.2f} A from the crystal pose "
        f"and Open Babel reports {b:.2f} A. The two use different symmetry "
        "perception, so a gap this size usually means one of them read a "
        "bond order or a symmetry class differently. Treat the number as "
        "uncertain to within that gap."
    )


def _load_reference(path: Path):
    """Read the crystal ligand, preferring an SDF with real bond orders."""
    try:
        from rdkit import Chem

        if path.suffix.lower() in {".sdf", ".mol"}:
            supplier = Chem.SDMolSupplier(str(path), removeHs=False, sanitize=False)
            for mol in supplier:
                if mol is not None:
                    return mol
            return None
        if path.suffix.lower() == ".pdbqt":
            mol, _ = _load_pdbqt_mol(path)
            return mol
        return Chem.MolFromPDBFile(str(path), removeHs=False, sanitize=False)
    except Exception as exc:
        log.debug("reference load failed for %s: %s", path.name, exc)
        return None


def _annotate_degeneracy(result: LigandPoses) -> None:
    """Flag ligands whose modes are spread out but energetically tied.

    This is the check that stops a reader trusting mode 1 when Vina has in
    effect returned several different answers with the same score.
    """
    if len(result.modes) < 2:
        return

    best = result.modes[0].affinity
    tied = [
        m
        for m in result.modes
        if abs(m.affinity - best) <= DEGENERATE_SCORE_WINDOW
    ]
    scattered = [m for m in tied if m.rmsd_from_mode1_lb >= DISTINCT_MODE_RMSD]

    if len(tied) > 1 and scattered:
        result.score_degenerate = True
        result.notes.append(
            f"{len(tied)} modes lie within {DEGENERATE_SCORE_WINDOW} kcal/mol of "
            f"the best, and {len(scattered)} of them are more than "
            f"{DISTINCT_MODE_RMSD} A from mode 1. The scoring function has not "
            "separated these poses: treat mode 1 as one of several candidates, "
            "not as the predicted binding mode."
        )


# ---------------------------------------------------------------------------
# Whole-run view
# ---------------------------------------------------------------------------


@dataclass
class RunPoses:
    """Per-mode records for every ligand in a run directory."""

    ligands: list[LigandPoses] = field(default_factory=list)
    crystal_sdf: Optional[str] = None
    crystal_resname: str = ""
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "ligands": [l.as_dict() for l in self.ligands],
            "crystal_sdf": self.crystal_sdf,
            "crystal_resname": self.crystal_resname,
            "notes": self.notes,
        }


def find_crystal_ligand(run_dir: Path) -> tuple[Optional[Path], str]:
    """Locate the co-crystal ligand the pipeline extracted, if any.

    Prefers the bond-order-corrected SDF the redocking control writes, since
    a PDB-derived reference has guessed bond orders and an SDF from the
    component dictionary does not.
    """
    run_dir = Path(run_dir)
    redock = run_dir / "redock"
    if redock.is_dir():
        # ``native_<RESN>.sdf`` is the observed pose; ``<RESN>_ideal.sdf`` is
        # the idealised component-dictionary copy used only for bond orders.
        for sdf in sorted(redock.glob("native_*.sdf")):
            return sdf, sdf.stem.replace("native_", "")

    receptor = run_dir / "receptor"
    if receptor.is_dir():
        for pdb in sorted(receptor.glob("native_*.pdb")):
            return pdb, pdb.stem.replace("native_", "")

    return None, ""


def analyse_run(
    run_dir: Path,
    *,
    max_modes: Optional[int] = None,
) -> RunPoses:
    """Expand every docked output in a finished run directory."""
    run_dir = Path(run_dir)
    out = RunPoses()

    crystal, resname = find_crystal_ligand(run_dir)
    if crystal is not None:
        out.crystal_sdf = str(crystal)
        out.crystal_resname = resname
    else:
        out.notes.append(
            "No co-crystal ligand was found in this run, so docked poses "
            "cannot be compared to an experimental pose. This is expected "
            "for a prospective target and is not an error."
        )

    docked_dir = run_dir / "docked"
    pose_dir = run_dir / "poses"
    if not docked_dir.is_dir():
        out.notes.append(f"no docked/ directory under {run_dir}")
        return out

    for out_pdbqt in sorted(docked_dir.glob("*_out.pdbqt")):
        out.ligands.append(
            analyse_ligand(
                out_pdbqt,
                pose_dir,
                crystal_sdf=crystal,
                max_modes=max_modes,
            )
        )

    # Sort by best affinity, most negative first, with failures last.
    out.ligands.sort(
        key=lambda l: (
            l.best_affinity if l.best_affinity is not None else math.inf
        )
    )
    return out


# ---------------------------------------------------------------------------
# Crystal-vs-docked comparison
# ---------------------------------------------------------------------------


@dataclass
class CrystalComparison:
    """How the docked poses of one ligand relate to the crystal pose."""

    ligand: str
    crystal_resname: str = ""
    heavy_atoms: int = 0
    #: Mode-1 RMSD: does the *scoring function* put the native pose first?
    mode1_rmsd: Optional[float] = None
    #: Best-of-modes RMSD: can the *search* reach the native pose at all?
    best_rmsd: Optional[float] = None
    #: Which mode was closest.
    best_mode: Optional[int] = None
    scoring_recovers: Optional[bool] = None
    sampling_recovers: Optional[bool] = None
    verdict: str = ""
    caveats: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def compare_to_crystal(ligand: LigandPoses, crystal_resname: str = "") -> CrystalComparison:
    """Separate the sampling question from the scoring question.

    These are reported apart because conflating them is how a docking study
    overstates itself: best-of-modes asks whether the search can find the
    native pose, while mode 1 asks whether the scoring function ranks it
    first. A screen depends on the second.
    """
    comparison = CrystalComparison(
        ligand=ligand.ligand,
        crystal_resname=crystal_resname,
        heavy_atoms=ligand.heavy_atoms,
    )

    comparison.mode1_rmsd = ligand.mode1_rmsd_from_crystal
    comparison.best_rmsd = ligand.best_rmsd_from_crystal

    for mode in ligand.modes:
        if (
            mode.rmsd_from_crystal is not None
            and comparison.best_rmsd is not None
            and abs(mode.rmsd_from_crystal - comparison.best_rmsd) < 1e-6
        ):
            comparison.best_mode = mode.mode
            break

    if comparison.mode1_rmsd is None:
        # Distinguish "this run has no crystal ligand" from "this run has
        # one, but it is a different compound". Both leave the RMSD columns
        # empty; only the first is a limitation of the run. The second is
        # the ordinary case in a screen, where one co-crystal ligand sits
        # alongside a library of unrelated compounds, and reporting it as a
        # missing reference reads like something went wrong.
        if crystal_resname:
            comparison.verdict = (
                f"{ligand.ligand} is not the co-crystal ligand "
                f"({crystal_resname}), so there is no experimental pose of "
                "this compound to measure against. RMSD is only meaningful "
                "between two conformations of the same molecule."
            )
        else:
            comparison.verdict = (
                "this run has no co-crystal ligand, so no docked pose can be "
                "compared with an experimental one"
            )
        return comparison

    comparison.scoring_recovers = comparison.mode1_rmsd <= RECOVERY_RMSD
    comparison.sampling_recovers = (
        comparison.best_rmsd is not None and comparison.best_rmsd <= RECOVERY_RMSD
    )

    if comparison.scoring_recovers:
        comparison.verdict = (
            f"mode 1 is {comparison.mode1_rmsd:.2f} A from the crystal pose "
            f"(within the conventional {RECOVERY_RMSD} A)"
        )
    elif comparison.sampling_recovers:
        comparison.verdict = (
            f"sampling reached the crystal pose (mode {comparison.best_mode}, "
            f"{comparison.best_rmsd:.2f} A) but scoring ranked it below mode 1, "
            f"which is {comparison.mode1_rmsd:.2f} A away"
        )
    else:
        comparison.verdict = (
            f"the crystal pose was not recovered: closest mode is "
            f"{comparison.best_rmsd:.2f} A away"
            if comparison.best_rmsd is not None
            else "the crystal pose was not recovered"
        )

    # Size-dependence of the threshold, stated rather than assumed away.
    if ligand.heavy_atoms and ligand.heavy_atoms <= 16:
        comparison.caveats.append(
            f"This ligand has only {ligand.heavy_atoms} heavy atoms. For a "
            f"molecule this small, {RECOVERY_RMSD} A is a large fraction of "
            "its own size, so the conventional cutoff is lenient here."
        )
    elif ligand.heavy_atoms >= 35:
        comparison.caveats.append(
            f"This ligand has {ligand.heavy_atoms} heavy atoms. A large "
            "flexible molecule can sit just outside the cutoff with every "
            "key contact correct, or just inside it with a core flipped; "
            "look at the pose, not only the number."
        )

    if ligand.score_degenerate:
        comparison.caveats.append(
            "Several modes of this ligand are energetically tied, so which "
            "one is 'mode 1' is partly arbitrary."
        )

    return comparison


def compare_run_to_crystal(run: RunPoses) -> list[CrystalComparison]:
    """Crystal comparison for every ligand in a run."""
    return [compare_to_crystal(l, run.crystal_resname) for l in run.ligands]
