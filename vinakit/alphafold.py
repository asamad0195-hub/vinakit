"""
Predicted structures from the AlphaFold Protein Structure Database.

A predicted model is not a crystal structure, and almost everything this
toolkit does to a receptor assumes it is looking at an experiment. The
differences that matter here, in the order they bite:

**There is no ligand, so there is no binding site.** An AlphaFold entry
contains one protein chain and nothing else: no co-crystal ligand, no
waters, no ions, no SITE records, no header. Every automatic route this
toolkit has for finding a pocket reads one of those. So a predicted
structure arrives with the site question unanswered, and the run either
names residues explicitly or docks blind. That is not a limitation worth
hiding behind a default; it is the first thing to say.

**Confidence varies enormously within one model.** pLDDT is a per-residue
self-estimate, written into the B-factor column, and the published bands
are: above 90 very high, 70 to 90 confident, 50 to 70 low, below 50 very
low and usually disordered rather than merely uncertain. Full-length
entries routinely mix all four. EGFR's model is 1210 residues of which
23% are below 50 -- those residues have coordinates, they are drawn, they
will enter a grid box and score interactions, and they mean nothing. A
mean over the whole chain hides this, which is why the site's own
residues are scored separately below.

**The version is not stable.** Models are rebuilt; file URLs carry the
version. Today ``AF-P00533-F1-model_v4.pdb`` and ``_v5`` are both 404 and
only ``_v6`` exists. So the version is never constructed here: the API is
asked, and the ``pdbUrl`` it returns is fetched. A hardcoded version is a
link that works until it quietly does not.

What this module will not do is decide whether a prediction is good
enough to dock into. It reports pLDDT where the docking will happen and
leaves the judgement with the person doing the science.
"""

from __future__ import annotations

import json
import logging
import re
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from statistics import mean
from typing import Any, Optional

log = logging.getLogger(__name__)

#: Resolves an accession to the current model, whatever its version.
ALPHAFOLD_API = "https://alphafold.ebi.ac.uk/api/prediction/{accession}"

#: Generic client identifier: no user or project details.
USER_AGENT = "vinakit/0.1 (structure-based docking toolkit)"

#: UniProt accessions, both the six- and ten-character forms.
UNIPROT_RE = re.compile(
    r"^(?:[OPQ][0-9][A-Z0-9]{3}[0-9]|[A-NR-Z][0-9](?:[A-Z][A-Z0-9]{2}[0-9]){1,2})$"
)

#: ``alphafold:P00533``, ``af:P00533`` or ``AF-P00533``.
PREFIX_RE = re.compile(r"^(?:alphafold|af)[:\-]", re.IGNORECASE)

#: The published pLDDT bands, worst first. Order matters: ``band`` walks it.
PLDDT_BANDS: tuple[tuple[float, str], ...] = (
    (50.0, "very low"),
    (70.0, "low"),
    (90.0, "confident"),
    (float("inf"), "very high"),
)

#: Below this, a residue's placement is not usable for docking.
PLDDT_USABLE = 70.0


def band(plddt: float) -> str:
    """Name the published confidence band a pLDDT value falls in."""
    for ceiling, name in PLDDT_BANDS:
        if plddt < ceiling:
            return name
    return "very high"


def looks_like_alphafold(source: str) -> bool:
    """Whether this source names an AlphaFold entry rather than a PDB ID.

    A bare UniProt accession counts. The two namespaces do not collide:
    PDB IDs are four characters beginning with a digit, and no UniProt
    accession has that shape.
    """
    text = source.strip()
    if PREFIX_RE.match(text):
        return True
    return bool(UNIPROT_RE.match(text.upper()))


def accession_from(source: str) -> str:
    """Pull the bare accession out of any accepted spelling."""
    text = PREFIX_RE.sub("", source.strip()).upper()
    # AF-P00533-F1 and the like: keep the middle field.
    if text.startswith("AF-"):
        text = text[3:]
    text = text.split("-F")[0]
    if not UNIPROT_RE.match(text):
        raise ValueError(
            f"{source!r} does not contain a UniProt accession.\n"
            "  Expected something like P00533, alphafold:P00533 or "
            "AF-P00533-F1."
        )
    return text


