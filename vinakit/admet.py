"""
Physicochemical profiling and rule-based ADMET filters.

What this module is
-------------------

This computes **descriptors** and evaluates **published rule sets** over
them. It does not predict ADMET endpoints. There is an important difference,
and conflating the two is the single most common way a docking write-up
overstates itself:

* A descriptor (MW, TPSA, cLogP) is a calculated property of a structure.
  Two implementations may disagree a little, but it is not a guess.
* A rule set (Lipinski, Veber, Egan) is a *retrospective summary* of where
  marketed oral drugs happened to sit. Passing it does not make a compound
  orally bioavailable, and failing it does not make it undevelopable --
  a substantial share of approved drugs fail at least one.
* A predicted endpoint (hERG block, CYP inhibition, clearance) requires a
  trained model. Nothing here provides one. Where this module reports
  something that sounds like an endpoint -- ``bbb_permeant``,
  ``gi_absorption`` -- it is the BOILED-Egg *classification rule* on two
  descriptors, reported as such, with its published accuracy attached.

So every field carries a ``kind``: ``descriptor``, ``rule``, or ``alert``.
The UI groups by it, and the report says in words that no endpoint here is
a prediction. When a real predictive layer is added (ADMET-AI and similar),
it belongs beside this module as a separate, clearly-labelled source --
never merged into these fields.

Structural alerts
-----------------

PAINS, BRENK and NIH catalogues flag substructures associated with assay
interference or known liabilities. These are **screening-deck hygiene
filters, not toxicity predictions**, and PAINS in particular is widely
over-read: the original filters were derived from a handful of AlphaScreen
campaigns, and several frequent-hitter classes they flag are present in
approved drugs. A hit is a reason to look, not a reason to discard.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field, asdict
from functools import lru_cache
from typing import Any, Optional

from .logging_setup import get_logger

log = get_logger("admet")


# ---------------------------------------------------------------------------
# Rule-set thresholds
#
# Collected here rather than inline so a reviewer who disagrees with a cutoff
# can see all of them at once. Each cites the paper it comes from.
# ---------------------------------------------------------------------------

#: Lipinski's "rule of five" (Lipinski et al., Adv Drug Deliv Rev 1997).
#: Derived from compounds that had reached phase II, as a guide to oral
#: absorption. One violation is conventionally tolerated.
LIPINSKI = {"mw": 500.0, "clogp": 5.0, "hbd": 5, "hba": 10}
LIPINSKI_ALLOWED_VIOLATIONS = 1

#: Veber (J Med Chem 2002), from rat oral bioavailability of ~1100 Merck
#: compounds. Adds flexibility and polar surface area, which Lipinski omits
#: and which matter more for permeability than MW alone.
VEBER = {"rotatable_bonds": 10, "tpsa": 140.0}

#: Egan "egg" (J Med Chem 2000), a 2-descriptor absorption model on TPSA and
#: cLogP.
EGAN = {"tpsa": 131.6, "clogp": 5.88}

#: Ghose (J Comb Chem 1999), a drug-likeness window from the CMC database.
#: Note this one has a *lower* bound too: very small fragments fail it by
#: design, which is correct for a lead but not a criticism of a fragment.
GHOSE = {
    "mw": (160.0, 480.0),
    "clogp": (-0.4, 5.6),
    "molar_refractivity": (40.0, 130.0),
    "heavy_atoms": (20, 70),
}

#: Muegge / Bayer (J Med Chem 2001) pharmacophore-point filter.
MUEGGE = {
    "mw": (200.0, 600.0),
    "clogp": (-2.0, 5.0),
    "tpsa": 150.0,
    "rings": 7,
    "carbons_min": 4,
    "heteroatoms_min": 1,
    "rotatable_bonds": 15,
    "hbd": 5,
    "hba": 10,
}

#: Congreve "rule of three" for fragment screening (Drug Discov Today 2003).
#: Applied only when the caller asks for fragment mode -- judging a fragment
#: by Lipinski is a category error in the other direction.
RULE_OF_THREE = {"mw": 300.0, "clogp": 3.0, "hbd": 3, "hba": 3, "rotatable_bonds": 3}

#: Pfizer 3/75 (Hughes et al., Bioorg Med Chem Lett 2008): compounds with
#: cLogP > 3 *and* TPSA < 75 showed markedly higher in-vivo toxicity odds.
#: This is a *conjunction*, not two independent limits.
PFIZER_3_75 = {"clogp": 3.0, "tpsa": 75.0}

#: GSK 4/400 (Gleeson, J Med Chem 2008): a broad ADMET-risk boundary.
GSK_4_400 = {"clogp": 4.0, "mw": 400.0}

#: BOILED-Egg (Daina & Zoete, ChemMedChem 2016). Two regions in
#: WLOGP x TPSA space: the "white" for passive gastrointestinal absorption
#: and the "yolk" for blood-brain barrier permeation.
#:
#: IMPORTANT -- this is an approximation, and the code says so to the user.
#: The paper's exact ellipse parameters live in its supplementary material,
#: and the per-axis normalisation the ellipses are defined in was never
#: published; at least one reimplementation reports having had to recover it
#: by fitting. Rather than ship ellipse constants transcribed from memory or
#: from a third-party reimplementation -- which would misclassify silently
#: and look authoritative doing it -- these regions are derived from the
#: *axis bounds* the authors published for each region, as the axis-aligned
#: ellipse inscribed in that bounding box:
#:
#:     white (HIA):  WLOGP in [-2.3, 6.8],  TPSA in [0.0, 142.1]
#:     yolk  (BBB):  WLOGP in [ 0.4, 6.0],  TPSA in [-2.9,  79.1]
#:
#: Consequences, which are reported alongside every verdict:
#:   * The true ellipses are slightly rotated; these are not. Agreement is
#:     good away from the boundary and can differ near it.
#:   * A compound close to a region edge may be classified differently by
#:     SwissADME. Do not report these as SwissADME values.
#:   * Compounds outside the bounds on either axis are correctly excluded,
#:     so the common case -- a clearly polar or clearly greasy compound --
#:     is not in doubt.
#:
#: Stored as (centre_x, centre_y, semi_axis_x, semi_axis_y, rotation_deg).
BOILED_EGG_BOUNDS = {
    "white": {"wlogp": (-2.3, 6.8), "tpsa": (0.0, 142.1)},
    "yolk": {"wlogp": (0.4, 6.0), "tpsa": (-2.9, 79.1)},
}


def _inscribed_ellipse(bounds: dict) -> tuple:
    """The axis-aligned ellipse inscribed in a published bounding box."""
    lo_x, hi_x = bounds["wlogp"]
    lo_y, hi_y = bounds["tpsa"]
    return (
        (lo_x + hi_x) / 2.0,
        (lo_y + hi_y) / 2.0,
        (hi_x - lo_x) / 2.0,
        (hi_y - lo_y) / 2.0,
        0.0,
    )


BOILED_EGG_WHITE = _inscribed_ellipse(BOILED_EGG_BOUNDS["white"])
BOILED_EGG_YOLK = _inscribed_ellipse(BOILED_EGG_BOUNDS["yolk"])

#: How close to a region boundary counts as "near the edge", as a fraction
#: of the ellipse radius. Within this margin the verdict is reported as
#: borderline, because that is exactly where the inscribed-ellipse
#: approximation and the true rotated ellipse disagree.
BOILED_EGG_BORDERLINE_MARGIN = 0.15

#: Synthetic accessibility (Ertl & Schuffenhauer, J Cheminform 2009) runs
#: 1 (easy) to 10 (hard). Above ~6 is usually a flag for a screening hit,
#: since it often means a fused polycyclic the vendor cannot actually supply.
SA_SCORE_FLAG = 6.0

#: QED (Bickerton et al., Nat Chem 2012), 0-1, higher is more "drug-like".
#: A weighted desirability function over eight descriptors. Convenient as a
#: single sort key, but it encodes the same oral-small-molecule bias as the
#: rules it summarises.
QED_FLAG = 0.35


# ---------------------------------------------------------------------------
# Descriptor computation
# ---------------------------------------------------------------------------


@dataclass
class Field:
    """One reported quantity, with provenance."""

    name: str
    value: Any
    #: ``descriptor`` | ``rule`` | ``alert``
    kind: str
    units: str = ""
    #: ``None`` means "no verdict applies"; otherwise True = within range.
    passed: Optional[bool] = None
    detail: str = ""


@dataclass
class AdmetProfile:
    """Everything computed for one structure."""

    smiles: str = ""
    name: str = ""
    ok: bool = True
    error: str = ""
    descriptors: dict[str, Any] = field(default_factory=dict)
    rules: dict[str, Any] = field(default_factory=dict)
    alerts: list[dict[str, str]] = field(default_factory=list)
    #: Short, human-readable caveats that belong with any display of this.
    caveats: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    @property
    def n_alerts(self) -> int:
        return len(self.alerts)


@lru_cache(maxsize=1)
def _sascorer():
    """RDKit's SA_Score contrib module, which is not importable by default."""
    try:
        from rdkit.Chem import RDConfig

        path = os.path.join(RDConfig.RDContribDir, "SA_Score")
        if path not in sys.path:
            sys.path.append(path)
        import sascorer  # type: ignore

        return sascorer
    except Exception as exc:  # pragma: no cover - depends on RDKit layout
        log.debug("SA_Score unavailable: %s", exc)
        return None


