"""
Tunable scientific parameters, in one place.

Every number here is a *scientific* choice rather than an implementation
detail, so they are collected in a single module: if a reviewer or advisor
disagrees with a default, it is a one-file change and the rest of the
toolkit follows.

Each entry carries a short rationale. Where a value is genuinely contested
in the literature, the comment says so rather than pretending there is a
consensus.
"""

from __future__ import annotations

# ---------------------------------------------------------------------------
# Protonation
# ---------------------------------------------------------------------------

#: Default pH used for both receptor and ligand protonation.
DEFAULT_PH = 7.4

#: Width of the pH window Dimorphite-DL explores around the target pH.
#: Dimorphite's own default is 1.0, which enumerates a lot of marginal
#: microspecies. 0.5 keeps the library from exploding while still catching
#: groups that genuinely titrate near physiological pH.
PH_WINDOW = 0.5


# ---------------------------------------------------------------------------
# Grid box
# ---------------------------------------------------------------------------

#: Padding added to each side of the bounding box of the chosen site atoms.
#: 5 A is roughly one ligand-functional-group reach beyond the reference
#: atoms, which lets a docked pose extend past the co-crystal ligand without
#: making the search volume so large that exhaustiveness has to rise.
BOX_PADDING = 5.0

#: Minimum box edge. Below ~16 A a drug-sized ligand cannot rotate freely
#: and poses get clipped at the box face. 20 A is too high a floor for tight
#: pockets and fragment screens -- a 20 A cube is already 8000 A^3, which
#: admits surface crevice decoy minima -- so the floor is 16 A and the real
#: constraint is the per-axis requirement that the largest library ligand
#: fit with margin (see box_min_for_library).
BOX_MIN = 16.0

#: Maximum box edge. Retained as a per-axis guard, but the binding
#: constraint is BOX_VOLUME_MAX below: clamping each axis at 30 A still
#: permits a 27000 A^3 box, and an anisotropic box can exceed the volume
#: budget while every individual axis looks acceptable.
BOX_MAX = 30.0

#: Hard cap on search volume. Vina's search degrades with volume at fixed
#: exhaustiveness: exhaustiveness sets the number of independent Monte Carlo
#: runs, so sampling *density* falls as the box grows. Nothing errors -- the
#: scores simply stop being reproducible and stop being comparable between
#: ligands. 27000 A^3 is a 30 A cube.
BOX_VOLUME_MAX = 27000.0

#: Preferred ceiling for a virtual screen, where cross-ligand comparability
#: matters more than catching an unexpected subsite.
BOX_VOLUME_PREFERRED = 12000.0

#: Clearance (A) required between the native ligand and every box face.
#: Vina silently discards poses that would protrude, so an undersized box
#: truncates pose space and returns a confident, wrong answer with no error.
BOX_LIGAND_MARGIN = 3.0

#: A pose with any atom this close to a box face was probably clipped.
#: This -- not "are all atoms inside the box" -- is the meaningful check,
#: because Vina enforces containment by construction.
BOX_FACE_CONTACT = 1.5

#: Vina's grid spacing. 0.375 A is the AutoDock convention; changing it
#: changes the meaning of the scoring function's precomputed maps.
GRID_SPACING = 0.375

#: Box volume above which we warn that exhaustiveness should be raised.
#: 27000 A^3 is a 30 A cube.
BOX_VOLUME_WARN = 27000.0


# ---------------------------------------------------------------------------
# Docking search
# ---------------------------------------------------------------------------

#: Vina's own default exhaustiveness is 8. That is tuned for redocking a
#: ligand into a tight, well-defined box, not for virtual screening over a
#: 30 A box, so the toolkit uses a higher default and scales with box volume.
EXHAUSTIVENESS_SCREEN = 16
EXHAUSTIVENESS_CAREFUL = 32

#: Number of binding modes Vina reports.
NUM_MODES = 9

#: Maximum energy difference (kcal/mol) between the best and worst reported
#: mode. Vina's default is 3.0.
ENERGY_RANGE = 3.0

