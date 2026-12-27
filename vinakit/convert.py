"""
SYBYL mol2 conversion.

Tripos mol2 is what most commercial packages (SYBYL itself, MOE, FlexX,
GOLD) and many scoring/rescoring tools expect, so poses and receptors
regularly have to leave this toolkit in that format.

The conversion is not a format rename, and doing it naively loses
chemistry:

* **PDBQT has no bond block.** Converting a docked pose straight to mol2
  makes Open Babel re-perceive every bond from interatomic distance. Bond
  orders, and therefore SYBYL atom types, are a guess.
* **PDBQT merges non-polar hydrogens.** They are gone from the file, and
  nothing in a direct conversion puts them back. Measured on the bundled
  example, erlotinib comes out of `obabel pose.pdbqt -O pose.mol2` with
  **30 atoms**; the same pose carries **52** once its hydrogens are
  restored. A mol2 missing 22 hydrogens will silently misbehave in any
  package that types atoms by their H count.

So the preferred route never touches the PDBQT geometry as chemistry:
Meeko stores the input SMILES in a REMARK when it prepares a ligand, so
the full molecule -- every bond order, every suppressed hydrogen -- is
recoverable, and the docked coordinates are laid onto it. Open Babel is
then asked to write mol2 from a structure whose bonds are *explicit*,
which is the case where its SYBYL typing is reliable.

Every result says which route was taken, so a file whose bonds were
guessed is never mistaken for one whose bonds were known.
"""

from __future__ import annotations

import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from . import deps
from .logging_setup import get_logger

log = get_logger("convert")


class ConversionError(RuntimeError):
    """A conversion that could not be completed correctly."""


#: How the bonds in the output were arrived at. This is the field that
#: decides whether the file is trustworthy for anything that types atoms.
BOND_SOURCE_TEMPLATE = "template"
BOND_SOURCE_EXPLICIT = "explicit"
BOND_SOURCE_PERCEIVED = "perceived"

_BOND_SOURCE_TEXT = {
    BOND_SOURCE_TEMPLATE: (
        "bond orders recovered from the SMILES Meeko stored when the ligand "
        "was prepared, and suppressed hydrogens restored"
    ),
    BOND_SOURCE_EXPLICIT: (
        "bond orders read from the source file, which states them explicitly"
    ),
    BOND_SOURCE_PERCEIVED: (
        "bond orders PERCEIVED from interatomic distances -- the source file "
        "does not state them"
    ),
}

#: Suffixes whose format carries an explicit bond block.
_EXPLICIT_BOND_FORMATS = {".sdf", ".mol", ".mol2", ".smi", ".smiles"}


@dataclass
class ConversionRecord:
    """What a conversion did, and what it could not do."""

    source: Path
    destination: Path
    n_molecules: int = 0
    n_atoms: int = 0
    n_bonds: int = 0
    bond_source: str = BOND_SOURCE_PERCEIVED
    #: 'restored' (put back from the template), 'present' (already there),
    #: 'polar-only' (the non-polar ones are gone and were not recoverable),
    #: or 'none'.
    hydrogens: str = "none"
    charges: str = "none"
    warnings: list[str] = field(default_factory=list)

    @property
    def trustworthy_typing(self) -> bool:
        """True when SYBYL atom types rest on stated, not guessed, bonds."""
        return self.bond_source in (BOND_SOURCE_TEMPLATE, BOND_SOURCE_EXPLICIT)

    def explain(self) -> str:
        """A short account of the conversion, for a log or the UI."""
        lines = [
            f"{self.source.name} -> {self.destination.name}",
            f"  {self.n_molecules} molecule(s), {self.n_atoms} atoms, "
            f"{self.n_bonds} bonds",
            f"  bonds: {_BOND_SOURCE_TEXT[self.bond_source]}",
            f"  hydrogens: {self.hydrogens}",
            f"  charges: {self.charges}",
        ]
        lines += [f"  WARNING: {w}" for w in self.warnings]
        return "\n".join(lines)

    def as_dict(self) -> dict:
        return {
            "source": str(self.source),
            "destination": str(self.destination),
            "n_molecules": self.n_molecules,
            "n_atoms": self.n_atoms,
            "n_bonds": self.n_bonds,
            "bond_source": self.bond_source,
            "bond_source_text": _BOND_SOURCE_TEXT[self.bond_source],
            "hydrogens": self.hydrogens,
            "charges": self.charges,
            "trustworthy_typing": self.trustworthy_typing,
            "warnings": list(self.warnings),
        }


# ---------------------------------------------------------------------------
# Open Babel
# ---------------------------------------------------------------------------


