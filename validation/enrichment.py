#!/usr/bin/env python3
"""Retrospective enrichment harness for vinakit.

This is a VALIDATION TOOL. It is deliberately not part of the vinakit package
and is not reachable from the `vinakit` CLI. Its job is to answer one question
about the shipped pipeline:

    When this protocol ranks a library by Vina affinity, does the ranking
    carry information about binding, or not?

Redocking (vinakit's `check_redock`) tests sampling and scoring on ONE ligand
against ONE known answer. That is necessary and not sufficient: a screen
depends entirely on the relative ordering of hundreds of compounds, and
nothing in a redock measures that. On the EGFR example run, redocking gave

    [PASS] redock-sampling: best of 8 mode(s) is 1.44 A from the crystal pose
    [FAIL] redock-scoring : mode 1 is 8.14 A from the crystal pose

-- Vina found the right pose and then ranked a wrong one first. That is
precisely the failure mode enrichment measures at scale.

WHY THIS IS NOT A vinakit SUBCOMMAND

A user running `vinakit screen` on a novel target has no actives to benchmark
with; if they had a confirmed active set they would mostly not need the
screen. Enrichment is something the toolkit's author runs once per target
class to decide whether the toolkit's own output is worth trusting there, and
the honest place for that is a validation harness whose numbers go in the
README -- not a subcommand that invites a user to benchmark on the handful of
actives they already know and then screen for more of the same.

STAGES, each resumable

    select    pick actives across scaffold clusters, property-match decoys
    prep      3D-embed and PDBQT both sets through vinakit.ligprep
    dock      dock everything through vinakit.docking with one fixed protocol
    analyse   metrics, null-model controls, ROC curve, report

Run `python3 enrichment.py all --help` for the whole sequence in one call.

THE CONTROL THAT MATTERS

`analyse` does not just score the Vina ranking. It scores the same compounds
ranked by heavy-atom count, molecular weight and cLogP alone -- rankings that
used no structure, no receptor and no docking. Vina's score grows with buried
contact surface, so if a size-only null reaches the same enrichment, the
docking contributed nothing and the apparent result is a property artefact of
the decoy set. This is the single easiest way for an enrichment number to be
wrong in the flattering direction, and it costs no extra docking to check.
"""

from __future__ import annotations

import argparse
import json
import math
import random
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional, Sequence

HERE = Path(__file__).resolve().parent
if str(HERE.parent) not in sys.path:
    sys.path.insert(0, str(HERE.parent))

import enrichment_metrics as em  # noqa: E402

# ---------------------------------------------------------------------------
# Property matching parameters
#
# These are the DUD-E matching properties. The tolerances are deliberately
# tighter than DUD-E's own binning, because DUD-E matched its decoys to all
# 542 EGFR actives at once; a 30-active subset is not matched to anything in
# particular, so the matching has to be redone against the chosen subset or
# the comparison is uncontrolled.
# ---------------------------------------------------------------------------

TOLERANCES = {
    "mw": 25.0,
    "clogp": 1.0,
    "rotb": 2,
    "hbd": 1,
    "hba": 2,
}
#: Net formal charge must match exactly. Vina has no electrostatic term, but
#: charge drives the protonation state and therefore the heavy-atom count and
#: the hydrogen-bond donor/acceptor pattern, which Vina does score.
MATCH_CHARGE_EXACTLY = True

#: A decoy more similar than this to ANY selected active is not a decoy; it
#: is an untested analogue that may well bind. ECFP4 Tanimoto.
MAX_DECOY_SIMILARITY = 0.25

DEFAULT_N_ACTIVES = 30
DEFAULT_DECOYS_PER_ACTIVE = 50


# ---------------------------------------------------------------------------
# Compound records
# ---------------------------------------------------------------------------


@dataclass
class Compound:
    name: str
    smiles: str
    label: int  # 1 active, 0 decoy
    mw: float = 0.0
    clogp: float = 0.0
    hbd: int = 0
    hba: int = 0
    rotb: int = 0
    charge: int = 0
    hac: int = 0
    tpsa: float = 0.0
    #: Index of the analogue-series cluster this active belongs to, or -1.
    cluster: int = -1
    #: Murcko scaffold SMILES if RDKit can produce one; informational only,
    #: and empty on RDKit builds where MurckoDecompose is broken (see
    #: `murcko_available`).
    scaffold: str = ""
    #: 1 / (number of selected actives in the same cluster).
    weight: float = 1.0
    #: Which active this decoy was matched to, for audit.
    matched_to: str = ""


