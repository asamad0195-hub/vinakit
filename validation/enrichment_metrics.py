"""Early-recognition metrics for retrospective enrichment.

This module is deliberately free of any vinakit import. It takes scores and
labels and nothing else, so its correctness can be established against
analytic cases (see test_enrichment_metrics.py) without a receptor, a docking
run, or RDKit anywhere in the picture.

CONVENTIONS, because every one of these is a place implementations silently
disagree:

Score direction
    Every function here takes `scores` where HIGHER IS BETTER. Vina affinity is
    negative-is-better, so callers pass ``-affinity``. Passing affinity
    directly produces a beautifully computed, exactly inverted answer, which
    is why `roc_auc` warns when it lands below 0.5 on a set this size.

Ties
    Vina reports affinity to three decimal places, so ties are common in a
    1,000-compound screen: roughly 1 in 40 compounds shares a score with
    another. An implementation that breaks ties by input order can be gamed by
    sorting the input file, and will report different enrichment for the same
    data depending on whether actives happened to be listed first. Every
    function here gives ties their expected value under random tie-breaking:
    midranks for the rank-based metrics, fractional credit at the cutoff for
    enrichment factors.

Cutoff rounding
    `enrichment_factor` takes the top ``ceil(fraction * N)`` compounds and
    reports `n_top` alongside the result, because the convention varies
    (truncate, round, ceil) and a 1% cutoff on 1,530 compounds is 15.3. The
    number reported is always the number actually used.

BEDROC normalisation
    Computed from the exact discrete bounds for the given (N, n_actives), and
    cross-checked against the published closed form every time. Those two
    turn out to be algebraically identical rather than approximations of each
    other -- the geometric sums cancel -- and agree to machine precision even
    at N=20, which was worth establishing rather than assuming. The
    cross-check is kept because it costs nothing and would catch a future
    edit to either path. See `bedroc`.

BEDROC random baseline
    Not 0.5. See `bedroc_random_expectation`, which is where the one genuine
    trap in this module lives.
"""

from __future__ import annotations

import math
import warnings
from dataclasses import dataclass, field
from typing import Callable, Optional, Sequence

__all__ = [
    "midranks",
    "roc_auc",
    "roc_curve",
    "enrichment_factor",
    "hit_rate",
    "rie",
    "bedroc",
    "bedroc_random_expectation",
    "bootstrap_ci",
    "BootstrapResult",
    "MetricSet",
    "metric_set",
    "DEFAULT_ALPHA",
]

#: Truchon & Bayly's conventional alpha. At this value roughly 80% of the
#: BEDROC score comes from the top 8% of the ranked list.
DEFAULT_ALPHA = 20.0


# ---------------------------------------------------------------------------
# Ranking primitives
# ---------------------------------------------------------------------------


def _check(scores: Sequence[float], labels: Sequence[int]) -> tuple[int, int]:
    if len(scores) != len(labels):
        raise ValueError(
            f"scores and labels differ in length: {len(scores)} vs "
            f"{len(labels)}"
        )
    n = len(scores)
    if n == 0:
        raise ValueError("empty input")
    n_active = sum(1 for v in labels if v)
    if n_active == 0:
        raise ValueError("no actives in the set: every metric here is undefined")
    if n_active == n:
        raise ValueError("no decoys in the set: every metric here is undefined")
    for s in scores:
        if not math.isfinite(s):
            raise ValueError(f"non-finite score in input: {s!r}")
    return n, n_active


def midranks(scores: Sequence[float]) -> list[float]:
    """Ranks with 1 = best (highest score), ties sharing their mean rank.

    Midranks are what make every downstream metric independent of input
    order. With three compounds tied at the top, each gets rank 2.0, which is
    the expected rank it would have under random tie-breaking.
    """
    order = sorted(range(len(scores)), key=lambda i: -scores[i])
    ranks = [0.0] * len(scores)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and scores[order[j + 1]] == scores[order[i]]:
            j += 1
        # Positions i..j (0-based) are tied; ranks are i+1..j+1.
        mean_rank = (i + 1 + j + 1) / 2.0
        for k in range(i, j + 1):
            ranks[order[k]] = mean_rank
        i = j + 1
    return ranks


# ---------------------------------------------------------------------------
# ROC
# ---------------------------------------------------------------------------


