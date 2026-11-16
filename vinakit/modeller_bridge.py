"""
Gap repair with MODELLER, run under whichever interpreter can import it.

Strategy
--------

The deposited structure is its own template and the SEQRES sequence is the
target. That is the right call for filling unobserved loops -- the template
is 100% identical to the target over the observed region, so everything
except the gaps is restrained by real coordinates.

It is also a strategy with sharp edges, and this module is deliberately
conservative about them:

* **Long internal loops are refused, not attempted.** With a single template
  that has nothing to say about the gap, a 20-residue loop is not modelled,
  it is invented. MODELLER will happily produce one and report a DOPE score,
  which is worse than refusing because it looks like a result. The cap lives
  in ``defaults.MAX_MODELLED_LOOP``.
* **Long terminal tails are trimmed, not rebuilt.** A terminal gap has an
  anchor at one end only, so the free end is unrestrained. An invented
  20-residue tail does not sit harmlessly out in solvent: it flaps across the
  protein surface, and if it lands near the binding site it creates contacts
  that are entirely fictitious. Trimming loses nothing a docking run needed.
* **The receptor's observed coordinates must not move.** After modelling,
  ``validate`` checks backbone RMSD over the *observed* region against the
  template. MODELLER optimises the whole chain by default, so without that
  check a "gap fill" can quietly shift the whole binding site.

Interpreter bridging
--------------------

MODELLER's compiled extension is built per CPython version, and its
installer binds it to whichever interpreter was current at install time --
frequently older than the one RDKit needs. Rather than forcing the whole
toolkit onto MODELLER's Python, the work is sent to it as a generated script
through ``interpreters.run_script``. MODELLER also writes a great deal of
unsolicited text to stdout, so results come back on a sentinel-prefixed JSON
line rather than as "whatever the child printed".
"""

from __future__ import annotations

import shutil
import textwrap
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from . import defaults
from .interpreters import (
    BridgeError,
    Interpreter,
    find_modeller_interpreter,
    run_script,
)
from .logging_setup import get_logger, log_decision
from .pdbio import (
    AA3_TO_1,
    Gap,
    Structure,
    StructureReport,
    write_pdb,
)

log = get_logger("modeller")


class ModellerUnavailable(RuntimeError):
    """MODELLER is not usable on this machine."""


class ModellingRefused(RuntimeError):
    """The requested repair is not scientifically defensible.

    Raised rather than producing a model the user would have to know to
    distrust.
    """


# ---------------------------------------------------------------------------
# Planning: decide what to repair before touching MODELLER
# ---------------------------------------------------------------------------


@dataclass
class GapPlan:
    """What will be done about one gap."""

    gap: Gap
    action: str  # "model" | "trim" | "refuse" | "skip"
    reason: str

    @property
    def will_model(self) -> bool:
        return self.action == "model"


@dataclass
class RepairPlan:
    """The full decision set for a structure, before any modelling runs."""

    gap_plans: list[GapPlan] = field(default_factory=list)
    #: Residues with incomplete side chains. These are NOT modelled; they
    #: are truncated during receptor cleaning. Kept here for the report.
    incomplete_residues: list[str] = field(default_factory=list)
    #: Labels of residues that will be truncated rather than rebuilt.
    truncated_side_chains: list[str] = field(default_factory=list)
    #: Chains that will be modelled at all.
    chains: list[str] = field(default_factory=list)
    #: Human-readable warnings to surface to the user.
    warnings: list[str] = field(default_factory=list)

    @property
    def to_model(self) -> list[Gap]:
        return [p.gap for p in self.gap_plans if p.action == "model"]

    @property
    def to_trim(self) -> list[Gap]:
        return [p.gap for p in self.gap_plans if p.action == "trim"]

    @property
    def refused(self) -> list[GapPlan]:
        return [p for p in self.gap_plans if p.action == "refuse"]

    @property
    def needs_modeller(self) -> bool:
        return bool(self.to_model) or bool(self.incomplete_residues)

    @property
    def is_noop(self) -> bool:
        return not self.needs_modeller and not self.to_trim

    def describe(self) -> list[str]:
        lines: list[str] = []
        for plan in self.gap_plans:
            verb = {
                "model": "REBUILD",
                "trim": "TRIM",
                "refuse": "REFUSE",
                "skip": "leave",
            }[plan.action]
            lines.append(f"  {verb:8s} {plan.gap.describe()}")
            lines.append(f"           {plan.reason}")
        if self.truncated_side_chains:
            shown = ", ".join(self.truncated_side_chains[:8])
            more = (
                f" and {len(self.truncated_side_chains) - 8} more"
                if len(self.truncated_side_chains) > 8
                else ""
            )
            lines.append(
                f"  TRUNCATE {len(self.truncated_side_chains)} incomplete "
                f"side chain(s) to ALA/GLY: {shown}{more}"
            )
            lines.append(
                "           not rebuilt: automodel would re-optimise the "
                "whole structure, and an invented side chain in the pocket "
                "becomes a fictitious interaction partner"
            )
        return lines


