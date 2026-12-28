"""Tests for the predicted-ADMET layer.

The point of these is not that ADMET-AI works -- that is upstream's
problem -- but that this module cannot quietly present a prediction as a
measurement, and cannot print a physically impossible number as fact.

Most tests here run without admet-ai installed, because the things worth
protecting are the metadata and the range checks, and those are ours.
"""

from __future__ import annotations

import math

import pytest

from vinakit import admet_ml as ml


# -- metadata ---------------------------------------------------------


def test_every_endpoint_names_its_training_set():
    """A prediction without provenance is indistinguishable from a fact."""
    for endpoint in ml.ENDPOINTS:
        assert endpoint.dataset, f"{endpoint.column} names no training set"
        assert endpoint.task in {"classification", "regression"}
        assert endpoint.category in ml.CATEGORY_ORDER
        assert endpoint.label, f"{endpoint.column} has no readable label"


def test_regression_endpoints_carry_a_unit():
    """A bare number with no unit invites being read as whatever suits."""
    for endpoint in ml.ENDPOINTS:
        if endpoint.task == "regression":
            assert endpoint.unit, f"{endpoint.column} has no unit"


def test_no_endpoint_overlaps_the_calculated_module():
    """Each calculated quantity must have exactly one source.

    ADMET-AI returns molecular weight, logP, TPSA and the alert counts as
    well. vinakit.admet computes those from RDKit. Reporting both would put
    two slightly different numbers for the same quantity in one document.
    """
    described = {e.column for e in ml.ENDPOINTS}
    assert described.isdisjoint(set(ml.OVERLAPS))


def test_columns_are_unique():
    columns = [e.column for e in ml.ENDPOINTS]
    assert len(columns) == len(set(columns))


# -- the range check, which is the part that protects the reader ------


def _endpoint(column):
    return ml.BY_COLUMN[column]


def test_a_negative_half_life_is_flagged():
    """The real failure this was written for: aspirin at -19.73 hours."""
    endpoint = _endpoint("Half_Life_Obach")
    assert endpoint.floor == 0.0
    assert ml._flagged(endpoint, -19.73)
    assert not ml._flagged(endpoint, 89.98)


@pytest.mark.parametrize(
    "column,value",
    [
        # These are log-scaled or free energies. Negative is ordinary, and
        # flagging them would cry wolf on every well-behaved compound.
        ("Caco2_Wang", -4.564),
        ("Solubility_AqSolDB", -1.6243),
        ("VDss_Lombardo", -2.7048),
        ("HydrationFreeEnergy_FreeSolv", -9.4178),
        ("Lipophilicity_AstraZeneca", -0.98742),
    ],
)
def test_legitimately_negative_endpoints_are_not_flagged(column, value):
    assert not ml._flagged(_endpoint(column), value)


def test_a_probability_outside_zero_to_one_is_flagged():
    endpoint = _endpoint("DILI")
    assert not ml._flagged(endpoint, 0.675)
    assert ml._flagged(endpoint, 1.4)
    assert ml._flagged(endpoint, -0.1)


def test_plasma_protein_binding_is_bounded_both_ways():
    endpoint = _endpoint("PPBR_AZ")
    assert not ml._flagged(endpoint, 63.3)
    assert ml._flagged(endpoint, -5.0)
    assert ml._flagged(endpoint, 140.0)


def test_a_non_finite_value_is_flagged():
    endpoint = _endpoint("Half_Life_Obach")
    assert ml._flagged(endpoint, float("nan"))
    assert ml._flagged(endpoint, math.inf)


# -- formatting -------------------------------------------------------


def test_a_flagged_value_says_so_in_its_own_text():
    """Someone reading one line out of context still has to see it."""
    prediction = ml.Prediction(
        endpoint=_endpoint("Half_Life_Obach"),
        value=-19.73,
        out_of_range=True,
    )
    text = ml.format_value(prediction)
    assert "outside the possible range" in text
    assert "-19.73" in text


def test_a_probability_is_not_printed_as_a_verdict():
    prediction = ml.Prediction(endpoint=_endpoint("DILI"), value=0.9706)
    text = ml.format_value(prediction)
    assert text.startswith("p = ")
    for verdict in ("yes", "no", "toxic", "positive", "likely"):
        assert verdict not in text.lower()


def test_every_prediction_carries_prediction_as_its_kind():
    prediction = ml.Prediction(endpoint=_endpoint("DILI"), value=0.5)
    assert prediction.to_dict()["kind"] == "prediction"
    assert prediction.to_dict()["n_train"] == 475


def test_the_caveats_are_not_empty_and_mention_the_main_traps():
    joined = " ".join(ml.STANDING_CAVEATS).lower()
    assert "not a measurement" in joined
    assert "0.5" in joined  # the threshold convention
    assert "training" in joined


# -- failure behaviour ------------------------------------------------


def test_scoring_nothing_raises_rather_than_returning_empty():
    """An empty result must not read as 'this compound is clean'."""
    with pytest.raises(ml.AdmetMLError):
        ml.predict([])


def test_availability_explains_how_to_install_when_missing():
    ok, why = ml.available()
    if not ok:
        assert "admet-ml" in why or "admet-ai" in why


# -- the real model, when it is installed -----------------------------


@pytest.fixture(scope="module")
def scored():
    pytest.importorskip("admet_ai", reason="admet-ai is not installed")
    return ml.predict(
        [
            ("aspirin", "CC(=O)Oc1ccccc1C(=O)O"),
            ("erlotinib", "CCOc1cc2ncnc(Nc3cccc(C#C)c3)c2cc1OCCOC"),
        ]
    )


def test_the_installed_model_reports_every_endpoint_we_describe(scored):
    """Guards against an upstream release renaming columns under us.

    If ADMET-AI renames a column, the endpoint silently disappears from
    the report rather than erroring, so nothing downstream would notice
    that hepatotoxicity had stopped being reported.
    """
    for result in scored:
        reported = {p.endpoint.column for p in result.predictions}
        missing = {e.column for e in ml.ENDPOINTS} - reported
        assert not missing, f"no longer reported by admet-ai: {sorted(missing)}"


def test_hepatotoxicity_is_present_and_ordered_sensibly(scored):
    """Erlotinib above aspirin for DILI.

    Not a strong claim -- it is one model on 475 compounds -- but EGFR
    inhibitors carry a real liver-injury signal and aspirin does not, so
    the reverse ordering would suggest something wired up wrong.
    """
    aspirin, erlotinib = scored
    a = aspirin.get("DILI")
    e = erlotinib.get("DILI")
    assert a is not None and e is not None
    assert 0.0 <= a.value <= 1.0
    assert 0.0 <= e.value <= 1.0
    assert e.value > a.value


def test_aspirins_impossible_half_life_survives_into_the_result(scored):
    """The end-to-end version of the range check."""
    aspirin = scored[0]
    half_life = aspirin.get("Half_Life_Obach")
    assert half_life is not None
    if half_life.value < 0:
        assert half_life.out_of_range
        assert half_life in aspirin.flagged
