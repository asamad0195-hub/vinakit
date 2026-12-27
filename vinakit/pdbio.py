"""
PDB input, parsing, and structure reconciliation.

This module answers one hard question: **what is actually missing from this
structure?** Getting that wrong is the most common way a docking pipeline
silently produces nonsense, so the parsing here is deliberately explicit
about the cases that trip people up:

* **Insertion codes.** Residue 100, 100A, 100B are three residues. Treating
  the number alone as the key merges them and invents a gap.
* **Negative and zero residue numbers.** Expression tags and engineered
  constructs routinely number residues from -5. Numbering is not an index.
* **Altlocs.** Alternate conformations duplicate atoms. Counting atoms
  without collapsing altlocs over-counts; dropping all altlocs can empty a
  residue.
* **Zero-occupancy atoms.** Present in the file, not actually observed.
  Deposited as placeholders. They must count as *missing*, not present.
* **MSE and friends.** Selenomethionine is a HETATM but it is part of the
  chain, and SEQRES lists it as MSE. Treating HETATM as "not protein"
  fragments the chain and produces spurious gaps.
* **Chains without SEQRES.** Older entries and many predicted models have no
  SEQRES at all. With no target sequence there is nothing to compare, so
  gap detection must degrade honestly rather than report "no gaps".
* **UNK residues.** Modelled as backbone-only with unknown identity. They
  are neither present nor cleanly missing.
* **Multiple models.** NMR ensembles. Docking uses one; which one is a
  decision the user should make.
* **Numbering gaps that are not sequence gaps.** A jump from residue 50 to
  60 with nothing missing from SEQRES means the author renumbered, not that
  nine residues are unobserved. This is why reconciliation goes through the
  SEQRES sequence rather than through residue arithmetic.
"""

from __future__ import annotations

import gzip
import io
import re
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional

from .logging_setup import get_logger, log_decision

log = get_logger("pdbio")


# ---------------------------------------------------------------------------
# Residue chemistry reference data
# ---------------------------------------------------------------------------

#: Three-letter -> one-letter for the standard amino acids, plus the
#: modified residues common enough to appear in SEQRES of ordinary entries.
#: MSE (selenomethionine) is by far the most important: it is deposited as
#: HETATM but is a genuine chain member.
AA3_TO_1: dict[str, str] = {
    "ALA": "A", "ARG": "R", "ASN": "N", "ASP": "D", "CYS": "C",
    "GLN": "Q", "GLU": "E", "GLY": "G", "HIS": "H", "ILE": "I",
    "LEU": "L", "LYS": "K", "MET": "M", "PHE": "F", "PRO": "P",
    "SER": "S", "THR": "T", "TRP": "W", "TYR": "Y", "VAL": "V",
    # modified residues treated as their parent
    "MSE": "M",   # selenomethionine
    "SEC": "U",   # selenocysteine
    "PYL": "O",   # pyrrolysine
    "HYP": "P",   # hydroxyproline
    "CSO": "C", "CSD": "C", "CME": "C", "OCS": "C", "CSS": "C",
    "SEP": "S", "TPO": "T", "PTR": "Y",  # phosphorylated
    "MLY": "K", "M3L": "K", "ALY": "K", "KCX": "K",
    "CGU": "E", "PCA": "Q", "ASX": "B", "GLX": "Z",
    "UNK": "X",
    # D-amino acids and rarities seen in SEQRES
    "DAL": "A", "DAR": "R", "DSG": "N", "DAS": "D", "DCY": "C",
    "DGN": "Q", "DGL": "E", "DHI": "H", "DIL": "I", "DLE": "L",
    "DLY": "K", "DPN": "F", "DPR": "P", "DSN": "S", "DTH": "T",
    "DTR": "W", "DTY": "Y", "DVA": "V",
}

#: Residues that are chain members despite being deposited as HETATM.
HETATM_CHAIN_RESIDUES = frozenset(
    name for name in AA3_TO_1 if name not in {
        "ALA", "ARG", "ASN", "ASP", "CYS", "GLN", "GLU", "GLY", "HIS",
        "ILE", "LEU", "LYS", "MET", "PHE", "PRO", "SER", "THR", "TRP",
        "TYR", "VAL",
    }
)

#: Nucleic acid residues, so DNA/RNA chains are recognised and not mistaken
#: for ligands or protein.
NUCLEIC_RESIDUES = frozenset(
    {
        "A", "C", "G", "U", "I",
        "DA", "DC", "DG", "DT", "DU", "DI",
        "5MC", "7MG", "PSU", "1MA", "H2U", "OMC", "OMG", "2MG", "M2G",
    }
)