def roc_auc(
    scores: Sequence[float],
    labels: Sequence[int],
    weights: Optional[Sequence[float]] = None,
    *,
    warn_inverted: bool = True,
) -> float:
    """Area under the ROC curve, via the rank-sum identity.

    Equal to the probability that a randomly chosen active outranks a randomly
    chosen decoy, counting a tie as half. 0.5 is random.

    `weights` applies per-compound weights to the ACTIVES only (decoys are
    unweighted), which is how scaffold-weighted AUC is computed: an active in
    a 20-member congeneric series carries weight 1/20 so the series counts
    once rather than twenty times.

    AUC is reported here for completeness and for comparison with published
    benchmarks. It is the wrong headline number for a screen: it weights the
    whole ranking equally, and whether an active came 3,000th or 4,000th out
    of 5,000 has no bearing on a campaign that was only ever going to buy the
    top 50. Read BEDROC or EF1% first.
    """
    n, n_active = _check(scores, labels)

    if weights is None:
        ranks = midranks(scores)
        # Rank-sum over actives, converted to AUC. Ranks here are 1 = best,
        # so a low rank sum means good separation; flip to the usual
        # orientation at the end.
        rank_sum = sum(r for r, lab in zip(ranks, labels) if lab)
        n_decoy = n - n_active
        # Mann-Whitney U with 1=best ranks:
        #   U = n_a*n_d + n_a(n_a+1)/2 - rank_sum
        u = n_active * n_decoy + n_active * (n_active + 1) / 2.0 - rank_sum
        auc = u / (n_active * n_decoy)
    else:
        if len(weights) != n:
            raise ValueError("weights must match scores in length")
        act = [(scores[i], weights[i]) for i in range(n) if labels[i]]
        dec = [scores[i] for i in range(n) if not labels[i]]
        total_w = sum(w for _, w in act)
        if total_w <= 0:
            raise ValueError("active weights sum to zero")
        acc = 0.0
        for s_a, w_a in act:
            better = sum(1 for s_d in dec if s_a > s_d)
            tied = sum(1 for s_d in dec if s_a == s_d)
            acc += w_a * (better + 0.5 * tied)
        auc = acc / (total_w * len(dec))

    if warn_inverted and auc < 0.5 and n >= 50:
        warnings.warn(
            f"ROC-AUC is {auc:.3f}, below random. If the scores passed in "
            "were Vina affinities, they need negating: every function in this "
            "module expects higher = better.",
            RuntimeWarning,
            stacklevel=2,
        )
    return auc


def roc_curve(
    scores: Sequence[float], labels: Sequence[int]
) -> tuple[list[float], list[float]]:
    """(fpr, tpr) step points, starting at (0,0) and ending at (1,1).

    Tied scores advance both axes in a single step, which draws the diagonal
    chord across the tie group rather than a staircase that implies an
    ordering the scores do not contain.
    """
    n, n_active = _check(scores, labels)
    n_decoy = n - n_active

    order = sorted(range(n), key=lambda i: -scores[i])
    fpr = [0.0]
    tpr = [0.0]
    tp = 0
    fp = 0
    i = 0
    while i < n:
        j = i
        while j + 1 < n and scores[order[j + 1]] == scores[order[i]]:
            j += 1
        for k in range(i, j + 1):
            if labels[order[k]]:
                tp += 1
            else:
                fp += 1
        fpr.append(fp / n_decoy)
        tpr.append(tp / n_active)
        i = j + 1
    return fpr, tpr


# ---------------------------------------------------------------------------
# Enrichment factors
# ---------------------------------------------------------------------------


@dataclass
class EnrichmentFactor:
    """An enrichment factor and everything needed to reproduce it."""

    fraction: float
    n_top: int
    #: Expected actives in the top slice under random tie-breaking. Fractional
    #: when the cutoff falls inside a group of tied scores.
    actives_in_top: float
    hit_rate: float
    baseline_rate: float
    ef: float
    #: Largest EF attainable for this N and n_actives, which is min(1/f,
    #: N/n_actives). An EF1% of 12 means something different in a set where
    #: the ceiling is 50 than in one where the ceiling is 13.
    ef_max: float
    #: True if the cutoff landed inside a tie group, so the value is an
    #: expectation rather than a count.
    tie_split: bool = False

    @property
    def fraction_of_max(self) -> float:
        return self.ef / self.ef_max if self.ef_max > 0 else float("nan")


