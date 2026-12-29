"""
Pipeline orchestration: wiring the stages together.

Each stage is a thin coordinator over the modules that do the real work.
The ordering matters in one non-obvious way: the **binding site is
determined before the receptor is cleaned**, because site detection needs
the co-crystal ligand and the SITE records that cleaning removes, and
because gap repair needs to know which gaps are near the site in order to
decide whether repairing them is worth the loss of coordinate identity with
the deposited structure.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional, Sequence

from . import (
    defaults,
    deps,
    gridbox,
    interactions,
    ligprep,
    receptor,
    report,
    validate,
    variants,
)
from .config import Config
from .docking import DockingResult, dock_many, dock_one, split_poses
from .gridbox import GridBox
from .logging_setup import get_logger, log_decision
from .pdbio import Structure, load_structure, reconcile, write_pdb
from .prompts import Choice, choose, confirm, warn_hard

log = get_logger("pipeline")


@dataclass
class ReceptorResult:
    """Everything produced by receptor preparation."""

    structure: Structure
    pdbqt_path: Path
    protonated_pdb: Path
    cleaned_pdb: Path
    record: receptor.PreparationRecord
    reconciliation: object = None
    #: The native co-crystal ligand, extracted for the redocking control.
    native_ligand_pdb: Optional[Path] = None
    native_ligand_resname: str = ""


@dataclass
class Outcome:
    """Result of a full run."""

    ok: bool = True
    summary: str = ""
    rows: list = field(default_factory=list)
    validation: Optional[validate.ValidationReport] = None


# ---------------------------------------------------------------------------
# Stage 1: load and choose a model/chain
# ---------------------------------------------------------------------------


def _load(config: Config) -> Structure:
    source = config.receptor or config.pdb_id
    if source is None:
        raise ValueError(
            "no receptor given. Pass a PDB file or a four-character PDB ID."
        )
    cache = Path(config.outdir) / ".cache"
    return load_structure(str(source), cache_dir=cache)


def _choose_model(structure: Structure, config: Config) -> int:
    """Pick a MODEL when the file holds several."""
    if structure.n_models <= 1:
        return 1

    if not config.interactive:
        log_decision(
            log,
            "using model 1",
            f"the file contains {structure.n_models} models; model 1 was "
            "taken because the run is non-interactive. This is a "
            "methodological choice that belongs in your methods section.",
        )
        return 1

    return choose(
        f"This file contains {structure.n_models} models. Which should be "
        "used as the receptor?",
        [
            Choice(
                value=index,
                label=f"model {index}",
                recommended=(index == 1),
            )
            for index in range(1, structure.n_models + 1)
        ],
        why="Multi-model files are usually NMR ensembles. Model 1 is "
        "conventional but arbitrary: side chains in an NMR model are weakly "
        "restrained, which makes any single member a questionable docking "
        "receptor. Consider docking against several and reporting the "
        "spread.",
    )


def _most_complete_chains(
    structure: Structure,
    reconciliation,
    chains: "list[str]",
) -> "tuple[list[str], list[str]]":
    """Keep the best-resolved copy of each distinct sequence.

    Crystals routinely hold several copies of the same protein, and they
    are rarely equally well resolved: one copy may be missing a loop the
    others have. Docking against all of them wastes the search and lets
    a pose settle in a worse copy, so the most complete copy is kept.

    Copies are grouped by SEQRES sequence rather than simply taking the
    single most complete chain in the file, because a structure with two
    *different* chains is a complex, not a set of copies. Reducing a
    kinase-cyclin pair to whichever chain happens to be better resolved
    would delete half the protein and move the site. One representative
    of each distinct sequence is kept, so a homodimer collapses to one
    chain and a genuine complex survives intact.

    Returns (kept, dropped).
    """
    by_sequence: dict[str, list[str]] = {}
    for chain in chains:
        sequence = (structure.seqres.get(chain) or "").strip().upper()
        # No SEQRES means no way to tell a copy from a different protein.
        # Keyed by chain id, such a chain forms its own group and is kept.
        key = sequence if sequence else f"\x00{chain}"
        by_sequence.setdefault(key, []).append(chain)

    def missing(chain: str) -> int:
        return reconciliation.chains[chain].n_missing_residues

    def observed(chain: str) -> int:
        return reconciliation.chains[chain].observed_length

    kept: list[str] = []
    dropped: list[str] = []
    for group in by_sequence.values():
        if len(group) == 1:
            kept.append(group[0])
            continue
        # A chain the reconciliation could not assess has no missing
        # count to compare. Treating "unknown" as zero would let it beat
        # a chain known to be complete, and deleting a chain nothing is
        # known about is the dangerous error, so the whole group stays.
        if any(c not in reconciliation.chains for c in group):
            kept.extend(group)
            continue
        # Fewest missing residues; then the longest observed chain; then
        # the first by name, so the choice is reproducible.
        best = sorted(group, key=lambda c: (missing(c), -observed(c), c))[0]
        kept.append(best)
        dropped.extend(c for c in group if c != best)

    return sorted(kept), sorted(dropped)


def _resolve_exhaustiveness(
    config: Config, box: GridBox, *, announce: bool = True
) -> int:
    """How hard to search, given the box.

    Vina's default of 8 is tuned for a tight redocking box. Held fixed
    while the box grows, it samples the volume progressively more thinly,
    and that does not announce itself: there is no error, only scores
    that move between seeds and a ranking that is not reproducible. A
    blind-docking box can be twenty times the volume of a pocket.

    Zero means scale to the volume, which is the default. A value the
    user set is used as given -- but if it is below what the box wants,
    the run says so, because the cost is silent otherwise.
    """
    recommended = box.recommended_exhaustiveness
    if config.exhaustiveness > 0:
        if announce and config.exhaustiveness < recommended:
            log.warning(
                "exhaustiveness %d was asked for, but this box (%.0f A^3) "
                "wants %d. Scores from an under-sampled search move "
                "between seeds, so they are not comparable between "
                "ligands. Leave exhaustiveness unset to scale it to the "
                "box.",
                config.exhaustiveness, box.volume, recommended,
            )
        return config.exhaustiveness

    if not announce:
        return recommended

    log_decision(
        log,
        f"exhaustiveness = {recommended}",
        f"scaled to the search volume ({box.volume:.0f} A^3). Vina's "
        "default of 8 is tuned for a tight redocking box; held fixed "
        "while the box grows it samples the volume progressively more "
        "thinly, which shows up as scores that move between seeds rather "
        "than as an error. Pass --exhaustiveness to set it.",
    )
    return recommended


def _choose_chains(
    structure: Structure, config: Config, model: int, reconciliation=None
) -> Optional[list[str]]:
    """Pick chains to keep."""
    if config.chains:
        return list(config.chains)

    chains = structure.chains(model)
    if len(chains) <= 1:
        return None

    if not config.interactive:
        if config.chain_selection == "all" or reconciliation is None:
            log.warning(
                "the structure has %d chains (%s) and all were kept. If "
                "the binding site lies at a chain interface this is "
                "correct; if the chains are independent copies, docking "
                "against all of them wastes effort and can let a pose "
                "settle in the wrong copy.",
                len(chains),
                ", ".join(chains),
            )
            return None

        kept, dropped = _most_complete_chains(structure, reconciliation, chains)
        if not dropped:
            return None

        detail = ", ".join(
            f"{c} ({reconciliation.chains[c].n_missing_residues} missing)"
            if c in reconciliation.chains else c
            for c in kept
        )
        log_decision(
            log,
            f"keeping chain(s) {', '.join(kept)} and dropping "
            f"{', '.join(dropped)}",
            f"the dropped chain(s) are copies of a kept one and are no "
            f"better resolved. Kept: {detail}. Docking against every copy "
            "wastes the search and lets a pose settle in a worse-resolved "
            "copy of the same site. Use --chains to choose, or "
            "--keep-all-chains to retain them all -- which is the right "
            "choice if the site lies at an interface between copies.",
        )
        return kept

    sizes = {
        chain: sum(1 for r in structure.polymer_residues(model) if r.chain == chain)
        for chain in chains
    }

    picked = choose(
        f"This structure has {len(chains)} protein chains. Which should be "
        "kept?",
        [
            Choice(
                value=None,
                label="keep all chains",
                detail="Correct when the binding site is at a chain "
                "interface, or when you are unsure.",
                recommended=True,
            )
        ]
        + [
            Choice(
                value=[chain],
                label=f"chain {chain} only",
                detail=f"{sizes[chain]} residues",
            )
            for chain in chains
        ],
        why="Many crystal structures contain several copies of the same "
        "protein. Keeping only one is faster and avoids a pose settling in "
        "the wrong copy. But if the pocket is formed by two chains, removing "
        "one leaves a half-open hole that does not exist in solution.",
    )
    return picked


# ---------------------------------------------------------------------------
# Stage 2: site detection
# ---------------------------------------------------------------------------


def determine_site(config: Config) -> tuple[Structure, GridBox]:
    """Load the structure and work out where to dock."""
    structure = _load(config)
    model = _choose_model(structure, config)

    reconciliation = reconcile(structure, model)
    log.info("structure summary:")
    for line in reconciliation.summary_lines():
        log.info("  %s", line)

    box = gridbox.determine_box(
        structure,
        model=model,
        site_residues=config.site_residues,
        site_ligand=config.site_ligand,
        center=config.box_center,
        size=config.box_size,
        buffer_het=config.buffer_het,
        padding=config.box_padding,
        box_min=config.box_min,
        box_max=config.box_max,
        isotropic=config.isotropic_box,
        blind=config.blind,
        interactive=config.interactive,
    )

    log.info("grid box:")
    for line in box.summary_lines():
        log.info("  %s", line)

    return structure, box


# ---------------------------------------------------------------------------
# Stage 3: receptor preparation
# ---------------------------------------------------------------------------


def _poses_in_removed_het_sites(
    poses: "Sequence[tuple[str, int, Path]]",
    removed: "Sequence[tuple[str, str, int, float, float, float]]",
    *,
    radius: float = 2.5,
) -> "list[tuple[str, int, str, str, int, float]]":
    """Poses that settled into the space a removed heteroatom filled.

    Stripping every heteroatom is the usual convention, but it is not
    free: removing a catalytic zinc leaves a hole the size of the ion,
    and a ligand that drops into it is rewarded for occupying volume the
    real protein does not offer. The score looks like a pocket because,
    to the scoring function, it is one.

    That cannot be prevented without keeping the heteroatom, so the run
    reports it instead. Returns one entry per overlap: (ligand, pose,
    resname, chain, resseq, distance).

    The radius is deliberately tight. At 2.5 A a ligand atom is sitting
    where the heteroatom's own atom was, not merely near it -- the
    second would flag every pose in a site that happened to hold a
    buffer molecule, which would make the warning worthless.
    """
    if not removed:
        return []

    found: list[tuple[str, int, str, str, int, float]] = []
    for ligand_name, pose_number, pose_path in poses:
        try:
            coords = _pose_coordinates(Path(pose_path))
        except OSError:
            continue
        if not coords:
            continue
        for resname, chain, resseq, hx, hy, hz in removed:
            closest = min(
                ((x - hx) ** 2 + (y - hy) ** 2 + (z - hz) ** 2) ** 0.5
                for x, y, z in coords
            )
            if closest <= radius:
                found.append(
                    (ligand_name, pose_number, resname, chain, resseq, closest)
                )
    return found


def _pose_coordinates(path: Path) -> "list[tuple[float, float, float]]":
    """Heavy-atom coordinates from a pose PDBQT."""
    coords: list[tuple[float, float, float]] = []
    for line in path.read_text(errors="replace").splitlines():
        if not line.startswith(("ATOM", "HETATM")):
            continue
        element = line[76:78].strip().upper()
        if element in {"H", "HD"}:
            continue
        try:
            coords.append(
                (float(line[30:38]), float(line[38:46]), float(line[46:54]))
            )
        except ValueError:
            continue
    return coords


def _metals_near_box(
    structure: Structure, box: GridBox, model: int
) -> list[str]:
    """Catalytic metals within reach of the site.

    Stripping these is one of the easiest ways to produce clean-looking
    nonsense: removing a catalytic zinc or magnesium leaves a hole that
    ligands then occupy, with scores that look entirely reasonable.
    """
    found: list[str] = []
    for residue in structure.het_residues(model):
        if residue.resname.upper() not in defaults.CATALYTIC_METALS:
            continue
        for atom in residue.atoms:
            inside = all(
                abs(coord - centre) <= edge / 2 + defaults.METAL_SITE_RADIUS
                for coord, centre, edge in zip(
                    (atom.x, atom.y, atom.z), box.center, box.size
                )
            )
            if inside:
                found.append(residue.resname.upper())
                break
    return sorted(set(found))


def _declared_tag_residues(
    variant_results: "Sequence[object]",
) -> list[tuple[str, int, str]]:
    """Tag and linker residues the sequence check already identified.

    The variant check aligns each chain against its UniProt entry and
    separates real differences from declared tags, cloning artifacts and
    linkers. Those are exactly the residues receptor preparation should
    drop, so this reads them back rather than guessing from residue
    names -- a run of histidines is not necessarily a tag, and a tag is
    not necessarily histidines.
    """
    found: list[tuple[str, int, str]] = []
    for result in variant_results or ():
        for adv in getattr(result, "construct_additions", ()) or ():
            chain = getattr(adv, "chain", "")
            resseq = getattr(adv, "resseq", None)
            if not chain or resseq is None:
                continue
            found.append((chain, int(resseq), (getattr(adv, "icode", "") or "").strip()))
    return found


def prepare_receptor(
    config: Config,
    *,
    structure: Optional[Structure] = None,
    box: Optional[GridBox] = None,
    tag_residues: Optional[Iterable[tuple[str, int, str]]] = None,
) -> ReceptorResult:
    """Clean, repair, protonate and convert the receptor."""
    outdir = Path(config.outdir)
    workdir = outdir / "receptor"
    workdir.mkdir(parents=True, exist_ok=True)

    if structure is None or box is None:
        structure, box = determine_site(config)

    model = 1
    reconciliation = reconcile(structure, model)
    record = receptor.PreparationRecord(
        source=str(config.receptor or config.pdb_id or "(unknown)"),
        ph=config.ph,
    )

    # Every heteroatom leaves the receptor: waters, buffer components,
    # cofactors and metals alike. That is the general convention in
    # docking, and it is what --keep-het exists to override for a case
    # where a cofactor is part of the site being studied.
    #
    # It is not a free choice. Removing a catalytic metal leaves a hole
    # the size of the ion, and a ligand that settles into it scores as
    # though it had found a pocket. Rather than quietly keep the metal,
    # the run says what it removed, and checks afterwards whether any
    # pose ended up in the space a removed heteroatom used to fill --
    # see _poses_in_removed_het_sites.
    keep_het = [name.upper() for name in (config.keep_het or [])]
    metals = _metals_near_box(structure, box, model)
    if config.keep_metals:
        for metal in metals:
            if metal not in keep_het:
                keep_het.append(metal)
                log_decision(
                    log,
                    f"retaining {metal} in the receptor",
                    f"{metal} is a catalytic metal within "
                    f"{defaults.METAL_SITE_RADIUS:.0f} A of the grid box, "
                    "and keep_metals is on.",
                )
    elif metals:
        kept_anyway = [m for m in metals if m in keep_het]
        stripped = [m for m in metals if m not in keep_het]
        if stripped:
            log_decision(
                log,
                f"removing {', '.join(stripped)} with the other heteroatoms",
                "all heteroatoms are stripped before docking, which is the "
                "usual convention. Any pose that settles into the space a "
                "removed metal occupied is reported as such, because that "
                "score reflects a hole in the model rather than a pocket. "
                "Use --keep-het to retain one.",
            )
        if kept_anyway:
            log.info(
                "retaining %s: named explicitly with --keep-het",
                ", ".join(kept_anyway),
            )

    if metals:
        warn_hard(
            f"This site contains {', '.join(metals)}.\n"
            "Vina's scoring function has no metal-coordination term: it "
            "treats a metal as a generic sphere with a van der Waals "
            "radius. Geometry and scores for a metal-dependent site are "
            "therefore unreliable, whether or not the metal is retained. "
            "Results here should be treated as qualitative at best."
        )
        record.warnings.append(
            f"catalytic metal(s) in the site ({', '.join(metals)}); Vina has "
            "no metal-coordination term"
        )

    chains = _choose_chains(structure, config, model, reconciliation)

    # -- purification tags and cloning linkers -------------------------------
    # Removing these is routine in receptor preparation for docking. The
    # tag is not part of the protein the result is about; it is flexible
    # and surface-exposed, so it offers grooves that score well and mean
    # nothing, and a pose sitting on a His-tag is a known false positive.
    # Only runs reaching a chain terminus are taken, so a chain is never
    # cut in two -- see receptor.terminal_tag_residues.
    drop_residues: set[tuple[str, int, str]] = set()
    if config.strip_tags and tag_residues:
        drop_residues = receptor.terminal_tag_residues(
            structure.atoms, tag_residues, model=model
        )
        declared = {(c, int(n), (i or "").strip()) for c, n, i in tag_residues}
        # Only residues the structure actually has can be "kept": a tag
        # that was never resolved is absent already.
        present = receptor.observed_residues(structure.atoms, model=model)
        interior = (declared & present) - drop_residues
        if drop_residues:
            log_decision(
                log,
                f"removing {len(drop_residues)} declared tag/linker "
                "residue(s) from the receptor",
                "they are construct artifacts, absent from the protein "
                "being studied, and their flexible exposed side chains "
                "score well for no biological reason",
            )
        if interior:
            # Worth saying out loud: something annotated as an addition
            # sits inside a chain, and removing it would do more harm
            # than leaving it.
            log.warning(
                "%d declared tag/linker residue(s) are not at a chain "
                "terminus and were kept, because removing them would "
                "break the backbone: %s",
                len(interior),
                ", ".join(f"{c}:{n}{i}" for c, n, i in sorted(interior)),
            )
    elif tag_residues and not config.strip_tags:
        log.warning(
            "%d declared tag/linker residue(s) kept because strip_tags is "
            "off; a pose that rests on them is an artifact of the construct",
            len({(c, int(n), i) for c, n, i in tag_residues}),
        )

    # -- clean ---------------------------------------------------------------
    atoms = receptor.clean_structure(
        structure,
        model=model,
        chains=chains,
        keep_het=keep_het,
        keep_waters=config.keep_waters,
        altloc=config.altloc,
        drop_residues=drop_residues,
        record=record,
    )
    cleaned_pdb = write_pdb(atoms, workdir / "receptor_clean.pdb")

    # -- gap repair ----------------------------------------------------------
    repaired_pdb = cleaned_pdb
    record.gap_repair = "not needed"

    if config.model_gaps != "never" and reconciliation.needs_modelling:
        repaired_pdb, record = _repair_gaps(
            structure,
            reconciliation,
            box,
            cleaned_pdb,
            workdir,
            config,
            record,
        )

    # -- protonate -----------------------------------------------------------
    protonated_pdb, _backend = receptor.add_hydrogens(
        repaired_pdb,
        workdir / "receptor_h.pdb",
        ph=config.ph,
        backend=config.protonation_backend,
        record=record,
    )

    # -- PDBQT ---------------------------------------------------------------
    pdbqt_path, _writer = receptor.to_pdbqt(
        protonated_pdb,
        workdir / "receptor.pdbqt",
        backend=config.pdbqt_backend,
        record=record,
        # The box lets the writer distinguish residues it cannot
        # parameterise but which sit far from the site (safe to drop) from
        # ones lining the pocket (never dropped silently).
        box_center=box.center,
        box_size=box.size,
    )

    record.intermediates = {
        "cleaned": str(cleaned_pdb),
        "repaired": str(repaired_pdb),
        "protonated": str(protonated_pdb),
        "pdbqt": str(pdbqt_path),
    }

    # -- keep the co-crystal ligand's coordinates ----------------------------
    # The ligand itself is stripped from the receptor along with every
    # other heteroatom, which is what docking wants: the site must be
    # empty for a pose to enter it. Its coordinates are still the best
    # evidence in the file of where the site is and what a real binder
    # looks like there, so they are written out rather than discarded.
    # Saved for every run, not just the ones whose box came from the
    # ligand, because the comparison is worth having either way.
    native_pdb: Optional[Path] = None
    native_resname = ""
    if box.source == "ligand":
        native_resname = box.detail.split(":")[0].split()[0]

    ligand_dir = workdir / "cocrystal_ligands"
    saved_ligands: list[str] = []
    for residue in structure.het_residues(model):
        resname = residue.resname.upper()
        if resname in defaults.BUFFER_HET or resname in defaults.BUFFER_IONS:
            continue
        if resname in defaults.CATALYTIC_METALS:
            continue
        heavy = list(residue.heavy_atoms())
        # A ligand worth recording has a skeleton; a single stray atom is
        # an ion or a modelling artifact, not a binder.
        if len(heavy) < 6:
            continue
        ligand_dir.mkdir(parents=True, exist_ok=True)
        written = write_pdb(
            heavy,
            ligand_dir / f"{resname}_{residue.chain}{residue.resseq}.pdb",
        )
        saved_ligands.append(written.name)
        if native_resname and resname == native_resname.upper() and native_pdb is None:
            native_pdb = write_pdb(
                heavy, workdir / f"native_{native_resname}.pdb"
            )

    if saved_ligands:
        record.cocrystal_ligands = sorted(saved_ligands)
        log.info(
            "kept the coordinates of %d co-crystal ligand(s) in %s; they "
            "are not part of the receptor",
            len(saved_ligands),
            ligand_dir.name,
        )

    return ReceptorResult(
        structure=structure,
        pdbqt_path=pdbqt_path,
        protonated_pdb=protonated_pdb,
        cleaned_pdb=cleaned_pdb,
        record=record,
        reconciliation=reconciliation,
        native_ligand_pdb=native_pdb,
        native_ligand_resname=native_resname,
    )


def _repair_gaps(
    structure: Structure,
    reconciliation,
    box: GridBox,
    cleaned_pdb: Path,
    workdir: Path,
    config: Config,
    record: receptor.PreparationRecord,
) -> tuple[Path, receptor.PreparationRecord]:
    """Run MODELLER if it is available, wanted, and defensible."""
    from . import modeller_bridge

    plan = modeller_bridge.plan_repairs(
        reconciliation,
        max_loop=config.max_loop,
        max_terminus=config.max_terminus,
    )

    log.info("gap repair plan:")
    for line in plan.describe():
        log.info("%s", line)
    for warning in plan.warnings:
        log.warning("%s", warning)

    if plan.is_noop:
        record.gap_repair = "nothing to repair"
        return cleaned_pdb, record

    for refused in plan.refused:
        warn_hard(
            f"REFUSED: {refused.gap.describe()}\n{refused.reason}"
        )
        record.warnings.append(f"gap not repaired: {refused.gap.describe()}")

    if not plan.needs_modeller:
        record.gap_repair = (
            f"{len(plan.to_trim)} terminal tail(s) left unmodelled; "
            f"{len(plan.refused)} gap(s) refused"
        )
        return cleaned_pdb, record

    if not modeller_bridge.available():
        warn_hard(
            "Gaps were found but MODELLER is not available, so they were not "
            "repaired.\n"
            f"{modeller_bridge.describe_availability()}\n"
            "Docking will proceed against the structure as deposited. Gaps "
            "far from the binding site are harmless; a gap bordering the "
            "pocket means you are docking into a hole that does not exist in "
            "the real protein."
        )
        record.gap_repair = "MODELLER unavailable; gaps left unrepaired"
        record.warnings.append("gaps present but MODELLER is unavailable")
        return cleaned_pdb, record

    if config.model_gaps == "auto" and config.interactive:
        proceed = confirm(
            f"Repair {len(plan.to_model)} gap(s) and "
            f"{len(plan.incomplete_residues)} side chain(s) with MODELLER?",
            default=True,
            why=modeller_bridge.describe_availability()
            + "\nRepairing adds the missing atoms but means the receptor is "
            "no longer bit-identical to the deposited coordinates, which "
            "weakens the redocking control.",
        )
        if not proceed:
            record.gap_repair = "declined by user"
            return cleaned_pdb, record

    try:
        result = modeller_bridge.run_modeller(
            structure,
            plan,
            workdir=workdir / "modeller",
            template_pdb=cleaned_pdb,
            refine=config.modeller_refine,
            n_models=config.n_models,
        )
    except (modeller_bridge.ModellingRefused, RuntimeError) as exc:
        warn_hard(
            f"MODELLER did not produce a usable model:\n{exc}\n"
            "Continuing with the unrepaired structure."
        )
        record.gap_repair = f"failed: {exc}"
        record.warnings.append("gap repair failed; structure left unrepaired")
        return cleaned_pdb, record

    record.gap_repair = (
        f"{result.method}: {len(plan.to_model)} gap(s), "
        f"{len(plan.incomplete_residues)} side chain(s)"
    )
    record.modeller_dope = result.dope
    log.info("MODELLER produced %s (DOPE %s)", result.model_path, result.dope)

    return result.model_path, record


# ---------------------------------------------------------------------------
# Stage 4: the whole screen
# ---------------------------------------------------------------------------


def _check_variants(
    config: Config,
    structure: Structure,
    box: GridBox,
    outdir: Path,
    validation: validate.ValidationReport,
) -> list:
    """Compare the receptor's chains against their reference sequences.

    Network failures are reported, not raised. Being unable to reach UniProt
    is a reason to say the check did not run; it is not a reason to abandon
    a docking run that is otherwise ready to go. The distinction that
    matters is between "checked, and it matches" and "not checked", and both
    reach the summary with those words.
    """
    if not config.check_mutations:
        log.info("mutation check disabled")
        return []

    try:
        results = variants.check_structure(
            structure,
            chains=config.chains or None,
            cache_dir=outdir / ".cache",
            site_residues=set(box.site_residues) if box.site_residues else None,
        )
    except Exception as exc:  # the run is not worth abandoning over this
        log.warning("mutation check could not run: %s: %s", type(exc).__name__, exc)
        return []

    validate.check_variants(validation, results)
    log.info("sequence comparison:")
    for line in variants.summarise(results).splitlines():
        log.info("  %s", line)

    try:
        (outdir / "variants.json").write_text(
            json.dumps([r.to_dict() for r in results], indent=2)
        )
    except OSError as exc:
        log.debug("could not write variants.json: %s", exc)

    return results


def _check_predicted_confidence(config, structure, box, validation) -> None:
    """Score an AlphaFold model's confidence over the binding site.

    Silent for experimental structures: a crystal's B-factor column holds
    atomic displacement, not pLDDT, and reading one as the other would
    invent a confidence score out of thermal motion. The receptor is
    therefore checked for being an AlphaFold source first, and nothing is
    said at all when it is not.
    """
    from . import alphafold as _alphafold

    source = str(getattr(config, "receptor", "") or "")
    if not _alphafold.looks_like_alphafold(source):
        return

    labels = list(getattr(box, "site_residues", []) or [])
    if not labels:
        validation.add(
            "predicted-site-confidence",
            validate.SKIP,
            "no site residues were recorded, so per-residue pLDDT could "
            "not be scored",
            remedy="Name the site residues to have their confidence "
            "checked.",
        )
        return

    confidence = _alphafold.site_confidence(structure, labels)
    if not confidence.residues:
        validation.add(
            "predicted-site-confidence",
            validate.SKIP,
            "none of the site residues could be matched in the model",
        )
        return

    message = confidence.message()
    if confidence.mean_plddt < _alphafold.PLDDT_USABLE:
        validation.add(
            "predicted-site-confidence",
            validate.FAIL,
            message,
            remedy="Below pLDDT 70 the backbone placement is unreliable "
            "and side-chain rotamers more so, which is most of what "
            "docking scores. Use an experimental structure for this site, "
            "or treat any result as a hypothesis about which region "
            "binds, not about how.",
            value=confidence.mean_plddt,
        )
    elif confidence.n_below_usable:
        validation.add(
            "predicted-site-confidence",
            validate.WARN,
            message,
            remedy="The site is mostly reliable but some residues are "
            "not. Check whether the low-confidence ones line the pocket "
            "before trusting contacts involving them.",
            value=confidence.mean_plddt,
        )
    else:
        validation.add(
            "predicted-site-confidence",
            validate.PASS,
            message,
            value=confidence.mean_plddt,
        )


def _add_reference_ligands(
    config, library_path, structure, variant_results, box, outdir, validation
):
    """Append compounds observed bound to this target elsewhere in the PDB.

    Returns the library to dock and the names that are controls rather
    than the user's compounds, so the results can say which is which. A
    control the reader cannot tell apart from a test compound is worse
    than no control.

    Every failure here is non-fatal. The reference set is a control, and
    losing a control must not lose the run the user actually asked for.
    """
    from . import known as known_mod

    accession = ""
    for report in variant_results or []:
        if getattr(report, "accession", ""):
            accession = report.accession
            break
    if not accession:
        source = str(getattr(config, "receptor", "") or config.pdb_id or "")
        from . import alphafold as _alphafold

        if _alphafold.looks_like_alphafold(source):
            accession = _alphafold.accession_from(source)

    if not accession:
        validation.add(
            "reference-ligands",
            validate.SKIP,
            "reference ligands were requested but this receptor could not "
            "be mapped to a UniProt accession, so the PDB cannot be "
            "searched for other structures of the same target",
            remedy="This happens with a stripped file that has no DBREF "
            "record. Supply the library's controls yourself.",
        )
        return library_path, set()

    # The ligand already in this receptor is the redock control and is
    # covered separately; docking it again under another name would double
    # count it.
    already_here = {
        het.resname.upper()
        for het in getattr(box, "hetero", []) or []
        if getattr(het, "resname", "")
    }
    native = str(getattr(config, "site_ligand", "") or "")
    if native:
        already_here.add(native.split()[0].upper())
    detail = str(box.detail or "") if hasattr(box, "detail") else ""
    if detail:
        already_here.add(detail.split(":")[0].split()[0].upper())

    try:
        found = known_mod.reference_ligands(
            accession,
            limit=config.reference_ligands,
            include_cofactors=config.reference_include_cofactors,
            exclude=already_here,
            cache_dir=Path(config.cache_dir) if getattr(config, "cache_dir", None)
            else outdir.parent / ".cache",
        )
    except known_mod.KnownError as exc:
        validation.add(
            "reference-ligands",
            validate.WARN,
            f"reference ligands could not be fetched: {exc}",
            remedy="The run continues with your library alone.",
        )
        return library_path, set()

    if not found.kept:
        validation.add(
            "reference-ligands",
            validate.SKIP,
            f"no suitable reference ligand was found for {accession} "
            f"among {found.entries_searched} PDB entries",
        )
        return library_path, set()

    log_decision(
        log,
        f"docking {len(found.kept)} reference ligand(s) for {accession} "
        "as positive controls",
        {
            "found": ", ".join(l.comp_id for l in found.kept),
            "searched": f"{found.entries_searched} PDB entries",
            "set aside": "; ".join(
                f"{n} {reason}" for reason, n in found.exclusion_counts().items()
            ),
            "caveat": known_mod.STANDING_CAVEATS[1],
        },
    )

    merged = outdir / "ligands_with_references.smi"
    names: set[str] = set()
    lines = [library_path.read_text(errors="replace").rstrip()]
    for ligand in found.kept:
        # The prefix is what makes a control legible in the results table.
        name = f"REF-{ligand.comp_id}"
        names.add(name)
        lines.append(f"{ligand.smiles}\t{name}")
    merged.write_text("\n".join(lines) + "\n")

    (outdir / "reference_ligands.json").write_text(
        json.dumps(
            {
                "accession": accession,
                "entries_searched": found.entries_searched,
                "caveats": list(known_mod.STANDING_CAVEATS),
                "kept": [l.to_dict() for l in found.kept],
                "set_aside": found.exclusion_counts(),
                "notes": found.notes,
            },
            indent=2,
        )
    )

    validation.add(
        "reference-ligands",
        validate.PASS,
        f"{len(found.kept)} compound(s) known to bind {accession} were "
        f"added as controls: {', '.join(l.comp_id for l in found.kept)}",
        remedy=known_mod.STANDING_CAVEATS[1],
    )
    return merged, names


def run_screen(config: Config) -> Outcome:
    """Receptor prep, site detection, ligand prep, docking, analysis."""
    outdir = Path(config.outdir)
    validation = validate.ValidationReport()

    # -- site and receptor ---------------------------------------------------
    structure, box = determine_site(config)
    validate.check_structure(validation, structure, reconcile(structure, 1))

    # Mutation detection runs here, after the site is known and before
    # anything is prepared: the binding-site residues are what decide
    # whether a mutation matters, and a mutation in the pocket is something
    # the user should see before spending an hour of CPU on the run.
    variant_results = _check_variants(config, structure, box, outdir, validation)

    # For a predicted model, how good the prediction is *where the docking
    # happens* is the question that decides whether any of this means
    # anything -- and it is not answered by the chain's mean pLDDT, which
    # mixes a well-folded domain with disordered tails.
    _check_predicted_confidence(config, structure, box, validation)

    receptor_result = prepare_receptor(
        config,
        structure=structure,
        box=box,
        tag_residues=_declared_tag_residues(variant_results),
    )
    validate.check_pdbqt(
        validation, receptor_result.pdbqt_path, kind="receptor"
    )

    # -- ligands -------------------------------------------------------------
    if config.ligands is None:
        return Outcome(ok=False, summary="no ligand library was given")

    library_path = Path(config.ligands)
    reference_names: set[str] = set()
    if config.reference_ligands > 0:
        library_path, reference_names = _add_reference_ligands(
            config, library_path, structure, variant_results, box, outdir,
            validation,
        )

    batch = ligprep.prepare_library(
        library_path,
        outdir / "ligands",
        ph=config.ph,
        enumerate_states=config.enumerate_protomers,
        max_protomers=config.max_protomers,
        minimise=config.mmff_optimise,
        n_embed_attempts=config.n_embed_attempts,
        seed=config.seed,
        skip_failures=config.skip_failed_ligands,
    )
    log.info("ligand preparation:")
    for line in batch.summary_lines():
        log.info("  %s", line)

    if not batch.prepared:
        return Outcome(
            ok=False,
            summary="no ligands could be prepared; see failed_ligands.tsv",
        )

    # The box must hold the largest library member, not just the native
    # ligand it was derived from.
    required_edge, explanation = gridbox.box_min_for_library(
        [ligand.pdbqt_path for ligand in batch.prepared],
        padding=config.box_padding,
        floor=config.box_min,
    )
    log.info("%s", explanation)

    # Grow the box before validating it: validating first would report a
    # failure that the very next step fixes, which trains the reader to
    # ignore the check.
    if any(edge < required_edge for edge in box.size) and config.box_size is None:
        grown = tuple(max(edge, required_edge) for edge in box.size)
        log_decision(
            log,
            f"box grown from {tuple(round(v, 1) for v in box.size)} to "
            f"{tuple(round(v, 1) for v in grown)}",
            explanation
            + ". Vina discards protruding poses without reporting an error, "
            "so an undersized box would score the largest compounds on "
            "truncated pose space.",
        )
        box.size = grown
        box.clamped.append(f"grown to {required_edge:.1f} A for the library")

    validate.check_box(validation, box, library_min_edge=required_edge)

    # -- how hard to search --------------------------------------------------
    # Settled only now, because it depends on the box, and the box is not
    # final until the library has been measured against it above.
    exhaustiveness = _resolve_exhaustiveness(config, box)

    # -- dock ----------------------------------------------------------------
    box.write_vina_config(
        outdir / "vina.conf",
        receptor=receptor_result.pdbqt_path,
        exhaustiveness=exhaustiveness,
        num_modes=config.num_modes,
        energy_range=config.energy_range,
        seed=config.seed,
    )

    results = dock_many(
        receptor_result.pdbqt_path,
        [(ligand.name, ligand.pdbqt_path) for ligand in batch.prepared],
        box,
        outdir / "docked",
        exhaustiveness=exhaustiveness,
        num_modes=config.num_modes,
        energy_range=config.energy_range,
        seed=config.seed,
        cpu_per_job=max(1, config.cpu or 1),
        n_workers=config.n_workers,
        scoring=config.scoring,
        backend=config.vina_backend,
    )

    rows = report.build_rows(results, batch.prepared)
    validate.check_ranking(
        validation, [r.best_affinity for r in rows if r.best_affinity is not None]
    )

    # -- top poses, interactions --------------------------------------------
    top_rows = [r for r in rows if r.best_affinity is not None][: config.top_n]
    pose_files: list[tuple[str, Path]] = []
    series_files: list[tuple[str, int, Path]] = []
    pose_dir = outdir / "poses"

    for row in top_rows:
        result = next(
            (r for r in results if r.ligand_name == row.name and r.out_pdbqt),
            None,
        )
        if result is None or result.out_pdbqt is None:
            continue
        # Every pose the run produced, not just the best one. The 2D
        # diagram offers a pose picker, and a pose with no analysis
        # behind it is an option the user cannot choose -- which reads
        # as a broken control rather than as a deliberate limit.
        wanted = config.interaction_poses or None
        poses = split_poses(result.out_pdbqt, pose_dir, max_poses=wanted)
        if poses:
            pose_files.append((row.name, poses[0]))
            validate.check_pose_in_box(
                validation, poses[0], box, name=row.name
            )
            for index, pose_path in enumerate(poses, start=1):
                series_files.append((row.name, index, pose_path))

    # -- did any pose fall into a hole we made? -----------------------------
    # Stripping every heteroatom is the convention, and this is the price
    # of it. Reported per pose, with the distance, so the reader can
    # judge rather than take the score at face value.
    het_overlaps = _poses_in_removed_het_sites(
        series_files, receptor_result.record.removed_het_sites
    )
    if het_overlaps:
        affected = sorted({(lig, res) for lig, _p, res, _c, _n, _d in het_overlaps})
        for ligand_name, resname in affected:
            # One entry per removed atom, so a pose that straddles a
            # four-atom site appears four times. The reader wants the
            # pose numbers, each once.
            poses_hit = sorted({
                pose for lig, pose, res, _c, _n, _d in het_overlaps
                if lig == ligand_name and res == resname
            })
            closest = min(
                d for lig, _p, res, _c, _n, d in het_overlaps
                if lig == ligand_name and res == resname
            )
            listed = ", ".join(str(p) for p in poses_hit)

            # Whether this is a problem depends entirely on what was
            # removed. A buffer component or cryoprotectant is a
            # crystallisation artifact: it is not in the cell, so the
            # space it occupied is genuinely available and a pose there
            # is a real result -- often a useful one, since those
            # molecules tend to settle in real pockets. A metal or
            # cofactor is the opposite: it is present in the biological
            # state, so the space is empty only in our model.
            biological = (
                resname in defaults.CATALYTIC_METALS
                or resname in defaults.KNOWN_COFACTORS
            )
            if biological:
                validation.add(
                    f"pose-in-removed-het-{ligand_name}",
                    validate.WARN,
                    f"{ligand_name} pose(s) {listed} occupy the space of "
                    f"{resname}, removed during receptor preparation "
                    f"(closest approach {closest:.2f} A)",
                    remedy=(
                        f"{resname} is part of the biological state of this "
                        "protein, so that volume is empty only because "
                        "preparation stripped it. Part of this score "
                        "rewards a hole in the model rather than a pocket "
                        f"in the protein. Re-run with --keep-het {resname} "
                        "to dock against the site as it actually stands."
                    ),
                )
            else:
                validation.add(
                    f"pose-in-removed-het-{ligand_name}",
                    validate.PASS,
                    f"{ligand_name} pose(s) {listed} occupy the space of "
                    f"{resname}, a crystallisation additive removed during "
                    f"preparation (closest approach {closest:.2f} A). The "
                    "pocket is genuinely available -- such additives often "
                    "mark real binding sites -- but the pose was scored "
                    "against an empty site, as intended",
                )

    matrix: dict[str, dict[str, set[str]]] = {}
    if pose_files:
        analysis_receptor = _receptor_for_analysis(receptor_result, outdir)
        try:
            matrix, _per_pose = interactions.analyse_poses(
                analysis_receptor,
                pose_files,
                outdir / "interactions",
                backend=config.interaction_backend,
            )
        except deps.MissingDependency as exc:
            log.warning("interaction analysis unavailable: %s", exc)

        # Per-pose contacts, so the diagram can answer "what does this
        # pose touch" rather than reusing the best pose's answer.
        extra = [row for row in series_files if row[1] != 1]
        if extra and matrix:
            try:
                series = interactions.analyse_pose_series(
                    analysis_receptor,
                    extra,
                    outdir / "interactions",
                    backend=config.interaction_backend,
                )
            except deps.MissingDependency:
                series = []
            # The best pose is already analysed; reuse rather than redo.
            for name, _index, pose_path in series_files:
                if _index == 1 and name in matrix:
                    series.append(
                        (name, 1, interactions.InteractionSet(
                            ligand_name=name,
                            backend=config.interaction_backend,
                            by_residue={
                                label: set(types)
                                for label, types in matrix[name].items()
                            },
                        ))
                    )
            if series:
                interactions.write_pose_interactions(
                    sorted(series, key=lambda r: (r[0], r[1])),
                    outdir / "pose_interactions.csv",
                )

    # -- redocking control --------------------------------------------------
    if config.redock_native and receptor_result.native_ligand_pdb:
        _redock_native(
            validation, receptor_result, box, config, outdir
        )
    else:
        validate.check_redock(validation, validate.RedockResult())

    # -- output -------------------------------------------------------------
    report.write_tables(rows, outdir, excel=config.excel)
    if matrix:
        report.interaction_matrix(matrix, outdir)
    summary_path = report.write_summary(
        outdir,
        rows=rows,
        receptor_record=receptor_result.record,
        box=box,
        ligand_batch=batch,
        validation=validation,
        interactions=matrix,
        variant_results=variant_results,
        top_n=config.top_n,
    )

    scored = [r for r in rows if r.best_affinity is not None]
    best = scored[0] if scored else None

    summary = (
        f"Docked {len(scored)}/{len(rows)} ligand state(s) from "
        f"{batch.n_inputs} input compound(s).\n"
    )
    if best:
        summary += (
            f"Best: {best.name} at {best.best_affinity:.2f} kcal/mol"
            + (f", sLE {best.sle:.3f}" if best.sle is not None else "")
            + "\n"
        )
    summary += (
        f"Report  : {summary_path}\n"
        f"Table   : {outdir / 'results.csv'}\n"
        f"Checks  : {len(validation.failures)} failure(s), "
        f"{len(validation.warnings)} warning(s)"
    )

    ok = validation.passed and bool(scored)
    if config.strict and validation.warnings:
        ok = False
        summary += "\n--strict: warnings treated as failures."

    return Outcome(ok=ok, summary=summary, rows=rows, validation=validation)


def _has_hydrogens(pdb: Path) -> bool:
    for line in Path(pdb).read_text().splitlines():
        if line[:6] not in ("ATOM  ", "HETATM"):
            continue
        element = line[76:78].strip().upper() if len(line) >= 78 else ""
        name = line[12:16].strip().lstrip("0123456789")
        if element == "H" or (not element and name[:1].upper() == "H"):
            return True
    return False


def _receptor_for_analysis(
    receptor_result: ReceptorResult, outdir: Path
) -> Path:
    """A receptor PDB with explicit hydrogens, for interaction analysis.

    ProLIF and PLIP both need explicit hydrogens and real bond orders to
    perceive charged groups -- without them, salt bridges silently vanish
    from the results rather than raising an error.

    When the chosen protonation backend was Meeko's own templates, the
    receptor PDB kept on disk has no hydrogens at all: they are added
    inside the PDBQT. A separate protonated copy is therefore made here,
    purely for analysis. It is deliberately *not* the file that was docked
    against, and is named so that nobody mistakes it for one.
    """
    protonated = Path(receptor_result.protonated_pdb)
    if _has_hydrogens(protonated):
        return protonated

    analysis_pdb = outdir / "receptor" / "receptor_for_analysis.pdb"
    try:
        receptor.add_hydrogens(
            protonated,
            analysis_pdb,
            ph=defaults.DEFAULT_PH,
            backend="obabel",
            record=receptor.PreparationRecord(),
        )
        log.info(
            "wrote %s with explicit hydrogens for interaction analysis. The "
            "docked receptor itself was protonated by Meeko's templates; "
            "this copy exists only so ProLIF/PLIP can perceive donors, "
            "acceptors and charged groups.",
            analysis_pdb,
        )
        return analysis_pdb
    except Exception as exc:
        log.warning(
            "could not protonate a receptor copy for interaction analysis "
            "(%s); contact detection will be incomplete and salt bridges may "
            "be missed",
            exc,
        )
        return protonated


RCSB_LIGAND_SDF = "https://files.rcsb.org/ligands/download/{code}_ideal.sdf"


def _native_ligand_sdf(
    native_pdb: Path,
    resname: str,
    workdir: Path,
) -> tuple[Optional[Path], str]:
    """Build an SDF of the co-crystal ligand with correct bond orders.

    A PDB HETATM block carries coordinates and element symbols but **no
    bond orders**. Both RMSD routes match atoms through the molecular
    graph, so a reference molecule whose bonds were guessed from geometry
    gives a different graph: symmetry matching then either fails or pairs
    the wrong atoms, and the resulting RMSD is meaningless.

    The chemical component's *ideal* SDF from the PDB's own component
    dictionary is therefore fetched and used as a bond-order template,
    with Open Babel's geometric perception only as a fallback.

    Returns (path, provenance).
    """
    import urllib.error  # noqa: PLC0415
    import urllib.request  # noqa: PLC0415

    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    out_sdf = workdir / f"native_{resname}.sdf"

    try:
        from rdkit import Chem  # noqa: PLC0415
        from rdkit.Chem import AllChem  # noqa: PLC0415
    except ImportError:
        return None, "RDKit unavailable"

    coords_mol = Chem.MolFromPDBFile(
        str(native_pdb), sanitize=False, removeHs=False
    )
    if coords_mol is None:
        return None, "could not read the native ligand coordinates"

    # Preferred: the component dictionary's ideal structure as a template.
    template_path = workdir / f"{resname}_ideal.sdf"
    if not template_path.exists():
        url = RCSB_LIGAND_SDF.format(code=resname.upper())
        try:
            request = urllib.request.Request(
                url,
                headers={
                    "User-Agent": "vinakit/0.1 (structure-based docking toolkit)"
                },
            )
            with urllib.request.urlopen(request, timeout=30) as response:
                template_path.write_bytes(response.read())
        except (urllib.error.URLError, urllib.error.HTTPError, OSError) as exc:
            log.debug("could not fetch the ideal SDF for %s: %s", resname, exc)

    if template_path.exists():
        template = Chem.MolFromMolFile(str(template_path), sanitize=True)
        if template is not None:
            try:
                fixed = AllChem.AssignBondOrdersFromTemplate(
                    template, coords_mol
                )
                writer = Chem.SDWriter(str(out_sdf))
                writer.write(fixed)
                writer.close()
                return (
                    out_sdf,
                    f"bond orders from the PDB component dictionary "
                    f"({resname}_ideal.sdf)",
                )
            except Exception as exc:
                log.debug(
                    "AssignBondOrdersFromTemplate failed for %s: %s",
                    resname,
                    exc,
                )

    # Fallback: let Open Babel perceive bonds from geometry.
    import shutil as _shutil  # noqa: PLC0415
    import subprocess as _subprocess  # noqa: PLC0415

    if _shutil.which("obabel"):
        proc = _subprocess.run(
            ["obabel", str(native_pdb), "-O", str(out_sdf)],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0 and out_sdf.exists():
            return (
                out_sdf,
                "bond orders perceived from geometry by Open Babel "
                "(the component dictionary was unavailable), so the "
                "reference graph may differ from the deposited chemistry",
            )

    return None, "no usable bond-order source for the native ligand"


def _redock_native(
    validation: validate.ValidationReport,
    receptor_result: ReceptorResult,
    box: GridBox,
    config: Config,
    outdir: Path,
) -> None:
    """Redock the co-crystal ligand and report RMSD to the crystal pose."""
    native_pdb = receptor_result.native_ligand_pdb
    if native_pdb is None:
        return

    workdir = outdir / "redock"
    workdir.mkdir(parents=True, exist_ok=True)

    result = validate.RedockResult()

    # The native ligand must first become an SDF with real bond orders: a
    # PDB HETATM block has none, and prepare_library does not read .pdb.
    native_sdf, provenance = _native_ligand_sdf(
        native_pdb, receptor_result.native_ligand_resname, workdir
    )
    if native_sdf is None:
        log.warning(
            "could not build a bond-order-correct reference for the native "
            "ligand (%s); the redocking control was skipped",
            provenance,
        )
        result.notes.append(provenance)
        validate.check_redock(validation, result)
        return

    log.info("native ligand reference: %s", provenance)
    result.notes.append(provenance)

    try:
        native_batch = ligprep.prepare_library(
            native_sdf,
            workdir,
            ph=config.ph,
            enumerate_states=False,
            enumerate_stereo=False,
            minimise=True,
            seed=config.seed,
        )
    except Exception as exc:
        log.warning(
            "could not prepare the native ligand for redocking: %s", exc
        )
        validate.check_redock(validation, result)
        return

    if not native_batch.prepared:
        validate.check_redock(validation, result)
        return

    native = native_batch.prepared[0]
    docked = dock_one(
        receptor_result.pdbqt_path,
        native.pdbqt_path,
        box,
        workdir,
        ligand_name="native",
        exhaustiveness=max(
            _resolve_exhaustiveness(config, box, announce=False),
            defaults.EXHAUSTIVENESS_CAREFUL,
        ),
        num_modes=config.num_modes,
        energy_range=config.energy_range,
        seed=config.seed,
        cpu=1,
        scoring=config.scoring,
        backend=config.vina_backend,
    )

    if not docked.ok or docked.out_pdbqt is None:
        log.warning("redocking the native ligand failed: %s", docked.error)
        validate.check_redock(validation, result)
        return

    result.n_modes = docked.n_poses

    # The reference is the ligand's CRYSTAL coordinates, read from the SDF
    # built off the deposited HETATM block. It is emphatically NOT
    # native.pdbqt_path: that file holds the re-embedded, MMFF-minimised
    # conformer produced by ligand preparation, which no longer sits where
    # the crystal put it. Comparing a docked pose against it would measure
    # agreement with an arbitrary generated conformer and report a
    # meaningless number.
    reference = None
    try:
        from rdkit import Chem  # noqa: PLC0415

        reference = Chem.MolFromMolFile(str(native_sdf), sanitize=True)
    except Exception as exc:
        log.debug("could not read the crystal reference: %s", exc)

    if reference is None:
        log.warning(
            "the crystal pose of the native ligand could not be read; the "
            "redocking control was skipped rather than compared against a "
            "generated conformer"
        )
        validate.check_redock(validation, result)
        return

    poses = split_poses(docked.out_pdbqt, workdir / "modes")
    rmsds: list[tuple[int, float]] = []

    for index, pose_path in enumerate(poses, start=1):
        pose_mol = validate.mol_from_pdbqt(
            pose_path, template_smiles=native.smiles
        )
        if pose_mol is None or reference is None:
            continue
        value = validate.rmsd_rdkit(pose_mol, reference)
        if value is not None:
            rmsds.append((index, value))

    if rmsds:
        result.mode1_rmsd = next((v for i, v in rmsds if i == 1), None)
        result.best_mode, result.best_rmsd = min(rmsds, key=lambda kv: kv[1])

    # Independent cross-check, also against the crystal SDF. obrms is
    # called with no flags, which is in-place; -m would superimpose and
    # make the check unfailable.
    if poses:
        result.obrms_rmsd = validate.rmsd_obrms(poses[0], native_sdf)

    validate.check_redock(validation, result)


# ---------------------------------------------------------------------------
# dock-only entry point
# ---------------------------------------------------------------------------


def run_dock_only(config: Config) -> Outcome:
    """Dock an already-prepared library against an already-prepared receptor."""
    outdir = Path(config.outdir)
    validation = validate.ValidationReport()

    receptor_pdbqt = Path(config.receptor) if config.receptor else None
    if receptor_pdbqt is None or not receptor_pdbqt.exists():
        return Outcome(ok=False, summary=f"receptor not found: {receptor_pdbqt}")

    validate.check_pdbqt(validation, receptor_pdbqt, kind="receptor")

    ligand_path = Path(config.ligands) if config.ligands else None
    if ligand_path is None:
        return Outcome(ok=False, summary="no ligands given")

    if ligand_path.is_dir():
        ligand_files = sorted(ligand_path.glob("*.pdbqt"))
    else:
        ligand_files = [ligand_path]

    if not ligand_files:
        return Outcome(
            ok=False, summary=f"no .pdbqt files found in {ligand_path}"
        )

    if config.box_center is None or config.box_size is None:
        return Outcome(
            ok=False,
            summary=(
                "dock needs an explicit box: pass --box-center X Y Z and "
                "--box-size, or use `vinakit box` to derive one from the "
                "structure first, or `vinakit screen` to do everything."
            ),
        )

    box = GridBox(
        center=config.box_center,
        size=config.box_size,
        source="explicit",
        detail="supplied on the command line",
    )
    validate.check_box(validation, box)

    results = dock_many(
        receptor_pdbqt,
        [(path.stem, path) for path in ligand_files],
        box,
        outdir / "docked",
        exhaustiveness=_resolve_exhaustiveness(config, box),
        num_modes=config.num_modes,
        energy_range=config.energy_range,
        seed=config.seed,
        cpu_per_job=max(1, config.cpu or 1),
        n_workers=config.n_workers,
        scoring=config.scoring,
        backend=config.vina_backend,
    )

    # Without a prep step there are no ligand properties, so metrics that
    # need heavy-atom counts are read back from the PDBQT files.
    stub_ligands = [
        ligprep.PreparedLigand(
            name=path.stem,
            parent_name=path.stem,
            pdbqt_path=path,
            heavy_atoms=_count_heavy_atoms(path),
        )
        for path in ligand_files
    ]

    rows = report.build_rows(results, stub_ligands)
    validate.check_ranking(
        validation,
        [r.best_affinity for r in rows if r.best_affinity is not None],
    )

    report.write_tables(rows, outdir, excel=config.excel)
    summary_path = report.write_summary(
        outdir, rows=rows, box=box, validation=validation, top_n=config.top_n
    )

    scored = [r for r in rows if r.best_affinity is not None]
    summary = (
        f"Docked {len(scored)}/{len(rows)} ligand(s).\n"
        f"Report: {summary_path}\n"
        f"Table : {outdir / 'results.csv'}"
    )
    return Outcome(
        ok=bool(scored) and validation.passed,
        summary=summary,
        rows=rows,
        validation=validation,
    )


def _count_heavy_atoms(pdbqt: Path) -> int:
    count = 0
    for line in Path(pdbqt).read_text().splitlines():
        if line[:6] not in ("ATOM  ", "HETATM"):
            continue
        atom_type = line[77:79].strip() if len(line) >= 78 else ""
        if atom_type.upper() not in {"H", "HD", "HS"}:
            count += 1
    return count
