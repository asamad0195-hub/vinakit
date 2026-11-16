"""Analytic tests for enrichment_metrics.

Every assertion here is checkable by hand or against an independent
implementation. Nothing in this file needs a receptor, a docking run, or
RDKit, which is the point: if the metrics are wrong, no amount of careful
docking saves the conclusion, and a metric bug is invisible in a real run
because the output is a plausible number either way.

Independent checks used:
  - brute-force O(n^2) pair counting for AUC
  - scipy.stats.mannwhitneyu for AUC
  - trapezoidal integration of the ROC curve for AUC
  - Monte Carlo over random shuffles for the BEDROC and RIE baselines
  - hand-worked arithmetic for the enrichment factors

Run with `python3 test_enrichment_metrics.py` or under pytest.
"""

from __future__ import annotations

import math
import random
import warnings

from enrichment_metrics import (
    DEFAULT_ALPHA,
    bedroc,
    bedroc_random_expectation,
    bootstrap_ci,
    enrichment_factor,
    metric_set,
    midranks,
    rie,
    roc_auc,
    roc_curve,
)

TOL = 1e-9


def close(a: float, b: float, tol: float = 1e-9) -> bool:
    return abs(a - b) <= tol


# ---------------------------------------------------------------------------
# Ranking primitives
# ---------------------------------------------------------------------------


def test_midranks_ties_share_mean_rank():
    # Three-way tie at the top occupies ranks 1,2,3 -> each gets 2.0.
    assert midranks([5.0, 5.0, 5.0, 1.0]) == [2.0, 2.0, 2.0, 4.0]
    # No ties: plain ranks, 1 = best = highest score.
    assert midranks([3.0, 1.0, 2.0]) == [1.0, 3.0, 2.0]
    # Tie in the middle: ranks 2,3 -> 2.5 each.
    assert midranks([9.0, 4.0, 4.0, 0.0]) == [1.0, 2.5, 2.5, 4.0]


def test_midranks_are_order_independent():
    rng = random.Random(1)
    scores = [rng.choice([1.0, 2.0, 3.0]) for _ in range(40)]
    ranks = midranks(scores)
    perm = list(range(40))
    rng.shuffle(perm)
    shuffled = [scores[i] for i in perm]
    shuffled_ranks = midranks(shuffled)
    for new_pos, old_pos in enumerate(perm):
        assert close(shuffled_ranks[new_pos], ranks[old_pos])


# ---------------------------------------------------------------------------
# ROC-AUC
# ---------------------------------------------------------------------------


def _auc_bruteforce(scores, labels):
    """O(n^2) definition: P(active outranks decoy), ties count a half."""
    act = [s for s, l in zip(scores, labels) if l]
    dec = [s for s, l in zip(scores, labels) if not l]
    acc = 0.0
    for a in act:
        for d in dec:
            acc += 1.0 if a > d else (0.5 if a == d else 0.0)
    return acc / (len(act) * len(dec))


def test_auc_extremes():
    # Perfect: both actives above both decoys.
    assert close(roc_auc([4.0, 3.0, 2.0, 1.0], [1, 1, 0, 0]), 1.0)
    # Perfectly inverted.
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        assert close(roc_auc([4.0, 3.0, 2.0, 1.0], [0, 0, 1, 1]), 0.0)
    # Everything tied: no information, exactly 0.5.
    assert close(roc_auc([1.0] * 6, [1, 1, 0, 0, 0, 0]), 0.5)


def test_auc_matches_bruteforce_with_ties():
    rng = random.Random(7)
    for trial in range(300):
        n = rng.randint(6, 60)
        # Coarse score grid, so ties are frequent and actually get exercised.
        scores = [float(rng.randint(0, 6)) for _ in range(n)]
        labels = [rng.randint(0, 1) for _ in range(n)]
        if not (0 < sum(labels) < n):
            continue
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            got = roc_auc(scores, labels)
        want = _auc_bruteforce(scores, labels)
        assert close(got, want, 1e-12), f"trial {trial}: {got} vs {want}"


