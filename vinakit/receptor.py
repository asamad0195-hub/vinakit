"""
Receptor preparation: cleaning, protonation, and PDBQT conversion.

The pipeline is: select model/chains/altlocs -> strip solvent and unwanted
heteroatoms -> (optionally) repair gaps with MODELLER -> add hydrogens at a
target pH -> write PDBQT.

Every backend choice is recorded in a `PreparationRecord` and reported, as
the specification requires. That matters more than it sounds: protonation
backends disagree, and a reader of the results needs to know whether
histidine tautomers were actually optimised or merely assigned by a
rule-based tool.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional, Sequence

from . import defaults, deps
from .logging_setup import get_logger, log_decision
from .pdbio import (
    AA3_TO_1,
    BACKBONE_ATOMS,
    HETATM_CHAIN_RESIDUES,
    RESIDUE_HEAVY_ATOMS,
    Atom,
    Residue,
    Structure,
    write_pdb,
)
from .prompts import warn_hard

log = get_logger("receptor")


class PreparationError(RuntimeError):
    """Receptor preparation could not be completed."""


@dataclass
class PreparationRecord:
    """Provenance for a prepared receptor.

    Written into the run report so that the exact path taken is recoverable
    months later.
    """

    source: str = ""
    model_used: int = 1
    chains_kept: list[str] = field(default_factory=list)
    altloc_policy: str = "occupancy"
    n_altloc_resolved: int = 0
    waters_removed: int = 0
    het_removed: dict[str, int] = field(default_factory=dict)
    het_kept: dict[str, int] = field(default_factory=dict)
    zero_occupancy_removed: int = 0
    #: Expression-tag and cloning-linker residues dropped, "A:-16 GLY".
    tag_residues_removed: list[str] = field(default_factory=list)
    #: Every heteroatom removed, with where it stood: (resname, chain,
    #: resseq, x, y, z). Kept so a docked pose can be checked against
    #: the holes their removal left.
    removed_het_sites: list[tuple[str, str, int, float, float, float]] = field(
        default_factory=list
    )
    #: Co-crystal ligand coordinate files written beside the receptor.
    #: The ligands are not part of the receptor; these are kept as
    #: evidence of where the site is and what binds there.
    cocrystal_ligands: list[str] = field(default_factory=list)
    gap_repair: str = "not attempted"
    modeller_dope: Optional[float] = None
    protonation_backend: str = ""
    protonation_detail: str = ""
    ph: float = defaults.DEFAULT_PH
    n_hydrogens_added: int = 0
    pdbqt_backend: str = ""
    pdbqt_atoms: int = 0
    total_charge: Optional[float] = None
    warnings: list[str] = field(default_factory=list)
    #: Paths of every intermediate, for debugging a bad receptor.
    intermediates: dict[str, str] = field(default_factory=dict)

    def summary_lines(self) -> list[str]:
        lines = [
            f"source              : {self.source}",
            f"model used          : {self.model_used}",
            f"chains kept         : {', '.join(self.chains_kept) or '(none)'}",
            f"altloc policy       : {self.altloc_policy}"
            + (
                f" ({self.n_altloc_resolved} residue(s) resolved)"
                if self.n_altloc_resolved
                else ""
            ),
            f"waters removed      : {self.waters_removed}",
        ]
        if self.zero_occupancy_removed:
            lines.append(
                f"zero-occupancy atoms: {self.zero_occupancy_removed} removed"
            )
        if self.tag_residues_removed:
            shown = ", ".join(self.tag_residues_removed[:8])
            if len(self.tag_residues_removed) > 8:
                shown += f" and {len(self.tag_residues_removed) - 8} more"
            lines.append(
                f"tags/linkers removed: {len(self.tag_residues_removed)} "
                f"residue(s): {shown}"
            )
        if self.het_kept:
            lines.append(
                "heteroatoms kept    : "
                + ", ".join(f"{k} x{v}" for k, v in sorted(self.het_kept.items()))
            )
        if self.het_removed:
            lines.append(
                "heteroatoms removed : "
                + ", ".join(
                    f"{k} x{v}" for k, v in sorted(self.het_removed.items())
                )
            )
        lines.append(f"gap repair          : {self.gap_repair}")
        if self.modeller_dope is not None:
            lines.append(f"  MODELLER DOPE     : {self.modeller_dope:.2f}")
        lines.append(
            f"protonation         : {self.protonation_backend} at pH {self.ph}"
        )
        if self.protonation_detail:
            lines.append(f"  detail            : {self.protonation_detail}")
        if self.n_hydrogens_added:
            lines.append(f"  hydrogens added   : {self.n_hydrogens_added}")
        lines.append(f"PDBQT writer        : {self.pdbqt_backend}")
        lines.append(f"  atoms             : {self.pdbqt_atoms}")
        if self.total_charge is not None:
            lines.append(f"  total charge      : {self.total_charge:+.3f}")
        for warning in self.warnings:
            lines.append(f"WARNING             : {warning}")
        return lines


# ---------------------------------------------------------------------------
# Selection and cleaning
# ---------------------------------------------------------------------------


def resolve_altlocs(
    atoms: list[Atom],
    policy: str = "occupancy",
) -> tuple[list[Atom], int]:
    """Collapse alternate conformations to one per residue.

    Vina has no concept of alternate conformations: duplicated atoms would
    be treated as real, overlapping atoms and would corrupt the scoring
    grid. One conformation must be chosen.

    Policies:
      ``occupancy`` -- per residue, keep the altloc with the highest summed
      occupancy. This is the defensible default: it keeps the conformation
      the crystallographer judged dominant, residue by residue.
      ``A`` / ``B`` -- keep that altloc label throughout, falling back to
      whatever exists for residues that lack it.
      ``all`` -- keep everything. Almost always wrong; available because
      some downstream tools expect to do their own filtering.
    """
    if policy == "all":
        return list(atoms), 0

    # Group by residue, then by altloc label.
    by_residue: dict[tuple[str, int, str, str], dict[str, list[Atom]]] = {}
    order: list[tuple[str, int, str, str]] = []
    for atom in atoms:
        key = (atom.chain, atom.resseq, atom.icode, atom.resname)
        if key not in by_residue:
            by_residue[key] = {}
            order.append(key)
        by_residue[key].setdefault(atom.altloc.strip(), []).append(atom)

    kept: list[Atom] = []
    n_resolved = 0

    for key in order:
        groups = by_residue[key]
        labelled = {label: group for label, group in groups.items() if label}
        blank = groups.get("", [])

        if not labelled:
            kept.extend(blank)
            continue

        n_resolved += 1

        if policy in {"A", "B"} and policy in labelled:
            chosen_label = policy
        else:
            # Highest summed occupancy wins; ties break on the alphabetically
            # first label, which is the conventional primary conformation.
            chosen_label = max(
                sorted(labelled),
                key=lambda label: sum(a.occupancy for a in labelled[label]),
            )

        # Blank-altloc atoms are shared backbone and belong to every
        # conformation, so they are always kept.
        chosen = blank + labelled[chosen_label]
        chosen.sort(key=lambda a: a.serial)
        # The altloc field is cleared so downstream tools see an ordinary
        # single-conformation residue.
        for atom in chosen:
            atom.altloc = " "
        kept.extend(chosen)

    kept.sort(key=lambda a: a.serial)
    return kept, n_resolved


def truncate_incomplete_side_chains(
    atoms: list[Atom],
    *,
    record: Optional[PreparationRecord] = None,
    protect: Optional[set[str]] = None,
) -> tuple[list[Atom], list[str]]:
    """Truncate residues with missing side-chain atoms to ALA or GLY.

    Why truncate rather than rebuild
    --------------------------------

    A residue missing side-chain heavy atoms is not a usable receptor
    residue: Meeko has no template for a partial arginine, and Open Babel
    will cheerfully cap the dangling CZ with hydrogens to produce chemistry
    that does not exist.

    Rebuilding the side chain with MODELLER sounds better and is worse. Its
    ``automodel`` re-optimises the entire structure rather than the
    requested residues: measured here on 1M17, it displaced the observed
    backbone by 4.95 A RMSD (individual atoms up to 20.7 A). Grafting the
    rebuilt side chains back onto the untouched template then leaves broken
    peptide bonds, because the two coordinate frames differ by a
    deformation that is only half rigid-body -- a global superposition
    removes just 4.95 A -> 2.64 A of it. And a rebuilt Lys or Arg side chain
    pointing into the pocket fabricates a charged interaction partner that
    would then appear in the interaction fingerprints as a real contact.

    Truncation is the honest option: the backbone and the atoms that *were*
    observed are kept, nothing is invented, the chemistry is valid, and
    every truncation is recorded per residue so it can be reported. What is
    lost -- a side chain that was never observed in the first place -- is
    stated rather than filled in.

    `protect` holds residue labels that must not be touched, so a caller can
    refuse instead for pocket-lining residues.

    Returns (atoms, truncated_labels).
    """
    record = record or PreparationRecord()
    protect = protect or set()

    # Group atoms by residue.
    grouped: dict[tuple[str, int, str], list[Atom]] = {}
    order: list[tuple[str, int, str]] = []
    for atom in atoms:
        key = (atom.chain, atom.resseq, atom.icode)
        if key not in grouped:
            grouped[key] = []
            order.append(key)
        grouped[key].append(atom)

    kept: list[Atom] = []
    truncated: list[str] = []

    for key in order:
        residue_atoms = grouped[key]
        resname = residue_atoms[0].resname.upper()
        expected = RESIDUE_HEAVY_ATOMS.get(resname)

        if expected is None or resname in {"GLY", "ALA"}:
            kept.extend(residue_atoms)
            continue

        present = {
            a.name.strip().upper()
            for a in residue_atoms
            if not a.is_hydrogen
        }
        missing = set(expected) - present - {"OXT"}

        if not missing:
            kept.extend(residue_atoms)
            continue

        label = f"{key[0]}:{key[1]}{key[2].strip()}"
        if label in protect:
            kept.extend(residue_atoms)
            continue

        # Backbone must be intact to truncate at all.
        if not BACKBONE_ATOMS.issubset(present):
            kept.extend(residue_atoms)
            record.warnings.append(
                f"{label} {resname} is missing backbone atoms "
                f"({', '.join(sorted(BACKBONE_ATOMS - present))}); it was "
                "left as-is and may be rejected downstream"
            )
            continue

        # ALA if CB survived, otherwise GLY.
        target = "ALA" if "CB" in present else "GLY"
        allowed = RESIDUE_HEAVY_ATOMS[target]

        for atom in residue_atoms:
            if atom.is_hydrogen:
                continue
            if atom.name.strip().upper() in allowed:
                atom.resname = target
                kept.append(atom)

        truncated.append(f"{label} {resname}->{target}")

    if truncated:
        log_decision(
            log,
            f"truncated {len(truncated)} incomplete side chain(s)",
            "these residues were missing side-chain heavy atoms, which no "
            "PDBQT writer can type. The observed atoms and backbone are "
            "kept; the unobserved side chain is not invented. Affected: "
            + ", ".join(truncated[:10])
            + (" ..." if len(truncated) > 10 else ""),
        )
        record.warnings.append(
            f"{len(truncated)} residue(s) truncated to ALA/GLY because their "
            "side chains were incompletely observed: "
            + ", ".join(truncated)
        )

    return kept, truncated


def normalise_modified_residues(
    atoms: list[Atom],
    *,
    record: Optional[PreparationRecord] = None,
) -> list[Atom]:
    """Convert modified residues to their parent standard residue.

    This exists for a hard constraint: AutoDock has no atom type for
    selenium, so a selenomethionine reaching Meeko is either rejected or
    mistyped. Converting MSE to MET moves SE to SD, a coordinate error of
    roughly 0.1-0.2 A, which is irrelevant to docking.

    Residues whose modification carries a formal charge -- phosphoserine,
    phosphothreonine, phosphotyrosine -- are **not** converted silently.
    Reverting SEP to SER would quietly remove a charge of -2 from the
    pocket, changing the chemistry being modelled, so those are left in
    place and reported as a hard warning instead.
    """
    record = record or PreparationRecord()
    converted: dict[str, int] = {}
    charge_bearing: dict[str, int] = {}

    for atom in atoms:
        resname = atom.resname.upper()

        if resname in defaults.CHARGE_BEARING_MODIFICATIONS:
            charge_bearing[resname] = charge_bearing.get(resname, 0) + 1
            continue

        parent = defaults.MODIFIED_RESIDUE_PARENT.get(resname)
        if parent is None:
            continue

        # MSE's selenium becomes methionine's sulfur.
        if resname == "MSE" and atom.name.strip().upper() == "SE":
            atom.name = "SD"
            atom.element = "S"
        atom.resname = parent
        # These arrive as HETATM but are genuine chain members; marking them
        # ATOM keeps downstream tools from treating them as ligands.
        atom.is_hetatm = False
        converted[resname] = converted.get(resname, 0) + 1

    for resname, count in converted.items():
        parent = defaults.MODIFIED_RESIDUE_PARENT[resname]
        log_decision(
            log,
            f"converted {resname} -> {parent} ({count} atom(s))",
            "AutoDock has no atom type for this residue's modification; the "
            "parent residue is chemically equivalent for docking purposes"
            if resname != "MSE"
            else "AutoDock has no selenium atom type. SE becomes SD, a "
            "~0.1-0.2 A coordinate change that does not affect docking.",
        )

    if charge_bearing:
        listed = ", ".join(
            f"{name} x{count}" for name, count in sorted(charge_bearing.items())
        )
        warn_hard(
            f"This structure contains phosphorylated residues ({listed}).\n"
            "They were NOT converted to their unphosphorylated parents, "
            "because doing so would silently remove a formal charge of -2 "
            "per residue from the receptor.\n"
            "However, Meeko has no chemical template for them, so receptor "
            "preparation will probably fail. Your options:\n"
            "  * strip them, accepting the loss of the phosphate, by listing "
            "them for removal\n"
            "  * supply a Meeko chemical template for the residue\n"
            "  * use a structure without the modification\n"
            "Do not simply ignore this: a phosphate in or near the binding "
            "site is usually central to the biology."
        )
        record.warnings.append(
            f"phosphorylated residues present ({listed}); Meeko has no "
            "template for them"
        )

    return atoms


def observed_residues(
    atoms: "Iterable[Atom]", *, model: int = 1
) -> set[tuple[str, int, str]]:
    """Polymer residues this structure actually has coordinates for.

    A SEQADV record describes the construct, not the crystal: a tag can
    be declared and still be entirely unobserved, which is the usual
    outcome for a flexible terminus. Those residues are not in the
    receptor to begin with, so they are neither removed nor a problem,
    and reporting them as either would be noise.
    """
    return {
        (a.chain, a.resseq, (a.icode or "").strip())
        for a in atoms
        if a.model == model and a.resname.upper() in AA3_TO_1
    }


def terminal_tag_residues(
    atoms: "list[Atom]",
    declared: "Iterable[tuple[str, int, str]]",
    *,
    model: int = 1,
) -> set[tuple[str, int, str]]:
    """Which declared tag residues can be removed without cutting a chain.

    Standard practice when preparing a crystal structure for docking is
    to strip the purification tag and cloning linker: they are an
    artifact of the construct, they are absent from the protein the
    result is meant to describe, and being flexible and surface-exposed
    they offer a groove that scores well and means nothing. A docked
    pose resting on a His-tag is a well known false positive.

    Only a run of declared residues reaching a chain terminus is
    returned. A tag is terminal by construction, so this costs nothing
    real, and it is the difference between removing a tag and cutting a
    backbone in half: an annotated residue in the middle of a chain is
    an engineered insertion, and deleting it would leave two fragments
    with a false chain break between them, which is a worse artifact
    than the one being removed.
    """
    declared_set = {(c, int(n), (i or "").strip()) for c, n, i in declared}
    if not declared_set:
        return set()

    # Residues per chain, in deposited order.
    order: dict[str, list[tuple[int, str]]] = {}
    for atom in atoms:
        if atom.model != model:
            continue
        if atom.resname.upper() not in AA3_TO_1:
            continue
        key = (atom.resseq, (atom.icode or "").strip())
        chain = order.setdefault(atom.chain, [])
        if not chain or chain[-1] != key:
            if key not in chain:
                chain.append(key)

    removable: set[tuple[str, int, str]] = set()
    for chain, residues in order.items():
        if not residues:
            continue
        # Walk in from each end for as long as the residues are declared.
        for sequence in (residues, list(reversed(residues))):
            for resseq, icode in sequence:
                if (chain, resseq, icode) in declared_set:
                    removable.add((chain, resseq, icode))
                else:
                    break
    return removable


def clean_structure(
    structure: Structure,
    *,
    model: int = 1,
    chains: Optional[list[str]] = None,
    keep_het: Optional[Iterable[str]] = None,
    keep_waters: bool = False,
    altloc: str = "occupancy",
    drop_zero_occupancy: bool = True,
    drop_residues: Optional[Iterable[tuple[str, int, str]]] = None,
    record: Optional[PreparationRecord] = None,
) -> list[Atom]:
    """Produce the atom list for a docking-ready receptor.

    Hydrogens present in the input are removed: they will be re-added at the
    requested pH, and a mixture of deposited and newly-placed hydrogens is
    worse than either alone.
    """
    record = record or PreparationRecord()
    keep_het_set = {name.strip().upper() for name in (keep_het or [])}
    drop_set = {
        (c, int(n), (i or "").strip()) for c, n, i in (drop_residues or ())
    }
    dropped_tags: dict[tuple[str, int, str], str] = {}

    chain_filter = set(chains) if chains else None
    kept: list[Atom] = []
    waters_removed = 0
    het_removed: dict[str, int] = {}
    het_kept: dict[str, int] = {}
    zero_occ_removed = 0

    for atom in structure.atoms:
        if atom.model != model:
            continue
        if chain_filter is not None and atom.chain not in chain_filter:
            continue

        resname = atom.resname.upper()

        if resname in {"HOH", "DOD", "WAT"}:
            if keep_waters:
                kept.append(atom)
            else:
                waters_removed += 1
            continue

        # Hydrogens are stripped unconditionally and re-added later.
        if atom.is_hydrogen:
            continue

        if drop_zero_occupancy and not atom.observed:
            zero_occ_removed += 1
            continue

        is_polymer = resname in AA3_TO_1
        if is_polymer:
            key = (atom.chain, atom.resseq, (atom.icode or "").strip())
            if key in drop_set:
                dropped_tags[key] = resname
                continue
            kept.append(atom)
            continue

        # Non-polymer heteroatom.
        if resname in keep_het_set:
            kept.append(atom)
            het_kept[resname] = het_kept.get(resname, 0) + 1
        else:
            het_removed[resname] = het_removed.get(resname, 0) + 1
            record.removed_het_sites.append(
                (resname, atom.chain, atom.resseq, atom.x, atom.y, atom.z)
            )

    if dropped_tags:
        record.tag_residues_removed = [
            f"{chain}:{resseq}{icode} {name}"
            for (chain, resseq, icode), name in sorted(dropped_tags.items())
        ]

    kept = normalise_modified_residues(kept, record=record)
    kept, n_resolved = resolve_altlocs(kept, altloc)
    kept, _truncated = truncate_incomplete_side_chains(kept, record=record)

    # Count residues, not atoms, for the het tallies: "GOL x3" should mean
    # three glycerols, not three atoms.
    def _residue_counts(names: dict[str, int], atoms: list[Atom],
                        predicate) -> dict[str, int]:
        seen: dict[str, set[tuple[str, int, str]]] = {}
        for atom in structure.atoms:
            if atom.model != model:
                continue
            if chain_filter is not None and atom.chain not in chain_filter:
                continue
            name = atom.resname.upper()
            if name not in names or not predicate(name):
                continue
            seen.setdefault(name, set()).add((atom.chain, atom.resseq, atom.icode))
        return {name: len(keys) for name, keys in seen.items()}

    record.model_used = model
    record.altloc_policy = altloc
    record.n_altloc_resolved = n_resolved
    record.waters_removed = waters_removed
    record.zero_occupancy_removed = zero_occ_removed
    record.het_removed = _residue_counts(
        het_removed, kept, lambda n: n not in keep_het_set
    )
    record.het_kept = _residue_counts(het_kept, kept, lambda n: n in keep_het_set)
    record.chains_kept = sorted({a.chain for a in kept if a.resname in AA3_TO_1})

    if zero_occ_removed:
        log_decision(
            log,
            f"dropped {zero_occ_removed} zero-occupancy atom(s)",
            "these atoms appear in the file but were not experimentally "
            "observed; keeping them would create contacts with side chains "
            "that are not really there",
        )

    unknown_kept = {
        name for name in keep_het_set if name not in record.het_kept
    }
    if unknown_kept:
        record.warnings.append(
            f"--keep-het named {', '.join(sorted(unknown_kept))}, which is "
            "not present in this structure"
        )

    return kept


# ---------------------------------------------------------------------------
# Protonation
# ---------------------------------------------------------------------------

#: What each backend can and cannot do, used for honest reporting.
_PROTONATION_CAPABILITIES = {
    "pdbfixer": (
        "rebuilds missing heavy atoms, places hydrogens for the requested pH, "
        "and selects histidine tautomers from local hydrogen-bonding"
    ),
    "reduce": (
        "places hydrogens and optimises histidine tautomers plus "
        "asparagine/glutamine amide flips, but does not rebuild missing "
        "heavy atoms"
    ),
    "meeko": (
        "hydrogens are added by Meeko from its own residue templates during "
        "PDBQT conversion, in the standard states for roughly neutral pH "
        "(Asp/Glu deprotonated, Lys/Arg protonated, His neutral). It does "
        "NOT select histidine tautomers from the local environment and is "
        "NOT pH-aware, but atom names and counts are correct by construction"
    ),
    "obabel": (
        "assigns protonation states from per-group rules at the requested pH; "
        "it does NOT optimise histidine tautomers, does NOT consider local "
        "hydrogen-bonding, and does NOT rebuild missing heavy atoms"
    ),
}


def choose_protonation_backend(preference: str = "auto") -> str:
    """Pick a protonation backend, honouring an explicit preference.

    The ordering is by fidelity, not convenience: PDBFixer, then reduce,
    then Open Babel.
    """
    if preference != "auto":
        if not deps.have(preference if preference != "obabel" else "openbabel"):
            dep_key = preference if preference != "obabel" else "openbabel"
            deps.require(
                dep_key,
                reason=f"use the requested protonation backend {preference!r}",
            )
        return preference

    # Meeko's own templates rank above Open Babel deliberately.
    #
    # Measured on 1M17 with this toolchain: handing Meeko an Open
    # Babel-protonated receptor made template matching fail for 18
    # residues, whereas the same structure as heavy atoms only failed for
    # 6 -- and those 6 were exactly the residues with genuinely missing
    # side-chain atoms. The extra 12 failures were caused purely by Open
    # Babel's hydrogen naming and counts not matching Meeko's templates.
    #
    # Since neither tool selects histidine tautomers on evidence, Meeko's
    # standard-state protonation is no worse chemically and is far more
    # reliable mechanically.
    for candidate, dep_key in (
        ("pdbfixer", "pdbfixer"),
        ("reduce", "reduce"),
        ("meeko", "meeko"),
        ("obabel", "openbabel"),
        ("obabel", "obabel_binary"),
    ):
        if deps.have(dep_key):
            return candidate

    raise PreparationError(
        "No protonation backend is available. Install one of:\n"
        "  PDBFixer (best): conda install -c conda-forge pdbfixer\n"
        "  reduce         : brew install brewsci/bio/reduce\n"
        "  Meeko          : python -m pip install meeko\n"
        "  Open Babel     : brew install open-babel"
    )


def add_hydrogens(
    pdb_in: Path,
    pdb_out: Path,
    *,
    ph: float = defaults.DEFAULT_PH,
    backend: str = "auto",
    record: Optional[PreparationRecord] = None,
) -> tuple[Path, str]:
    """Add hydrogens at `ph`, returning (path, backend_used)."""
    record = record or PreparationRecord()
    chosen = choose_protonation_backend(backend)
    record.ph = ph

    log_decision(
        log,
        f"protonation backend = {chosen}",
        _PROTONATION_CAPABILITIES[chosen],
    )

    if chosen == "pdbfixer":
        path = _protonate_pdbfixer(pdb_in, pdb_out, ph=ph, record=record)
    elif chosen == "reduce":
        path = _protonate_reduce(pdb_in, pdb_out, ph=ph, record=record)
    elif chosen == "meeko":
        # Deferred: Meeko adds hydrogens from its templates while writing
        # the PDBQT. The heavy-atom file still goes through the reordering
        # pass, because Meeko's template matcher is sensitive to atom order
        # within a residue and MODELLER's output violates the convention.
        path, n_repaired = reorder_atoms_by_residue(pdb_in, Path(pdb_out))
        if n_repaired:
            record.warnings.append(
                f"{n_repaired} residue(s) had non-contiguous atoms; the file "
                "was reordered before conversion"
            )
        record.protonation_backend = chosen
        record.protonation_detail = _PROTONATION_CAPABILITIES[chosen]
        if abs(ph - 7.4) > 1.0:
            record.warnings.append(
                f"pH {ph} was requested but Meeko's template protonation is "
                "not pH-aware; standard states for roughly neutral pH were "
                "used. Install PDBFixer for genuine pH-dependent protonation."
            )
        log.info(
            "receptor hydrogens will be added by Meeko from its residue "
            "templates during PDBQT conversion"
        )
        return path, chosen
    else:
        path = _protonate_obabel(pdb_in, pdb_out, ph=ph, record=record)

    # Ensure each residue's atoms are contiguous before anything downstream
    # reads the file. Meeko rejects interleaved residues, and tools that
    # make a single pass over the file would mis-group their atoms.
    path, n_repaired = reorder_atoms_by_residue(
        path, Path(pdb_out).with_name(Path(pdb_out).stem + "_ordered.pdb")
    )
    if n_repaired:
        record.warnings.append(
            f"{chosen} wrote {n_repaired} residue(s) with non-contiguous "
            "atoms; the file was reordered before conversion"
        )

    record.protonation_backend = chosen
    record.protonation_detail = _PROTONATION_CAPABILITIES[chosen]

    if chosen == "obabel":
        warn_hard(
            f"Hydrogens were placed by Open Babel at pH {ph}.\n"
            "Open Babel applies per-functional-group rules without looking at "
            "the local environment. In particular:\n"
            "  * Histidine tautomers (HID/HIE/HIP) are NOT optimised. His is "
            "the most common hydrogen-bond donor/acceptor in binding sites, "
            "and the wrong tautomer flips a donor into an acceptor.\n"
            "  * Asn/Gln amide flips are NOT corrected.\n"
            "  * Residues coordinating a metal are NOT special-cased; a "
            "metal-bound His or Cys is usually deprotonated, and Open Babel "
            "will protonate it anyway.\n"
            "  * Missing heavy atoms are NOT rebuilt.\n"
            "For a careful single-target study, install PDBFixer (conda) or "
            "reduce (brew) and re-run. For ranking a large library this is "
            "usually tolerable, but any hydrogen-bond interaction reported at "
            "a histidine should be treated as provisional."
        )
        record.warnings.append(
            "protonated with Open Babel: histidine tautomers and amide flips "
            "were not optimised"
        )

    return path, chosen


def _count_hydrogens(path: Path) -> int:
    count = 0
    for line in path.read_text().splitlines():
        if line[:6] in ("ATOM  ", "HETATM"):
            element = line[76:78].strip().upper() if len(line) >= 78 else ""
            name = line[12:16].strip().lstrip("0123456789")
            if element == "H" or (not element and name[:1].upper() == "H"):
                count += 1
    return count


def _protonate_pdbfixer(
    pdb_in: Path,
    pdb_out: Path,
    *,
    ph: float,
    record: PreparationRecord,
) -> Path:
    """PDBFixer path: rebuild missing atoms, then protonate."""
    deps.require("pdbfixer", reason="add hydrogens with PDBFixer")
    from pdbfixer import PDBFixer  # noqa: PLC0415
    from openmm.app import PDBFile  # noqa: PLC0415

    fixer = PDBFixer(filename=str(pdb_in))
    # Residues missing from the sequence are *not* added here: gap repair is
    # MODELLER's job and has already happened or been deliberately declined.
    # Asking PDBFixer to add them too would produce a second, conflicting
    # model of the same loops.
    fixer.findMissingResidues()
    fixer.missingResidues = {}
    fixer.findNonstandardResidues()
    fixer.replaceNonstandardResidues()
    fixer.findMissingAtoms()
    n_missing = sum(len(v) for v in fixer.missingAtoms.values())
    fixer.addMissingAtoms()
    fixer.addMissingHydrogens(ph)

    pdb_out = Path(pdb_out)
    pdb_out.parent.mkdir(parents=True, exist_ok=True)
    with pdb_out.open("w") as handle:
        PDBFile.writeFile(fixer.topology, fixer.positions, handle, keepIds=True)

    if n_missing:
        log.info("PDBFixer rebuilt %d missing heavy atom(s)", n_missing)
    record.n_hydrogens_added = _count_hydrogens(pdb_out)
    return pdb_out


def _protonate_reduce(
    pdb_in: Path,
    pdb_out: Path,
    *,
    ph: float,
    record: PreparationRecord,
) -> Path:
    """reduce path: optimises His tautomers and Asn/Gln flips.

    `reduce` has no pH option -- it assumes roughly physiological conditions.
    That is recorded rather than glossed over.
    """
    deps.require("reduce", reason="add hydrogens with reduce")
    pdb_out = Path(pdb_out)
    pdb_out.parent.mkdir(parents=True, exist_ok=True)

    if abs(ph - 7.0) > 1.0:
        record.warnings.append(
            f"reduce does not accept a pH setting; hydrogens were placed for "
            f"approximately neutral pH, not the requested pH {ph}"
        )

    # -build adds hydrogens and optimises orientations; -quiet suppresses the
    # running commentary but keeps errors on stderr.
    command = ["reduce", "-build", "-quiet", str(pdb_in)]
    proc = subprocess.run(command, capture_output=True, text=True, check=False)
    if proc.returncode != 0 or not proc.stdout.strip():
        raise PreparationError(
            "reduce failed to protonate the receptor.\n"
            f"  command: {' '.join(command)}\n"
            f"  stderr : {proc.stderr.strip()[:500]}"
        )
    pdb_out.write_text(proc.stdout)
    record.n_hydrogens_added = _count_hydrogens(pdb_out)
    return pdb_out


def _protonate_obabel(
    pdb_in: Path,
    pdb_out: Path,
    *,
    ph: float,
    record: PreparationRecord,
) -> Path:
    """Open Babel path: rule-based, pH-aware, no environment awareness."""
    pdb_out = Path(pdb_out)
    pdb_out.parent.mkdir(parents=True, exist_ok=True)

    if deps.have("openbabel"):
        from openbabel import openbabel as ob  # noqa: PLC0415

        conversion = ob.OBConversion()
        conversion.SetInAndOutFormats("pdb", "pdb")
        mol = ob.OBMol()
        if not conversion.ReadFile(mol, str(pdb_in)):
            raise PreparationError(f"Open Babel could not read {pdb_in}")
        # CorrectForPH must precede AddHydrogens: it sets the formal charges
        # that determine how many hydrogens each group receives.
        mol.CorrectForPH(ph)
        mol.AddHydrogens(False, True, ph)
        if not conversion.WriteFile(mol, str(pdb_out)):
            raise PreparationError(f"Open Babel could not write {pdb_out}")
    else:
        deps.require("obabel_binary", reason="add hydrogens with Open Babel")
        command = [
            "obabel",
            str(pdb_in),
            "-O",
            str(pdb_out),
            "-h",
            "-p",
            f"{ph}",
        ]
        proc = subprocess.run(command, capture_output=True, text=True, check=False)
        if proc.returncode != 0 or not pdb_out.exists():
            raise PreparationError(
                "obabel failed to protonate the receptor.\n"
                f"  command: {' '.join(command)}\n"
                f"  stderr : {proc.stderr.strip()[:500]}"
            )

    record.n_hydrogens_added = _count_hydrogens(pdb_out)
    restore_residue_identity(pdb_out, pdb_in, record=record)
    return pdb_out


def restore_residue_identity(
    pdb_out: Path,
    reference_pdb: Path,
    *,
    record: Optional[PreparationRecord] = None,
) -> int:
    """Put the reference's chain IDs and residue numbers back, in place.

    Open Babel does not preserve residue identity. On 1M17 it renumbers
    chain A's residues 672-995 as 1-239 and splits them across chains A, B
    and C at each chain break, so the protonated copy no longer refers to
    the same residues as the crystal structure it came from.

    Nothing errors. The receptor is geometrically fine and docks normally.
    What breaks is every *label* downstream: an interaction at the catalytic
    Lys721 is reported as Lys50, the residue x ligand matrix cannot be
    compared with the literature or with a second run, and ``--site-residues``
    silently selects the wrong pocket. This is the failure mode the toolkit
    exists to catch -- a plausible table for the wrong calculation -- so the
    mapping is restored rather than documented as a caveat.

    Heavy-atom coordinates are untouched by protonation, so they are the key:
    each output residue is matched to the reference residue that most of its
    heavy atoms came from, and the whole residue -- added hydrogens included
    -- is relabelled with that identity. Matching by majority vote rather
    than per atom means a single unmatched atom cannot split one residue
    across two identities.

    Returns the number of residues relabelled.
    """
    pdb_out = Path(pdb_out)
    reference_pdb = Path(reference_pdb)

    def coordinate_key(line: str) -> tuple[int, int, int]:
        # Rounded to 1e-3 A, the precision a PDB column carries. Open Babel
        # round-trips heavy-atom coordinates exactly, so this is a lookup and
        # not a tolerance search.
        return (
            int(round(float(line[30:38]) * 1000)),
            int(round(float(line[38:46]) * 1000)),
            int(round(float(line[46:54]) * 1000)),
        )

    #: coordinate -> (chain, resseq, icode, resname)
    reference: dict[tuple[int, int, int], tuple[str, str, str, str]] = {}
    for line in reference_pdb.read_text().splitlines():
        if line[:6] not in ("ATOM  ", "HETATM"):
            continue
        try:
            reference[coordinate_key(line)] = (
                line[21:22],
                line[22:26],
                line[26:27],
                line[17:20],
            )
        except (ValueError, IndexError):
            continue

    if not reference:
        return 0

    lines = pdb_out.read_text().splitlines()

    # Pass 1: vote, per output residue, on which reference residue it is.
    votes: dict[tuple[str, str, str], Counter] = defaultdict(Counter)
    for line in lines:
        if line[:6] not in ("ATOM  ", "HETATM"):
            continue
        try:
            identity = reference.get(coordinate_key(line))
        except (ValueError, IndexError):
            continue
        if identity is not None:
            votes[(line[21:22], line[22:26], line[26:27])][identity] += 1

    mapping: dict[tuple[str, str, str], tuple[str, str, str, str]] = {}
    for key, counter in votes.items():
        winner, _count = counter.most_common(1)[0]
        mapping[key] = winner

    if not mapping:
        if record is not None:
            record.warnings.append(
                "Could not restore residue numbering after Open Babel "
                "protonation: no heavy atom coordinates matched the input. "
                "Residue labels in any interaction output refer to Open "
                "Babel's own numbering, NOT the crystal structure's."
            )
        return 0

    # Pass 2: rewrite identity columns, leaving everything else alone.
    changed_residues: set[tuple[str, str, str]] = set()
    rewritten: list[str] = []
    for line in lines:
        if line[:6] not in ("ATOM  ", "HETATM"):
            rewritten.append(line)
            continue
        key = (line[21:22], line[22:26], line[26:27])
        identity = mapping.get(key)
        if identity is None:
            rewritten.append(line)
            continue
        chain, resseq, icode, resname = identity
        if key != (chain, resseq, icode):
            changed_residues.add(key)
        # Columns 18-20 resName, 22 chainID, 23-26 resSeq, 27 iCode.
        padded = line.ljust(80)
        rewritten.append(
            padded[:17] + resname.rjust(3) + padded[20:21] + chain
            + resseq.rjust(4) + icode + padded[27:]
        )

    pdb_out.write_text("\n".join(rewritten) + "\n")

    if changed_residues and record is not None:
        record.warnings.append(
            f"restored crystal chain IDs and residue numbers for "
            f"{len(changed_residues)} residue(s) that Open Babel renumbered"
        )
    if changed_residues:
        log.info(
            "restored crystal chain/residue numbering for %d residue(s) "
            "(Open Babel renumbers residues from 1 and reassigns chain IDs "
            "at chain breaks, which would mislabel every reported contact)",
            len(changed_residues),
        )

    return len(changed_residues)


# ---------------------------------------------------------------------------
# PDBQT conversion
# ---------------------------------------------------------------------------


#: Conventional leading order for backbone atoms within a residue.
_BACKBONE_ORDER = {"N": 0, "CA": 1, "C": 2, "O": 3}


def _order_atoms_in_residue(lines: Sequence[str]) -> list[str]:
    """Sort one residue's ATOM lines into conventional PDB order.

    Backbone N, CA, C, O lead, then side-chain heavy atoms in their existing
    relative order, then OXT, then hydrogens. A stable sort is used so that
    atoms sharing a rank keep the order the input gave them.
    """

    def rank(line: str) -> int:
        name = line[12:16].strip().upper()
        element = line[76:78].strip().upper() if len(line) >= 78 else ""
        is_hydrogen = element == "H" or (
            not element and name.lstrip("0123456789")[:1] == "H"
        )
        if is_hydrogen:
            return 4
        if name == "OXT":
            return 3
        if name in _BACKBONE_ORDER:
            return 0
        return 2

    def key(indexed: tuple[int, str]) -> tuple[int, int, int]:
        index, line = indexed
        name = line[12:16].strip().upper()
        group = rank(line)
        within = _BACKBONE_ORDER.get(name, 0) if group == 0 else 0
        return (group, within, index)

    return [line for _index, line in sorted(enumerate(lines), key=key)]


def reorder_atoms_by_residue(pdb_in: Path, pdb_out: Path) -> tuple[Path, int]:
    """Make every residue's atoms contiguous in the file.

    Open Babel writes newly added hydrogens as a block at the *end* of the
    file rather than interleaving them into their residues. The result is a
    PDB where heavy atoms run 672->995 and then hydrogens restart at 672, so
    each residue appears in two separate places.

    Meeko rejects this outright ("interrupted residues in PDB") and it is
    strictly invalid anyway: the PDB specification expects a residue's atoms
    to be consecutive, and anything doing a single pass over the file will
    mis-group them.

    Atoms **within** each residue are also put into the conventional PDB
    order -- backbone N, CA, C, O first, then the side chain, then OXT, then
    hydrogens. MODELLER needs this: it writes side-chain atoms before the
    backbone carbonyl, so a serine comes out as ``N CA CB OG C O`` rather
    than ``N CA C O CB OG``. Meeko's template matcher compares bond graphs
    built partly from atom order and rejects the residue
    (``bond_miss={0} bond_excess={6}``), which on 1M17 made all 18 of its
    serines fail while reporting no missing or excess atoms at all.

    Residues are emitted in order of first appearance, which preserves the
    chain order from the original structure. Returns
    (path, n_residues_repaired).
    """
    pdb_in = Path(pdb_in)
    pdb_out = Path(pdb_out)
    pdb_out.parent.mkdir(parents=True, exist_ok=True)

    header: list[str] = []
    groups: dict[tuple[str, str, str], list[str]] = {}
    order: list[tuple[str, str, str]] = []
    #: Residues seen again after another residue intervened.
    interrupted: set[tuple[str, str, str]] = set()
    previous_key: Optional[tuple[str, str, str]] = None

    for line in pdb_in.read_text().splitlines():
        record = line[:6]
        if record not in ("ATOM  ", "HETATM"):
            # TER/END are regenerated; other records are kept as header.
            if record not in ("TER   ", "END   ") and not line.startswith(
                ("TER", "END", "MASTER", "CONECT")
            ):
                header.append(line)
            continue

        key = (line[21:22], line[22:26], line[26:27])
        if key not in groups:
            groups[key] = []
            order.append(key)
        elif previous_key is not None and previous_key != key:
            # This residue was already written, something else came in
            # between, and now it is back: the file is interleaved.
            interrupted.add(key)
        groups[key].append(line)
        previous_key = key

    out: list[str] = list(header)
    serial = 0
    previous_chain: Optional[str] = None
    previous_line: Optional[str] = None

    for key in order:
        chain = key[0]
        if previous_chain is not None and chain != previous_chain and previous_line:
            serial += 1
            out.append(
                f"TER   {serial:5d}      {previous_line[17:20]} "
                f"{previous_line[21:22]}{previous_line[22:27]}"
            )
        for line in _order_atoms_in_residue(groups[key]):
            serial += 1
            out.append(f"{line[:6]}{serial:5d}{line[11:]}")
            previous_line = line
        previous_chain = chain

    if previous_line:
        serial += 1
        out.append(
            f"TER   {serial:5d}      {previous_line[17:20]} "
            f"{previous_line[21:22]}{previous_line[22:27]}"
        )
    out.append("END")

    pdb_out.write_text("\n".join(out) + "\n")

    if interrupted:
        log.info(
            "reordered %d residue(s) whose atoms were split across the file "
            "(Open Babel appends added hydrogens as a trailing block rather "
            "than interleaving them)",
            len(interrupted),
        )

    return pdb_out, len(interrupted)


def choose_pdbqt_backend(preference: str = "auto") -> str:
    """Pick a receptor PDBQT writer."""
    if preference != "auto":
        return preference

    if deps.have("meeko"):
        return "meeko"
    if shutil.which("prepare_receptor4.py"):
        return "prepare_receptor4"
    if deps.have("openbabel") or deps.have("obabel_binary"):
        return "obabel"

    raise PreparationError(
        "No PDBQT writer is available. Install one of:\n"
        "  Meeko (recommended): python -m pip install meeko\n"
        "  AutoDockTools      : provides prepare_receptor4.py\n"
        "  Open Babel         : brew install open-babel"
    )


def to_pdbqt(
    pdb_in: Path,
    pdbqt_out: Path,
    *,
    backend: str = "auto",
    record: Optional[PreparationRecord] = None,
    box_center: Optional[tuple[float, float, float]] = None,
    box_size: Optional[tuple[float, float, float]] = None,
) -> tuple[Path, str]:
    """Convert a protonated receptor PDB to PDBQT.

    `box_center` and `box_size` are used to decide what to do about
    residues Meeko has no chemical template for -- see `_pdbqt_meeko`.
    """
    record = record or PreparationRecord()
    chosen = choose_pdbqt_backend(backend)
    pdbqt_out = Path(pdbqt_out)
    pdbqt_out.parent.mkdir(parents=True, exist_ok=True)

    log_decision(
        log,
        f"receptor PDBQT writer = {chosen}",
        {
            "meeko": "Meeko is the reference implementation and assigns "
            "AutoDock atom types consistently with the ligand side",
            "prepare_receptor4": "AutoDockTools' classic script",
            "obabel": "Open Babel fallback; atom typing is less faithful to "
            "AutoDock conventions than Meeko's",
        }[chosen],
    )

    if chosen == "meeko":
        path = _pdbqt_meeko(
            pdb_in,
            pdbqt_out,
            box_center=box_center,
            box_size=box_size,
            record=record,
        )
    elif chosen == "prepare_receptor4":
        path = _pdbqt_prepare_receptor4(pdb_in, pdbqt_out)
    else:
        path = _pdbqt_obabel(pdb_in, pdbqt_out)

    n_atoms, charge = _pdbqt_stats(path)
    record.pdbqt_backend = chosen
    record.pdbqt_atoms = n_atoms
    record.total_charge = charge

    if chosen == "obabel":
        record.warnings.append(
            "receptor PDBQT written by Open Babel; atom typing may differ "
            "from AutoDock conventions. Meeko is preferred."
        )

    return path, chosen


_BAD_RES_RE = re.compile(r"Template matching failed for:\s*\[([^\]]*)\]")


def _relax_terminal_carboxylates(
    pdb_text: str, *, target: float = 1.33
) -> "tuple[str, list[str]]":
    """Lengthen C-terminal C-OXT bonds that defeat bond perception.

    A carboxylate has two equivalent C-O bonds near 1.25 A. RDKit
    perceives bonds by distance and has no formal charge to work with
    here, so it reads both as double bonds and the carbonyl carbon comes
    out with a valence of five -- the molecule is rejected and Meeko
    cannot type the residue. Whether a run hits this is luck: the same
    protein protonated with both chains present got an OXT at 1.66 A and
    passed, and with one chain got 1.22 A and failed.

    Moving OXT out to 1.33 A, the C-O single-bond length of a neutral
    carboxylic acid, makes perception unambiguous. It shifts one
    terminal oxygen by about a tenth of an angstrom, changes no atom
    type that docking depends on, and is applied only after perception
    has already failed -- never to a structure that parsed.

    Returns the rewritten text and a label per residue changed.
    """
    lines = pdb_text.splitlines()
    # Index the carbonyl carbon of each residue, so OXT can be measured
    # against the atom it is bonded to.
    carbons: dict[tuple[str, str, str], tuple[float, float, float]] = {}
    for line in lines:
        if not line.startswith(("ATOM", "HETATM")):
            continue
        if line[12:16].strip().upper() != "C":
            continue
        key = (line[21], line[22:26], line[26])
        try:
            carbons[key] = (
                float(line[30:38]), float(line[38:46]), float(line[46:54])
            )
        except ValueError:
            continue

    changed: list[str] = []
    out: list[str] = []
    for line in lines:
        if (
            line.startswith(("ATOM", "HETATM"))
            and line[12:16].strip().upper() == "OXT"
        ):
            key = (line[21], line[22:26], line[26])
            carbon = carbons.get(key)
            if carbon is not None:
                try:
                    x = float(line[30:38])
                    y = float(line[38:46])
                    z = float(line[46:54])
                except ValueError:
                    out.append(line)
                    continue
                cx, cy, cz = carbon
                distance = ((x - cx) ** 2 + (y - cy) ** 2 + (z - cz) ** 2) ** 0.5
                if 0.5 < distance < 1.28:
                    scale = target / distance
                    nx = cx + (x - cx) * scale
                    ny = cy + (y - cy) * scale
                    nz = cz + (z - cz) * scale
                    line = (
                        line[:30] + f"{nx:8.3f}{ny:8.3f}{nz:8.3f}" + line[54:]
                    )
                    changed.append(
                        f"{line[21]}:{line[22:26].strip()} "
                        f"{line[17:20].strip()} ({distance:.2f}->{target:.2f} A)"
                    )
        out.append(line)

    return "\n".join(out) + ("\n" if pdb_text.endswith("\n") else ""), changed


def _pdbqt_meeko(
    pdb_in: Path,
    pdbqt_out: Path,
    *,
    box_center: Optional[tuple[float, float, float]] = None,
    box_size: Optional[tuple[float, float, float]] = None,
    record: Optional[PreparationRecord] = None,
) -> Path:
    """Meeko's polymer path for receptors.

    Meeko needs a complete chemical template for every residue and refuses
    to proceed otherwise. In practice the residues it cannot match are the
    ones with missing side-chain heavy atoms -- a truncated lysine is not a
    lysine as far as the template library is concerned.

    Whether that is tolerable depends entirely on **where** those residues
    are:

    * Outside the search box, they contribute nothing to the score, so
      dropping them is harmless and Meeko's own
      ``delete_bad_res_from_box_radius`` does exactly that.
    * Inside or bordering the box, dropping them silently removes part of
      the pocket wall. Ligands then occupy the space where the side chain
      should be and the resulting scores look perfectly reasonable. That is
      refused rather than worked around.
    """
    deps.require("meeko", reason="write the receptor PDBQT")
    record = record or PreparationRecord()

    from meeko import PDBQTWriterLegacy, Polymer, ResidueChemTemplates

    templates = ResidueChemTemplates.create_from_defaults()
    pdb_text = Path(pdb_in).read_text()
    reasons: list[str] = []

    def _attempt(**kwargs) -> Optional[Path]:
        try:
            polymer = Polymer.from_pdb_string(
                pdb_text, templates, blunt_ends=None, **kwargs
            )
            # Meeko writes a receptor PDBQT through the legacy writer's
            # polymer entry point; Polymer itself has no to_pdbqt method.
            written = PDBQTWriterLegacy.write_string_from_polymer(polymer)
            text = written[0] if isinstance(written, tuple) else written
            if not text:
                raise PreparationError(
                    "Meeko's polymer writer returned an empty PDBQT"
                )
            Path(pdbqt_out).write_text(text)
            return Path(pdbqt_out)
        except Exception as exc:
            detail = str(exc).replace("\n", " ")
            reasons.append(
                f"Meeko Polymer API: {type(exc).__name__}: {detail[:400]}"
            )
            log.debug("Meeko Polymer attempt failed: %s", detail[:300])
            return None

    # First attempt: strict. Most structures pass.
    path = _attempt()
    if path is not None:
        return path

    # A carboxylate that defeats bond perception is a geometry problem,
    # not a template problem, so it is tried before the template route.
    if "unable to build rdkit mol" in (reasons[-1] if reasons else ""):
        relaxed, changed = _relax_terminal_carboxylates(pdb_text)
        if changed:
            kept_text = pdb_text
            pdb_text = relaxed
            path = _attempt()
            if path is not None:
                log_decision(
                    log,
                    f"lengthened {len(changed)} C-terminal C-OXT bond(s) "
                    "so the carboxylate could be typed",
                    "a carboxylate's two C-O bonds are both near 1.25 A, "
                    "which RDKit reads as two double bonds, leaving the "
                    "carbonyl carbon five-valent and the residue "
                    "untypable. The oxygen was moved out to the "
                    "single-bond length of a neutral carboxylic acid. "
                    "Affected: " + ", ".join(changed[:6])
                    + (" ..." if len(changed) > 6 else ""),
                )
                record.warnings.append(
                    f"{len(changed)} C-terminal carboxylate(s) adjusted by "
                    "~0.1 A so Meeko could assign atom types: "
                    + ", ".join(changed)
                )
                return path
            pdb_text = kept_text

    # Identify the residues Meeko could not match.
    bad_residues: list[str] = []
    match = _BAD_RES_RE.search(reasons[-1])
    if match:
        bad_residues = [
            item.strip().strip("'\"")
            for item in match.group(1).split(",")
            if item.strip()
        ]

    if not bad_residues:
        raise PreparationError(
            "Meeko could not write the receptor PDBQT.\n"
            + "\n".join(f"  - {reason}" for reason in reasons)
            + "\n\nThe failure was not a template-matching problem, so "
            "automatic recovery was not attempted."
        )

    # Decide which of them matter, by distance to the box.
    in_box = _residues_near_box(pdb_in, bad_residues, box_center, box_size)

    if in_box:
        raise PreparationError(
            f"Meeko has no chemical template for "
            f"{len(bad_residues)} residue(s), and "
            f"{len(in_box)} of them lie in or next to the binding site: "
            f"{', '.join(sorted(in_box))}.\n\n"
            "These are almost always residues with missing side-chain heavy "
            "atoms. Dropping them would remove part of the pocket wall, and "
            "docked ligands would then occupy space the side chain should "
            "fill -- producing scores that look entirely reasonable and are "
            "wrong.\n\n"
            "  Fix the cause, in order of preference:\n"
            "    1. Repair the side chains. MODELLER can complete them; "
            "check the gap-repair section of the log to see why it did not.\n"
            "    2. Install PDBFixer (conda install -c conda-forge pdbfixer), "
            "which rebuilds missing heavy atoms as part of protonation.\n"
            "    3. Choose a different structure of this target with a "
            "complete binding site.\n"
            "    4. Only if you accept the consequence: --pdbqt-backend "
            "obabel, which will type them crudely but will not drop them.\n\n"
            f"  Residues outside the site ({len(bad_residues) - len(in_box)}) "
            "would have been dropped harmlessly."
        )

    # All problem residues are away from the site: let Meeko drop them.
    log_decision(
        log,
        f"dropping {len(bad_residues)} residue(s) Meeko cannot parameterise",
        f"none of them lies within {defaults.CAP_TERMINI_RADIUS:.0f} A of "
        "the grid box, so they cannot affect any score: "
        + ", ".join(sorted(bad_residues)[:12])
        + (" ..." if len(bad_residues) > 12 else ""),
    )
    record.warnings.append(
        f"{len(bad_residues)} residue(s) with incomplete side chains were "
        "dropped from the receptor; all lie outside the binding site"
    )

    path = _attempt(residues_to_delete=bad_residues)
    if path is not None:
        return path

    path = _attempt(allow_bad_res=True)
    if path is not None:
        record.warnings.append(
            "Meeko was run with allow_bad_res; unparameterised residues were "
            "skipped"
        )
        return path

    script = shutil.which("mk_prepare_receptor.py")
    if script:
        command = [
            script,
            "--read_pdb",
            str(pdb_in),
            "-o",
            str(Path(pdbqt_out).with_suffix("")),
            "-p",
        ]
        proc = subprocess.run(command, capture_output=True, text=True, check=False)
        if proc.returncode == 0 and Path(pdbqt_out).exists():
            return Path(pdbqt_out)
        reasons.append(
            f"mk_prepare_receptor.py: {proc.stderr.strip()[:400]}"
        )
    else:
        reasons.append("mk_prepare_receptor.py is not on PATH")

    raise PreparationError(
        "Meeko could not write the receptor PDBQT.\n"
        + "\n".join(f"  - {reason}" for reason in reasons)
        + "\n\nMeeko's receptor preparation needs a complete chemical "
        "template for every residue, and rejects anything it does not "
        "recognise -- modified residues, cofactors, and residues whose "
        "atoms are not contiguous in the file.\n"
        "  Options:\n"
        "    * --keep-het '' to strip all heteroatoms, if a retained "
        "cofactor is the problem\n"
        "    * --pdbqt-backend obabel as a fallback (lower-fidelity atom "
        "typing; see the warning it prints)\n"
        "    * supply a Meeko chemical template for the unrecognised residue"
    )


def _residues_near_box(
    pdb_in: Path,
    residue_labels: Sequence[str],
    box_center: Optional[tuple[float, float, float]],
    box_size: Optional[tuple[float, float, float]],
    *,
    margin: float = defaults.CAP_TERMINI_RADIUS,
) -> set[str]:
    """Which of `residue_labels` lie within `margin` of the box.

    With no box information every residue is treated as relevant, which is
    the conservative choice: it means the caller refuses rather than
    silently dropping a pocket residue.
    """
    wanted = {label.strip() for label in residue_labels}
    if box_center is None or box_size is None:
        return wanted

    near: set[str] = set()
    for line in Path(pdb_in).read_text().splitlines():
        if line[:6] not in ("ATOM  ", "HETATM"):
            continue
        chain = line[21:22].strip()
        resseq = line[22:26].strip()
        icode = line[26:27].strip()
        # Meeko labels residues "A:707"; insertion codes append directly.
        label = f"{chain}:{resseq}{icode}"
        if label not in wanted or label in near:
            continue
        try:
            x = float(line[30:38])
            y = float(line[38:46])
            z = float(line[46:54])
        except ValueError:
            continue
        if all(
            abs(coord - centre) <= edge / 2 + margin
            for coord, centre, edge in zip((x, y, z), box_center, box_size)
        ):
            near.add(label)

    return near


def _pdbqt_prepare_receptor4(pdb_in: Path, pdbqt_out: Path) -> Path:
    script = shutil.which("prepare_receptor4.py")
    if not script:
        raise PreparationError("prepare_receptor4.py is not on PATH")
    command = [
        script,
        "-r",
        str(pdb_in),
        "-o",
        str(pdbqt_out),
        # -A none: hydrogens were added already, at a known pH.
        "-A",
        "none",
    ]
    proc = subprocess.run(command, capture_output=True, text=True, check=False)
    if proc.returncode != 0 or not Path(pdbqt_out).exists():
        raise PreparationError(
            "prepare_receptor4.py failed.\n"
            f"  command: {' '.join(command)}\n"
            f"  stderr : {proc.stderr.strip()[:500]}"
        )
    return Path(pdbqt_out)


def _pdbqt_obabel(pdb_in: Path, pdbqt_out: Path) -> Path:
    deps.require_one(
        ["openbabel", "obabel_binary"], reason="write the receptor PDBQT"
    )
    command = [
        "obabel",
        str(pdb_in),
        "-O",
        str(pdbqt_out),
        "-xr",  # rigid receptor: no torsion tree
    ]
    proc = subprocess.run(command, capture_output=True, text=True, check=False)
    if proc.returncode != 0 or not Path(pdbqt_out).exists():
        raise PreparationError(
            "obabel failed to write the receptor PDBQT.\n"
            f"  command: {' '.join(command)}\n"
            f"  stderr : {proc.stderr.strip()[:500]}"
        )
    return Path(pdbqt_out)


def _pdbqt_stats(path: Path) -> tuple[int, Optional[float]]:
    """Atom count and summed partial charge from a PDBQT file.

    The total charge is a cheap integrity check: a receptor whose charge is
    far from an integer usually means atom typing went wrong.
    """
    n_atoms = 0
    charge = 0.0
    saw_charge = False
    for line in Path(path).read_text().splitlines():
        if line[:6] in ("ATOM  ", "HETATM"):
            n_atoms += 1
            try:
                charge += float(line[70:76])
                saw_charge = True
            except (IndexError, ValueError):
                pass
    return n_atoms, (charge if saw_charge else None)