@lru_cache(maxsize=1)
def _filter_catalog():
    """Combined PAINS + BRENK + NIH substructure catalogue."""
    try:
        from rdkit.Chem import FilterCatalog
        from rdkit.Chem.FilterCatalog import FilterCatalogParams

        params = FilterCatalogParams()
        for cat in (
            FilterCatalogParams.FilterCatalogs.PAINS,
            FilterCatalogParams.FilterCatalogs.BRENK,
            FilterCatalogParams.FilterCatalogs.NIH,
        ):
            params.AddCatalog(cat)
        return FilterCatalog.FilterCatalog(params)
    except Exception as exc:  # pragma: no cover
        log.debug("FilterCatalog unavailable: %s", exc)
        return None


def _wlogp(mol) -> float:
    """Wildman-Crippen logP, which is what BOILED-Egg was parameterised on.

    Using a different logP implementation here would move points across the
    ellipse boundaries, so this deliberately does not fall back to anything
    else: the egg is only meaningful in the coordinate system it was fitted
    in.
    """
    from rdkit.Chem import Crippen

    return float(Crippen.MolLogP(mol))


def _ellipse_position(x: float, y: float, params: tuple) -> tuple[bool, bool]:
    """Point-in-ellipse test, with a borderline flag.

    Returns ``(inside, borderline)``. ``borderline`` is True when the point
    sits within ``BOILED_EGG_BORDERLINE_MARGIN`` of the boundary, on either
    side -- the band where this module's inscribed-ellipse approximation is
    least trustworthy and a verdict should not be leaned on.
    """
    import math

    cx, cy, ax, ay, rot_deg = params
    theta = math.radians(rot_deg)
    dx, dy = x - cx, y - cy
    # Rotate the point into the ellipse's own frame.
    rx = dx * math.cos(theta) + dy * math.sin(theta)
    ry = -dx * math.sin(theta) + dy * math.cos(theta)
    # radius^2 == 1.0 is exactly on the boundary.
    radius_sq = (rx / ax) ** 2 + (ry / ay) ** 2
    inside = radius_sq <= 1.0
    borderline = abs(math.sqrt(radius_sq) - 1.0) <= BOILED_EGG_BORDERLINE_MARGIN
    return inside, borderline


