"""
Cross-validation: the checks that catch silently wrong results.

A docking pipeline almost never crashes when it is wrong. It returns a
well-formatted table of plausible numbers for a calculation that did not
measure what you think. Everything here exists to make a specific such
failure visible.

The RMSD question, settled empirically
--------------------------------------

A redocking check is only meaningful if the RMSD is computed **in place**,
with no superposition. An aligning RMSD reports a near-zero value for a
correctly-shaped pose in completely the wrong place and orientation, which
makes the validation gate structurally incapable of failing.

Measured on this machine (Open Babel 3.2.1, RDKit 2026.09), with a pose
translated exactly 5 A from its reference:

    rdMolAlign.CalcRMS      -> 5.000   correct, no alignment
    rdMolAlign.GetBestRMS   -> 0.000   ALIGNS: unusable as a gate
    obrms (no flags)        -> 5.000   correct, no alignment
    obrms -m / --minimize   -> ~0      ALIGNS: unusable as a gate

So: ``CalcRMS`` is the primary route and ``obrms`` with no flags is the
independent cross-check. ``GetBestRMS`` and ``obrms -m`` are never used.
Note that Open Babel 3.2.1 has no ``--nofit`` option -- not passing ``-m``
is what gives in-place behaviour.

Both routes need correct bond orders on both molecules to match atoms
through graph symmetry, which is why the docked pose is rebuilt through
Meeko's template rather than re-perceived from the PDBQT.
"""

from __future__ import annotations

import math
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Sequence

from . import defaults, deps
from .gridbox import GridBox
from .logging_setup import get_logger

log = get_logger("validate")


# ---------------------------------------------------------------------------
# Check results
# ---------------------------------------------------------------------------

#: Severity levels. "fail" means the result should not be used.
PASS = "pass"
WARN = "warn"
FAIL = "fail"
SKIP = "skip"


@dataclass
class Check:
    """One validation check."""

    name: str
    status: str
    message: str
    #: What the user should do about it.
    remedy: str = ""
    #: Numeric value, where one applies.
    value: Optional[float] = None

    @property
    def ok(self) -> bool:
        return self.status in {PASS, SKIP}


@dataclass
class ValidationReport:
    """All checks for a run."""

    checks: list[Check] = field(default_factory=list)

    def add(
        self,
        name: str,
        status: str,
        message: str,
        *,
        remedy: str = "",
        value: Optional[float] = None,
    ) -> Check:
        check = Check(
            name=name, status=status, message=message, remedy=remedy, value=value
        )
        self.checks.append(check)
        level = {
            PASS: log.info,
            SKIP: log.debug,
            WARN: log.warning,
            FAIL: log.error,
        }[status]
        level("[%s] %s: %s", status.upper(), name, message)
        if remedy and status in {WARN, FAIL}:
            level("          remedy: %s", remedy)
        return check

    @property
    def failures(self) -> list[Check]:
        return [c for c in self.checks if c.status == FAIL]

    @property
    def warnings(self) -> list[Check]:
        return [c for c in self.checks if c.status == WARN]

    @property
    def passed(self) -> bool:
        return not self.failures

    def summary_lines(self) -> list[str]:
        counts = {
            level: sum(1 for c in self.checks if c.status == level)
            for level in (PASS, WARN, FAIL, SKIP)
        }
        lines = [
            f"checks: {counts[PASS]} passed, {counts[WARN]} warning(s), "
            f"{counts[FAIL]} failure(s), {counts[SKIP]} skipped",
        ]
        for check in self.checks:
            if check.status == SKIP:
                continue
            marker = {PASS: "ok  ", WARN: "WARN", FAIL: "FAIL"}[check.status]
            lines.append(f"  [{marker}] {check.name}: {check.message}")
            if check.remedy and check.status in {WARN, FAIL}:
                lines.append(f"           -> {check.remedy}")
        return lines


# ---------------------------------------------------------------------------
# Symmetry-corrected, in-place RMSD
# ---------------------------------------------------------------------------


def rmsd_rdkit(
    probe_mol,
    reference_mol,
) -> Optional[float]:
    """Symmetry-aware RMSD with no superposition, via RDKit.

    Uses ``CalcRMS``, which enumerates substructure matches to handle
    symmetry but does **not** align. ``GetBestRMS`` is deliberately not used:
    it superimposes, which would make the redocking gate unfailable.
    """
    try:
        from rdkit import Chem  # noqa: PLC0415
        from rdkit.Chem import rdMolAlign  # noqa: PLC0415
    except ImportError:
        return None

    try:
        probe = Chem.RemoveHs(probe_mol)
        reference = Chem.RemoveHs(reference_mol)
        return float(rdMolAlign.CalcRMS(probe, reference))
    except Exception as exc:
        log.debug("CalcRMS failed: %s", exc)
        return None


