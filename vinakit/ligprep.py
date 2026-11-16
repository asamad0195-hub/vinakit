"""
Ligand preparation: 2D input to docking-ready PDBQT.

Pipeline per molecule: parse -> sanitise -> enumerate protonation states ->
embed 3D (ETKDGv3) -> relieve embedding strain (MMFF94) -> write PDBQT
(Meeko).

Notes on choices that matter
----------------------------

**Why minimise at all, given Vina re-samples torsions?** Vina searches
*torsional* space around a fixed set of bond lengths, bond angles and ring
conformations. It never changes those. So the input conformer does not need
to be a global minimum -- that would be wasted effort -- but it absolutely
must have sane local geometry, because any strain in bond lengths, angles or
rings is baked in for the whole docking run. MMFF94 with a modest iteration
cap is there to relieve embedding strain, not to find a minimum. Ring
conformation is the one real exception: a cyclohexane embedded in a boat
stays in a boat, so for molecules with flexible rings the conformer choice
genuinely matters and generating several is worthwhile.

**Stereochemistry is never invented.** An undefined stereocentre in a 2D SDF
is a real ambiguity. Silently letting the embedder pick one is how a
screening campaign ends up ranking the wrong enantiomer. The default is to
enumerate unspecified centres up to a small cap and dock each, flagged in
the output, so the ambiguity is visible in the results table.

**Protomer enumeration is capped and attributed.** Dimorphite-DL can turn
one polyprotic input into a dozen microspecies, which then dominate the
ranking by sheer count. Every generated state records its parent, so the
report can collapse back to one row per input compound.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Iterator, Optional, Sequence

from . import defaults, deps
from .logging_setup import get_logger, log_decision

log = get_logger("ligprep")


class LigandError(RuntimeError):
    """One ligand could not be prepared. Batch continues."""


# ---------------------------------------------------------------------------
# Records
# ---------------------------------------------------------------------------


@dataclass
class PreparedLigand:
    """One docking-ready ligand state."""

    #: Name used for filenames and result rows.
    name: str
    #: The input compound this came from, which may have produced several.
    parent_name: str
    pdbqt_path: Path
    smiles: str = ""
    #: Formal charge of this protomer.
    charge: int = 0
    heavy_atoms: int = 0
    rotatable_bonds: int = 0
    molecular_weight: float = 0.0
    #: Which variation this is, e.g. "protomer 2 of 3", "stereoisomer R".
    variant: str = ""
    #: True if stereochemistry was enumerated rather than specified.
    stereo_enumerated: bool = False
    warnings: list[str] = field(default_factory=list)
    #: MMFF94 energy after minimisation, if it ran.
    mmff_energy: Optional[float] = None


@dataclass
class LigandFailure:
    """A ligand that could not be prepared, and why."""

    name: str
    stage: str
    reason: str
    smiles: str = ""


@dataclass
class LigandBatch:
    """Outcome of preparing a whole library."""

    prepared: list[PreparedLigand] = field(default_factory=list)
    failures: list[LigandFailure] = field(default_factory=list)
    #: Backend actually used for PDBQT writing.
    pdbqt_backend: str = ""
    protomer_backend: str = "none"
    n_inputs: int = 0

    def summary_lines(self) -> list[str]:
        lines = [
            f"input molecules     : {self.n_inputs}",
            f"prepared states     : {len(self.prepared)}",
            f"failed              : {len(self.failures)}",
            f"PDBQT writer        : {self.pdbqt_backend}",
            f"protomer enumeration: {self.protomer_backend}",
        ]
        expanded = len(self.prepared) - len(
            {p.parent_name for p in self.prepared}
        )
        if expanded > 0:
            lines.append(
                f"  note              : {expanded} extra state(s) came from "
                "protomer/stereoisomer enumeration. Results are grouped by "
                "input compound in the report."
            )
        if self.failures:
            by_stage: dict[str, int] = {}
            for failure in self.failures:
                by_stage[failure.stage] = by_stage.get(failure.stage, 0) + 1
            lines.append(
                "  failures by stage : "
                + ", ".join(f"{k} x{v}" for k, v in sorted(by_stage.items()))
            )
        return lines


# ---------------------------------------------------------------------------
# Input reading
# ---------------------------------------------------------------------------

_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")


def safe_filename(name: str, *, fallback: str = "ligand") -> str:
    """Turn a molecule title into a filename that survives a filesystem.

    Molecule names in real SDF files contain slashes, spaces, quotes and
    occasionally newlines. The original name is kept in the results table;
    only the filename is sanitised.
    """
    cleaned = _SAFE_NAME.sub("_", (name or "").strip()).strip("_.")
    if not cleaned:
        return fallback
    # Keep filenames workable on every filesystem.
    return cleaned[:96]


def read_molecules(path: Path) -> Iterator[tuple[object, str]]:
    """Yield (rdkit Mol, name) from an SDF, SMILES or MOL2 file.

    Molecules that fail to parse are yielded as (None, name) so the caller
    can record the failure and continue, which is what a screening run
    needs.
    """
    deps.require("rdkit", reason="read ligand input")
    from rdkit import Chem  # noqa: PLC0415

    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"ligand file not found: {path}")

    suffix = path.suffix.lower()

    if suffix in {".sdf", ".sd", ".mol"}:
        # sanitize=False here so that a molecule with a sanitisation problem
        # still arrives with its name attached and can be reported properly
        # instead of vanishing.
        supplier = Chem.SDMolSupplier(str(path), sanitize=False, removeHs=False)
        for index, mol in enumerate(supplier, start=1):
            if mol is None:
                yield None, f"record_{index}"
                continue
            name = ""
            for prop in ("_Name", "Name", "ID", "Compound_ID", "CatalogID"):
                if mol.HasProp(prop):
                    candidate = mol.GetProp(prop).strip()
                    if candidate:
                        name = candidate
                        break
            yield mol, name or f"record_{index}"
        return

    if suffix in {".smi", ".smiles", ".txt", ".csv", ".tsv"}:
        delimiter = "\t" if suffix in {".tsv"} else ("," if suffix == ".csv" else None)
        for index, raw in enumerate(path.read_text().splitlines(), start=1):
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split(delimiter) if delimiter else line.split()
            if not parts:
                continue
            smiles = parts[0].strip()
            # Skip an obvious header row.
            if index == 1 and smiles.lower() in {"smiles", "smi", "structure"}:
                continue
            name = parts[1].strip() if len(parts) > 1 else f"mol_{index}"
            mol = Chem.MolFromSmiles(smiles, sanitize=False)
            yield mol, name or f"mol_{index}"
        return

    if suffix == ".mol2":
        supplier_text = path.read_text()
        blocks = supplier_text.split("@<TRIPOS>MOLECULE")
        for index, block in enumerate(blocks[1:], start=1):
            mol = Chem.MolFromMol2Block(
                "@<TRIPOS>MOLECULE" + block, sanitize=False, removeHs=False
            )
            name = block.strip().splitlines()[0].strip() if block.strip() else ""
            yield mol, name or f"mol_{index}"
        return

    raise ValueError(
        f"unsupported ligand file type {suffix!r}.\n"
        "  Supported: .sdf/.sd/.mol, .smi/.smiles/.txt/.csv/.tsv, .mol2"
    )


# ---------------------------------------------------------------------------
# Per-molecule preparation steps
# ---------------------------------------------------------------------------


def sanitise(mol, name: str):
    """Sanitise, with a clear error on the usual failure modes."""
    from rdkit import Chem  # noqa: PLC0415

    if mol is None:
        raise LigandError("could not be parsed as a molecule")

    try:
        Chem.SanitizeMol(mol)
    except Exception as exc:
        # Try the common rescue: a bad kekulisation or valence from a
        # drawing program. Sanitising without kekulisation often works and
        # is safe for docking, where aromaticity perception matters more
        # than a specific Kekule form.
        try:
            mol.UpdatePropertyCache(strict=False)
            Chem.SanitizeMol(
                mol,
                sanitizeOps=Chem.SanitizeFlags.SANITIZE_ALL
                ^ Chem.SanitizeFlags.SANITIZE_KEKULIZE,
            )
            log.debug("%s: sanitised without kekulisation", name)
        except Exception:
            raise LigandError(f"failed RDKit sanitisation: {exc}") from exc

    if mol.GetNumAtoms() == 0:
        raise LigandError("contains no atoms")

    # Multi-fragment inputs are usually a salt. Docking the counter-ion is
    # meaningless, so the largest organic fragment is kept.
    fragments = Chem.GetMolFrags(mol, asMols=True, sanitizeFrags=False)
    if len(fragments) > 1:
        largest = max(fragments, key=lambda f: f.GetNumHeavyAtoms())
        log.debug(
            "%s: %d fragments present, keeping the largest (%d heavy atoms) "
            "and discarding counter-ions/solvent",
            name,
            len(fragments),
            largest.GetNumHeavyAtoms(),
        )
        mol = largest

    return mol


def enumerate_protomers(
    mol,
    *,
    ph: float = defaults.DEFAULT_PH,
    window: float = defaults.PH_WINDOW,
    max_states: int = defaults.MAX_PROTOMERS_PER_LIGAND,
) -> tuple[list[object], str]:
    """Enumerate protonation states at `ph`, returning (mols, backend).

    Falls back to the input state when Dimorphite-DL is unavailable, which
    is reported rather than hidden: docking a neutral carboxylic acid at pH
    7.4 instead of a carboxylate changes both the pose and the score.
    """
    from rdkit import Chem  # noqa: PLC0415

    if not deps.have("dimorphite"):
        return [mol], "none (input state used as given)"

    smiles = Chem.MolToSmiles(mol)

    # Dimorphite-DL's API has changed across releases: 2.x exposes the
    # module-level protonate_smiles() with a `precision` argument, while 1.x
    # exposed a DimorphiteDL class taking `pka_precision`. Both are tried,
    # and the keyword names are probed rather than assumed, because getting
    # this silently wrong means docking a neutral acid at pH 7.4.
    try:
        from dimorphite_dl import protonate_smiles  # noqa: PLC0415
    except ImportError:
        protonate_smiles = None  # type: ignore[assignment]

    states: list[str] = []

    if protonate_smiles is not None:
        import inspect  # noqa: PLC0415

        parameters = inspect.signature(protonate_smiles).parameters
        kwargs: dict[str, object] = {
            "ph_min": ph - window,
            "ph_max": ph + window,
            "max_variants": max_states,
        }
        for precision_name in ("precision", "pka_precision"):
            if precision_name in parameters:
                kwargs[precision_name] = 1.0
                break
        states = list(protonate_smiles(smiles, **kwargs))
    else:
        try:
            from dimorphite_dl import DimorphiteDL  # noqa: PLC0415
        except ImportError:
            return [mol], "none (Dimorphite-DL present but API not recognised)"

        engine = DimorphiteDL(
            min_ph=ph - window,
            max_ph=ph + window,
            max_variants=max_states,
            label_states=False,
            pka_precision=1.0,
        )
        states = list(engine.protonate(smiles))

    out: list[object] = []
    seen: set[str] = set()
    for state in states:
        candidate = Chem.MolFromSmiles(state)
        if candidate is None:
            continue
        canonical = Chem.MolToSmiles(candidate)
        if canonical in seen:
            continue
        seen.add(canonical)
        out.append(candidate)
        if len(out) >= max_states:
            break

    if not out:
        return [mol], "Dimorphite-DL produced no usable states; input used"

    return out, f"Dimorphite-DL at pH {ph} +/- {window}"


def enumerate_stereoisomers(
    mol,
    *,
    max_isomers: int = 4,
) -> tuple[list[object], bool]:
    """Expand unspecified stereocentres.

    Returns (molecules, was_enumerated). A molecule with fully specified
    stereochemistry comes back unchanged with False.
    """
    from rdkit import Chem  # noqa: PLC0415
    from rdkit.Chem import AllChem  # noqa: PLC0415
    from rdkit.Chem.EnumerateStereoisomers import (  # noqa: PLC0415
        EnumerateStereoisomers,
        StereoEnumerationOptions,
    )

    unspecified = [
        center
        for center in Chem.FindMolChiralCenters(
            mol, includeUnassigned=True, useLegacyImplementation=False
        )
        if center[1] == "?"
    ]
    # Unspecified double-bond geometry counts too.
    unspecified_bonds = sum(
        1
        for bond in mol.GetBonds()
        if bond.GetStereo() == Chem.BondStereo.STEREOANY
    )

    if not unspecified and not unspecified_bonds:
        return [mol], False

    options = StereoEnumerationOptions(
        onlyUnassigned=True, maxIsomers=max_isomers, unique=True
    )
    try:
        isomers = list(EnumerateStereoisomers(mol, options=options))
    except Exception:
        return [mol], False

    if not isomers:
        return [mol], False

    return isomers, True


def embed_and_minimise(
    mol,
    name: str,
    *,
    n_attempts: int = defaults.N_EMBED_ATTEMPTS,
    minimise: bool = True,
    max_iters: int = defaults.MMFF_MAX_ITERS,
    seed: int = defaults.DEFAULT_SEED,
) -> tuple[object, Optional[float]]:
    """Generate a 3D conformer and relieve embedding strain.

    Several conformers are generated and the lowest-energy one kept. This is
    not an attempt at a conformational search -- Vina handles torsions --
    but it does guard against a single bad embedding and, importantly, picks
    a sensible ring conformation, which Vina cannot change.
    """
    from rdkit import Chem  # noqa: PLC0415
    from rdkit.Chem import AllChem  # noqa: PLC0415

    mol = Chem.AddHs(mol, addCoords=True)

    params = AllChem.ETKDGv3()
    params.randomSeed = seed
    params.useSmallRingTorsions = True
    # Macrocycles need the dedicated torsion set or embedding routinely fails.
    if any(len(ring) >= 9 for ring in mol.GetRingInfo().AtomRings()):
        try:
            params.useMacrocycleTorsions = True
        except AttributeError:
            pass

    conformer_ids = AllChem.EmbedMultipleConfs(
        mol, numConfs=max(1, n_attempts), params=params
    )

    if not conformer_ids:
        # Retry with random coordinates, which rescues strained cages and
        # heavily bridged systems that distance-geometry alone cannot embed.
        params.useRandomCoords = True
        conformer_ids = AllChem.EmbedMultipleConfs(
            mol, numConfs=max(1, n_attempts), params=params
        )

    if not conformer_ids:
        raise LigandError(
            "3D embedding failed. This usually means the connectivity implies "
            "impossible geometry (over-bridged cage, bad valences) or the "
            "molecule is a very large macrocycle."
        )

    energy: Optional[float] = None

    if minimise:
        try:
            properties = AllChem.MMFFGetMoleculeProperties(mol)
        except Exception:
            properties = None

        if properties is None:
            # MMFF94 does not cover every element; UFF does and is adequate
            # for relieving strain.
            log.debug(
                "%s: MMFF94 has no parameters for this molecule, using UFF",
                name,
            )
            results = AllChem.UFFOptimizeMoleculeConfs(mol, maxIters=max_iters)
        else:
            results = AllChem.MMFFOptimizeMoleculeConfs(mol, maxIters=max_iters)

        # results is a list of (converged, energy) per conformer.
        energies = [
            (value, index)
            for index, (_converged, value) in enumerate(results)
            if value is not None
        ]
        if energies:
            energy, best_index = min(energies)
            best_conformer_id = conformer_ids[best_index]
            not_converged = sum(1 for conv, _ in results if conv != 0)
            if not_converged:
                log.debug(
                    "%s: %d/%d conformers did not converge in %d iterations; "
                    "the best available was kept",
                    name,
                    not_converged,
                    len(results),
                    max_iters,
                )
        else:
            best_conformer_id = conformer_ids[0]
    else:
        best_conformer_id = conformer_ids[0]

    # Keep only the chosen conformer, renumbered to 0.
    best = Chem.Mol(mol)
    best.RemoveAllConformers()
    conformer = Chem.Conformer(mol.GetConformer(best_conformer_id))
    conformer.SetId(0)
    best.AddConformer(conformer, assignId=True)

    return best, energy


def to_pdbqt(mol, name: str, out_path: Path) -> Path:
    """Write a prepared ligand as PDBQT using Meeko."""
    deps.require("meeko", reason="write ligand PDBQT files")
    from meeko import MoleculePreparation  # noqa: PLC0415
    from meeko import PDBQTWriterLegacy  # noqa: PLC0415

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    preparator = MoleculePreparation()
    try:
        setups = preparator.prepare(mol)
    except Exception as exc:
        raise LigandError(f"Meeko could not prepare the molecule: {exc}") from exc

    if not setups:
        raise LigandError("Meeko returned no molecule setup")

    result = PDBQTWriterLegacy.write_string(setups[0])
    # The return signature has changed across Meeko versions.
    if isinstance(result, tuple):
        text, ok = result[0], result[1]
        error = result[2] if len(result) > 2 else ""
        if not ok or not text:
            raise LigandError(f"Meeko failed to write PDBQT: {error}")
    else:
        text = result
        if not text:
            raise LigandError("Meeko produced an empty PDBQT")

    out_path.write_text(text)
    return out_path


# ---------------------------------------------------------------------------
# Batch driver
# ---------------------------------------------------------------------------


def prepare_library(
    ligand_file: Path,
    outdir: Path,
    *,
    ph: float = defaults.DEFAULT_PH,
    enumerate_states: bool = True,
    max_protomers: int = defaults.MAX_PROTOMERS_PER_LIGAND,
    enumerate_stereo: bool = True,
    max_stereoisomers: int = 4,
    minimise: bool = True,
    n_embed_attempts: int = defaults.N_EMBED_ATTEMPTS,
    seed: int = defaults.DEFAULT_SEED,
    skip_failures: bool = True,
) -> LigandBatch:
    """Prepare every molecule in `ligand_file`.

    Failures are logged and skipped rather than aborting, as specified: one
    unparseable SMILES in a 50,000-compound library must not lose the run.
    """
    deps.require("rdkit", reason="prepare ligands")
    from rdkit import Chem  # noqa: PLC0415
    from rdkit.Chem import Descriptors, rdMolDescriptors  # noqa: PLC0415

    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)

    batch = LigandBatch(pdbqt_backend="meeko")
    used_names: set[str] = set()

    for raw_mol, name in read_molecules(ligand_file):
        batch.n_inputs += 1
        smiles_in = ""

        try:
            mol = sanitise(raw_mol, name)
            smiles_in = Chem.MolToSmiles(mol)
        except LigandError as exc:
            batch.failures.append(
                LigandFailure(name=name, stage="parse", reason=str(exc))
            )
            log.warning("skipping %s: %s", name, exc)
            if not skip_failures:
                raise
            continue

        # Protonation states.
        if enumerate_states:
            try:
                protomers, protomer_backend = enumerate_protomers(
                    mol, ph=ph, max_states=max_protomers
                )
            except Exception as exc:
                log.warning(
                    "%s: protomer enumeration failed (%s); using the input "
                    "state",
                    name,
                    exc,
                )
                protomers, protomer_backend = [mol], "failed; input used"
        else:
            protomers, protomer_backend = [mol], "disabled"

        if batch.protomer_backend in {"none", ""}:
            batch.protomer_backend = protomer_backend

        # Stereoisomers, per protomer.
        states: list[tuple[object, str, bool]] = []
        for p_index, protomer in enumerate(protomers):
            if enumerate_stereo:
                isomers, was_enumerated = enumerate_stereoisomers(
                    protomer, max_isomers=max_stereoisomers
                )
            else:
                isomers, was_enumerated = [protomer], False

            for s_index, isomer in enumerate(isomers):
                parts = []
                if len(protomers) > 1:
                    parts.append(f"protomer {p_index + 1}/{len(protomers)}")
                if len(isomers) > 1:
                    parts.append(f"stereoisomer {s_index + 1}/{len(isomers)}")
                states.append((isomer, "; ".join(parts), was_enumerated))

        if len(states) > 1:
            log.debug(
                "%s expanded to %d state(s): %s",
                name,
                len(states),
                ", ".join(label or "base" for _m, label, _s in states),
            )

        for state_mol, variant, stereo_enumerated in states:
            # Unique, filesystem-safe, traceable filename.
            base = safe_filename(name)
            suffix = ""
            if variant:
                suffix = "_" + safe_filename(
                    variant.replace("/", "of").replace(" ", "")
                )
            stem = f"{base}{suffix}"
            counter = 2
            while stem in used_names:
                stem = f"{base}{suffix}_{counter}"
                counter += 1
            used_names.add(stem)

            state_name = name if not variant else f"{name} [{variant}]"

            try:
                embedded, energy = embed_and_minimise(
                    state_mol,
                    state_name,
                    n_attempts=n_embed_attempts,
                    minimise=minimise,
                    seed=seed,
                )
            except LigandError as exc:
                batch.failures.append(
                    LigandFailure(
                        name=state_name,
                        stage="embed",
                        reason=str(exc),
                        smiles=smiles_in,
                    )
                )
                log.warning("skipping %s: %s", state_name, exc)
                if not skip_failures:
                    raise
                continue
            except Exception as exc:
                batch.failures.append(
                    LigandFailure(
                        name=state_name,
                        stage="embed",
                        reason=f"{type(exc).__name__}: {exc}",
                        smiles=smiles_in,
                    )
                )
                log.warning("skipping %s: %s", state_name, exc)
                if not skip_failures:
                    raise
                continue

            try:
                pdbqt_path = to_pdbqt(
                    embedded, state_name, outdir / f"{stem}.pdbqt"
                )
            except LigandError as exc:
                batch.failures.append(
                    LigandFailure(
                        name=state_name,
                        stage="pdbqt",
                        reason=str(exc),
                        smiles=smiles_in,
                    )
                )
                log.warning("skipping %s: %s", state_name, exc)
                if not skip_failures:
                    raise
                continue

            warnings: list[str] = []
            n_rot = rdMolDescriptors.CalcNumRotatableBonds(embedded)
            if n_rot > defaults.ROTATABLE_BOND_WARN:
                warnings.append(
                    f"{n_rot} rotatable bonds: Vina's search may be "
                    "under-converged at default exhaustiveness. Raise "
                    "exhaustiveness or treat the score as a weak upper bound."
                )
            if stereo_enumerated:
                warnings.append(
                    "stereochemistry was not fully specified in the input and "
                    "was enumerated; confirm which isomer you intend"
                )

            prepared = PreparedLigand(
                name=state_name,
                parent_name=name,
                pdbqt_path=pdbqt_path,
                smiles=Chem.MolToSmiles(Chem.RemoveHs(embedded)),
                charge=Chem.GetFormalCharge(embedded),
                heavy_atoms=embedded.GetNumHeavyAtoms(),
                rotatable_bonds=n_rot,
                molecular_weight=Descriptors.MolWt(embedded),
                variant=variant,
                stereo_enumerated=stereo_enumerated,
                warnings=warnings,
                mmff_energy=energy,
            )
            batch.prepared.append(prepared)

    if batch.n_inputs == 0:
        raise LigandError(
            f"no molecules were read from {ligand_file}. Check the file "
            "format and contents."
        )

    log_decision(
        log,
        f"prepared {len(batch.prepared)} ligand state(s) from "
        f"{batch.n_inputs} input molecule(s)",
        f"{len(batch.failures)} failure(s) were skipped; protomer backend: "
        f"{batch.protomer_backend}",
    )

    if batch.failures:
        failure_log = outdir / "failed_ligands.tsv"
        failure_log.write_text(
            "name\tstage\treason\tsmiles\n"
            + "\n".join(
                f"{f.name}\t{f.stage}\t{f.reason}\t{f.smiles}"
                for f in batch.failures
            )
            + "\n"
        )
        log.info("failed ligands recorded in %s", failure_log)

    return batch
