# vinakit validation harness — retrospective enrichment

**This directory is not part of `vinakit`.** Nothing here is imported by the
package or reachable from the `vinakit` CLI. It exists to answer one question
about the shipped pipeline, and the answer belongs in the project README as a
claim with a number attached, not in a subcommand.

> When the pipeline ranks a library by Vina affinity, does that ranking carry
> information about binding?

## Why this is not a `vinakit` subcommand

A user screening a novel target has no confirmed actives to benchmark with —
if they did, they would largely not need the screen. Enrichment is something
the author runs once per target class to decide whether the toolkit's output
is worth trusting there. Shipping it as `vinakit enrich` would invite users to
benchmark against the handful of actives they already know and then screen for
more of the same, which measures recall of a known chemotype and reads like a
validation.

The second reason is scope. Enrichment needs an active set, a matched decoy
set, scaffold clustering, and a null-model control. That is a research tool
with its own failure modes, and folding it into the pipeline would mean every
`vinakit screen` user carries the maintenance cost of code they will never
run.

## Why redocking was not enough

`vinakit`'s own `check_redock` reported this on the EGFR example run:

```
[PASS] redock-sampling: best of 8 mode(s) is 1.44 A from the crystal pose (mode 2)
[FAIL] redock-scoring : mode 1 is 8.14 A from the crystal pose
```

Vina found the native pose and then ranked a wrong one first. Redocking tests
sampling and scoring on **one** ligand against **one** known answer; a screen
depends on the relative ordering of hundreds, and no redock measures that.
Enrichment measures exactly the thing that failed.

## Layout

| File | What it is |
|---|---|
| `enrichment_metrics.py` | ROC-AUC, EF, RIE, BEDROC, bootstrap CIs. No vinakit import, no RDKit. |
| `test_enrichment_metrics.py` | 23 analytic tests of the above. Run these first. |
| `enrichment.py` | The harness: select → prep → dock → analyse. |
| `data/` | DUD-E EGFR actives and decoys, with provenance in `data/SOURCE.md`. |
| `enrichment-run/` | Output of a run: selections, poses, report, ROC curve. |

## Running it on CI, which is where it belongs

The full benchmark is 1,530 compounds at exhaustiveness 16. Measured at ~48 s
per ligand on one core, that is **20.4 core-hours of docking** — about three
hours on a 10-core laptop, and a fanless MacBook Air will thermally throttle
long before it finishes.

Docking is embarrassingly parallel across ligands, so
`.github/workflows/enrichment.yml` shards it: `select` runs once, then N
runners each prepare and dock every Nth compound, then `analyse` merges the
shards. At 20 concurrent runners × 4 vCPU ≈ 80 cores, the full run finishes in
**15–25 minutes of wall clock** and nothing touches your machine.

Linux is also the easier platform here. No `gemmi`/`nanobind` build fight,
pip-installable RDKit and Meeko, an official Vina Linux binary, and MODELLER
is not needed at all because the receptor PDBQT already exists in
`example-run/`.

Trigger it from the Actions tab, or:

```bash
gh workflow run enrichment.yml -f n_actives=4 -f decoys_per_active=3 -f n_shards=2 -f exhaustiveness=8
```

```bash
gh workflow run enrichment.yml -f n_actives=30 -f decoys_per_active=50 -f n_shards=20 -f exhaustiveness=16
```

Run the first one first. It is a ~5 minute smoke test of the whole pipeline on
12 compounds; a typo in the workflow surfaces there rather than after twenty
runners have each spent twenty minutes. Then run the second for the real
benchmark.

The report lands in the run summary, and in the `enrichment-report` artifact
alongside the metrics JSON, the full ranking CSV and the ROC curve.

### Running a stage locally

Each stage is independently resumable, so any of them can be run by hand. Only
`dock` is expensive.

```bash
cd validation && ../.venv/bin/python test_enrichment_metrics.py
```