def compute_descriptors(mol) -> dict[str, Any]:
    """Physicochemical descriptors for a sanitised RDKit mol."""
    from rdkit import Chem
    from rdkit.Chem import Crippen, Descriptors, Lipinski, QED, rdMolDescriptors

    wlogp = _wlogp(mol)
    tpsa = float(rdMolDescriptors.CalcTPSA(mol))
    heavy = int(mol.GetNumHeavyAtoms())

    desc: dict[str, Any] = {
        "mw": round(float(Descriptors.MolWt(mol)), 2),
        "exact_mass": round(float(Descriptors.ExactMolWt(mol)), 4),
        "heavy_atoms": heavy,
        "clogp": round(wlogp, 2),
        "tpsa": round(tpsa, 2),
        "hbd": int(Lipinski.NumHDonors(mol)),
        "hba": int(Lipinski.NumHAcceptors(mol)),
        "rotatable_bonds": int(Lipinski.NumRotatableBonds(mol)),
        "rings": int(rdMolDescriptors.CalcNumRings(mol)),
        "aromatic_rings": int(rdMolDescriptors.CalcNumAromaticRings(mol)),
        "heteroatoms": int(rdMolDescriptors.CalcNumHeteroatoms(mol)),
        "fraction_csp3": round(float(rdMolDescriptors.CalcFractionCSP3(mol)), 3),
        "molar_refractivity": round(float(Crippen.MolMR(mol)), 2),
        "formal_charge": int(Chem.GetFormalCharge(mol)),
        "stereocentres": len(
            Chem.FindMolChiralCenters(mol, includeUnassigned=True, useLegacyImplementation=False)
        ),
        "carbons": sum(1 for a in mol.GetAtoms() if a.GetSymbol() == "C"),
    }

    try:
        desc["qed"] = round(float(QED.qed(mol)), 3)
    except Exception:
        desc["qed"] = None

    sa = _sascorer()
    if sa is not None:
        try:
            desc["sa_score"] = round(float(sa.calculateScore(mol)), 2)
        except Exception:
            desc["sa_score"] = None
    else:
        desc["sa_score"] = None

    return desc


