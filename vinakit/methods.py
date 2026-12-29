"""
A methods paragraph built from what a run actually recorded.

Writing the methods section of a docking paper is an hour of looking up
what you did: which Vina build, which pH, how big the box was, whether
the waters were kept. The run already knows all of it -- the resolved
configuration, the decision log and the summary carry every value -- so
the hour is spent reconstructing information the tool never lost.

Where the numbers come from, and why it matters
-----------------------------------------------

Versions are read from *that run's own log*, never from the environment
this command happens to run in. A run done in March with Vina 1.2.5,
described in June on a machine that has since moved to 1.2.7, must say
1.2.5. Querying the live environment would produce a methods section
that is confidently wrong about the software that produced the results,
which is among the worst things a tool of this kind can do -- it is
undetectable by the reader and invalidates the reproduction.

For the same reason nothing here is inferred from defaults. If a value
was not recorded, it is listed as a gap for the author to fill, not
quietly filled with what the default happens to be today. Defaults
change between versions; a gap is honest and a wrong value is not.

What it will not write for you
------------------------------

It describes what was done, not what it means. There is no sentence
claiming a compound is promising, no interpretation of a score, and the
standing caveat about Vina scores is offered as an optional block rather
than inserted silently -- a methods section is the author's claim, and a
tool that writes claims into it is doing something other than
bookkeeping.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from . import citations as cit

log = logging.getLogger(__name__)

#: ``[ok  ] RDKit                        2026.09.3``
_VERSION_RE = re.compile(r"\[(ok  |--  |warn)\]\s+(.+?)\s{2,}(.+?)\s*$")
_DECISION_RE = re.compile(r"DECISION:\s*(.+?)\s*$")
_SELF_VERSION_RE = re.compile(r"\bvinakit (\d+\.\d+\.\d+)")


#: Tool names as their authors write them. The summary records whichever
#: backend key the code used internally ("meeko", "obabel"), and dropping
#: a lowercase key straight into prose misspells somebody's software.
_TOOL_NAMES = {
    "meeko": "Meeko",
    "obabel": "Open Babel",
    "openbabel": "Open Babel",
    "open babel": "Open Babel",
    "prolif": "ProLIF",
    "plip": "PLIP",
    "rdkit": "RDKit",
    "pdbfixer": "PDBFixer",
    "dimorphite-dl": "Dimorphite-DL",
    "gemmi": "gemmi",
}


def _tool(name: str) -> str:
    """A backend key as its authors spell it."""
    return _TOOL_NAMES.get(name.strip().lower(), name.strip())


def _cap(text: str) -> str:
    """Uppercase the first character and leave the rest alone.

    str.capitalize() lowercases everything after the first character,
    which turns the PDB chemical component AQ4 into "Aq4". Component IDs,
    gene names and chain letters all pass through this sentence position,
    and every one of them is case-significant.
    """
    return text[:1].upper() + text[1:] if text else text


def _plural(count: str, singular: str, plural: str = "") -> str:
    """"1 compound" / "2 compounds", without the "(s)" that reads as a form."""
    word = plural or f"{singular}s"
    try:
        return f"{count} {singular if int(count) == 1 else word}"
    except ValueError:
        return f"{count} {word}"


@dataclass
class RunFacts:
    """Everything the run recorded, as recorded."""

    run_dir: Path
    versions: dict[str, str] = field(default_factory=dict)
    config: dict[str, str] = field(default_factory=dict)
    sections: dict[str, dict[str, str]] = field(default_factory=dict)
    decisions: list[str] = field(default_factory=list)
    vinakit_version: str = ""
    #: What could not be determined. Reported, never guessed at.
    gaps: list[str] = field(default_factory=list)
    #: Check warnings, verbatim from the run's summary.
    warnings: list[str] = field(default_factory=list)

    def section(self, name: str) -> dict[str, str]:
        return self.sections.get(name, {})

    def value(self, section: str, key: str, default: str = "") -> str:
        return self.section(section).get(key, default)


def _parse_log(path: Path, facts: RunFacts) -> None:
    """Pull versions and decisions out of the run's own log."""
    for line in path.read_text(errors="replace").splitlines():
        self_match = _SELF_VERSION_RE.search(line)
        if self_match and not facts.vinakit_version:
            facts.vinakit_version = self_match.group(1)

        decision = _DECISION_RE.search(line)
        if decision:
            text = decision.group(1)
            if text not in facts.decisions:
                facts.decisions.append(text)
            continue

        version = _VERSION_RE.search(line)
        if version:
            status, name, value = version.groups()
            if status.strip() == "ok" and name.strip() not in facts.versions:
                facts.versions[name.strip()] = value.strip()