```bash
../.venv/bin/python enrichment.py --outdir enrichment-run select --actives data/egfr_actives.ism --decoys data/egfr_decoys.ism --n-actives 30 --decoys-per-active 50
```

```bash
../.venv/bin/python enrichment.py --outdir enrichment-run analyse
```

`analyse` works on downloaded CI artifacts: unzip the shard artifacts into
`enrichment-run/` and it merges whatever `docking_results.shard*.json` it
finds.

### Two things the sharding gets right

`select` is deliberately **not** sharded. It clusters the whole active set and
property-matches decoys against the chosen subset, so it has to see
everything; sharding it would produce a different, uncontrolled benchmark on
every runner.

`analyse` **refuses** to merge shards whose recorded exhaustiveness, num_modes,
seed, box or receptor differ. Scores from different protocols cannot be ranked
against each other, and a partially re-run matrix is the obvious way to end up
with a blended ranking that looks fine. It fails loudly instead.

The `dock` stage takes the box **verbatim** from the production run's
`vina.conf`. That is deliberate: a benchmark run with a box tuned for the
benchmark measures the box, not the pipeline.

## The four metrics, and which one to read

**ROC-AUC** — probability a random active outranks a random decoy. 0.5 is
random. Reported for comparability with published benchmarks, and it is the
wrong headline: it weights the whole ranking equally, and whether an active
came 3,000th or 4,000th out of 5,000 has no bearing on a campaign that was
only ever going to buy the top 50.

**EF1%** — hit rate in the top 1% over the hit rate in the whole set. Maps
directly onto a decision, and brittle enough that it is useless without a
confidence interval; one active crossing the cutoff moves it several units.
The harness always prints the interval and the attainable ceiling, because an
EF1% of 12 means something different where the ceiling is 50 than where it is
13.

**RIE** — exponentially weighted enrichment, no hard cutoff, so it does not
jump when one compound crosses a line. Random is exactly 1.0. Its scale
depends on the actives fraction, so RIE values do not compare across
benchmarks.

**BEDROC** — RIE rescaled to [0, 1]. **Read this one first.**

### The BEDROC trap

**A random ranking does not score 0.5.** This is the most misread number in
the enrichment literature, and getting it wrong inverts conclusions. BEDROC is
bounded in [0, 1], so the midpoint looks like the random baseline, but the
exponential weighting is not symmetric. At α = 20, verified against Monte
Carlo over random shuffles:

| Actives as fraction of set | BEDROC of a random ranking |
|---|---|
| 50% | 0.500 |
| 10% | 0.116 |
| 5% | 0.079 |
| 2% | 0.061 |
| 1% | 0.055 |

A benchmark at the conventional 50-decoys-per-active ratio sits in the 2% row.
A BEDROC of 0.30 there is roughly **five times** the random baseline, not
"worse than random". Every report this harness writes prints the baseline next
to the value.

## The control that matters most

`analyse` does not only score the Vina ranking. It scores the same compounds
ranked by **heavy-atom count, molecular weight and cLogP alone** — rankings
that used no receptor, no structure and no docking at all.

Vina's score grows with buried contact surface, so bigger and greasier
molecules score better almost regardless of fit. If a size-only null reaches
the same enrichment as the docking, the docking contributed nothing and the
apparent result is a property artefact of the decoy set. This is the easiest
way for an enrichment number to be wrong in the flattering direction, and it
costs no extra docking to check.

The same mechanism is already visible in the example run's `results.csv`,
where **aspirin has the best size-independent ligand efficiency while being
the weakest binder of the four**. `analyse` therefore also scores the LE and
sLE rankings, to show whether efficiency metrics rank better or worse than raw
affinity on a real set.

## Decoy and active set hygiene

