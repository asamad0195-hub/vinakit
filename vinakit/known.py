"""
Reference ligands for a target, taken from the rest of the PDB.

If you are docking against EGFR, the Protein Data Bank holds four hundred
other EGFR structures, and many of them have something bound. Those
compounds are the most useful controls available: they are molecules
somebody crystallised in this protein, so they are known to occupy it.
Docking them beside your own library tells you whether the setup can
recover binders at all, and where your compounds sit relative to
chemistry that is already known to work.

Why the obvious ranking is wrong
--------------------------------

The tempting approach is to count how often each component appears and
take the top of the list. On EGFR that returns, in order: sulfate,
chloride, AMP-PNP, magnesium, N-acetylglucosamine, ethylene glycol,
glycerol and MES buffer. Eight of the nine most frequent ligands are
crystallisation additives or glycosylation, and the first real inhibitor
appears below them. Frequency measures how often a compound is in the
crystallisation drop, not how well it binds.

Nor can structure alone sort them out. AMP-PNP has thirty-one heavy
atoms, three rings and ten carbons, so every drug-likeness filter waves
it through -- and it is a non-hydrolysable ATP analogue, a substrate
mimic rather than an inhibitor. A kinase run that quietly listed it as a
"known inhibitor" would be wrong in a way the numbers never reveal. So
cofactors are excluded by an explicit list rather than by a property
cutoff, and the exclusion is reported rather than silent.

What these compounds are, and are not
-------------------------------------

They are *observed binders*. Something was solved with them in the site,
which is real evidence. They are not necessarily potent, because the PDB
carries no affinity data at all: a compound here may be a millimolar
fragment or a picomolar drug and nothing in this module can tell the
difference. They are described as reference ligands throughout for that
reason, and never as inhibitors with known potency.

One more thing that has to travel with the result. Each of these was
solved in its *own* structure, with its own induced fit. Docking them
into a different structure is cross-docking, which performs
systematically worse than redocking. A reference ligand scoring below
one of your compounds is therefore weak evidence about your compound and
strong evidence about the receptor conformation.
"""

from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from . import defaults

log = logging.getLogger(__name__)

SEARCH_URL = "https://search.rcsb.org/rcsbsearch/v2/query"
GRAPHQL_URL = "https://data.rcsb.org/graphql"

#: Generic client identifier: no user or project details.
USER_AGENT = "vinakit/0.1 (structure-based docking toolkit)"

#: Entries per GraphQL call. One request covers fifty entries, which turns
#: four hundred structures into eight calls rather than four hundred.
BATCH = 50
PAUSE = 0.3

#: Cofactors, substrates and their analogues. These bind, often tightly,
#: and several are drug-like by every structural measure -- AMP-PNP is
#: the clearest case. They are not inhibitors, and presenting them as
#: controls for inhibition would misdescribe the result. Excluded by
#: default, reported so the exclusion is visible, and available with
#: ``include_cofactors`` for anyone who wants the ATP-site occupancy
#: control specifically.
COFACTORS = frozenset({
    "ATP", "ADP", "AMP", "ANP", "ACP", "AGS", "APC", "ADX", "ATR",
    "GTP", "GDP", "GNP", "GSP", "GTG",
    "CTP", "UTP", "UDP", "TTP",
    "NAD", "NAI", "NAP", "NDP", "NAX",
    "FAD", "FMN", "FDA",
    "SAM", "SAH", "MTA",
    "COA", "ACO", "COO", "MCA",
    "HEM", "HEC", "HEA", "DHE", "SRM",
    "PLP", "PMP", "TPP", "TDP", "BTN", "B12", "COB",
    "GSH", "GDS", "UPG", "PAP", "PPS",
    "H4B", "BH4", "MGD", "SF4", "FES", "F3S", "NFS",
})