# ---------------------------------------------------------------------------
# Rule evaluation
# ---------------------------------------------------------------------------


def _between(value: float, bounds: tuple[float, float]) -> bool:
    return bounds[0] <= value <= bounds[1]


def evaluate_rules(desc: dict[str, Any], fragment_mode: bool = False) -> dict[str, Any]:
    """Apply the published rule sets to a descriptor dictionary.

    ``fragment_mode`` swaps Lipinski/Ghose-style lead filters for the rule of
    three. A fragment judged by Lipinski trivially "passes" while being far
    too small to be a lead, and a fragment judged by Ghose fails on its lower
    bound -- neither verdict carries information, so the caller must say
    which regime it is in.
    """
    rules: dict[str, Any] = {}

    mw = desc["mw"]
    clogp = desc["clogp"]
    tpsa = desc["tpsa"]
    hbd = desc["hbd"]
    hba = desc["hba"]
    rotb = desc["rotatable_bonds"]

    # --- Lipinski, counted properly (violations, with one tolerated) -------
    lip_violations = []
    if mw > LIPINSKI["mw"]:
        lip_violations.append(f"MW {mw} > {LIPINSKI['mw']}")
    if clogp > LIPINSKI["clogp"]:
        lip_violations.append(f"cLogP {clogp} > {LIPINSKI['clogp']}")
    if hbd > LIPINSKI["hbd"]:
        lip_violations.append(f"HBD {hbd} > {LIPINSKI['hbd']}")
    if hba > LIPINSKI["hba"]:
        lip_violations.append(f"HBA {hba} > {LIPINSKI['hba']}")
    rules["lipinski"] = {
        "passed": len(lip_violations) <= LIPINSKI_ALLOWED_VIOLATIONS,
        "violations": lip_violations,
        "n_violations": len(lip_violations),
        "detail": (
            "; ".join(lip_violations)
            if lip_violations
            else "no violations"
        )
        + f" ({LIPINSKI_ALLOWED_VIOLATIONS} tolerated)",
    }

    # --- Veber -------------------------------------------------------------
    veber_v = []
    if rotb > VEBER["rotatable_bonds"]:
        veber_v.append(f"RotB {rotb} > {VEBER['rotatable_bonds']}")
    if tpsa > VEBER["tpsa"]:
        veber_v.append(f"TPSA {tpsa} > {VEBER['tpsa']}")
    rules["veber"] = {
        "passed": not veber_v,
        "violations": veber_v,
        "detail": "; ".join(veber_v) if veber_v else "within bounds",
    }

    # --- Egan --------------------------------------------------------------
    egan_v = []
    if tpsa > EGAN["tpsa"]:
        egan_v.append(f"TPSA {tpsa} > {EGAN['tpsa']}")
    if clogp > EGAN["clogp"]:
        egan_v.append(f"cLogP {clogp} > {EGAN['clogp']}")
    rules["egan"] = {
        "passed": not egan_v,
        "violations": egan_v,
        "detail": "; ".join(egan_v) if egan_v else "within bounds",
    }

    # --- Ghose -------------------------------------------------------------
    ghose_v = []
    if not _between(mw, GHOSE["mw"]):
        ghose_v.append(f"MW {mw} outside {GHOSE['mw']}")
    if not _between(clogp, GHOSE["clogp"]):
        ghose_v.append(f"cLogP {clogp} outside {GHOSE['clogp']}")
    if not _between(desc["molar_refractivity"], GHOSE["molar_refractivity"]):
        ghose_v.append(
            f"MR {desc['molar_refractivity']} outside {GHOSE['molar_refractivity']}"
        )
    if not _between(desc["heavy_atoms"], GHOSE["heavy_atoms"]):
        ghose_v.append(f"heavy atoms {desc['heavy_atoms']} outside {GHOSE['heavy_atoms']}")
    rules["ghose"] = {
        "passed": not ghose_v,
        "violations": ghose_v,
        "detail": "; ".join(ghose_v) if ghose_v else "within bounds",
    }

    # --- Muegge ------------------------------------------------------------
    mu_v = []
    if not _between(mw, MUEGGE["mw"]):
        mu_v.append(f"MW {mw} outside {MUEGGE['mw']}")
    if not _between(clogp, MUEGGE["clogp"]):
        mu_v.append(f"cLogP {clogp} outside {MUEGGE['clogp']}")
    if tpsa > MUEGGE["tpsa"]:
        mu_v.append(f"TPSA {tpsa} > {MUEGGE['tpsa']}")
    if desc["rings"] > MUEGGE["rings"]:
        mu_v.append(f"rings {desc['rings']} > {MUEGGE['rings']}")
    if desc["carbons"] < MUEGGE["carbons_min"]:
        mu_v.append(f"carbons {desc['carbons']} < {MUEGGE['carbons_min']}")
    if desc["heteroatoms"] < MUEGGE["heteroatoms_min"]:
        mu_v.append(f"heteroatoms {desc['heteroatoms']} < {MUEGGE['heteroatoms_min']}")
    if rotb > MUEGGE["rotatable_bonds"]:
        mu_v.append(f"RotB {rotb} > {MUEGGE['rotatable_bonds']}")
    if hbd > MUEGGE["hbd"]:
        mu_v.append(f"HBD {hbd} > {MUEGGE['hbd']}")
    if hba > MUEGGE["hba"]:
        mu_v.append(f"HBA {hba} > {MUEGGE['hba']}")
    rules["muegge"] = {
        "passed": not mu_v,
        "violations": mu_v,
        "detail": "; ".join(mu_v) if mu_v else "within bounds",
    }

    # --- Fragment rule of three (only when asked) --------------------------
    if fragment_mode:
        ro3_v = []
        if mw > RULE_OF_THREE["mw"]:
            ro3_v.append(f"MW {mw} > {RULE_OF_THREE['mw']}")
        if clogp > RULE_OF_THREE["clogp"]:
            ro3_v.append(f"cLogP {clogp} > {RULE_OF_THREE['clogp']}")
        if hbd > RULE_OF_THREE["hbd"]:
            ro3_v.append(f"HBD {hbd} > {RULE_OF_THREE['hbd']}")
        if hba > RULE_OF_THREE["hba"]:
            ro3_v.append(f"HBA {hba} > {RULE_OF_THREE['hba']}")
        if rotb > RULE_OF_THREE["rotatable_bonds"]:
            ro3_v.append(f"RotB {rotb} > {RULE_OF_THREE['rotatable_bonds']}")
        rules["rule_of_three"] = {
            "passed": not ro3_v,
            "violations": ro3_v,
            "detail": "; ".join(ro3_v) if ro3_v else "within bounds",
        }

    # --- Risk conjunctions -------------------------------------------------
    # Both of these are AND conditions. Reporting them as two separate
    # thresholds would flag compounds neither paper flags.
    pfizer_hit = clogp > PFIZER_3_75["clogp"] and tpsa < PFIZER_3_75["tpsa"]
    rules["pfizer_3_75"] = {
        "passed": not pfizer_hit,
        "detail": (
            f"cLogP {clogp} > 3 AND TPSA {tpsa} < 75 -- elevated in-vivo "
            "tox odds in the Pfizer set"
            if pfizer_hit
            else "not in the 3/75 high-risk quadrant"
        ),
    }

    gsk_hit = clogp > GSK_4_400["clogp"] or mw > GSK_4_400["mw"]
    rules["gsk_4_400"] = {
        "passed": not gsk_hit,
        "detail": (
            f"cLogP {clogp} > 4 or MW {mw} > 400"
            if gsk_hit
            else "within 4/400"
        ),
    }

    # --- BOILED-Egg --------------------------------------------------------
    # Reported as an approximated rule, never as a measurement. See the
    # BOILED_EGG_BOUNDS comment for why these regions are approximate and
    # what that costs.
    in_white, white_edge = _ellipse_position(clogp, tpsa, BOILED_EGG_WHITE)
    in_yolk, yolk_edge = _ellipse_position(clogp, tpsa, BOILED_EGG_YOLK)

    # The yolk lies inside the white in the published figure, so anything
    # predicted BBB-permeant is also GI-absorbed. Taking the union makes that
    # explicit rather than relying on the two approximated regions nesting
    # perfectly, which inscribed ellipses are not guaranteed to do.
    gi = in_white or in_yolk
    gi_edge = white_edge or yolk_edge

    approx = "approximated region (see admet.BOILED_EGG_BOUNDS)"
    rules["gi_absorption"] = {
        "value": "high" if gi else "low",
        "passed": gi,
        "borderline": gi_edge,
        "detail": (
            ("inside" if gi else "outside")
            + " the BOILED-Egg white region (passive GI absorption); "
            + approx
            + ("; NEAR THE BOUNDARY -- treat as undetermined" if gi_edge else "")
        ),
    }
    rules["bbb_permeant"] = {
        "value": "yes" if in_yolk else "no",
        # Not a pass/fail criterion: whether BBB permeation is wanted or
        # unwanted depends entirely on the target, so this must not feed a
        # drug-likeness tally.
        "passed": None,
        "borderline": yolk_edge,
        "detail": (
            ("inside" if in_yolk else "outside")
            + " the BOILED-Egg yolk region (BBB permeation); "
            + approx
            + ("; NEAR THE BOUNDARY -- treat as undetermined" if yolk_edge else "")
        ),
    }

    # --- Single-number convenience flags -----------------------------------
    qed = desc.get("qed")
    if qed is not None:
        rules["qed"] = {
            "value": qed,
            "passed": qed >= QED_FLAG,
            "detail": f"QED {qed} (flagged below {QED_FLAG})",
        }
    sa = desc.get("sa_score")
    if sa is not None:
        rules["sa_score"] = {
            "value": sa,
            "passed": sa <= SA_SCORE_FLAG,
            "detail": f"synthetic accessibility {sa}/10 (flagged above {SA_SCORE_FLAG})",
        }

    return rules