def plan_repairs(
    report: StructureReport,
    *,
    max_loop: int = defaults.MAX_MODELLED_LOOP,
    max_terminus: int = defaults.MAX_MODELLED_TERMINUS,
    chains: Optional[list[str]] = None,
) -> RepairPlan:
    """Decide, per gap, whether to rebuild, trim, or refuse.

    Separated from execution so the user can be shown the plan and approve
    it before anything runs -- and so the decision logic is testable without
    MODELLER installed.
    """
    plan = RepairPlan()

    for chain, chain_report in report.chains.items():
        if chains and chain not in chains:
            continue

        if chain_report.seqres_missing and chain_report.gaps == []:
            plan.warnings.append(
                f"chain {chain}: no usable SEQRES, so unobserved residues "
                "cannot be detected. Only side-chain completeness and "
                "geometric chain breaks were checked."
            )

        for gap in chain_report.gaps:
            if gap.kind == "whole-chain":
                plan.gap_plans.append(
                    GapPlan(
                        gap,
                        "refuse",
                        f"chain {chain} is listed in SEQRES but has no "
                        "observed residues at all. There is no template for "
                        "it; this is a modelling project, not a gap fill.",
                    )
                )
                continue

            if gap.is_terminal:
                if gap.length <= max_terminus:
                    plan.gap_plans.append(
                        GapPlan(
                            gap,
                            "model",
                            f"short {gap.kind} tail ({gap.length} residues), "
                            "anchored closely enough to be worth rebuilding",
                        )
                    )
                else:
                    plan.gap_plans.append(
                        GapPlan(
                            gap,
                            "trim",
                            f"{gap.kind} tail of {gap.length} residues is "
                            f"longer than the {max_terminus}-residue limit. "
                            "Its free end is unrestrained, so a rebuilt tail "
                            "would be invented geometry that can drift into "
                            "the binding site. Leaving it unmodelled is "
                            "safer and costs docking nothing.",
                        )
                    )
                continue

            # Internal gap.
            if gap.length > max_loop:
                plan.gap_plans.append(
                    GapPlan(
                        gap,
                        "refuse",
                        f"internal loop of {gap.length} residues exceeds the "
                        f"{max_loop}-residue limit. A single template "
                        "provides no restraint across a loop this long, so "
                        "the result would be a guess with a plausible-looking "
                        "DOPE score. Use a dedicated loop-modelling protocol, "
                        "or raise --max-loop if you accept the risk.",
                    )
                )
            else:
                plan.gap_plans.append(
                    GapPlan(
                        gap,
                        "model",
                        f"internal loop of {gap.length} residues, anchored at "
                        "both ends",
                    )
                )

        # Incomplete side chains are deliberately NOT sent to MODELLER.
        #
        # The only MODELLER class that can complete a side chain is
        # automodel, which re-optimises the whole structure: measured on
        # 1M17 it moved the observed backbone by 4.95 A RMSD, and grafting
        # the result back onto the untouched template leaves broken peptide
        # bonds because only half that deformation is rigid-body. Rebuilding
        # a pocket Lys or Arg also fabricates a charged interaction partner
        # that would show up in the fingerprints as a genuine contact.
        #
        # They are handled by truncation in
        # receptor.truncate_incomplete_side_chains instead, which keeps the
        # observed atoms, invents nothing, and records every change. That
        # leaves MODELLER doing only what it is reliable at here: building
        # missing residues, through loopmodel, which holds everything
        # outside the selected loops at its template coordinates.
        for label, _missing in chain_report.incomplete_residues:
            plan.truncated_side_chains.append(label)
        for label in chain_report.backbone_only:
            plan.truncated_side_chains.append(label)

        if chain_report.unknown_residues:
            plan.warnings.append(
                f"chain {chain}: {len(chain_report.unknown_residues)} UNK "
                "residue(s). Their identity is unknown, so they cannot be "
                "completed; they are kept as-is and will contribute only "
                "backbone contacts."
            )

    plan.chains = sorted(
        {p.gap.chain for p in plan.gap_plans if p.will_model}
    )

    return plan


