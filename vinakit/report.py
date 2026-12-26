"""
Result tables, interaction matrices and the summary report.

Metric definitions, stated precisely because the sign conventions are a
common source of published errors
---------------------------------

**Ligand efficiency** (Hopkins, 2004) is

    LE = -dG_bind / N_heavy

so it is **positive**, in kcal/mol per heavy atom, and **higher is
better**. Writing ``LE = dG / HAC`` with a Vina score of -9.5 yields a
negative number, and sorting on it inverts the ranking relative to every
published LE value and every published threshold.

Two caveats are carried into the output itself, not just into these
comments:

* A Vina affinity is **not** a free energy of binding. It is an empirical
  score in kcal/mol units. The column is therefore named ``sLE``
  (score-derived ligand efficiency) and must not be compared against the
  experimental ``LE >= 0.3`` heuristic.
* Dividing by heavy-atom count is nonetheless *better* justified for
  docking scores than for measured affinities, because Vina's gauss and
  hydrophobic terms are pairwise-additive and the raw score is close to
  linear in heavy-atom count. So sLE is useful for ranking *within* one
  screen and meaningless as an absolute number.

**SILE** = ``-score / HAC**0.3`` is flatter across heavy-atom count than
plain LE, which is strongly size-dependent at the low end, so it is the
fairer comparator for a library mixing fragments with leads.

**LLE-like lipophilicity correction** = ``-score/1.37 - cLogP``. This
catches the single dominant Vina artefact: large greasy molecules winning
on buried hydrophobic surface alone. If only one extra metric is consulted,
it should be this one.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional, Sequence

from . import defaults, deps
from .docking import DockingResult
from .ligprep import PreparedLigand
from .logging_setup import get_logger

log = get_logger("report")


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------


def ligand_efficiency(score: float, heavy_atoms: int) -> Optional[float]:
    """Score-derived ligand efficiency, positive, higher is better.

    Returns None for molecules too small for the metric to behave, where it
    produces flatteringly large values for compounds that are too small to
    be real hits.
    """
    if heavy_atoms < defaults.LE_MIN_HEAVY_ATOMS:
        return None
    return -score / heavy_atoms


def size_independent_le(score: float, heavy_atoms: int) -> Optional[float]:
    """SILE: -score / HAC**0.3."""
    if heavy_atoms < 1:
        return None
    return -score / (heavy_atoms**defaults.SILE_EXPONENT)


def lipophilicity_corrected(score: float, clogp: Optional[float]) -> Optional[float]:
    """-score/1.37 - cLogP, the docking analogue of LLE."""
    if clogp is None:
        return None
    return (-score / defaults.KCAL_PER_LOG_UNIT) - clogp


def descriptors_for(smiles: str) -> dict[str, Optional[float]]:
    """Cheap RDKit descriptors used in the report."""
    out: dict[str, Optional[float]] = {
        "clogp": None,
        "tpsa": None,
        "qed": None,
        "hbd": None,
        "hba": None,
    }
    if not smiles or not deps.have("rdkit"):
        return out
    try:
        from rdkit import Chem  # noqa: PLC0415
        from rdkit.Chem import Crippen, Descriptors, rdMolDescriptors  # noqa: PLC0415

        mol = Chem.MolFromSmiles(smiles)
        if mol is None:
            return out
        out["clogp"] = Crippen.MolLogP(mol)
        out["tpsa"] = rdMolDescriptors.CalcTPSA(mol)
        out["hbd"] = float(rdMolDescriptors.CalcNumHBD(mol))
        out["hba"] = float(rdMolDescriptors.CalcNumHBA(mol))
        try:
            from rdkit.Chem import QED  # noqa: PLC0415

            out["qed"] = QED.qed(mol)
        except Exception:
            pass
    except Exception as exc:
        log.debug("descriptor calculation failed for %s: %s", smiles[:40], exc)
    return out


# ---------------------------------------------------------------------------
# Result rows
# ---------------------------------------------------------------------------


@dataclass
class ResultRow:
    """One row of the ranked results table."""

    rank: int = 0
    name: str = ""
    parent_name: str = ""
    variant: str = ""
    smiles: str = ""
    best_affinity: Optional[float] = None
    #: Every reported mode's affinity. Length varies between ligands.
    mode_affinities: list[float] = field(default_factory=list)
    heavy_atoms: int = 0
    molecular_weight: float = 0.0
    rotatable_bonds: int = 0
    formal_charge: int = 0
    sle: Optional[float] = None
    sile: Optional[float] = None
    lipo_corrected: Optional[float] = None
    clogp: Optional[float] = None
    tpsa: Optional[float] = None
    qed: Optional[float] = None
    #: Percentile within this screen; 0 is best.
    percentile: Optional[float] = None
    z_score: Optional[float] = None
    runtime_s: float = 0.0
    seed: int = 0
    exhaustiveness: int = 0
    ok: bool = True
    error: str = ""
    warnings: str = ""

    @property
    def n_modes(self) -> int:
        return len(self.mode_affinities)

    @property
    def mode_spread(self) -> Optional[float]:
        if len(self.mode_affinities) < 2:
            return None
        return max(self.mode_affinities) - min(self.mode_affinities)


def build_rows(
    docking_results: Sequence[DockingResult],
    ligands: Sequence[PreparedLigand],
) -> list[ResultRow]:
    """Join docking output with ligand properties and compute metrics."""
    by_name = {ligand.name: ligand for ligand in ligands}
    rows: list[ResultRow] = []

    for result in docking_results:
        ligand = by_name.get(result.ligand_name)
        row = ResultRow(
            name=result.ligand_name,
            parent_name=ligand.parent_name if ligand else result.ligand_name,
            variant=ligand.variant if ligand else "",
            smiles=ligand.smiles if ligand else "",
            heavy_atoms=ligand.heavy_atoms if ligand else 0,
            molecular_weight=ligand.molecular_weight if ligand else 0.0,
            rotatable_bonds=ligand.rotatable_bonds if ligand else 0,
            formal_charge=ligand.charge if ligand else 0,
            runtime_s=result.runtime,
            seed=result.seed,
            exhaustiveness=result.exhaustiveness,
            ok=result.ok,
            error=result.error,
            warnings="; ".join(ligand.warnings) if ligand else "",
        )

        # Mode counts vary between ligands because energy_range truncates
        # the list. Missing modes are left absent rather than padded with
        # zero, which would be read as a 0 kcal/mol binding mode.
        row.mode_affinities = [pose.affinity for pose in result.poses]
        row.best_affinity = result.best_affinity

        if row.best_affinity is not None:
            descriptors = descriptors_for(row.smiles)
            row.clogp = descriptors["clogp"]
            row.tpsa = descriptors["tpsa"]
            row.qed = descriptors["qed"]
            row.sle = ligand_efficiency(row.best_affinity, row.heavy_atoms)
            row.sile = size_independent_le(row.best_affinity, row.heavy_atoms)
            row.lipo_corrected = lipophilicity_corrected(
                row.best_affinity, row.clogp
            )

        rows.append(row)

    # Rank by affinity, most negative first. Failures sort last.
    scored = [r for r in rows if r.best_affinity is not None]
    unscored = [r for r in rows if r.best_affinity is None]
    scored.sort(key=lambda r: r.best_affinity)  # type: ignore[arg-type,return-value]

    # Percentile and z-score place each hit against the library's own null
    # distribution, so a result is reported relative to the screen rather
    # than as a bare number.
    values = [r.best_affinity for r in scored if r.best_affinity is not None]
    if len(values) >= 2:
        mean = sum(values) / len(values)
        sd = math.sqrt(
            sum((v - mean) ** 2 for v in values) / (len(values) - 1)
        )
        for index, row in enumerate(scored):
            row.percentile = 100.0 * index / len(scored)
            if sd > 0 and row.best_affinity is not None:
                row.z_score = (row.best_affinity - mean) / sd

    for index, row in enumerate(scored, start=1):
        row.rank = index
    for row in unscored:
        row.rank = 0

    return scored + unscored


# ---------------------------------------------------------------------------
# Table output
# ---------------------------------------------------------------------------

#: Column order for the results table.
COLUMNS = [
    ("rank", "rank"),
    ("name", "ligand"),
    ("parent_name", "compound"),
    ("variant", "variant"),
    ("best_affinity", "affinity_kcal_mol"),
    ("n_modes", "n_modes"),
    ("sle", "sLE_kcal_per_heavy_atom"),
    ("sile", "SILE"),
    ("lipo_corrected", "lipophilicity_corrected"),
    ("heavy_atoms", "heavy_atoms"),
    ("molecular_weight", "mw"),
    ("rotatable_bonds", "rot_bonds"),
    ("formal_charge", "charge"),
    ("clogp", "clogp"),
    ("tpsa", "tpsa"),
    ("qed", "qed"),
    ("percentile", "percentile"),
    ("z_score", "z_score"),
    ("smiles", "smiles"),
    ("exhaustiveness", "exhaustiveness"),
    ("seed", "seed"),
    ("runtime_s", "runtime_s"),
    ("ok", "ok"),
    ("error", "error"),
    ("warnings", "warnings"),
]


def rows_to_dataframe(rows: Sequence[ResultRow]):
    """Build a pandas DataFrame, with per-mode affinity columns."""
    deps.require("pandas", reason="build the results table")
    import pandas as pd  # noqa: PLC0415

    records: list[dict[str, object]] = []
    max_modes = max((row.n_modes for row in rows), default=0)

    for row in rows:
        record: dict[str, object] = {}
        for attribute, column in COLUMNS:
            record[column] = getattr(row, attribute)
        # One column per mode. Ligands with fewer modes get a genuine
        # missing value, never 0.0.
        for mode_index in range(max_modes):
            key = f"mode_{mode_index + 1}"
            record[key] = (
                row.mode_affinities[mode_index]
                if mode_index < row.n_modes
                else None
            )
        records.append(record)

    return pd.DataFrame.from_records(records)


def write_tables(
    rows: Sequence[ResultRow],
    outdir: Path,
    *,
    stem: str = "results",
    excel: bool = True,
) -> list[Path]:
    """Write the ranked results as CSV and, optionally, Excel.

    CSV is primary. Excel is offered because it is convenient, with two
    caveats worth knowing: it silently reformats molecule names that look
    like dates or numbers, and it caps at about 1.05 million rows.
    """
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []

    frame = rows_to_dataframe(rows)

    csv_path = outdir / f"{stem}.csv"
    frame.to_csv(csv_path, index=False)
    written.append(csv_path)
    log.info("wrote %s (%d rows)", csv_path, len(frame))

    if excel and deps.have("openpyxl"):
        if len(frame) > 1_000_000:
            log.warning(
                "%d rows exceeds Excel's limit; writing CSV only", len(frame)
            )
        else:
            xlsx_path = outdir / f"{stem}.xlsx"
            try:
                frame.to_excel(xlsx_path, index=False, sheet_name="results")
                written.append(xlsx_path)
                log.info("wrote %s", xlsx_path)
            except Exception as exc:
                log.warning("could not write Excel output: %s", exc)

    return written


# ---------------------------------------------------------------------------
# Interaction-frequency matrix
# ---------------------------------------------------------------------------


def interaction_matrix(
    interactions: dict[str, dict[str, set[str]]],
    outdir: Path,
    *,
    stem: str = "interaction_matrix",
):
    """Build and write the residues x ligands interaction matrix.

    `interactions` maps ligand name -> residue label -> set of interaction
    types.

    The matrix is a useful summary of which pocket residues the docked poses
    engage. It is **not** evidence about binding: it is computed over poses
    produced by the scoring function, so it describes what the scoring
    function likes. That caveat is written into the output file.
    """
    deps.require("pandas", reason="build the interaction matrix")
    import pandas as pd  # noqa: PLC0415

    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)

    residues = sorted(
        {
            residue
            for per_ligand in interactions.values()
            for residue in per_ligand
        },
        key=_residue_sort_key,
    )
    ligands = list(interactions)

    if not residues or not ligands:
        log.info("no interactions to tabulate")
        return None, []

    # Counts matrix: number of interaction types per residue per ligand.
    counts = pd.DataFrame(
        [
            [len(interactions[ligand].get(residue, set())) for residue in residues]
            for ligand in ligands
        ],
        index=ligands,
        columns=residues,
    )

    # Types matrix: which interaction types, as a readable string.
    types = pd.DataFrame(
        [
            [
                ",".join(sorted(interactions[ligand].get(residue, set())))
                for residue in residues
            ]
            for ligand in ligands
        ],
        index=ligands,
        columns=residues,
    )

    frequency = (counts > 0).sum(axis=0)
    frequency.name = "n_ligands_engaging"

    written: list[Path] = []

    counts_path = outdir / f"{stem}.csv"
    with counts_path.open("w") as handle:
        handle.write(
            "# Interaction-frequency matrix: ligands (rows) x residues "
            "(columns).\n"
            "# Values are the number of distinct interaction types detected.\n"
            "# CAVEAT: computed over DOCKED poses, so this describes what the\n"
            "# scoring function favours, not what is known to bind.\n"
        )
        counts.to_csv(handle)
    written.append(counts_path)

    types_path = outdir / f"{stem}_types.csv"
    types.to_csv(types_path)
    written.append(types_path)

    frequency_path = outdir / f"{stem}_residue_frequency.csv"
    frequency.sort_values(ascending=False).to_csv(frequency_path)
    written.append(frequency_path)

    log.info(
        "wrote interaction matrix: %d ligand(s) x %d residue(s)",
        len(ligands),
        len(residues),
    )

    return counts, written


def _residue_sort_key(label: str) -> tuple[str, int, str]:
    """Sort residue labels like 'A:45' naturally rather than lexically."""
    chain, _, rest = label.partition(":")
    digits = ""
    suffix = ""
    for index, character in enumerate(rest):
        if character.isdigit() or (index == 0 and character == "-"):
            digits += character
        else:
            suffix = rest[index:]
            break
    try:
        number = int(digits)
    except ValueError:
        number = 0
    return (chain, number, suffix)


# ---------------------------------------------------------------------------
# Text summary
# ---------------------------------------------------------------------------


def write_summary(
    outdir: Path,
    *,
    rows: Sequence[ResultRow],
    receptor_record=None,
    box=None,
    ligand_batch=None,
    validation=None,
    interactions: Optional[dict[str, dict[str, set[str]]]] = None,
    variant_results=None,
    top_n: int = defaults.DEFAULT_TOP_N,
    stem: str = "summary",
) -> Path:
    """Write the human-readable run report."""
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    path = outdir / f"{stem}.txt"

    lines: list[str] = []

    def section(title: str) -> None:
        lines.append("")
        lines.append("=" * 72)
        lines.append(title)
        lines.append("=" * 72)

    lines.append("vinakit run summary")
    lines.append("=" * 72)

    if receptor_record is not None:
        section("RECEPTOR PREPARATION")
        lines.extend(receptor_record.summary_lines())

    # Before the box and the ligands, because it answers a prior question:
    # whether the thing being docked into is the protein the reader thinks
    # it is. A mutant receptor reported as a wild type invalidates
    # everything below it, so it is not a footnote.
    if variant_results:
        from . import variants as _variants  # noqa: PLC0415

        section("SEQUENCE VS REFERENCE")
        lines.extend(_variants.summarise(variant_results).splitlines())

    if box is not None:
        section("GRID BOX")
        lines.extend(box.summary_lines())

    if ligand_batch is not None:
        section("LIGAND PREPARATION")
        lines.extend(ligand_batch.summary_lines())

    scored = [r for r in rows if r.best_affinity is not None]
    failed = [r for r in rows if r.best_affinity is None]

    section("RESULTS")
    lines.append(f"ligands docked successfully : {len(scored)}")
    lines.append(f"ligands failed              : {len(failed)}")

    if scored:
        best = scored[0].best_affinity or 0.0
        within = sum(
            1
            for r in scored
            if (r.best_affinity or 0.0) - best
            <= defaults.SCORE_INDISTINGUISHABLE
        )
        lines.append(f"best affinity              : {best:.2f} kcal/mol")
        lines.append(
            f"median affinity            : "
            f"{scored[len(scored) // 2].best_affinity:.2f} kcal/mol"
        )
        lines.append(
            f"within {defaults.SCORE_INDISTINGUISHABLE:.1f} kcal/mol of best : "
            f"{within} ligand(s) ({100 * within / len(scored):.0f}%)"
        )
        lines.append(
            "    These are not distinguishable from one another by Vina. "
            "Treat the"
        )
        lines.append(
            "    top of the list as an unordered shortlist, not a ranking."
        )

        section(f"TOP {min(top_n, len(scored))} HITS")
        header = (
            f"{'rank':>4}  {'ligand':<34} {'affinity':>9} {'sLE':>6} "
            f"{'SILE':>6} {'lipo':>6} {'HAC':>4} {'rot':>4}"
        )
        lines.append(header)
        lines.append("-" * len(header))
        for row in scored[:top_n]:
            lines.append(
                f"{row.rank:>4}  {row.name[:34]:<34} "
                f"{row.best_affinity:>9.2f} "
                f"{(f'{row.sle:.3f}' if row.sle is not None else '-'):>6} "
                f"{(f'{row.sile:.2f}' if row.sile is not None else '-'):>6} "
                f"{(f'{row.lipo_corrected:.2f}' if row.lipo_corrected is not None else '-'):>6} "
                f"{row.heavy_atoms:>4} {row.rotatable_bonds:>4}"
            )

        lines.append("")
        lines.append("Metric definitions:")
        lines.append(
            "  affinity  Vina score in kcal/mol. An empirical score, NOT a "
            "free energy"
        )
        lines.append(
            "            of binding. Correlation with measured affinity on "
            "standard"
        )
        lines.append(
            "            benchmarks is modest and the error is several "
            "kcal/mol."
        )
        lines.append(
            "  sLE       score-derived ligand efficiency, -score/heavy "
            "atoms, in"
        )
        lines.append(
            "            kcal/mol per heavy atom. Positive; higher is "
            "better. Do NOT"
        )
        lines.append(
            "            compare against the experimental LE >= 0.3 "
            "heuristic, which"
        )
        lines.append("            applies to measured free energies.")
        lines.append(
            "  SILE      size-independent LE, -score/HAC^0.3. Fairer than "
            "sLE across"
        )
        lines.append("            a library mixing fragments and leads.")
        lines.append(
            "  lipo      -score/1.37 - cLogP. Penalises large lipophilic "
            "molecules"
        )
        lines.append(
            "            that score well purely on buried hydrophobic "
            "surface, which"
        )
        lines.append("            is Vina's dominant artefact.")

    if interactions:
        section("POCKET ENGAGEMENT")
        frequency: dict[str, int] = {}
        for per_ligand in interactions.values():
            for residue in per_ligand:
                frequency[residue] = frequency.get(residue, 0) + 1
        ranked = sorted(frequency.items(), key=lambda kv: -kv[1])
        lines.append(
            f"{len(interactions)} pose(s) analysed; "
            f"{len(frequency)} residue(s) engaged."
        )
        lines.append("")
        lines.append("Most frequently engaged residues:")
        for residue, count in ranked[:15]:
            share = 100.0 * count / max(1, len(interactions))
            types: set[str] = set()
            for per_ligand in interactions.values():
                types |= per_ligand.get(residue, set())
            lines.append(
                f"  {residue:<10} {count:>4} ligand(s) ({share:>3.0f}%)  "
                f"{', '.join(sorted(types))}"
            )
        lines.append("")
        lines.append(
            "CAVEAT: this matrix is computed over docked poses, so it "
            "reflects what"
        )
        lines.append(
            "the scoring function favours. It is not experimental evidence "
            "of binding."
        )

    if failed:
        section("FAILURES")
        for row in failed[:25]:
            lines.append(f"  {row.name}: {row.error or 'no poses returned'}")
        if len(failed) > 25:
            lines.append(f"  ... and {len(failed) - 25} more")
        lines.append("")
        lines.append(
            "A non-trivial failure rate can bias a screen if failures "
            "cluster in one"
        )
        lines.append("chemotype. Check whether they do.")

    if validation is not None:
        section("CROSS-VALIDATION")
        lines.extend(validation.summary_lines())

    section("WHAT THIS RUN DOES NOT ESTABLISH")
    lines.append(
        "* Ranking ability. Nothing here tests whether the scoring function"
    )
    lines.append(
        "  separates actives from inactives. That needs retrospective"
    )
    lines.append(
        "  enrichment against known actives plus property-matched decoys"
    )
    lines.append("  (ROC-AUC, and early enrichment: EF1%, BEDROC).")
    lines.append(
        "* Absolute affinity. Vina scores are not free energies and should "
        "not be"
    )
    lines.append("  quoted as predicted binding constants.")
    lines.append(
        "* Receptor flexibility. The receptor was rigid, from a single"
    )
    lines.append(
        "  structure. Pocket side chains with alternate conformations or "
        "high"
    )
    lines.append("  B-factors are a known source of error.")
    lines.append(
        "* Water-mediated binding. Waters were stripped unless explicitly "
        "kept;"
    )
    lines.append(
        "  conserved bridging waters are a real part of many binding sites."
    )

    path.write_text("\n".join(lines) + "\n")
    log.info("wrote summary report to %s", path)
    return path