def structural_alerts(mol) -> list[dict[str, str]]:
    """PAINS / BRENK / NIH substructure hits."""
    catalog = _filter_catalog()
    if catalog is None:
        return []
    hits = []
    try:
        for entry in catalog.GetMatches(mol):
            props = entry.GetProp("Scope") if entry.HasProp("Scope") else ""
            hits.append(
                {
                    "catalog": props or "filter",
                    "description": entry.GetDescription(),
                }
            )
    except Exception as exc:  # pragma: no cover
        log.debug("alert matching failed: %s", exc)
    return hits


# ---------------------------------------------------------------------------
# Public entry points
# ---------------------------------------------------------------------------

#: Caveats attached to every profile. These are not decoration: a reader who
#: sees "BBB permeant: yes" without them will take it for a prediction.
STANDING_CAVEATS = [
    "These are calculated descriptors and published rule sets, not trained "
    "ADMET predictions. No endpoint here comes from a model.",
    "Rule sets summarise where oral small-molecule drugs historically sat. "
    "Many approved drugs violate at least one; failing a rule is a flag to "
    "look at, not a reason to discard.",
    "PAINS/BRENK alerts indicate assay-interference or liability "
    "substructures, not toxicity. PAINS in particular is over-read -- it was "
    "derived from a small number of AlphaScreen campaigns.",
    "GI absorption and BBB permeation come from BOILED-Egg, a 2-descriptor "
    "classification rule, not a measurement -- and the regions here are "
    "reconstructed from the published axis bounds rather than the paper's "
    "exact ellipses, so verdicts marked borderline should be read as "
    "undetermined and not quoted as SwissADME values.",
]


