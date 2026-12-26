"""
Mutation detection: compare a structure's sequence with its reference.

Why this exists
---------------

A crystal structure is a construct, not a protein. What was expressed,
crystallised and deposited routinely differs from the canonical sequence:
affinity tags, cloning artifacts, surface-entropy-reduction mutations,
catalytically dead point mutants used to trap a substrate, and -- most
relevant to docking -- deliberate active-site mutations. The PDB entry for
the EGFR gatekeeper mutant T790M looks exactly like wild-type EGFR to every
part of a docking pipeline that reads only coordinates.

Nothing else in this toolkit would notice. The reconciliation in ``pdbio``
checks the coordinates against the entry's own SEQRES record, so a construct
that was mutated before deposition is internally consistent and passes. The
result is a screen that answers a question nobody asked: how compounds dock
against a mutant, reported as though it were the wild type. That is the
silent-wrongness pattern this toolkit exists to avoid, and it is invisible
without an outside reference.

Two independent sources, deliberately
-------------------------------------

**What the depositors declared.** PDB entries carry SEQADV records, which
annotate every intentional difference from the reference database entry --
"ENGINEERED MUTATION", "CLONING ARTIFACT", "EXPRESSION TAG", "CONFLICT" and
the like -- and DBREF records, which name the reference accession and state
how the entry's residue numbering maps onto it.

**What the sequence actually says.** The observed residues are aligned
against the UniProt sequence and the differences are read off.

Either alone would be weaker. SEQADV is hand-curated and can be incomplete,
and it describes the construct rather than the coordinates, so a residue
modelled differently from the declaration goes unmentioned. An alignment
alone cannot tell a deliberate mutation from a sequence-database update, an
isoform mismatch or an alignment artifact, and it has no idea which
differences the depositors considered worth declaring. Run together they
cross-check each other, and this module reports the cases where they
disagree instead of choosing a winner.

What it will not do
-------------------

It will not guess the reference. With no DBREF record naming a UniProt
accession -- a predicted model, a stripped file, a construct with no
database entry -- it reports that it cannot check and stops. Picking an
accession by sequence similarity would mean reporting differences against
whatever happened to come back, which is worse than reporting nothing.

It will not silently trust the numbering. DBREF states the offset between
PDB and UniProt numbering, which for EGFR is 24 residues, but the offset is
re-derived from the alignment and the two are compared. A disagreement is
reported, because every position in every mutation label depends on it.

It cannot tell you which UniProt sequence version the entry was deposited
against: the PDB does not record it. A difference reported here may be a
genuine mutation or a sequence-database revision since deposition, and the
report says so where the evidence cannot separate them.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any, Optional

from .logging_setup import get_logger
from .pdbio import AA3_TO_1, Structure

log = get_logger("variants")


#: UniProt's REST service. Only the two endpoints used here are touched:
#: the FASTA sequence and a field-restricted JSON record.
UNIPROT_BASE = "https://rest.uniprot.org/uniprotkb"

#: Minimum identity between the observed sequence and the reference before
#: the differences are worth reading. Below this the alignment itself is in
#: question, and every "mutation" it reports could be a misalignment.
#: Constructs genuinely differ from their reference by a handful of
#: residues, not by a fifth of the chain.
MIN_IDENTITY = 0.80

#: SEQADV annotations that describe something other than a mutation of the
#: mature protein. Keeping them apart matters: a purification tag is not a
#: finding, and burying three real mutations among forty tag residues is how
#: a report stops being read.
NON_MUTATION_ANNOTATIONS = {
    "EXPRESSION TAG",
    "CLONING ARTIFACT",
    "INITIATING METHIONINE",
    "LINKER",
    "INSERTION",
    "DELETION",
    "CHROMOPHORE",
}

#: Anything else -- "ENGINEERED MUTATION", "CONFLICT", "VARIANT", or a
#: phrase the PDB has not used yet -- counts as a changed residue. Deciding
#: by exclusion rather than by an allow-list is the safe direction: an
#: annotation nobody anticipated is then reported rather than dropped, and
#: the alignment has to agree before anything is called a mutation anyway.


def _key(chain: str, resseq: int, icode: str) -> tuple[str, int, str]:
    """A residue key that compares equal across record types.

    Atoms keep their insertion code exactly as the column holds it, which
    for the overwhelming majority of residues is a single space, while
    header records here are parsed with it stripped. Comparing the two
    directly makes every lookup miss, and the failure is quiet: a declared
    mutation reads as undeclared and simultaneously as declared-but-absent,
    which is how this was caught. Stripping on both sides is the fix, and
    doing it in one place is what keeps it fixed.
    """
    return (chain.strip(), resseq, icode.strip())


# ---------------------------------------------------------------------------
# Records
# ---------------------------------------------------------------------------


@dataclass
class DbRef:
    """One DBREF record: a chain's link to a sequence database entry."""

    chain: str
    #: First and last residue number of this chain covered by the reference.
    pdb_begin: int
    pdb_end: int
    database: str
    accession: str
    entry_name: str
    #: The matching range in the database entry's own numbering.
    db_begin: int
    db_end: int

    @property
    def offset(self) -> int:
        """Add this to a PDB residue number to get the UniProt position."""
        return self.db_begin - self.pdb_begin

    @property
    def is_uniprot(self) -> bool:
        return self.database.upper() in {"UNP", "UNIPROT", "UNIPROTKB"}