#: Default RNG seed. Fixed rather than random so that a run is reproducible
#: by default; use --seed 0 to request a random seed explicitly.
DEFAULT_SEED = 42


# ---------------------------------------------------------------------------
# Validation thresholds
# ---------------------------------------------------------------------------

#: Symmetry-corrected heavy-atom RMSD (A) below which a redocked co-crystal
#: ligand counts as recovered. 2.0 A is the long-standing community
#: convention; 1.0 A is "tight". Both are reported.
REDOCK_RMSD_PASS = 2.0
REDOCK_RMSD_TIGHT = 1.0

#: Number of independent seeds used for the convergence replicate check.
N_SEED_REPLICATES = 5

#: Standard deviation (kcal/mol) of the best score across seeds above which
#: the search is flagged as under-converged.
SEED_SPREAD_WARN = 0.5

#: Fraction of a docked pose's atoms that must lie inside the grid box.
#: Anything less and the pose was clipped, which invalidates its score.
POSE_IN_BOX_FRACTION = 1.0

#: Backbone RMSD (A) above which a MODELLER-rebuilt model is considered to
#: have moved away from its own template, rather than merely filled gaps.
MODEL_BACKBONE_RMSD_WARN = 1.0

#: Longest missing-residue run that is worth rebuilding as a loop.
#:
#: Loop-prediction accuracy from a single template is roughly sub-angstrom
#: to 4 residues, ~1-2 A at 8, unreliable at 10-12 and useless beyond. The
#: cap is therefore 8 rather than 12, with a tiered policy in
#: modeller_bridge: <= MAX_MODELLED_LOOP_AUTO rebuilt silently, up to
#: MAX_MODELLED_LOOP with a warning and a distance requirement, beyond that
#: refused.
MAX_MODELLED_LOOP_AUTO = 4
MAX_MODELLED_LOOP = 8

#: Terminal tails are never rebuilt, regardless of length.
#:
#: A terminal gap has a closure restraint at one end only, so the free end's
#: conformation is arbitrary. It either flops into solvent -- harmless, but
#: adding fake atoms, fake volume and a fake charge -- or drapes across the
#: pocket, where it blocks the site or generates contacts that then appear
#: in the interaction-frequency matrix as though they were real. Rebuilding
#: terminal tails essentially never helps docking, so the default is 0:
#: trim every unobserved terminal residue. The legitimate concern at a
#: truncation point is charge, handled by capping (see CAP_TERMINI_RADIUS).
MAX_MODELLED_TERMINUS = 0

#: Any unmodelled break or truncation within this distance (A) of the box
#: creates a charged terminus that does not exist in the real protein. Those
#: are capped, or at minimum neutralised and reported.
CAP_TERMINI_RADIUS = 10.0

#: Gaps further than this (A) from the grid box cannot affect the score, so
#: rebuilding them only costs time and destroys coordinate identity with the
#: deposited structure needed for the redocking control.
MODEL_ONLY_WITHIN = 15.0

#: Heavy-atom RMSD (A) over *observed* residues that a repaired model must
#: not exceed. This is near-zero on purpose: the point of gap repair is to
#: add missing atoms, not to re-refine the crystal structure. A global
#: backbone threshold of 1.0 A is far too loose to catch a bad loop -- a
#: 10-residue loop misplaced by 6 A in a 300-residue protein still gives a
#: global RMSD near 1.1 A.
MODEL_OBSERVED_RMSD_MAX = 0.1


# ---------------------------------------------------------------------------
# HETATM handling
# ---------------------------------------------------------------------------

