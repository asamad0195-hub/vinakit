# vinakit

A desktop app and command-line toolkit for AutoDock Vina virtual screening:
receptor preparation, binding-site detection, ligand preparation, docking,
pose inspection in 3D and 2D, and compound profiling — with a
cross-validation layer whose job is to catch the ways a docking run goes
wrong *without* crashing.

```
receptor prep  →  grid box  →  ligand prep  →  dock  →  analyse
```

Everything is open source and runs on macOS, Windows and Linux.

---

## The app

```bash
vinakit app
```

A native window over the same pipeline. It does not reimplement any of the
science: it starts the CLI as a subprocess and reads what the run writes to
disk, so the run directory stays the record and anything the app shows can
be reproduced from a terminal.

The window is organised as one page per task — set up, run, results,
analysis, export — rather than showing all of them at once. Each page gets
the whole window, and the theme is light by default with a dark mode on the
toggle in the header.

- **Set up a run.** Fetch a PDB entry and *look at it first*: title,
  resolution, method, chains, waters and every bound ligand, with
  crystallisation additives flagged as such, so the binding site is chosen
  from what the entry contains rather than from memory. Or upload your own
  structure. Then a library typed in or loaded from `.smi`/`.sdf`, and the
  few settings that change the result.
- **Watch it work.** Every automatic choice the pipeline makes is lifted
  out of the log as it happens, alongside the validation checks and live
  docking progress. A run can be stopped mid-dock.
- **Inspect the pocket in 3D.** Receptor, any combination of binding modes,
  the co-crystal ligand for comparison, and the search box — drawn because
  a pose touching a box face may be a truncation rather than a preference,
  and that is invisible without it.
- **Compare with the crystal pose.** Sampling and scoring are reported
  apart: whether the search can reach the experimental pose at all, and
  whether the scoring function ranks it first. A screen depends on the
  second.
- **Read the contacts in 2D.** A schematic interaction diagram per pose,
  exportable as SVG, carrying a caption that says what the layout does and
  does not mean.
- **Sort and filter the screen.** The ranked table flags how many compounds
  Vina cannot separate, instead of implying an order it cannot support.
- **Profile the compounds.** Descriptors, published drug-likeness rules and
  structural alerts, each labelled as what it is.
- **Draw publication figures.** Nine figures from the run's own tables —
  score distribution, top-ranked bars, score against heavy-atom count with
  its Pearson *r*, ligand efficiency, binding-mode spread, property panels,
  interaction heatmap, contacted residues and interaction composition.
  Choose any combination and a format: SVG, PDF or EPS as vector, PNG or
  TIFF at 150/300/600 dpi. Each figure carries its caveat printed on the
  figure itself, so the caution travels with the file into the manuscript.
- **Export to SYBYL mol2.** Poses, prepared ligands or the receptor, with
  the bond-order route reported per file (see below).

Install: `./install.sh` on macOS and Linux, or
`powershell -ExecutionPolicy Bypass -File install.ps1` on Windows. It
installs Miniforge if you have no conda, builds the environment, picks the
right AutoDock Vina for the machine, adds the app to the application list
and the desktop, and runs the environment check. After that, `vinakit
update` fast-forwards the installation, and the app offers the same thing
under Environment. Every route, including doing it by hand, is in
[`docs/INSTALL.md`](docs/INSTALL.md).

### Where inputs come from

A receptor can be a local file, a **PDB ID** (`1M17`) or a **UniProt
accession** (`P00533`), which fetches that entry's AlphaFold prediction.
No flag distinguishes them: a PDB ID is four characters starting with a
digit and no accession has that shape, so the two namespaces cannot
collide. The AlphaFold version is resolved through the database's API
rather than built into a URL — `model_v4` and `model_v5` are both 404
today and only `v6` exists, so a hardcoded version is a link that works
until it silently does not.

A predicted model is handled as a prediction, not as a structure that
happens to be free:

- **It has no binding site.** No ligand, no waters, no SITE records, no
  header. Every automatic route to a pocket reads one of those, so the
  run names site residues or docks blind, and says so up front rather
  than failing after receptor preparation.
- **Its confidence is scored where the docking happens.** pLDDT lives in
  the B-factor column, and a chain mean hides the thing that matters: a
  well-folded domain averaged with a disordered tail looks fine. So the
  box's own residues are scored separately. Docking into AlphaFold EGFR
  reports `mean pLDDT 77.1 over 10 site residues; 3 below 70, worst
  A:858 at 51.2` — and that qualifies a score of −8.23 which otherwise
  looks better than the −7.39 from the crystal.

Compounds can come from **PubChem** by name, CID or InChIKey. The useful
part is turning a name into the right structure; the 3D conformers matter
less than they look, since every ligand is re-embedded before docking
anyway, so a 2D record is the same information minus a conformer that was
going to be replaced. Requests are paced under PubChem's published limits
and a busy signal is retried and then reported as a rate limit — not as a
missing compound, which would send you hunting for a typo in a name that
was correct.

