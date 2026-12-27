"""
Export a finished run as one table: what scored, and what it touched.

The two halves of a docking result are written to separate files by the
pipeline, for good reasons -- scores are per ligand and per mode, contacts
are per pose and per residue, and forcing them into one shape loses
something either way. But the table people actually want in a paper has
both: this compound, this affinity, these residues. Joining them is this
module's whole job.

It reads a finished run directory rather than hooking into the pipeline,
so it works on any run you already have, including ones from months ago,
without docking anything again.

The caveat that travels with the table
--------------------------------------

Contacts are computed for the top-scoring pose, not for every mode. A
table that lists an affinity beside a residue set invites the reading
that those residues are why the number is what it is, for all nine modes.
They are not: they are the contacts of mode 1, and mode 2 at 0.2 kcal/mol
worse may sit somewhere else entirely. So every export names the pose its
contacts came from, in a column, and repeats the standing caveat in a
header comment -- these are contacts of a *docked* pose, which describes
what the scoring function favoured, not what is known to bind.

A header comment is a real cost: it breaks naive ``read_csv``. It is kept
because a number copied out of a spreadsheet into a manuscript loses
every caveat that was not physically attached to it, and this one changes
what the table means.
"""

from __future__ import annotations

import csv
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional

log = logging.getLogger(__name__)

#: Interaction types grouped into the columns people report. ProLIF and
#: PLIP each name these slightly differently, so both spellings map here.
TYPE_GROUPS: dict[str, tuple[str, ...]] = {
    "hbond": (
        "hbond", "hbond_donor", "hbond_acceptor",
        "hydrogenbond", "hbdonor", "hbacceptor",
    ),
    "hydrophobic": ("hydrophobic", "hydrophobiccontact"),
    "pi_stacking": (
        "pistacking", "pi_stacking", "picationic", "pi_cation",
        "cationpi", "facetoface", "edgetoface",
    ),
    "salt_bridge": ("saltbridge", "salt_bridge", "ionic", "anionic", "cationic"),
    "halogen": ("halogenbond", "halogen_bond", "xbond", "halogen"),
    "water_bridge": ("waterbridge", "water_bridge"),
    "vdw": ("vdwcontact", "vdw_contact", "vdw"),
}

STANDING_CAVEAT = (
    "Contacts are from the top-scoring DOCKED pose, not from an "
    "experimental complex. They describe what the scoring function "
    "favoured. A contact listed here is a prediction, not an observation."
)


def _canon(name: str) -> str:
    """Fold a backend's spelling of an interaction type to one key.

    ProLIF says ``HBAcceptor``, PLIP says ``hbond_acceptor``, and neither
    is wrong. Comparing them without folding case, hyphens and
    underscores silently drops interactions from the grouped columns --
    the kind of failure that shows up as an empty hbond column rather
    than as an error.
    """
    return name.replace("-", "").replace("_", "").strip().lower()


@dataclass
class Contact:
    """One residue touched by one pose."""

    ligand: str
    rank: int
    affinity: Optional[float]
    pose: int
    residue: str
    chain: str
    resnum: str
    resname: str
    types: list[str] = field(default_factory=list)

    @property
    def n_types(self) -> int:
        return len(self.types)

    def group(self, name: str) -> bool:
        """Whether this contact includes any type in the named group."""
        wanted = {_canon(w) for w in TYPE_GROUPS.get(name, ())}
        return any(_canon(t) in wanted for t in self.types)


def _residue_names(run_dir: Path) -> dict[str, str]:
    """Map ``A:694`` to ``LEU``, from whichever receptor PDB survived.

    Residue numbers alone are hard to read and easy to misattribute when
    a reader compares against a paper that quotes names. The files are
    tried in the order that preserves original numbering best.
    """
    candidates = (
        "receptor/receptor_for_analysis.pdb",
        "receptor/receptor_clean.pdb",
        "receptor/receptor_h.pdb",
    )
    for relative in candidates:
        path = run_dir / relative
        if not path.is_file():
            continue
        names: dict[str, str] = {}
        for line in path.read_text(errors="replace").splitlines():
            if line[:6] not in ("ATOM  ", "HETATM"):
                continue
            chain = line[21:22].strip() or "A"
            resseq = line[22:27].strip()
            names.setdefault(f"{chain}:{resseq}", line[17:20].strip())
        if names:
            return names
    return {}


def _read_scores(run_dir: Path) -> dict[str, dict[str, str]]:
    """Ligand name -> its row of results.csv."""
    path = run_dir / "results.csv"
    if not path.is_file():
        raise FileNotFoundError(
            f"{path} does not exist, so there are no scores to export. "
            "Give the directory of a finished run."
        )
    with path.open(newline="") as handle:
        return {
            (row.get("ligand") or "").strip(): row
            for row in csv.DictReader(handle)
            if (row.get("ligand") or "").strip()
        }