def read_ism(path: Path, label: int, limit: Optional[int] = None) -> list[Compound]:
    """Read a DUD-E style .ism / .smi file: SMILES then identifiers.

    Identifiers are deduplicated, keeping the first occurrence. This is not
    defensive programming for its own sake: DUD-E's own EGFR decoy file
    contains 28 identifiers used twice, each time for a DIFFERENT structure
    (35,050 lines, 35,021 unique ids, zero repeated SMILES). Everything
    downstream is keyed by compound name -- the prepared-ligand manifests,
    the docking results, the selection record -- so a repeated identifier
    means one molecule silently overwrites another, and which one survives
    depends on dictionary ordering. In the first full run this cost exactly
    one compound (N=1529 rather than 1530) and the survivor was arbitrary.
    """
    out: list[Compound] = []
    seen: set[str] = set()
    dropped = 0
    with path.open() as fh:
        for line_no, line in enumerate(fh, 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split()
            smiles = parts[0]
            # DUD-E actives carry a ZINC id and a ChEMBL id; prefer the last
            # field, which is the stable public identifier.
            name = parts[-1] if len(parts) > 1 else f"{path.stem}_{line_no}"
            if name in seen:
                dropped += 1
                continue
            seen.add(name)
            out.append(Compound(name=name, smiles=smiles, label=label))
            if limit and len(out) >= limit:
                break
    if dropped:
        log_line = (
            f"  note: {dropped} line(s) in {path.name} reused an identifier "
            "already seen and were dropped; every stage downstream is keyed "
            "by compound name, so a repeated id would silently replace one "
            "molecule with another"
        )
        print(log_line)
    return out


def murcko_available() -> tuple[bool, str]:
    """Is RDKit's Murcko decomposition usable on this build?

    On RDKit 2026.09.2 in this environment `Chem.MurckoDecompose` raises
    ``RuntimeError: bad any cast`` for every molecule tested -- 200/200 of the
    DUD-E decoy sample, and every active. An earlier version of this harness
    wrapped the call in a bare ``except Exception`` and set the scaffold to
    the empty string on failure, which meant:

        - every compound landed in its own fallback cluster
        - the selector reported "542 clusters, largest 1 compound"
        - scaffold stratification silently did nothing, while printing
          output that looked like it had worked perfectly

    That is the whole reason analogue-series clustering here is done with
    Butina on ECFP4 rather than with Murcko scaffolds, and the reason this
    probe exists and is recorded in the manifest instead of being swallowed.
    """
    from rdkit import Chem, RDLogger
    from rdkit.Chem.Scaffolds import MurckoScaffold

    RDLogger.DisableLog("rdApp.*")
    probe = Chem.MolFromSmiles("c1ccccc1CC(=O)Nc1ccncc1")
    try:
        scaf = MurckoScaffold.GetScaffoldForMol(probe)
    except Exception as exc:  # noqa: BLE001
        return False, f"{type(exc).__name__}: {exc}"
    if scaf is None or scaf.GetNumAtoms() == 0:
        return False, "returned an empty scaffold for a molecule with 2 rings"
    return True, Chem.MolToSmiles(scaf)


def annotate(compounds: Sequence[Compound]) -> list[Compound]:
    """Fill in descriptors. Drops unparseable SMILES."""
    from rdkit import Chem, RDLogger
    from rdkit.Chem import Crippen, Descriptors, rdMolDescriptors

    RDLogger.DisableLog("rdApp.*")
    murcko_ok, _ = murcko_available()
    if murcko_ok:
        from rdkit.Chem.Scaffolds import MurckoScaffold

    kept: list[Compound] = []
    for c in compounds:
        mol = Chem.MolFromSmiles(c.smiles)
        if mol is None:
            continue
        c.mw = Descriptors.MolWt(mol)
        c.clogp = Crippen.MolLogP(mol)
        c.hbd = rdMolDescriptors.CalcNumHBD(mol)
        c.hba = rdMolDescriptors.CalcNumHBA(mol)
        c.rotb = rdMolDescriptors.CalcNumRotatableBonds(mol)
        c.charge = Chem.GetFormalCharge(mol)
        c.hac = mol.GetNumHeavyAtoms()
        c.tpsa = rdMolDescriptors.CalcTPSA(mol)
        if murcko_ok:
            scaf = MurckoScaffold.GetScaffoldForMol(mol)
            c.scaffold = Chem.MolToSmiles(scaf) if scaf.GetNumAtoms() else ""
        kept.append(c)
    return kept


# ---------------------------------------------------------------------------
# Scaffold clustering and active selection
# ---------------------------------------------------------------------------


#: Tanimoto DISTANCE cutoff for Butina clustering of the actives. 0.5 (i.e.
#: similarity 0.5) put the 542 DUD-E EGFR actives into 154 clusters with the
#: largest holding 41 compounds, 8% of the set -- a reasonable description of
#: "distinct chemotype". 0.4 fragments into 215 clusters (largest 6%), 0.6
#: merges into 99 (largest 17%).
BUTINA_CUTOFF = 0.5


def cluster_actives(
    compounds: Sequence[Compound], cutoff: float = BUTINA_CUTOFF
) -> list[list[Compound]]:
    """Group actives into analogue series by Butina clustering on ECFP4.

    Butina is a leader-follower algorithm: the compound with the most
    neighbours within the cutoff becomes a cluster centroid, those neighbours
    are assigned to it and removed, and the process repeats. It is
    deterministic and needs no cluster count up front, which is what makes it
    suitable here -- the number of chemotypes in an arbitrary active set is
    not known in advance.

    This replaces Murcko scaffold grouping, which is the conventional choice
    but is unusable on this RDKit build; see `murcko_available`.
    """
    from rdkit import DataStructs
    from rdkit.ML.Cluster import Butina

    fps = _fingerprints(compounds)
    usable = [i for i, fp in enumerate(fps) if fp is not None]
    if len(usable) < 2:
        return [[c] for c in compounds]

    dists: list[float] = []
    for pos in range(1, len(usable)):
        sims = DataStructs.BulkTanimotoSimilarity(
            fps[usable[pos]], [fps[usable[j]] for j in range(pos)]
        )
        dists.extend(1.0 - s for s in sims)

    raw = Butina.ClusterData(dists, len(usable), cutoff, isDistData=True)
    clusters: list[list[Compound]] = []
    for idx, members in enumerate(raw):
        group = [compounds[usable[m]] for m in members]
        for c in group:
            c.cluster = idx
        clusters.append(group)

    # Anything whose fingerprint failed becomes its own cluster rather than
    # being dropped.
    for i, fp in enumerate(fps):
        if fp is None:
            compounds[i].cluster = len(clusters)
            clusters.append([compounds[i]])

    n_single = sum(1 for c in clusters if len(c) == 1)
    if len(clusters) == len(compounds) and len(compounds) > 20:
        raise RuntimeError(
            f"clustering produced {len(clusters)} singleton clusters from "
            f"{len(compounds)} actives: every compound is its own chemotype, "
            "which means the similarity calculation is not working and "
            "scaffold stratification would do nothing. Refusing to continue "
            "with a benchmark whose analogue-bias control is inert."
        )
    if len(clusters) == 1 and len(compounds) > 20:
        raise RuntimeError(
            f"clustering collapsed all {len(compounds)} actives into one "
            f"cluster at cutoff {cutoff}: stratified selection is impossible. "
            "Lower the cutoff."
        )
    if n_single == len(clusters):
        raise RuntimeError(
            "every cluster is a singleton; see above"
        )
    return clusters


def select_actives(
    actives: Sequence[Compound],
    n: int,
    seed: int = 0,
    cutoff: float = BUTINA_CUTOFF,
) -> tuple[list[Compound], dict]:
    """Pick `n` actives spread as widely as possible over Murcko scaffolds.

    Analogue bias is the quiet killer of enrichment benchmarks. DUD-E's EGFR
    active set is dominated by 4-anilinoquinazolines: twenty close analogues
    of erlotinib are, for the purpose of measuring whether a scoring function
    generalises, close to one compound measured twenty times. A benchmark
    built by taking the first 30 actives in the file reports the score for
    recognising one chemotype and presents it as a target-level result.

    Selection is round-robin across clusters, largest first, so a 41-member
    series contributes one compound before it contributes a second. Each
    selected active also carries weight 1/(selected members of its cluster),
    so that even where a cluster does supply several, the scaffold-weighted
    metrics still count it once.
    """
    clusters = cluster_actives(actives, cutoff)
    rng = random.Random(seed)
    order = sorted(clusters, key=lambda g: (-len(g), g[0].name))
    for members in order:
        rng.shuffle(members)

    chosen: list[Compound] = []
    round_no = 0
    while len(chosen) < n:
        added = 0
        for members in order:
            if round_no < len(members):
                chosen.append(members[round_no])
                added += 1
                if len(chosen) >= n:
                    break
        if added == 0:
            break
        round_no += 1

    per_cluster: dict[int, int] = {}
    for c in chosen:
        per_cluster[c.cluster] = per_cluster.get(c.cluster, 0) + 1
    for c in chosen:
        c.weight = 1.0 / per_cluster[c.cluster]

    largest = max(len(g) for g in clusters)
    murcko_ok, murcko_note = murcko_available()
    stats = {
        "n_actives_available": len(actives),
        "clustering_method": f"Butina on ECFP4, Tanimoto cutoff {cutoff}",
        "murcko_scaffolds_usable": murcko_ok,
        "murcko_probe_result": murcko_note,
        "n_scaffold_clusters_available": len(clusters),
        "n_singleton_clusters": sum(1 for g in clusters if len(g) == 1),
        "largest_cluster": largest,
        "largest_cluster_fraction": largest / len(actives),
        "n_selected": len(chosen),
        "n_scaffolds_selected": len(per_cluster),
        "effective_actives_scaffold_weighted": sum(c.weight for c in chosen),
        "selected_from_distinct_clusters": len(per_cluster) == len(chosen),
    }
    return chosen, stats


# ---------------------------------------------------------------------------
# Property-matched decoy selection
# ---------------------------------------------------------------------------


def _fingerprints(compounds: Sequence[Compound]):
    from rdkit import Chem
    from rdkit.Chem import rdFingerprintGenerator

    gen = rdFingerprintGenerator.GetMorganGenerator(radius=2, fpSize=2048)
    fps = []
    for c in compounds:
        mol = Chem.MolFromSmiles(c.smiles)
        fps.append(gen.GetFingerprint(mol) if mol is not None else None)
    return fps


def _within(active: Compound, decoy: Compound, scale: float) -> bool:
    if MATCH_CHARGE_EXACTLY and active.charge != decoy.charge:
        return False
    return (
        abs(active.mw - decoy.mw) <= TOLERANCES["mw"] * scale
        and abs(active.clogp - decoy.clogp) <= TOLERANCES["clogp"] * scale
        and abs(active.rotb - decoy.rotb) <= TOLERANCES["rotb"] * scale
        and abs(active.hbd - decoy.hbd) <= TOLERANCES["hbd"] * scale
        and abs(active.hba - decoy.hba) <= TOLERANCES["hba"] * scale
    )


def match_decoys(
    actives: Sequence[Compound],
    pool: Sequence[Compound],
    per_active: int,
    *,
    seed: int = 0,
    max_similarity: float = MAX_DECOY_SIMILARITY,
) -> tuple[list[Compound], dict]:
    """Choose decoys property-matched to the SELECTED actives.

    Two failure directions, and the matching has to avoid both:

    Too loose and the benchmark measures nothing about the receptor. Vina's
    score is dominated by buried contact surface, so a set of large actives
    against a set of small decoys gives excellent enrichment from molecular
    weight alone. `analyse` reports a size-only null ranking precisely
    because this is so easy to do by accident.

    Too tight and the benchmark becomes unrepresentative in the other
    direction: DUD-E's decoys are matched so closely that models trained on
    it learn to recognise the decoy set rather than the target, and report
    numbers that collapse on a real library.

    This takes the middle course of matching on the six DUD-E properties
    while requiring ECFP4 Tanimoto below `max_similarity` to EVERY selected
    active -- not just the one being matched. A decoy that is dissimilar to
    its own active but a near-neighbour of another active in the set is still
    a likely binder sitting in the inactive class, which depresses measured
    enrichment for a reason that has nothing to do with the scoring function.
    """
    from rdkit import DataStructs

    rng = random.Random(seed)
    act_fps = _fingerprints(actives)
    pool_fps = _fingerprints(pool)

    pool_idx = list(range(len(pool)))
    rng.shuffle(pool_idx)
    used: set[int] = set()
    chosen: list[Compound] = []
    relaxations: dict[str, float] = {}
    shortfalls: dict[str, int] = {}
    rejected_similar = 0

    for a_i, active in enumerate(actives):
        got: list[Compound] = []
        scale = 1.0
        while len(got) < per_active and scale <= 4.0:
            for p_i in pool_idx:
                if len(got) >= per_active:
                    break
                if p_i in used:
                    continue
                cand = pool[p_i]
                if not _within(active, cand, scale):
                    continue
                fp = pool_fps[p_i]
                if fp is None:
                    continue
                too_close = False
                for other_fp in act_fps:
                    if other_fp is None:
                        continue
                    if (
                        DataStructs.TanimotoSimilarity(fp, other_fp)
                        >= max_similarity
                    ):
                        too_close = True
                        break
                if too_close:
                    rejected_similar += 1
                    continue
                cand.matched_to = active.name
                got.append(cand)
                used.add(p_i)
            if len(got) < per_active:
                scale *= 1.5
                relaxations[active.name] = scale
        if len(got) < per_active:
            shortfalls[active.name] = per_active - len(got)
        chosen.extend(got)

    stats = {
        "pool_size": len(pool),
        "requested_per_active": per_active,
        "n_decoys_chosen": len(chosen),
        "decoys_per_active_actual": len(chosen) / max(1, len(actives)),
        "n_actives_needing_relaxed_tolerances": len(relaxations),
        "max_relaxation_factor": max(relaxations.values()) if relaxations else 1.0,
        "n_actives_short_of_quota": len(shortfalls),
        "total_shortfall": sum(shortfalls.values()),
        "candidates_rejected_as_too_similar": rejected_similar,
        "max_similarity_threshold": max_similarity,
    }
    return chosen, stats


def matching_quality(
    actives: Sequence[Compound], decoys: Sequence[Compound]
) -> dict:
    """Can the two classes be separated by a property alone?

    A two-sample Kolmogorov-Smirnov test per matching property. A small
    p-value means actives and decoys are distinguishable on that property
    without any reference to the receptor, and therefore that some of the
    measured enrichment is attributable to it rather than to docking.

    This is reported, not enforced. Perfect matching is unattainable --
    charge is matched exactly, which constrains everything else -- and the
    useful output is a number saying how much slack is left, paired with the
    null-model rankings in `analyse` that say how much of it Vina exploited.
    """
    try:
        from scipy.stats import ks_2samp
    except ImportError:
        return {"error": "scipy unavailable; KS matching check skipped"}

    out: dict[str, dict] = {}
    for prop in ("mw", "clogp", "hbd", "hba", "rotb", "hac", "tpsa"):
        a = [getattr(c, prop) for c in actives]
        d = [getattr(c, prop) for c in decoys]
        res = ks_2samp(a, d)
        mean_a = sum(a) / len(a)
        mean_d = sum(d) / len(d)
        out[prop] = {
            "ks_statistic": float(res.statistic),
            "p_value": float(res.pvalue),
            "mean_active": mean_a,
            "mean_decoy": mean_d,
            "distinguishable_at_p05": bool(res.pvalue < 0.05),
        }
    return out


# ---------------------------------------------------------------------------
# Stage: select
# ---------------------------------------------------------------------------


def stage_select(args) -> None:
    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)

    print(f"reading actives  : {args.actives}")
    actives_all = annotate(read_ism(Path(args.actives), 1))
    print(f"reading decoys   : {args.decoys}")
    pool = annotate(read_ism(Path(args.decoys), 0, limit=args.pool_limit))
    print(
        f"  {len(actives_all)} actives parsed, {len(pool)} decoy pool members "
        "parsed"
    )

    murcko_ok, murcko_note = murcko_available()
    if not murcko_ok:
        print()
        print("  note: RDKit's Murcko decomposition is unusable on this build")
        print(f"        ({murcko_note})")
        print("        clustering actives with Butina on ECFP4 instead")

    chosen, sel_stats = select_actives(
        actives_all, args.n_actives, args.seed, args.cluster_cutoff
    )
    print()
    print(f"clustering method                   : "
          f"{sel_stats['clustering_method']}")
    print(f"analogue-series clusters            : "
          f"{sel_stats['n_scaffold_clusters_available']} over "
          f"{sel_stats['n_actives_available']} actives "
          f"({sel_stats['n_singleton_clusters']} singletons)")
    print(f"largest single series               : "
          f"{sel_stats['largest_cluster']} compounds "
          f"({100 * sel_stats['largest_cluster_fraction']:.0f}% of all actives)")
    print(f"selected                            : {len(chosen)} actives "
          f"from {sel_stats['n_scaffolds_selected']} distinct series")

    decoys, dec_stats = match_decoys(
        chosen, pool, args.decoys_per_active, seed=args.seed
    )
    print()
    print(f"decoys matched                      : {len(decoys)} "
          f"({dec_stats['decoys_per_active_actual']:.1f} per active)")
    print(f"rejected as too similar to an active: "
          f"{dec_stats['candidates_rejected_as_too_similar']}")
    if dec_stats["n_actives_short_of_quota"]:
        print(f"  WARNING: {dec_stats['n_actives_short_of_quota']} active(s) "
              f"could not be filled to quota even with tolerances relaxed "
              f"{dec_stats['max_relaxation_factor']:.1f}x")

    qc = matching_quality(chosen, decoys)
    print()
    print("matching quality (KS test, actives vs chosen decoys):")
    for prop, d in qc.items():
        if not isinstance(d, dict) or "ks_statistic" not in d:
            continue
        flag = "  <-- distinguishable" if d["distinguishable_at_p05"] else ""
        print(
            f"  {prop:6s} D={d['ks_statistic']:.3f} p={d['p_value']:.3g}   "
            f"mean {d['mean_active']:8.2f} vs {d['mean_decoy']:8.2f}{flag}"
        )

    act_smi = outdir / "actives.smi"
    dec_smi = outdir / "decoys.smi"
    with act_smi.open("w") as fh:
        for c in chosen:
            fh.write(f"{c.smiles}\t{c.name}\n")
    with dec_smi.open("w") as fh:
        for c in decoys:
            fh.write(f"{c.smiles}\t{c.name}\n")

    manifest = {
        "created": time.strftime("%Y-%m-%d %H:%M:%S"),
        "actives_source": str(args.actives),
        "decoys_source": str(args.decoys),
        "seed": args.seed,
        "selection": sel_stats,
        "decoy_matching": dec_stats,
        "matching_quality": qc,
        "tolerances": TOLERANCES,
        "match_charge_exactly": MATCH_CHARGE_EXACTLY,
        "compounds": [asdict(c) for c in chosen + decoys],
    }
    (outdir / "selection.json").write_text(json.dumps(manifest, indent=2))
    print()
    print(f"wrote {act_smi}")
    print(f"wrote {dec_smi}")
    print(f"wrote {outdir / 'selection.json'}")


