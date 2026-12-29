"""How hard to search is a property of the box, not a constant.

Vina's default of 8 is tuned for a tight redocking box. Held fixed while
the box grows it samples the volume progressively more thinly, and that
does not announce itself: there is no error, only scores that move
between seeds and a ranking that is not reproducible. A blind-docking
box can be twenty times the volume of a pocket, so the default scales
with the volume and a value the user sets is used as given.
"""

import pytest

from vinakit import defaults
from vinakit.config import Config
from vinakit.gridbox import GridBox
from vinakit.pipeline import _resolve_exhaustiveness


def _box(edge):
    return GridBox(
        center=(0.0, 0.0, 0.0), size=(edge, edge, edge),
        source="explicit", detail="test",
    )


def _config(**kwargs):
    return Config(receptor="x.pdb", **kwargs)


# --- scaling ---------------------------------------------------------------


def test_a_bigger_box_is_searched_harder():
    small = _resolve_exhaustiveness(_config(), _box(20.0), announce=False)
    large = _resolve_exhaustiveness(_config(), _box(60.0), announce=False)
    assert large > small


def test_a_tight_box_does_not_go_below_vinas_default():
    assert _resolve_exhaustiveness(
        _config(), _box(5.0), announce=False
    ) >= 8


def test_the_scaling_is_capped():
    # Past some point more sampling costs more than it buys, and an
    # unbounded number would turn a large blind box into a run nobody
    # waits for.
    assert _resolve_exhaustiveness(
        _config(), _box(500.0), announce=False
    ) <= 128


def test_a_blind_sized_box_asks_for_substantially_more():
    # 6YUN blind: 261650 A^3 -> 88 in the real run.
    value = _resolve_exhaustiveness(_config(), _box(64.0), announce=False)
    assert value >= 32


def test_the_value_is_a_multiple_of_eight():
    # Exhaustiveness is conventionally stepped in eights.
    for edge in (10.0, 25.0, 40.0, 64.0, 100.0):
        assert _resolve_exhaustiveness(
            _config(), _box(edge), announce=False
        ) % 8 == 0


def test_the_same_box_always_gives_the_same_answer():
    first = _resolve_exhaustiveness(_config(), _box(37.0), announce=False)
    second = _resolve_exhaustiveness(_config(), _box(37.0), announce=False)
    assert first == second


# --- what the user asked for wins -----------------------------------------


def test_an_explicit_value_is_used_as_given():
    assert _resolve_exhaustiveness(
        _config(exhaustiveness=64), _box(20.0), announce=False
    ) == 64


def test_an_explicit_value_below_the_recommendation_is_still_honoured():
    # Said plainly: the run warns, it does not override. Someone timing a
    # quick look has a reason, and silently taking ten times as long
    # would be worse than the under-sampling.
    assert _resolve_exhaustiveness(
        _config(exhaustiveness=8), _box(64.0), announce=False
    ) == 8


def test_an_explicit_value_above_the_recommendation_is_not_lowered():
    assert _resolve_exhaustiveness(
        _config(exhaustiveness=128), _box(10.0), announce=False
    ) == 128


def test_zero_means_scale_to_the_box():
    scaled = _resolve_exhaustiveness(_config(exhaustiveness=0), _box(50.0),
                                     announce=False)
    assert scaled == _box(50.0).recommended_exhaustiveness


# --- the config accepts the sentinel --------------------------------------


def test_zero_is_a_valid_configuration():
    assert _config(exhaustiveness=0).validate_self() == []


def test_a_negative_value_is_refused():
    assert _config(exhaustiveness=-1).validate_self() != []


def test_the_default_is_to_scale():
    assert _config().exhaustiveness == 0
