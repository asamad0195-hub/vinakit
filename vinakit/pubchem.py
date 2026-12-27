"""
Compounds from PubChem, by name, CID, SMILES or InChIKey.

What this is actually for
-------------------------

The useful thing PubChem does here is turn a name into a structure. "give
me erlotinib" is how people think about compounds, and getting from that
word to the right connectivity is a real problem: names are ambiguous,
salts and parent forms share them, and a typo silently returns a
different molecule rather than an error.

The 3D conformers are a smaller deal than they look. PubChem's 3D records
are computed conformers, not experimental geometry, and this toolkit
re-embeds every ligand from its connectivity before docking anyway --
Vina searches torsions itself, so the input conformer is a starting point
and not a result. So a 2D record is not a degraded outcome. It is the
same information minus a conformer that was going to be replaced. This
module says which one it got rather than implying the 3D one is better.

Being a good citizen of a shared service
----------------------------------------

PubChem publishes rate limits -- no more than 5 requests a second, 400 a
minute -- and answers HTTP 503 ``PUGREST.ServerBusy`` when they are
exceeded, by you or, on a shared address, by somebody else. A screening
library is exactly the workload that trips this, so requests are spaced
here rather than fired in a loop, and a 503 is retried with growing
delays instead of being reported as "compound not found". Those are
different failures and conflating them would send someone hunting for a
typo in a name that was perfectly correct.

One compound failing does not fail the batch. A library of five hundred
names will contain a few that PubChem cannot resolve, and the useful
behaviour is to return the ones that worked alongside a list of the ones
that did not, with the reason for each.
"""

from __future__ import annotations

import json
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

log = logging.getLogger(__name__)

PUG_REST = "https://pubchem.ncbi.nlm.nih.gov/rest/pug"

#: Generic client identifier: no user or project details.
USER_AGENT = "vinakit/0.1 (structure-based docking toolkit)"

#: PubChem allows 5 requests a second and 400 a minute.
#:
#: 0.34s rather than the obvious 0.2s, for two reasons. The first request
#: after a pause never waits -- there is nothing to wait for -- so a burst
#: of N requests takes N-1 intervals, and an interval sized to exactly
#: 5/s puts the leading edge of every burst over the limit. The second is
#: that the limit is shared by outbound address, not by user: on a NAT or
#: a cloud egress somebody else's traffic counts against the same budget,
#: which is why a perfectly polite client still sees ServerBusy. Pacing
#: at ~3/s stays under both bounds including the burst, uses a quarter of
#: the per-minute allowance, and costs seconds against a docking run
#: measured in minutes.
MIN_INTERVAL = 0.34

#: Retries for a 503. PubChem's busy signal is often transient, but on a
#: shared outbound address it can persist, so this gives up rather than
#: hammering a service that has asked for quiet.
MAX_RETRIES = 4
BACKOFF_BASE = 2.0

#: ``cid:2244`` or a bare number.
CID_RE = re.compile(r"^(?:cid[:\-])?(\d+)$", re.IGNORECASE)
#: ``pubchem:aspirin``.
PREFIX_RE = re.compile(r"^pubchem[:\-]", re.IGNORECASE)
#: 27 characters, hyphenated 14-10-1.
INCHIKEY_RE = re.compile(r"^[A-Z]{14}-[A-Z]{10}-[A-Z]$")

_last_request = 0.0


class PubChemError(RuntimeError):
    """PubChem could not answer. The message says which kind of could not."""


class NotFound(PubChemError):
    """PubChem answered, and has no such compound."""


@dataclass
class Compound:
    """One resolved compound."""

    query: str
    cid: int
    name: str = ""
    smiles: str = ""
    formula: str = ""
    molecular_weight: float = 0.0
    inchikey: str = ""
    iupac_name: str = ""
    #: The SDF as fetched, when one was asked for.
    sdf: str = ""
    #: True when the SDF carries a computed 3D conformer.
    three_d: bool = False
    notes: list[str] = field(default_factory=list)

    @property
    def label(self) -> str:
        return self.name or self.iupac_name or f"CID {self.cid}"

    @property
    def url(self) -> str:
        return f"https://pubchem.ncbi.nlm.nih.gov/compound/{self.cid}"


