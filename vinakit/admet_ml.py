"""Predicted ADMET endpoints from ADMET-AI.

This module is deliberately separate from :mod:`vinakit.admet`, and the two
are never merged. ``admet.py`` reports *calculated* quantities -- a
descriptor is a property of a structure, and a rule set is a retrospective
summary of where marketed drugs happened to sit. Nothing in it is a guess.

Everything here is a guess: the output of a neural network trained on
experimental assay data. A reader has to be able to tell the two apart at a
glance, so every field here carries ``kind="prediction"`` and names the
model, the dataset it was trained on and the size of that dataset. A number
from this module and a number from ``admet.py`` must never appear in the
same column of the same table without that distinction visible.

What the numbers mean
---------------------

* A **classification** endpoint is a probability between 0 and 1, not a
  yes or no. ``DILI = 0.97`` means the model puts the compound firmly in
  the region of chemical space its training set labelled as liver-injuring.
  It does not mean a 97% chance of hepatotoxicity in a patient, and the
  usual 0.5 cut is a convention, not a measurement. This module reports the
  probability and refuses to print a bare yes/no.

* A **regression** endpoint is a point estimate with no error bar, and the
  model can extrapolate outside physical possibility. Aspirin's predicted
  half-life is about -20 hours. A negative half-life is not a short
  half-life; it is the model telling you the compound sits off the end of
  its training distribution. Endpoints with a physical floor carry one
  here, and a value below it is flagged rather than printed as if measured.
  Several endpoints are legitimately negative -- Caco-2 is log cm/s,
  solubility log mol/L, VDss log L/kg -- so a floor is set per endpoint and
  never inferred from the sign.

* A **DrugBank percentile** is not a prediction at all. It says where this
  value sits among approved drugs, which is context for a number, not a
  property of the compound. They are reported separately.

Training-set size matters and is given per endpoint. DILI is trained on 475
compounds. A model fitted to 475 molecules, asked about a molecule unlike
any of them, produces a number with the same confident formatting as one
fitted to 13,000. Nothing in the output distinguishes them unless the size
is carried, so it is carried.

Overlap with ``admet.py``
-------------------------

ADMET-AI also returns molecular weight, logP, TPSA, QED and the PAINS,
BRENK and NIH alert counts. ``admet.py`` computes all of these from RDKit
directly, and the two can disagree slightly -- different logP
implementations, different alert catalogue versions. Rather than pick a
winner silently, the duplicated columns are dropped here and listed in
``OVERLAPS``, so there is exactly one source for each calculated quantity
and the predicted ones stand on their own.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional

#: Columns ADMET-AI returns that ``admet.py`` already computes from RDKit.
#: Dropped here so each calculated quantity has exactly one source.
OVERLAPS = (
    "molecular_weight",
    "logP",
    "hydrogen_bond_acceptors",
    "hydrogen_bond_donors",
    "Lipinski",
    "QED",
    "stereo_centers",
    "tpsa",
    "PAINS_alert",
    "BRENK_alert",
    "NIH_alert",
)

PERCENTILE_SUFFIX = "_drugbank_approved_percentile"


@dataclass(frozen=True)
class Endpoint:
    """One predicted endpoint, with what is needed to read it honestly."""

    column: str
    label: str
    category: str
    task: str  # "classification" or "regression"
    dataset: str  # the TDC dataset the model was trained on
    n_train: Optional[int]  # training-set size, None when not recorded
    unit: str = ""
    floor: Optional[float] = None  # physical lower bound, if any
    ceiling: Optional[float] = None
    note: str = ""

    @property
    def is_probability(self) -> bool:
        return self.task == "classification"


def _e(*args, **kwargs) -> Endpoint:
    return Endpoint(*args, **kwargs)


#: The 41 predicted endpoints, grouped the way a pharmacologist reads them.
#: Training-set sizes are the TDC ADMET Benchmark Group counts.
ENDPOINTS: tuple[Endpoint, ...] = (
    # -- Absorption ---------------------------------------------------
    _e("Caco2_Wang", "Caco-2 permeability", "absorption", "regression",
       "Caco2_Wang", 906, "log cm/s",
       note="Negative by construction; -4.5 is ordinary, not a failure."),
    _e("HIA_Hou", "Human intestinal absorption", "absorption",
       "classification", "HIA_Hou", 578),
    _e("Pgp_Broccatelli", "P-glycoprotein inhibition", "absorption",
       "classification", "Pgp_Broccatelli", 1212),
    _e("Bioavailability_Ma", "Oral bioavailability", "absorption",
       "classification", "Bioavailability_Ma", 640,
       note="Trained on 640 compounds; among the smaller sets here."),
    _e("Lipophilicity_AstraZeneca", "Lipophilicity (logD 7.4)", "absorption",
       "regression", "Lipophilicity_AstraZeneca", 4200, "logD"),
    _e("Solubility_AqSolDB", "Aqueous solubility", "absorption",
       "regression", "Solubility_AqSolDB", 9982, "log mol/L",
       note="Negative by construction."),
    _e("HydrationFreeEnergy_FreeSolv", "Hydration free energy",
       "absorption", "regression", "HydrationFreeEnergy_FreeSolv", 642,
       "kcal/mol", note="Negative by construction."),
    _e("PAMPA_NCATS", "PAMPA permeability", "absorption", "classification",
       "PAMPA_NCATS", 2035),
    # -- Distribution -------------------------------------------------
    _e("BBB_Martins", "Blood-brain barrier penetration", "distribution",
       "classification", "BBB_Martins", 1975),
    _e("PPBR_AZ", "Plasma protein binding", "distribution", "regression",
       "PPBR_AZ", 1614, "%", floor=0.0, ceiling=100.0),
    _e("VDss_Lombardo", "Volume of distribution at steady state",
       "distribution", "regression", "VDss_Lombardo", 1130, "log L/kg",
       note="Log-scaled, so negative values are ordinary."),
    # -- Metabolism ---------------------------------------------------
    _e("CYP1A2_Veith", "CYP1A2 inhibition", "metabolism", "classification",
       "CYP1A2_Veith", 12579),
    _e("CYP2C19_Veith", "CYP2C19 inhibition", "metabolism",
       "classification", "CYP2C19_Veith", 12665),
    _e("CYP2C9_Veith", "CYP2C9 inhibition", "metabolism", "classification",
       "CYP2C9_Veith", 12092),
    _e("CYP2D6_Veith", "CYP2D6 inhibition", "metabolism", "classification",
       "CYP2D6_Veith", 13130),
    _e("CYP3A4_Veith", "CYP3A4 inhibition", "metabolism", "classification",
       "CYP3A4_Veith", 12328),
    _e("CYP2C9_Substrate_CarbonMangels", "CYP2C9 substrate", "metabolism",
       "classification", "CYP2C9_Substrate_CarbonMangels", 666),
    _e("CYP2D6_Substrate_CarbonMangels", "CYP2D6 substrate", "metabolism",
       "classification", "CYP2D6_Substrate_CarbonMangels", 664),
    _e("CYP3A4_Substrate_CarbonMangels", "CYP3A4 substrate", "metabolism",
       "classification", "CYP3A4_Substrate_CarbonMangels", 667),
    # -- Excretion ----------------------------------------------------
    _e("Half_Life_Obach", "Half-life", "excretion", "regression",
       "Half_Life_Obach", 667, "hours", floor=0.0,
       note="A negative prediction means the compound is outside the "
            "training distribution, not that it clears instantly."),
    _e("Clearance_Hepatocyte_AZ", "Hepatocyte clearance", "excretion",
       "regression", "Clearance_Hepatocyte_AZ", 1213,
       "uL/min/10^6 cells", floor=0.0),
    _e("Clearance_Microsome_AZ", "Microsomal clearance", "excretion",
       "regression", "Clearance_Microsome_AZ", 1102, "mL/min/g",
       floor=0.0),
    # -- Toxicity -----------------------------------------------------
    _e("DILI", "Drug-induced liver injury", "toxicity", "classification",
       "DILI", 475,
       note="Hepatotoxicity. Trained on 475 compounds -- the smallest "
            "set behind any endpoint here, so treat it as a flag for "
            "closer reading rather than a result."),
    _e("AMES", "Ames mutagenicity", "toxicity", "classification",
       "AMES", 7255),
    _e("hERG", "hERG channel block", "toxicity", "classification",
       "hERG", 648),
    _e("ClinTox", "Clinical trial toxicity", "toxicity", "classification",
       "ClinTox", 1484,
       note="Trained on whether a trial failed for toxicity, which "
            "conflates many mechanisms."),
    _e("Carcinogens_Lagunin", "Carcinogenicity", "toxicity",
       "classification", "Carcinogens_Lagunin", 278,
       note="278 training compounds. The least supported model here."),
    _e("LD50_Zhu", "Acute oral toxicity (LD50)", "toxicity", "regression",
       "LD50_Zhu", 7385, "log(1/(mol/kg))"),
    _e("Skin_Reaction", "Skin sensitisation", "toxicity",
       "classification", "Skin_Reaction", 404),
    # -- Tox21 nuclear receptor panel ---------------------------------
    _e("NR-AR", "Androgen receptor", "tox21", "classification",
       "Tox21 NR-AR", 7265),
    _e("NR-AR-LBD", "Androgen receptor (ligand-binding domain)", "tox21",
       "classification", "Tox21 NR-AR-LBD", 6758),
    _e("NR-AhR", "Aryl hydrocarbon receptor", "tox21", "classification",
       "Tox21 NR-AhR", 6549),
    _e("NR-Aromatase", "Aromatase", "tox21", "classification",
       "Tox21 NR-Aromatase", 5821),
    _e("NR-ER", "Oestrogen receptor", "tox21", "classification",
       "Tox21 NR-ER", 6193),
    _e("NR-ER-LBD", "Oestrogen receptor (ligand-binding domain)", "tox21",
       "classification", "Tox21 NR-ER-LBD", 6955),
    _e("NR-PPAR-gamma", "PPAR-gamma", "tox21", "classification",
       "Tox21 NR-PPAR-gamma", 6450),
    # -- Tox21 stress response panel ----------------------------------
    _e("SR-ARE", "Antioxidant response element", "tox21",
       "classification", "Tox21 SR-ARE", 5832),
    _e("SR-ATAD5", "ATAD5 genotoxicity", "tox21", "classification",
       "Tox21 SR-ATAD5", 7072),
    _e("SR-HSE", "Heat shock response", "tox21", "classification",
       "Tox21 SR-HSE", 6467),
    _e("SR-MMP", "Mitochondrial membrane potential", "tox21",
       "classification", "Tox21 SR-MMP", 5810),
    _e("SR-p53", "p53 stress response", "tox21", "classification",
       "Tox21 SR-p53", 6774),
)

BY_COLUMN = {e.column: e for e in ENDPOINTS}

CATEGORY_ORDER = (
    "absorption",
    "distribution",
    "metabolism",
    "excretion",
    "toxicity",
    "tox21",
)

CATEGORY_LABELS = {
    "absorption": "Absorption",
    "distribution": "Distribution",
    "metabolism": "Metabolism",
    "excretion": "Excretion",
    "toxicity": "Toxicity",
    "tox21": "Tox21 assay panel",
}

#: Attached to every report. These are not hedges to be trimmed; each one
#: describes a way the numbers below can be read as more than they are.
STANDING_CAVEATS = (
    "Every value here is a model prediction, not a measurement. None of it "
    "has been tested in an assay.",
    "Classification endpoints are probabilities in the model's own terms, "
    "not probabilities of harm in a patient. The 0.5 cut is a convention.",
    "Regression endpoints are point estimates with no error bar, and can "
    "fall outside physical possibility when a compound sits outside the "
    "training distribution. Such values are flagged, not printed as fact.",
    "Training sets range from 278 compounds (carcinogenicity) to about "
    "13,000 (CYP2D6 inhibition). A prediction from a small set is a "
    "prompt to look, not a finding.",
    "The models were trained on approved and investigational drugs. A "
    "fragment, a covalent warhead or an unusual scaffold is outside that "
    "chemistry, and the model will still return a confident-looking number.",
)


class AdmetMLError(RuntimeError):
    """ADMET-AI could not be loaded or could not score a structure."""


@dataclass
class Prediction:
    """One endpoint's value for one compound."""

    endpoint: Endpoint
    value: float
    percentile: Optional[float] = None
    out_of_range: bool = False
    kind: str = "prediction"

    def to_dict(self) -> dict[str, Any]:
        return {
            "column": self.endpoint.column,
            "label": self.endpoint.label,
            "category": self.endpoint.category,
            "task": self.endpoint.task,
            "dataset": self.endpoint.dataset,
            "n_train": self.endpoint.n_train,
            "unit": self.endpoint.unit,
            "value": self.value,
            "drugbank_percentile": self.percentile,
            "out_of_range": self.out_of_range,
            "kind": self.kind,
            "note": self.endpoint.note,
        }