#: Metals and lone ions that the shared buffer list does not name. A
#: single-atom component is never a reference ligand.
EXTRA_IONS = frozenset({
    "MG", "CA", "ZN", "MN", "FE", "FE2", "CU", "CU1", "NI", "CO", "CD",
    "AU", "AG", "PT", "PD", "RU", "W", "MO", "V", "SE", "XE", "KR", "AR",
    "PE5", "PE4", "PE8", "P33", "P4G", "PGO", "1PG", "2PE", "7PE", "12P",
    "SGM", "TAM", "TAR", "MRD", "BU3", "PDO", "IPA", "ETA", "ACN",
})

#: A reference ligand has to be big enough to be a compound rather than a
#: fragment of solvent. Deliberately lenient: fragment campaigns put
#: genuinely small molecules in the PDB, and the explicit lists above do
#: most of the real work.
MIN_HEAVY_ATOMS = 14
MIN_CARBONS = 6
MIN_RINGS = 1

STANDING_CAVEATS = (
    "Reference ligands are compounds observed bound to this target in "
    "other PDB entries. They are known binders, not compounds of known "
    "potency: the PDB carries no affinity data, so a fragment and a "
    "marketed drug appear here identically.",
    "Each was solved in its own structure with its own induced fit. "
    "Docking them into this receptor is cross-docking, which scores "
    "systematically worse than redocking. A reference ligand scoring "
    "below one of your compounds says more about this receptor's "
    "conformation than about your compound.",
    "How often a compound appears reflects how much it has been studied, "
    "not how well it binds.",
    "Adding reference ligands can change your own compounds' scores. The "
    "search box is sized to hold the largest molecule in the library, so "
    "a bulky control grows the box and the same compound may score "
    "slightly differently than it did without them. Compare scores only "
    "within one run.",
)


class KnownError(RuntimeError):
    """The PDB could not be searched."""


@dataclass
class ReferenceLigand:
    """One compound observed bound to this target somewhere in the PDB."""

    comp_id: str
    name: str = ""
    smiles: str = ""
    formula_weight: Optional[float] = None
    entries: list[str] = field(default_factory=list)
    #: Why it was set aside, empty when kept.
    excluded: str = ""

    @property
    def n_entries(self) -> int:
        return len(self.entries)

    @property
    def label(self) -> str:
        return f"{self.comp_id} ({self.name[:40]})" if self.name else self.comp_id

    def to_dict(self) -> dict:
        return {
            "comp_id": self.comp_id,
            "name": self.name,
            "smiles": self.smiles,
            "formula_weight": self.formula_weight,
            "n_entries": self.n_entries,
            "entries": self.entries[:20],
            "excluded": self.excluded,
        }


@dataclass
class ReferenceSet:
    """What the search found, including what it threw away and why."""

    accession: str = ""
    entries_searched: int = 0
    kept: list[ReferenceLigand] = field(default_factory=list)
    excluded: list[ReferenceLigand] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def exclusion_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for ligand in self.excluded:
            counts[ligand.excluded] = counts.get(ligand.excluded, 0) + 1
        return counts

    def summary_lines(self) -> list[str]:
        out = [
            f"{len(self.kept)} reference ligand(s) from "
            f"{self.entries_searched} PDB entries for {self.accession}"
        ]
        for reason, count in sorted(
            self.exclusion_counts().items(), key=lambda kv: -kv[1]
        ):
            out.append(f"  set aside: {count} {reason}")
        return out


def _request(url: str, *, data: Optional[bytes] = None, timeout: float = 90.0):
    headers = {"User-Agent": USER_AGENT}
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        raise KnownError(
            f"RCSB returned HTTP {exc.code} {exc.reason}"
        ) from exc
    except urllib.error.URLError as exc:
        raise KnownError(
            f"could not reach RCSB: {exc.reason}.\n"
            "  Reference ligands need network access; run with them "
            "switched off to dock your library alone."
        ) from exc