def _parse_summary(path: Path, facts: RunFacts) -> None:
    """Parse summary.txt's ``SECTION`` / ``key : value`` layout."""
    current = ""
    previous_blank = False
    for raw in path.read_text(errors="replace").splitlines():
        line = raw.rstrip()
        if set(line.strip()) == {"="} and line.strip():
            previous_blank = True
            continue
        if previous_blank and line and not line.startswith(" ") and ":" not in line:
            current = line.strip()
            facts.sections.setdefault(current, {})
            previous_blank = False
            continue
        stripped = line.strip()
        if stripped.startswith("[WARN]"):
            text = stripped[len("[WARN]"):].strip()
            if text and text not in facts.warnings:
                facts.warnings.append(text)
        previous_blank = False
        if current and ":" in line:
            key, _, value = line.partition(":")
            key, value = key.strip(), value.strip()
            if key and not key.startswith("#"):
                facts.sections[current].setdefault(key, value)


def _parse_config(path: Path, facts: RunFacts) -> None:
    """Read the resolved config without requiring a YAML library.

    The file is vinakit's own output and is flat scalars plus simple
    lists, so a few lines of parsing beats a hard dependency. Lists are
    kept only as their length, which is all the prose needs.
    """
    current_list: Optional[str] = None
    count = 0
    for raw in path.read_text(errors="replace").splitlines():
        line = raw.rstrip()
        if not line or line.lstrip().startswith("#"):
            continue
        if line.startswith("- "):
            count += 1
            continue
        if current_list:
            facts.config[current_list] = str(count)
            current_list, count = None, 0
        key, sep, value = line.partition(":")
        if not sep:
            continue
        key, value = key.strip(), value.strip()
        if value == "":
            current_list, count = key, 0
        else:
            facts.config[key] = value
    if current_list:
        facts.config[current_list] = str(count)


def gather(run_dir: Path) -> RunFacts:
    """Collect a run's recorded facts, noting anything absent."""
    run_dir = Path(run_dir)
    facts = RunFacts(run_dir=run_dir)

    summary = run_dir / "summary.txt"
    if summary.is_file():
        _parse_summary(summary, facts)
    else:
        facts.gaps.append(
            "summary.txt is missing, so receptor preparation, box and "
            "validation details could not be read"
        )

    config = run_dir / "config.resolved.yaml"
    if config.is_file():
        _parse_config(config, facts)
    else:
        facts.gaps.append(
            "config.resolved.yaml is missing, so docking parameters could "
            "not be read"
        )

    logs = sorted((run_dir / "logs").glob("*.log"))
    if logs:
        _parse_log(logs[-1], facts)
    if not facts.versions:
        facts.gaps.append(
            "no run log with a dependency table was found, so software "
            "VERSIONS are unknown for this run. They are deliberately not "
            "filled in from the current environment, which may have been "
            "upgraded since. Record them from your own notes."
        )
    return facts


def _vina_version(facts: RunFacts) -> str:
    """The Vina version string, trimmed of its leading product name."""
    for name, value in facts.versions.items():
        if "vina" in name.lower() and "python" not in name.lower():
            return value.replace("AutoDock Vina", "").strip().lstrip("v").strip()
    return ""


def _sentence(parts: list[str]) -> str:
    return " ".join(p for p in parts if p)


def _site_confidence(facts: RunFacts) -> str:
    """Report pLDDT over the binding site, not over the whole chain.

    A chain mean averages a folded domain with a disordered tail. The
    number that bears on a docking result is the confidence where the
    docking happened, and the run already computed it.
    """
    summary = facts.run_dir / "summary.txt"
    if not summary.is_file():
        return ""
    found = re.search(
        r"predicted-site-confidence:\s*mean pLDDT ([\d.]+)[^;\n]*"
        r"over (\d+) site residue\(s\)(?:; (\d+) below 70)?",
        summary.read_text(errors="replace"),
    )
    if not found:
        return ""
    mean, residues, below = found.groups()
    text = (
        f"Model confidence over the {residues} binding-site residues "
        f"averaged pLDDT {mean}"
    )
    if below and below != "0":
        text += f", with {below} of them below the pLDDT 70 usability threshold"
    return text + "."