def test_auc_matches_scipy_mannwhitney():
    try:
        from scipy.stats import mannwhitneyu
    except ImportError:
        print("  (skipped: scipy unavailable)")
        return
    rng = random.Random(11)
    for _ in range(50):
        n = rng.randint(20, 120)
        scores = [float(rng.randint(0, 20)) for _ in range(n)]
        labels = [1 if rng.random() < 0.2 else 0 for _ in range(n)]
        if not (0 < sum(labels) < n):
            continue
        act = [s for s, l in zip(scores, labels) if l]
        dec = [s for s, l in zip(scores, labels) if not l]
        u = mannwhitneyu(act, dec, alternative="two-sided").statistic
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            got = roc_auc(scores, labels)
        assert close(got, u / (len(act) * len(dec)), 1e-12)


def test_auc_equals_roc_curve_area():
    rng = random.Random(13)
    for _ in range(100):
        n = rng.randint(10, 90)
        scores = [float(rng.randint(0, 8)) for _ in range(n)]
        labels = [rng.randint(0, 1) for _ in range(n)]
        if not (0 < sum(labels) < n):
            continue
        fpr, tpr = roc_curve(scores, labels)
        area = sum(
            (fpr[i + 1] - fpr[i]) * (tpr[i + 1] + tpr[i]) / 2.0
            for i in range(len(fpr) - 1)
        )
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            assert close(roc_auc(scores, labels), area, 1e-12)


def test_roc_curve_endpoints_and_monotonicity():
    scores = [5.0, 4.0, 4.0, 3.0, 2.0, 1.0]
    labels = [1, 0, 1, 0, 1, 0]
    fpr, tpr = roc_curve(scores, labels)
    assert (fpr[0], tpr[0]) == (0.0, 0.0)
    assert close(fpr[-1], 1.0) and close(tpr[-1], 1.0)
    assert all(fpr[i] <= fpr[i + 1] for i in range(len(fpr) - 1))
    assert all(tpr[i] <= tpr[i + 1] for i in range(len(tpr) - 1))


def test_auc_warns_on_inverted_scores():
    """Passing raw Vina affinity instead of -affinity must be caught."""
    rng = random.Random(3)
    # Actives genuinely bind better: affinity more negative.
    aff = [-9.0 + rng.random() for _ in range(20)] + [
        -6.0 + rng.random() for _ in range(80)
    ]
    labels = [1] * 20 + [0] * 80
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        roc_auc(aff, labels)  # wrong direction on purpose
    assert any("below random" in str(w.message) for w in caught), (
        "the inverted-score guard did not fire"
    )
    # Correct direction: no warning, and a good AUC.
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        auc = roc_auc([-a for a in aff], labels)
    assert not caught and auc > 0.95


def test_weighted_auc_cancels_analogue_duplication():
    """The scaffold-weighting claim, tested directly.

    Take a set, then clone one active 20 times to simulate a congeneric
    series. Unweighted AUC shifts because that one compound now votes 20
    times. Weighting each clone by 1/20 must recover the original value
    exactly.
    """
    rng = random.Random(23)
    scores = [rng.random() for _ in range(200)]
    labels = [1 if i < 10 else 0 for i in range(200)]
    base = roc_auc(scores, labels)

    clone_idx = 3
    k = 20
    scores2 = list(scores) + [scores[clone_idx]] * (k - 1)
    labels2 = list(labels) + [1] * (k - 1)
    weights2 = [1.0] * 200 + [0.0] * (k - 1)
    # Give the whole clone group a combined weight of 1.
    weights2[clone_idx] = 1.0 / k
    for j in range(200, 200 + k - 1):
        weights2[j] = 1.0 / k

    with warnings.catch_warnings():
        # The duplication drags the unweighted AUC below 0.5, which trips the
        # inverted-score guard. That is the point of the comparison.
        warnings.simplefilter("ignore", RuntimeWarning)
        unweighted = roc_auc(scores2, labels2)
    weighted = roc_auc(scores2, labels2, weights2)
    assert close(weighted, base, 1e-12), f"{weighted} vs {base}"
    assert not close(unweighted, base, 1e-6), (
        "duplication did not perturb the unweighted AUC, so this test is "
        "not exercising what it claims to"
    )


