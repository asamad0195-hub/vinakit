# Benchmark data provenance

Both files were downloaded from DUD-E (A Database of Useful Decoys: Enhanced),
target `egfr`, on 2026-11-16:

    https://dude.docking.org/targets/egfr/actives_final.ism   -> egfr_actives.ism
    https://dude.docking.org/targets/egfr/decoys_final.ism    -> egfr_decoys.ism

    egfr_actives.ism    542 actives, with ZINC and ChEMBL identifiers
    egfr_decoys.ism  35,050 property-matched presumed-inactives, ZINC identifiers

Format is `SMILES <whitespace> id [id...]`; the harness takes the LAST field as
the compound name, which is the ChEMBL id for the actives.

## What these are, and their known limitations

DUD-E decoys are ZINC compounds property-matched to the actives on molecular
weight, cLogP, rotatable bonds, hydrogen-bond donors and acceptors, and net
charge, while being topologically dissimilar. They are PRESUMED inactive, not
confirmed inactive: no assay was run. Some fraction genuinely bind, which
depresses measured enrichment for a reason unrelated to the scoring function.

Two documented biases matter when reading any number computed from this set:

1. Analogue bias in the actives. The EGFR active set is dominated by
   4-anilinoquinazolines. Taking the first N actives measures recognition of
   one chemotype. The harness selects across Murcko scaffold clusters and
   reports both weighted and unweighted metrics for this reason.

2. Artificial enrichment / decoy bias. DUD-E's matching is tight enough that
   machine-learning models trained on it learn the decoy set rather than the
   target, and report numbers that do not transfer to real libraries. This
   affects trained models far more than a fixed physics-based function like
   Vina, but the harness still runs structure-free null-model rankings as a
   control.

DUD-E's own matching was done against all 542 actives at once. A 30-active
subset is not matched to anything in particular, so `enrichment.py select`
redoes the property matching against the chosen subset.