# ---------------------------------------------------------------------------
# Stage: prep
# ---------------------------------------------------------------------------


def _prep_chunk(payload: tuple[str, str, float, bool, int]) -> dict:
    """Prepare one chunk of a library in a child process.

    Module-level so it is picklable. Each chunk writes into its own directory
    and returns a manifest fragment, which the parent merges.
    """
    smi_path, out_path, ph, enumerate_states, seed = payload
    from vinakit import ligprep

    batch = ligprep.prepare_library(
        Path(smi_path),
        Path(out_path),
        ph=ph,
        enumerate_states=enumerate_states,
        enumerate_stereo=enumerate_states,
        minimise=True,
        seed=seed,
    )
    return {
        "prepared": {
            p.name: {
                "parent": p.parent_name,
                "pdbqt": str(p.pdbqt_path),
                "smiles": p.smiles,
                "hac": p.heavy_atoms,
                "mw": p.molecular_weight,
                "charge": p.charge,
                "rotb": p.rotatable_bonds,
                "variant": p.variant,
            }
            for p in batch.prepared
        },
        "failures": [asdict(f) for f in batch.failures],
        "n_inputs": batch.n_inputs,
        "pdbqt_backend": batch.pdbqt_backend,
    }


def stage_prep(args) -> None:
    """Prepare both sets, parallelised across chunks.

    `vinakit.ligprep.prepare_library` is single-threaded by design -- in the
    production pipeline, preparing a library is dwarfed by docking it, and a
    serial loop keeps failure reporting in input order. Measured on this
    benchmark set that assumption does not hold: the 30 EGFR actives prepared
    at about 1 s each (rigid quinazolines), but the flexible ZINC decoys took
    nearer 7 s each, since the cost is ten ETKDGv3 conformers and an MMFF
    minimisation per molecule and both scale with rotatable bonds. 1,500
    decoys serially is close to three hours.

    Chunking here rather than threading inside vinakit keeps the production
    code path untouched: each child calls the same `prepare_library` on a
    slice of the input, so what is being benchmarked is still exactly what
    ships.
    """
    import multiprocessing as mp
    import os
    import shutil

    from vinakit.logging_setup import setup_logging

    outdir = Path(args.outdir)
    setup_logging(outdir / "logs" / f"prep{_shard_tag(args)}.log", verbose=False)
    jobs = args.jobs or (os.cpu_count() or 1)

    for which in ("actives", "decoys"):
        smi = outdir / f"{which}.smi"
        if not smi.exists():
            raise SystemExit(f"{smi} missing; run the select stage first")

        lines = [l for l in smi.read_text().splitlines() if l.strip()]
        if args.n_shards > 1:
            total = len(lines)
            lines = lines[args.shard :: args.n_shards]
            print(
                f"shard {args.shard + 1}/{args.n_shards}: {len(lines)} of "
                f"{total} {which}"
            )
        n_chunks = max(1, min(jobs, len(lines)))
        chunk_dir = outdir / "ligands" / f"_{which}_chunks{_shard_tag(args)}"
        if chunk_dir.exists():
            shutil.rmtree(chunk_dir)
        chunk_dir.mkdir(parents=True, exist_ok=True)

        if not lines:
            print(f"  nothing to prepare for {which} in this shard")
            (outdir / f"prepared_{which}{_shard_tag(args)}.json").write_text(
                json.dumps(
                    {"prepared": {}, "failures": [], "n_inputs": 0,
                     "pdbqt_backend": "", "prep_seconds": 0.0, "n_chunks": 0},
                    indent=2,
                )
            )
            continue

        payloads = []
        for i in range(n_chunks):
            part = lines[i::n_chunks]
            if not part:
                continue
            cs = chunk_dir / f"chunk{i}.smi"
            cs.write_text("\n".join(part) + "\n")
            payloads.append(
                (
                    str(cs),
                    str(chunk_dir / f"out{i}"),
                    args.ph,
                    args.enumerate_states,
                    args.seed,
                )
            )

        print(
            f"preparing {which}: {len(lines)} molecules in {len(payloads)} "
            f"chunk(s) across {n_chunks} process(es)"
        )
        t0 = time.time()
        ctx = mp.get_context("spawn")
        if len(payloads) == 1:
            fragments = [_prep_chunk(payloads[0])]
        else:
            with ctx.Pool(len(payloads)) as pool:
                fragments = pool.map(_prep_chunk, payloads)
        elapsed = time.time() - t0

        merged: dict[str, dict] = {}
        failures: list[dict] = []
        n_inputs = 0
        backend = ""
        collisions: list[str] = []
        for frag in fragments:
            for name, rec in frag["prepared"].items():
                if name in merged:
                    collisions.append(name)
                    continue
                merged[name] = rec
            failures.extend(frag["failures"])
            n_inputs += frag["n_inputs"]
            backend = backend or frag["pdbqt_backend"]

        print(
            f"  {len(merged)}/{n_inputs} prepared in {elapsed / 60:.1f} min "
            f"({elapsed / max(1, n_inputs):.2f} s per molecule, "
            f"{len(failures)} failure(s))"
        )
        if collisions:
            print(
                f"  WARNING {len(collisions)} duplicate compound name(s) "
                f"across chunks were dropped: {collisions[:5]}"
            )
        if failures:
            by_stage: dict[str, int] = {}
            for f in failures:
                by_stage[f["stage"]] = by_stage.get(f["stage"], 0) + 1
            print(f"  failures by stage: {by_stage}")

        out_json = outdir / f"prepared_{which}{_shard_tag(args)}.json"
        out_json.write_text(
            json.dumps(
                {
                    "prepared": merged,
                    "failures": failures,
                    "n_inputs": n_inputs,
                    "pdbqt_backend": backend,
                    "prep_seconds": elapsed,
                    "n_chunks": len(payloads),
                },
                indent=2,
            )
        )
        print(f"  wrote {out_json}")