def enrichment_factor(
    scores: Sequence[float],
    labels: Sequence[int],
    fraction: float = 0.01,
    weights: Optional[Sequence[float]] = None,
) -> EnrichmentFactor:
    """Enrichment factor at the top `fraction` of the ranked list.

    EF is the hit rate in the top slice divided by the hit rate in the whole
    set: "screening beat random by this many fold". It is the metric that maps
    most directly onto a decision, because the top slice is what gets bought.

    Its weakness is brittleness. One active crossing the cutoff moves EF1% on
    a 1,500-compound set by about 3 units, so it needs a confidence interval
    to be read at all. `bootstrap_ci` supplies one.
    """
    n, n_active = _check(scores, labels)
    if not 0 < fraction <= 1:
        raise ValueError(f"fraction must be in (0, 1], got {fraction}")

    n_top = max(1, math.ceil(fraction * n))
    n_top = min(n_top, n)

    w = list(weights) if weights is not None else [1.0] * n
    if len(w) != n:
        raise ValueError("weights must match scores in length")
    total_w = sum(w[i] for i in range(n) if labels[i])
    if total_w <= 0:
        raise ValueError("active weights sum to zero")

    order = sorted(range(n), key=lambda i: -scores[i])
    cutoff = scores[order[n_top - 1]]

    strict_w = 0.0
    tie_w = 0.0
    tie_group = 0
    strict_count = 0
    for i in range(n):
        if scores[i] > cutoff:
            strict_count += 1
            if labels[i]:
                strict_w += w[i]
        elif scores[i] == cutoff:
            tie_group += 1
            if labels[i]:
                tie_w += w[i]

    needed = n_top - strict_count
    tie_split = tie_group > needed
    share = (needed / tie_group) if tie_group else 0.0
    actives_in_top = strict_w + share * tie_w

    hit = actives_in_top / n_top
    baseline = total_w / n
    ef = hit / baseline if baseline > 0 else float("nan")
    ef_max = min(1.0 / fraction, n / n_active)

    return EnrichmentFactor(
        fraction=fraction,
        n_top=n_top,
        actives_in_top=actives_in_top,
        hit_rate=hit,
        baseline_rate=baseline,
        ef=ef,
        ef_max=ef_max,
        tie_split=tie_split,
    )


def hit_rate(
    scores: Sequence[float], labels: Sequence[int], fraction: float = 0.01
) -> float:
    """Plain hit rate in the top slice, which is what a chemist asks for."""
    return enrichment_factor(scores, labels, fraction).hit_rate


# ---------------------------------------------------------------------------
# RIE and BEDROC
# ---------------------------------------------------------------------------


def _exp_rank_sum(ranks: Sequence[float], labels: Sequence[int], alpha: float,
                  n: int) -> float:
    return sum(
        math.exp(-alpha * r / n) for r, lab in zip(ranks, labels) if lab
    )


def rie(
    scores: Sequence[float],
    labels: Sequence[int],
    alpha: float = DEFAULT_ALPHA,
) -> float:
    """Robust Initial Enhancement (Truchon & Bayly 2007).

    An exponentially weighted enrichment: each active contributes
    ``exp(-alpha * rank / N)``, normalised by the expectation under a random
    ranking. 1.0 is random. Unlike EF it uses every active's position rather
    than a hard cutoff, so it does not jump when one compound crosses a line.

    Its scale depends on the fraction of actives in the set, which makes RIE
    values incomparable between benchmarks. BEDROC is RIE rescaled to fix
    exactly that, and is the one to report.
    """
    n, _ = _check(scores, labels)
    if alpha <= 0:
        raise ValueError(f"alpha must be positive, got {alpha}")
    ranks = midranks(scores)
    observed = _exp_rank_sum(ranks, labels, alpha, n)

    n_active = sum(1 for lab in labels if lab)
    # Expectation under a random ranking: each active equally likely at any
    # rank, so E[sum] = n_active * mean over all ranks.
    mean_term = sum(math.exp(-alpha * r / n) for r in range(1, n + 1)) / n
    expected = n_active * mean_term
    return observed / expected