#: Metal ions that are frequently *catalytic* rather than adventitious.
#:
#: These are deliberately NOT on the buffer list. Stripping the catalytic
#: zinc from a metalloprotease, the magnesium from a kinase or polymerase,
#: or the iron from a heme enzyme leaves a hole in the receptor that then
#: produces clean-looking, entirely wrong affinities -- a silent failure of
#: exactly the kind this toolkit is built to avoid. When one of these sits
#: within ``METAL_SITE_RADIUS`` of the chosen box it is retained by default
#: and the decision is reported.
#:
#: Note the matching caveat, which the receptor report states explicitly:
#: Vina's scoring function has no metal-coordination term, so any site with
#: a catalytic metal gives unreliable geometry regardless.
CATALYTIC_METALS = frozenset(
    {
        "ZN", "MG", "MN", "FE", "FE2", "FES", "SF4", "F3S", "CU", "CU1",
        "NI", "CO", "MO", "MOO", "W", "WO4", "V", "VO4", "CD", "CA",
    }
)

#: Distance (A) from the grid box within which a catalytic metal is kept.
METAL_SITE_RADIUS = 8.0

#: Ions that are essentially always from the crystallisation buffer.
#: Monovalent salts and common counter-ions only -- divalent transition
#: metals belong in CATALYTIC_METALS above.
BUFFER_IONS = frozenset(
    {
        "NA", "K", "CL", "BR", "IOD", "CS", "RB", "SR", "BA", "LI", "AL",
        "NH4", "SO4", "PO4", "NO3", "CO3", "AZI", "SCN", "TCN", "HG",
    }
)

#: Residue names that are almost always crystallisation additives rather than
#: biologically meaningful ligands. Used to decide what counts as a
#: "co-crystal ligand" for box placement. Configurable from the CLI/config.
#:
#: MSE is deliberately absent: it is a genuine chain member (see
#: pdbio.HETATM_CHAIN_RESIDUES) and is converted to MET before PDBQT
#: conversion, because AutoDock has no selenium atom type.
BUFFER_HET = frozenset(
    {
        # waters and cryo/precipitant
        "HOH", "DOD", "WAT", "GOL", "EDO", "PEG", "PG4", "PGE", "1PE", "2PE",
        "P6G", "MPD", "DIO", "DOX", "TRS", "EPE", "MES", "BTB", "BIS", "CAC",
        "IMD", "IMZ", "FMT", "ACT", "ACY", "ACE", "DMS", "DMF", "URE", "GBL",
        # buffer salts and counter-ions (catalytic metals excluded on purpose)
        "FLC", "CIT", "TLA", "MLA", "MLI", "SIN", "OXL", "AKG",
        # sugars / glycosylation
        "NAG", "NDG", "BMA", "MAN", "BGC", "GLC", "GAL", "FUC", "XYS", "SIA",
        # detergents and lipids
        "LDA", "LMT", "DDQ", "C8E", "OCT", "HEX", "D10", "D12", "MYR", "PLM",
        "STE", "OLA", "OLB", "OLC", "PEE", "PC1", "LPP", "HTG", "BOG", "BNG",
        # unknown / unidentified density
        "UNX", "UNL", "UNK",
    }
    | BUFFER_IONS
)

#: HETATM residues that are genuine cofactors: never silently treated as
#: buffer, but still only *kept* in the receptor if the user asks via
#: --keep-het. Being on this list makes them eligible to define the box.
KNOWN_COFACTORS = frozenset(
    {
        "HEM", "HEC", "HEB", "SRM", "NAD", "NAI", "NAP", "NDP", "FAD", "FMN",
        "FMNH", "SAM", "SAH", "ATP", "ADP", "AMP", "GTP", "GDP", "GMP", "ANP",
        "AGS", "ACP", "TTP", "UTP", "CTP", "COA", "ACO", "TPP", "PLP", "BTN",
        "MTE", "MGD", "F43", "B12", "COB", "H4B", "THF", "FOL", "UQ1", "PQN",
        "CLA", "CHL", "BCL", "PHO", "SF4", "FES", "F3S", "NFS", "MOO", "WO4",
        "PYR", "GSH", "GDS", "LIP", "TDP", "UDP", "UPG",
    }
)