# ---------------------------------------------------------------------------
# Stage: dock
# ---------------------------------------------------------------------------


def _shard_tag(args) -> str:
    """Filename suffix for a shard, empty when not sharding.

    Sharding exists so the benchmark can run on CI runners instead of a
    laptop. Docking is embarrassingly parallel across ligands, so N runners
    each preparing and docking every Nth compound finish in 1/N the wall
    clock; `analyse` then merges whatever shard files it finds. Selection is
    deliberately NOT sharded -- it picks actives across the whole clustered
    active set and matches decoys against the whole chosen subset, so it must
    see everything and run exactly once.
    """
    n = getattr(args, "n_shards", 1) or 1
    if n <= 1:
        return ""
    return f".shard{getattr(args, 'shard', 0)}of{n}"


def _shard_files(outdir: Path, stem: str) -> list[Path]:
    """Every file for `stem`, sharded or not, sorted for reproducibility."""
    found = sorted(outdir.glob(f"{stem}.shard*of*.json"))
    plain = outdir / f"{stem}.json"
    if plain.exists():
        found.append(plain)
    return found


def read_vina_conf(path: Path) -> dict:
    """Parse the box out of a vinakit-written vina.conf."""
    vals: dict[str, float] = {}
    for line in path.read_text().splitlines():
        line = line.split("#")[0].strip()
        if "=" not in line:
            continue
        key, _, raw = line.partition("=")
        key = key.strip()
        raw = raw.strip()
        try:
            vals[key] = float(raw)
        except ValueError:
            vals[key] = raw  # type: ignore[assignment]
    return vals