def entries_for(accession: str, *, cap: int = 400, timeout: float = 90.0) -> list[str]:
    """Every experimental PDB entry whose polymer maps to this accession."""
    found: list[str] = []
    start = 0
    while len(found) < cap:
        query = {
            "query": {
                "type": "group",
                "logical_operator": "and",
                "nodes": [
                    {
                        "type": "terminal",
                        "service": "text",
                        "parameters": {
                            "attribute": (
                                "rcsb_polymer_entity_container_identifiers"
                                ".reference_sequence_identifiers"
                                ".database_accession"
                            ),
                            "operator": "exact_match",
                            "value": accession,
                        },
                    },
                    {
                        "type": "terminal",
                        "service": "text",
                        "parameters": {
                            "attribute": (
                                "rcsb_polymer_entity_container_identifiers"
                                ".reference_sequence_identifiers"
                                ".database_name"
                            ),
                            "operator": "exact_match",
                            "value": "UniProt",
                        },
                    },
                ],
            },
            "return_type": "entry",
            "request_options": {
                "paginate": {"start": start, "rows": 100},
                "results_content_type": ["experimental"],
            },
        }
        url = f"{SEARCH_URL}?json={urllib.parse.quote(json.dumps(query))}"
        payload = _request(url, timeout=timeout)
        rows = [r["identifier"] for r in payload.get("result_set", [])]
        if not rows:
            break
        found.extend(rows)
        start += 100
        if start >= int(payload.get("total_count", 0)):
            break
        time.sleep(PAUSE)
    return found[:cap]


def ligands_in(entry_ids: list[str], *, timeout: float = 90.0) -> dict[str, ReferenceLigand]:
    """Collect every non-polymer component across these entries."""
    collected: dict[str, ReferenceLigand] = {}
    for index in range(0, len(entry_ids), BATCH):
        chunk = entry_ids[index : index + BATCH]
        ids = ",".join(f'"{e}"' for e in chunk)
        query = (
            "{entries(entry_ids:[%s]){rcsb_id nonpolymer_entities{"
            "nonpolymer_comp{chem_comp{id name formula_weight} "
            "rcsb_chem_comp_descriptor{SMILES_stereo}}}}}" % ids
        )
        payload = _request(
            GRAPHQL_URL,
            data=json.dumps({"query": query}).encode(),
            timeout=timeout,
        )
        if payload.get("errors"):
            raise KnownError(f"RCSB GraphQL error: {payload['errors'][:1]}")
        for entry in payload.get("data", {}).get("entries") or []:
            entry_id = entry.get("rcsb_id", "")
            for item in entry.get("nonpolymer_entities") or []:
                comp = (item.get("nonpolymer_comp") or {}).get("chem_comp") or {}
                descriptor = (
                    (item.get("nonpolymer_comp") or {}).get(
                        "rcsb_chem_comp_descriptor"
                    )
                    or {}
                )
                comp_id = (comp.get("id") or "").strip()
                if not comp_id:
                    continue
                record = collected.get(comp_id)
                if record is None:
                    record = ReferenceLigand(
                        comp_id=comp_id,
                        name=(comp.get("name") or "").strip(),
                        smiles=(descriptor.get("SMILES_stereo") or "").strip(),
                        formula_weight=comp.get("formula_weight"),
                    )
                    collected[comp_id] = record
                if entry_id and entry_id not in record.entries:
                    record.entries.append(entry_id)
        time.sleep(PAUSE)
    return collected