@dataclass
class Failure:
    """One compound that could not be resolved, and why."""

    query: str
    reason: str
    kind: str = "error"


def _throttle() -> None:
    """Keep requests below PubChem's published rate."""
    global _last_request
    elapsed = time.monotonic() - _last_request
    if elapsed < MIN_INTERVAL:
        time.sleep(MIN_INTERVAL - elapsed)
    _last_request = time.monotonic()


def _request(path: str, *, timeout: float = 60.0) -> bytes:
    """One PUG REST call, throttled, with backoff on a busy signal."""
    url = f"{PUG_REST}/{path}"
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})

    for attempt in range(MAX_RETRIES):
        _throttle()
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise NotFound(f"PubChem has no record matching {url}") from exc
            if exc.code in (503, 429):
                # Distinguished from "not found" deliberately: this says
                # nothing about whether the compound exists.
                if attempt == MAX_RETRIES - 1:
                    raise PubChemError(
                        "PubChem is refusing requests (HTTP "
                        f"{exc.code}, server busy) after {MAX_RETRIES} "
                        "attempts. This is a rate limit, not a missing "
                        "compound: the names may be perfectly valid. Wait "
                        "and retry, or supply the library as SMILES."
                    ) from exc
                delay = BACKOFF_BASE**attempt
                log.warning(
                    "PubChem busy (HTTP %s); retrying in %.0fs", exc.code, delay
                )
                time.sleep(delay)
                continue
            raise PubChemError(
                f"PubChem returned HTTP {exc.code} {exc.reason} for {url}"
            ) from exc
        except urllib.error.URLError as exc:
            raise PubChemError(
                f"could not reach PubChem: {exc.reason}.\n"
                "  If you are offline, supply the library as a local SMILES "
                "or SDF file instead."
            ) from exc

    raise PubChemError("exhausted retries against PubChem")  # pragma: no cover


def looks_like_pubchem(source: str) -> bool:
    """Whether this source asks for a PubChem lookup."""
    text = source.strip()
    return bool(PREFIX_RE.match(text) or CID_RE.match(text))


def _query_path(query: str) -> str:
    """The PUG REST namespace for whatever the user typed.

    Ordered by how unambiguous each form is. A CID is exact, an InChIKey
    is exact, and a name is a search -- so a name is tried last, and only
    after the forms that cannot be misread.
    """
    text = PREFIX_RE.sub("", query.strip())

    match = CID_RE.match(text)
    if match:
        return f"compound/cid/{match.group(1)}"
    if INCHIKEY_RE.match(text.upper()):
        return f"compound/inchikey/{urllib.parse.quote(text.upper())}"
    return f"compound/name/{urllib.parse.quote(text)}"


#: Properties worth having. SMILES is requested under its current name
#: with the pre-2025 spelling as a fallback, because PubChem renamed it
#: and both are in the wild.
_PROPERTIES = "MolecularFormula,MolecularWeight,InChIKey,IUPACName,Title"


def resolve(query: str, *, timeout: float = 60.0) -> Compound:
    """Turn a name, CID or InChIKey into a compound with its properties."""
    base = _query_path(query)
    raw = _request(f"{base}/property/{_PROPERTIES},SMILES/JSON", timeout=timeout)
    try:
        payload = json.loads(raw)
        rows = payload["PropertyTable"]["Properties"]
    except (json.JSONDecodeError, KeyError) as exc:
        raise PubChemError(
            f"could not read PubChem's answer for {query!r}"
        ) from exc
    if not rows:
        raise NotFound(f"PubChem returned no compound for {query!r}")

    row: dict[str, Any] = rows[0]
    compound = Compound(
        query=query,
        cid=int(row.get("CID", 0)),
        name=str(row.get("Title") or ""),
        smiles=str(row.get("SMILES") or row.get("CanonicalSMILES") or ""),
        formula=str(row.get("MolecularFormula") or ""),
        molecular_weight=float(row.get("MolecularWeight") or 0.0),
        inchikey=str(row.get("InChIKey") or ""),
        iupac_name=str(row.get("IUPACName") or ""),
    )
    if len(rows) > 1:
        # A name that matches several records is a real hazard: the first
        # hit is not necessarily the one meant.
        compound.notes.append(
            f"{len(rows)} records matched {query!r}; CID {compound.cid} was "
            "taken as the first. Give the CID directly if that is not the "
            "one you meant."
        )
    return compound