@dataclass
class CompoundPrediction:
    """Every endpoint for one compound."""

    name: str
    smiles: str
    predictions: list[Prediction] = field(default_factory=list)

    def by_category(self, category: str) -> list[Prediction]:
        return [p for p in self.predictions if p.endpoint.category == category]

    def get(self, column: str) -> Optional[Prediction]:
        for p in self.predictions:
            if p.endpoint.column == column:
                return p
        return None

    @property
    def flagged(self) -> list[Prediction]:
        """Predictions that fell outside physical possibility."""
        return [p for p in self.predictions if p.out_of_range]

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "smiles": self.smiles,
            "predictions": [p.to_dict() for p in self.predictions],
        }


def available() -> tuple[bool, str]:
    """Whether ADMET-AI can be imported, and what to do when it cannot."""
    try:
        import admet_ai  # noqa: F401
    except ImportError as error:
        return False, (
            f"admet-ai is not installed ({error}). Install the optional "
            'extra with: pip install -e ".[admet-ml]"  -- it pulls in '
            "PyTorch and Chemprop, which is a large download."
        )
    return True, "admet-ai is importable"


_MODEL = None


def _model():
    """The ADMET-AI ensemble, loaded once.

    Loading builds 41 Chemprop ensembles and takes a few seconds, so it is
    cached. The weights ship inside the package; nothing is downloaded.
    """
    global _MODEL
    if _MODEL is not None:
        return _MODEL
    ok, why = available()
    if not ok:
        raise AdmetMLError(why)
    try:
        from admet_ai import ADMETModel

        _MODEL = ADMETModel()
    except Exception as error:  # pragma: no cover - import-time failures vary
        raise AdmetMLError(
            f"admet-ai is installed but its models would not load: {error}"
        ) from error
    return _MODEL