def _classify(ligand: ReferenceLigand, *, include_cofactors: bool) -> str:
    """Why this component is not a reference ligand, or '' if it is."""
    comp_id = ligand.comp_id.upper()

    if comp_id in defaults.BUFFER_HET:
        return "buffer or crystallisation additive"
    if comp_id in EXTRA_IONS:
        return "ion, metal or cryoprotectant"
    if comp_id in COFACTORS and not include_cofactors:
        return "cofactor or substrate analogue, not an inhibitor"
    if not ligand.smiles:
        return "no SMILES in the chemical component dictionary"

    try:
        from rdkit import Chem
        from rdkit import RDLogger

        RDLogger.DisableLog("rdApp.*")
    except ImportError:  # pragma: no cover - RDKit is a hard dependency
        return ""

    molecule = Chem.MolFromSmiles(ligand.smiles)
    if molecule is None:
        return "SMILES could not be parsed"

    heavy = molecule.GetNumHeavyAtoms()
    carbons = sum(1 for a in molecule.GetAtoms() if a.GetSymbol() == "C")
    rings = molecule.GetRingInfo().NumRings()
    if heavy < MIN_HEAVY_ATOMS:
        return f"too small ({heavy} heavy atoms)"
    if carbons < MIN_CARBONS:
        return f"too few carbons ({carbons})"
    if rings < MIN_RINGS:
        return "acyclic, so unlikely to be a designed ligand"
    return ""


def reference_ligands(
    accession: str,
    *,
    limit: int = 10,
    cap_entries: int = 400,
    include_cofactors: bool = False,
    exclude: Optional[set[str]] = None,
    cache_dir: Optional[Path] = None,
    timeout: float = 90.0,
) -> ReferenceSet:
    """Find compounds observed bound to this target elsewhere in the PDB.

    ``limit`` caps how many are returned, most-studied first. ``exclude``
    drops specific component IDs -- normally the ligand already in the
    receptor, which the redock control covers.
    """
    accession = accession.strip().upper()
    result = ReferenceSet(accession=accession)

    cached = _read_cache(accession, cache_dir)
    if cached is not None:
        entries, collected = cached
    else:
        entries = entries_for(accession, cap=cap_entries, timeout=timeout)
        if not entries:
            result.notes.append(
                f"No PDB entry maps to {accession}, so there are no "
                "reference ligands. This is expected for a target with no "
                "solved structure."
            )
            return result
        collected = ligands_in(entries, timeout=timeout)
        _write_cache(accession, entries, collected, cache_dir)

    result.entries_searched = len(entries)
    skip = {c.upper() for c in (exclude or set())}

    for ligand in collected.values():
        if ligand.comp_id.upper() in skip:
            ligand.excluded = "already present in this receptor"
            result.excluded.append(ligand)
            continue
        reason = _classify(ligand, include_cofactors=include_cofactors)
        if reason:
            ligand.excluded = reason
            result.excluded.append(ligand)
        else:
            result.kept.append(ligand)

    # Most-studied first. This orders by how often a compound was
    # crystallised, which tracks research attention rather than affinity;
    # the caveats say so, and it beats an arbitrary order.
    result.kept.sort(key=lambda l: (-l.n_entries, l.comp_id))
    if limit and len(result.kept) > limit:
        result.notes.append(
            f"{len(result.kept)} candidate(s) found; the {limit} most "
            "frequently crystallised were kept. Frequency reflects study "
            "interest, not potency."
        )
        result.kept = result.kept[:limit]
    return result


def _cache_path(accession: str, cache_dir: Optional[Path]) -> Optional[Path]:
    if cache_dir is None:
        return None
    return Path(cache_dir) / f"pdb-ligands-{accession}.json"


def _read_cache(accession: str, cache_dir: Optional[Path]):
    path = _cache_path(accession, cache_dir)
    if path is None or not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text())
        entries = payload["entries"]
        collected = {
            comp_id: ReferenceLigand(**record)
            for comp_id, record in payload["ligands"].items()
        }
        return entries, collected
    except (json.JSONDecodeError, KeyError, TypeError):
        return None


def _write_cache(accession, entries, collected, cache_dir) -> None:
    path = _cache_path(accession, cache_dir)
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "entries": entries,
                "ligands": {
                    comp_id: {
                        "comp_id": l.comp_id,
                        "name": l.name,
                        "smiles": l.smiles,
                        "formula_weight": l.formula_weight,
                        "entries": l.entries,
                    }
                    for comp_id, l in collected.items()
                },
            }
        )
    )