def _receptor_paragraph(facts: RunFacts, keys: list[str]) -> str:
    rec = facts.section("RECEPTOR PREPARATION")
    if not rec:
        return ""

    source = rec.get("source", "") or facts.config.get("pdb_id", "")

    # The summary records the source as the user gave it, so an AlphaFold
    # receptor appears as a bare accession like "P00533" rather than as
    # AF-P00533-F1. Matching on the "AF-" prefix therefore misses the
    # common case and describes a prediction as an experimental structure
    # -- a sentence that would be straightforwardly false in a paper, and
    # invisible to a reader. Use the same accession test the loader uses.
    from . import alphafold as _alphafold

    predicted = (
        source.upper().startswith("AF-")
        or _alphafold.looks_like_alphafold(source)
    )

    out: list[str] = []
    if predicted:
        keys += ["alphafold", "alphafolddb"]
        out.append(
            f"A predicted model of UniProt entry {source} was obtained from "
            "the AlphaFold Protein Structure Database. No experimental "
            "structure was used."
        )
        confidence = _site_confidence(facts)
        if confidence:
            out.append(confidence)
    else:
        keys.append("pdb")
        out.append(
            f"The experimental structure {source} was obtained from the "
            "Protein Data Bank."
        )

    chains = rec.get("chains kept", "")
    model = rec.get("model used", "")
    if chains:
        many = len([c for c in chains.split(",") if c.strip()]) > 1
        of_model = f" of model {model}" if model and model != "1" else ""
        out.append(
            f"Chain{'s' if many else ''} {chains}{of_model} "
            f"{'were' if many else 'was'} retained."
        )

    removed = []
    if rec.get("waters removed", "0") not in ("", "0"):
        removed.append(_plural(rec["waters removed"], "water molecule"))
    het = rec.get("heteroatoms removed", "")
    if het:
        names = ", ".join(part.split(" x")[0].strip() for part in het.split(","))
        removed.append(f"the heteroatom{'s' if ',' in het else ''} {names}")
    if removed:
        out.append(f"{_cap(_join(removed))} were removed.")

    # State the convention explicitly. A reader cannot tell from a list
    # of removed residue names whether a cofactor was considered and
    # kept or never considered at all, and that is the difference
    # between a prepared receptor and a stripped one.
    if het or rec.get("waters removed", "0") not in ("", "0"):
        out.append(
            "All heteroatoms, including any metals and cofactors, were "
            "removed before docking, so the receptor comprises protein "
            "atoms only."
        )

    tags = rec.get("tags/linkers removed", "")
    if tags:
        count = tags.split()[0]
        out.append(
            f"{_cap(_plural(count, 'residue'))} belonging to the "
            "expression tag and cloning linker were removed, as they are "
            "features of the construct rather than of the protein."
        )

    # The price of the convention, where the run actually paid it.
    occupied = [
        w for w in facts.warnings
        if "removed during receptor preparation" in w
        or "pose-in-removed-het" in w
    ]
    if occupied:
        out.append(
            "A caveat applies to this run: one or more docked poses "
            "occupy space vacated by a removed heteroatom. That volume "
            "is available only because the heteroatom was stripped, so "
            "the corresponding scores reward a cavity in the model "
            "rather than a pocket in the protein, and should not be "
            "read as evidence of binding at that position."
        )

    altloc = rec.get("altloc policy", "")
    if altloc:
        policy = altloc.split("(")[0].strip()
        out.append(
            "Alternate conformations were resolved by "
            + ("highest occupancy." if policy == "occupancy" else f"{policy}.")
        )

    zero = rec.get("zero-occupancy atoms", "")
    count = zero.split()[0] if zero else ""
    if count.isdigit() and count != "0":
        out.append(
            f"{_cap(_plural(count, 'atom'))} with zero occupancy were "
            "discarded as unobserved."
        )

    protonation = rec.get("protonation", "")
    if protonation:
        backend = _tool(protonation.split(" at ")[0])
        at_ph = facts.config.get("ph", "")
        out.append(
            f"Hydrogens were added with {backend}"
            + (f" at pH {at_ph}." if at_ph and "obabel" in protonation.lower()
               else ".")
        )
        if "obabel" in backend.lower() or "open babel" in backend.lower():
            keys.append("openbabel")
        if "meeko" in backend.lower():
            keys.append("meeko")

    writer = rec.get("PDBQT writer", "")
    if writer:
        out.append(
            f"The receptor was converted to PDBQT format with {_tool(writer)}"
            + (f" ({rec['atoms']} atoms)." if rec.get("atoms") else ".")
        )
        if "meeko" in writer.lower():
            keys.append("meeko")

    return " ".join(out)