```bash
vinakit fetch P00533 -o receptors/          # AlphaFold model
vinakit fetch aspirin ibuprofen -o lib.sdf  # PubChem compounds
vinakit screen P00533 --ligands lib.sdf --site-residue A:790 -o run
```

**Blind docking** (`--blind`, or "Whole protein" in the app) searches the
entire structure. It is offered because a predicted model often leaves no
alternative, not because it is a good idea: the box runs to six figures
of cubic ångströms, sampling density at fixed exhaustiveness falls with
volume, and discrimination goes with it. The run says so, recommends an
exhaustiveness, and asks you to treat the output as a shortlist of
regions to re-dock in a focused box rather than as affinities.

### Exporting scores with the residues they touch

The pipeline writes scores and contacts to separate files, because one is
per ligand and the other per residue and neither shape holds both well.
The table you want for a paper does hold both, so `vinakit export` joins
them:

```bash
vinakit export run/                  # contacts.csv, one row per residue
vinakit export run/ --layout wide    # one row per ligand, for a manuscript
vinakit export run/ --layout both
```

The long layout is one row per ligand-residue pair — rank, ligand,
affinity, pose, residue, chain, number, name, interaction types — which
is the shape to filter, pivot and plot. The wide layout is one row per
ligand with residues collapsed into grouped columns (hydrogen bonds,
hydrophobic, π-stacking, salt bridges, halogen), labelled `THR A:790`
rather than `A:790`, because a reader comparing against a paper reads
names.

Both carry a header comment naming the pose the contacts came from and
repeating the caveat, and `--no-comments` says in its own help that
removing them removes the caveat too. The comment lines are a real cost:
they break a naive `read_csv`. They are there because a number copied out
of a spreadsheet into a manuscript loses every caveat not physically
attached to it, and two apply here. Contacts are from the **top-scoring
pose only** — mode 2, often a few tenths of a kcal/mol behind, may sit
somewhere else entirely — and they are contacts of a **docked** pose, so
they describe what the scoring function favoured rather than what is
known to bind.

Exporting a run whose scores exist but whose interactions were never
computed exits 3, not 0. An empty contacts table with a successful exit
code reads as "this compound touches nothing", when the truth is that
nobody looked.

### Generating a methods paragraph

The run already knows every value a methods section needs. `vinakit
methods` writes the prose and the citation list from the run's own
record:

```bash
vinakit methods run/                            # to stdout
vinakit methods run/ -o methods.md --format markdown
```

Two rules make the output trustworthy enough to paste into a manuscript.

**Versions come from that run's log, never from the current
environment.** A run done with Vina 1.2.5 and described months later on
a machine that has moved to 1.2.7 still reports 1.2.5. Querying the live
environment would produce a methods section confidently wrong about the
software that produced the results — undetectable by a reader, and fatal
to anyone trying to reproduce the work.

**Nothing is inferred from defaults.** If a value was not recorded it is
listed under "not recorded by this run" for you to fill in, and the
command exits 4 so a script can notice. Defaults change between
versions; a labelled gap is honest and a plausible wrong number is not.

Only tools the run actually used are cited, so a run that never touched
AlphaFold does not cite AlphaFold and a run with protomer enumeration
disabled does not cite Dimorphite-DL. A padded citation list claims
methods that were not used. Database references that are superseded most
years are marked, and the output says plainly that every reference needs
checking before submission.

The generator describes what was done, not what it means. There is no
sentence calling a compound promising, and the caveat about Vina scores
not being binding free energies is an explicit block you can switch off
rather than something inserted silently — a methods section is your
claim, not the tool's.

Two cases it handles that are easy to get wrong: an AlphaFold receptor
is described as a prediction with its binding-site pLDDT, not as an
experimental structure, and the UniProt sequence check is **omitted**
for predicted models, because an AlphaFold model is built from the
UniProt sequence and "it matched" is a tautology rather than evidence.

### Docking known binders as controls

If you are docking against EGFR, the PDB holds four hundred other EGFR
structures and many have something bound. Those compounds are the best
controls available: molecules somebody crystallised in this protein, so
they are known to occupy it. Switched on, they are docked beside your
library.

```bash
vinakit known P00533                      # list them
vinakit known 1M17 --show-excluded        # and what was filtered, with reasons
vinakit screen 1M17 --ligands lib.smi --reference-ligands 5 -o run
```

Off by default — it needs the network, adds docking time, and changes
the box. In the app it is a checkbox under Advanced.

**Why the obvious approach fails.** Counting how often each component
appears and taking the top returns, for EGFR, in order: sulfate,
chloride, AMP-PNP, magnesium, N-acetylglucosamine, ethylene glycol,
glycerol and MES buffer. Eight of the nine most frequent ligands are
crystallisation additives; the first real inhibitor is below them.
Frequency measures what was in the drop, not what binds.