#: Canonical heavy (non-hydrogen) atom names per standard residue.
#: Used to detect missing side-chain atoms. OXT (C-terminal carboxyl oxygen)
#: is excluded throughout because it is only present on the final residue.
RESIDUE_HEAVY_ATOMS: dict[str, frozenset[str]] = {
    "ALA": frozenset({"N", "CA", "C", "O", "CB"}),
    "ARG": frozenset({"N", "CA", "C", "O", "CB", "CG", "CD", "NE", "CZ", "NH1", "NH2"}),
    "ASN": frozenset({"N", "CA", "C", "O", "CB", "CG", "OD1", "ND2"}),
    "ASP": frozenset({"N", "CA", "C", "O", "CB", "CG", "OD1", "OD2"}),
    "CYS": frozenset({"N", "CA", "C", "O", "CB", "SG"}),
    "GLN": frozenset({"N", "CA", "C", "O", "CB", "CG", "CD", "OE1", "NE2"}),
    "GLU": frozenset({"N", "CA", "C", "O", "CB", "CG", "CD", "OE1", "OE2"}),
    "GLY": frozenset({"N", "CA", "C", "O"}),
    "HIS": frozenset({"N", "CA", "C", "O", "CB", "CG", "ND1", "CD2", "CE1", "NE2"}),
    "ILE": frozenset({"N", "CA", "C", "O", "CB", "CG1", "CG2", "CD1"}),
    "LEU": frozenset({"N", "CA", "C", "O", "CB", "CG", "CD1", "CD2"}),
    "LYS": frozenset({"N", "CA", "C", "O", "CB", "CG", "CD", "CE", "NZ"}),
    "MET": frozenset({"N", "CA", "C", "O", "CB", "CG", "SD", "CE"}),
    "MSE": frozenset({"N", "CA", "C", "O", "CB", "CG", "SE", "CE"}),
    "PHE": frozenset({"N", "CA", "C", "O", "CB", "CG", "CD1", "CD2", "CE1", "CE2", "CZ"}),
    "PRO": frozenset({"N", "CA", "C", "O", "CB", "CG", "CD"}),
    "SER": frozenset({"N", "CA", "C", "O", "CB", "OG"}),
    "THR": frozenset({"N", "CA", "C", "O", "CB", "OG1", "CG2"}),
    "TRP": frozenset(
        {"N", "CA", "C", "O", "CB", "CG", "CD1", "CD2", "NE1", "CE2", "CE3",
         "CZ2", "CZ3", "CH2"}
    ),
    "TYR": frozenset(
        {"N", "CA", "C", "O", "CB", "CG", "CD1", "CD2", "CE1", "CE2", "CZ", "OH"}
    ),
    "VAL": frozenset({"N", "CA", "C", "O", "CB", "CG1", "CG2"}),
}

#: Backbone atoms, used for chain-break detection and RMSD.
BACKBONE_ATOMS = frozenset({"N", "CA", "C", "O"})

#: Maximum plausible C(i)-N(i+1) distance in Angstrom. A peptide bond is
#: ~1.33 A; beyond ~2.5 A the chain is broken even if numbering is
#: consecutive. cis/trans and strain never stretch it that far.
MAX_PEPTIDE_BOND = 2.5


# ---------------------------------------------------------------------------
# Atom and residue records
# ---------------------------------------------------------------------------


@dataclass
class Atom:
    """One ATOM/HETATM record, parsed by column as the format requires."""

    serial: int
    name: str
    altloc: str
    resname: str
    chain: str
    resseq: int
    icode: str
    x: float
    y: float
    z: float
    occupancy: float
    bfactor: float
    element: str
    is_hetatm: bool
    model: int = 1

    @property
    def coords(self) -> tuple[float, float, float]:
        return (self.x, self.y, self.z)

    @property
    def is_hydrogen(self) -> bool:
        # Element column is authoritative when present; fall back to the
        # name, where a leading digit precedes the element (e.g. "1HB").
        if self.element:
            return self.element.strip().upper() == "H"
        stripped = self.name.strip().lstrip("0123456789")
        return stripped[:1].upper() == "H"

    @property
    def observed(self) -> bool:
        """False for zero-occupancy placeholder atoms.

        These appear in the file but were not experimentally observed; the
        depositor left them as markers. Counting them as present is how a
        pipeline ends up docking against a side chain that isn't there.
        """
        return self.occupancy > 0.0


@dataclass
class Residue:
    """A residue, keyed the way the PDB format actually identifies one."""

    chain: str
    resseq: int
    icode: str
    resname: str
    atoms: list[Atom] = field(default_factory=list)
    model: int = 1

    @property
    def key(self) -> tuple[str, int, str]:
        """The only safe residue identity: chain + number + insertion code."""
        return (self.chain, self.resseq, self.icode)

    @property
    def label(self) -> str:
        """Human-readable, e.g. 'A:45' or 'A:100A'."""
        return f"{self.chain}:{self.resseq}{self.icode.strip()}"

    @property
    def is_amino_acid(self) -> bool:
        return self.resname in AA3_TO_1

    @property
    def is_nucleic(self) -> bool:
        return self.resname in NUCLEIC_RESIDUES

    @property
    def one_letter(self) -> str:
        return AA3_TO_1.get(self.resname, "X")

    def heavy_atoms(self, *, observed_only: bool = True) -> list[Atom]:
        return [
            a
            for a in self.atoms
            if not a.is_hydrogen and (a.observed or not observed_only)
        ]

    def heavy_atom_names(self, *, observed_only: bool = True) -> set[str]:
        """Distinct heavy-atom names, with altlocs collapsed.

        Collapsing by name is what makes altloc handling correct: two
        conformations of the same side chain contribute one set of names.
        """
        return {a.name.strip() for a in self.heavy_atoms(observed_only=observed_only)}

    def missing_atoms(self) -> set[str]:
        """Heavy atoms the residue should have but does not.

        Returns an empty set for residues whose complement is unknown
        (ligands, modified residues not in the table) rather than guessing.
        """
        expected = RESIDUE_HEAVY_ATOMS.get(self.resname)
        if expected is None:
            return set()
        return set(expected) - self.heavy_atom_names()

    @property
    def is_backbone_only(self) -> bool:
        """True when the side chain is entirely absent.

        Common in low-resolution structures and for deliberately truncated
        residues. Distinguished from "a few atoms missing" because it needs a
        different fix.
        """
        expected = RESIDUE_HEAVY_ATOMS.get(self.resname)
        if expected is None or self.resname == "GLY":
            return False
        present = self.heavy_atom_names()
        sidechain_expected = set(expected) - BACKBONE_ATOMS
        return bool(sidechain_expected) and not (present - BACKBONE_ATOMS)

    def center(self) -> tuple[float, float, float]:
        atoms = self.heavy_atoms() or self.atoms
        n = len(atoms)
        if n == 0:
            raise ValueError(f"residue {self.label} has no atoms")
        return (
            sum(a.x for a in atoms) / n,
            sum(a.y for a in atoms) / n,
            sum(a.z for a in atoms) / n,
        )