@dataclass
class SeqAdv:
    """One SEQADV record: a declared difference from the reference."""

    chain: str
    resseq: int
    icode: str
    #: Residue in this entry, three-letter.
    resname: str
    accession: str
    #: Residue in the reference, three-letter. Empty for an insertion that
    #: has no counterpart, such as a tag residue.
    db_resname: str
    db_position: Optional[int]
    #: The free-text reason, upper case, e.g. "ENGINEERED MUTATION".
    annotation: str

    @property
    def is_mutation(self) -> bool:
        """Whether this declares a changed residue rather than an addition."""
        return bool(self.db_resname) and self.annotation not in NON_MUTATION_ANNOTATIONS

    @property
    def label(self) -> str:
        """Conventional mutation label, e.g. T790M, in PDB numbering."""
        if not self.db_resname:
            return f"{AA3_TO_1.get(self.resname, 'X')}{self.resseq}"
        return (
            f"{AA3_TO_1.get(self.db_resname, 'X')}"
            f"{self.resseq}"
            f"{AA3_TO_1.get(self.resname, 'X')}"
        )


@dataclass
class Difference:
    """One position where the structure and the reference disagree."""

    chain: str
    #: Residue number in the structure's own numbering, which is what every
    #: other part of this toolkit and every viewer will show.
    resseq: Optional[int]
    icode: str = ""
    #: One-letter code in the structure.
    observed: str = ""
    #: One-letter code in the reference.
    expected: str = ""
    #: Position in the reference's numbering.
    uniprot_position: Optional[int] = None
    #: substitution | insertion | deletion
    kind: str = "substitution"
    #: What SEQADV says about this position, if anything.
    declared: str = ""
    #: True when SEQADV and the alignment agree that this position differs.
    corroborated: bool = False
    #: UniProt's own annotation of this exact substitution, when it has one.
    reference_annotation: str = ""
    #: Set when the caller supplies binding-site residues.
    in_binding_site: Optional[bool] = None
    #: Which reference this position was compared against. A chain can map
    #: to more than one, so a difference is meaningless without it.
    accession: str = ""
    entry_name: str = ""

    @property
    def label(self) -> str:
        """Conventional mutation label in the structure's numbering."""
        if self.kind == "insertion":
            return f"{self.observed}{self.resseq}ins"
        if self.kind == "deletion":
            return f"{self.expected}{self.uniprot_position}del"
        return f"{self.expected}{self.resseq}{self.observed}"

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["label"] = self.label
        return data


@dataclass
class Segment:
    """One DBREF-defined stretch of a chain, checked against one reference.

    Chains are not single proteins. A DBREF record covers a residue range,
    and a chain can carry several: the engineered fusions that made GPCR
    crystallography possible splice a soluble protein into an intracellular
    loop, so chain A of 2RH1 is beta-2 adrenergic receptor 1-230, T4
    lysozyme 1002-1161, then receptor 263-365 again. Aligning such a chain
    against any one of those references reports the other protein's residues
    as mutations -- 24 of them, in that case, every one an artifact.
    """

    chain: str
    accession: str
    entry_name: str = ""
    protein_name: str = ""
    #: The residue range this segment covers, in the structure's numbering.
    pdb_begin: int = 0
    pdb_end: int = 0
    reference_length: Optional[int] = None
    declared_offset: Optional[int] = None
    observed_offset: Optional[int] = None
    identity: Optional[float] = None
    n_compared: int = 0
    ok: bool = False
    error: str = ""

    @property
    def range_label(self) -> str:
        return f"{self.pdb_begin}-{self.pdb_end}"