Structure alone does not fix it either. AMP-PNP has 31 heavy atoms,
three rings and ten carbons, so every drug-likeness filter passes it —
and it is a non-hydrolysable ATP analogue, a substrate mimic rather than
an inhibitor. Listing it as a "known inhibitor" for a kinase would be
wrong in a way no number reveals. So cofactors are excluded by an
explicit list, and every exclusion is counted and reported rather than
done silently.

On EGFR that leaves gefitinib and a series of quinazoline and
aminopyrimidine inhibitors. Docked beside erlotinib and aspirin they
score −8.38 to −7.93, against erlotinib at −7.18 and aspirin last at
−5.91.

**What these compounds are, and are not.** They are observed binders —
real evidence. They are *not* compounds of known potency: the PDB
carries no affinity data, so a millimolar fragment and a marketed drug
appear identically. They are called reference ligands throughout for
that reason.

Three caveats travel with every result, in the CLI, the app and the
sidecar JSON:

- Each was solved in **its own** structure with its own induced fit, so
  docking it here is **cross-docking**, which scores systematically worse
  than redocking. A reference ligand scoring below one of your compounds
  says more about this receptor's conformation than about your compound.
- Frequency reflects **study interest**, not binding.
- Turning this on **can change your own compounds' scores**. The box is
  sized to hold the largest molecule in the library, so a bulky control
  grows it — erlotinib moved from −7.387 to −7.184 in testing. Compare
  scores only within one run.

Controls are named `REF-<component>` in the results table, because a
control you cannot tell apart from a test compound is worse than no
control. The structure's own bound ligand is excluded: that is the
redock control and counting it twice would flatter the result.

### What the app does not change

It runs the pipeline **non-interactively**. The CLI asks when a choice would
change the science; in the app those choices are taken at their documented
defaults and surfaced as decisions you can read back. Site selection is the
exception and still refuses: with no bound ligand, no SITE record and no
site given, the run stops rather than quietly docking against the whole
protein.

---

## Why the validation layer exists

A docking pipeline rarely fails loudly. It returns a well-formatted table of
plausible numbers for a calculation that did not measure what you think it
did. Every check in this toolkit was added because of a specific failure of
that kind, and several were found by running it on real structures during
development:

| What went wrong | How it would have looked | Caught by |
|---|---|---|
| `MODELLER automodel` re-optimised the whole receptor, moving the observed backbone by **4.95 Å RMSD** (single atoms up to 20.7 Å) | A clean run "docked into 1M17" — except the binding site had moved | observed-region RMSD assertion; side chains are now truncated, not rebuilt |
| An **aligning** RMSD in the redocking gate | A validation check that *cannot fail*: a correctly-shaped pose in the wrong place scores ~0 Å | verified empirically; `CalcRMS` / bare `obrms` only |
| Open Babel appends added hydrogens as a trailing block, splitting every residue in two | Meeko rejects the receptor with a confusing error | atom-reordering pass |
| Box sized to the co-crystal ligand, not the library | Vina silently discards protruding poses, so big compounds get truncated pose space and a confident wrong score | `box-vs-library` check |
| `LE = ΔG / HAC` (wrong sign) | Negative "ligand efficiency"; sorting inverted against every published value | corrected to `−ΔG / HAC` |
| Catalytic Zn/Mg stripped as a "heteroatom" | Ligands occupy the hole where the metal was, with reasonable-looking scores | metals near the box retained by default |
| Dimorphite-DL API drift silently skipped protonation | A polyprotic diacid docked **neutral** at pH 7.4 | keyword probing + loud fallback |

The guiding rule: **when the tool cannot work something out, it asks; when it
cannot ask, it refuses rather than guessing.**

---

## Changing the interface

`frontend/` holds the React sources; they compile into
`vinakit/app/static/`, and that bundle is committed, because an installed
copy has to run without Node. Editing the sources therefore changes
nothing anybody runs until it is rebuilt:

```bash
vinakit build-app          # --check reports without building
```

Use that rather than `npm run build` directly: Node is often installed
inside the project's conda environment rather than on PATH, where a
plain `npm` reports `command not found` on a machine that has it.
`build-app` looks beside the running interpreter first.

Forgetting fails silently — the page looks normal and serves the old
code — so `vinakit doctor` reports it, the server says so at startup,
and `validation/test_webbuild.py` fails rather than warns.

## Installation

Full instructions, including the standalone bundle, are in
[`docs/INSTALL.md`](docs/INSTALL.md).

```bash
git clone https://github.com/asamad0195-hub/vinakit.git
cd vinakit
./install.sh                            # macOS and Linux
```

```powershell
powershell -ExecutionPolicy Bypass -File install.ps1    # Windows
```

The script finds a working conda or offers to install Miniforge, builds
the `vinakit` environment, installs the AutoDock Vina package that suits
the platform, installs vinakit, and finishes with `doctor`. It is safe to
re-run: an existing environment is updated, never rebuilt or pruned. Pass
`--help` for the options, which include a different environment name,
leaving Vina out, and skipping the launcher.