@dataclass
class AlphaFoldModel:
    """A predicted structure, and what the database says about it."""

    accession: str
    entry_id: str
    version: int
    path: Path
    gene: str = ""
    uniprot_id: str = ""
    description: str = ""
    organism: str = ""
    created: str = ""
    sequence: str = ""
    #: Mean pLDDT over the whole chain, as the database reports it.
    mean_plddt: float = 0.0
    #: Published fractions, each 0-1.
    fraction_very_low: float = 0.0
    fraction_low: float = 0.0
    fraction_confident: float = 0.0
    fraction_very_high: float = 0.0
    source_url: str = ""
    notes: list[str] = field(default_factory=list)

    @property
    def label(self) -> str:
        name = self.gene or self.uniprot_id or self.accession
        return f"{self.entry_id} ({name}, AlphaFold v{self.version})"

    @property
    def fraction_unusable(self) -> float:
        """Share of the chain below the confident band."""
        return self.fraction_very_low + self.fraction_low

    def summary_lines(self) -> list[str]:
        """What to print about this model before anything is docked."""
        lines = [
            f"predicted structure: {self.label}",
            f"  {self.description}" if self.description else "",
            f"  organism : {self.organism}" if self.organism else "",
            f"  built    : {self.created[:10]}" if self.created else "",
            f"  mean pLDDT {self.mean_plddt:.1f} ({band(self.mean_plddt)})",
            (
                "  per-residue confidence: "
                f"{_pct(self.fraction_very_high)}% very high, "
                f"{_pct(self.fraction_confident)}% confident, "
                f"{_pct(self.fraction_low)}% low, "
                f"{_pct(self.fraction_very_low)}% very low"
            ),
        ]
        return [line for line in lines if line]


def _pct(fraction: float) -> int:
    """A fraction as whole per cent, rounding halves up.

    Python's format rounds a half to the nearest even number, so 0.065
    formats as 6% while the interface, which rounds in JavaScript, shows
    7% for the same number. The discrepancy is one per cent and entirely
    cosmetic, but two views of one figure disagreeing invites the
    question of which is wrong, and the answer -- neither, they round
    differently -- is not worth anyone's time to rediscover.
    """
    return int(fraction * 100 + 0.5)


