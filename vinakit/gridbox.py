"""
Binding-site detection and grid-box construction.

Priority, highest first:

1. **Co-crystal ligand centroid.** A bound drug-like ligand is the strongest
   possible evidence of where the site is.
2. **SITE records / REMARK 800.** The depositor's own annotation.
3. **User-supplied residues** (``--site-residues A:45,A:78``).
4. **Blind docking** over the whole protein -- which is a last resort, not a
   default, and the tool says so loudly.

Where this module is deliberately opinionated
---------------------------------------------

* **The box is built from the pocket, not only from the ligand.** A box sized
  to a ligand's own bounding box plus padding is sized to the ligand, which
  is circular reasoning when screening molecules that may be larger. The
  reference atoms are therefore expanded to the residues lining the pocket
  before the box is measured.
* **Multiple copies of the same ligand are a question, not an average.**
  Averaging the centroids of two ligand copies in an asymmetric unit places
  the box between two real sites, i.e. in neither. The user is asked which
  copy to use.
* **Several distinct candidate ligands are a question too.** Picking the
  largest is a heuristic, not an answer.
* **Big boxes are reported, not silently accepted.** Vina's search is driven
  by exhaustiveness against search volume; a 30 A box with default
  exhaustiveness samples far more thinly than a 20 A one. The box report
  carries a recommended exhaustiveness.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional, Sequence

from . import defaults
from .logging_setup import get_logger, log_decision
from .pdbio import AA3_TO_1, Atom, Residue, Structure
from .prompts import Choice, NoDefaultAvailable, ask_residue_list, ask_xyz, choose

log = get_logger("gridbox")

Vec3 = tuple[float, float, float]


class SiteNotFound(RuntimeError):
    """No binding site could be determined and the user could not be asked."""


# ---------------------------------------------------------------------------
# Candidate sites
# ---------------------------------------------------------------------------


@dataclass
class SiteCandidate:
    """One possible binding site."""

    #: "ligand" | "site_record" | "user_residues" | "blind" | "explicit"
    kind: str
    label: str
    #: Atoms whose coordinates define the site.
    atoms: list[Atom] = field(default_factory=list)
    #: Why this candidate exists, for the log and for prompts.
    detail: str = ""
    #: Higher is better within a kind.
    score: float = 0.0

    @property
    def centroid(self) -> Vec3:
        """Unweighted mean position. Rarely the right box centre."""
        if not self.atoms:
            raise ValueError(f"site candidate {self.label} has no atoms")
        n = len(self.atoms)
        return (
            sum(a.x for a in self.atoms) / n,
            sum(a.y for a in self.atoms) / n,
            sum(a.z for a in self.atoms) / n,
        )

    @property
    def midpoint(self) -> Vec3:
        """Midpoint of the per-axis extent -- the box centre actually used.

        Preferred over the centroid. For an elongated ligand, or one
        spanning two subsites, the atom-weighted centroid is pulled towards
        whichever lobe carries more atoms and can fall outside the pocket
        altogether. The bounding-box midpoint keeps the box symmetric about
        the site's true extent, which is what a search box needs to be.
        """
        if not self.atoms:
            raise ValueError(f"site candidate {self.label} has no atoms")
        (lo_x, lo_y, lo_z), (hi_x, hi_y, hi_z) = _bounding_box(self.atoms)
        return (
            (lo_x + hi_x) / 2.0,
            (lo_y + hi_y) / 2.0,
            (lo_z + hi_z) / 2.0,
        )

    def contact_density(
        self, structure: "Structure", *, model: int = 1, cutoff: float = 4.5
    ) -> Optional[float]:
        """Protein heavy atoms within `cutoff` per ligand heavy atom.

        A general-purpose test of whether this site is actually enclosed.
        Below about 1.0 the ligand is sitting on a surface patch, or in a
        pocket that is only completed by a crystallographic symmetry mate
        the asymmetric unit does not contain -- in which case docking into
        the deposited coordinates means docking into a half-open hole.
        """
        heavy = [a for a in self.atoms if not a.is_hydrogen]
        if not heavy:
            return None
        ligand_keys = {
            (a.chain, a.resseq, a.icode) for a in heavy
        }
        cutoff_sq = cutoff * cutoff
        contacts = 0
        for residue in structure.polymer_residues(model):
            if (residue.chain, residue.resseq, residue.icode) in ligand_keys:
                continue
            for atom in residue.heavy_atoms():
                for ref in heavy:
                    if (
                        (atom.x - ref.x) ** 2
                        + (atom.y - ref.y) ** 2
                        + (atom.z - ref.z) ** 2
                    ) <= cutoff_sq:
                        contacts += 1
                        break
        return contacts / len(heavy)

    @property
    def n_heavy_atoms(self) -> int:
        return sum(1 for a in self.atoms if not a.is_hydrogen)


@dataclass
class GridBox:
    """A Vina search box, with the provenance of how it was chosen."""

    center: Vec3
    size: Vec3
    source: str
    detail: str = ""
    #: Residues lining the site, as labels, for the report.
    site_residues: list[str] = field(default_factory=list)
    #: Was any clamp applied?
    clamped: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def volume(self) -> float:
        return self.size[0] * self.size[1] * self.size[2]

    @property
    def recommended_exhaustiveness(self) -> int:
        """Exhaustiveness scaled to the search volume.

        Vina's default of 8 is tuned for a tight redocking box. Holding
        exhaustiveness fixed while the box grows means sampling the volume
        progressively more thinly, which shows up as irreproducible scores
        between seeds rather than as an error.
        """
        reference_volume = 20.0**3
        factor = max(1.0, self.volume / reference_volume)
        scaled = defaults.EXHAUSTIVENESS_SCREEN * math.sqrt(factor)
        # Round to a multiple of 8, which is how exhaustiveness is
        # conventionally stepped.
        return int(max(8, min(128, round(scaled / 8) * 8)))

    def summary_lines(self) -> list[str]:
        lines = [
            f"box source   : {self.source}",
            f"  detail     : {self.detail}",
            f"  centre     : "
            f"{self.center[0]:8.3f} {self.center[1]:8.3f} {self.center[2]:8.3f}",
            f"  size       : "
            f"{self.size[0]:8.3f} {self.size[1]:8.3f} {self.size[2]:8.3f}  "
            f"({self.volume:.0f} A^3)",
            f"  rec. exhaustiveness: {self.recommended_exhaustiveness}",
        ]
        if self.site_residues:
            shown = ", ".join(self.site_residues[:12])
            more = (
                f" and {len(self.site_residues) - 12} more"
                if len(self.site_residues) > 12
                else ""
            )
            lines.append(f"  lining res : {shown}{more}")
        for clamp in self.clamped:
            lines.append(f"  clamp      : {clamp}")
        for warning in self.warnings:
            lines.append(f"  WARNING    : {warning}")
        return lines

    def write_vina_config(
        self,
        path: Path,
        *,
        receptor: Optional[Path] = None,
        exhaustiveness: Optional[int] = None,
        num_modes: int = defaults.NUM_MODES,
        energy_range: float = defaults.ENERGY_RANGE,
        seed: Optional[int] = defaults.DEFAULT_SEED,
        cpu: Optional[int] = None,
    ) -> Path:
        """Write a Vina configuration file.

        The provenance of the box is written in as comments. A config file
        found later with no record of where its numbers came from is close to
        useless.
        """
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)

        lines = [
            "# AutoDock Vina configuration, generated by vinakit",
            "#",
            f"# box source: {self.source}",
            f"# {self.detail}",
        ]
        if self.site_residues:
            lines.append(
                f"# site residues: {', '.join(self.site_residues[:20])}"
            )
        for clamp in self.clamped:
            lines.append(f"# clamp: {clamp}")
        for warning in self.warnings:
            lines.append(f"# WARNING: {warning}")
        lines.append("")

        if receptor is not None:
            lines.append(f"receptor = {receptor}")
            lines.append("")

        lines.extend(
            [
                f"center_x = {self.center[0]:.3f}",
                f"center_y = {self.center[1]:.3f}",
                f"center_z = {self.center[2]:.3f}",
                "",
                f"size_x = {self.size[0]:.3f}",
                f"size_y = {self.size[1]:.3f}",
                f"size_z = {self.size[2]:.3f}",
                "",
                f"exhaustiveness = "
                f"{exhaustiveness or self.recommended_exhaustiveness}",
                f"num_modes = {num_modes}",
                f"energy_range = {energy_range}",
            ]
        )
        if seed is not None:
            lines.append(f"seed = {seed}")
        if cpu:
            lines.append(f"cpu = {cpu}")

        path.write_text("\n".join(lines) + "\n")
        log.info("wrote Vina config to %s", path)
        return path


# ---------------------------------------------------------------------------
# Geometry helpers
# ---------------------------------------------------------------------------


def _bounding_box(atoms: Sequence[Atom]) -> tuple[Vec3, Vec3]:
    """(min, max) corners of a set of atoms."""
    if not atoms:
        raise ValueError("cannot compute a bounding box for no atoms")
    xs = [a.x for a in atoms]
    ys = [a.y for a in atoms]
    zs = [a.z for a in atoms]
    return (min(xs), min(ys), min(zs)), (max(xs), max(ys), max(zs))


def _distance(a: Vec3, b: Vec3) -> float:
    return math.sqrt(
        (a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2
    )


def residues_within(
    structure: Structure,
    reference: Sequence[Atom],
    cutoff: float = 5.0,
    *,
    model: int = 1,
    polymer_only: bool = True,
) -> list[Residue]:
    """Residues with any heavy atom within `cutoff` of any reference atom.

    A plain O(n*m) scan: for a few thousand protein atoms against a few tens
    of ligand atoms this is microseconds, and it avoids a scipy dependency
    on the critical path.
    """
    if not reference:
        return []

    ref_coords = [(a.x, a.y, a.z) for a in reference if not a.is_hydrogen]
    if not ref_coords:
        return []

    # Pre-filter by a bounding box with the cutoff added, so the inner loop
    # runs only for plausible residues.
    (lo_x, lo_y, lo_z), (hi_x, hi_y, hi_z) = _bounding_box(
        [a for a in reference if not a.is_hydrogen]
    )
    lo_x, lo_y, lo_z = lo_x - cutoff, lo_y - cutoff, lo_z - cutoff
    hi_x, hi_y, hi_z = hi_x + cutoff, hi_y + cutoff, hi_z + cutoff

    cutoff_sq = cutoff * cutoff
    found: list[Residue] = []
    candidates = (
        structure.polymer_residues(model)
        if polymer_only
        else structure.residues(model)
    )

    for residue in candidates:
        hit = False
        for atom in residue.heavy_atoms():
            if not (
                lo_x <= atom.x <= hi_x
                and lo_y <= atom.y <= hi_y
                and lo_z <= atom.z <= hi_z
            ):
                continue
            for rx, ry, rz in ref_coords:
                if (
                    (atom.x - rx) ** 2
                    + (atom.y - ry) ** 2
                    + (atom.z - rz) ** 2
                ) <= cutoff_sq:
                    hit = True
                    break
            if hit:
                break
        if hit:
            found.append(residue)

    return found


def box_min_for_library(
    ligand_pdbqts: Sequence[Path],
    *,
    padding: float = defaults.BOX_PADDING,
    floor: float = defaults.BOX_MIN,
) -> tuple[float, str]:
    """Minimum box edge needed to hold the largest ligand in the library.

    The box must accommodate the biggest molecule being screened, not the
    co-crystal ligand it was derived from. Sizing to the native ligand bakes
    its size bias into the search space: every library member larger than it
    then has poses clipped at a box face, and Vina discards those silently
    rather than reporting an error, so the result is a confident wrong answer.

    Returns (minimum_edge, explanation). The edge is the largest single-axis
    extent found across the library, plus padding, floored at `floor`.
    """
    worst_extent = 0.0
    worst_name = ""

    for path in ligand_pdbqts:
        coords: list[tuple[float, float, float]] = []
        try:
            for line in Path(path).read_text().splitlines():
                if line[:6] in ("ATOM  ", "HETATM"):
                    try:
                        coords.append(
                            (
                                float(line[30:38]),
                                float(line[38:46]),
                                float(line[46:54]),
                            )
                        )
                    except ValueError:
                        continue
        except OSError:
            continue
        if not coords:
            continue
        extent = max(
            max(c[axis] for c in coords) - min(c[axis] for c in coords)
            for axis in range(3)
        )
        if extent > worst_extent:
            worst_extent = extent
            worst_name = Path(path).stem

    if worst_extent <= 0:
        return floor, "no ligand coordinates could be read; using the floor"

    required = max(floor, worst_extent + 2.0 * padding)
    return (
        required,
        f"largest library ligand ({worst_name}) spans {worst_extent:.1f} A on "
        f"its longest axis; with {padding:.1f} A padding per side the box "
        f"needs at least {required:.1f} A per axis to hold it without "
        f"clipping",
    )


def _cluster_atoms(
    atoms: Sequence[Atom],
    cutoff: float = 8.0,
) -> list[list[Atom]]:
    """Single-linkage clustering of atoms by distance.

    Used to tell whether SITE records or user residues describe one pocket or
    several. Averaging across two pockets would centre the box in empty
    space between them, which is the kind of error that produces a full set
    of plausible-looking affinities for a calculation that never touched a
    real site.
    """
    remaining = list(atoms)
    clusters: list[list[Atom]] = []
    cutoff_sq = cutoff * cutoff

    while remaining:
        seed = remaining.pop()
        cluster = [seed]
        changed = True
        while changed:
            changed = False
            for atom in list(remaining):
                for member in cluster:
                    if (
                        (atom.x - member.x) ** 2
                        + (atom.y - member.y) ** 2
                        + (atom.z - member.z) ** 2
                    ) <= cutoff_sq:
                        cluster.append(atom)
                        remaining.remove(atom)
                        changed = True
                        break
        clusters.append(cluster)

    clusters.sort(key=len, reverse=True)
    return clusters


# ---------------------------------------------------------------------------
# Candidate discovery
# ---------------------------------------------------------------------------


def find_ligand_candidates(
    structure: Structure,
    *,
    model: int = 1,
    buffer_het: Optional[Iterable[str]] = None,
    min_heavy_atoms: int = defaults.MIN_LIGAND_HEAVY_ATOMS,
) -> list[SiteCandidate]:
    """Bound heteroatoms that plausibly mark a real binding site."""
    excluded = {
        name.strip().upper()
        for name in (buffer_het if buffer_het is not None else defaults.BUFFER_HET)
    }

    candidates: list[SiteCandidate] = []
    for residue in structure.het_residues(model):
        name = residue.resname.upper()
        heavy = residue.heavy_atoms()

        if name in excluded:
            log.debug(
                "skipping %s %s: on the buffer/additive exclusion list",
                name,
                residue.label,
            )
            continue
        if len(heavy) < min_heavy_atoms:
            log.debug(
                "skipping %s %s: only %d heavy atoms, below the %d-atom "
                "threshold for a drug-like ligand",
                name,
                residue.label,
                len(heavy),
                min_heavy_atoms,
            )
            continue

        is_cofactor = name in defaults.KNOWN_COFACTORS
        candidates.append(
            SiteCandidate(
                kind="ligand",
                label=f"{name} {residue.label}",
                atoms=heavy,
                detail=(
                    f"{len(heavy)} heavy atoms"
                    + (", a recognised cofactor" if is_cofactor else "")
                ),
                # Larger ligands are better evidence, but a recognised
                # cofactor is often *not* the site of interest for an
                # inhibitor screen, so it is ranked below an unknown ligand
                # of similar size.
                score=len(heavy) - (5.0 if is_cofactor else 0.0),
            )
        )

    candidates.sort(key=lambda c: c.score, reverse=True)
    return candidates


def find_site_record_candidates(
    structure: Structure,
    *,
    model: int = 1,
) -> list[SiteCandidate]:
    """Candidates from SITE records, annotated with REMARK 800 text."""
    if not structure.sites:
        return []

    # Index residues for lookup by (chain, resseq, icode).
    index: dict[tuple[str, int, str], Residue] = {}
    for residue in structure.residues(model):
        index[(residue.chain, residue.resseq, residue.icode)] = residue
        # SITE records are inconsistent about the insertion-code column, so
        # allow a blank-icode match as a fallback.
        index.setdefault((residue.chain, residue.resseq, " "), residue)

    candidates: list[SiteCandidate] = []
    for name, entries in structure.sites.items():
        atoms: list[Atom] = []
        labels: list[str] = []
        for chain, resseq, icode, _resname in entries:
            residue = index.get((chain, resseq, icode)) or index.get(
                (chain, resseq, " ")
            )
            if residue is None:
                continue
            atoms.extend(residue.heavy_atoms())
            labels.append(residue.label)

        if not atoms:
            continue

        description = structure.site_descriptions.get(name, "")

        # A SITE record that merely describes the environment of a buffer
        # molecule is worse than useless as a docking target. REMARK 800
        # usually says so.
        is_binding_site = True
        lowered = description.lower()
        for marker in ("sulfate", "glycerol", "ethylene glycol", "cryo"):
            if marker in lowered:
                is_binding_site = False

        candidates.append(
            SiteCandidate(
                kind="site_record",
                label=f"SITE {name}",
                atoms=atoms,
                detail=(
                    f"{len(labels)} residues"
                    + (f"; {description}" if description else "")
                ),
                score=len(labels) + (10.0 if is_binding_site else -10.0),
            )
        )

    candidates.sort(key=lambda c: c.score, reverse=True)
    return candidates


def candidate_from_residues(
    structure: Structure,
    specs: Sequence[str],
    *,
    model: int = 1,
) -> SiteCandidate:
    """Build a candidate from ``CHAIN:RESNUM`` specifications."""
    index: dict[str, Residue] = {}
    for residue in structure.residues(model):
        index[f"{residue.chain}:{residue.resseq}{residue.icode.strip()}"] = residue

    atoms: list[Atom] = []
    labels: list[str] = []
    missing: list[str] = []
    for spec in specs:
        residue = index.get(spec.strip())
        if residue is None:
            missing.append(spec)
            continue
        atoms.extend(residue.heavy_atoms())
        labels.append(residue.label)

    if missing:
        raise SiteNotFound(
            f"these residues are not present in the structure: "
            f"{', '.join(missing)}.\n"
            "  Check chain identifiers and residue numbers. Residue numbering "
            "follows the PDB file, which may not start at 1 and may include "
            "insertion codes."
        )
    if not atoms:
        raise SiteNotFound("no atoms found for the requested residues")

    return SiteCandidate(
        kind="user_residues",
        label=f"user residues ({len(labels)})",
        atoms=atoms,
        detail=", ".join(labels),
        score=100.0,
    )


def blind_candidate(structure: Structure, *, model: int = 1) -> SiteCandidate:
    """The whole protein, for blind docking."""
    atoms = [
        a
        for residue in structure.polymer_residues(model)
        for a in residue.heavy_atoms()
    ]
    if not atoms:
        raise SiteNotFound("the structure has no protein atoms")
    return SiteCandidate(
        kind="blind",
        label="whole protein (blind docking)",
        atoms=atoms,
        detail=f"{len(atoms)} protein heavy atoms",
        score=0.0,
    )


# ---------------------------------------------------------------------------
# Box construction
# ---------------------------------------------------------------------------


def box_from_candidate(
    candidate: SiteCandidate,
    structure: Structure,
    *,
    model: int = 1,
    padding: float = defaults.BOX_PADDING,
    box_min: float = defaults.BOX_MIN,
    box_max: float = defaults.BOX_MAX,
    isotropic: bool = False,
    expand_to_pocket: bool = False,
    override_size: Optional[Vec3] = None,
    override_center: Optional[Vec3] = None,
) -> GridBox:
    """Turn a site candidate into a grid box.

    For a ligand-derived box the reference atoms are the **ligand alone**,
    plus padding. The padding is what accommodates screening molecules
    larger than the co-crystal ligand.

    ``expand_to_pocket`` additionally includes the heavy atoms of every
    lining residue, and is **off by default** because it inflates the box
    badly: a residue within 5 A of the ligand typically has atoms pointing
    *away* from the pocket, 10 A or more from it. Measured on real
    structures, expanding to the pocket grows the search volume about
    2.4-fold (for 1M17/erlotinib, 10500 -> 25500 A^3) and drives every axis
    into the 30 A clamp. A larger box is not a safer box: it samples the
    real site more thinly at a given exhaustiveness and lets poses in
    adjacent, irrelevant surface depressions compete with genuine ones.

    If a screening library really does contain molecules much larger than
    the co-crystal ligand, raise ``padding`` -- which grows the box
    symmetrically about the site -- rather than switching this on.
    """
    reference = list(candidate.atoms)

    # Lining residues are always computed: they are needed for the report,
    # for the "box encloses the site" validation check, and for the
    # interaction analysis later. They only affect *sizing* when asked.
    lining: list[Residue] = residues_within(
        structure, candidate.atoms, cutoff=5.0, model=model
    )

    if expand_to_pocket and candidate.kind == "ligand":
        reference = list(candidate.atoms) + [
            a for residue in lining for a in residue.heavy_atoms()
        ]
        log.debug(
            "expanding box reference to %d lining residues; this typically "
            "doubles the search volume",
            len(lining),
        )

    clamped: list[str] = []
    warnings: list[str] = []

    if override_center is not None:
        center = override_center
    else:
        # Bounding-box midpoint of the reference atoms, not their centroid:
        # an atom-weighted mean drifts towards whichever lobe or pocket wall
        # carries more atoms and, for an elongated or two-subsite ligand,
        # can land outside the pocket entirely.
        center = candidate.midpoint

    if override_size is not None:
        size = override_size
        clamped.append(
            f"size set explicitly to "
            f"{size[0]:.1f} x {size[1]:.1f} x {size[2]:.1f} A; "
            "automatic sizing and clamps were not applied"
        )
    else:
        (lo_x, lo_y, lo_z), (hi_x, hi_y, hi_z) = _bounding_box(reference)

        # Size the box about the chosen centre, not about the bounding box's
        # own centre: otherwise the box can be offset from the site it is
        # meant to cover.
        half = (
            max(abs(hi_x - center[0]), abs(center[0] - lo_x)) + padding,
            max(abs(hi_y - center[1]), abs(center[1] - lo_y)) + padding,
            max(abs(hi_z - center[2]), abs(center[2] - lo_z)) + padding,
        )
        raw = (half[0] * 2.0, half[1] * 2.0, half[2] * 2.0)

        if candidate.kind == "blind":
            # Blind docking must cover the protein: clamping it to 30 A would
            # silently dock into a box that misses most of the surface.
            size = raw
            warnings.append(
                "blind docking over the whole protein: the maximum box size "
                "was not applied, because a clamped box would cover only part "
                "of the structure. Expect poor discrimination and raise "
                "exhaustiveness substantially."
            )
        else:
            size_list = []
            for axis, value in zip("xyz", raw):
                if value < box_min:
                    clamped.append(
                        f"{axis} grown from {value:.1f} to {box_min:.1f} A "
                        "(minimum)"
                    )
                    value = box_min
                elif value > box_max:
                    clamped.append(
                        f"{axis} reduced from {value:.1f} to {box_max:.1f} A "
                        "(maximum)"
                    )
                    value = box_max
                size_list.append(value)
            size = (size_list[0], size_list[1], size_list[2])

        if isotropic:
            edge = max(size)
            size = (edge, edge, edge)
            clamped.append(f"made isotropic at {edge:.1f} A per axis")

        # Volume is the binding constraint, not per-axis extent. Clamping
        # each axis at 30 A still permits a 27000 A^3 box, and an
        # anisotropic box can blow the volume budget while every individual
        # axis looks acceptable. Scale all three axes down together so the
        # box stays centred and keeps its shape.
        if candidate.kind != "blind":
            volume = size[0] * size[1] * size[2]
            if volume > defaults.BOX_VOLUME_MAX:
                factor = (defaults.BOX_VOLUME_MAX / volume) ** (1.0 / 3.0)
                shrunk = tuple(edge * factor for edge in size)
                # Never shrink below the floor, even to satisfy the volume
                # budget: a box too small to hold the ligand is worse than
                # one that samples thinly.
                shrunk = tuple(max(edge, box_min) for edge in shrunk)
                clamped.append(
                    f"volume reduced from {volume:.0f} to "
                    f"{shrunk[0] * shrunk[1] * shrunk[2]:.0f} A^3 "
                    f"(cap {defaults.BOX_VOLUME_MAX:.0f} A^3); all axes "
                    f"scaled by {factor:.2f} to keep the box centred"
                )
                size = (shrunk[0], shrunk[1], shrunk[2])

    box = GridBox(
        center=center,
        size=size,
        source=candidate.kind,
        detail=f"{candidate.label}: {candidate.detail}",
        site_residues=[r.label for r in lining],
        clamped=clamped,
        warnings=warnings,
    )

    # The reference atoms must sit well inside the box. Vina silently
    # discards poses that would protrude past a face, so a box that only
    # just contains the native ligand truncates pose space and returns a
    # confident wrong answer with no error at all.
    if candidate.kind in {"ligand", "site_record", "user_residues"}:
        (lo_x, lo_y, lo_z), (hi_x, hi_y, hi_z) = _bounding_box(candidate.atoms)
        margins = [
            min(
                (center[axis] + size[axis] / 2.0) - high,
                low - (center[axis] - size[axis] / 2.0),
            )
            for axis, (low, high) in enumerate(
                ((lo_x, hi_x), (lo_y, hi_y), (lo_z, hi_z))
            )
        ]
        tightest = min(margins)
        if tightest < 0:
            box.warnings.append(
                f"the reference atoms extend {abs(tightest):.1f} A OUTSIDE "
                "the box. Poses there will be discarded by Vina without an "
                "error. Increase --box-size or re-centre."
            )
        elif tightest < defaults.BOX_LIGAND_MARGIN:
            box.warnings.append(
                f"only {tightest:.1f} A of clearance between the reference "
                f"atoms and the nearest box face "
                f"({defaults.BOX_LIGAND_MARGIN:.1f} A wanted). Larger "
                "library members may not fit, and Vina discards protruding "
                "poses silently."
            )

    density = candidate.contact_density(structure, model=model)
    if density is not None and candidate.kind == "ligand":
        if density < defaults.MIN_CONTACT_DENSITY:
            box.warnings.append(
                f"contact density is only {density:.2f} protein heavy atoms "
                f"within 4.5 A per ligand heavy atom (below "
                f"{defaults.MIN_CONTACT_DENSITY:.1f}). This site is not "
                "enclosed: it is either a surface patch, or a pocket "
                "completed by a crystallographic symmetry mate that the "
                "asymmetric unit does not contain. Docking into these "
                "coordinates means docking into a half-open hole. Check "
                "REMARK 350 for the biological assembly."
            )
        else:
            log.debug(
                "contact density %.2f for %s: site looks enclosed",
                density,
                candidate.label,
            )

    if box.volume > defaults.BOX_VOLUME_WARN:
        box.warnings.append(
            f"search volume is {box.volume:.0f} A^3. Vina's default "
            f"exhaustiveness is tuned for roughly {20**3} A^3; "
            f"{box.recommended_exhaustiveness} is recommended here, and "
            "scores from different seeds should be compared to confirm "
            "convergence."
        )

    if any(edge > 40 for edge in size) and candidate.kind != "blind":
        box.warnings.append(
            "an axis exceeds 40 A. Consider splitting the site into separate "
            "boxes: a single very large box both samples thinly and allows "
            "poses in adjacent, irrelevant pockets to compete with real ones."
        )

    return box


# ---------------------------------------------------------------------------
# The decision chain
# ---------------------------------------------------------------------------


def determine_box(
    structure: Structure,
    *,
    model: int = 1,
    site_residues: Optional[Sequence[str]] = None,
    site_ligand: Optional[str] = None,
    center: Optional[Vec3] = None,
    size: Optional[Vec3] = None,
    buffer_het: Optional[Iterable[str]] = None,
    padding: float = defaults.BOX_PADDING,
    box_min: float = defaults.BOX_MIN,
    box_max: float = defaults.BOX_MAX,
    isotropic: bool = False,
    blind: bool = False,
    interactive: bool = True,
) -> GridBox:
    """Work out where to dock, asking the user when it is genuinely unclear.

    This is the function that implements the specified priority chain, and
    the one place in the toolkit most likely to need human input.
    """
    # -- fully explicit -----------------------------------------------------
    if center is not None and size is not None:
        log_decision(
            log,
            "box taken from explicit --box-center and --box-size",
            "user-specified geometry overrides all automatic detection",
        )
        reference = blind_candidate(structure, model=model)
        lining = residues_within(
            structure,
            [
                a
                for a in reference.atoms
                if all(
                    abs(coord - centre) <= edge / 2
                    for coord, centre, edge in zip(
                        (a.x, a.y, a.z), center, size
                    )
                )
            ],
            cutoff=0.1,
            model=model,
        )
        return GridBox(
            center=center,
            size=size,
            source="explicit",
            detail="centre and size supplied on the command line",
            site_residues=[r.label for r in lining],
        )

    # -- blind, by request --------------------------------------------------
    if blind:
        candidate = blind_candidate(structure, model=model)
        log_decision(
            log, "blind docking requested", "--blind was passed explicitly"
        )
        return box_from_candidate(
            candidate,
            structure,
            model=model,
            padding=padding,
            box_min=box_min,
            box_max=box_max,
            isotropic=isotropic,
            override_size=size,
            override_center=center,
        )

    # -- priority 3: user residues (checked early, since they are explicit) -
    if site_residues:
        candidate = candidate_from_residues(structure, site_residues, model=model)
        log_decision(
            log,
            f"box from {len(site_residues)} user-specified residue(s)",
            "--site-residues was supplied, which outranks automatic detection",
        )
        clusters = _cluster_atoms(candidate.atoms, cutoff=12.0)
        if len(clusters) > 1:
            sizes = ", ".join(str(len(c)) for c in clusters)
            candidate_warning = (
                f"the residues you listed fall into {len(clusters)} spatially "
                f"separate groups ({sizes} atoms). A single box spanning them "
                "would be centred between the groups rather than on any of "
                "them."
            )
            if interactive:
                picked = choose(
                    "Which group of residues should define the box?",
                    [
                        Choice(
                            value=index,
                            label=f"group {index + 1}: {len(cluster)} atoms",
                            detail=", ".join(
                                sorted(
                                    {
                                        f"{a.chain}:{a.resseq}"
                                        for a in cluster
                                    }
                                )
                            )[:160],
                            recommended=(index == 0),
                        )
                        for index, cluster in enumerate(clusters)
                    ]
                    + [
                        Choice(
                            value=-1,
                            label="use all of them in one box",
                            detail="only sensible if you intend to dock across "
                            "an extended or interface site",
                        )
                    ],
                    why=candidate_warning,
                )
                if picked >= 0:
                    candidate = SiteCandidate(
                        kind="user_residues",
                        label=f"user residues, group {picked + 1}",
                        atoms=clusters[picked],
                        detail=candidate.detail,
                    )
            else:
                log.warning("%s", candidate_warning)

        return box_from_candidate(
            candidate,
            structure,
            model=model,
            padding=padding,
            box_min=box_min,
            box_max=box_max,
            isotropic=isotropic,
            override_size=size,
            override_center=center,
        )

    # -- priority 1: co-crystal ligand --------------------------------------
    ligands = find_ligand_candidates(
        structure, model=model, buffer_het=buffer_het
    )

    if site_ligand:
        wanted = site_ligand.strip().upper()
        matched = [c for c in ligands if c.label.upper().startswith(wanted)]
        if not matched:
            # Look again without the buffer filter: the user may be asking
            # for something the filter excluded, which is legitimate.
            all_het = [
                r
                for r in structure.het_residues(model)
                if r.resname.upper() == wanted
            ]
            if not all_het:
                available = sorted(
                    {r.resname for r in structure.het_residues(model)}
                )
                raise SiteNotFound(
                    f"no heteroatom residue named {wanted!r} in this "
                    f"structure.\n  Present: "
                    f"{', '.join(available) if available else '(none)'}"
                )
            matched = [
                SiteCandidate(
                    kind="ligand",
                    label=f"{r.resname} {r.label}",
                    atoms=r.heavy_atoms(),
                    detail=f"{len(r.heavy_atoms())} heavy atoms "
                    "(normally excluded as a buffer component, but requested "
                    "explicitly)",
                )
                for r in all_het
            ]
        ligands = matched

    if ligands:
        candidate = _pick_ligand(ligands, interactive=interactive)
        return box_from_candidate(
            candidate,
            structure,
            model=model,
            padding=padding,
            box_min=box_min,
            box_max=box_max,
            isotropic=isotropic,
            override_size=size,
            override_center=center,
        )

    # -- priority 2: SITE records -------------------------------------------
    site_records = find_site_record_candidates(structure, model=model)
    if site_records:
        if len(site_records) == 1 or not interactive:
            candidate = site_records[0]
            log_decision(
                log,
                f"box from {candidate.label}",
                "no co-crystal ligand was found; the depositor's SITE record "
                "is the next-best evidence"
                + (
                    f" (best of {len(site_records)} by residue count)"
                    if len(site_records) > 1
                    else ""
                ),
            )
        else:
            candidate = choose(
                "No bound ligand was found. Which annotated site should be "
                "used?",
                [
                    Choice(
                        value=c,
                        label=c.label,
                        detail=c.detail,
                        recommended=(index == 0),
                    )
                    for index, c in enumerate(site_records)
                ],
                why="The structure has no co-crystal ligand, but it does carry "
                "SITE records deposited with it. These are the depositor's "
                "annotation and are usually -- but not always -- the "
                "functional site.",
            )
        return box_from_candidate(
            candidate,
            structure,
            model=model,
            padding=padding,
            box_min=box_min,
            box_max=box_max,
            isotropic=isotropic,
            override_size=size,
            override_center=center,
        )

    # -- nothing found: ask ------------------------------------------------
    return _ask_for_site(
        structure,
        model=model,
        padding=padding,
        box_min=box_min,
        box_max=box_max,
        isotropic=isotropic,
        interactive=interactive,
        override_size=size,
        override_center=center,
    )


def _pick_ligand(
    ligands: list[SiteCandidate],
    *,
    interactive: bool,
) -> SiteCandidate:
    """Choose among co-crystal ligand candidates.

    Several copies of the same ligand, or several different ligands, are
    genuinely ambiguous. Averaging them is always wrong, so the user is
    asked.
    """
    if len(ligands) == 1:
        candidate = ligands[0]
        log_decision(
            log,
            f"box centred on co-crystal ligand {candidate.label}",
            "a single drug-like bound ligand was found, which is the "
            "strongest available evidence of the binding site",
        )
        return candidate

    by_name: dict[str, list[SiteCandidate]] = {}
    for candidate in ligands:
        name = candidate.label.split()[0]
        by_name.setdefault(name, []).append(candidate)

    if len(by_name) == 1:
        # Multiple copies of one ligand: distinct sites in the asymmetric
        # unit, or a crystallographic duplicate.
        name = next(iter(by_name))
        if not interactive:
            candidate = ligands[0]
            log_decision(
                log,
                f"box centred on {candidate.label}",
                f"{len(ligands)} copies of {name} are present; the first was "
                "taken because the run is non-interactive. Their centroids "
                "were NOT averaged, which would place the box between sites.",
            )
            log.warning(
                "%d copies of ligand %s are present. Only %s was used. If the "
                "copies occupy distinct sites, dock each separately.",
                len(ligands),
                name,
                candidate.label,
            )
            return candidate

        return choose(
            f"There are {len(ligands)} copies of ligand {name}. Which one "
            "defines the box?",
            [
                Choice(
                    value=c,
                    label=c.label,
                    detail=c.detail,
                    recommended=(index == 0),
                )
                for index, c in enumerate(ligands)
            ],
            why=(
                f"{len(ligands)} copies of {name} were found. These are "
                "usually equivalent sites in the asymmetric unit, in which "
                "case any one will do. If they are genuinely different "
                "pockets, pick one and dock the others in separate runs -- "
                "their centroids must not be averaged, as that would centre "
                "the box between the sites rather than on one."
            ),
        )

    # Several chemically distinct ligands.
    if not interactive:
        candidate = ligands[0]
        log_decision(
            log,
            f"box centred on {candidate.label}",
            f"{len(by_name)} chemically distinct ligands were found; the "
            "largest non-cofactor was chosen because the run is "
            "non-interactive",
        )
        log.warning(
            "distinct bound ligands found (%s). %s was used. Confirm this is "
            "the site you intend.",
            ", ".join(sorted(by_name)),
            candidate.label,
        )
        return candidate

    return choose(
        "Several different bound ligands were found. Which marks the site "
        "you want to dock into?",
        [
            Choice(
                value=c,
                label=c.label,
                detail=c.detail,
                recommended=(index == 0),
            )
            for index, c in enumerate(ligands)
        ],
        why=(
            "More than one chemically distinct ligand is bound. A recognised "
            "cofactor (NAD, HEM, ATP and the like) is often not the site you "
            "want for an inhibitor screen, so the largest non-cofactor is "
            "recommended -- but only you know the intent."
        ),
    )


def _ask_for_site(
    structure: Structure,
    *,
    model: int,
    padding: float,
    box_min: float,
    box_max: float,
    isotropic: bool,
    interactive: bool,
    override_size: Optional[Vec3],
    override_center: Optional[Vec3],
) -> GridBox:
    """Last resort: no ligand, no SITE records, no user input."""
    het_present = sorted({r.resname for r in structure.het_residues(model)})
    message = (
        "No binding site could be identified automatically:\n"
        "  * no drug-like co-crystal ligand (all heteroatoms were either "
        "absent, on the buffer exclusion list, or too small)\n"
        "  * no SITE records in the header\n"
        "  * no --site-residues given\n"
    )
    if het_present:
        message += (
            f"  Heteroatoms present but not used: {', '.join(het_present)}\n"
            "  If one of these is actually your ligand of interest, pass "
            "--site-ligand <RESNAME>.\n"
        )

    if not interactive:
        raise SiteNotFound(
            message
            + "\nThis run is non-interactive, so blind docking was not "
            "assumed on your behalf. Supply one of:\n"
            "  --site-residues A:45,A:78   dock at named residues\n"
            "  --site-ligand RESNAME       use a specific heteroatom\n"
            "  --box-center X Y Z --box-size SX SY SZ\n"
            "  --blind                     accept whole-protein docking"
        )

    log.warning("%s", message)

    decision = choose(
        "How should the binding site be defined?",
        [
            Choice(
                value="residues",
                label="I will name the pocket residues",
                detail="Most reliable. Enter them as CHAIN:RESNUM, "
                "e.g. A:45 A:78 A:112",
            ),
            Choice(
                value="ligand",
                label="Use one of the heteroatoms after all",
                detail=(
                    f"Present: {', '.join(het_present)}"
                    if het_present
                    else "None available in this structure"
                ),
            ),
            Choice(
                value="center",
                label="I know the box centre coordinates",
                detail="Enter the centre as three numbers in Angstrom",
            ),
            Choice(
                value="blind",
                label="Blind docking over the whole protein",
                detail="A last resort. Discrimination is poor, the box is "
                "large, and exhaustiveness must be raised substantially. "
                "Treat the output as a pocket-finding hint, not as affinities.",
            ),
        ],
        why="Nothing in the structure says where the site is, so this needs "
        "your input rather than a guess.",
    )

    if decision == "residues":
        specs = ask_residue_list(
            "Pocket residues",
            known=structure.residue_labels(model),
            why="Enter residues lining the pocket. Four to eight residues "
            "spread around the site works better than one or two, because the "
            "box is sized from their extent.",
        )
        candidate = candidate_from_residues(structure, specs, model=model)

    elif decision == "ligand":
        if not het_present:
            raise SiteNotFound(
                "there are no heteroatoms in this structure to use as a site "
                "marker"
            )
        name = choose(
            "Which heteroatom marks the site?",
            [Choice(value=n, label=n) for n in het_present],
        )
        residues = [
            r for r in structure.het_residues(model) if r.resname == name
        ]
        candidate = SiteCandidate(
            kind="ligand",
            label=f"{name} {residues[0].label}",
            atoms=residues[0].heavy_atoms(),
            detail=f"{len(residues[0].heavy_atoms())} heavy atoms, chosen "
            "interactively",
        )

    elif decision == "center":
        center = ask_xyz(
            "Box centre (x y z)",
            why="Coordinates in the same frame as the PDB file.",
        )
        from .prompts import ask_float

        edge = ask_float(
            "Box edge length in Angstrom",
            default=24.0,
            minimum=8.0,
            maximum=60.0,
            why="A cube of this edge is used. 22-26 A suits most drug-sized "
            "ligands in a defined pocket.",
        )
        return GridBox(
            center=center,
            size=(edge, edge, edge),
            source="user_coordinates",
            detail="centre and edge entered interactively",
        )

    else:
        candidate = blind_candidate(structure, model=model)
        log_decision(
            log,
            "blind docking chosen interactively",
            "the user accepted whole-protein docking after automatic site "
            "detection found nothing",
        )

    return box_from_candidate(
        candidate,
        structure,
        model=model,
        padding=padding,
        box_min=box_min,
        box_max=box_max,
        isotropic=isotropic,
        override_size=override_size,
        override_center=override_center,
    )