**Analogue bias.** Twenty actives from one patent series are one active
measured twenty times. Actives are grouped into analogue series by Butina
clustering on ECFP4 (Tanimoto 0.5) and selected round-robin across clusters,
largest first, so a 41-member series contributes one compound before it
contributes a second. Each selected active also carries weight
1/(selected members of its cluster), and a scaffold-weighted AUC is reported
alongside the unweighted one.

**Decoy matching.** DUD-E matched its decoys against all 542 EGFR actives at
once; a 30-active subset is matched to nothing in particular, so the harness
redoes the matching against the chosen subset — MW, cLogP, HBD, HBA,
rotatable bonds within tolerance and net formal charge exactly. Tolerances
relax by 1.5× steps only if a quota cannot be filled, and the relaxation is
recorded.

**Decoys that may be binders.** A decoy must have ECFP4 Tanimoto below 0.25 to
**every** selected active, not just the one it was matched to. A decoy that is
dissimilar to its own active but a near-neighbour of another is a likely
binder sitting in the inactive class, which depresses measured enrichment for
a reason unrelated to the scoring function.

**Residual separability.** A two-sample KS test per property reports whether
actives and decoys remain distinguishable without reference to the receptor.
This is reported, not enforced — matching charge exactly constrains everything
else, so perfect matching is unattainable. The useful output is a number for
how much slack is left, paired with the null models that say how much of it
Vina exploited.

## Bugs this harness found

| What | Consequence |
|---|---|
| `Chem.MurckoDecompose` raises `RuntimeError: bad any cast` on RDKit 2026.09.2 — 200/200 of a decoy sample and every active | A bare `except Exception` set every scaffold to `""`, so each compound became its own cluster. The selector printed "542 clusters, largest 1 compound" and the analogue-bias control was **inert while looking like it had worked**. Replaced with Butina on ECFP4, plus a guard that refuses to run if clustering degenerates to all-singletons or one cluster. |
| "BEDROC 0.5 is random" | False except at a 1:1 ratio. At the benchmark's 1:50 ratio the baseline is 0.061, so reading against 0.5 would have reported a genuinely good result as a failure. Now computed and printed per run. |
| "The BEDROC closed form is a large-N approximation" | Also false, and it was in my own docstring. The geometric sums cancel; the published closed form is algebraically identical to the exact discrete bounds and agrees to machine precision even at N=20. The test now asserts exact agreement, which is the stronger check. |
| `example-run/vina.conf` pointed at `receptor = run-final/receptor/receptor.pdbqt` | Stale from a directory rename. The shipped example config could not be run by anyone, including this harness. Fixed. |
| A receptor path in a `vina.conf` was being resolved against the current working directory | It is written relative to wherever the production run was launched. Running the harness from `validation/`, or on a CI runner, silently looked for the receptor in the wrong place. Now resolved against the config file's own directory, with the project root as a fallback. |
| **The size-only null model cannot detect the scoring function's size bias on a size-matched set.** It asks "does heavy-atom count separate actives from decoys?" — no, by construction, since DUD-E matched them. It returned AUC 0.515 and I read that as "no size artefact" | The question that mattered was whether Vina's *ranking* behaves like a size ranking. It does, at r = −0.42, which is what killed early enrichment. The harness now measures the bias directly (`size_diagnostic`) instead of inferring its absence from a null that cannot see it. |
| **DUD-E's EGFR decoy file reuses 28 identifiers for different structures** (35,050 lines, 35,021 unique ids, zero repeated SMILES) | Every stage downstream is keyed by compound name, so a repeated id silently replaced one molecule with another; which survived depended on dict ordering. Cost one compound in the first full run (N=1529, not 1530). `read_ism` now deduplicates on identifier and reports what it dropped. |
| **Meeko 0.8.0 does not declare its own import dependencies.** `import meeko` pulls in `gemmi`, `pandas` and `scipy` at module load, but pip reports only `Pillow`, `numpy` and `rdkit` as its requirements | A clean `pip install meeko` installs a package that raises `ModuleNotFoundError` on first use. Invisible locally, where ProLIF had already pulled all three in; it surfaced on the first CI run. The workflow now installs them explicitly and asserts `import meeko` before docking anything. |
| `vinakit.deps` reported "meeko is not importable (ModuleNotFoundError)" when the missing module was a *dependency* of meeko | The message sent you to reinstall the one package that was installed correctly. It now names the module that was actually missing and says plainly that it is a dependency rather than the probed package. |
| `vinakit.ligprep.prepare_library` is single-threaded | Fine in production, where preparation is dwarfed by docking. Not fine here: the rigid EGFR actives prepared at ~1 s each but the flexible ZINC decoys took ~7 s, so 1,500 decoys serially is ~3 hours. The harness chunks across processes **outside** vinakit, so the code path being benchmarked is still exactly what ships. |