# ---------------------------------------------------------------------------
# Structure
# ---------------------------------------------------------------------------


@dataclass
class Gap:
    """A stretch of residues present in SEQRES but absent from ATOM."""

    chain: str
    #: 0-based indices into the SEQRES sequence.
    start_index: int
    end_index: int
    sequence: str
    #: Residue number of the observed residue before the gap, if any.
    before: Optional[tuple[int, str]] = None
    #: Residue number of the observed residue after the gap, if any.
    after: Optional[tuple[int, str]] = None

    @property
    def length(self) -> int:
        return self.end_index - self.start_index + 1

    @property
    def is_terminal(self) -> bool:
        """A gap with observed residues on only one side.

        Terminal gaps have no geometric restraint on the free end, so a
        rebuilt terminal tail is essentially invented. Internal loops are
        anchored at both ends and are far more trustworthy.
        """
        return self.before is None or self.after is None

    @property
    def kind(self) -> str:
        if self.before is None and self.after is None:
            return "whole-chain"
        if self.before is None:
            return "N-terminal"
        if self.after is None:
            return "C-terminal"
        return "internal"

    def describe(self) -> str:
        where = ""
        if self.before and self.after:
            where = (
                f" between {self.chain}:{self.before[0]}{self.before[1].strip()}"
                f" and {self.chain}:{self.after[0]}{self.after[1].strip()}"
            )
        elif self.after:
            where = f" before {self.chain}:{self.after[0]}{self.after[1].strip()}"
        elif self.before:
            where = f" after {self.chain}:{self.before[0]}{self.before[1].strip()}"
        return (
            f"{self.kind} gap in chain {self.chain}, {self.length} residue(s)"
            f"{where}: {self.sequence}"
        )


@dataclass
class ChainBreak:
    """Consecutive observed residues too far apart to be bonded.

    Distinct from a Gap: a chain break is detected geometrically, so it
    catches cases where SEQRES is absent or where the numbering hides the
    discontinuity.
    """

    chain: str
    before: str
    after: str
    distance: float


@dataclass
class Structure:
    """A parsed PDB file, with the bookkeeping needed for reconciliation."""

    path: Optional[Path]
    pdb_id: Optional[str]
    header: dict[str, str] = field(default_factory=dict)
    #: All raw lines, kept so headers can be re-scanned and output written.
    lines: list[str] = field(default_factory=list)
    atoms: list[Atom] = field(default_factory=list)
    #: SEQRES sequences as one-letter strings, per chain.
    seqres: dict[str, str] = field(default_factory=dict)
    #: SEQRES as three-letter codes, per chain, for MODELLER alignment.
    seqres3: dict[str, list[str]] = field(default_factory=dict)
    #: SITE records: site name -> list of (chain, resseq, icode, resname).
    sites: dict[str, list[tuple[str, int, str, str]]] = field(default_factory=dict)
    #: REMARK 800 descriptions, site name -> text.
    site_descriptions: dict[str, str] = field(default_factory=dict)
    #: Number of MODEL records found (NMR ensembles, multi-state entries).
    n_models: int = 1
    #: Resolution in Angstrom, if the header gives one.
    resolution: Optional[float] = None
    #: Experimental method from the EXPDTA record.
    method: Optional[str] = None

    # -- residue views ------------------------------------------------------

    def residues(self, model: int = 1) -> list[Residue]:
        """Residues in file order, for one model.

        Grouping is by (chain, resseq, icode, resname). Including resname in
        the key handles microheterogeneity, where the same position carries
        two different residue types at partial occupancy.
        """
        grouped: dict[tuple[str, int, str, str], Residue] = {}
        order: list[tuple[str, int, str, str]] = []
        for atom in self.atoms:
            if atom.model != model:
                continue
            key = (atom.chain, atom.resseq, atom.icode, atom.resname)
            residue = grouped.get(key)
            if residue is None:
                residue = Residue(
                    chain=atom.chain,
                    resseq=atom.resseq,
                    icode=atom.icode,
                    resname=atom.resname,
                    model=model,
                )
                grouped[key] = residue
                order.append(key)
            residue.atoms.append(atom)
        return [grouped[k] for k in order]

    def polymer_residues(self, model: int = 1) -> list[Residue]:
        """Residues that are part of a protein chain.

        Includes HETATM residues such as MSE that genuinely belong to the
        chain -- excluding them is what creates phantom gaps.
        """
        return [r for r in self.residues(model) if r.is_amino_acid]

    def chains(self, model: int = 1) -> list[str]:
        seen: list[str] = []
        for residue in self.polymer_residues(model):
            if residue.chain not in seen:
                seen.append(residue.chain)
        return seen

    def observed_sequence(self, chain: str, model: int = 1) -> str:
        return "".join(
            r.one_letter
            for r in self.polymer_residues(model)
            if r.chain == chain
        )

    def residue_labels(self, model: int = 1) -> set[str]:
        """All residue labels, for validating user-supplied residue lists."""
        return {
            f"{r.chain}:{r.resseq}{r.icode.strip()}"
            for r in self.residues(model)
        }

    # -- heteroatoms --------------------------------------------------------

    def het_residues(self, model: int = 1) -> list[Residue]:
        """HETATM residues that are not chain members and not water."""
        return [
            r
            for r in self.residues(model)
            if r.atoms
            and r.atoms[0].is_hetatm
            and r.resname not in HETATM_CHAIN_RESIDUES
            and r.resname not in {"HOH", "DOD", "WAT"}
        ]

    def waters(self, model: int = 1) -> list[Residue]:
        return [
            r for r in self.residues(model) if r.resname in {"HOH", "DOD", "WAT"}
        ]


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------