It finishes by adding a launcher -- `vinakit.app` in Applications on
macOS, a Start Menu and desktop shortcut on Windows, a `.desktop` entry on
Linux -- each pointing at the entry point by absolute path, so the app
starts without activating anything. `vinakit shortcut --remove` takes them
away again.

To update later, `vinakit update` shows what is new and `vinakit update
--apply` installs it; the app has the same under **Environment >
Updates**, including an option to install updates when it starts. It only
fast-forwards, and never over uncommitted changes.

Doing it by hand is four commands and three traps:

```bash
conda env create -f environment.yml     # or: mamba env create -f environment.yml
conda activate vinakit

which python pip                        # must be inside .../envs/vinakit/bin

conda install -c conda-forge vina       # macOS and Linux
python packaging/install_vina.py        # Windows instead of the line above

pip install -e ".[app,analysis]"
python -m vinakit doctor
```

Three details in that order are deliberate, and each one cost somebody an
afternoon. **Check `which python` before installing anything:** if
`conda activate` failed -- it does, on a fresh conda not yet wired into
your shell, with a single line that is easy to miss -- then every command
after it installs into whatever interpreter your `PATH` points at, and you
end up with a second silent copy rather than an error. **conda before
pip:** conda does not track pip-installed packages and a later solve can
overwrite them. **`python -m vinakit` rather than `vinakit`** for the first
check: the console script is a file on `PATH` and can be shadowed, while
`python -m` cannot report an environment other than the one you are in.
`doctor` opens by naming its interpreter and machine so you can see at a
glance which one answered.

conda-forge is recommended over pip because **OpenMM has no PyPI wheel**,
and without it PDBFixer is unreachable — the only protonation backend that
rebuilds missing heavy atoms and places hydrogens with any awareness of the
local environment. Open Babel's Python bindings are likewise a conda or
Homebrew package rather than a pip one.

Vina is installed separately because the conda-forge package covers macOS
and Linux but not Windows. Use `conda install -c conda-forge vina` where it
exists, and `packaging/install_vina.py` on Windows, which fetches the
official release binary.

**On Apple silicon, use conda.** The AutoDock Vina project publishes one
macOS build and it is x86_64, so it can only run under Rosetta 2 — which
Apple retires for general use with macOS 28. conda-forge builds Vina
natively for `osx-arm64`, shipping both the executable and the Python
bindings as real arm64 binaries. `install_vina.py` refuses to run there and
says so, rather than installing something that works until an OS update
breaks it; `--allow-rosetta` overrides it.

**On Windows ARM, use the x64 build of Python** and let everything run
under Windows' x64 emulation — the opposite advice, for the opposite
reason. There is no native option: RDKit ships `win_amd64` wheels only and
conda-forge's `win-arm64` channel has no RDKit, so an ARM64-native Python
cannot install the stack at all. And the emulated option has no deadline:
Microsoft's x64 emulation is current strategy, not a transition measure.
Docking is slower than native hardware would manage; the numbers are the
same. `vinakit doctor`'s first line tells you which combination you are
actually on, including the case `platform.machine()` gets wrong — an x64
Python on ARM64 hardware reports `AMD64` and looks like a plain desktop.

MODELLER, used only for rebuilding short missing loops, needs a free
academic licence key from <https://salilab.org/modeller/>. **It does not
need to live in the same environment as RDKit** — see the bridge below.

#### Telling MODELLER its licence key

MODELLER keeps its key in a `license = ...` line inside its own
installation, so the key is per-install and per-machine: a fresh conda
environment, or this repository cloned onto a second computer, arrives
with the placeholder `XXXX` and refuses to run until that file is
edited. `vinakit` can do the editing:

```bash
KEY_MODELLER=YOUR_KEY vinakit modeller-key --save --apply
```