def _ligand_paragraph(facts: RunFacts, keys: list[str]) -> str:
    lig = facts.section("LIGAND PREPARATION")
    if not lig:
        return ""
    keys.append("rdkit")

    out: list[str] = []
    n_in = lig.get("input molecules", "")
    n_out = lig.get("prepared states", "")
    if n_in:
        out.append(
            f"{_cap(_plural(n_in, 'input compound'))} "
            f"{'was' if n_in == '1' else 'were'} prepared for docking."
        )

    protomer = lig.get("protomer enumeration", "")
    if protomer and protomer.lower() not in ("disabled", "none", "off"):
        out.append(f"Ionisation states were enumerated with {protomer}")
        if n_out and n_out != n_in:
            out[-1] += f", giving {n_out} states"
        out[-1] += "."
        if "dimorphite" in protomer.lower():
            keys.append("dimorphite")

    out.append(
        "Three-dimensional conformers were generated and optimised with "
        "RDKit."
        if facts.config.get("mmff_optimise", "").lower() == "true"
        else "Three-dimensional conformers were generated with RDKit."
    )

    writer = lig.get("PDBQT writer", "")
    if writer:
        out.append(
            f"Ligands were converted to PDBQT format with {_tool(writer)}."
        )
        if "meeko" in writer.lower():
            keys.append("meeko")

    failed = lig.get("failed", "0")
    if failed and failed != "0":
        out.append(
            f"{_cap(_plural(failed, 'compound'))} failed preparation and "
            f"{'was' if failed == '1' else 'were'} excluded."
        )
    return " ".join(out)


def _docking_paragraph(facts: RunFacts, keys: list[str]) -> str:
    box = facts.section("GRID BOX")
    config = facts.config
    keys += ["vina12", "vina"]

    scoring = config.get("scoring", "vina")
    if scoring.lower() == "vinardo":
        keys.append("vinardo")

    version = _vina_version(facts)
    out: list[str] = []
    out.append(
        "Docking was performed with AutoDock Vina"
        + (f" {version}" if version else " (version not recorded)")
        + f" using the {scoring} scoring function."
    )

    centre = box.get("centre", "")
    size = box.get("size", "")
    if centre and size:
        c = centre.split()
        s = size.split()
        if len(c) >= 3 and len(s) >= 3:
            out.append(
                f"The search box was centred at ({c[0]}, {c[1]}, {c[2]}) "
                f"with dimensions {s[0]} x {s[1]} x {s[2]} A."
            )

    source = box.get("box source", "")
    detail = box.get("detail", "")
    if source == "ligand" and detail:
        # "AQ4 A:999: 29 heavy atoms" -- the component ID is the first
        # field, and splitting on the colon would keep the chain letter.
        component = detail.split(":")[0].split()[0].strip()
        out.append(
            f"Its position was taken from the co-crystallised ligand {component}."
        )
    elif source == "residues":
        out.append("The box was positioned on the specified binding-site residues.")
    elif source == "blind":
        out.append(
            "The box enclosed the entire receptor (blind docking), so the "
            "search was not restricted to a known site."
        )

    exhaustiveness = config.get("exhaustiveness", "")
    modes = config.get("num_modes", "")
    energy = config.get("energy_range", "")
    seed = config.get("seed", "")
    if exhaustiveness:
        out.append(f"Exhaustiveness was set to {exhaustiveness}.")
    if modes:
        out.append(
            f"Up to {_plural(modes, 'binding mode')} per compound "
            f"{'was' if modes == '1' else 'were'} retained"
            + (f", within an energy range of {energy} kcal/mol." if energy
               else ".")
        )
    if seed:
        out.append(f"The random seed was fixed at {seed} for reproducibility.")
    return " ".join(out)


def _validation_paragraph(facts: RunFacts, keys: list[str]) -> str:
    """Only describes validation that was actually performed."""
    summary = (facts.run_dir / "summary.txt")
    if not summary.is_file():
        return ""
    text = summary.read_text(errors="replace")

    out: list[str] = []
    redock = re.search(
        r"redock-scoring:\s*mode 1 is ([\d.]+) A from the crystal pose", text
    )
    if redock:
        out.append(
            f"As a positive control, the co-crystallised ligand was redocked "
            f"into the prepared receptor; the top-scoring pose lay "
            f"{redock.group(1)} A from the crystallographic pose "
            "(symmetry-corrected RMSD, computed without re-alignment)."
        )

    mutation = re.search(
        r"mutation-check:\s*every one of (\d+) aligned residue\(s\) matches", text
    )
    # An AlphaFold model is built FROM the UniProt sequence, so checking it
    # against UniProt always matches. Reporting that as a validation step
    # would dress a tautology up as evidence; it is only informative for an
    # experimental structure, which can genuinely carry mutations.
    source = facts.value("RECEPTOR PREPARATION", "source")
    from . import alphafold as _alphafold

    is_predicted = source.upper().startswith("AF-") or _alphafold.looks_like_alphafold(
        source
    )
    if mutation and not is_predicted:
        keys.append("uniprot")
        keys.append("biopython")
        out.append(
            f"The receptor sequence was checked against its UniProt "
            f"reference; all {mutation.group(1)} aligned residues matched."
        )

    interactions = facts.section("POCKET ENGAGEMENT")
    backend = facts.config.get("interaction_backend", "")
    if (facts.run_dir / "interaction_matrix_types.csv").is_file():
        if any("prolif" in d.lower() for d in facts.decisions) or backend == "prolif":
            keys += ["prolif", "mdanalysis"]
            out.append(
                "Protein-ligand interactions were assigned with ProLIF."
            )
    return " ".join(out)