def bedroc_random_expectation(
    n: int, n_active: int, alpha: float = DEFAULT_ALPHA
) -> float:
    """BEDROC of a random ranking, which is NOT 0.5 except at a 1:1 ratio.

    This is the single most misread number in the enrichment literature.
    BEDROC is bounded in [0, 1] and people reasonably assume the midpoint is
    the random baseline, but the exponential weighting is not symmetric: the
    best attainable exp-rank-sum packs all actives into the first few ranks
    where the weight is near 1, while the worst pushes them past where the
    weight has decayed to nothing. The random expectation therefore sits far
    below the midpoint whenever actives are a small fraction of the set.

    At alpha=20, verified against Monte Carlo over random shuffles:

        actives 50% of set -> random BEDROC 0.500
        actives 10% of set -> random BEDROC 0.116
        actives  5% of set -> random BEDROC 0.079
        actives  2% of set -> random BEDROC 0.061
        actives  1% of set -> random BEDROC 0.055

    A benchmark at the conventional DUD-E ratio of 50 decoys per active sits
    in the 0.02 row. Reading a BEDROC of 0.30 there as "worse than random"
    gets the conclusion backwards: it is roughly five times the random
    baseline. Every report this harness writes prints the baseline next to
    the value for exactly this reason.
    """
    if n_active <= 0 or n_active >= n:
        raise ValueError("need both actives and decoys")
    best = sum(math.exp(-alpha * r / n) for r in range(1, n_active + 1))
    worst = sum(math.exp(-alpha * r / n) for r in range(n - n_active + 1, n + 1))
    mean_term = sum(math.exp(-alpha * r / n) for r in range(1, n + 1)) / n
    expected = n_active * mean_term
    span = best - worst
    return (expected - worst) / span if span > 0 else float("nan")


@dataclass
class Bedroc:
    """BEDROC plus the cross-check between its two normalisations."""

    value: float
    alpha: float
    #: The literature closed form, which assumes N is large.
    continuous: float
    rie: float
    #: Exact RIE for a perfect and a worst-case ranking at this N, n_actives.
    rie_max: float
    rie_min: float
    #: What a random ranking scores at this N, n_actives and alpha. Compare
    #: `value` against THIS, not against 0.5.
    random_baseline: float = float("nan")

    @property
    def normalisation_gap(self) -> float:
        return abs(self.value - self.continuous)

    @property
    def fold_over_random(self) -> float:
        if not math.isfinite(self.random_baseline) or self.random_baseline <= 0:
            return float("nan")
        return self.value / self.random_baseline


def bedroc(
    scores: Sequence[float],
    labels: Sequence[int],
    alpha: float = DEFAULT_ALPHA,
) -> Bedroc:
    """Boltzmann-Enhanced Discrimination of ROC, exactly normalised.

    BEDROC is ROC-AUC with exponential weighting toward the front of the list.
    1.0 means every active came first and 0.0 means every active came last.
    It exists because AUC answers a question a screen does not ask and EF1%
    answers it too noisily.

    The random baseline is NOT 0.5. It depends on the fraction of actives in
    the set and is returned as `random_baseline` on the result; see
    `bedroc_random_expectation`. Compare the value against that.

    Normalisation is done from the exact discrete bounds: the RIE of a
    perfect ranking (all actives at ranks 1..n_a) and of a worst-case one
    (all at the bottom), for this specific N and n_actives. That puts a
    perfect ranking at exactly 1.0 and a worst case at exactly 0.0, which the
    tests assert to 1e-12.

    The published closed form is computed alongside and returned as
    `continuous`. It is often described -- including in an earlier draft of
    this docstring -- as a large-N approximation to the discrete bounds. It
    is not: the geometric sums cancel and the two expressions are
    algebraically identical, agreeing to machine precision even at N=20.
    `normalisation_gap` is therefore expected to be ~1e-16 always, and the
    harness warns if it ever exceeds 0.02, which can now only mean one of the
    two code paths has been broken by an edit.
    """
    n, n_active = _check(scores, labels)
    if alpha <= 0:
        raise ValueError(f"alpha must be positive, got {alpha}")

    ranks = midranks(scores)
    observed = _exp_rank_sum(ranks, labels, alpha, n)

    best = sum(math.exp(-alpha * r / n) for r in range(1, n_active + 1))
    worst = sum(
        math.exp(-alpha * r / n) for r in range(n - n_active + 1, n + 1)
    )
    span = best - worst
    value = (observed - worst) / span if span > 0 else float("nan")

    mean_term = sum(math.exp(-alpha * r / n) for r in range(1, n + 1)) / n
    expected = n_active * mean_term
    rie_obs = observed / expected
    rie_max_exact = best / expected
    rie_min_exact = worst / expected

    # Literature continuous approximation, for cross-checking.
    ra = n_active / n
    try:
        rie_max_c = (1 - math.exp(-alpha * ra)) / (ra * (1 - math.exp(-alpha)))
        rie_min_c = (1 - math.exp(alpha * ra)) / (ra * (1 - math.exp(alpha)))
        denom = rie_max_c - rie_min_c
        continuous = (rie_obs - rie_min_c) / denom if denom != 0 else float("nan")
    except OverflowError:
        continuous = float("nan")

    return Bedroc(
        value=value,
        alpha=alpha,
        continuous=continuous,
        rie=rie_obs,
        rie_max=rie_max_exact,
        rie_min=rie_min_exact,
        random_baseline=(expected - worst) / span if span > 0 else float("nan"),
    )