def profile_smiles(
    smiles: str, name: str = "", fragment_mode: bool = False
) -> AdmetProfile:
    """Profile one SMILES string.

    Returns a profile with ``ok=False`` and an ``error`` rather than raising,
    so one bad row in a library cannot abort a whole screen's analysis.
    """
    from rdkit import Chem, RDLogger

    RDLogger.DisableLog("rdApp.*")

    prof = AdmetProfile(smiles=smiles, name=name or smiles)
    mol = Chem.MolFromSmiles(smiles)
    if mol is None:
        prof.ok = False
        prof.error = "RDKit could not parse this SMILES"
        return prof

    try:
        Chem.SanitizeMol(mol)
    except Exception as exc:
        prof.ok = False
        prof.error = f"sanitisation failed: {exc}"
        return prof

    try:
        prof.descriptors = compute_descriptors(mol)
        prof.rules = evaluate_rules(prof.descriptors, fragment_mode=fragment_mode)
        prof.alerts = structural_alerts(mol)
    except Exception as exc:  # pragma: no cover
        prof.ok = False
        prof.error = f"profiling failed: {exc}"
        return prof

    prof.caveats = list(STANDING_CAVEATS)
    if prof.descriptors.get("stereocentres"):
        unassigned = _count_unassigned_stereo(mol)
        if unassigned:
            prof.caveats.append(
                f"{unassigned} unassigned stereocentre(s): descriptors are "
                "stereochemistry-independent, but the docked pose is not."
            )
    return prof