def stage_dock(args) -> None:
    from vinakit import docking
    from vinakit.gridbox import GridBox, box_min_for_library
    from vinakit.logging_setup import setup_logging

    outdir = Path(args.outdir)
    setup_logging(outdir / "logs" / "dock.log", verbose=False)

    conf_path = Path(args.vina_conf).resolve()
    conf = read_vina_conf(conf_path)

    # A receptor path inside a vina.conf is written relative to wherever the
    # production run was launched from, not to wherever this harness is being
    # run from. Resolving it against the config's own directory is the only
    # interpretation that works when the benchmark runs out of validation/ or
    # on a CI runner.
    if args.receptor:
        receptor = Path(args.receptor).resolve()
    elif "receptor" in conf:
        raw = Path(str(conf["receptor"]))
        receptor = raw if raw.is_absolute() else (conf_path.parent / raw)
        if not receptor.exists():
            # Production configs name the receptor relative to the project
            # root, which is the config's parent's parent for a run directory.
            alt = conf_path.parent.parent / raw
            if alt.exists():
                receptor = alt
        receptor = receptor.resolve()
    else:
        raise SystemExit(
            f"{conf_path} names no receptor; pass --receptor explicitly"
        )
    if not receptor.exists():
        raise SystemExit(
            f"receptor not found: {receptor}\n"
            f"  (from '{conf.get('receptor')}' in {conf_path})"
        )
    print(f"receptor: {receptor}")

    box = GridBox(
        center=(conf["center_x"], conf["center_y"], conf["center_z"]),
        size=(conf["size_x"], conf["size_y"], conf["size_z"]),
        source="loaded from vina.conf",
        detail=f"copied verbatim from {args.vina_conf}",
    )
    print("box, taken unchanged from the production run:")
    for line in box.summary_lines():
        print("  " + line)

    ligands: list[tuple[str, Path]] = []
    for which in ("actives", "decoys"):
        man_path = outdir / f"prepared_{which}{_shard_tag(args)}.json"
        if not man_path.exists():
            raise SystemExit(
                f"{man_path} missing; run the prep stage for this shard first"
            )
        man = json.loads(man_path.read_text())
        for name, rec in man["prepared"].items():
            ligands.append((name, Path(rec["pdbqt"])))
    if args.n_shards > 1:
        print(f"\nshard {args.shard + 1}/{args.n_shards}")
    print(f"{len(ligands)} ligand states to dock")
    if not ligands:
        raise SystemExit("no prepared ligands found for this shard")

    needed, why = box_min_for_library([p for _, p in ligands])
    smallest_edge = min(box.size)
    if needed > smallest_edge:
        print(
            f"\n  WARNING: the library needs a {needed:.1f} A minimum edge "
            f"({why}) but the box's smallest edge is {smallest_edge:.1f} A. "
            "Poses of the largest compounds may be clipped at a box face, "
            "which Vina does not report as an error."
        )
    else:
        print(f"  box fits the library (needs {needed:.1f} A, has "
              f"{smallest_edge:.1f} A)")

    exhaustiveness = args.exhaustiveness or int(
        conf.get("exhaustiveness", box.recommended_exhaustiveness)
    )
    print(
        f"\nprotocol: exhaustiveness {exhaustiveness}, "
        f"num_modes {args.num_modes}, seed {args.seed}, "
        f"{args.workers} worker(s) x 1 CPU"
    )
    print(
        "  identical for actives and decoys, which is the only thing that "
        "makes the comparison meaningful"
    )

    t0 = time.time()
    results = docking.dock_many(
        receptor,
        ligands,
        box,
        outdir / "docked",
        exhaustiveness=exhaustiveness,
        num_modes=args.num_modes,
        seed=args.seed,
        cpu_per_job=1,
        n_workers=args.workers,
        timeout=args.timeout,
        progress=True,
    )
    elapsed = time.time() - t0

    payload = {
        "exhaustiveness": exhaustiveness,
        "num_modes": args.num_modes,
        "seed": args.seed,
        "box": {"center": list(box.center), "size": list(box.size)},
        # Recorded as the name only: the absolute path differs between a
        # laptop and a CI runner, and the shard-consistency check in
        # `_collect` compares this field across shards.
        "receptor": receptor.name,
        "elapsed_s": elapsed,
        "results": [
            {
                "name": r.ligand_name,
                "ok": r.ok,
                "error": r.error,
                "affinity": r.best_affinity,
                "modes": [p.affinity for p in r.poses],
                "runtime_s": r.runtime,
            }
            for r in results
        ],
    }
    out_json = outdir / f"docking_results{_shard_tag(args)}.json"
    out_json.write_text(json.dumps(payload, indent=2))
    n_ok = sum(1 for r in results if r.ok and r.best_affinity is not None)
    print(
        f"\n{n_ok}/{len(results)} docked in {elapsed / 60:.1f} min "
        f"({elapsed / max(1, len(results)):.1f} s per ligand)"
    )
    print(f"wrote {out_json}")


# ---------------------------------------------------------------------------
# Stage: analyse
# ---------------------------------------------------------------------------


@dataclass
class Ranked:
    """One compound's benchmark row."""

    compound: str
    label: int
    affinity: float
    hac: int
    mw: float
    clogp: float
    weight: float = 1.0
    cluster: int = -1

    @property
    def le(self) -> float:
        return -self.affinity / self.hac if self.hac else float("nan")

    @property
    def sile(self) -> float:
        return -self.affinity / (self.hac**0.3) if self.hac else float("nan")


def _collect(outdir: Path) -> tuple[list[Ranked], dict]:
    sel = json.loads((outdir / "selection.json").read_text())

    dock_files = _shard_files(outdir, "docking_results")
    if not dock_files:
        raise SystemExit(
            f"no docking_results*.json under {outdir}; run the dock stage, or "
            "download the shard artifacts, first"
        )
    dock_shards = [json.loads(p.read_text()) for p in dock_files]
    dock = dock_shards[0]

    # Every shard must have used the same protocol, or the scores are not
    # comparable and the whole ranking is meaningless. This is the one thing
    # that can silently go wrong when a benchmark is split across machines.
    for other, path in zip(dock_shards[1:], dock_files[1:]):
        for key in ("exhaustiveness", "num_modes", "seed", "box", "receptor"):
            if other.get(key) != dock.get(key):
                raise SystemExit(
                    f"shard {path.name} used {key}={other.get(key)!r} but "
                    f"{dock_files[0].name} used {dock.get(key)!r}. Scores "
                    "from different protocols cannot be ranked against each "
                    "other; re-run the shards with identical settings."
                )

    by_name = {c["name"]: c for c in sel["compounds"]}
    prepared: dict[str, dict] = {}
    for which in ("actives", "decoys"):
        paths = _shard_files(outdir, f"prepared_{which}")
        if not paths:
            raise SystemExit(f"no prepared_{which}*.json under {outdir}")
        for p in paths:
            prepared.update(json.loads(p.read_text())["prepared"])

    # Best state per parent compound: the production pipeline may enumerate
    # protomers, and a compound is one entry in a screen regardless.
    best: dict[str, tuple[float, str]] = {}
    failures: list[str] = []
    seen: set[str] = set()
    duplicates: list[str] = []
    for shard in dock_shards:
        for rec in shard["results"]:
            if rec["name"] in seen:
                duplicates.append(rec["name"])
                continue
            seen.add(rec["name"])
            if not rec["ok"] or rec["affinity"] is None:
                failures.append(rec["name"])
                continue
            parent = prepared.get(rec["name"], {}).get("parent", rec["name"])
            aff = float(rec["affinity"])
            if parent not in best or aff < best[parent][0]:
                best[parent] = (aff, rec["name"])

    rows: list[Ranked] = []
    missing: list[str] = []
    for name, (aff, state) in best.items():
        meta = by_name.get(name)
        if meta is None:
            missing.append(name)
            continue
        rows.append(
            Ranked(
                compound=name,
                label=int(meta["label"]),
                affinity=aff,
                hac=int(prepared.get(state, {}).get("hac") or meta["hac"]),
                mw=float(meta["mw"]),
                clogp=float(meta["clogp"]),
                weight=float(meta.get("weight", 1.0)),
                cluster=int(meta.get("cluster", -1)),
            )
        )

    # Did every selected compound make it all the way through?
    expected = {c["name"] for c in sel["compounds"]}
    ranked = {r.compound for r in rows}
    lost = sorted(expected - ranked)

    info = {
        "n_rows": len(rows),
        "n_actives": sum(1 for r in rows if r.label),
        "n_decoys": sum(1 for r in rows if not r.label),
        "n_shards": len(dock_files),
        "shard_files": [p.name for p in dock_files],
        "docking_failures": len(failures),
        "failed_names": failures[:20],
        "unmatched_names": missing[:20],
        "duplicate_results_dropped": len(duplicates),
        "n_selected_but_not_ranked": len(lost),
        "lost_names": lost[:20],
        "attrition_pct": 100 * len(lost) / max(1, len(expected)),
        "total_docking_seconds": sum(s.get("elapsed_s", 0) for s in dock_shards),
        "protocol": {
            k: dock[k] for k in ("exhaustiveness", "num_modes", "seed", "box")
        },
        "selection": sel["selection"],
        "decoy_matching": sel["decoy_matching"],
        "matching_quality": sel["matching_quality"],
    }
    return rows, info


def _panel(label: str, rows: Sequence[Ranked], key, *, seed: int,
           n_resamples: int, weighted: bool = False) -> em.MetricSet:
    scores = [key(r) for r in rows]
    labels = [r.label for r in rows]
    weights = [r.weight if r.label else 1.0 for r in rows] if weighted else None
    return em.metric_set(
        label, scores, labels, weights=weights, n_resamples=n_resamples,
        seed=seed,
    )