#: Minimum heavy-atom count for an unrecognised HETATM to be considered a
#: plausible drug-like co-crystal ligand rather than a fragment or additive.
MIN_LIGAND_HEAVY_ATOMS = 6


# ---------------------------------------------------------------------------
# Ligand preparation
# ---------------------------------------------------------------------------

#: ETKDGv3 conformer generation. Vina re-samples torsions internally, so the
#: input conformer only needs to be a physically sane starting point with
#: correct stereochemistry and ring geometry -- not a global minimum.
#: Generating a handful and keeping the best-scoring one guards against a
#: single bad embedding.
N_EMBED_ATTEMPTS = 10

#: Maximum MMFF94 minimisation iterations. The point of minimising is to
#: remove embedding strain (bad bond lengths/angles), not to find a minimum
#: conformer, so this is deliberately modest.
MMFF_MAX_ITERS = 500

#: Cap on protomers kept per input molecule after Dimorphite-DL enumeration.
#: Without a cap, a polyprotic molecule can generate dozens of states and
#: silently dominate a screening library.
MAX_PROTOMERS_PER_LIGAND = 4

#: Maximum rotatable bonds before Vina's search becomes unreliable at the
#: default exhaustiveness.
ROTATABLE_BOND_WARN = 10


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------

#: How many top-ranked ligands get full interaction analysis by default.
DEFAULT_TOP_N = 10

#: Heavy-atom count below which ligand efficiency is not reported. LE is
#: unstable for very small fragments and routinely produces flattering
#: numbers for molecules too small to be real hits.
LE_MIN_HEAVY_ATOMS = 6

#: Exponent for size-independent ligand efficiency,
#: SILE = -score / HAC**SILE_EXPONENT. Flatter across heavy-atom count than
#: plain LE, which is strongly HAC-dependent at the low end, so SILE is the
#: better choice for a library mixing fragments and leads.
SILE_EXPONENT = 0.3

#: kcal/mol per log unit at 298 K (2.303 * R * T). Used to convert a
#: score in kcal/mol to a pseudo-pKd for the lipophilicity-corrected
#: metric.
KCAL_PER_LOG_UNIT = 1.37

#: Ligands whose score lies within this margin (kcal/mol) of the best are
#: not distinguishable by Vina. The report states how many compounds fall
#: in this band, because ranking 10^5 compounds with a function whose error
#: against experiment is several kcal/mol is a multiple-comparison problem
#: that a bare ranked list hides.
SCORE_INDISTINGUISHABLE = 1.0

#: Protein heavy atoms within 4.5 A per ligand heavy atom. Below this, the
#: "pocket" is not enclosed -- a surface patch, or a site completed by a
#: crystallographic symmetry mate that the asymmetric unit does not
#: contain.
MIN_CONTACT_DENSITY = 1.0

#: Parent residue for modified residues that must be normalised before
#: PDBQT conversion.
#:
#: AutoDock has no atom type for selenium, so MSE (selenomethionine) is
#: converted to MET: the SE->SD coordinate error is ~0.1-0.2 A and
#: irrelevant to docking, whereas leaving Se in place makes Meeko reject
#: the residue or mistype it.
#:
#: The phosphorylated and otherwise charged entries are flagged rather than
#: converted silently: reverting SEP to SER removes a formal charge of -2
#: from the pocket, which changes the chemistry being modelled.
MODIFIED_RESIDUE_PARENT: dict[str, str] = {
    "MSE": "MET",   # selenomethionine -> methionine (safe)
    "CSO": "CYS", "CSD": "CYS", "CME": "CYS", "OCS": "CYS", "CSS": "CYS",
    "HYP": "PRO",
    "PCA": "GLN",
    "MLY": "LYS", "M3L": "LYS", "ALY": "LYS", "KCX": "LYS",
    "CGU": "GLU",
}

#: Modified residues whose normalisation discards a formal charge or a
#: covalent modification central to the biology. Converting these is a hard
#: warning, never silent.
CHARGE_BEARING_MODIFICATIONS = frozenset({"SEP", "TPO", "PTR"})