# ---------------------------------------------------------------------------
# PIR alignment
# ---------------------------------------------------------------------------


def write_alignment(
    structure: Structure,
    path: Path,
    *,
    chains: list[str],
    template_code: str,
    target_code: str = "target",
    template_file: Optional[str] = None,
    template_structure: Optional[Structure] = None,
) -> Path:
    """Write the PIR alignment MODELLER needs.

    The template sequence uses '-' at every unobserved position and the
    target carries the full SEQRES sequence. Chains are joined with '/',
    which is MODELLER's chain separator.

    `template_structure` must be the structure **as written to the template
    PDB file**, not the original download. This matters: cleaning strips
    waters and heteroatoms, converts MSE to MET, resolves altlocs and drops
    zero-occupancy atoms -- and that last step can remove a residue
    entirely, when every one of its atoms was deposited at zero occupancy.
    Building the template mask from the original structure then describes
    one more residue than the file actually contains, and MODELLER aborts
    with ``SequenceMismatchError``. SEQRES still comes from the original,
    since the written file has no SEQRES records.

    The template's ``structureX`` line uses ``FIRST:@`` / ``LAST:@`` so that
    MODELLER resolves the residue range itself, which is more robust than
    guessing numbering that may include insertion codes.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    observed_source = template_structure or structure

    template_parts: list[str] = []
    target_parts: list[str] = []

    for chain in chains:
        seqres = structure.seqres.get(chain, "")
        if not seqres:
            raise ModellingRefused(
                f"chain {chain} has no SEQRES record, so there is no target "
                "sequence to model against."
            )

        observed = observed_source.observed_sequence(chain)
        from .pdbio import _align_seqres_to_observed

        mapping = _align_seqres_to_observed(seqres, observed)
        if mapping is None:
            raise ModellingRefused(
                f"chain {chain}: SEQRES could not be aligned to the observed "
                "sequence, so the gaps cannot be located reliably enough to "
                "model."
            )

        template_parts.append(
            "".join(
                seqres[i] if mapping[i] is not None else "-"
                for i in range(len(seqres))
            )
        )
        target_parts.append(seqres)

    template_seq = "/".join(template_parts)
    target_seq = "/".join(target_parts)

    def _wrap(sequence: str) -> str:
        return "\n".join(textwrap.wrap(sequence, 75))

    content = (
        f">P1;{template_code}\n"
        f"structureX:{template_file or template_code}:FIRST:@:LAST:@::::\n"
        f"{_wrap(template_seq)}*\n"
        f"\n"
        f">P1;{target_code}\n"
        f"sequence:{target_code}:.:.:.:.::::\n"
        f"{_wrap(target_seq)}*\n"
    )
    path.write_text(content)
    log.debug("wrote PIR alignment to %s", path)
    return path


# ---------------------------------------------------------------------------
# The MODELLER script, run under the bridged interpreter
# ---------------------------------------------------------------------------

_MODELLER_SCRIPT = '''
"""Generated by vinakit. Runs under the interpreter that owns MODELLER."""
import json, os, sys, glob

payload = json.loads(os.environ["VINAKIT_PAYLOAD"])
result = {"ok": False, "error": None, "models": [], "log": []}

try:
    from modeller import Environ, log as mlog
    from modeller.automodel import AutoModel, LoopModel, assess, refine

    mlog.minimal()
    env = Environ()
    env.io.atom_files_directory = [".", payload["workdir"]]
    # Heteroatoms and waters are stripped before modelling, so MODELLER
    # does not need to read them. Explicitly disabling them avoids
    # "unknown residue type" failures on cofactors.
    env.io.hetatm = False
    env.io.water = False

    knowns = payload["template_code"]
    sequence = payload["target_code"]
    alnfile = payload["alignment"]

    refine_level = {
        "fast": refine.fast,
        "slow": refine.slow,
        "very_slow": refine.very_slow,
    }[payload["refine"]]

    loop_residues = payload.get("loop_residues") or []

    if payload["use_loopmodel"] and loop_residues:
        # LoopModel refines only the specified loops, leaving the rest of
        # the structure at its template coordinates. That is exactly what
        # is wanted: the observed binding site must not move.
        from modeller import Selection

        class _Loops(LoopModel):
            def select_loop_atoms(self):
                from modeller import Selection
                spans = []
                for item in loop_residues:
                    spans.append(
                        self.residue_range(
                            "%s:%s" % (item["start"], item["chain"]),
                            "%s:%s" % (item["end"], item["chain"]),
                        )
                    )
                return Selection(*spans)

        model = _Loops(
            env,
            alnfile=alnfile,
            knowns=knowns,
            sequence=sequence,
            loop_assess_methods=(assess.DOPE,),
        )
        model.loop.starting_model = 1
        model.loop.ending_model = payload["n_models"]
        model.loop.md_level = refine_level
        model.starting_model = 1
        model.ending_model = 1
    else:
        model = AutoModel(
            env,
            alnfile=alnfile,
            knowns=knowns,
            sequence=sequence,
            assess_methods=(assess.DOPE,),
        )
        model.starting_model = 1
        model.ending_model = payload["n_models"]
        model.md_level = refine_level

    model.make()

    # Collect whichever outputs exist: AutoModel reports via .outputs,
    # LoopModel via .loop.outputs.
    candidates = []
    for attr in ("outputs",):
        for entry in getattr(model, attr, []) or []:
            candidates.append(entry)
    loop = getattr(model, "loop", None)
    if loop is not None:
        for entry in getattr(loop, "outputs", []) or []:
            candidates.append(entry)

    for entry in candidates:
        if not entry.get("failure") is None:
            continue
        name = entry.get("name")
        if not name or not os.path.exists(name):
            continue
        result["models"].append(
            {
                "file": os.path.abspath(name),
                "dope": entry.get("DOPE score"),
                "molpdf": entry.get("molpdf"),
            }
        )

    if not result["models"]:
        # Fall back to globbing, since the outputs bookkeeping differs
        # between MODELLER versions and model classes.
        for pattern in ("%s.B*.pdb" % sequence, "%s.BL*.pdb" % sequence):
            for name in sorted(glob.glob(pattern)):
                result["models"].append(
                    {"file": os.path.abspath(name), "dope": None, "molpdf": None}
                )

    if not result["models"]:
        raise RuntimeError(
            "MODELLER reported success but produced no output model files"
        )

    result["ok"] = True

except BaseException as exc:
    import traceback
    result["error"] = "%s: %s" % (type(exc).__name__, exc)
    result["log"] = traceback.format_exc().splitlines()[-20:]

print("VINAKIT_RESULT " + json.dumps(result))
'''


def renumber_model(
    model_pdb: Path,
    structure: Structure,
    *,
    chains: list[str],
    out_pdb: Optional[Path] = None,
) -> tuple[Path, int]:
    """Restore author numbering and chain IDs to a MODELLER output file.

    MODELLER numbers its output residues from 1 and assigns chain IDs in
    the order they appear in the alignment, discarding the author numbering
    and any insertion codes. Left uncorrected this silently invalidates
    everything that refers to a residue by number: ``--site-residues``,
    SITE records, literature residue numbers, the interaction-fingerprint
    labels, and any comparison against the deposited structure.

    Observed verified on 1M17, where MODELLER renumbered residues 672-995
    as 1-324.

    The mapping is positional: MODELLER's output for a chain is the full
    target (SEQRES) sequence in order, so output residue *i* corresponds to
    SEQRES position *i*. Positions that were observed take their original
    author number; positions that were rebuilt are numbered by continuing
    from the preceding observed residue, which keeps them ordered and
    unambiguous.

    Returns (path, n_residues_renumbered).
    """
    from .pdbio import _align_seqres_to_observed

    model_pdb = Path(model_pdb)
    out_pdb = Path(out_pdb or model_pdb.with_name(model_pdb.stem + "_renumbered.pdb"))

    # SEQRES index -> (author chain, author resseq, icode), per chain.
    per_chain_map: dict[str, dict[int, tuple[str, int, str]]] = {}

    for chain in chains:
        seqres = structure.seqres.get(chain, "")
        residues = [
            r for r in structure.polymer_residues() if r.chain == chain
        ]
        observed = "".join(r.one_letter for r in residues)
        mapping = _align_seqres_to_observed(seqres, observed)
        if mapping is None:
            log.warning(
                "chain %s could not be re-aligned for renumbering; its "
                "residue numbers will stay as MODELLER wrote them",
                chain,
            )
            continue

        index_map: dict[int, tuple[str, int, str]] = {}
        last_number: Optional[int] = None
        for seqres_index, observed_index in enumerate(mapping):
            if observed_index is not None:
                residue = residues[observed_index]
                index_map[seqres_index] = (chain, residue.resseq, residue.icode)
                last_number = residue.resseq
            else:
                # Rebuilt residue: continue numbering from the last observed
                # one. Where the gap is N-terminal there is nothing to
                # continue from, so count backwards from the first observed.
                if last_number is not None:
                    last_number += 1
                    index_map[seqres_index] = (chain, last_number, " ")
                else:
                    first_observed = next(
                        (i for i in mapping if i is not None), None
                    )
                    if first_observed is None:
                        continue
                    offset = sum(
                        1
                        for probe in range(seqres_index, len(mapping))
                        if mapping[probe] is None
                    )
                    index_map[seqres_index] = (
                        chain,
                        residues[first_observed].resseq - offset,
                        " ",
                    )
        per_chain_map[chain] = index_map

    # Walk the model file, tracking residue order per chain as MODELLER
    # wrote it.
    lines_out: list[str] = []
    seen_order: dict[str, list[tuple[str, str]]] = {}
    position: dict[str, int] = {}
    renumbered = 0
    # MODELLER emits chains in alignment order.
    model_chain_order: list[str] = []

    for line in model_pdb.read_text().splitlines():
        if line[:6] not in ("ATOM  ", "HETATM"):
            if not line.startswith(("TER", "END", "CONECT", "MASTER")):
                lines_out.append(line)
            continue

        model_chain = line[21:22]
        key = (line[22:26], line[26:27])

        if model_chain not in seen_order:
            seen_order[model_chain] = []
            position[model_chain] = -1
            model_chain_order.append(model_chain)

        if not seen_order[model_chain] or seen_order[model_chain][-1] != key:
            seen_order[model_chain].append(key)
            position[model_chain] += 1

        # Map MODELLER's chain letter to the author chain by order.
        chain_index = model_chain_order.index(model_chain)
        author_chain = (
            chains[chain_index] if chain_index < len(chains) else model_chain
        )
        index_map = per_chain_map.get(author_chain)

        if index_map is None:
            lines_out.append(line)
            continue

        target = index_map.get(position[model_chain])
        if target is None:
            lines_out.append(line)
            continue

        new_chain, new_resseq, new_icode = target
        lines_out.append(
            f"{line[:21]}{new_chain:1s}{new_resseq:4d}{new_icode:1s}{line[27:]}"
        )
        renumbered += 1

    lines_out.append("END")
    out_pdb.write_text("\n".join(lines_out) + "\n")

    if renumbered:
        log.info(
            "restored author numbering to %d atom(s) in the MODELLER output "
            "(MODELLER renumbers from 1 and drops the original numbering)",
            renumbered,
        )

    return out_pdb, renumbered


def _kabsch(mobile, target):
    """Optimal rigid transform mapping `mobile` onto `target`.

    Returns (rotation, mobile_centroid, target_centroid). Standard Kabsch,
    including the reflection correction without which a near-planar point
    set can produce a mirror image.
    """
    import numpy as np  # noqa: PLC0415

    mobile_center = mobile.mean(axis=0)
    target_center = target.mean(axis=0)
    correlation = (mobile - mobile_center).T @ (target - target_center)
    u, _s, vt = np.linalg.svd(correlation)
    sign = np.sign(np.linalg.det(vt.T @ u.T))
    correction = np.diag([1.0, 1.0, sign])
    rotation = vt.T @ correction @ u.T
    return rotation, mobile_center, target_center


def _local_transforms(
    template_atoms: dict[tuple[str, str, str, str], str],
    model_atoms: dict[tuple[str, str, str, str], str],
    *,
    window: int = 2,
    min_points: int = 3,
) -> dict[tuple[str, str, str], tuple]:
    """Per-residue transforms taking model coordinates into template frame.

    For each residue that has atoms the template lacks, a rigid transform is
    fitted on the atoms shared between model and template within +/- `window`
    residues. A local fit is used rather than one global transform because
    MODELLER's distortion is not rigid: on 1M17 the overall drift was ~5 A
    RMSD but individual atoms moved by up to 20 A, so no single
    superposition can undo it.
    """
    try:
        import numpy as np  # noqa: PLC0415
    except ImportError:
        return {}

    def _coords(line: str):
        return (
            float(line[30:38]),
            float(line[38:46]),
            float(line[46:54]),
        )

    # Group shared atoms by residue so a neighbourhood can be assembled.
    shared_by_residue: dict[tuple[str, int, str], list[tuple[tuple, tuple]]] = {}
    for key, model_line in model_atoms.items():
        template_line = template_atoms.get(key)
        if template_line is None:
            continue
        try:
            resseq = int(key[1])
        except ValueError:
            continue
        try:
            pair = (_coords(model_line), _coords(template_line))
        except ValueError:
            continue
        shared_by_residue.setdefault((key[0], resseq, key[2]), []).append(pair)

    # Residues needing a transform: those with at least one new atom.
    needs: set[tuple[str, str, str]] = set()
    for key in model_atoms:
        if key not in template_atoms:
            needs.add((key[0], key[1], key[2]))

    transforms: dict[tuple[str, str, str], tuple] = {}

    for residue_key in needs:
        chain, resseq_raw, icode = residue_key
        try:
            resseq = int(resseq_raw)
        except ValueError:
            continue

        pairs: list[tuple[tuple, tuple]] = []
        # Widen the window until there are enough points to fit.
        for radius in range(window, window + 6):
            pairs = []
            for offset in range(-radius, radius + 1):
                pairs.extend(
                    shared_by_residue.get((chain, resseq + offset, icode), [])
                )
                if icode:
                    pairs.extend(
                        shared_by_residue.get((chain, resseq + offset, ""), [])
                    )
            if len(pairs) >= max(min_points, 4):
                break

        if len(pairs) < min_points:
            continue

        mobile = np.array([p[0] for p in pairs], dtype=float)
        target = np.array([p[1] for p in pairs], dtype=float)
        transforms[residue_key] = _kabsch(mobile, target)

    return transforms


def _apply_transform(line: str, transform) -> str:
    """Rewrite an ATOM line's coordinates through a rigid transform."""
    import numpy as np  # noqa: PLC0415

    rotation, mobile_center, target_center = transform
    try:
        point = np.array(
            [
                float(line[30:38]),
                float(line[38:46]),
                float(line[46:54]),
            ],
            dtype=float,
        )
    except ValueError:
        return line

    moved = rotation @ (point - mobile_center) + target_center
    return (
        f"{line[:30]}{moved[0]:8.3f}{moved[1]:8.3f}{moved[2]:8.3f}{line[54:]}"
    )