def stage_analyse(args) -> None:
    outdir = Path(args.outdir)
    rows, info = _collect(outdir)
    if info["n_actives"] == 0 or info["n_decoys"] == 0:
        raise SystemExit(
            f"cannot analyse: {info['n_actives']} actives and "
            f"{info['n_decoys']} decoys survived docking"
        )

    nres = args.n_resamples
    panels: list[em.MetricSet] = []

    # The thing being tested.
    panels.append(
        _panel("Vina affinity", rows, lambda r: -r.affinity, seed=1,
               n_resamples=nres, weighted=True)
    )
    # Alternative rankings of the same docked results.
    panels.append(
        _panel("Ligand efficiency (-dG/HAC)", rows, lambda r: r.le, seed=2,
               n_resamples=nres)
    )
    panels.append(
        _panel("Size-independent LE (-dG/HAC^0.3)", rows, lambda r: r.sile,
               seed=3, n_resamples=nres)
    )
    # NULL MODELS: no receptor, no docking, no structure. If any of these
    # matches the Vina panel, the docking added nothing.
    panels.append(
        _panel("NULL: heavy-atom count alone", rows, lambda r: float(r.hac),
               seed=4, n_resamples=nres)
    )
    panels.append(
        _panel("NULL: molecular weight alone", rows, lambda r: r.mw, seed=5,
               n_resamples=nres)
    )
    panels.append(
        _panel("NULL: cLogP alone", rows, lambda r: r.clogp, seed=6,
               n_resamples=nres)
    )

    report = _format_report(panels, rows, info, args)
    (outdir / "enrichment_report.txt").write_text(report)
    print(report)
    print(f"\nwrote {outdir / 'enrichment_report.txt'}")

    _write_csv(outdir / "enrichment_ranking.csv", rows)
    print(f"wrote {outdir / 'enrichment_ranking.csv'}")

    if not args.no_plot:
        try:
            path = _plot_roc(outdir / "enrichment_roc.png", rows)
            print(f"wrote {path}")
        except Exception as exc:  # noqa: BLE001
            print(f"  (ROC plot skipped: {type(exc).__name__}: {exc})")

    (outdir / "enrichment_metrics.json").write_text(
        json.dumps(
            {
                "info": info,
                "panels": [
                    {
                        "label": p.label,
                        "n": p.n,
                        "n_active": p.n_active,
                        "auc": p.auc.point,
                        "auc_ci": [p.auc.low, p.auc.high],
                        "auc_scaffold_weighted": p.auc_weighted,
                        "bedroc": p.bedroc.point,
                        "bedroc_ci": [p.bedroc.low, p.bedroc.high],
                        "bedroc_random_baseline": p.bedroc_detail.random_baseline,
                        "ef": {
                            f"{100 * f:g}%": {
                                "value": p.efs[f].ef,
                                "ci": [p.ef_ci[f].low, p.ef_ci[f].high],
                                "n_top": p.efs[f].n_top,
                                "actives_in_top": p.efs[f].actives_in_top,
                                "ceiling": p.efs[f].ef_max,
                            }
                            for f in sorted(p.efs)
                        },
                    }
                    for p in panels
                ],
            },
            indent=2,
        )
    )
    print(f"wrote {outdir / 'enrichment_metrics.json'}")


def _write_csv(path: Path, rows: Sequence[Ranked]) -> None:
    import csv

    ordered = sorted(rows, key=lambda r: r.affinity)
    with path.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow([
            "rank", "compound", "class", "affinity_kcal_mol", "heavy_atoms",
            "mw", "clogp", "LE", "sLE", "series_weight", "series_cluster",
        ])
        for i, r in enumerate(ordered, 1):
            w.writerow([
                i, r.compound, "active" if r.label else "decoy",
                f"{r.affinity:.3f}", r.hac, f"{r.mw:.2f}", f"{r.clogp:.3f}",
                f"{r.le:.4f}", f"{r.sile:.4f}", f"{r.weight:.4f}",
                r.cluster if r.label else "",
            ])