def _request(url: str, *, timeout: float) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def fetch_alphafold(
    source: str,
    *,
    cache_dir: Optional[Path] = None,
    timeout: float = 60.0,
) -> AlphaFoldModel:
    """Download the current AlphaFold model for a UniProt accession.

    The version is resolved through the API rather than constructed, so
    this keeps working when the database is rebuilt.
    """
    accession = accession_from(source)
    cache_dir = Path(cache_dir) if cache_dir else Path.cwd() / ".vinakit-cache"
    cache_dir.mkdir(parents=True, exist_ok=True)

    meta_path = cache_dir / f"alphafold-{accession}.json"
    record: Optional[dict[str, Any]] = None
    if meta_path.exists() and meta_path.stat().st_size > 0:
        try:
            record = json.loads(meta_path.read_text())
            log.info("using cached AlphaFold metadata %s", meta_path)
        except json.JSONDecodeError:
            record = None

    if record is None:
        url = ALPHAFOLD_API.format(accession=accession)
        log.info("fetching %s", url)
        try:
            payload = json.loads(_request(url, timeout=timeout))
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise FileNotFoundError(
                    f"AlphaFold has no model for {accession} (HTTP 404).\n"
                    "  The database covers UniProt entries, not PDB IDs, "
                    "and not every accession has a prediction. Check the "
                    "accession at https://alphafold.ebi.ac.uk/."
                ) from exc
            raise RuntimeError(
                f"AlphaFold returned HTTP {exc.code} {exc.reason} for "
                f"{accession}"
            ) from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(
                f"could not reach AlphaFold for {accession}: {exc.reason}.\n"
                "  If you are offline, pass a local PDB file instead."
            ) from exc

        if not payload:
            raise FileNotFoundError(
                f"AlphaFold returned no prediction for {accession}."
            )
        record = payload[0]
        meta_path.write_text(json.dumps(record, indent=2))

    pdb_url = record.get("pdbUrl")
    if not pdb_url:
        raise RuntimeError(
            f"AlphaFold's record for {accession} carries no PDB download "
            "link. Only mmCIF may be available for this entry; this "
            "toolkit needs the PDB format."
        )

    version = int(record.get("latestVersion") or 0)
    entry_id = str(record.get("entryId") or f"AF-{accession}-F1")
    structure_path = cache_dir / f"{entry_id}-v{version}.pdb"
    if not (structure_path.exists() and structure_path.stat().st_size > 0):
        log.info("fetching %s", pdb_url)
        try:
            text = _request(pdb_url, timeout=timeout).decode(
                "utf-8", errors="replace"
            )
        except urllib.error.HTTPError as exc:
            raise RuntimeError(
                f"could not download the AlphaFold model for {accession}: "
                f"HTTP {exc.code} {exc.reason} from {pdb_url}"
            ) from exc
        structure_path.write_text(text)

    model = AlphaFoldModel(
        accession=accession,
        entry_id=entry_id,
        version=version,
        path=structure_path,
        gene=str(record.get("gene") or ""),
        uniprot_id=str(record.get("uniprotId") or ""),
        description=str(record.get("uniprotDescription") or ""),
        organism=str(record.get("organismScientificName") or ""),
        created=str(record.get("modelCreatedDate") or ""),
        sequence=str(record.get("uniprotSequence") or ""),
        mean_plddt=float(record.get("globalMetricValue") or 0.0),
        fraction_very_low=float(record.get("fractionPlddtVeryLow") or 0.0),
        fraction_low=float(record.get("fractionPlddtLow") or 0.0),
        fraction_confident=float(record.get("fractionPlddtConfident") or 0.0),
        fraction_very_high=float(record.get("fractionPlddtVeryHigh") or 0.0),
        source_url=str(pdb_url),
    )

    # Said once, here, rather than left for the user to infer from an
    # empty site search later.
    model.notes.append(
        "A predicted model carries no ligand, no waters and no SITE "
        "records, so the binding site cannot be found automatically. "
        "Name the site residues, or dock blind and treat the result as a "
        "shortlist of regions."
    )
    if model.fraction_unusable >= 0.25:
        model.notes.append(
            f"{model.fraction_unusable:.0%} of this chain is below pLDDT 70. "
            "Those residues have coordinates but their placement is not "
            "reliable; a box that includes them will score contacts that "
            "mean nothing."
        )
    return model


# ---------------------------------------------------------------------------
# Per-residue confidence, where the docking actually happens
# ---------------------------------------------------------------------------


@dataclass
class SiteConfidence:
    """pLDDT over the residues a run will actually dock into."""

    residues: list[tuple[str, float]]
    mean_plddt: float
    worst: tuple[str, float]
    n_below_usable: int

    @property
    def usable(self) -> bool:
        return self.mean_plddt >= PLDDT_USABLE and self.n_below_usable == 0

    def message(self) -> str:
        if not self.residues:
            return "no site residues to score"
        head = (
            f"mean pLDDT {self.mean_plddt:.1f} ({band(self.mean_plddt)}) "
            f"over {len(self.residues)} site residue(s)"
        )
        if self.n_below_usable:
            head += (
                f"; {self.n_below_usable} below {PLDDT_USABLE:.0f}, "
                f"worst {self.worst[0]} at {self.worst[1]:.1f}"
            )
        return head


def site_confidence(structure, labels, *, model: int = 1) -> SiteConfidence:
    """Score the confidence of the residues named by ``labels``.

    ``labels`` are ``"A:790"``-style strings, as the grid box produces
    them. For an AlphaFold model the B-factor column holds pLDDT, so a
    residue's confidence is the mean over its atoms -- in practice they
    are identical, but averaging costs nothing and tolerates files where
    they are not.
    """
    wanted = {str(label).strip() for label in labels}
    scored: list[tuple[str, float]] = []
    for residue in structure.polymer_residues(model):
        label = f"{residue.chain}:{residue.resseq}"
        if label not in wanted:
            continue
        values = [atom.bfactor for atom in residue.heavy_atoms()]
        if values:
            scored.append((label, mean(values)))

    if not scored:
        return SiteConfidence([], 0.0, ("", 0.0), 0)

    worst = min(scored, key=lambda item: item[1])
    return SiteConfidence(
        residues=scored,
        mean_plddt=mean(value for _, value in scored),
        worst=worst,
        n_below_usable=sum(1 for _, value in scored if value < PLDDT_USABLE),
    )