# ---------------------------------------------------------------------------
# Confidence intervals
# ---------------------------------------------------------------------------


@dataclass
class BootstrapResult:
    point: float
    low: float
    high: float
    n_resamples: int
    level: float

    def __str__(self) -> str:
        return f"{self.point:.3f} [{self.low:.3f}, {self.high:.3f}]"


def bootstrap_ci(
    metric: Callable[[Sequence[float], Sequence[int]], float],
    scores: Sequence[float],
    labels: Sequence[int],
    *,
    n_resamples: int = 2000,
    level: float = 0.95,
    seed: int = 0,
) -> BootstrapResult:
    """Stratified percentile bootstrap confidence interval.

    Actives and decoys are resampled separately with replacement, which keeps
    the actives-to-decoys ratio fixed across resamples. Pooling them instead
    lets the ratio drift, and every metric here depends on that ratio, so a
    pooled bootstrap widens the interval with variance that has nothing to do
    with ranking quality.

    These intervals are usually sobering. Thirty actives is not many, and an
    EF1% of 15 with an interval spanning 4 to 30 is an honest description of
    what a 30-active benchmark can tell you.
    """
    import random

    n = len(scores)
    if len(labels) != n:
        raise ValueError("scores and labels differ in length")
    act_idx = [i for i in range(n) if labels[i]]
    dec_idx = [i for i in range(n) if not labels[i]]
    if not act_idx or not dec_idx:
        raise ValueError("need both actives and decoys to bootstrap")

    rng = random.Random(seed)
    point = metric(scores, labels)

    draws: list[float] = []
    for _ in range(n_resamples):
        idx = [rng.choice(act_idx) for _ in act_idx] + [
            rng.choice(dec_idx) for _ in dec_idx
        ]
        s = [scores[i] for i in idx]
        lab = [labels[i] for i in idx]
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", RuntimeWarning)
                draws.append(metric(s, lab))
        except (ValueError, ZeroDivisionError):
            continue

    if not draws:
        return BootstrapResult(point, float("nan"), float("nan"), 0, level)

    draws.sort()
    tail = (1.0 - level) / 2.0
    lo = draws[max(0, min(len(draws) - 1, int(math.floor(tail * len(draws)))))]
    hi = draws[
        max(0, min(len(draws) - 1, int(math.ceil((1 - tail) * len(draws))) - 1))
    ]
    return BootstrapResult(point, lo, hi, len(draws), level)


# ---------------------------------------------------------------------------
# One call for the whole panel
# ---------------------------------------------------------------------------