def size_diagnostic(rows: Sequence[Ranked]) -> dict:
    """Is the ranking a size ranking wearing a scoring function's clothes?

    THE NULL MODELS ALONE DO NOT ANSWER THIS, and discovering that was the
    most useful thing the first full benchmark produced.

    The null rankings ask: "does heavy-atom count separate actives from
    decoys?" On a properly property-matched set the answer is no, by
    construction -- DUD-E matches decoys to actives on size, so the two
    classes have the same size distribution and a size-only ranking scores
    at chance. The HAC null duly came back at AUC 0.515.

    That is the wrong question. The right one is: "does Vina's ranking BEHAVE
    like a size ranking?" On the first full run it emphatically did --
    affinity against heavy-atom count gave Pearson r = -0.42 over 1,529
    compounds (p = 1e-66), and the top 1% of the ranking averaged 36.2 heavy
    atoms against 30.8 for the set.

    Those two facts together explain a result that otherwise looks
    mysterious. If the top of the ranking is reserved for the largest
    molecules, and the library holds roughly fifty times more large decoys
    than large actives (because the sets are size-matched), then the top
    slice is necessarily almost all decoys -- at close to the base rate --
    no matter how well the function scores binding. Global AUC can stay
    respectable while early enrichment collapses, which is precisely the
    pattern observed.

    So a size-matched decoy set defeats the size-only null while leaving the
    scoring function's size bias completely intact. This diagnostic reports
    the bias directly instead of inferring it.
    """
    try:
        from scipy.stats import pearsonr, spearmanr
    except ImportError:
        return {"error": "scipy unavailable; size diagnostic skipped"}

    ordered = sorted(rows, key=lambda r: r.affinity)
    aff = [r.affinity for r in ordered]
    hac = [float(r.hac) for r in ordered]
    if len({*hac}) < 2:
        return {"error": "every compound has the same heavy-atom count"}

    pr = pearsonr(hac, aff)
    sr = spearmanr(hac, aff)
    n = len(ordered)
    overall_hac = sum(hac) / n

    slices: dict[str, dict] = {}
    for frac in (0.01, 0.02, 0.05, 0.10, 0.25):
        k = max(1, math.ceil(frac * n))
        sl = ordered[:k]
        slices[f"{100 * frac:g}%"] = {
            "n": k,
            "mean_hac": sum(r.hac for r in sl) / k,
            "mean_affinity": sum(r.affinity for r in sl) / k,
            "hac_excess": sum(r.hac for r in sl) / k - overall_hac,
        }

    # How many of the biggest compounds are active, against the base rate?
    big_cut = sorted((r.hac for r in rows), reverse=True)[max(0, n // 4 - 1)]
    big = [r for r in rows if r.hac >= big_cut]
    big_active = sum(1 for r in big if r.label)
    base_rate = sum(1 for r in rows if r.label) / n

    return {
        "pearson_r_hac_vs_affinity": float(pr.statistic),
        "pearson_p": float(pr.pvalue),
        "spearman_r_hac_vs_affinity": float(sr.statistic),
        "overall_mean_hac": overall_hac,
        "slices": slices,
        "largest_quartile_hac_cutoff": big_cut,
        "largest_quartile_n": len(big),
        "largest_quartile_active_fraction": big_active / max(1, len(big)),
        "base_rate": base_rate,
    }


def _format_report(
    panels: Sequence[em.MetricSet], rows: Sequence[Ranked], info: dict, args
) -> str:
    L: list[str] = []
    A = L.append
    A("=" * 78)
    A("RETROSPECTIVE ENRICHMENT -- vinakit validation harness")
    A("=" * 78)
    A("")
    A(f"generated      : {time.strftime('%Y-%m-%d %H:%M:%S')}")
    A(f"compounds      : {info['n_rows']} "
      f"({info['n_actives']} active, {info['n_decoys']} decoy)")
    if info["n_shards"] > 1:
        A(f"shards         : {info['n_shards']}, protocol verified identical "
          f"across all of them")
    A(f"docking CPU    : {info['total_docking_seconds'] / 3600:.2f} core-hours")
    if info["docking_failures"]:
        A(f"docking failed : {info['docking_failures']} ligand(s), excluded")
    if info["duplicate_results_dropped"]:
        A(f"duplicates     : {info['duplicate_results_dropped']} result(s) "
          "appeared in more than one shard and were counted once")
    if info["n_selected_but_not_ranked"]:
        A(f"ATTRITION      : {info['n_selected_but_not_ranked']} of the "
          f"selected compounds never reached the ranking "
          f"({info['attrition_pct']:.1f}%), lost in preparation or docking. "
          "If attrition is class-correlated it biases every metric below.")
    p = info["protocol"]
    A(f"protocol       : exhaustiveness {p['exhaustiveness']}, "
      f"num_modes {p['num_modes']}, seed {p['seed']}")
    A(f"box            : centre "
      f"{', '.join(f'{v:.2f}' for v in p['box']['center'])}  size "
      f"{', '.join(f'{v:.1f}' for v in p['box']['size'])}")
    A("")
    sel = info["selection"]
    A("ACTIVE SET")
    A(f"  scaffold clusters available : "
      f"{sel['n_scaffold_clusters_available']} over "
      f"{sel['n_actives_available']} actives")
    A(f"  largest single cluster      : {sel['largest_cluster']} compounds "
      f"({100 * sel['largest_cluster_fraction']:.0f}% of the active set)")
    A(f"  selected                    : {sel['n_selected']} actives over "
      f"{sel['n_scaffolds_selected']} scaffolds")
    A("")
    dm = info["decoy_matching"]
    A("DECOY SET")
    A(f"  property-matched from a pool of {dm['pool_size']}, "
      f"{dm['decoys_per_active_actual']:.1f} per active")
    A(f"  rejected as too similar to an active (ECFP4 Tanimoto >= "
      f"{dm['max_similarity_threshold']}) : "
      f"{dm['candidates_rejected_as_too_similar']}")
    if dm["n_actives_short_of_quota"]:
        A(f"  WARNING {dm['n_actives_short_of_quota']} active(s) short of "
          f"quota; tolerances relaxed up to "
          f"{dm['max_relaxation_factor']:.1f}x")
    A("")
    A("  residual property separation (KS test, actives vs decoys):")
    for prop, d in info["matching_quality"].items():
        if not isinstance(d, dict) or "ks_statistic" not in d:
            continue
        flag = "   <-- still separable" if d["distinguishable_at_p05"] else ""
        A(f"    {prop:6s} D={d['ks_statistic']:.3f} p={d['p_value']:.3g}  "
          f"mean {d['mean_active']:8.2f} vs {d['mean_decoy']:8.2f}{flag}")
    A("")
    A("=" * 78)
    A("RESULTS")
    A("=" * 78)
    for panel in panels:
        A("")
        for line in panel.lines():
            A(line)

    # Is the ranking a size ranking? The null models cannot answer this on a
    # size-matched set; see `size_diagnostic`.
    sd = size_diagnostic(rows)
    if "error" not in sd:
        A("")
        A("=" * 78)
        A("IS THE RANKING A SIZE RANKING?")
        A("=" * 78)
        A("")
        A(f"affinity vs heavy-atom count : Pearson r = "
          f"{sd['pearson_r_hac_vs_affinity']:+.3f} "
          f"(p = {sd['pearson_p']:.2e}), Spearman "
          f"{sd['spearman_r_hac_vs_affinity']:+.3f}")
        A("  a negative r means more atoms gives a more favourable score")
        A("")
        A(f"  {'slice':>10}  {'n':>5}  {'mean HAC':>9}  {'vs set':>7}  "
          f"{'mean affinity':>14}")
        for key, s in sd["slices"].items():
            A(f"  top {key:>6}  {s['n']:5d}  {s['mean_hac']:9.1f}  "
              f"{s['hac_excess']:+7.1f}  {s['mean_affinity']:14.3f}")
        A(f"  {'whole set':>10}  {len(rows):5d}  "
          f"{sd['overall_mean_hac']:9.1f}  {0.0:+7.1f}")
        A("")
        A(f"of the largest quartile ({sd['largest_quartile_n']} compounds, "
          f"HAC >= {sd['largest_quartile_hac_cutoff']:.0f}), "
          f"{100 * sd['largest_quartile_active_fraction']:.1f}% are active, "
          f"against a base rate of {100 * sd['base_rate']:.1f}%")
        A("")
        if abs(sd["pearson_r_hac_vs_affinity"]) > 0.3:
            A("READ THIS BEFORE THE VERDICT. The score is substantially")
            A("driven by molecular size, and the top of the ranking is")
            A("systematically larger than the library. The size-only NULL")
            A("ranking cannot detect this and will sit at chance, because")
            A("the decoys were size-matched to the actives on purpose: size")
            A("genuinely does not separate the two classes here.")
            A("")
            A("The consequence is still severe. If the top slice is reserved")
            A("for the biggest molecules, and size-matching means the library")
            A("holds ~50x more big decoys than big actives, then the top")
            A("slice sits near the base rate however well the function")
            A("scores binding. That produces a respectable global AUC with")
            A("no early enrichment -- not because the function is blind, but")
            A("because a size term is spending the top of the list.")

    # The verdict, which is the only part most readers need.
    vina = panels[0]
    nulls = [p for p in panels if p.label.startswith("NULL")]
    best_null = max(nulls, key=lambda p: p.bedroc.point)
    ef1 = vina.efs.get(0.01)
    null_ef1 = best_null.efs.get(0.01)

    A("")
    A("=" * 78)
    A("VERDICT")
    A("=" * 78)
    A("")
    bd = vina.bedroc_detail
    A(f"Vina ranking      BEDROC {vina.bedroc.point:.3f} "
      f"[{vina.bedroc.low:.3f}, {vina.bedroc.high:.3f}]  against a random "
      f"baseline of {bd.random_baseline:.3f}")
    A(f"Best null ranking BEDROC {best_null.bedroc.point:.3f} "
      f"[{best_null.bedroc.low:.3f}, {best_null.bedroc.high:.3f}]  "
      f"({best_null.label})")
    if ef1 and null_ef1:
        A(f"Vina EF1%         {ef1.ef:.1f}   (ceiling {ef1.ef_max:.0f})")
        A(f"Best null EF1%    {null_ef1.ef:.1f}")
        # EF at a small top slice is close to information-free, and a reader
        # who takes EF1% = 0 as damning is over-reading it. With 30 actives
        # in 1,529 compounds a random ranking leaves the top 1% empty of
        # actives about 73% of the time: zero is the MODAL random outcome,
        # not evidence of failure. State the null distribution next to it.
        n_tot, n_act = vina.n, vina.n_active
        k = ef1.n_top
        p_zero = 1.0
        for i in range(k):
            denom = n_tot - i
            if denom <= 0:
                break
            p_zero *= (n_tot - n_act - i) / denom
        A("")
        A(f"  EF1% context: the top {k} compounds would hold "
          f"{k * n_act / n_tot:.2f} actives on average under a random")
        A(f"  ranking, and would hold NONE at all {100 * p_zero:.0f}% of the "
          "time. An EF1% of 0 is therefore")
        A("  close to information-free at this sample size; BEDROC uses "
          "every active's")
        A("  position and is the measure to read instead.")
    A("")

    # Global discrimination and early recognition are SEPARATE claims, and
    # conflating them is how a benchmark produces a misleading verdict in
    # either direction. AUC asks whether actives sit above decoys anywhere in
    # the ranking; BEDROC and EF1% ask whether they sit at the TOP. A
    # scoring function can pass the first and fail the second, and that
    # combination is both common and the one that matters most, because a
    # screen only ever buys from the top.
    global_signal = vina.auc.low > 0.5
    early_signal = vina.bedroc.low > bd.random_baseline
    beats_random = early_signal
    beats_null = vina.bedroc.low > best_null.bedroc.point
    ef_top = ef1.ef if ef1 else float("nan")

    A(f"global discrimination (AUC > 0.5)        : "
      f"{'YES' if global_signal else 'no'}  "
      f"(AUC {vina.auc.point:.3f}, interval lower bound {vina.auc.low:.3f})")
    A(f"early recognition (BEDROC > baseline)    : "
      f"{'YES' if early_signal else 'no'}  "
      f"(lower bound {vina.bedroc.low:.3f} vs baseline "
      f"{bd.random_baseline:.3f})")
    A("")

    if global_signal and not early_signal:
        A("The ranking contains REAL BUT UNUSABLE signal.")
        A("")
        A("Actives do sit above decoys more often than chance: the ROC-AUC")
        A("interval clears 0.5, so the scoring function is not blind to")
        A("binding. But the enrichment at the top of the list does not clear")
        A("its random baseline, and the top slice contains")
        A(f"{ef_top:.1f}-fold the background hit rate.")
        A("")
        A("For a virtual screen that distinction is the whole question. The")
        A("compounds that get bought are the top few hundred of a library;")
        A("signal spread thinly across the whole ranking never reaches them.")
        A("A modest AUC with no early enrichment is the single most common")
        A("way a docking benchmark looks acceptable in a paper and fails in")
        A("practice, because AUC is the number usually quoted.")
        A("")
        A("Do not use this protocol's affinity ordering to prioritise")
        A("compounds on this target. The poses may still be worth looking")
        A("at: redocking recovered the native pose within 1.44 A, it simply")
        A("did not rank it first.")
    elif not beats_random:
        A("The Vina ranking is NOT distinguishable from random on this set,")
        A("on either measure: neither the AUC interval nor the BEDROC")
        A("interval clears its baseline. A screen run with this protocol on")
        A("this target has no demonstrated ability to rank, and its")
        A("results.csv ordering should not be used to prioritise compounds.")
    elif not beats_null:
        A("The Vina ranking beats random but does NOT beat a null model that")
        A(f"used no structure at all ({best_null.label.replace('NULL: ', '')}).")
        A("On this benchmark the enrichment is attributable to a bulk")
        A("property of the compounds rather than to anything the docking")
        A("computed. Either the decoy set is insufficiently matched on that")
        A("property, or the scoring function is tracking it. Both are")
        A("reasons not to trust the ranking.")
    else:
        A("The Vina ranking beats both random and every structure-free null")
        A("model on this set, so the docking is contributing information")
        A("about binding and not merely re-expressing a property of the")
        A("compounds.")
    A("")
    A("WHAT THIS DOES NOT ESTABLISH")
    A("")
    A(f"  - A result for one target. {info['n_actives']} actives on one")
    A("    structure says nothing about other targets or other pockets.")
    A("  - A prospective result. Every active here was known in advance and")
    A("    is in the training provenance of the scoring function's era.")
    A("  - Anything about absolute affinity. Enrichment measures ORDER. The")
    A("    kcal/mol values remain uncalibrated.")
    A("  - Independence from the decoy set. Presumed-inactive is not")
    A("    confirmed-inactive; some decoys may bind.")
    n_act = info["n_actives"]
    if n_act < 50:
        A(f"  - A tight estimate. With {n_act} actives the intervals above are")
        A("    wide enough that EF1% should be read as an order of magnitude.")
    return "\n".join(L)


def _plot_roc(path: Path, rows: Sequence[Ranked]) -> Path:
    """ROC for the Vina ranking against the strongest structure-free null.

    Two series, so a legend is present and both are direct-labelled. The
    random diagonal is a reference line in muted ink rather than a third
    series, because it is not data.
    """
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    SURFACE = "#fcfcfb"
    INK = "#0b0b0b"
    INK_2 = "#52514e"
    GRID = "#e6e5e1"
    S1 = "#2a78d6"  # categorical slot 1
    S2 = "#eb6834"  # categorical slot 2

    labels = [r.label for r in rows]
    series = [
        ("Vina affinity", [-r.affinity for r in rows], S1),
        ("Heavy-atom count (no structure)", [float(r.hac) for r in rows], S2),
    ]

    fig, ax = plt.subplots(figsize=(6.4, 5.6), dpi=200)
    fig.patch.set_facecolor(SURFACE)
    ax.set_facecolor(SURFACE)

    ax.plot([0, 1], [0, 1], color=GRID, lw=1.5, ls=(0, (4, 3)), zorder=1)
    ax.annotate(
        "random", (0.72, 0.68), color=INK_2, fontsize=8.5, rotation=36,
        rotation_mode="anchor", va="bottom",
    )

    for name, scores, colour in series:
        fpr, tpr = em.roc_curve(scores, labels)
        auc = em.roc_auc(scores, labels, warn_inverted=False)
        bed = em.bedroc(scores, labels).value
        ax.plot(fpr, tpr, color=colour, lw=2.0, zorder=3,
                label=f"{name}\nAUC {auc:.3f} · BEDROC {bed:.3f}",
                solid_capstyle="round")

    for spine in ("top", "right"):
        ax.spines[spine].set_visible(False)
    for spine in ("left", "bottom"):
        ax.spines[spine].set_color(GRID)
    ax.grid(True, color=GRID, lw=0.8, zorder=0)
    ax.set_axisbelow(True)
    ax.tick_params(colors=INK_2, labelsize=9, length=0)
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1.001)
    ax.set_xlabel("False positive rate (decoys retrieved)", color=INK_2,
                  fontsize=9.5)
    ax.set_ylabel("True positive rate (actives retrieved)", color=INK_2,
                  fontsize=9.5)
    ax.set_title(
        "Does the ranking beat a ranking that used no structure?",
        color=INK, fontsize=12, loc="left", pad=12,
    )
    leg = ax.legend(
        loc="lower right", frameon=False, fontsize=8.5, labelcolor=INK_2,
        handlelength=1.6, borderpad=0.8, labelspacing=1.0,
    )
    for text in leg.get_texts():
        text.set_color(INK_2)
    fig.tight_layout()
    fig.savefig(path, facecolor=SURFACE)
    plt.close(fig)
    return path


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="enrichment.py",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--outdir", default="enrichment-run",
                   help="working directory for all stages")
    p.add_argument("--seed", type=int, default=42)
    sub = p.add_subparsers(dest="stage", required=True)

    s = sub.add_parser("select", help="pick actives and property-matched decoys")
    s.add_argument("--actives", required=True, help="SMILES file of actives")
    s.add_argument("--decoys", required=True, help="SMILES file of decoy pool")
    s.add_argument("--n-actives", type=int, default=DEFAULT_N_ACTIVES)
    s.add_argument("--decoys-per-active", type=int,
                   default=DEFAULT_DECOYS_PER_ACTIVE)
    s.add_argument("--pool-limit", type=int, default=None,
                   help="read at most this many decoys from the pool file")
    s.add_argument("--cluster-cutoff", type=float, default=BUTINA_CUTOFF,
                   help="Butina Tanimoto distance cutoff for grouping actives "
                        "into analogue series")
    s.set_defaults(func=stage_select)

    s = sub.add_parser("prep", help="embed and write PDBQT via vinakit.ligprep")
    s.add_argument("--ph", type=float, default=7.4)
    s.add_argument("--enumerate-states", action="store_true",
                   help="enumerate protomers and stereoisomers (3-4x cost). "
                        "OFF by default: one compound must give exactly one "
                        "ranked entry, or a compound that enumerated into "
                        "four protomers gets four chances at the top 1% and "
                        "the enrichment is inflated by a preparation "
                        "artefact. `analyse` groups by parent compound and "
                        "takes the best state, so the metrics stay correct "
                        "either way.")
    s.add_argument("--jobs", type=int, default=0,
                   help="parallel prep processes; 0 = one per CPU")
    s.add_argument("--shard", type=int, default=0,
                   help="0-based index of this shard")
    s.add_argument("--n-shards", type=int, default=1,
                   help="total shards; each handles every Nth compound")
    s.set_defaults(func=stage_prep)

    s = sub.add_parser("dock", help="dock both sets with one fixed protocol")
    s.add_argument("--vina-conf", required=True,
                   help="vina.conf from the production run; the box is taken "
                        "from it unchanged")
    s.add_argument("--receptor", default=None,
                   help="receptor PDBQT, if vina.conf does not name one")
    s.add_argument("--exhaustiveness", type=int, default=None)
    s.add_argument("--num-modes", type=int, default=9)
    s.add_argument("--workers", type=int, default=0,
                   help="0 = one per CPU")
    s.add_argument("--timeout", type=float, default=1800.0)
    s.add_argument("--shard", type=int, default=0,
                   help="0-based index of this shard; must match the prep "
                        "stage's shard")
    s.add_argument("--n-shards", type=int, default=1)
    s.set_defaults(func=stage_dock)

    s = sub.add_parser("analyse", help="metrics, null models, ROC, report")
    s.add_argument("--n-resamples", type=int, default=2000)
    s.add_argument("--no-plot", action="store_true")
    s.set_defaults(func=stage_analyse)

    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    args.func(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
