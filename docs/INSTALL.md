# Installing vinakit

Three ways in, depending on what you want. All of them are open source and
all work on macOS, Windows and Linux.

| | Use it when | Effort |
|---|---|---|
| [The installer script](#0-the-installer-script) | Almost always | One command |
| [Conda, by hand](#1-conda-recommended) | You want to see every step, or to deviate from one | Four commands, a few minutes |
| [pip](#2-pip) | You already have a working RDKit environment | One command |
| [A frozen bundle](#3-building-a-standalone-bundle) | You are handing the app to someone with no Python | Build it yourself per platform |

## 0. The installer script

```bash
git clone https://github.com/asamad0195-hub/vinakit.git
cd vinakit
./install.sh
```

```powershell
powershell -ExecutionPolicy Bypass -File install.ps1
```

It does what the rest of this page describes: finds a working conda or
offers to install Miniforge, builds the `vinakit` environment, installs
the AutoDock Vina package that suits the platform, installs vinakit, and
runs `doctor`.

It never calls `conda activate`. That is the one failure this page spends
most of its length on, and it disappears if nothing depends on shell
state: every step runs through an absolute path into the environment, and
the script proves the interpreter is inside that environment before it
installs anything into it.

Safe to re-run: an existing environment is updated, not rebuilt, and
nothing is pruned from it -- a second run cannot take away a package you
installed yourself.

Options worth knowing (`--help` lists them all):

| | |
|---|---|
| `--name NAME` | a different environment name |
| `--extras ""` | the command-line tool only, no app or analysis extras |
| `--skip-vina` | leave AutoDock Vina out |
| `--no-shortcut` | do not add the app to the application list or desktop |
| `--env-file PATH` | build from a different conda environment file |
| `-y`, `--yes` | do not prompt; install Miniforge if it is missing |

On Windows the same options are PowerShell-style: `-Name`, `-Extras`,
`-SkipVina`, `-NoShortcut`, `-EnvFile`, `-Yes`.

### What it leaves behind

A launcher, so the app can be started without remembering a command in an
activated environment:

| | |
|---|---|
| macOS | `vinakit.app` in Applications, and an alias on the desktop |
| Windows | a Start Menu entry, so it appears in the app list and in search, and a desktop shortcut |
| Linux | a `.desktop` entry in `~/.local/share/applications`, and one on the desktop |

Each one runs the `vinakit-app` entry point by absolute path, so nothing
has to be activated first and nothing depends on `PATH`. Add or remove
them at any time:

```bash
vinakit shortcut              # application list and desktop
vinakit shortcut --no-desktop # application list only
vinakit shortcut --remove
```

## 0.1 Staying up to date

The installer leaves a git clone with an editable install pointing at it,
so an update is a fast-forward and a restart:

```bash
vinakit update                # what is available
vinakit update --apply        # install it
```

The app does the same thing under **Environment > Updates**, where there
are two settings: look for updates when the app starts (on by default --
one background request that never delays the window), and install them
automatically (off by default).

It only ever fast-forwards, and it will not touch a clone with
uncommitted changes or one whose branch has diverged -- it says which, and
leaves the work alone. When an update changes `environment.yml` it says to
run the installer again rather than solving the environment itself; a
half-solved environment is worse than an outdated one.

Read the rest of this page if the script fails, or if you want to know
why each step is what it is.

Whichever you choose, finish with:

```bash
vinakit doctor
```

That lists every backend, says what each one is used for, and prints the
install command for anything missing. Nothing in the toolkit is required
except RDKit, Biopython, NumPy, pandas, PyYAML and Meeko; everything else
is optional, and the pipeline reports which path it took and what was lost
by not using a better one.

---

## 1. Conda (recommended)

conda-forge is the only channel that ships the whole stack as binaries for
all three platforms. In particular **OpenMM has no PyPI wheel at all**, so
PDBFixer — the best protonation backend, and the only one that rebuilds
missing heavy atoms — is reachable no other way.

[Miniforge](https://github.com/conda-forge/miniforge) is the smallest way
to get `conda`, and it defaults to conda-forge already.

```bash
git clone <your-fork-or-this-repo> vinakit
cd vinakit

conda env create -f environment.yml      # or: mamba env create -f environment.yml
conda activate vinakit
```

### Check the environment is actually active, before installing anything

```bash
which python pip
python -V
```

Both paths must be inside `.../envs/vinakit/bin/`, and the version must
match the `python` pin in `environment.yml`. **If they are not, stop.**

This is worth a step of its own because the failure is quiet and
expensive. `conda activate` fails outright on a fresh conda that has not
been wired into your shell:

```
CondaError: Run 'conda init' before 'conda activate'
```

One line, easy to miss in a terminal that has just scrolled a few hundred
lines of solver output -- and every command after it then runs against
whatever `python` and `pip` your `PATH` happens to point at. The result is
not an error. It is a second, silent installation in another interpreter,
which will later report missing dependencies that are in fact installed,
or mix one Python's libraries with another's binaries and claim everything
is fine. Fix it with `conda init zsh` (or `bash`), open a new terminal, and
activate again.

### Then install the rest, conda first

```bash
conda install -c conda-forge vina        # macOS and Linux
python packaging/install_vina.py         # Windows

pip install -e ".[app,analysis]"
```

Conda before pip, deliberately. conda does not track pip-installed
packages, so a conda solve that runs afterwards can overwrite or orphan
them, and the damage shows up later as an import error rather than at
install time. Doing all the conda work first costs nothing and removes the
possibility.

On macOS and Linux the conda package supplies both the `vina` executable
and the Python bindings, and it is built natively for `osx-arm64`; it may
downgrade RDKit a version or two to match its Boost, which is harmless.

### Then verify

```bash
python -m vinakit doctor
```

Use `python -m vinakit`, not the bare `vinakit` command, for this first
check. The console script is just a file on `PATH` and can be shadowed by
another install; `python -m` runs through the interpreter you are standing
in and therefore cannot report a different environment than the one you
are in. Its first lines name the interpreter and the machine, which is
exactly what you want to confirm:

```
vinakit 0.1.0
python  3.12.16  (/path/to/envs/vinakit/bin/python)
machine Darwin arm64, native arm64 Python
```

Once that is right, check the bare command agrees:

```bash
hash -r          # clear the shell's cached command locations
which -a vinakit # should list exactly one path, inside the env
```

Then:

```bash
vinakit app
```

### Why Vina is installed separately

conda-forge's `vina` package covers macOS and Linux but not Windows, so
listing it in `environment.yml` would work on two platforms and fail on the
third with an opaque solver error. `packaging/install_vina.py` takes the
official release binary for whichever platform you are on and puts it
beside your Python, which is where the app looks.

Prefer the conda package where it exists. It ships both the `vina`
executable and the Python bindings, and on Apple silicon it is the only
route that is not on a clock — see below.

### Apple silicon

**Use conda, not the release binary.**

```bash
conda install -c conda-forge vina
```

The AutoDock Vina project publishes one macOS build and it is x86_64, so on
an M-series Mac it can only run under Rosetta 2. Apple has said Rosetta
remains through macOS 27 and that general-purpose translation ends with
macOS 28, after which only a subset for old, unmaintained games survives.
A Rosetta-dependent install therefore works today and breaks on an OS
update — the worst kind of failure, because nothing looks wrong until the
day it does.

conda-forge builds Vina natively for `osx-arm64`: both `bin/vina` and the
Python bindings are genuine arm64 Mach-O binaries, currently up to 1.2.7,
with builds for Python 3.9 through 3.14. No Rosetta, no deadline.

`packaging/install_vina.py` refuses to run on Apple silicon for this reason
and prints the conda command instead. If you want the x86_64 binary
regardless — to reproduce an old result exactly, say — pass
`--allow-rosetta`.

### Windows on ARM

**Install the x64 build of Python, not the ARM64 one.** Everything then
works, under Windows' built-in x64 emulation.

This is the opposite of the advice for Apple silicon, so it is worth
saying why. On a Mac the native route exists and the emulated one has a
retirement date. On Windows ARM neither is true:

- **There is no native route.** RDKit publishes Windows wheels for
  `win_amd64` only — no `win_arm64` — and conda-forge's `win-arm64`
  channel carries no RDKit, Open Babel, gemmi or pandas either. An
  ARM64-native Python cannot install the stack at all; `pip install rdkit`
  fails with "no matching distribution found", which looks like a broken
  index rather than what it is.
- **The emulated route has no deadline.** Microsoft's x64 emulation on ARM
  is current strategy, not a transition measure, and no end date has been
  announced.

So on a Snapdragon or other ARM64 Windows machine:

```powershell
# install the amd64 build of Python from python.org, then
conda env create -f environment.yml
conda activate vinakit
python packaging/install_vina.py
pip install -e ".[app,analysis]"
python -m vinakit doctor
```

Vina's published Windows binary is x86-64 (PE machine `0x8664`) and there
is no ARM64 build of it anywhere, so it is emulated along with everything
else. `install_vina.py` installs it and says so rather than refusing,
because unlike the Rosetta case it is not a choice between two working
options.

Expect docking to be slower than the same hardware would manage natively.
Results are unaffected — emulation changes the speed of the arithmetic,
not its answers.

`vinakit doctor` prints what it found on the first line, so you can check
which combination you are on:

```
machine Windows arm64, running x86_64 Python under Windows x64 emulation
```

If it says `native arm64 Python` instead, you installed the ARM64 Python
and the stack will not install; switch to the x64 build.

### Other package managers

```bash
brew install autodock-vina               # macOS
```

On Windows, either run `python packaging/install_vina.py` or download
`vina_1.2.7_win.exe` from the [AutoDock Vina
releases](https://github.com/ccsb-scripps/AutoDock-Vina/releases) and put
it on your `PATH`. conda-forge has no Windows build of Vina, for either
architecture.

---

## 2. pip

If you already have an environment where `import rdkit` works:

```bash
pip install -e ".[app,analysis]"
python packaging/install_vina.py
vinakit doctor
```

Two things pip cannot give you, both optional:

- **PDBFixer / OpenMM.** Without them, receptor protonation falls back to
  Open Babel, which applies per-group rules without looking at the local
  environment: histidine tautomers are not optimised, Asn/Gln amide flips
  are not corrected, and missing heavy atoms are not rebuilt. For ranking a
  large library that is usually tolerable. For a careful single-target
  study it is not, and the run report says so every time it happens.
- **Open Babel's Python bindings.** `conda install -c conda-forge
  openbabel`, or `brew install open-babel` and create your virtualenv with
  `--system-site-packages` so the bindings are visible. On Linux, the
  `openbabel-wheel` package on PyPI provides prebuilt bindings.

### If `gemmi` fails to build

Meeko ≥ 0.8 and ProLIF both need `gemmi`. On a very new Python its sdist
pins a `nanobind` version with no matching wheel:

```bash
pip install cmake ninja "nanobind>=3" scikit-build-core
pip install --no-build-isolation gemmi
```

Or sidestep it: `conda install -c conda-forge gemmi`.

---

## 3. Building a standalone bundle

This produces a `vinakit.app` on macOS or a `vinakit` folder with
`vinakit.exe` on Windows, which runs without Python installed.

**The supported route is the installer script above.** This one is here
for handing the app to someone with no Python at all, and it is not
exercised on every change, so expect to debug it. It also gives up the
updater: a frozen bundle has no clone to pull into, and `vinakit update`
says so rather than pretending.

**Build it on the platform you are targeting.** PyInstaller does not
cross-compile; a macOS bundle must be built on macOS, a Windows one on
Windows.

```bash
# the interface first, or the window opens on a placeholder page
cd frontend && npm install && npm run build && cd ..

pip install pyinstaller
pyinstaller packaging/vinakit.spec
```

Output lands in `dist/`.

Be aware of what a frozen scientific stack costs: RDKit, MDAnalysis and
ProLIF all resolve submodules and data files by name at runtime, which
static analysis cannot see. The spec collects them explicitly and each
entry is there because a build broke without it, but a version bump can
add another. **If a bundle misbehaves, the conda install is the supported
path.** The bundle is a convenience for distribution, not the reference
installation.

The bundle does not include Vina, which is a separate executable under its
own licence. Install it alongside as above.

### Code signing

Unsigned bundles are quarantined. On macOS the first launch needs a
right-click → Open, or:

```bash
xattr -dr com.apple.quarantine dist/vinakit.app
```

On Windows, SmartScreen shows "more info → run anyway". Signing with a real
certificate is the only way to remove either prompt, and that is yours to
obtain.

---

## Running without a window

The app is a local HTTP server plus a native webview. If pywebview will not
install, or you are working on a remote machine:

```bash
vinakit app --browser        # open in your default browser instead
vinakit app --server-only    # just the API, on http://127.0.0.1:8731
```

The server binds to the loopback interface. `--host` can change that, but
anyone who can reach that address can start runs and read every file in the
workspace, and the app logs a warning when you use it.

## Where runs are stored

`~/vinakit-runs` by default. Change it with `vinakit app --workspace
<path>` or by setting `VINAKIT_WORKSPACE`.

Each run is a self-contained directory: every intermediate structure, the
full log with its DECISION lines, the ranked table, the resolved
configuration, and the report. Nothing the app shows lives only in the
app — closing the window loses nothing, and a run can be reopened later or
inspected with any other tool.

## Development

The interface rebuilds on save if you run Vite alongside the API:

```bash
vinakit app --server-only           # terminal 1
cd frontend && npm run dev          # terminal 2, serves http://localhost:5173
```

Vite proxies `/api` to the Python process, so both sit on one origin.