@dataclass
class MetricSet:
    """Every metric for one ranking, with intervals."""

    label: str
    n: int
    n_active: int
    auc: BootstrapResult
    bedroc: BootstrapResult
    bedroc_detail: Bedroc
    efs: dict[float, EnrichmentFactor] = field(default_factory=dict)
    ef_ci: dict[float, BootstrapResult] = field(default_factory=dict)
    #: Scaffold-weighted AUC, if weights were supplied.
    auc_weighted: Optional[float] = None
    warnings: list[str] = field(default_factory=list)

    def lines(self) -> list[str]:
        bd = self.bedroc_detail
        out = [
            f"{self.label}  (N={self.n}, actives={self.n_active}, "
            f"{100 * self.n_active / self.n:.1f}%)",
            f"  ROC-AUC            {self.auc}"
            f"   (random 0.500)",
            f"  BEDROC (a={bd.alpha:g})     {self.bedroc}"
            f"   (random {bd.random_baseline:.3f} at this ratio, "
            f"so {bd.fold_over_random:.1f}x)",
        ]
        if self.auc_weighted is not None:
            out.append(
                f"  ROC-AUC scaffold-weighted   {self.auc_weighted:.3f}"
            )
        for frac in sorted(self.efs):
            ef = self.efs[frac]
            ci = self.ef_ci.get(frac)
            shown = str(ci) if ci else f"{ef.ef:.3f}"
            out.append(
                f"  EF{100 * frac:g}%{'':<{max(0, 8 - len(f'{100 * frac:g}'))}}"
                f"      {shown}   "
                f"({ef.actives_in_top:.3g}/{ef.n_top} actives in top slice, "
                f"hit rate {100 * ef.hit_rate:.1f}% vs "
                f"{100 * ef.baseline_rate:.1f}% baseline, "
                f"ceiling {ef.ef_max:.0f})"
            )
        for w in self.warnings:
            out.append(f"  WARNING  {w}")
        return out


def metric_set(
    label: str,
    scores: Sequence[float],
    labels: Sequence[int],
    *,
    fractions: Sequence[float] = (0.01, 0.02, 0.05, 0.10),
    alpha: float = DEFAULT_ALPHA,
    weights: Optional[Sequence[float]] = None,
    n_resamples: int = 2000,
    seed: int = 0,
) -> MetricSet:
    """Compute the whole panel for one ranking."""
    n, n_active = _check(scores, labels)

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", RuntimeWarning)
        auc_point = roc_auc(scores, labels)
        notes = [str(w.message) for w in caught]

    auc = bootstrap_ci(
        lambda s, l: roc_auc(s, l, warn_inverted=False),
        scores,
        labels,
        n_resamples=n_resamples,
        seed=seed,
    )
    auc.point = auc_point

    bd = bedroc(scores, labels, alpha)
    bed = bootstrap_ci(
        lambda s, l: bedroc(s, l, alpha).value,
        scores,
        labels,
        n_resamples=n_resamples,
        seed=seed + 1,
    )

    if bd.normalisation_gap > 0.02:
        notes.append(
            f"BEDROC exact and continuous normalisations differ by "
            f"{bd.normalisation_gap:.3f} (exact {bd.value:.3f}, continuous "
            f"{bd.continuous:.3f}). N={n} is small enough that the published "
            "closed form is not a good approximation here; the exact value is "
            "the one reported."
        )

    efs: dict[float, EnrichmentFactor] = {}
    ef_ci: dict[float, BootstrapResult] = {}
    for frac in fractions:
        if math.ceil(frac * n) < 1:
            continue
        ef = enrichment_factor(scores, labels, frac)
        efs[frac] = ef
        ef_ci[frac] = bootstrap_ci(
            lambda s, l, f=frac: enrichment_factor(s, l, f).ef,
            scores,
            labels,
            n_resamples=n_resamples,
            seed=seed + 2,
        )
        if ef.tie_split:
            notes.append(
                f"EF{100 * frac:g}% cutoff fell inside a group of tied "
                "scores; the active count is the expectation under random "
                "tie-breaking."
            )
        if ef.n_top < 10:
            notes.append(
                f"EF{100 * frac:g}% is computed over a top slice of only "
                f"{ef.n_top} compound(s), so it moves by "
                f"{1 / (ef.n_top * ef.baseline_rate):.1f} units per active "
                "crossing the cutoff. Read BEDROC, or an EF at a larger "
                "fraction, in preference to this."
            )

    auc_w = (
        roc_auc(scores, labels, weights, warn_inverted=False)
        if weights is not None
        else None
    )

    return MetricSet(
        label=label,
        n=n,
        n_active=n_active,
        auc=auc,
        bedroc=bed,
        bedroc_detail=bd,
        efs=efs,
        ef_ci=ef_ci,
        auc_weighted=auc_w,
        warnings=notes,
    )