# ---------------------------------------------------------------------------
# Enrichment factor
# ---------------------------------------------------------------------------


def test_ef_hand_worked():
    """100 compounds, 10 actives, 5 of them in the top 10.

    hit rate in top 10% = 5/10 = 50%; baseline = 10/100 = 10%; EF = 5.0.
    """
    scores = [100.0 - i for i in range(100)]
    labels = [0] * 100
    for i in range(5):
        labels[i] = 1  # five actives at the very top
    for i in range(50, 55):
        labels[i] = 1  # five more in the middle
    ef = enrichment_factor(scores, labels, 0.10)
    assert ef.n_top == 10
    assert close(ef.actives_in_top, 5.0)
    assert close(ef.hit_rate, 0.5)
    assert close(ef.baseline_rate, 0.1)
    assert close(ef.ef, 5.0)
    assert close(ef.ef_max, 10.0)  # min(1/0.10, 100/10)


def test_ef_ceiling_is_attained_by_a_perfect_ranking():
    for n, n_act, frac in [(1000, 20, 0.01), (500, 50, 0.05), (1530, 30, 0.01)]:
        scores = [float(n - i) for i in range(n)]
        labels = [1 if i < n_act else 0 for i in range(n)]
        ef = enrichment_factor(scores, labels, frac)
        n_top = math.ceil(frac * n)
        expected = min(1.0 / frac, n / n_act)
        if n_act >= n_top:
            # Top slice is entirely active: EF hits the ceiling exactly.
            assert close(ef.ef, expected, 1e-9), (
                f"n={n} n_act={n_act} frac={frac}: {ef.ef} vs {expected}"
            )
            assert close(ef.fraction_of_max, 1.0, 1e-9)


def test_ef_fractional_tie_credit():
    """The cutoff falling inside a tie group must give expected value.

    20 compounds, top-10% slice is 2 compounds. Ranks 1-4 are all tied at
    score 9.0 and two of those four are active. Two of the four tied
    compounds fill the slice, so the expected number of actives in the top
    slice is 2 * (2/4) = 1.0 -- not 0 (if decoys sorted first) and not 2 (if
    actives sorted first).
    """
    scores = [9.0, 9.0, 9.0, 9.0] + [float(5 - i * 0.1) for i in range(16)]
    labels = [1, 0, 1, 0] + [0] * 16
    ef = enrichment_factor(scores, labels, 0.10)
    assert ef.n_top == 2
    assert ef.tie_split
    assert close(ef.actives_in_top, 1.0)
    assert close(ef.baseline_rate, 2 / 20)
    assert close(ef.ef, (1.0 / 2) / (2 / 20))


def test_ef_is_order_independent_under_ties():
    """Sorting the input file must not change the answer."""
    rng = random.Random(17)
    n = 400
    scores = [float(rng.randint(0, 30)) for _ in range(n)]
    labels = [1 if rng.random() < 0.1 else 0 for _ in range(n)]
    base = enrichment_factor(scores, labels, 0.05).ef
    for seed in range(20):
        perm = list(range(n))
        random.Random(seed).shuffle(perm)
        got = enrichment_factor(
            [scores[i] for i in perm], [labels[i] for i in perm], 0.05
        ).ef
        assert close(got, base, 1e-12)
    # And specifically the adversarial orderings: actives first, actives last.
    by_active = sorted(range(n), key=lambda i: -labels[i])
    assert close(
        enrichment_factor(
            [scores[i] for i in by_active], [labels[i] for i in by_active], 0.05
        ).ef,
        base,
        1e-12,
    )


def test_ef_random_ranking_is_about_one():
    rng = random.Random(29)
    n, n_act = 2000, 100
    vals = []
    for _ in range(400):
        labels = [0] * n
        for i in rng.sample(range(n), n_act):
            labels[i] = 1
        scores = [float(n - i) for i in range(n)]
        vals.append(enrichment_factor(scores, labels, 0.05).ef)
    mean = sum(vals) / len(vals)
    assert 0.9 < mean < 1.1, f"random EF5% averaged {mean}, expected ~1"