def _obabel(args: list[str], *, what: str) -> str:
    """Run obabel, raising with its own diagnosis on failure."""
    deps.require("obabel_binary", reason=f"convert {what} to mol2")
    command = ["obabel", *args]
    proc = subprocess.run(command, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise ConversionError(
            f"Open Babel could not convert {what}.\n"
            f"  command: {' '.join(command)}\n"
            f"  stderr : {proc.stderr.strip()[:500]}"
        )
    return proc.stderr  # obabel reports its molecule count on stderr


def _write_mol2(
    source: Path,
    destination: Path,
    *,
    charges: str,
    what: str,
) -> None:
    args = [str(source), "-O", str(destination)]
    if charges and charges != "none":
        args += ["--partialcharge", charges]
    _obabel(args, what=what)
    if not destination.exists() or destination.stat().st_size == 0:
        raise ConversionError(f"Open Babel wrote no output for {source.name}")


# ---------------------------------------------------------------------------
# Reading the result back
# ---------------------------------------------------------------------------


def _count_mol2(path: Path) -> tuple[int, int, int]:
    """(molecules, atoms, bonds) read from the mol2 counts lines.

    The line after @<TRIPOS>MOLECULE is a name; the one after that holds
    the counts. Reading the declared counts rather than re-parsing the
    atom block means a malformed file is reported as malformed.
    """
    molecules = atoms = bonds = 0
    lines = path.read_text(errors="replace").splitlines()
    for index, line in enumerate(lines):
        if not line.startswith("@<TRIPOS>MOLECULE"):
            continue
        molecules += 1
        counts_at = index + 2
        if counts_at < len(lines):
            fields = lines[counts_at].split()
            if fields and fields[0].isdigit():
                atoms += int(fields[0])
                if len(fields) > 1 and fields[1].isdigit():
                    bonds += int(fields[1])
    return molecules, atoms, bonds


def _has_hydrogens(path: Path) -> bool:
    """True if the mol2 atom block contains any hydrogen."""
    in_atoms = False
    for line in path.read_text(errors="replace").splitlines():
        if line.startswith("@<TRIPOS>ATOM"):
            in_atoms = True
            continue
        if line.startswith("@<TRIPOS>"):
            in_atoms = False
            continue
        if in_atoms:
            fields = line.split()
            if len(fields) >= 6 and fields[5].split(".")[0] == "H":
                return True
    return False


# ---------------------------------------------------------------------------
# The PDBQT route, via Meeko
# ---------------------------------------------------------------------------


def _pdbqt_via_template(
    source: Path,
    destination: Path,
    *,
    poses: Optional[int],
    charges: str,
    record: ConversionRecord,
) -> bool:
    """Rebuild the full molecule from Meeko's stored SMILES.

    Returns False if the file carries no usable template, so the caller can
    fall back and say so.
    """
    try:
        from meeko import PDBQTMolecule, RDKitMolCreate
        from rdkit import Chem
    except ImportError:
        return False

    try:
        pdbqt = PDBQTMolecule.from_file(str(source), skip_typing=True)
        molecules = RDKitMolCreate.from_pdbqt_mol(pdbqt)
    except Exception as exc:  # the file may predate Meeko, or be hand-made
        log.debug("meeko could not read %s: %s", source, exc)
        return False

    molecules = [m for m in molecules if m is not None]
    if not molecules:
        return False

    # Each RDKit molecule carries every docked pose as a conformer.
    with tempfile.TemporaryDirectory() as tmp:
        sdf = Path(tmp) / "poses.sdf"
        written = 0
        writer = Chem.SDWriter(str(sdf))
        try:
            for molecule in molecules:
                n_conformers = molecule.GetNumConformers()
                if n_conformers == 0:
                    continue
                wanted = (
                    range(n_conformers)
                    if poses is None
                    else range(min(poses, n_conformers))
                )
                for index in wanted:
                    conformer = molecule.GetConformer(index)
                    molecule.SetProp("_Name", f"{source.stem}_pose{index + 1}")
                    writer.write(molecule, confId=conformer.GetId())
                    written += 1
        finally:
            writer.close()

        if written == 0:
            return False
        _write_mol2(sdf, destination, charges=charges, what=source.name)

    record.bond_source = BOND_SOURCE_TEMPLATE
    record.hydrogens = "restored"
    return True


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def to_mol2(
    source: Path | str,
    destination: Optional[Path | str] = None,
    *,
    poses: Optional[int] = None,
    charges: str = "gasteiger",
    allow_perceived: bool = True,
) -> ConversionRecord:
    """Convert a structure to SYBYL mol2.

    `poses` limits how many docked modes are written (None writes all).
    `charges` is an Open Babel partial-charge model, or "none".
    With `allow_perceived` False, a conversion that would have to guess
    bond orders raises instead of producing a file that looks authoritative.
    """
    source = Path(source).expanduser().resolve()
    if not source.exists():
        raise ConversionError(f"no such file: {source}")

    destination = (
        Path(destination).expanduser()
        if destination
        else source.with_suffix(".mol2")
    )
    destination.parent.mkdir(parents=True, exist_ok=True)

    record = ConversionRecord(source=source, destination=destination)
    record.charges = charges if charges and charges != "none" else "none"
    suffix = source.suffix.lower()

    if suffix == ".pdbqt":
        rebuilt = _pdbqt_via_template(
            source, destination, poses=poses, charges=charges, record=record
        )
        if not rebuilt:
            if not allow_perceived:
                raise ConversionError(
                    f"{source.name} carries no Meeko SMILES remark, so its "
                    "bond orders cannot be recovered. Converting it would "
                    "guess every bond and leave the merged non-polar "
                    "hydrogens missing. Re-prepare the ligand with Meeko, "
                    "or pass allow_perceived=True to accept a guessed file."
                )
            _write_mol2(source, destination, charges=charges, what=source.name)
            record.bond_source = BOND_SOURCE_PERCEIVED
            record.hydrogens = "polar-only"
            record.warnings.append(
                "No Meeko SMILES remark in this PDBQT: bond orders were "
                "guessed from distance and the merged non-polar hydrogens "
                "could not be restored. SYBYL atom types in this file are "
                "not reliable."
            )
    else:
        if suffix not in _EXPLICIT_BOND_FORMATS and not allow_perceived:
            raise ConversionError(
                f"{suffix or 'this format'} states no bond orders, so they "
                "would be perceived from distance."
            )
        _write_mol2(source, destination, charges=charges, what=source.name)
        if suffix in _EXPLICIT_BOND_FORMATS:
            record.bond_source = BOND_SOURCE_EXPLICIT
        else:
            record.bond_source = BOND_SOURCE_PERCEIVED
            record.warnings.append(
                f"{suffix} carries no bond block, so bond orders and SYBYL "
                "atom types were perceived from interatomic distances. For a "
                "protein this is usually acceptable; check any cofactor."
            )

    molecules, atoms, bonds = _count_mol2(destination)
    record.n_molecules = molecules
    record.n_atoms = atoms
    record.n_bonds = bonds
    if record.hydrogens == "none":
        record.hydrogens = "present" if _has_hydrogens(destination) else "none"
    if record.hydrogens == "none":
        record.warnings.append(
            "The output has no hydrogens. Most mol2 consumers expect them; "
            "add them before use if the downstream tool types atoms by H count."
        )

    log.info(
        "converted %s -> %s (%d molecules, bonds: %s)",
        source.name,
        destination.name,
        molecules,
        record.bond_source,
    )
    return record


def _distinct_target(out_dir: Path, source: Path, taken: set[Path]) -> Path:
    """A destination for ``source`` that no earlier source already claimed.

    The plain stem is preferred, because that is the name people expect.
    Only when it is already spoken for does the name grow: first by the
    source's format, which is what usually distinguishes two files with
    the same stem, and then by a counter, so the function always
    terminates.
    """
    candidate = out_dir / f"{source.stem}.mol2"
    if candidate not in taken:
        return candidate

    suffix = source.suffix.lstrip(".").lower()
    if suffix:
        candidate = out_dir / f"{source.stem}_from_{suffix}.mol2"
        if candidate not in taken:
            return candidate

    index = 2
    while True:
        candidate = out_dir / f"{source.stem}_{index}.mol2"
        if candidate not in taken:
            return candidate
        index += 1


def to_mol2_many(
    sources: list[Path | str],
    out_dir: Path | str,
    *,
    poses: Optional[int] = None,
    charges: str = "gasteiger",
) -> list[ConversionRecord]:
    """Convert several files into one directory, continuing past failures.

    Destinations are made distinct before anything is written. Two sources
    can share a stem and differ only in extension or folder -- a run holds
    both ``poses/x_out_pose1.pdbqt`` and ``interactions/x_out_pose1.sdf``
    -- and naming the output after the stem alone silently overwrote the
    first conversion with the second. The caller got two successful
    records and one file, with no indication which had survived.
    """
    out_dir = Path(out_dir).expanduser()
    out_dir.mkdir(parents=True, exist_ok=True)
    records: list[ConversionRecord] = []
    taken: set[Path] = set()
    for item in sources:
        item = Path(item)
        target = _distinct_target(out_dir, item, taken)
        taken.add(target)
        try:
            records.append(
                to_mol2(item, target, poses=poses, charges=charges)
            )
        except (ConversionError, deps.MissingDependency) as exc:
            failed = ConversionRecord(source=item, destination=target)
            failed.warnings.append(str(exc))
            records.append(failed)
    return records