def _join(items: list[str]) -> str:
    if len(items) == 1:
        return items[0]
    if len(items) == 2:
        return f"{items[0]} and {items[1]}"
    return ", ".join(items[:-1]) + f" and {items[-1]}"


SCORE_CAVEAT = (
    "Vina scores are an empirical scoring function and not free energies "
    "of binding; their correlation with measured affinity on standard "
    "benchmarks is modest, with errors of several kcal/mol. Scores are "
    "therefore used here to rank and triage compounds rather than to "
    "predict potency."
)


@dataclass
class MethodsReport:
    """Generated prose, its references, and what it could not determine."""

    paragraphs: list[str] = field(default_factory=list)
    references: list[cit.Citation] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    run_dir: Optional[Path] = None

    def text(self, *, caveat: bool = True) -> str:
        body = list(self.paragraphs)
        if caveat:
            body.append(SCORE_CAVEAT)
        out = ["METHODS", ""]
        out += ["\n".join(_wrap(p)) + "\n" for p in body]
        out.append("REFERENCES")
        out.append("")
        for index, reference in enumerate(self.references, start=1):
            marker = "*" if reference.annual else ""
            out.append(
                "\n".join(_wrap(f"[{index}]{marker} {reference.formatted()}"))
            )
            out.append("")
        out.append("\n".join(_wrap(cit.VERIFY_NOTE)))
        if self.gaps:
            out.append("")
            out.append("NOT RECORDED BY THIS RUN -- fill these in yourself")
            out.append("")
            for gap in self.gaps:
                out.append("\n".join(_wrap(f"- {gap}")))
        return "\n".join(out).rstrip() + "\n"

    def markdown(self, *, caveat: bool = True) -> str:
        body = list(self.paragraphs)
        if caveat:
            body.append(SCORE_CAVEAT)
        out = ["## Methods", ""]
        out += [p + "\n" for p in body]
        out.append("## References")
        out.append("")
        for index, reference in enumerate(self.references, start=1):
            marker = r"\*" if reference.annual else ""
            out.append(f"{index}.{marker} {reference.formatted()}")
        out.append("")
        out.append(f"> {cit.VERIFY_NOTE}")
        if self.gaps:
            out.append("")
            out.append("## Not recorded by this run")
            out.append("")
            for gap in self.gaps:
                out.append(f"- {gap}")
        return "\n".join(out).rstrip() + "\n"


def _wrap(text: str, width: int = 76) -> list[str]:
    import textwrap

    return textwrap.wrap(text, width=width) or [""]


def build(run_dir: Path) -> MethodsReport:
    """Generate a methods report from a finished run."""
    facts = gather(run_dir)
    keys: list[str] = []

    paragraphs = [
        _receptor_paragraph(facts, keys),
        _ligand_paragraph(facts, keys),
        _docking_paragraph(facts, keys),
        _validation_paragraph(facts, keys),
    ]
    paragraphs = [p for p in paragraphs if p]

    # Descriptors in results.csv mean QED was computed. The rule sets are
    # a separate step, so citing Lipinski and Veber off the back of a qed
    # column would claim an analysis that may never have run.
    if _admet_in_results(run_dir):
        keys.append("qed")
    if (Path(run_dir) / "admet.json").is_file():
        keys += ["lipinski", "veber", "pains", "boiledegg", "sascore"]

    report = MethodsReport(
        paragraphs=paragraphs,
        references=cit.lookup(keys),
        gaps=list(facts.gaps),
        run_dir=Path(run_dir),
    )
    if facts.vinakit_version:
        report.paragraphs.insert(
            0,
            f"Structure preparation, docking and analysis were orchestrated "
            f"with vinakit {facts.vinakit_version}.",
        )
    return report


def _admet_in_results(run_dir: Path) -> bool:
    results = Path(run_dir) / "results.csv"
    if not results.is_file():
        return False
    header = results.read_text(errors="replace").split("\n", 1)[0]
    return "qed" in header.lower()