# ---------------------------------------------------------------------------
# RIE and BEDROC
# ---------------------------------------------------------------------------


def test_rie_random_is_one():
    rng = random.Random(31)
    n, n_act = 1500, 30
    vals = []
    for _ in range(500):
        labels = [0] * n
        for i in rng.sample(range(n), n_act):
            labels[i] = 1
        scores = [float(n - i) for i in range(n)]
        vals.append(rie(scores, labels, DEFAULT_ALPHA))
    mean = sum(vals) / len(vals)
    assert close(mean, 1.0, 0.06), f"random RIE averaged {mean}, expected 1.0"


def test_bedroc_exact_bounds():
    """A perfect ranking must be exactly 1.0 and the worst exactly 0.0.

    This is the test that distinguishes the exact normalisation from the
    continuous approximation, which misses both ends on small sets.
    """
    for n, n_act in [(100, 10), (1000, 50), (1530, 30), (50, 3), (200, 1)]:
        if n_act >= n:
            continue
        scores = [float(n - i) for i in range(n)]
        best = [1 if i < n_act else 0 for i in range(n)]
        worst = [1 if i >= n - n_act else 0 for i in range(n)]
        assert close(bedroc(scores, best).value, 1.0, 1e-12), (n, n_act)
        assert close(bedroc(scores, worst).value, 0.0, 1e-12), (n, n_act)


def test_bedroc_random_baseline_matches_monte_carlo():
    """The headline correctness check on the baseline.

    If this fails, every BEDROC in the report is being compared against the
    wrong reference and conclusions invert.
    """
    rng = random.Random(37)
    for n, n_act in [(1000, 50), (1530, 30), (400, 200)]:
        analytic = bedroc_random_expectation(n, n_act, DEFAULT_ALPHA)
        scores = [float(n - i) for i in range(n)]
        vals = []
        for _ in range(1500):
            labels = [0] * n
            for i in rng.sample(range(n), n_act):
                labels[i] = 1
            vals.append(bedroc(scores, labels, DEFAULT_ALPHA).value)
        mc = sum(vals) / len(vals)
        assert close(analytic, mc, 0.01), (
            f"n={n} n_act={n_act}: analytic {analytic:.4f} vs Monte Carlo "
            f"{mc:.4f}"
        )
    # And the specific claim in the docstring: a 1:1 ratio IS 0.5.
    assert close(bedroc_random_expectation(1000, 500, DEFAULT_ALPHA), 0.5, 1e-3)
    # ...while the DUD-E-like ratio is nowhere near it.
    assert bedroc_random_expectation(1530, 30, DEFAULT_ALPHA) < 0.1