def _parse_atom_line(line: str, model: int) -> Optional[Atom]:
    """Parse one ATOM/HETATM record by fixed column positions.

    The PDB format is column-oriented, not whitespace-delimited. Splitting on
    whitespace breaks on, for example, residue numbers that run into
    insertion codes or coordinates that touch. Columns are per the v3.3 spec.
    """
    try:
        name = line[12:16]
        altloc = line[16]
        resname = line[17:20].strip()
        chain = line[21].strip() or " "
        resseq_raw = line[22:26].strip()
        icode = line[26]
        x = float(line[30:38])
        y = float(line[38:46])
        z = float(line[46:54])
    except (IndexError, ValueError):
        return None

    # Hybrid-36 and plain-integer residue numbers; negative values are legal.
    try:
        resseq = int(resseq_raw)
    except ValueError:
        return None

    try:
        serial = int(line[6:11])
    except (IndexError, ValueError):
        serial = 0

    # Occupancy and B-factor are optional in practice.
    try:
        occupancy = float(line[54:60])
    except (IndexError, ValueError):
        occupancy = 1.0
    try:
        bfactor = float(line[60:66])
    except (IndexError, ValueError):
        bfactor = 0.0

    element = line[76:78].strip() if len(line) >= 78 else ""

    return Atom(
        serial=serial,
        name=name.strip(),
        altloc=altloc,
        resname=resname,
        chain=chain,
        resseq=resseq,
        icode=icode,
        x=x,
        y=y,
        z=z,
        occupancy=occupancy,
        bfactor=bfactor,
        element=element,
        is_hetatm=line.startswith("HETATM"),
        model=model,
    )


_RESOLUTION_RE = re.compile(
    r"REMARK\s+2\s+RESOLUTION\.\s+([0-9.]+)\s+ANGSTROMS", re.IGNORECASE
)


def parse_pdb(text: str, *, path: Optional[Path] = None,
              pdb_id: Optional[str] = None) -> Structure:
    """Parse PDB text into a Structure.

    Written by hand rather than delegated to Biopython because the
    reconciliation step needs details Biopython's default parser discards or
    normalises: zero-occupancy atoms, raw insertion codes, SEQRES in
    three-letter form, SITE records, and REMARK 800 text.
    """
    structure = Structure(path=path, pdb_id=pdb_id)
    structure.lines = text.splitlines()

    model = 1
    models_seen: set[int] = set()
    seqres3: dict[str, list[str]] = defaultdict(list)

    for line in structure.lines:
        record = line[:6]

        if record == "MODEL ":
            try:
                model = int(line[10:14])
            except ValueError:
                model += 1
            models_seen.add(model)
            continue

        if record == "ENDMDL":
            continue

        if record in ("ATOM  ", "HETATM"):
            atom = _parse_atom_line(line, model)
            if atom is not None:
                structure.atoms.append(atom)
                models_seen.add(model)
            continue

        if record == "SEQRES":
            # SEQRES  1 A  245  MET GLY SER ...
            chain = line[11:12].strip() or " "
            residues = line[19:].split()
            seqres3[chain].extend(residues)
            continue

        if record == "SITE  ":
            # SITE 1 AC1 5 HIS A  57  ASP A 102 ...
            name = line[11:14].strip()
            entries = structure.sites.setdefault(name, [])
            # Four residue slots per SITE line, 11 columns each from col 18.
            for offset in range(18, 62, 11):
                chunk = line[offset : offset + 11]
                if len(chunk) < 10 or not chunk.strip():
                    continue
                resname = chunk[0:3].strip()
                chain = chunk[4:5].strip() or " "
                num_raw = chunk[5:9].strip()
                icode = chunk[9:10] if len(chunk) > 9 else " "
                if not resname or not num_raw:
                    continue
                try:
                    resseq = int(num_raw)
                except ValueError:
                    continue
                entries.append((chain, resseq, icode, resname))
            continue

        if line.startswith("REMARK 800"):
            # SITE_IDENTIFIER / SITE_DESCRIPTION pairs.
            body = line[11:].strip()
            if body.startswith("SITE_IDENTIFIER:"):
                structure.header["_last_site_id"] = body.split(":", 1)[1].strip()
            elif body.startswith("SITE_DESCRIPTION:"):
                site_id = structure.header.get("_last_site_id", "")
                description = body.split(":", 1)[1].strip()
                if site_id:
                    existing = structure.site_descriptions.get(site_id, "")
                    structure.site_descriptions[site_id] = (
                        f"{existing} {description}".strip()
                    )
            continue

        if record == "HEADER":
            structure.header["HEADER"] = line[10:].rstrip()
            if not structure.pdb_id and len(line) >= 66:
                candidate = line[62:66].strip()
                if candidate:
                    structure.pdb_id = candidate
            continue

        if record == "TITLE ":
            structure.header["TITLE"] = (
                structure.header.get("TITLE", "") + " " + line[10:].strip()
            ).strip()
            continue

        if record == "EXPDTA":
            structure.method = line[10:].strip()
            continue

        if line.startswith("REMARK   2"):
            match = _RESOLUTION_RE.search(line)
            if match:
                try:
                    structure.resolution = float(match.group(1))
                except ValueError:
                    pass
            continue

    structure.header.pop("_last_site_id", None)
    structure.n_models = max(len(models_seen), 1)
    structure.seqres3 = {c: list(v) for c, v in seqres3.items()}
    structure.seqres = {
        chain: "".join(AA3_TO_1.get(r, "X") for r in residues)
        for chain, residues in structure.seqres3.items()
    }

    # SEQRES for a nucleic-acid or sugar chain is not a protein sequence;
    # keeping it would make reconciliation compare nonsense.
    for chain, residues in list(structure.seqres3.items()):
        protein_like = sum(1 for r in residues if r in AA3_TO_1)
        if residues and protein_like / len(residues) < 0.5:
            log.debug(
                "chain %s SEQRES is not protein (%d/%d standard residues); "
                "excluding it from gap analysis",
                chain,
                protein_like,
                len(residues),
            )
            structure.seqres.pop(chain, None)
            structure.seqres3.pop(chain, None)

    return structure