def _count_unassigned_stereo(mol) -> int:
    from rdkit import Chem

    try:
        centres = Chem.FindMolChiralCenters(
            mol, includeUnassigned=True, useLegacyImplementation=False
        )
        return sum(1 for _, tag in centres if tag == "?")
    except Exception:
        return 0


def profile_many(
    entries: list[tuple[str, str]], fragment_mode: bool = False
) -> list[AdmetProfile]:
    """Profile ``[(smiles, name), ...]``, preserving order."""
    return [profile_smiles(s, n, fragment_mode=fragment_mode) for s, n in entries]


def profile_sdf(path, fragment_mode: bool = False) -> list[AdmetProfile]:
    """Profile every record in an SDF, using its title as the name."""
    from rdkit import Chem

    out: list[AdmetProfile] = []
    supplier = Chem.SDMolSupplier(str(path), removeHs=False)
    for index, mol in enumerate(supplier):
        if mol is None:
            prof = AdmetProfile(name=f"record_{index + 1}")
            prof.ok = False
            prof.error = "RDKit could not read this SDF record"
            out.append(prof)
            continue
        name = mol.GetProp("_Name") if mol.HasProp("_Name") else f"record_{index + 1}"
        out.append(
            profile_smiles(Chem.MolToSmiles(mol), name, fragment_mode=fragment_mode)
        )
    return out