def test_bedroc_closed_form_is_exact_not_approximate():
    """The published closed form equals the discrete bounds at every N.

    Written first as "the approximation converges at large N", which failed:
    the gap was 1.1e-16 at N=100, 1000 and 10000 alike. The geometric sums in
    the numerator and denominator cancel, so the closed form is not an
    approximation of the discrete normalisation -- it is the same expression.
    Asserting exact agreement is the stronger test, and it guards both code
    paths against a future edit to either.
    """
    rng = random.Random(41)
    for n in (20, 100, 1000, 10000):
        n_act = max(1, n // 50)
        scores = [float(n - i) for i in range(n)]
        labels = [0] * n
        # Mildly enriched ranking, so neither end is degenerate.
        jittered = sorted(range(n), key=lambda i: i + rng.random() * n * 0.3)
        for i in jittered[:n_act]:
            labels[i] = 1
        bd = bedroc(scores, labels)
        assert bd.normalisation_gap < 1e-9, (
            f"N={n}: exact {bd.value!r} vs closed form {bd.continuous!r}, "
            f"gap {bd.normalisation_gap:.3e}"
        )


def test_bedroc_rewards_early_recognition_more_than_auc():
    """The reason BEDROC exists, demonstrated.

    Ranking A puts 5 actives at the very top and 5 at the very bottom.
    Ranking B spreads all 10 through the upper middle. AUC can prefer B while
    BEDROC prefers A, because only A would actually have produced hits in a
    top-20 purchase.
    """
    n = 1000
    scores = [float(n - i) for i in range(n)]
    a = [0] * n
    for i in list(range(5)) + list(range(n - 5, n)):
        a[i] = 1
    b = [0] * n
    for i in range(200, 300, 10):
        b[i] = 1
    auc_a = roc_auc(scores, a)
    auc_b = roc_auc(scores, b)
    bed_a = bedroc(scores, a).value
    bed_b = bedroc(scores, b).value
    assert auc_b > auc_a, f"AUC: A {auc_a:.3f} B {auc_b:.3f}"
    assert bed_a > bed_b, f"BEDROC: A {bed_a:.3f} B {bed_b:.3f}"


# ---------------------------------------------------------------------------
# Bootstrap
# ---------------------------------------------------------------------------


def test_bootstrap_brackets_point_and_is_reproducible():
    rng = random.Random(43)
    n = 800
    labels = [1 if i < 40 else 0 for i in range(n)]
    scores = [
        rng.gauss(1.5 if labels[i] else 0.0, 1.0) for i in range(n)
    ]
    r1 = bootstrap_ci(
        lambda s, l: roc_auc(s, l, warn_inverted=False),
        scores, labels, n_resamples=500, seed=5,
    )
    r2 = bootstrap_ci(
        lambda s, l: roc_auc(s, l, warn_inverted=False),
        scores, labels, n_resamples=500, seed=5,
    )
    assert (r1.low, r1.high) == (r2.low, r2.high), "bootstrap is not seeded"
    assert r1.low <= r1.point <= r1.high
    assert r1.high - r1.low > 0


def test_bootstrap_interval_narrows_with_more_actives():
    rng = random.Random(47)

    def ci_width(n_act):
        n = 50 * n_act
        labels = [1 if i < n_act else 0 for i in range(n)]
        scores = [rng.gauss(1.2 if labels[i] else 0.0, 1.0) for i in range(n)]
        r = bootstrap_ci(
            lambda s, l: roc_auc(s, l, warn_inverted=False),
            scores, labels, n_resamples=400, seed=9,
        )
        return r.high - r.low

    narrow = ci_width(400)
    wide = ci_width(10)
    assert wide > narrow * 2, f"10 actives: {wide:.3f}, 400 actives: {narrow:.3f}"


# ---------------------------------------------------------------------------
# Guards
# ---------------------------------------------------------------------------


def test_degenerate_inputs_raise():
    for scores, labels in [
        ([], []),
        ([1.0, 2.0], [0, 0]),
        ([1.0, 2.0], [1, 1]),
        ([1.0, float("nan")], [1, 0]),
        ([1.0, 2.0, 3.0], [1, 0]),
    ]:
        try:
            roc_auc(scores, labels)
        except ValueError:
            continue
        raise AssertionError(f"no ValueError for {scores!r} {labels!r}")


def test_metric_set_runs_end_to_end():
    rng = random.Random(53)
    n, n_act = 1530, 30
    labels = [1 if i < n_act else 0 for i in range(n)]
    # Vina-like scores: three decimal places, so ties are real.
    scores = [
        round(rng.gauss(1.1 if labels[i] else 0.0, 0.9), 3) for i in range(n)
    ]
    ms = metric_set("test", scores, labels, n_resamples=200)
    assert ms.n == n and ms.n_active == n_act
    assert 0.0 <= ms.bedroc.point <= 1.0
    assert 0.01 in ms.efs
    text = "\n".join(ms.lines())
    assert "random" in text and "EF1%" in text
    return text


# ---------------------------------------------------------------------------


def main() -> int:
    tests = [
        (name, fn)
        for name, fn in sorted(globals().items())
        if name.startswith("test_") and callable(fn)
    ]
    failed = 0
    for name, fn in tests:
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"FAIL  {name}\n        {type(exc).__name__}: {exc}")
        else:
            print(f"pass  {name}")
    print()
    print(f"{len(tests) - failed}/{len(tests)} passed")
    if not failed:
        print()
        print("Sample output from metric_set on synthetic data:")
        for line in test_metric_set_runs_end_to_end().splitlines():
            print("    " + line)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