def _read_types_matrix(run_dir: Path) -> dict[str, dict[str, list[str]]]:
    """Ligand -> residue -> interaction types, from the types matrix."""
    path = run_dir / "interaction_matrix_types.csv"
    if not path.is_file():
        return {}
    rows = [
        line
        for line in path.read_text(errors="replace").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    if len(rows) < 2:
        return {}
    reader = csv.reader(rows)
    header = next(reader)
    residues = [h.strip() for h in header[1:]]
    out: dict[str, dict[str, list[str]]] = {}
    for row in reader:
        if not row:
            continue
        ligand = row[0].strip()
        per_residue: dict[str, list[str]] = {}
        for residue, cell in zip(residues, row[1:]):
            cell = (cell or "").strip()
            if cell:
                per_residue[residue] = [t.strip() for t in cell.split(",") if t.strip()]
        if per_residue:
            out[ligand] = per_residue
    return out


def _pose_number(run_dir: Path, ligand: str) -> int:
    """Which pose the interaction analysis actually used."""
    for path in (run_dir / "interactions").glob(f"{ligand}_*pose*.sdf"):
        digits = "".join(c for c in path.stem.split("pose")[-1] if c.isdigit())
        if digits:
            return int(digits)
    return 1


def collect(run_dir: Path) -> list[Contact]:
    """Join a run's scores to its per-residue contacts."""
    run_dir = Path(run_dir)
    scores = _read_scores(run_dir)
    matrix = _read_types_matrix(run_dir)
    names = _residue_names(run_dir)

    contacts: list[Contact] = []
    for ligand, per_residue in matrix.items():
        row = scores.get(ligand, {})
        try:
            affinity = float(row.get("affinity_kcal_mol") or "")
        except ValueError:
            affinity = None
        try:
            rank = int(row.get("rank") or 0)
        except ValueError:
            rank = 0
        pose = _pose_number(run_dir, ligand)

        for residue, types in sorted(per_residue.items()):
            chain, _, resnum = residue.partition(":")
            contacts.append(
                Contact(
                    ligand=ligand,
                    rank=rank,
                    affinity=affinity,
                    pose=pose,
                    residue=residue,
                    chain=chain,
                    resnum=resnum,
                    resname=names.get(residue, ""),
                    types=sorted(types),
                )
            )

    contacts.sort(key=lambda c: (c.rank or 10**6, c.ligand, c.chain, _as_int(c.resnum)))
    return contacts


def _as_int(text: str) -> int:
    digits = "".join(c for c in text if c.isdigit())
    return int(digits) if digits else 0


def _header_lines(run_dir: Path, layout: str) -> list[str]:
    return [
        f"# vinakit contact export ({layout} layout) from {run_dir.name}",
        f"# {STANDING_CAVEAT}",
        "# The pose column says which binding mode the contacts belong to;",
        "# other modes may sit elsewhere, so do not read these residues as",
        "# an explanation of the affinity across all modes.",
    ]


def write_long(
    contacts: Iterable[Contact], destination: Path, *, run_dir: Path,
    comments: bool = True,
) -> Path:
    """One row per ligand-residue pair. The shape for filtering and plots."""
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("w", newline="") as handle:
        if comments:
            for line in _header_lines(run_dir, "long"):
                handle.write(line + "\n")
        writer = csv.writer(handle)
        writer.writerow([
            "rank", "ligand", "affinity_kcal_mol", "pose",
            "residue", "chain", "resnum", "resname",
            "interaction_types", "n_types",
        ])
        for c in contacts:
            writer.writerow([
                c.rank, c.ligand,
                "" if c.affinity is None else f"{c.affinity:.3f}",
                c.pose, c.residue, c.chain, c.resnum, c.resname,
                ";".join(c.types), c.n_types,
            ])
    return destination


def write_wide(
    contacts: Iterable[Contact], destination: Path, *, run_dir: Path,
    comments: bool = True,
) -> Path:
    """One row per ligand, residues collapsed. The shape for a manuscript."""
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)

    per_ligand: dict[str, list[Contact]] = {}
    for c in contacts:
        per_ligand.setdefault(c.ligand, []).append(c)

    groups = ("hbond", "hydrophobic", "pi_stacking", "salt_bridge", "halogen")

    with destination.open("w", newline="") as handle:
        if comments:
            for line in _header_lines(run_dir, "wide"):
                handle.write(line + "\n")
        writer = csv.writer(handle)
        writer.writerow(
            ["rank", "ligand", "affinity_kcal_mol", "pose",
             "n_contact_residues", "n_interactions"]
            + [f"{g}_residues" for g in groups]
            + ["all_residues"]
        )
        rows = sorted(
            per_ligand.items(),
            key=lambda kv: (kv[1][0].rank or 10**6, kv[0]),
        )
        for ligand, items in rows:
            first = items[0]
            labelled = [_label(c) for c in items]
            cells = []
            for group in groups:
                cells.append(
                    ", ".join(_label(c) for c in items if c.group(group))
                )
            writer.writerow(
                [first.rank, ligand,
                 "" if first.affinity is None else f"{first.affinity:.3f}",
                 first.pose, len(items), sum(c.n_types for c in items)]
                + cells
                + [", ".join(labelled)]
            )
    return destination


def _label(contact: Contact) -> str:
    """``A:790`` alone, or ``THR A:790`` when the name is known."""
    return f"{contact.resname} {contact.residue}".strip()