`--save` records the key under your own config directory
(`~/.config/vinakit/modeller.key`, mode `600`; `%APPDATA%\vinakit\` on
Windows) so later environments can be set up with just:

```bash
vinakit modeller-key --apply
```

`--apply` writes the key into every MODELLER installation that is still
on the placeholder; add `--force` to overwrite one that already has a
key. With no options the command reports which installations are keyed
and never prints the key itself.

**The key is never stored in this repository.** A MODELLER academic
licence is issued to one person and may not be passed on, so committing
it would both publish a credential and breach the licence. Only the
mechanism above is in version control; the key travels in your
environment or in that config file.

An installed-but-unlicensed MODELLER imports fine and only fails when it
builds an `Environ()`, which is why `vinakit doctor` distinguishes the
two cases rather than reporting both as missing.

### Check what you have

```bash
vinakit doctor
```

This prints every backend, what it is used for, install instructions for
anything missing, and a capability summary — then tells you which
interpreter will run MODELLER.

---

## The multi-interpreter bridge

MODELLER ships a compiled extension built against a specific CPython
version, and its installer binds itself to whichever Python was current at
install time — often older than the one RDKit needs. Rather than forcing the
whole toolkit down to MODELLER's Python and giving up RDKit, `vinakit`
discovers whichever interpreter can actually construct a `modeller.Environ()`
and runs MODELLER work there as a subprocess:

```
Python interpreters discovered:
  3.15.0   .venv/bin/python          [current]
  3.9.6    /usr/bin/python3          [modeller 10.8]

  MODELLER will run under /usr/bin/python3 (Python 3.9.6) via subprocess
  bridge, because the current interpreter cannot import it.
```

Results come back on a sentinel-prefixed JSON line, because MODELLER writes a
great deal of unsolicited text to stdout.

---

## Example: end-to-end run

Four compounds against the EGFR kinase domain (PDB 1M17, the erlotinib
complex):

```bash
cat > library.smi <<'EOF'
C#Cc1cccc(Nc2ncnc3cc(OCCOC)c(OCCOC)cc23)c1  erlotinib
COc1cc2ncnc(Nc3ccc(F)c(Cl)c3)c2cc1OCCCN1CCOCC1  gefitinib
CC(=O)Oc1ccccc1C(=O)O  aspirin
CN1C=NC2=C1C(=O)N(C)C(=O)N2C  caffeine
EOF

.venv/bin/python -m vinakit screen 1M17 --ligands library.smi -o run1
```

That one command fetches 1M17, reconciles SEQRES against ATOM records, plans
and applies repairs, protonates, converts to PDBQT, finds the binding site,
prepares the ligands in 3D, docks them in parallel, redocks the native
ligand as a control, profiles the contacts, and writes the report.

### What it produced

```
chain A: 312/333 residues observed, 21 missing in 3 gap(s)
    N-terminal gap, 6 residues before A:672: GSHMAS      → TRIM
    internal gap, 12 residues between A:964 and A:977    → REFUSED
    C-terminal gap, 3 residues after A:995: QQG          → TRIM
    chain break between A:964 and A:977 (4.64 A apart)
37 atom(s) deposited with zero occupancy; treated as unobserved

TRUNCATE 7 incomplete side chain(s) to ALA/GLY: A:730, A:725, A:961 ...
DECISION: box centred on co-crystal ligand AQ4 A:999
DECISION: box grown from (25.7, 16.0, 17.1) to (27.0, 27.0, 27.0)
          — largest library ligand (gefitinib) spans 17.0 A
```

Note the 12-residue internal loop is **refused, not modelled**. A single
template provides no restraint across a loop that long, so the result would
be an invention with a plausible-looking DOPE score attached.

Ranked results:

| rank | ligand | affinity | sLE | SILE | lipo-corrected |
|---|---|---|---|---|---|
| 1 | gefitinib | −8.20 | 0.264 | 2.93 | 3.12 |
| 3 | erlotinib | −7.08 | 0.244 | 2.58 | 1.76 |
| 4 | caffeine | −5.60 | **0.400** | 2.53 | 5.11 |
| 5 | aspirin | −5.54 | **0.426** | 2.56 | 4.06 |

The two real EGFR inhibitors separate from the two non-binders by ~1.5
kcal/mol. The table also shows why `sLE` must not be read alone: **aspirin
has the best ligand efficiency while being the weakest binder**, purely
because it is small. `SILE` compresses that distortion.

Contacts recovered for the top poses are the textbook EGFR ATP-site
residues — Lys721 (catalytic lysine, all ligands), Thr766 (gatekeeper),
Met769 (hinge), Leu694/Leu820 (pocket roof and floor), Asp831 (DFG).

### The redocking control

```
[PASS] redock-sampling: best of 8 mode(s) is 1.44 A from the crystal pose (mode 2)
[FAIL] redock-scoring : mode 1 is 8.14 A from the crystal pose
```

These are reported **separately on purpose**, because conflating them is how
a docking study overstates itself. Best-of-modes tests whether the *search*
can find the native pose; mode 1 tests whether the *scoring function* ranks
it first. Here sampling works and ranking does not — which is the honest and
more important finding, since a screen depends entirely on ranking.

---

## Subcommands

| Command | What it does |
|---|---|
| `doctor` | What is installed, what is missing, how to install it |
| `init-config` | Write a commented example config file |
| `prep-receptor` | Fetch, repair, protonate, convert to PDBQT |
| `box` | Find the binding site, write a Vina config |
| `variants` | Compare a structure's sequence against its UniProt reference |
| `prep-ligands` | 2D SDF/SMILES → 3D → PDBQT |
| `dock` | Dock a prepared library against a prepared receptor |
| `screen` | The whole pipeline |
| `convert` | Structures → SYBYL mol2 |
| `figures` | Publication figures from a finished run |
| `app` | Open the desktop application |

---

## SYBYL mol2 export

```bash
vinakit convert run1/docked/*.pdbqt -o run1/mol2
vinakit convert run1/receptor/receptor_h.pdb --charges gasteiger
```

mol2 is what SYBYL, MOE, FlexX and GOLD expect, so poses regularly have to
leave in that format. The conversion is not a format rename, and the naive
route loses chemistry twice over:

- **PDBQT states no bonds.** Converting a pose straight to mol2 makes Open
  Babel re-perceive every bond from interatomic distance, so bond orders —
  and therefore the SYBYL atom types, which are the entire point of the
  format — are a guess.
- **PDBQT has merged non-polar hydrogens away.** Nothing in a direct
  conversion puts them back. On the bundled example, erlotinib comes out of
  `obabel pose.pdbqt -O pose.mol2` with **30 atoms**; the same pose has
  **52** once its hydrogens are restored. A mol2 missing 22 hydrogens
  misbehaves in anything that types atoms by their hydrogen count, and it
  does so quietly.

So where Meeko recorded the input SMILES when the ligand was prepared, the
molecule is rebuilt from it and the docked coordinates are laid onto it;
Open Babel is then asked to write mol2 from a structure whose bonds are
explicit, which is the case where its typing is reliable. Every file
reports which route it took — `template`, `explicit` or `perceived` — and
`--strict` refuses rather than write a file whose types cannot be trusted.
The command exits 1 if any file had its bonds guessed, so a pipeline can
act on it.

---

## Figures

```bash
vinakit figures run1 --list
vinakit figures run1 --format pdf
vinakit figures run1 -f affinity_vs_size -f interaction_heatmap --format png --dpi 600
```

Drawn with Matplotlib from the run's own CSVs: vector output keeps its text
selectable (`svg.fonttype: none`, TrueType in PDF, so the files stay
editable in Illustrator or Inkscape). Nothing is smoothed, interpolated or
simulated — the figures plot the rows that are there.

`affinity_vs_size` is the one worth drawing first on any new target: it is
the same size-bias check that the enrichment benchmark below reports, run
against your own library.

---

## How the pipeline decides things

### Receptor preparation

SEQRES is reconciled against ATOM records by **global pairwise alignment**,
not residue-number arithmetic — so a structure whose author renumbered the
chain does not report phantom gaps. The parser handles insertion codes,
negative and zero residue numbering, altloc collapsing **per residue**
(per-atom collapsing produces chimeric side chains), zero-occupancy atoms as
*unobserved*, MSE as a genuine chain member, chains with no SEQRES, UNK
residues, and multi-model files. A geometric C–N chain-break check runs
independently, and the two detectors are reconciled: if *n* missing residues
would have to span more than ~3.8 Å each, the numbering is wrong and the gap
is refused.

Repair policy, deliberately conservative:

- **Terminal tails: trimmed, never rebuilt.** One end is unrestrained, so
  the conformation is arbitrary; a rebuilt tail either flops into solvent
  (adding fake atoms and a fake charge) or drapes over the pocket, creating
  contacts that then appear in the interaction matrix as if real.
- **Internal loops ≤ 4 residues: rebuilt. Up to 8: rebuilt with a warning.
  Longer: refused.** Loop accuracy from a single template collapses past
  ~8–10 residues.
- **Incomplete side chains: truncated to ALA/GLY, recorded per residue.**
  Not rebuilt — see the table at the top. Nothing is invented and the
  backbone is kept.
- **The best-resolved copy of each chain is kept.** Crystals usually hold
  several copies of one protein, rarely equally well resolved. Copies are
  grouped by SEQRES, and the copy with fewest missing residues wins — ties
  broken by observed length, then by name, so the choice is reproducible.
  Chains with *different* sequences are all kept: a structure with two
  distinct chains is a complex, not a set of copies, and reducing a
  kinase–cyclin pair to its better-resolved chain would delete half the
  protein and move the site. `--keep-all-chains` retains everything, which
  is the right choice when the site lies at an interface between copies.
- **Purification tags and cloning linkers are removed**, read from SEQADV
  rather than guessed at — a run of histidines is not necessarily a tag, and
  a tag is not necessarily histidines. Only runs reaching a chain terminus
  are removed, since deleting an annotated residue mid-chain would leave a
  false chain break.
- **Every heteroatom is removed**: waters, buffers, cryoprotectants,
  cofactors, metals and the co-crystal ligand alike. This follows the usual
  convention, and `--keep-het` or `--keep-metals` puts one back. It is not
  free — removing a catalytic metal leaves a hole the size of the ion — so
  each pose is checked against the positions of what was removed, and one
  that settles into such a space is reported with the distance. A metal or
  cofactor raises a warning, since it is part of the biological state and
  the space is empty only in the model; a buffer component or cryoprotectant
  is noted rather than warned about, since it is absent in the cell and the
  pocket is genuinely available. The report also states plainly that Vina
  has no metal-coordination term, so a metal-dependent site is qualitative
  at best.
- **Co-crystal ligand coordinates are kept**, in `receptor/cocrystal_ligands/`.
  The ligand is not part of the receptor — the site must be empty for a pose
  to enter it — but its coordinates are the best evidence in the file of
  where the site is and what a real binder looks like there.

### Is it the protein you think it is?

Reconciling SEQRES against the coordinates proves a structure is internally
consistent. It cannot prove it is the *right* sequence: a construct mutated
before deposition is perfectly self-consistent, so an active-site mutant
passes every check above and docks exactly like a wild type. The PDB entry
for the EGFR gatekeeper mutant T790M looks like plain EGFR to any pipeline
that reads only coordinates.

So each chain is also compared against the reference sequence its own DBREF
record names, using **two independent sources**: the SEQADV records, where
depositors declare every intended difference, and a fresh alignment against
the UniProt entry. SEQADV is hand-curated and describes the construct;
the alignment describes the coordinates. Where the two disagree, both are
reported rather than one being chosen.

What this catches, verified against known cases:

- **Engineered mutations.** 2JIU reports `T790M [binding site; engineered
  mutation]` together with UniProt's own note that it is a lung-cancer
  variant with increased kinase activity. 2ITP reports `G719S`, annotated
  as *more sensitive to gefitinib than wild-type*.
- **Fusion constructs.** A chain can carry several DBREF records. Chain A
  of 2RH1 is β2-adrenergic receptor 1–230, T4 lysozyme 1002–1161, then
  receptor 263–365; each range is compared against its own reference. Read
  as one protein it reports 26 mutations, every one an artifact; read as
  three segments it reports the 5 real ones, including T4 lysozyme's
  C54T/C97A.
- **Numbering offsets.** 1M17 numbers its chain +24 from P00533. The offset
  is taken from DBREF *and* re-derived from the alignment, and a
  disagreement is reported, because every mutation label depends on it.
- **Tags and cloning artifacts**, which are separated out rather than
  counted as mutations.

Severity follows position, not count: a surface mutation is noted, one that
lines the pocket is a warning, because that is the one that changes what the
run means. The check never guesses — with no DBREF record it says it cannot
check rather than picking an accession by sequence similarity, and "not
checked" never renders as "unchanged". It needs network access to UniProt;
when that fails the run continues and the summary says the check was
skipped. Turn it off with `--no-mutation-check`, or run it alone:

```bash
vinakit variants 2JIU --chain A --site-residue A:790
```

Protonation backends, in order of fidelity: PDBFixer → reduce → Meeko
templates → Open Babel. Meeko's own templates rank **above** Open Babel
because handing Meeko an Open Babel-protonated receptor made template
matching fail for 18 residues on 1M17, where the same structure as heavy
atoms failed for only 6 — the extra 12 were purely Open Babel's hydrogen
naming. The report always says which path ran and what it does not do.

### Grid box

Priority: co-crystal ligand → SITE records / REMARK 800 → `--site-residues`
→ blind (explicit request only).

- Centre is the **bounding-box midpoint**, not the centroid: an
  atom-weighted mean drifts towards whichever lobe has more atoms and, for
  an elongated ligand, can fall outside the pocket.
- Size is clamped by **volume** (≤ 27 000 Å³, preferably ≤ 12 000), not only
  per axis — three axes under 30 Å can still blow the budget.
- The box is grown if the largest library ligand would not fit.
- Exhaustiveness is **scaled to the search volume**, because exhaustiveness
  sets the number of Monte Carlo runs while the volume sets how thinly they
  sample.
- Several copies of a ligand are **never averaged** — that centres the box
  between two real sites, i.e. in neither. You are asked which to use.
- **Contact density** (protein heavy atoms within 4.5 Å per ligand heavy
  atom) flags a site that is not actually enclosed — a surface patch, or a
  pocket completed by a crystallographic symmetry mate the asymmetric unit
  does not contain.

### Ligand preparation

RDKit sanitise → largest-fragment (salt stripping) → Dimorphite-DL protomers
at pH ± 0.5 → stereoisomer enumeration for *unspecified* centres → ETKDGv3
(seeded) → MMFF94 → Meeko PDBQT.

This runs for every input, SDF included. An SDF already carrying 3D
coordinates is re-embedded and minimised rather than docked as deposited:
those coordinates may come from a different force field, a different
protonation state, or a crystal environment, and Vina will not correct any
of it.

Minimisation is kept for a specific reason: Vina samples torsions only, so
bond lengths, bond angles and **ring conformations** come from the input and
are frozen for the whole run. Undefined stereocentres are enumerated and
flagged rather than silently resolved — the embedder would otherwise pick one
diastereomer at random and report it as "the compound".

### Docking

**Exhaustiveness scales with the search volume** unless you set it.
Vina's default of 8 is tuned for a tight redocking box; held fixed while
the box grows it samples the volume progressively more thinly, and that
does not announce itself — there is no error, only scores that move
between seeds and a ranking that is not reproducible. A ligand-placed box
gets around 24, a blind box over a whole protein around 88. A value you
pass is used as given; if it is below what the box wants, the run says so
rather than overriding you, because someone timing a quick look has a
reason and silently taking ten times as long would be worse.

Parallelised **across ligands** with `--cpu 1` per job, which is the opposite
of Vina's own default and deliberate: `cpu` changes the number of Monte Carlo
runs and therefore the result, so pinning it is what makes a fixed seed mean
anything and keeps a screen internally comparable.

---

## Configuration

```bash
.venv/bin/python -m vinakit init-config vinakit.yaml
.venv/bin/python -m vinakit screen --config vinakit.yaml
```

Precedence: `defaults.py` < config file < `VINAKIT_*` environment < CLI
flags. The fully resolved configuration is written to
`config.resolved.yaml` in the output directory, so a run can be repeated
exactly and a reader can see what was actually used rather than what was
typed.

Every scientific constant lives in [`vinakit/defaults.py`](vinakit/defaults.py)
with its rationale, so disagreeing with a default is a one-file change.

---

## Interactive behaviour

By default the tool asks when a choice would change the science: which model
in an NMR ensemble, which chains to keep, which of several bound ligands
marks the site, whether to repair a given gap. Every prompt shows the default
it would otherwise take, so interactive and non-interactive runs agree.

`--non-interactive` takes those defaults and logs each as a `DECISION` line.
Site selection is the exception: with no ligand, no SITE record and no
`--site-residues`, a non-interactive run **fails** rather than quietly
falling back to blind docking over the whole protein. `--strict` promotes
validation warnings to failures.

---

## Output

```
run1/
  summary.txt                        human-readable report
  results.csv / .xlsx                ranked table, all modes, metrics
  interaction_matrix.csv             residues × ligands
  interaction_matrix_types.csv       which interaction types
  interaction_matrix_residue_frequency.csv
  vina.conf                          box, with provenance as comments
  config.resolved.yaml               exactly what was used
  logs/vinakit-<timestamp>.log       full record, DECISION lines
  receptor/                          every intermediate
  ligands/  docked/  poses/  redock/
  ligands/failed_ligands.tsv         what was skipped and why
```

`summary.txt` closes with a **"what this run does not establish"** section:
no ranking ability without retrospective enrichment, no absolute affinities,
a rigid receptor from one structure, and waters stripped unless kept.

---

## Known limitations

- **The ranking does not survive its own enrichment benchmark.** On DUD-E EGFR
  against the `example-run` receptor and box (30 actives across 30 analogue
  series, 1,499 property-matched decoys, exhaustiveness 16), Vina gives
  **ROC-AUC 0.610 [0.508, 0.706]** — real signal — but **BEDROC 0.073
  [0.024, 0.135] against a 0.060 random baseline**, i.e. no early enrichment.
  The cause is measurable: affinity tracks heavy-atom count at **r = −0.42**,
  so the top 1% of the ranking averages 36.2 heavy atoms against 30.8 for the
  library, and a size-matched library holds ~50× more large decoys than large
  actives. **Do not use `results.csv` ordering to prioritise compounds on this
  target.** Whether a tighter box fixes it is untested. Full numbers, controls
  and caveats in [`validation/README.md`](validation/README.md).
- **Retrospective enrichment is measured, but outside the package.** Whether
  the scoring function separates actives from inactives is tested by the
  harness in [`validation/`](validation/README.md), not by `vinakit` itself —
  a user screening a novel target has no confirmed actives to benchmark with,
  and shipping `vinakit enrich` would invite benchmarking against the handful
  they already know. The harness selects actives across Butina-clustered
  analogue series, re-matches DUD-E decoys to the chosen subset, and reports
  ROC-AUC, EF, RIE and BEDROC with bootstrap intervals against
  **structure-free null rankings** (heavy-atom count, MW, cLogP). It runs on
  CI, sharded across runners, because the full benchmark is 20 core-hours of
  docking. See `validation/README.md` for the result and for what it does not
  establish.
- **Rigid receptor, single structure.** No `--flex`, no ensemble docking.
- **No biological-assembly construction.** `REMARK 350` is not applied, so a
  site formed at a chain interface may be half-open in the asymmetric unit.
  Contact density flags the symptom.
- **No tautomer enumeration.** Dimorphite-DL does protonation states, not
  1,3-H shifts (keto–enol, amidine, triazole), which change the
  donor/acceptor pattern Vina's H-bond term keys on.
- **No pKa prediction.** PDB2PQR + PROPKA would be the right addition.
- **No water retention logic.** Waters are stripped unless named explicitly;
  conserved bridging waters are a real part of many sites.
- **Vina Python bindings often unavailable via pip** — they need a
  Boost/SWIG build that frequently fails. conda-forge ships them prebuilt
  on macOS (arm64 included) and Linux. The binary is equally correct, just
  with per-job process overhead.
- **Meeko receptor preparation is strict.** Cofactors without a chemical
  template must be supplied one, stripped, or routed through
  `--pdbqt-backend obabel`.

## Licence and attribution

This toolkit orchestrates tools it does not include. Please cite AutoDock
Vina, RDKit, Meeko, MODELLER, Open Babel, ProLIF and PLIP as their authors
ask. MODELLER requires its own licence key.