def _flagged(endpoint: Endpoint, value: float) -> bool:
    """Whether a value is outside what the quantity can physically be."""
    if not math.isfinite(value):
        return True
    if endpoint.floor is not None and value < endpoint.floor:
        return True
    if endpoint.ceiling is not None and value > endpoint.ceiling:
        return True
    if endpoint.is_probability and not (0.0 <= value <= 1.0):
        return True
    return False


def predict(
    compounds: Iterable[tuple[str, str]],
) -> list[CompoundPrediction]:
    """Score ``(name, smiles)`` pairs.

    Raises :class:`AdmetMLError` rather than returning empty results, so a
    missing dependency or an unparseable structure cannot be mistaken for a
    compound with nothing to report.
    """
    pairs = [(str(n), str(s)) for n, s in compounds]
    if not pairs:
        raise AdmetMLError("no compounds were given to score")

    model = _model()
    smiles = [s for _, s in pairs]
    try:
        frame = model.predict(smiles=smiles)
    except Exception as error:
        raise AdmetMLError(f"ADMET-AI could not score the input: {error}") from error

    if len(frame) != len(pairs):
        raise AdmetMLError(
            f"ADMET-AI returned {len(frame)} rows for {len(pairs)} compounds; "
            "a structure was probably rejected, and matching them up by "
            "position would attach predictions to the wrong molecule"
        )

    results: list[CompoundPrediction] = []
    for row, (name, smi) in zip(frame.to_dict("records"), pairs):
        made = CompoundPrediction(name=name, smiles=smi)
        for endpoint in ENDPOINTS:
            if endpoint.column not in row:
                continue
            try:
                value = float(row[endpoint.column])
            except (TypeError, ValueError):
                continue
            percentile = row.get(endpoint.column + PERCENTILE_SUFFIX)
            try:
                percentile = float(percentile) if percentile is not None else None
            except (TypeError, ValueError):
                percentile = None
            made.predictions.append(
                Prediction(
                    endpoint=endpoint,
                    value=value,
                    percentile=percentile,
                    out_of_range=_flagged(endpoint, value),
                )
            )
        if not made.predictions:
            raise AdmetMLError(
                f"ADMET-AI returned no recognised endpoint for {name}; the "
                "installed version may report different column names than "
                "this module knows about"
            )
        results.append(made)
    return results