# ---------------------------------------------------------------------------
# Fetching
# ---------------------------------------------------------------------------

RCSB_PDB_URL = "https://files.rcsb.org/download/{pdb_id}.pdb.gz"
RCSB_CIF_URL = "https://files.rcsb.org/download/{pdb_id}.cif.gz"

PDB_ID_RE = re.compile(r"^[0-9][A-Za-z0-9]{3}$")
#: Extended PDB IDs (pdb_0000XXXX) are accepted and reduced to the short form.
EXTENDED_ID_RE = re.compile(r"^pdb_[0-9]{4}([0-9a-zA-Z]{4})$", re.IGNORECASE)


def looks_like_pdb_id(value: str) -> bool:
    """True if `value` is a PDB accession rather than a path."""
    candidate = value.strip()
    if PDB_ID_RE.match(candidate):
        return True
    return bool(EXTENDED_ID_RE.match(candidate))


def normalise_pdb_id(value: str) -> str:
    candidate = value.strip()
    match = EXTENDED_ID_RE.match(candidate)
    if match:
        return match.group(1).upper()
    return candidate.upper()


def fetch_pdb(
    pdb_id: str,
    *,
    cache_dir: Optional[Path] = None,
    timeout: float = 60.0,
) -> tuple[str, Path]:
    """Download a PDB entry, returning (text, cached_path).

    Only the legacy PDB format is used: the toolkit's parser, MODELLER and
    the AutoDock tooling all speak it. Entries too large for the PDB format
    (very big ribosomes and the like) are rejected with an explanation
    rather than silently truncated.
    """
    pdb_id = normalise_pdb_id(pdb_id)
    if not PDB_ID_RE.match(pdb_id):
        raise ValueError(
            f"{pdb_id!r} is not a valid PDB ID. Expected four characters "
            "starting with a digit, e.g. 4KEY."
        )

    cache_dir = Path(cache_dir) if cache_dir else Path.cwd() / ".vinakit-cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    cached = cache_dir / f"{pdb_id}.pdb"

    if cached.exists() and cached.stat().st_size > 0:
        log.info("using cached structure %s", cached)
        return cached.read_text(), cached

    url = RCSB_PDB_URL.format(pdb_id=pdb_id)
    log.info("fetching %s", url)
    request = urllib.request.Request(
        url,
        headers={
            # Generic client identifier: no user or project details.
            "User-Agent": "vinakit/0.1 (structure-based docking toolkit)"
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise FileNotFoundError(
                f"PDB entry {pdb_id} was not found at RCSB (HTTP 404).\n"
                "  Check the ID. Note that entries too large for the legacy "
                "PDB format are distributed only as mmCIF; this toolkit needs "
                "the PDB format."
            ) from exc
        raise RuntimeError(
            f"failed to download {pdb_id}: HTTP {exc.code} {exc.reason}"
        ) from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(
            f"could not reach RCSB to download {pdb_id}: {exc.reason}.\n"
            "  If you are offline, pass a local PDB file instead."
        ) from exc

    try:
        with gzip.GzipFile(fileobj=io.BytesIO(raw)) as handle:
            text = handle.read().decode("utf-8", errors="replace")
    except OSError:
        text = raw.decode("utf-8", errors="replace")

    cached.write_text(text)
    log.info("cached to %s", cached)
    return text, cached


def load_structure(
    source: str | Path,
    *,
    cache_dir: Optional[Path] = None,
) -> Structure:
    """Load from a path or a PDB ID, whichever `source` looks like."""
    text_source = str(source)

    path = Path(text_source).expanduser()
    if path.exists():
        text = path.read_text()
        return parse_pdb(text, path=path)

    if looks_like_pdb_id(text_source):
        pdb_id = normalise_pdb_id(text_source)
        text, cached = fetch_pdb(pdb_id, cache_dir=cache_dir)
        return parse_pdb(text, path=cached, pdb_id=pdb_id)

    # A UniProt accession means the AlphaFold database. The two
    # namespaces cannot collide -- a PDB ID is four characters starting
    # with a digit, which no accession is -- so this needs no flag and
    # cannot silently shadow an experimental entry. Imported here rather
    # than at module scope: alphafold reads structures this module
    # produces, and a top-level import would close the circle.
    from . import alphafold as _alphafold  # noqa: PLC0415

    if _alphafold.looks_like_alphafold(text_source):
        model = _alphafold.fetch_alphafold(text_source, cache_dir=cache_dir)
        return parse_pdb(model.path.read_text(), path=model.path)

    raise FileNotFoundError(
        f"{source!r} is neither an existing file, a PDB ID, nor a UniProt "
        "accession.\n"
        "  Give a path to a .pdb file, a four-character PDB accession such "
        "as 4KEY, or a UniProt accession such as P00533 for the AlphaFold "
        "prediction."
    )


# ---------------------------------------------------------------------------
# Reconciliation: SEQRES versus ATOM
# ---------------------------------------------------------------------------


@dataclass
class ChainReport:
    """What is missing from one chain."""

    chain: str
    seqres_length: int
    observed_length: int
    gaps: list[Gap] = field(default_factory=list)
    chain_breaks: list[ChainBreak] = field(default_factory=list)
    #: Residues with one or more side-chain heavy atoms absent.
    incomplete_residues: list[tuple[str, set[str]]] = field(default_factory=list)
    #: Residues whose side chain is entirely absent.
    backbone_only: list[str] = field(default_factory=list)
    #: Residues modelled as UNK.
    unknown_residues: list[str] = field(default_factory=list)
    #: True when the chain has no SEQRES, so gaps cannot be detected.
    seqres_missing: bool = False
    #: Alignment of SEQRES to observed, as produced by the aligner.
    alignment_identity: Optional[float] = None

    @property
    def has_gaps(self) -> bool:
        return bool(self.gaps)

    @property
    def n_missing_residues(self) -> int:
        return sum(g.length for g in self.gaps)

    @property
    def internal_gaps(self) -> list[Gap]:
        return [g for g in self.gaps if not g.is_terminal]

    @property
    def terminal_gaps(self) -> list[Gap]:
        return [g for g in self.gaps if g.is_terminal]


@dataclass
class StructureReport:
    """Reconciliation result for the whole structure."""

    chains: dict[str, ChainReport] = field(default_factory=dict)
    n_models: int = 1
    n_waters: int = 0
    het_counts: dict[str, int] = field(default_factory=dict)
    resolution: Optional[float] = None
    method: Optional[str] = None
    #: Residues carrying alternate conformations.
    altloc_residues: list[str] = field(default_factory=list)
    #: Atoms deposited with zero occupancy.
    zero_occupancy_atoms: int = 0

    @property
    def needs_modelling(self) -> bool:
        """True when anything is missing that MODELLER could repair."""
        return any(
            report.has_gaps or report.incomplete_residues or report.backbone_only
            for report in self.chains.values()
        )

    @property
    def total_missing_residues(self) -> int:
        return sum(r.n_missing_residues for r in self.chains.values())

    @property
    def total_incomplete_residues(self) -> int:
        return sum(len(r.incomplete_residues) for r in self.chains.values())

    def summary_lines(self) -> list[str]:
        """Human-readable summary for the log and the report."""
        lines: list[str] = []
        if self.method:
            detail = self.method
            if self.resolution is not None:
                detail += f", {self.resolution:.2f} A"
            lines.append(f"experiment: {detail}")
        if self.n_models > 1:
            lines.append(
                f"{self.n_models} models in file (NMR ensemble or multi-state "
                "entry); model 1 is used unless you choose another"
            )
        for chain, report in self.chains.items():
            if report.seqres_missing:
                lines.append(
                    f"chain {chain}: {report.observed_length} residues "
                    "observed, no SEQRES record -- missing residues cannot be "
                    "detected for this chain"
                )
            else:
                lines.append(
                    f"chain {chain}: {report.observed_length}/"
                    f"{report.seqres_length} residues observed"
                    + (
                        f", {report.n_missing_residues} missing in "
                        f"{len(report.gaps)} gap(s)"
                        if report.gaps
                        else ", complete"
                    )
                )
            for gap in report.gaps:
                lines.append(f"    {gap.describe()}")
            for break_ in report.chain_breaks:
                lines.append(
                    f"    chain break between {break_.before} and "
                    f"{break_.after} ({break_.distance:.2f} A apart)"
                )
            if report.backbone_only:
                shown = ", ".join(report.backbone_only[:8])
                more = (
                    f" and {len(report.backbone_only) - 8} more"
                    if len(report.backbone_only) > 8
                    else ""
                )
                lines.append(
                    f"    {len(report.backbone_only)} residue(s) with no side "
                    f"chain at all: {shown}{more}"
                )
            if report.incomplete_residues:
                shown = ", ".join(
                    f"{label}({'/'.join(sorted(atoms))})"
                    for label, atoms in report.incomplete_residues[:6]
                )
                more = (
                    f" and {len(report.incomplete_residues) - 6} more"
                    if len(report.incomplete_residues) > 6
                    else ""
                )
                lines.append(
                    f"    {len(report.incomplete_residues)} residue(s) with "
                    f"missing side-chain atoms: {shown}{more}"
                )
            if report.unknown_residues:
                lines.append(
                    f"    {len(report.unknown_residues)} UNK residue(s): "
                    + ", ".join(report.unknown_residues[:8])
                )
        if self.altloc_residues:
            lines.append(
                f"{len(self.altloc_residues)} residue(s) have alternate "
                "conformations: "
                + ", ".join(self.altloc_residues[:8])
            )
        if self.zero_occupancy_atoms:
            lines.append(
                f"{self.zero_occupancy_atoms} atom(s) deposited with zero "
                "occupancy; treated as unobserved"
            )
        if self.n_waters:
            lines.append(f"{self.n_waters} water molecules")
        if self.het_counts:
            lines.append(
                "heteroatoms: "
                + ", ".join(
                    f"{name} x{count}"
                    for name, count in sorted(
                        self.het_counts.items(), key=lambda kv: -kv[1]
                    )
                )
            )
        return lines


def _set_first_available(obj, *attribute_groups: list[tuple[str, float]]) -> bool:
    """Apply the first group of attributes that ``obj`` actually accepts.

    Each group is a list of ``(name, value)`` pairs that must all be settable
    together; groups are tried in order and the first fully-settable one wins.
    Returns ``False`` if no group applied, which lets the caller refuse rather
    than carry on with a silently mis-parameterised aligner.
    """
    for group in attribute_groups:
        # Probe by writing, never by reading. Reading an aggregate score such
        # as ``end_gap_score`` raises ValueError when the scores it covers
        # currently differ, so hasattr() is not a safe test here; assignment
        # is the only reliable way to ask whether a name is supported.
        try:
            for name, value in group:
                setattr(obj, name, value)
        except (AttributeError, ValueError):
            continue
        return True
    return False


def _align_seqres_to_observed(
    seqres: str,
    observed: str,
) -> Optional[list[Optional[int]]]:
    """Map each SEQRES position to an index in the observed sequence.

    Returns a list of length len(seqres) where entry i is the index into
    `observed` of the residue at SEQRES position i, or None if unobserved.

    Uses a global alignment with a heavy gap penalty on the observed side:
    observed residues should all appear in SEQRES, so gaps belong in the
    observed sequence, not in SEQRES. Falls back to None if the sequences
    are too dissimilar to align meaningfully, which happens when SEQRES
    describes a different construct than the coordinates.
    """
    if not seqres or not observed:
        return None

    try:
        from Bio import Align
    except ImportError:
        return None

    aligner = Align.PairwiseAligner()
    aligner.mode = "global"
    aligner.match_score = 2.0
    aligner.mismatch_score = -1.0
    # Opening a gap in SEQRES (an observed residue with no SEQRES counterpart)
    # should be very expensive; opening one in the observed sequence (an
    # unobserved residue) is expected and cheap to extend.
    aligner.open_gap_score = -6.0
    aligner.extend_gap_score = -0.2
    # Terminal gaps are free: unobserved tails are the norm.
    #
    # Biopython renamed these. Up to 1.88 the two ends were set separately as
    # ``target_end_gap_score`` / ``query_end_gap_score``; 1.89 dropped both in
    # favour of ``end_gap_score``, which covers the same four scores at once.
    # Setting an unknown attribute on a PairwiseAligner raises AttributeError
    # rather than being ignored, so probe instead of pinning a version: a
    # wrong guess here would silently charge for terminal gaps and report a
    # tail as an internal gap.
    if not _set_first_available(
        aligner,
        [("end_gap_score", 0.0)],
        [("target_end_gap_score", 0.0), ("query_end_gap_score", 0.0)],
    ):
        return None

    try:
        alignment = aligner.align(seqres, observed)[0]
    except (ValueError, IndexError, OverflowError):
        return None

    mapping: list[Optional[int]] = [None] * len(seqres)
    matches = 0
    # alignment.aligned gives paired blocks of (start, end) index ranges.
    for (t_start, t_end), (q_start, q_end) in zip(*alignment.aligned):
        for offset in range(t_end - t_start):
            t_index = t_start + offset
            q_index = q_start + offset
            mapping[t_index] = q_index
            if seqres[t_index] == observed[q_index]:
                matches += 1

    n_aligned = sum(1 for m in mapping if m is not None)
    if n_aligned == 0:
        return None

    identity = matches / n_aligned
    if identity < 0.8:
        log.warning(
            "SEQRES and observed sequence align at only %.0f%% identity; "
            "gap detection for this chain is unreliable. The SEQRES record "
            "may describe a different construct than the coordinates.",
            identity * 100,
        )
        return None

    return mapping


def _detect_chain_breaks(residues: list[Residue]) -> list[ChainBreak]:
    """Geometric chain-break detection on consecutive observed residues.

    Catches discontinuities that sequence comparison misses, including in
    chains with no SEQRES.
    """
    breaks: list[ChainBreak] = []
    for previous, current in zip(residues, residues[1:]):
        if previous.chain != current.chain:
            continue
        c_atom = next(
            (a for a in previous.atoms if a.name.strip() == "C" and a.observed),
            None,
        )
        n_atom = next(
            (a for a in current.atoms if a.name.strip() == "N" and a.observed),
            None,
        )
        if c_atom is None or n_atom is None:
            continue
        distance = (
            (c_atom.x - n_atom.x) ** 2
            + (c_atom.y - n_atom.y) ** 2
            + (c_atom.z - n_atom.z) ** 2
        ) ** 0.5
        if distance > MAX_PEPTIDE_BOND:
            breaks.append(
                ChainBreak(
                    chain=previous.chain,
                    before=previous.label,
                    after=current.label,
                    distance=distance,
                )
            )
    return breaks


def reconcile(structure: Structure, model: int = 1) -> StructureReport:
    """Compare SEQRES against ATOM records and report what is missing.

    This is the function the rest of the toolkit relies on to decide whether
    MODELLER needs to run at all.
    """
    report = StructureReport(
        n_models=structure.n_models,
        resolution=structure.resolution,
        method=structure.method,
    )

    polymer = structure.polymer_residues(model)
    report.n_waters = len(structure.waters(model))
    report.het_counts = dict(
        Counter(r.resname for r in structure.het_residues(model))
    )
    report.zero_occupancy_atoms = sum(
        1 for a in structure.atoms if a.model == model and not a.observed
    )

    altloc_labels: list[str] = []
    for residue in structure.residues(model):
        altlocs = {a.altloc.strip() for a in residue.atoms if a.altloc.strip()}
        if len(altlocs) > 1:
            altloc_labels.append(residue.label)
    report.altloc_residues = altloc_labels

    by_chain: dict[str, list[Residue]] = defaultdict(list)
    for residue in polymer:
        by_chain[residue.chain].append(residue)

    # Chains that appear only in SEQRES are entirely unobserved; they still
    # deserve a report entry so the user learns the chain exists.
    all_chains = list(by_chain.keys())
    for chain in structure.seqres:
        if chain not in by_chain:
            all_chains.append(chain)

    for chain in all_chains:
        residues = by_chain.get(chain, [])
        seqres = structure.seqres.get(chain, "")
        observed = "".join(r.one_letter for r in residues)

        chain_report = ChainReport(
            chain=chain,
            seqres_length=len(seqres),
            observed_length=len(residues),
            seqres_missing=not seqres,
        )

        # Side-chain completeness is independent of SEQRES.
        for residue in residues:
            if residue.resname == "UNK":
                chain_report.unknown_residues.append(residue.label)
                continue
            if residue.is_backbone_only:
                chain_report.backbone_only.append(residue.label)
                continue
            missing = residue.missing_atoms()
            if missing:
                chain_report.incomplete_residues.append((residue.label, missing))

        chain_report.chain_breaks = _detect_chain_breaks(residues)

        if seqres:
            mapping = _align_seqres_to_observed(seqres, observed)
            if mapping is None:
                chain_report.seqres_missing = True
                log.warning(
                    "chain %s: could not align SEQRES to the observed "
                    "sequence; falling back to geometric chain-break "
                    "detection only",
                    chain,
                )
            else:
                aligned = sum(1 for m in mapping if m is not None)
                chain_report.alignment_identity = (
                    aligned / len(seqres) if seqres else None
                )
                chain_report.gaps = _gaps_from_mapping(
                    chain, seqres, mapping, residues
                )

        report.chains[chain] = chain_report

    return report


def _gaps_from_mapping(
    chain: str,
    seqres: str,
    mapping: list[Optional[int]],
    residues: list[Residue],
) -> list[Gap]:
    """Turn a SEQRES->observed mapping into Gap records."""
    gaps: list[Gap] = []
    index = 0
    n = len(mapping)

    while index < n:
        if mapping[index] is not None:
            index += 1
            continue
        start = index
        while index < n and mapping[index] is None:
            index += 1
        end = index - 1

        # Nearest observed residue on each side, for anchor reporting.
        before = None
        for probe in range(start - 1, -1, -1):
            if mapping[probe] is not None:
                residue = residues[mapping[probe]]
                before = (residue.resseq, residue.icode)
                break
        after = None
        for probe in range(end + 1, n):
            if mapping[probe] is not None:
                residue = residues[mapping[probe]]
                after = (residue.resseq, residue.icode)
                break

        gaps.append(
            Gap(
                chain=chain,
                start_index=start,
                end_index=end,
                sequence=seqres[start : end + 1],
                before=before,
                after=after,
            )
        )

    return gaps


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------


def write_pdb(
    atoms: Iterable[Atom],
    path: Path,
    *,
    header_lines: Optional[list[str]] = None,
    renumber_serials: bool = True,
) -> Path:
    """Write atoms as a PDB file, preserving columns exactly.

    TER records are emitted at chain boundaries: tools downstream (MODELLER,
    prepare_receptor4, PLIP) use them to decide where a polymer ends, and
    omitting them makes separate chains look like one impossibly-bonded
    chain.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    atoms = list(atoms)
    out: list[str] = []
    if header_lines:
        out.extend(line.rstrip() for line in header_lines)

    serial = 0
    previous: Optional[Atom] = None

    for atom in atoms:
        if (
            previous is not None
            and (atom.chain != previous.chain or atom.is_hetatm != previous.is_hetatm)
            and not previous.is_hetatm
        ):
            serial += 1
            out.append(
                f"TER   {serial:5d}      "
                f"{previous.resname:>3s} {previous.chain:1s}"
                f"{previous.resseq:4d}{previous.icode:1s}"
            )

        serial = serial + 1 if renumber_serials else atom.serial
        record = "HETATM" if atom.is_hetatm else "ATOM  "

        # Atom names are column-sensitive: one- to three-character names of
        # elements with a one-letter symbol start at column 14, four-character
        # names start at 13. Getting this wrong makes other tools
        # misinterpret the element.
        name = atom.name.strip()
        if len(name) >= 4:
            name_field = name[:4]
        elif len(atom.element.strip()) == 1 or not atom.element.strip():
            name_field = f" {name:<3s}"
        else:
            name_field = f"{name:<4s}"

        out.append(
            f"{record}{serial:5d} {name_field}{atom.altloc:1s}"
            f"{atom.resname:>3s} {atom.chain:1s}{atom.resseq:4d}"
            f"{atom.icode:1s}   "
            f"{atom.x:8.3f}{atom.y:8.3f}{atom.z:8.3f}"
            f"{atom.occupancy:6.2f}{atom.bfactor:6.2f}          "
            f"{atom.element:>2s}"
        )
        previous = atom

    if previous is not None and not previous.is_hetatm:
        serial += 1
        out.append(
            f"TER   {serial:5d}      "
            f"{previous.resname:>3s} {previous.chain:1s}"
            f"{previous.resseq:4d}{previous.icode:1s}"
        )

    out.append("END")
    path.write_text("\n".join(out) + "\n")
    log.debug("wrote %d atoms to %s", len(atoms), path)
    return path