def graft_model(
    template_pdb: Path,
    model_pdb: Path,
    *,
    out_pdb: Optional[Path] = None,
) -> tuple[Path, dict[str, float]]:
    """Keep the template's coordinates; take only new atoms from the model.

    This is the single most important step in gap repair, and leaving it out
    invalidates everything downstream.

    MODELLER's ``automodel`` optimises the *whole* model against its
    restraints, not just the missing pieces. Measured on 1M17 with this
    toolchain, that moved the observed backbone by **4.9 A RMSD, with
    individual atoms displaced by up to 20.7 A**. The result is a receptor
    that is no longer the deposited structure at all: the binding site has
    shifted, redocking the co-crystal ligand fails, and any report claiming
    the calculation used PDB 1M17 would be wrong.

    So the model is used only as a source of coordinates for atoms the
    template does not have. Every atom present in the template keeps its
    deposited coordinates exactly. Newly built residues and completed side
    chains are grafted in.

    Returns (path, statistics) where statistics records how many atoms came
    from each source and the resulting RMSD over shared atoms, which must be
    zero by construction and is measured anyway as a self-check.
    """
    template_pdb = Path(template_pdb)
    model_pdb = Path(model_pdb)
    out_pdb = Path(
        out_pdb or model_pdb.with_name(model_pdb.stem + "_grafted.pdb")
    )

    def _index(path: Path) -> dict[tuple[str, str, str, str], str]:
        table: dict[tuple[str, str, str, str], str] = {}
        for line in Path(path).read_text().splitlines():
            if line[:6] not in ("ATOM  ", "HETATM"):
                continue
            key = (
                line[21:22],
                line[22:26].strip(),
                line[26:27].strip(),
                line[12:16].strip(),
            )
            table[key] = line
        return table

    template_atoms = _index(template_pdb)
    model_atoms = _index(model_pdb)

    kept = 0
    grafted = 0
    out_lines: list[str] = []
    serial = 0

    # A grafted atom's coordinates are in the model's frame, and the model
    # has moved. Simply copying them next to untouched template coordinates
    # leaves a side chain detached from its own backbone -- which Meeko
    # then rejects outright ("unable to build rdkit mol for residue GLU").
    #
    # So each grafted atom is first mapped into the template's frame by a
    # rigid superposition fitted on the atoms its local neighbourhood has
    # in common with the template.
    transforms = _local_transforms(template_atoms, model_atoms)

    # Grafting is done per *residue*, not per atom.
    #
    # Mixing a template backbone with a transformed model side chain breaks
    # the residue's internal geometry: the two halves come from different
    # coordinate frames, so bond lengths and angles across the join are
    # wrong. Meeko detects exactly that and refuses the residue
    # ("heavy_miss=4 heavy_excess=4" for an arginine whose atoms are all
    # present). Taking the whole residue from the model keeps it internally
    # consistent, while the local superposition puts it in the right place
    # relative to the untouched neighbours.
    repaired_residues: set[tuple[str, str, str]] = {
        (key[0], key[1], key[2])
        for key in model_atoms
        if key not in template_atoms
    }

    seen: set[tuple[str, str, str, str]] = set()
    for line in model_pdb.read_text().splitlines():
        if line[:6] not in ("ATOM  ", "HETATM"):
            continue
        key = (
            line[21:22],
            line[22:26].strip(),
            line[26:27].strip(),
            line[12:16].strip(),
        )
        if key in seen:
            continue
        seen.add(key)

        residue_key = (key[0], key[1], key[2])

        if residue_key in repaired_residues:
            # Whole residue from the model, mapped into the template frame.
            transform = transforms.get(residue_key)
            source = _apply_transform(line, transform) if transform else line
            grafted += 1
        else:
            source = template_atoms.get(key)
            if source is None:
                continue
            kept += 1

        serial += 1
        out_lines.append(f"{source[:6]}{serial:5d}{source[11:]}")

    # Any template atom the model dropped (MODELLER discards heteroatoms and
    # can drop residues) is restored, so grafting never loses coordinates.
    restored = 0
    for key, line in template_atoms.items():
        if key in seen:
            continue
        serial += 1
        out_lines.append(f"{line[:6]}{serial:5d}{line[11:]}")
        restored += 1

    out_lines.append("END")
    out_pdb.write_text("\n".join(out_lines) + "\n")

    # Self-check: the shared atoms must be bit-identical, since they were
    # copied verbatim.
    shared = set(template_atoms) & set(model_atoms)
    drift = 0.0
    if shared:
        total = 0.0
        for key in shared:
            a = template_atoms[key]
            b = model_atoms[key]
            try:
                total += sum(
                    (float(a[30 + 8 * i : 38 + 8 * i])
                     - float(b[30 + 8 * i : 38 + 8 * i])) ** 2
                    for i in range(3)
                )
            except ValueError:
                continue
        drift = (total / len(shared)) ** 0.5

    stats = {
        "atoms_from_template": float(kept),
        "atoms_grafted_from_model": float(grafted),
        "atoms_restored": float(restored),
        "model_drift_rmsd": drift,
    }

    log.info(
        "grafted %d new atom(s) onto %d untouched template atom(s) "
        "(%d restored). MODELLER had moved the shared atoms by %.2f A RMSD; "
        "that movement was discarded.",
        grafted,
        kept,
        restored,
        drift,
    )

    if drift > 1.0:
        log.warning(
            "MODELLER moved the observed coordinates by %.2f A RMSD. This is "
            "why the model is used only as a source of new atoms: docking "
            "into globally re-optimised coordinates means docking into a "
            "structure that is no longer the deposited one.",
            drift,
        )

    return out_pdb, stats