## The result

Run 2026-11-16: 30 actives across 30 analogue series, 1,499 property-matched
decoys, exhaustiveness 16, the 1M17 receptor and 27 Å box taken verbatim from
`example-run/`. 1530/1530 ligands docked, 33.6 core-hours across 20 CI shards.

```
ROC-AUC  0.610 [0.508, 0.706]   clears random
BEDROC   0.073 [0.024, 0.135]   does NOT clear its 0.060 baseline
EF1%     0.0   EF2%  0.0        EF5%  1.3
```

**Real signal, spread uselessly.** The AUC interval clears 0.5, so the scoring
function is not blind to binding — the median active sits at rank 418 of 1529
against a random expectation of 764. But early enrichment does not clear its
baseline, and a screen only ever buys from the top of the list. A modest AUC
with no early enrichment is the usual way a docking benchmark looks acceptable
in print and fails in use, because AUC is the number normally quoted.

**The mechanism.** Vina's score tracks molecular size: affinity against
heavy-atom count gives Pearson r = −0.42 (p = 1.3e-66) over 1,529 compounds,
and the top 1% of the ranking averages 36.2 heavy atoms against 30.8 for the
library. Since the decoys are size-matched, the library holds ~50× more large
decoys than large actives, so the size-dominated top slice sits near the base
rate — 2.2% of the largest quartile is active against a 2.0% base rate — no
matter how well the function scores binding.

**What it is not.** Not an artefact of the receptor repair: the six truncated
side chains (A:730, 961–963, 978, 994) are none of them pocket-lining, and
site residues 694–773, 820, 830–831 are intact. Not a decoy-matching failure:
all three structure-free nulls sit at chance (AUC 0.496–0.523). Not a harness
bug: labels verified 30/1499, score direction verified (actives mean −8.377 vs
decoys −8.091), rank distribution verified shifted.

**Untested.** The 27 Å box was grown to fit the library, and a large search
volume gives large molecules more room to accumulate the contacts that drive
r = −0.42. Whether a tight ligand-derived box restores early enrichment is the
obvious next experiment and has not been run. Until it is, this result
constrains *this protocol on this target*, not Vina in general.

## What this does and does not establish

It establishes that this protocol's affinity ordering should not be used to
prioritise compounds on this target. The poses may still be worth inspecting:
redocking recovered the native pose to 1.44 Å, it simply did not rank it
first.

It does not establish: a result for any other target or pocket; a prospective
result, since every active here was known in advance and sits in the
provenance of the scoring function's era; anything about absolute affinity,
since enrichment measures order and the kcal/mol values remain uncalibrated;
or independence from the decoy set, since presumed-inactive is not
confirmed-inactive and some decoys may bind.

**On reading EF at this scale:** with 30 actives in 1,529 compounds a random
ranking leaves the top 1% empty of actives 73% of the time. An EF1% of 0 is
the *modal* random outcome, not evidence of failure. BEDROC uses every
active's position and is the measure to read. The report prints this null
distribution beside the EF values for exactly this reason — an earlier draft
of this file quoted EF1% = 0 as the headline, which over-read it.