def fetch_sdf(
    cid: int, *, prefer_3d: bool = True, timeout: float = 60.0
) -> tuple[str, bool]:
    """Fetch a compound's SDF. Returns ``(text, is_3d)``.

    Falls back to the 2D record when no 3D conformer exists, which is
    common for large or very flexible molecules. That is not a failure
    here: the ligand is re-embedded before docking either way.
    """
    if prefer_3d:
        try:
            raw = _request(
                f"compound/cid/{cid}/SDF?record_type=3d", timeout=timeout
            )
            return raw.decode("utf-8", errors="replace"), True
        except NotFound:
            log.info("no 3D conformer for CID %s; using the 2D record", cid)
    raw = _request(f"compound/cid/{cid}/SDF", timeout=timeout)
    return raw.decode("utf-8", errors="replace"), False


def fetch(
    query: str,
    *,
    with_sdf: bool = True,
    prefer_3d: bool = True,
    timeout: float = 60.0,
) -> Compound:
    """Resolve a compound and, by default, fetch its SDF."""
    compound = resolve(query, timeout=timeout)
    if with_sdf and compound.cid:
        compound.sdf, compound.three_d = fetch_sdf(
            compound.cid, prefer_3d=prefer_3d, timeout=timeout
        )
        if prefer_3d and not compound.three_d:
            compound.notes.append(
                "PubChem has no 3D conformer for this compound, so the 2D "
                "record was used. Coordinates are generated before docking "
                "regardless, so this does not change the result."
            )
    return compound


def fetch_many(
    queries: list[str],
    *,
    with_sdf: bool = True,
    prefer_3d: bool = True,
    timeout: float = 60.0,
) -> tuple[list[Compound], list[Failure]]:
    """Resolve many compounds, keeping the ones that work.

    One bad name in five hundred should not cost the other four hundred
    and ninety-nine, so failures are collected and returned alongside the
    successes rather than raised.
    """
    found: list[Compound] = []
    failed: list[Failure] = []
    for query in queries:
        text = query.strip()
        if not text or text.startswith("#"):
            continue
        try:
            found.append(
                fetch(
                    text,
                    with_sdf=with_sdf,
                    prefer_3d=prefer_3d,
                    timeout=timeout,
                )
            )
        except NotFound as exc:
            failed.append(Failure(text, str(exc), kind="not-found"))
        except PubChemError as exc:
            failed.append(Failure(text, str(exc), kind="service"))
            # A rate limit will hit every remaining query too. Stopping
            # here reports one honest error instead of four hundred
            # identical ones, and stops battering a service that asked
            # for quiet.
            if "refusing requests" in str(exc):
                remaining = queries[queries.index(query) + 1 :]
                for other in remaining:
                    if other.strip() and not other.strip().startswith("#"):
                        failed.append(
                            Failure(
                                other.strip(),
                                "not attempted: PubChem was rate-limiting",
                                kind="skipped",
                            )
                        )
                break
    return found, failed


def write_library(
    compounds: list[Compound], destination: Path, *, as_sdf: bool = True
) -> Path:
    """Write resolved compounds as a library this toolkit can dock."""
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)

    if as_sdf and all(c.sdf for c in compounds):
        text = "".join(
            c.sdf if c.sdf.rstrip().endswith("$$$$") else c.sdf.rstrip() + "\n$$$$\n"
            for c in compounds
        )
        destination.write_text(text)
        return destination

    lines = []
    for c in compounds:
        if not c.smiles:
            continue
        name = (c.label or f"CID{c.cid}").replace(" ", "_")
        lines.append(f"{c.smiles}\t{name}")
    destination.write_text("\n".join(lines) + "\n")
    return destination