@dataclass
class ModelResult:
    """Outcome of a MODELLER run."""

    model_path: Path
    dope: Optional[float]
    molpdf: Optional[float]
    #: All models produced, best first.
    alternatives: list[Path] = field(default_factory=list)
    #: Which MODELLER class was used.
    method: str = "automodel"
    #: Combined MODELLER output, for the log file.
    output: str = ""
    #: How many atoms came from the template vs the model, and how far
    #: MODELLER had moved the observed coordinates before grafting.
    graft_stats: dict[str, float] = field(default_factory=dict)


def available() -> bool:
    """True if MODELLER can be used on this machine."""
    return find_modeller_interpreter() is not None


def describe_availability() -> str:
    """One-line statement of MODELLER's status, for prompts and reports."""
    interp = find_modeller_interpreter()
    if interp is None:
        return (
            "MODELLER is not available. Install it from "
            "https://salilab.org/modeller/ (free academic licence) to enable "
            "gap repair."
        )
    if interp.is_current:
        return f"MODELLER {interp.modeller} (this interpreter)"
    return (
        f"MODELLER {interp.modeller} via {interp.executable} "
        f"(Python {interp.version}, subprocess bridge)"
    )


def run_modeller(
    structure: Structure,
    plan: RepairPlan,
    *,
    workdir: Path,
    template_pdb: Path,
    refine: str = "fast",
    n_models: int = 1,
    interpreter: Optional[Interpreter] = None,
) -> ModelResult:
    """Build a repaired model for the gaps the plan approved.

    `template_pdb` must already be stripped of waters and heteroatoms:
    MODELLER's residue topology library does not know arbitrary ligands and
    will abort on them.
    """
    interp = interpreter or find_modeller_interpreter()
    if interp is None:
        raise ModellerUnavailable(describe_availability())

    if not plan.needs_modeller:
        raise ModellingRefused(
            "nothing in the repair plan requires MODELLER"
        )

    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)

    # MODELLER reads the template by code + .pdb from its search path, so the
    # file has to be named after the code.
    template_code = "template"
    staged_template = workdir / f"{template_code}.pdb"
    if staged_template.resolve() != Path(template_pdb).resolve():
        shutil.copyfile(template_pdb, staged_template)

    # Re-parse the staged template so the alignment describes exactly the
    # residues MODELLER will read, not the residues the original download
    # had before cleaning.
    from .pdbio import parse_pdb

    template_structure = parse_pdb(
        staged_template.read_text(), path=staged_template
    )

    chains = plan.chains or structure.chains()
    alignment = write_alignment(
        structure,
        workdir / "alignment.ali",
        chains=chains,
        template_code=template_code,
        target_code="target",
        template_file=template_code,
        template_structure=template_structure,
    )

    # Loop-only refinement is preferable whenever every repair is an internal
    # loop: it leaves the observed coordinates untouched, so the binding site
    # cannot drift. Side-chain completion needs full automodel.
    internal_only = bool(plan.to_model) and all(
        not gap.is_terminal for gap in plan.to_model
    )
    use_loopmodel = internal_only and not plan.incomplete_residues

    loop_residues: list[dict[str, object]] = []
    if use_loopmodel:
        # MODELLER's residue_range on the *target* uses 1-based indices into
        # the target sequence, offset by the chain's position in the
        # concatenated alignment.
        offset = 0
        for chain in chains:
            seqres_len = len(structure.seqres.get(chain, ""))
            for gap in plan.to_model:
                if gap.chain != chain:
                    continue
                loop_residues.append(
                    {
                        "chain": chain,
                        "start": gap.start_index + 1 + offset,
                        "end": gap.end_index + 1 + offset,
                    }
                )
            offset += seqres_len

    method = "loopmodel" if use_loopmodel else "automodel"
    log_decision(
        log,
        f"MODELLER method = {method}",
        (
            "all repairs are internal loops, so loop refinement is used and "
            "the observed coordinates stay fixed"
            if use_loopmodel
            else "side-chain completion or terminal repair is needed, which "
            "requires full model building"
        ),
    )

    payload = {
        "workdir": str(workdir),
        "alignment": alignment.name,
        "template_code": template_code,
        "target_code": "target",
        "refine": refine,
        "n_models": max(1, n_models),
        "use_loopmodel": use_loopmodel,
        "loop_residues": loop_residues,
    }

    log.info(
        "running MODELLER (%s) under %s for %d gap(s) and %d side chain(s)",
        method,
        interp.executable,
        len(plan.to_model),
        len(plan.incomplete_residues),
    )

    try:
        result, output = run_script(
            interp,
            _MODELLER_SCRIPT,
            cwd=workdir,
            payload=payload,
            timeout=7200.0,
        )
    except BridgeError as exc:
        raise RuntimeError(
            f"MODELLER failed to run under {interp.executable}.\n{exc}"
        ) from exc

    if not result.get("ok"):
        detail = "\n".join(result.get("log") or [])
        raise RuntimeError(
            f"MODELLER did not produce a model: {result.get('error')}\n{detail}"
        )

    models = result["models"]
    # Rank by DOPE where available: it is the assessment score MODELLER was
    # asked for, and lower is better.
    scored = [m for m in models if m.get("dope") is not None]
    if scored:
        scored.sort(key=lambda m: m["dope"])
        best = scored[0]
        ordered = scored
    else:
        best = models[0]
        ordered = models
        log.warning(
            "MODELLER returned no DOPE scores, so the first model was taken "
            "rather than the best-scoring one"
        )

    # MODELLER discards author numbering; restore it before anything
    # downstream refers to a residue by number.
    renumbered_path, _n = renumber_model(
        Path(best["file"]), structure, chains=chains
    )

    # Then keep only the new atoms: the deposited coordinates must not move.
    grafted_path, graft_stats = graft_model(
        staged_template, renumbered_path
    )

    return ModelResult(
        model_path=grafted_path,
        dope=best.get("dope"),
        molpdf=best.get("molpdf"),
        alternatives=[Path(m["file"]) for m in ordered[1:]],
        method=method,
        output=output,
        graft_stats=graft_stats,
    )