#: obrms prints ``RMSD <reference title>:<test title> <value>``, and the
#: titles are usually file paths, which contain both colons' worth of
#: punctuation and digits. Anchoring on the end of the line is the only
#: reliable way to find the number: a pattern such as ``RMSD\s*:\s*(...)``
#: expects the colon immediately after the word and matches nothing that
#: Open Babel 3.1 actually prints.
_OBRMS_VALUE = re.compile(r"^RMSD\b.*?\s(-?[0-9.]+(?:[eE][+-]?\d+)?|inf|nan)\s*$")


def _parse_obrms(text: str) -> Optional[float]:
    """Read the RMSD out of obrms' output, rejecting non-finite answers.

    ``inf`` is obrms' way of saying it could not map the two molecules onto
    each other, and ``nan`` means the arithmetic failed. Neither is a
    measurement, so neither is returned as one.
    """
    for line in text.splitlines():
        match = _OBRMS_VALUE.match(line.strip())
        if not match:
            continue
        try:
            value = float(match.group(1))
        except ValueError:
            continue
        if math.isfinite(value):
            return value
    return None


def rmsd_obrms(probe_file: Path, reference_file: Path) -> Optional[float]:
    """Symmetry-aware RMSD via Open Babel's obrms, as an independent check.

    Called with **no flags**: verified on this machine to report in-place
    RMSD. ``-m``/``--minimize`` superimposes and must never be passed here.
    Open Babel 3.1 has no ``--nofit`` option; the default is already
    fit-free.

    Both argument orders are tried. ``obrms reference test`` is the
    documented order, but obrms matches the two molecules by graph
    isomorphism, and that match can fail in one direction and succeed in
    the other when the two files state their chemistry differently -- which
    is the normal case here, because a docked pose arrives as a PDBQT with
    AutoDock atom types and the crystal reference as an SDF with explicit
    bond orders. When the documented order reports ``inf``, swapping the
    files often produces the number, and RMSD is symmetric, so the answer
    is the same measurement either way.
    """
    binary = shutil.which("obrms")
    if not binary:
        return None

    orders = (
        (reference_file, probe_file),  # documented
        (probe_file, reference_file),  # same measurement, other perception
    )
    for first, second in orders:
        try:
            proc = subprocess.run(
                [binary, str(first), str(second)],
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None

        if proc.returncode != 0:
            log.debug("obrms failed: %s", proc.stderr.strip()[:200])
            continue

        value = _parse_obrms(proc.stdout)
        if value is not None:
            return value

    log.debug(
        "obrms could not match %s against %s in either order",
        probe_file.name,
        reference_file.name,
    )
    return None


def mol_from_pdbqt(path: Path, template_smiles: Optional[str] = None):
    """Rebuild an RDKit molecule from a PDBQT with correct bond orders.

    Bond orders matter: both RMSD routes match atoms through the molecular
    graph, and a graph built by re-perceiving bonds from coordinates is a
    different graph, so symmetry matching either fails or pairs the wrong
    atoms. Meeko's reader carries the templates from preparation time and is
    tried first; a SMILES template is the fallback.
    """
    try:
        from rdkit import Chem  # noqa: PLC0415
    except ImportError:
        return None

    path = Path(path)

    if deps.have("meeko"):
        try:
            from meeko import PDBQTMolecule  # noqa: PLC0415
            from meeko import RDKitMolCreate  # noqa: PLC0415

            pdbqt_mol = PDBQTMolecule.from_file(str(path), skip_typing=True)
            mols = RDKitMolCreate.from_pdbqt_mol(pdbqt_mol)
            for mol in mols:
                if mol is not None:
                    return mol
        except Exception as exc:
            log.debug("Meeko PDBQT reader failed for %s: %s", path.name, exc)

    # Fallback: read coordinates as PDB, then impose bond orders from a
    # SMILES template if one was supplied.
    text = "\n".join(
        line
        for line in path.read_text().splitlines()
        if line[:6] in ("ATOM  ", "HETATM")
    )
    # PDBQT atom-type columns confuse the PDB reader's element guessing;
    # truncating to 66 characters leaves standard PDB fields only.
    trimmed = "\n".join(line[:66] for line in text.splitlines())
    mol = Chem.MolFromPDBBlock(trimmed, sanitize=False, removeHs=False)
    if mol is None:
        return None

    if template_smiles:
        try:
            from rdkit.Chem import AllChem  # noqa: PLC0415

            template = Chem.MolFromSmiles(template_smiles)
            if template is not None:
                return AllChem.AssignBondOrdersFromTemplate(template, mol)
        except Exception as exc:
            log.debug("AssignBondOrdersFromTemplate failed: %s", exc)

    try:
        Chem.SanitizeMol(mol)
    except Exception:
        pass
    return mol


# ---------------------------------------------------------------------------
# Structural checks
# ---------------------------------------------------------------------------


def check_structure(
    report: ValidationReport,
    structure,
    reconciliation,
) -> None:
    """Checks on the input structure, before anything is prepared."""
    # Experimental method and resolution.
    if reconciliation.method and "NMR" in reconciliation.method.upper():
        report.add(
            "experiment-type",
            WARN,
            f"the structure is an {reconciliation.method} model",
            remedy="NMR model 1 is a poor docking receptor: side-chain "
            "positions are weakly restrained and there is no electron "
            "density. Prefer a crystal structure, or dock the whole ensemble "
            "and report the spread.",
        )
    elif reconciliation.resolution is not None:
        if reconciliation.resolution > 3.0:
            report.add(
                "resolution",
                WARN,
                f"resolution is {reconciliation.resolution:.2f} A",
                remedy="Above ~3 A, side-chain positions are unreliable. "
                "Score differences below about 1 kcal/mol should not be "
                "interpreted.",
                value=reconciliation.resolution,
            )
        else:
            report.add(
                "resolution",
                PASS,
                f"resolution {reconciliation.resolution:.2f} A",
                value=reconciliation.resolution,
            )

    if reconciliation.n_models > 1:
        report.add(
            "multi-model",
            WARN,
            f"{reconciliation.n_models} models in the file; model 1 was used",
            remedy="This is a methodological choice that belongs in your "
            "methods section. Consider docking the ensemble.",
        )

    # Gaps and chain breaks.
    total_missing = reconciliation.total_missing_residues
    if total_missing == 0:
        report.add(
            "sequence-completeness",
            PASS,
            "no unobserved residues: SEQRES and ATOM records agree",
        )
    else:
        report.add(
            "sequence-completeness",
            WARN,
            f"{total_missing} residue(s) unobserved across "
            f"{sum(len(r.gaps) for r in reconciliation.chains.values())} gap(s)",
            remedy="Gaps near the binding site matter; distant ones do not. "
            "Check the per-gap repair plan.",
            value=float(total_missing),
        )

    for chain, chain_report in reconciliation.chains.items():
        if chain_report.seqres_missing:
            report.add(
                f"seqres-chain-{chain}",
                WARN,
                f"chain {chain} has no usable SEQRES record",
                remedy="Unobserved residues cannot be detected for this "
                "chain. Only side-chain completeness and geometric chain "
                "breaks were checked.",
            )

        # Reconcile the two independent gap detectors. Disagreement is
        # informative: it usually means the numbering is wrong.
        for gap in chain_report.gaps:
            if gap.is_terminal or gap.before is None or gap.after is None:
                continue
            # The maximum span n missing residues can bridge is about
            # 3.8 A per residue (Ca-Ca), plus one for each flank.
            max_span = 3.8 * (gap.length + 1)
            matching_break = next(
                (
                    b
                    for b in chain_report.chain_breaks
                    if b.before.endswith(str(gap.before[0]))
                ),
                None,
            )
            if matching_break and matching_break.distance > max_span:
                report.add(
                    f"gap-geometry-{chain}-{gap.before[0]}",
                    FAIL,
                    f"the {gap.length}-residue gap after {chain}:"
                    f"{gap.before[0]} must bridge "
                    f"{matching_break.distance:.1f} A, but "
                    f"{gap.length} residues can span at most "
                    f"{max_span:.1f} A",
                    remedy="The alignment or the residue numbering is wrong "
                    "(domain swap, chain mis-assignment, or a SEQRES that "
                    "does not match the coordinates). Do not model this gap.",
                    value=matching_break.distance,
                )


def check_box(
    report: ValidationReport,
    box: GridBox,
    *,
    library_min_edge: Optional[float] = None,
) -> None:
    """Checks on the grid box."""
    # A blind box is over the cap by construction -- that is what blind
    # docking is. Failing the run every single time would make the failure
    # carry no information, and a check that always cries wolf teaches
    # people to skim past the ones that matter. So when the whole protein
    # was asked for deliberately, this is reported as a warning: the
    # number and the consequence are stated in full, but the run is not
    # marked failed for doing what it was told. Any other box over the cap
    # still fails, because there the volume is an accident.
    blind = box.source == "blind"
    if box.volume > defaults.BOX_VOLUME_MAX:
        report.add(
            "box-volume",
            WARN if blind else FAIL,
            f"search volume {box.volume:.0f} A^3 exceeds the "
            f"{defaults.BOX_VOLUME_MAX:.0f} A^3 cap"
            + (" (expected for blind docking)" if blind else ""),
            remedy=(
                "Sampling density at a fixed exhaustiveness falls as the "
                "volume grows, so scores stop being reproducible and stop "
                "being comparable between ligands. "
                + (
                    f"Use exhaustiveness >= {box.recommended_exhaustiveness}, "
                    "repeat with different seeds, and treat the result as a "
                    "shortlist of regions to re-dock in a focused box -- not "
                    "as affinities."
                    if blind
                    else "Shrink the box or split the site."
                )
            ),
            value=box.volume,
        )
    elif box.volume > defaults.BOX_VOLUME_PREFERRED:
        report.add(
            "box-volume",
            WARN,
            f"search volume {box.volume:.0f} A^3 is above the "
            f"{defaults.BOX_VOLUME_PREFERRED:.0f} A^3 preferred for a screen",
            remedy=f"Use exhaustiveness >= "
            f"{box.recommended_exhaustiveness} and confirm convergence with "
            "seed replicates.",
            value=box.volume,
        )
    else:
        report.add(
            "box-volume",
            PASS,
            f"search volume {box.volume:.0f} A^3",
            value=box.volume,
        )

    if box.source == "blind":
        report.add(
            "box-source",
            WARN,
            "blind docking over the whole protein",
            remedy="Scores from a blind run are not comparable between "
            "ligands, because different ligands settle in different "
            "crevices. Treat the output as a pocket-finding hint only.",
        )

    if library_min_edge is not None:
        tight = [
            axis
            for axis, edge in zip("xyz", box.size)
            if edge < library_min_edge
        ]
        if tight:
            report.add(
                "box-vs-library",
                FAIL,
                f"axes {', '.join(tight)} are smaller than the "
                f"{library_min_edge:.1f} A needed for the largest library "
                "ligand",
                remedy="Vina discards protruding poses silently, so the "
                "largest compounds would be scored on truncated pose space. "
                "Raise --box-size.",
                value=library_min_edge,
            )
        else:
            report.add(
                "box-vs-library",
                PASS,
                f"every axis holds the largest library ligand "
                f"({library_min_edge:.1f} A needed)",
            )

    for warning in box.warnings:
        report.add("box-geometry", WARN, warning)


def check_pose_in_box(
    report: ValidationReport,
    pose_pdbqt: Path,
    box: GridBox,
    *,
    name: str = "",
) -> None:
    """Flag poses that touch a box face.

    Note what this does *not* check. "Are all atoms inside the box" is
    almost useless, because Vina enforces containment by construction -- it
    discards protruding poses rather than reporting them. The meaningful
    signal is a pose pressed up against a face, which means the box
    truncated the search.
    """
    coords: list[tuple[float, float, float]] = []
    for line in Path(pose_pdbqt).read_text().splitlines():
        if line[:6] in ("ATOM  ", "HETATM"):
            try:
                coords.append(
                    (float(line[30:38]), float(line[38:46]), float(line[46:54]))
                )
            except ValueError:
                continue

    if not coords:
        report.add(
            f"pose-geometry{f'-{name}' if name else ''}",
            WARN,
            f"no coordinates could be read from {Path(pose_pdbqt).name}",
        )
        return

    label = f"-{name}" if name else ""
    clearances: list[float] = []
    outside = False
    for axis in range(3):
        low = box.center[axis] - box.size[axis] / 2.0
        high = box.center[axis] + box.size[axis] / 2.0
        axis_min = min(c[axis] for c in coords)
        axis_max = max(c[axis] for c in coords)
        if axis_min < low or axis_max > high:
            outside = True
        clearances.append(min(axis_min - low, high - axis_max))

    tightest = min(clearances)

    if outside:
        report.add(
            f"pose-in-box{label}",
            FAIL,
            "the pose extends outside the grid box",
            remedy="This should not happen with Vina and suggests the box "
            "used for analysis differs from the one used for docking.",
            value=tightest,
        )
    elif tightest < defaults.BOX_FACE_CONTACT:
        report.add(
            f"pose-in-box{label}",
            WARN,
            f"the pose comes within {tightest:.2f} A of a box face",
            remedy="The box truncated the search for this ligand, so its "
            "score is a lower bound on what a larger box would find. "
            "Re-dock it with a larger box.",
            value=tightest,
        )
    else:
        report.add(
            f"pose-in-box{label}",
            PASS,
            f"{tightest:.2f} A clearance from the nearest box face",
            value=tightest,
        )


def check_pdbqt(
    report: ValidationReport,
    pdbqt: Path,
    *,
    kind: str = "receptor",
) -> None:
    """Integrity checks on a PDBQT file.

    Charge integrity is deliberately *not* the focus. Vina's scoring
    function has no electrostatic term, so a receptor's summed partial
    charge tells you very little about whether the file will dock correctly.
    What matters is atom typing, the absence of explicit nonpolar hydrogens,
    and -- for a receptor -- the absence of torsion records that would make
    Vina treat it as a flexible ligand.
    """
    #: AutoDock atom types Vina understands.
    known_types = {
        "C", "A", "N", "NA", "NS", "OA", "OS", "S", "SA", "P", "F", "Cl",
        "CL", "Br", "BR", "I", "H", "HD", "HS", "Mg", "MG", "Mn", "MN",
        "Zn", "ZN", "Ca", "CA", "Fe", "FE", "Cu", "CU", "Ni", "NI", "Co",
        "CO", "Se", "SE", "W",
    }

    text = Path(pdbqt).read_text()
    lines = text.splitlines()

    n_atoms = 0
    nonpolar_h = 0
    unknown: dict[str, int] = {}
    nan_coords = 0
    has_root = False
    torsdof: Optional[int] = None

    for line in lines:
        if line.startswith("ROOT"):
            has_root = True
        if line.startswith("TORSDOF"):
            try:
                torsdof = int(line.split()[1])
            except (IndexError, ValueError):
                pass
        if line[:6] not in ("ATOM  ", "HETATM"):
            continue
        n_atoms += 1

        atom_type = line[77:79].strip() if len(line) >= 78 else ""
        if atom_type and atom_type not in known_types:
            unknown[atom_type] = unknown.get(atom_type, 0) + 1

        # HD is a polar hydrogen (donor); a bare H type in a Vina PDBQT
        # means nonpolar hydrogens were not merged.
        if atom_type == "H":
            nonpolar_h += 1

        try:
            for start in (30, 38, 46):
                value = float(line[start : start + 8])
                if math.isnan(value) or math.isinf(value):
                    nan_coords += 1
        except (IndexError, ValueError):
            nan_coords += 1

    if n_atoms == 0:
        report.add(
            f"{kind}-pdbqt",
            FAIL,
            f"{Path(pdbqt).name} contains no atoms",
            remedy="Preparation produced an empty file. Check the "
            "preparation log.",
        )
        return

    report.add(
        f"{kind}-pdbqt-atoms", PASS, f"{n_atoms} atoms", value=float(n_atoms)
    )

    if nan_coords:
        report.add(
            f"{kind}-pdbqt-coords",
            FAIL,
            f"{nan_coords} non-finite coordinate value(s)",
            remedy="The file is corrupt; re-run preparation.",
        )

    if nonpolar_h:
        report.add(
            f"{kind}-pdbqt-hydrogens",
            FAIL,
            f"{nonpolar_h} explicit nonpolar hydrogen(s) (type H rather "
            "than HD)",
            remedy="Vina expects a united-atom representation with nonpolar "
            "hydrogens merged. Every score computed from this file would be "
            "wrong. Re-prepare with Meeko, which merges them by default.",
            value=float(nonpolar_h),
        )
    else:
        report.add(
            f"{kind}-pdbqt-hydrogens",
            PASS,
            "nonpolar hydrogens are merged, as Vina expects",
        )

    if unknown:
        listed = ", ".join(f"{k} x{v}" for k, v in sorted(unknown.items()))
        report.add(
            f"{kind}-pdbqt-types",
            FAIL,
            f"atom types Vina does not recognise: {listed}",
            remedy="Vina has no parameters for these elements and will "
            "either error or silently mistype them. Boron, silicon, tin and "
            "arsenic are the usual offenders in screening libraries; "
            "selenomethionine should have been converted to methionine.",
        )
    else:
        report.add(f"{kind}-pdbqt-types", PASS, "all atom types are valid")

    if kind == "receptor" and (has_root or torsdof is not None):
        report.add(
            "receptor-pdbqt-rigid",
            FAIL,
            "the receptor PDBQT carries ROOT/TORSDOF torsion records",
            remedy="Vina may treat the receptor as a flexible ligand. "
            "Re-prepare it as a rigid receptor (Meeko, or obabel -xr).",
        )
    elif kind == "receptor":
        report.add(
            "receptor-pdbqt-rigid", PASS, "no torsion records: rigid receptor"
        )

    if kind == "ligand" and torsdof is not None:
        if torsdof > defaults.ROTATABLE_BOND_WARN:
            report.add(
                "ligand-pdbqt-torsions",
                WARN,
                f"{torsdof} active torsions",
                remedy="Vina's search degrades beyond about 10-12 torsions. "
                "Raise exhaustiveness for this ligand, or place it in a "
                "separate tier -- mixing it into a ranking with rigid "
                "ligands is not comparable.",
                value=float(torsdof),
            )


# ---------------------------------------------------------------------------
# Redocking
# ---------------------------------------------------------------------------


@dataclass
class RedockResult:
    """Outcome of redocking a co-crystal ligand."""

    #: RMSD of Vina's top-ranked pose. Tests scoring *and* sampling.
    mode1_rmsd: Optional[float] = None
    #: Best RMSD over all reported modes. Tests sampling alone.
    best_rmsd: Optional[float] = None
    #: Which mode achieved best_rmsd.
    best_mode: Optional[int] = None
    #: Independent cross-check from obrms.
    obrms_rmsd: Optional[float] = None
    n_modes: int = 0
    native_score: Optional[float] = None
    redocked_score: Optional[float] = None
    notes: list[str] = field(default_factory=list)

    @property
    def mode1_pass(self) -> bool:
        return (
            self.mode1_rmsd is not None
            and self.mode1_rmsd <= defaults.REDOCK_RMSD_PASS
        )

    @property
    def sampling_pass(self) -> bool:
        return (
            self.best_rmsd is not None
            and self.best_rmsd <= defaults.REDOCK_RMSD_PASS
        )


def check_redock(
    report: ValidationReport,
    result: RedockResult,
) -> None:
    """Interpret a redocking result.

    Mode 1 and best-of-all-modes are reported **separately**, because
    conflating them is the classic way a docking study overstates itself.
    They answer different questions:

      * best-of-modes tests whether the *search* can find the native pose.
      * mode 1 tests whether the *scoring function* ranks it first.

    A run where best-of-modes is 1.2 A but mode 1 is 5 A has working
    sampling and a scoring function that cannot rank -- which is both the
    honest finding and the one that matters for a screen, since a screen
    depends entirely on ranking.
    """
    if result.mode1_rmsd is None and result.best_rmsd is None:
        report.add(
            "redock",
            SKIP,
            "redocking was not performed (no co-crystal ligand, or RMSD "
            "could not be computed)",
        )
        return

    if result.best_rmsd is not None:
        status = PASS if result.sampling_pass else FAIL
        report.add(
            "redock-sampling",
            status,
            f"best of {result.n_modes} mode(s) is "
            f"{result.best_rmsd:.2f} A from the crystal pose"
            + (f" (mode {result.best_mode})" if result.best_mode else ""),
            remedy=""
            if result.sampling_pass
            else "The search never found the native pose. Check the box "
            "centre and size first, then raise exhaustiveness. This is a "
            "plumbing or sampling problem, not a scoring problem.",
            value=result.best_rmsd,
        )

    if result.mode1_rmsd is not None:
        if result.mode1_rmsd <= defaults.REDOCK_RMSD_TIGHT:
            status, comment = PASS, "tight agreement"
        elif result.mode1_pass:
            status, comment = PASS, "within the conventional 2.0 A"
        else:
            status, comment = FAIL, "top-ranked pose is not the native one"
        report.add(
            "redock-scoring",
            status,
            f"mode 1 is {result.mode1_rmsd:.2f} A from the crystal pose "
            f"({comment})",
            remedy=""
            if result.mode1_pass
            else (
                "Sampling found the native pose but the scoring function did "
                "not rank it first, so rankings from this screen are "
                "unreliable. Consider --scoring vinardo, and treat the hit "
                "list as a shortlist for rescoring rather than a ranking."
                if result.sampling_pass
                else "Both sampling and scoring failed; fix the box and "
                "receptor preparation before interpreting any result."
            ),
            value=result.mode1_rmsd,
        )

    # Cross-check between the two independent RMSD implementations.
    if result.obrms_rmsd is not None and result.mode1_rmsd is not None:
        delta = abs(result.obrms_rmsd - result.mode1_rmsd)
        if delta > 0.5:
            report.add(
                "redock-rmsd-crosscheck",
                WARN,
                f"RDKit CalcRMS ({result.mode1_rmsd:.2f} A) and obrms "
                f"({result.obrms_rmsd:.2f} A) disagree by {delta:.2f} A",
                remedy="Usually a bond-order or atom-matching difference "
                "between the two molecular graphs. Check that the reference "
                "ligand has correct bond orders assigned from its ideal "
                "SDF.",
                value=delta,
            )
        else:
            report.add(
                "redock-rmsd-crosscheck",
                PASS,
                f"RDKit and obrms agree to {delta:.2f} A",
                value=delta,
            )

    report.add(
        "redock-interpretation",
        WARN,
        "a successful redock does not validate a prospective screen",
        remedy="Self-docking into a holo structure whose side chains were "
        "refined with this very ligand present is the easiest possible test; "
        "70-90% success is routine. It validates the box, the file-format "
        "plumbing, and that sampling can reach the native minimum. It says "
        "nothing about ranking ability, which is what a screen depends on. "
        "Only enrichment against actives plus property-matched decoys tests "
        "that.",
    )


# ---------------------------------------------------------------------------
# Seed convergence
# ---------------------------------------------------------------------------


@dataclass
class ConvergenceResult:
    """Best scores across independent seeds for one ligand."""

    ligand_name: str
    scores: list[float] = field(default_factory=list)
    #: Fraction of seeds whose top pose matches the modal top pose.
    pose_reproducibility: Optional[float] = None

    @property
    def spread(self) -> Optional[float]:
        """Range, which is more robust than an SD from a handful of seeds."""
        if len(self.scores) < 2:
            return None
        return max(self.scores) - min(self.scores)

    @property
    def sd(self) -> Optional[float]:
        if len(self.scores) < 2:
            return None
        mean = sum(self.scores) / len(self.scores)
        variance = sum((s - mean) ** 2 for s in self.scores) / (
            len(self.scores) - 1
        )
        return math.sqrt(variance)


def check_convergence(
    report: ValidationReport,
    results: Sequence[ConvergenceResult],
) -> None:
    """Interpret seed-replicate results.

    The **range** is used in preference to the standard deviation: the
    sampling distribution of an SD from five observations is itself wide
    (roughly +/-35%), so thresholding on it both misses real problems and
    raises false alarms.
    """
    if not results:
        report.add("convergence", SKIP, "seed replicates were not run")
        return

    worst = max(
        (r for r in results if r.spread is not None),
        key=lambda r: r.spread or 0.0,
        default=None,
    )
    if worst is None or worst.spread is None:
        report.add("convergence", SKIP, "not enough replicates to measure")
        return

    if worst.spread > defaults.SEED_SPREAD_WARN:
        report.add(
            "convergence",
            WARN,
            f"{worst.ligand_name} varies by {worst.spread:.2f} kcal/mol "
            f"across {len(worst.scores)} seeds",
            remedy=f"The search is under-converged. Raise exhaustiveness "
            f"above the current setting, or shrink the box. Note that score "
            f"differences smaller than {worst.spread:.2f} kcal/mol anywhere "
            "in this screen are within sampling noise.",
            value=worst.spread,
        )
    else:
        report.add(
            "convergence",
            PASS,
            f"worst-case spread across seeds is {worst.spread:.2f} kcal/mol",
            value=worst.spread,
        )

    poorly_reproduced = [
        r
        for r in results
        if r.pose_reproducibility is not None and r.pose_reproducibility < 0.6
    ]
    if poorly_reproduced:
        report.add(
            "pose-reproducibility",
            WARN,
            f"{len(poorly_reproduced)} ligand(s) gave a different top pose in "
            "more than 40% of seeds",
            remedy="Score spread can look small while poses differ wildly, "
            "which is common on large or flat sites. These ligands' poses "
            "should not be interpreted.",
        )


# ---------------------------------------------------------------------------
# Ranking honesty
# ---------------------------------------------------------------------------


def check_ranking(
    report: ValidationReport,
    scores: Sequence[float],
) -> None:
    """State how many compounds are indistinguishable from the best.

    Ranking a large library with a function whose error against experiment
    is several kcal/mol is a multiple-comparison problem that a bare ranked
    list conceals.
    """
    usable = [s for s in scores if s is not None]
    if len(usable) < 2:
        report.add("ranking", SKIP, "too few scores to assess")
        return

    best = min(usable)
    within = sum(
        1 for s in usable if s - best <= defaults.SCORE_INDISTINGUISHABLE
    )
    fraction = within / len(usable)

    status = WARN if fraction > 0.1 else PASS
    report.add(
        "ranking-resolution",
        status,
        f"{within} of {len(usable)} ligand(s) score within "
        f"{defaults.SCORE_INDISTINGUISHABLE:.1f} kcal/mol of the best "
        f"({fraction * 100:.0f}%)",
        remedy="Vina cannot distinguish these compounds from one another. "
        "Treat the top of the list as an unordered shortlist, carry forward "
        "a generous cutoff, and do not interpret small score differences.",
        value=float(within),
    )


def check_variants(report: ValidationReport, results) -> None:
    """Checks on how the construct differs from its reference sequence.

    Severity is set by where a mutation falls, not by how many there are. A
    surface mutation changes nothing a docking run measures; one in the
    binding site changes what the run is about. A receptor carrying an
    active-site mutation is not a wrong receptor -- mutant structures are
    often exactly what someone means to dock into -- so this warns rather
    than fails. What it refuses to do is stay silent, which is the only
    outcome that lets a mutant be reported as a wild type.
    """
    if not results:
        report.add(
            "mutation-check",
            SKIP,
            "no chains were checked against a reference sequence",
        )
        return

    unchecked = [r for r in results if not r.ok]
    checked = [r for r in results if r.ok]

    for result in unchecked:
        report.add(
            f"mutation-check-{result.chain}",
            SKIP,
            f"chain {result.chain} was not checked: {result.error}",
            remedy="Mutations in this chain will not be reported. If the "
            "receptor came from the PDB, check that its DBREF records "
            "survived whatever produced the file you passed in.",
        )

    if not checked:
        return

    site_mutations = [m for r in checked for m in r.site_mutations]
    all_mutations = [m for r in checked for m in r.mutations]

    if site_mutations:
        labels = ", ".join(
            f"{m.chain}:{m.label}" for m in site_mutations
        )
        report.add(
            "mutation-binding-site",
            WARN,
            f"the binding site carries {len(site_mutations)} mutation(s) "
            f"relative to the reference sequence: {labels}",
            remedy="This receptor is a mutant at positions that line the "
            "pocket, so affinities and poses from it describe the mutant, "
            "not the wild type. If that is what you meant to dock into, "
            "say so when reporting the results. If it is not, pick a "
            "different structure.",
            value=float(len(site_mutations)),
        )
    elif all_mutations:
        labels = ", ".join(f"{m.chain}:{m.label}" for m in all_mutations[:10])
        report.add(
            "mutation-elsewhere",
            PASS,
            f"{len(all_mutations)} mutation(s) relative to the reference, "
            f"none in the binding site: {labels}"
            + ("..." if len(all_mutations) > 10 else ""),
        )
    else:
        total = sum(r.n_compared for r in checked)
        report.add(
            "mutation-check",
            PASS,
            f"every one of {total} aligned residue(s) matches the reference "
            "sequence",
        )

    fusions = [r for r in checked if r.is_fusion]
    if fusions:
        report.add(
            "fusion-construct",
            WARN,
            "chain(s) "
            + ", ".join(r.chain for r in fusions)
            + " carry more than one protein: "
            + "; ".join(
                f"{r.chain} = "
                + " + ".join(
                    f"{s.accession} over {s.range_label}" for s in r.segments
                )
                for r in fusions
            ),
            remedy="Fusion partners are crystallisation scaffolds. Check "
            "that the detected site lies in the protein you mean to dock "
            "into, and not at the interface with the scaffold.",
        )