@dataclass
class ChainVariants:
    """The verdict for one chain, across every reference it maps to."""

    chain: str
    ok: bool = False
    error: str = ""
    #: One entry per DBREF record covering this chain, in residue order.
    segments: list[Segment] = field(default_factory=list)
    #: Positions where the structure and its reference disagree, excluding
    #: tags and cloning artifacts, which go in ``construct_additions``.
    differences: list[Difference] = field(default_factory=list)
    #: Declared tags, artifacts and linkers: expected, and not findings.
    construct_additions: list[SeqAdv] = field(default_factory=list)
    #: SEQADV declared a change here but the alignment did not find one.
    declared_not_found: list[SeqAdv] = field(default_factory=list)
    #: Residues covered by no DBREF record at all: linkers between fused
    #: domains, undeclared tags, and anything the depositors left
    #: unassigned. Not compared against anything, and said so.
    uncovered: list[tuple[int, str]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def primary(self) -> Optional[Segment]:
        """The segment covering the most residues: the chain's main protein."""
        checked = [s for s in self.segments if s.ok]
        if not checked:
            return self.segments[0] if self.segments else None
        return max(checked, key=lambda s: s.n_compared)

    @property
    def accession(self) -> str:
        primary = self.primary
        return primary.accession if primary else ""

    @property
    def entry_name(self) -> str:
        primary = self.primary
        return primary.entry_name if primary else ""

    @property
    def n_compared(self) -> int:
        return sum(s.n_compared for s in self.segments)

    @property
    def is_fusion(self) -> bool:
        """Whether this chain carries more than one distinct protein."""
        return len({s.accession for s in self.segments if s.accession}) > 1

    @property
    def mutations(self) -> list[Difference]:
        """Substitutions only: the ones that change a side chain."""
        return [d for d in self.differences if d.kind == "substitution"]

    @property
    def site_mutations(self) -> list[Difference]:
        return [d for d in self.mutations if d.in_binding_site]

    def to_dict(self) -> dict[str, Any]:
        return {
            "chain": self.chain,
            "ok": self.ok,
            "error": self.error,
            "accession": self.accession,
            "entry_name": self.entry_name,
            "is_fusion": self.is_fusion,
            "n_compared": self.n_compared,
            "segments": [asdict(s) for s in self.segments],
            "differences": [d.to_dict() for d in self.differences],
            "construct_additions": [asdict(s) for s in self.construct_additions],
            "declared_not_found": [asdict(s) for s in self.declared_not_found],
            "uncovered": [list(u) for u in self.uncovered],
            "notes": list(self.notes),
            "mutations": [d.label for d in self.mutations],
            "site_mutations": [d.label for d in self.site_mutations],
        }


@dataclass
class UniProtEntry:
    """The reference sequence and the annotations needed to read it."""

    accession: str
    entry_name: str = ""
    protein_name: str = ""
    sequence: str = ""
    #: (position, original, alternative) -> description, for the features
    #: that name a specific substitution.
    substitutions: dict[tuple[int, str, str], str] = field(default_factory=dict)

    def annotation_for(self, position: int, original: str, alternative: str) -> str:
        return self.substitutions.get((position, original, alternative), "")


# ---------------------------------------------------------------------------
# Header records
# ---------------------------------------------------------------------------


def parse_dbref(structure: Structure) -> dict[str, list[DbRef]]:
    """Read DBREF records, grouped by chain and ordered by residue.

    A chain maps to a *list* of references, not one. Fusion constructs,
    chimeras and multi-domain chains each carry several DBREF records
    covering different residue ranges, and keeping only one -- the obvious
    thing to do with a dict -- means aligning a whole chain against a
    reference that covers part of it, which turns every residue of the other
    protein into a reported mutation.

    Parsed by column, like every other PDB record in this toolkit:
    whitespace splitting breaks on the entry names and blank fields that
    these records routinely carry.

    DBREF1/DBREF2 pairs, used when an accession is too long for the
    single-line form, are read as well; the chain appears in DBREF1 and the
    accession with its range in the DBREF2 that follows.
    """
    refs: dict[str, list[DbRef]] = {}
    pending: dict[str, tuple[str, int, int]] = {}

    def add(ref: DbRef) -> None:
        refs.setdefault(ref.chain, []).append(ref)

    for line in structure.lines:
        record = line[:6].strip()

        if record == "DBREF":
            try:
                chain = line[12].strip() or " "
                ref = DbRef(
                    chain=chain,
                    pdb_begin=int(line[14:18]),
                    pdb_end=int(line[20:24]),
                    database=line[26:32].strip(),
                    accession=line[33:41].strip(),
                    entry_name=line[42:54].strip(),
                    db_begin=int(line[55:60]),
                    db_end=int(line[62:67]),
                )
            except (ValueError, IndexError):
                log.debug("unreadable DBREF line: %s", line.rstrip())
                continue
            add(ref)

        elif record == "DBREF1":
            try:
                chain = line[12].strip() or " "
                pending[chain] = (
                    line[26:32].strip(),
                    int(line[14:18]),
                    int(line[20:24]),
                )
            except (ValueError, IndexError):
                log.debug("unreadable DBREF1 line: %s", line.rstrip())

        elif record == "DBREF2":
            try:
                chain = line[12].strip() or " "
                database, pdb_begin, pdb_end = pending.pop(chain, ("", 0, 0))
                if not database:
                    continue
                add(
                    DbRef(
                        chain=chain,
                        pdb_begin=pdb_begin,
                        pdb_end=pdb_end,
                        database=database,
                        accession=line[18:40].strip(),
                        entry_name="",
                        db_begin=int(line[45:55]),
                        db_end=int(line[57:67]),
                    )
                )
            except (ValueError, IndexError):
                log.debug("unreadable DBREF2 line: %s", line.rstrip())

    for entries in refs.values():
        entries.sort(key=lambda r: r.pdb_begin)
    return refs


def parse_seqadv(structure: Structure) -> list[SeqAdv]:
    """Read SEQADV records: the depositors' own list of differences."""
    entries: list[SeqAdv] = []
    for line in structure.lines:
        if line[:6].strip() != "SEQADV":
            continue
        try:
            resseq_text = line[18:22].strip()
            db_position_text = line[43:48].strip()
            entries.append(
                SeqAdv(
                    chain=line[16].strip() or " ",
                    resseq=int(resseq_text) if resseq_text else 0,
                    icode=line[22].strip(),
                    resname=line[12:15].strip(),
                    accession=line[29:38].strip(),
                    db_resname=line[39:42].strip(),
                    db_position=int(db_position_text) if db_position_text else None,
                    annotation=line[49:70].strip().upper(),
                )
            )
        except (ValueError, IndexError):
            log.debug("unreadable SEQADV line: %s", line.rstrip())
            continue
    return entries


# ---------------------------------------------------------------------------
# UniProt
# ---------------------------------------------------------------------------


def _request(url: str, timeout: float) -> bytes:
    request = urllib.request.Request(
        url,
        headers={
            # Generic client identifier: no user or project details.
            "User-Agent": "vinakit/0.1 (structure-based docking toolkit)",
            "Accept": "application/json, text/plain",
        },
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def fetch_uniprot(
    accession: str,
    *,
    cache_dir: Optional[Path] = None,
    timeout: float = 30.0,
) -> UniProtEntry:
    """Download a UniProt entry's sequence and substitution annotations.

    Raises rather than returning an empty entry: a reference that could not
    be fetched has to stop the check, not produce a comparison against an
    empty string.
    """
    accession = accession.strip().upper()
    if not re.fullmatch(r"[A-Z0-9]{6,10}(-\d+)?", accession):
        raise ValueError(f"{accession!r} is not a UniProt accession")

    cache_dir = Path(cache_dir) if cache_dir else Path.cwd() / ".vinakit-cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    cached = cache_dir / f"uniprot-{accession}.json"

    if cached.exists() and cached.stat().st_size > 0:
        log.info("using cached UniProt entry %s", cached)
        try:
            return _entry_from_json(accession, json.loads(cached.read_text()))
        except (ValueError, KeyError) as exc:
            log.debug("cached UniProt entry unusable (%s); refetching", exc)

    # Only the fields that are used. Asking for the whole record pulls
    # several hundred kilobytes of cross-references that nothing here reads.
    query = urllib.parse.urlencode(
        {"fields": "accession,id,protein_name,sequence,ft_variant,ft_mutagen"}
    )
    url = f"{UNIPROT_BASE}/{urllib.parse.quote(accession)}.json?{query}"
    log.info("fetching %s", url)

    try:
        raw = _request(url, timeout)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise FileNotFoundError(
                f"UniProt has no entry {accession} (HTTP 404). The structure's "
                "DBREF record names it, so either the accession has been "
                "withdrawn or it was merged into another entry."
            ) from exc
        raise RuntimeError(
            f"could not fetch UniProt {accession}: HTTP {exc.code} {exc.reason}"
        ) from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(
            f"could not reach UniProt to fetch {accession}: {exc.reason}.\n"
            "  Mutation detection needs the reference sequence; without it "
            "the check is skipped rather than guessed."
        ) from exc

    try:
        payload = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise RuntimeError(f"UniProt returned something that is not JSON: {exc}") from exc

    entry = _entry_from_json(accession, payload)
    cached.write_text(json.dumps(payload))
    return entry


def _entry_from_json(accession: str, payload: dict[str, Any]) -> UniProtEntry:
    sequence = (payload.get("sequence") or {}).get("value", "")
    if not sequence:
        raise ValueError(f"UniProt entry {accession} carries no sequence")

    description = payload.get("proteinDescription") or {}
    recommended = description.get("recommendedName") or {}
    protein_name = (recommended.get("fullName") or {}).get("value", "")

    entry = UniProtEntry(
        accession=payload.get("primaryAccession", accession),
        entry_name=payload.get("uniProtkbId", ""),
        protein_name=protein_name,
        sequence=sequence,
    )

    for feature in payload.get("features", []) or []:
        alternative = feature.get("alternativeSequence") or {}
        original = alternative.get("originalSequence") or ""
        alternatives = alternative.get("alternativeSequences") or []
        location = (feature.get("location") or {}).get("start") or {}
        position = location.get("value")
        if not original or not alternatives or position is None:
            continue
        kind = feature.get("type", "")
        description_text = feature.get("description", "")
        for candidate in alternatives:
            if len(candidate) != 1:
                continue
            label = f"{kind}: {description_text}" if description_text else kind
            entry.substitutions.setdefault(
                (int(position), original, candidate), label
            )

    return entry


# ---------------------------------------------------------------------------
# Alignment
# ---------------------------------------------------------------------------


def _align(observed: str, reference: str):
    """Align an observed chain against its reference sequence.

    Scoring differs from the SEQRES reconciliation in ``pdbio``: there, gaps
    belong on the observed side because unobserved residues are the norm.
    Here both sides can legitimately gap -- the construct is a fragment of
    the reference, and may carry tag residues the reference does not have --
    so terminal gaps are free and internal gaps are merely expensive.
    """
    try:
        from Bio import Align
    except ImportError:
        return None

    from .pdbio import _set_first_available

    aligner = Align.PairwiseAligner()
    aligner.mode = "global"
    aligner.match_score = 2.0
    # A mismatch has to stay cheaper than a gap pair, or a genuine point
    # mutation is reported as a deletion next to an insertion.
    aligner.mismatch_score = -1.0
    aligner.open_gap_score = -10.0
    aligner.extend_gap_score = -0.5
    if not _set_first_available(
        aligner,
        [("end_gap_score", 0.0)],
        [("target_end_gap_score", 0.0), ("query_end_gap_score", 0.0)],
    ):
        return None

    try:
        return aligner.align(observed, reference)[0]
    except (ValueError, IndexError, OverflowError) as exc:
        log.debug("alignment failed: %s", exc)
        return None


# ---------------------------------------------------------------------------
# The check
# ---------------------------------------------------------------------------


def _compare_segment(
    chain: str,
    residues: list,
    ref: DbRef,
    entry: UniProtEntry,
    declared: dict[tuple[str, int, str], SeqAdv],
) -> tuple[Segment, list[Difference], set[tuple[str, int, str]]]:
    """Align one DBREF segment against its reference and read off the diffs.

    ``residues`` are only those the segment covers. Returns the segment's
    own verdict, the differences found in it, and the residue keys it
    accounted for, so the caller can tell which positions were examined.
    """
    segment = Segment(
        chain=chain,
        accession=ref.accession,
        entry_name=entry.entry_name or ref.entry_name,
        protein_name=entry.protein_name,
        pdb_begin=ref.pdb_begin,
        pdb_end=ref.pdb_end,
        reference_length=len(entry.sequence),
        declared_offset=ref.offset,
    )

    observed = "".join(r.one_letter for r in residues)
    if not observed:
        segment.error = (
            f"no standard amino-acid residues in {ref.pdb_begin}-{ref.pdb_end}"
        )
        return segment, [], set()

    alignment = _align(observed, entry.sequence)
    if alignment is None:
        segment.error = (
            f"could not align residues {ref.pdb_begin}-{ref.pdb_end} against "
            f"{ref.accession}. Biopython is required for this check."
        )
        return segment, [], set()

    matched = 0
    compared = 0
    offsets: dict[int, int] = {}
    differences: list[Difference] = []
    accounted: set[tuple[str, int, str]] = set()
    aligned_observed: set[int] = set()

    for block_observed, block_reference in zip(*alignment.aligned):
        # Biopython hands back numpy integers here. Carried into the record
        # they reach json.dumps, which refuses int64 and takes the whole run
        # down at the point where the report is written -- after the docking
        # has already been paid for. Casting at the boundary is cheaper than
        # teaching every consumer about numpy.
        o_start, o_end = int(block_observed[0]), int(block_observed[1])
        r_start = int(block_reference[0])
        for step in range(o_end - o_start):
            o_index = o_start + step
            r_index = r_start + step
            residue = residues[o_index]
            aligned_observed.add(o_index)
            compared += 1
            offset = (r_index + 1) - residue.resseq
            offsets[offset] = offsets.get(offset, 0) + 1

            key = _key(chain, residue.resseq, residue.icode)
            accounted.add(key)

            if observed[o_index] == entry.sequence[r_index]:
                matched += 1
                continue

            annotation = declared.get(key)
            differences.append(
                Difference(
                    chain=chain,
                    resseq=residue.resseq,
                    icode=residue.icode.strip(),
                    observed=observed[o_index],
                    expected=entry.sequence[r_index],
                    uniprot_position=r_index + 1,
                    kind="substitution",
                    declared=annotation.annotation if annotation else "",
                    corroborated=bool(annotation and annotation.is_mutation),
                    reference_annotation=entry.annotation_for(
                        r_index + 1, entry.sequence[r_index], observed[o_index]
                    ),
                    accession=ref.accession,
                    entry_name=segment.entry_name,
                )
            )

    segment.n_compared = compared
    segment.identity = matched / compared if compared else None
    if offsets:
        segment.observed_offset = max(offsets.items(), key=lambda kv: kv[1])[0]

    if segment.identity is not None and segment.identity < MIN_IDENTITY:
        segment.error = (
            f"residues {ref.pdb_begin}-{ref.pdb_end} match {ref.accession} at "
            f"only {segment.identity * 100:.0f}% identity over {compared} "
            "aligned residues. That is too low to read differences from: the "
            "positions would be alignment artifacts as often as real "
            "mutations. Check that the DBREF accession is right for this "
            "range."
        )
        # The residues were examined, so they are still accounted for; the
        # differences are dropped because they cannot be trusted.
        return segment, [], accounted

    # Residues inside this segment that the alignment could not place. A
    # declared tag or artifact is expected here and is reported separately.
    for index, residue in enumerate(residues):
        if index in aligned_observed:
            continue
        key = _key(chain, residue.resseq, residue.icode)
        accounted.add(key)
        annotation = declared.get(key)
        if annotation is not None and not annotation.is_mutation:
            continue
        differences.append(
            Difference(
                chain=chain,
                resseq=residue.resseq,
                icode=residue.icode.strip(),
                observed=residue.one_letter,
                kind="insertion",
                declared=annotation.annotation if annotation else "",
                corroborated=annotation is not None,
                accession=ref.accession,
                entry_name=segment.entry_name,
            )
        )

    segment.ok = True
    return segment, differences, accounted


def check_chain(
    structure: Structure,
    chain: str,
    *,
    model: int = 1,
    cache_dir: Optional[Path] = None,
    site_residues: Optional[set[str]] = None,
    entries: Optional[dict[str, UniProtEntry]] = None,
) -> ChainVariants:
    """Compare one chain against the UniProt reference(s) it maps to.

    ``site_residues`` are labels of the form ``A:790``, as the rest of the
    toolkit writes them; when given, each mutation is marked according to
    whether it falls in the binding site, which is what decides whether a
    mutation matters to a docking run.

    ``entries`` lets a caller pass already-fetched references, keyed by
    accession, so a multi-chain structure costs one request per distinct
    reference rather than one per chain.
    """
    result = ChainVariants(chain=chain)
    entries = dict(entries or {})

    refs = parse_dbref(structure).get(chain, [])
    if not refs:
        result.error = (
            f"chain {chain} has no DBREF record, so there is no reference "
            "sequence to compare it against. This is normal for predicted "
            "models and for files that have had their headers stripped. "
            "vinakit will not pick an accession by sequence similarity: a "
            "mutation report is only meaningful against the sequence the "
            "depositors said this construct came from."
        )
        return result

    uniprot_refs = [r for r in refs if r.is_uniprot]
    if not uniprot_refs:
        named = ", ".join(sorted({f"{r.database} {r.accession}" for r in refs}))
        result.error = (
            f"chain {chain} references {named}, not UniProt. Only UniProt "
            "references are checked."
        )
        return result

    residues = [
        r
        for r in structure.polymer_residues(model)
        if r.chain == chain and r.one_letter != "X"
    ]
    if not residues:
        result.error = f"chain {chain} has no standard amino-acid residues"
        return result

    declared = {
        _key(s.chain, s.resseq, s.icode): s
        for s in parse_seqadv(structure)
        if s.chain.strip() == chain.strip()
    }
    result.construct_additions = [s for s in declared.values() if not s.is_mutation]

    differences: list[Difference] = []
    accounted: set[tuple[str, int, str]] = set()
    fetch_errors: list[str] = []

    for ref in uniprot_refs:
        entry = entries.get(ref.accession)
        if entry is None:
            try:
                entry = fetch_uniprot(ref.accession, cache_dir=cache_dir)
            except (FileNotFoundError, RuntimeError, ValueError) as exc:
                fetch_errors.append(str(exc))
                result.segments.append(
                    Segment(
                        chain=chain,
                        accession=ref.accession,
                        entry_name=ref.entry_name,
                        pdb_begin=ref.pdb_begin,
                        pdb_end=ref.pdb_end,
                        declared_offset=ref.offset,
                        error=str(exc),
                    )
                )
                continue
            entries[ref.accession] = entry

        covered = [
            r for r in residues if ref.pdb_begin <= r.resseq <= ref.pdb_end
        ]
        segment, segment_differences, segment_accounted = _compare_segment(
            chain, covered, ref, entry, declared
        )
        result.segments.append(segment)
        differences.extend(segment_differences)
        accounted |= segment_accounted

    if not any(s.ok for s in result.segments):
        result.error = (
            fetch_errors[0]
            if fetch_errors
            else "; ".join(s.error for s in result.segments if s.error)
            or f"chain {chain} could not be compared against any reference"
        )
        return result

    # Residues no DBREF range covers: linkers between fused domains, and
    # undeclared tags. Listed, never compared -- there is nothing to compare
    # them against, and inventing a reference for them is how the fusion
    # case went wrong in the first place.
    for residue in residues:
        key = _key(chain, residue.resseq, residue.icode)
        if key in accounted:
            continue
        if key in declared and not declared[key].is_mutation:
            continue
        result.uncovered.append((residue.resseq, residue.resname))

    if site_residues:
        for difference in differences:
            label = f"{difference.chain}:{difference.resseq}{difference.icode}"
            difference.in_binding_site = label in site_residues

    differences.sort(key=lambda d: (d.resseq if d.resseq is not None else 0))
    result.differences = differences
    result.ok = True
    _add_notes(result)
    return result


def _add_notes(result: ChainVariants) -> None:
    """Attach the caveats a reader needs to interpret the numbers."""
    if result.is_fusion:
        parts = ", ".join(
            f"{s.accession}"
            + (f" ({s.entry_name})" if s.entry_name else "")
            + f" over {s.range_label}"
            for s in result.segments
        )
        result.notes.append(
            f"chain {result.chain} is a fusion or chimera: {parts}. Each "
            "range was compared against its own reference. If the docking "
            "target is one of these proteins, the others are crystallisation "
            "scaffolds and their residues should not be in the binding site."
        )

    for segment in result.segments:
        if not segment.ok:
            if segment.error:
                result.notes.append(
                    f"{segment.accession} over {segment.range_label}: "
                    f"{segment.error}"
                )
            continue
        if (
            segment.declared_offset is not None
            and segment.observed_offset is not None
            and segment.declared_offset != segment.observed_offset
        ):
            result.notes.append(
                f"DBREF says residues {segment.range_label} are offset by "
                f"{segment.declared_offset} from {segment.accession}, but the "
                f"alignment puts them at {segment.observed_offset}. The usual "
                "cause is that the reference entry has been renumbered since "
                "the structure was deposited -- UniProt entries are revised, "
                "and the PDB does not record which version an entry was "
                "deposited against. Residue labels below use the structure's "
                "own numbering and are right for this file; the UniProt "
                "positions should be treated as approximate."
            )
        elif segment.observed_offset:
            result.notes.append(
                f"Residues {segment.range_label} are numbered "
                f"{segment.observed_offset:+d} from {segment.accession}'s, so "
                f"{segment.accession} position "
                f"{segment.pdb_begin + segment.observed_offset} is residue "
                f"{segment.pdb_begin} here. Labels below use the structure's "
                "numbering."
            )

    undeclared = [d for d in result.mutations if not d.corroborated and not d.declared]
    if undeclared:
        result.notes.append(
            f"{len(undeclared)} substitution(s) are not declared in any "
            "SEQADV record: "
            + ", ".join(d.label for d in undeclared)
            + ". The PDB does not record which version of the UniProt "
            "sequence an entry was deposited against, so an undeclared "
            "difference can be a real mutation the depositors did not "
            "annotate, or a revision of the reference sequence since "
            "deposition. Check the ones that matter against the entry's "
            "primary citation."
        )

    if result.declared_not_found:
        result.notes.append(
            "SEQADV declares "
            + ", ".join(s.label for s in result.declared_not_found)
            + ", but the coordinates agree with the reference at those "
            "positions. The declaration describes the expressed construct; "
            "the coordinates are what will be docked into."
        )

    if result.construct_additions:
        result.notes.append(
            f"{len(result.construct_additions)} residue(s) are declared tags "
            "or cloning artifacts and are not counted as mutations: "
            + ", ".join(
                f"{s.resname}{s.resseq} ({s.annotation.lower()})"
                for s in result.construct_additions[:8]
            )
            + ("..." if len(result.construct_additions) > 8 else "")
        )

    if result.uncovered:
        shown = ", ".join(f"{name}{seq}" for seq, name in result.uncovered[:8])
        result.notes.append(
            f"{len(result.uncovered)} residue(s) fall outside every DBREF "
            f"range and were not compared against anything: {shown}"
            + ("..." if len(result.uncovered) > 8 else "")
            + ". These are usually linkers or undeclared tags."
        )


def check_structure(
    structure: Structure,
    *,
    chains: Optional[list[str]] = None,
    model: int = 1,
    cache_dir: Optional[Path] = None,
    site_residues: Optional[set[str]] = None,
) -> list[ChainVariants]:
    """Check every chain, fetching each distinct reference entry once."""
    wanted = chains if chains is not None else structure.chains(model)
    refs = parse_dbref(structure)

    entries: dict[str, UniProtEntry] = {}
    accessions = {
        ref.accession
        for chain in wanted
        for ref in refs.get(chain, [])
        if ref.is_uniprot
    }
    for accession in sorted(accessions):
        try:
            entries[accession] = fetch_uniprot(accession, cache_dir=cache_dir)
        except (FileNotFoundError, RuntimeError, ValueError) as exc:
            log.debug("could not fetch %s: %s", accession, exc)

    return [
        check_chain(
            structure,
            chain,
            model=model,
            cache_dir=cache_dir,
            site_residues=site_residues,
            entries=entries,
        )
        for chain in wanted
    ]


def summarise(results: list[ChainVariants]) -> str:
    """A short block for the run summary."""
    if not results:
        return "no chains were checked for mutations"

    lines: list[str] = []
    for result in results:
        if not result.ok:
            lines.append(f"chain {result.chain}: not checked")
            lines.append(f"  {result.error}")
            continue

        reference = result.accession
        if result.entry_name:
            reference = f"{result.accession} ({result.entry_name})"
        if result.is_fusion:
            reference += f" + {len(result.segments) - 1} other segment(s)"

        mutations = result.mutations
        if not mutations:
            lines.append(
                f"chain {result.chain}: matches {reference} at every one of "
                f"{result.n_compared} aligned residues"
            )
        else:
            site = [m for m in mutations if m.in_binding_site]
            headline = (
                f"chain {result.chain}: {len(mutations)} substitution(s) "
                f"from {reference}"
            )
            if site:
                headline += f", {len(site)} IN THE BINDING SITE"
            lines.append(headline)
            for mutation in mutations:
                marks = []
                if mutation.in_binding_site:
                    marks.append("BINDING SITE")
                if result.is_fusion and mutation.entry_name:
                    marks.append(f"in {mutation.entry_name}")
                if mutation.declared:
                    marks.append(mutation.declared.lower())
                elif not mutation.corroborated:
                    marks.append("not declared in SEQADV")
                if mutation.reference_annotation:
                    marks.append(mutation.reference_annotation)
                suffix = f" [{'; '.join(marks)}]" if marks else ""
                lines.append(f"  {mutation.label}{suffix}")

        insertions = [d for d in result.differences if d.kind == "insertion"]
        if insertions:
            lines.append(
                f"  {len(insertions)} residue(s) present in the structure but "
                "not in the reference: "
                + ", ".join(d.label for d in insertions[:8])
                + ("..." if len(insertions) > 8 else "")
            )

        for note in result.notes:
            lines.append(f"  note: {note}")

    return "\n".join(lines)