def format_value(prediction: Prediction) -> str:
    """One value, written so it cannot be mistaken for a measurement."""
    endpoint = prediction.endpoint
    if prediction.out_of_range:
        unit = f" {endpoint.unit}" if endpoint.unit else ""
        return f"{prediction.value:.4g}{unit} (outside the possible range)"
    if endpoint.is_probability:
        return f"p = {prediction.value:.3f}"
    unit = f" {endpoint.unit}" if endpoint.unit else ""
    return f"{prediction.value:.4g}{unit}"


def summary_lines(
    result: CompoundPrediction,
    categories: Optional[Iterable[str]] = None,
) -> list[str]:
    """A readable block for one compound, grouped by category."""
    wanted = set(categories) if categories else None
    lines = [f"{result.name}  ({result.smiles})"]
    for category in CATEGORY_ORDER:
        if wanted is not None and category not in wanted:
            continue
        group = result.by_category(category)
        if not group:
            continue
        lines.append(f"  {CATEGORY_LABELS[category]}")
        for prediction in group:
            value = format_value(prediction)
            n = prediction.endpoint.n_train
            trained = f"n={n}" if n else "n unrecorded"
            lines.append(
                f"    {prediction.endpoint.label:42s} {value:>34s}  [{trained}]"
            )
    flagged = [
        p for p in result.flagged
        if wanted is None or p.endpoint.category in wanted
    ]
    if flagged:
        lines.append("  Outside the possible range, so not usable as stated:")
        for prediction in flagged:
            lines.append(
                f"    {prediction.endpoint.label}: {prediction.value:.4g} "
                f"{prediction.endpoint.unit}".rstrip()
            )
    return lines
