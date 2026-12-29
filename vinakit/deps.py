"""
Optional-dependency registry.

Every external tool and importable module the toolkit can use is declared
here with: how to detect it, whether it is required, what it is used for,
and exactly how to install it on this platform. Nothing else in the
codebase is allowed to `import` an optional dependency directly at module
scope -- it goes through `require()` or `have()` so that a missing package
produces an actionable message instead of a traceback.

The `doctor` subcommand renders this whole registry as a report.
"""

from __future__ import annotations

import importlib
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from .logging_setup import get_logger

log = get_logger(__name__)

# ---------------------------------------------------------------------------
# Registry data model
# ---------------------------------------------------------------------------


@dataclass
class Dependency:
    """One optional or required external capability."""

    key: str
    #: Human-readable name.
    name: str
    #: Importable module name, if it is a Python package.
    module: Optional[str] = None
    #: Executable name to look for on PATH, if it is a binary.
    binary: Optional[str] = None
    #: What the toolkit uses it for, in one line.
    purpose: str = ""
    #: True if the toolkit cannot run at all without it.
    required: bool = False
    #: Shell command the user can run to install it.
    install: str = ""
    #: Extra note (licensing, platform caveats).
    note: str = ""
    #: Optional custom probe returning (ok, version_string).
    probe: Optional[Callable[[], tuple[bool, str]]] = field(
        default=None, repr=False
    )

    # -- detection ----------------------------------------------------------

    def check(self) -> tuple[bool, str]:
        """Return (available, version-or-reason)."""
        if self.probe is not None:
            try:
                return self.probe()
            except Exception as exc:  # pragma: no cover - defensive
                return False, f"probe failed: {exc}"

        if self.module:
            try:
                mod = importlib.import_module(self.module)
            except ModuleNotFoundError as exc:
                # Name the module that was actually missing, which is often
                # NOT the one being probed. Meeko 0.8.0, for instance,
                # imports gemmi, pandas and scipy at module load but declares
                # none of them as dependencies, so a clean `pip install
                # meeko` produces a package that cannot be imported. Saying
                # only "meeko is not importable" sends the user to reinstall
                # the one package that is already installed correctly.
                missing = getattr(exc, "name", None)
                if missing and missing.split(".")[0] != self.module.split(".")[0]:
                    return False, (
                        f"importing {self.module} failed: no module named "
                        f"{missing!r}. That is a dependency of "
                        f"{self.module}, not {self.module} itself -- install "
                        f"{missing} as well."
                    )
                return False, f"not importable (no module named {missing!r})"
            except Exception as exc:
                detail = str(exc).strip().splitlines()
                first = detail[0] if detail else ""
                return False, (
                    f"not importable ({type(exc).__name__}"
                    + (f": {first}" if first else "")
                    + ")"
                )
            version = (
                getattr(mod, "__version__", None)
                or getattr(mod, "version", None)
                or ""
            )
            return True, str(version)

        if self.binary:
            path = shutil.which(self.binary)
            if not path:
                return False, "not on PATH"
            return True, path

        return False, "no detection method declared"


# ---------------------------------------------------------------------------
# Custom probes
# ---------------------------------------------------------------------------


def _system_binary_dirs() -> "list[Path]":
    """Where a package manager or installer puts binaries on this system.

    Only consulted after PATH. These are the directories a GUI's cut-down
    PATH leaves out, not a licence to prefer a stray binary over the one
    the user's shell would pick.
    """
    if os.name == "nt":
        dirs = []
        for variable in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
            base = os.environ.get(variable, "").strip()
            if base:
                dirs.append(Path(base) / "AutoDock Vina" / "bin")
                dirs.append(Path(base) / "AutoDock Vina")
        return dirs
    return [
        Path("/opt/homebrew/bin"),   # Homebrew, Apple silicon
        Path("/usr/local/bin"),      # Homebrew on Intel, and Vina's own installer
        Path("/opt/local/bin"),      # MacPorts
        Path("/usr/bin"),
        Path.home() / ".local" / "bin",
    ]


def find_vina() -> Optional[str]:
    """Locate the AutoDock Vina executable.

    PATH alone is not enough, for two separate reasons.

    A frozen bundle hands somebody a folder with no install step and
    therefore no opportunity to put anything on PATH, so a Vina shipped
    beside the executable -- the only way a bundle can dock at all --
    would never be found.

    And a GUI application does not inherit the shell's PATH. Launched
    from the Finder or the Dock, a macOS app gets launchd's PATH, which
    is ``/usr/bin:/bin:/usr/sbin:/sbin`` unless somebody has changed it:
    no ``/usr/local/bin``, no ``/opt/homebrew/bin``. Vina's own macOS
    installer puts the binary in ``/usr/local/bin``, so the app would
    report "not on PATH" for a Vina that is installed, executable and
    working in the user's terminal -- which is the most confusing way a
    dependency can fail, because every check the user runs by hand
    passes. Searching the standard locations directly is what makes the
    answer the same from a shell and from the Dock.

    Checked in order:

      1. ``VINAKIT_VINA``, for a specific build, e.g. to reproduce an old
         result against the version that produced it.
      2. Beside the running executable, and in a PyInstaller bundle's
         unpacked directory. Both are the frozen app's own copy.
      3. The directory holding the running interpreter -- for a conda or
         virtualenv install, this environment's own Vina, preferred over
         any other so the binary matches the rest of the environment.
      4. PATH, the normal answer for a shell.
      5. The usual system locations, for a GUI that was handed a PATH
         too small to contain them.
    """
    override = os.environ.get("VINAKIT_VINA", "").strip()
    if override:
        candidate = Path(override)
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
        # Named explicitly and wrong: say so rather than quietly falling
        # through to a different Vina than the one that was asked for.
        log.warning("VINAKIT_VINA is set to %s, which is not executable", override)

    # Windows has no execute bit, so os.access(X_OK) only says a file
    # exists. An extensionless "vina" there would be accepted and then
    # fail to start, because CreateProcess runs .exe, .bat and .cmd and
    # nothing else -- so on Windows the extension is required rather
    # than merely preferred.
    names = ("vina.exe", "vina.bat", "vina.cmd") if os.name == "nt" else ("vina",)

    def _first_executable(roots: "list[Path]") -> Optional[str]:
        for root in roots:
            for name in names:
                candidate = root / name
                if candidate.is_file() and os.access(candidate, os.X_OK):
                    return str(candidate)
        return None

    bundled: list[Path] = []
    if getattr(sys, "frozen", False):
        bundled.append(Path(sys.executable).parent)
        meipass = getattr(sys, "_MEIPASS", "")
        if meipass:
            bundled.append(Path(meipass))
    found = _first_executable(bundled)
    if found:
        return found

    # This environment's own copy. Not resolve(): a virtualenv's python
    # is a symlink to the base interpreter, and resolving it would point
    # at the base installation instead of the environment that actually
    # holds the binary.
    env_dirs = [Path(sys.executable).parent]
    if os.name == "nt":
        # <env>\python.exe, so its directory is the environment root and
        # the shims are in <env>\Scripts. Both are this environment's.
        env_dirs.append(env_dirs[0] / "Scripts")
    found = _first_executable(env_dirs)
    if found:
        return found

    found = shutil.which("vina")
    if found:
        return found

    return _first_executable(_system_binary_dirs())


def _probe_vina_binary() -> tuple[bool, str]:
    path = find_vina()
    if not path:
        return False, "not found on PATH or in the usual install locations"
    try:
        out = subprocess.run(
            [path, "--version"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        first = (out.stdout or out.stderr).strip().splitlines()
        return True, first[0] if first else path
    except Exception as exc:
        return True, f"{path} (version check failed: {exc})"


def _probe_openbabel_python() -> tuple[bool, str]:
    try:
        from openbabel import openbabel as ob  # noqa: F401
        from openbabel import pybel  # noqa: F401
    except Exception as exc:
        return False, f"not importable ({type(exc).__name__})"
    try:
        from openbabel import openbabel as ob

        return True, ob.OBReleaseVersion()
    except Exception:
        return True, "version unknown"


def _probe_modeller_bridge() -> tuple[bool, str]:
    """MODELLER often lives under a different interpreter than ours."""
    from .interpreters import find_modeller_interpreter

    found = find_modeller_interpreter()
    if found is None:
        # An unlicensed MODELLER imports perfectly well and only fails
        # when an Environ is built, so "not found" is the wrong story to
        # tell someone who has installed it and not yet pasted a key.
        # Say which it is, since the fix is completely different.
        try:
            from .modeller_key import config_state, find_config_files

            waiting = [p for p in find_config_files() if config_state(p) == "placeholder"]
        except Exception:
            waiting = []
        if waiting:
            return False, (
                f"installed but has no licence key ({len(waiting)} installation(s) "
                "still on the XXXX placeholder) -- run `vinakit modeller-key`"
            )
        return False, "no interpreter with a working modeller found"
    return True, f"{found.modeller} via {found.executable} (Python {found.version})"


# ---------------------------------------------------------------------------
# The registry
# ---------------------------------------------------------------------------

#: Installed into the active interpreter with pip.
_PIP = "python -m pip install"


def _windows_arm64_native() -> bool:
    """ARM64 Windows running an ARM64 Python: the one unsupported combination.

    Worth a special case because the ordinary advice actively fails here.
    "pip install rdkit" returns "no matching distribution found", which
    reads like a broken index or a typo rather than what it is: RDKit
    publishes Windows wheels for x86-64 only, and conda-forge's win-arm64
    channel has no RDKit either. Sending someone round that loop twice is
    worse than saying so once.
    """
    try:
        from .hostinfo import detect  # noqa: PLC0415

        host = detect()
    except Exception:  # detection must never be the thing that breaks doctor
        return False
    return (
        host.system == "Windows"
        and host.host_arch == "arm64"
        and not host.emulated
    )


def _rdkit_install_hint() -> str:
    if _windows_arm64_native():
        return (
            "RDKit has no ARM64 Windows build. Install the x64 build of "
            "Python from python.org and set the environment up with that; "
            "it runs under Windows' x64 emulation."
        )
    return f"{_PIP} rdkit"

REGISTRY: dict[str, Dependency] = {}


def _add(dep: Dependency) -> None:
    REGISTRY[dep.key] = dep


_add(
    Dependency(
        key="rdkit",
        name="RDKit",
        module="rdkit",
        purpose="Ligand sanitisation, 3D embedding, MMFF94, descriptors, RMSD",
        required=True,
        install=_rdkit_install_hint(),
    )
)

_add(
    Dependency(
        key="numpy",
        name="NumPy",
        module="numpy",
        purpose="Coordinate maths throughout",
        required=True,
        install=f"{_PIP} numpy",
    )
)

_add(
    Dependency(
        key="pandas",
        name="pandas",
        module="pandas",
        purpose="Result tables, interaction matrix",
        required=True,
        install=f"{_PIP} pandas",
    )
)

_add(
    Dependency(
        key="yaml",
        name="PyYAML",
        module="yaml",
        purpose="YAML config files",
        required=True,
        install=f"{_PIP} pyyaml",
    )
)

_add(
    Dependency(
        key="vina_binary",
        name="AutoDock Vina (binary)",
        purpose="Docking engine",
        required=False,
        probe=_probe_vina_binary,
        install=(
            "conda install -c conda-forge vina   # or, on Windows, "
            "python packaging/install_vina.py"
        ),
        note="Either the binary or the Python bindings are needed. On "
        "Apple silicon install it from conda-forge, which builds natively "
        "for arm64: the project's own macOS release is x86_64 and needs "
        "Rosetta 2, which Apple retires for general use with macOS 28.",
    )
)

_add(
    Dependency(
        key="vina_python",
        name="AutoDock Vina (Python bindings)",
        module="vina",
        purpose="Docking engine, in-process (avoids subprocess overhead)",
        required=False,
        install=(
            "conda install -c conda-forge vina   # prebuilt, arm64 included; "
            f"{_PIP} vina needs Boost + SWIG and often fails"
        ),
        note="Optional. The binary path is used when these are absent. The "
        "conda-forge package ships both, so installing it covers this entry "
        "and the one above.",
    )
)

_add(
    Dependency(
        key="meeko",
        name="Meeko",
        module="meeko",
        purpose="PDBQT writing for ligands and receptors (preferred path)",
        required=False,
        install=f"{_PIP} meeko",
        note="Strongly recommended. Without it the toolkit falls back to "
        "Open Babel, which does not write Vina torsion trees as faithfully.",
    )
)

_add(
    Dependency(
        key="admet-ai",
        name="ADMET-AI",
        module="admet_ai",
        purpose="predicted ADMET endpoints, including hepatotoxicity (DILI)",
        required=False,
        install=f'{_PIP} "vinakit[admet-ml]"',
        note="Optional and large: pulls in PyTorch and Chemprop. Everything "
        "it reports is a model prediction, not a measurement. Without it, "
        "ADMET reporting falls back to RDKit descriptors, rule sets and "
        "structural alerts, which is the default and is not a degraded mode.",
    )
)


_add(
    Dependency(
        key="openbabel",
        name="Open Babel (Python bindings)",
        purpose="File conversion, pH-aware protonation, symmetry-aware RMSD",
        required=False,
        probe=_probe_openbabel_python,
        install=(
            "brew install open-babel   # then use a venv created with "
            "--system-site-packages so the bindings are visible"
        ),
    )
)

_add(
    Dependency(
        key="obabel_binary",
        name="Open Babel (obabel CLI)",
        binary="obabel",
        purpose="File conversion fallback",
        required=False,
        install="brew install open-babel",
    )
)

_add(
    Dependency(
        key="obrms",
        name="Open Babel obrms",
        binary="obrms",
        purpose="Symmetry-corrected RMSD for redocking validation",
        required=False,
        install="brew install open-babel",
    )
)

_add(
    Dependency(
        key="biopython",
        name="Biopython",
        module="Bio",
        purpose="PDB/mmCIF parsing, sequence alignment for gap detection",
        required=True,
        install=f"{_PIP} biopython",
    )
)

_add(
    Dependency(
        key="modeller",
        name="MODELLER",
        purpose="Rebuilding missing residues and side chains",
        required=False,
        probe=_probe_modeller_bridge,
        install=(
            "Download from https://salilab.org/modeller/ and register for a "
            "licence key (free for academic use). On macOS the installer "
            "places it in /Library/modeller-<version>/ and binds it to the "
            "system Python."
        ),
        note="Licence key required. MODELLER's compiled extension is built "
        "against specific Python versions, so it frequently lives under a "
        "different interpreter than the rest of this toolkit; the bridge "
        "in interpreters.py handles that automatically.",
    )
)

_add(
    Dependency(
        key="pdbfixer",
        name="PDBFixer",
        module="pdbfixer",
        purpose="Missing-atom rebuilding and pH-aware protonation (best path)",
        required=False,
        install=(
            "conda install -c conda-forge pdbfixer   # requires OpenMM, "
            "which has no PyPI wheel"
        ),
        note="Not installable with pip. If absent, protonation falls back "
        "to Open Babel, which does not optimise His tautomers or rebuild "
        "missing heavy atoms.",
    )
)

_add(
    Dependency(
        key="reduce",
        name="reduce",
        binary="reduce",
        purpose="Hydrogen placement with His/Asn/Gln flip optimisation",
        required=False,
        install=(
            "brew install brewsci/bio/reduce   # or build from "
            "https://github.com/rlabduke/reduce"
        ),
        note="Second-choice protonation path, better than Open Babel for "
        "His tautomers and amide flips.",
    )
)

_add(
    Dependency(
        key="dimorphite",
        name="Dimorphite-DL",
        module="dimorphite_dl",
        purpose="Enumerating ligand protonation states at a given pH",
        required=False,
        install=f"{_PIP} dimorphite-dl",
        note="If absent, ligands are docked in the protonation state implied "
        "by the input SMILES/SDF, which is reported in the log.",
    )
)

_add(
    Dependency(
        key="prolif",
        name="ProLIF",
        module="prolif",
        purpose="Interaction fingerprints (native residue x ligand matrix)",
        required=False,
        install=f"{_PIP} prolif   # needs MDAnalysis, which may need a C build",
    )
)

_add(
    Dependency(
        key="mdanalysis",
        name="MDAnalysis",
        module="MDAnalysis",
        purpose="Trajectory/structure handling for ProLIF",
        required=False,
        install=f"{_PIP} MDAnalysis",
    )
)

_add(
    Dependency(
        key="plip",
        name="PLIP",
        module="plip",
        purpose="Protein-ligand interaction profiling (fallback and "
        "cross-check for ProLIF)",
        required=False,
        install=f"{_PIP} plip",
        note="Needs Open Babel's Python bindings.",
    )
)

_add(
    Dependency(
        key="openpyxl",
        name="openpyxl",
        module="openpyxl",
        purpose="Excel (.xlsx) output",
        required=False,
        install=f"{_PIP} openpyxl",
        note="Without it, tables are written as CSV only.",
    )
)

_add(
    Dependency(
        key="rich",
        name="Rich",
        module="rich",
        purpose="Coloured console output and progress bars",
        required=False,
        install=f"{_PIP} rich",
        note="Purely cosmetic; plain output is used if absent.",
    )
)


# ---------------------------------------------------------------------------
# Public helpers
# ---------------------------------------------------------------------------

_cache: dict[str, tuple[bool, str]] = {}


def status(key: str, *, refresh: bool = False) -> tuple[bool, str]:
    """Availability of one dependency, memoised."""
    if refresh or key not in _cache:
        if key not in REGISTRY:
            raise KeyError(f"unknown dependency {key!r}")
        _cache[key] = REGISTRY[key].check()
    return _cache[key]


def have(key: str) -> bool:
    """True if the dependency is usable."""
    return status(key)[0]


def have_any(*keys: str) -> bool:
    return any(have(k) for k in keys)


class MissingDependency(RuntimeError):
    """Raised when a needed optional dependency is absent.

    The message is written to be pasted straight into a terminal.
    """


def require(key: str, *, reason: str = "") -> None:
    """Assert a dependency is present, or raise with install instructions."""
    ok, detail = status(key)
    if ok:
        return
    dep = REGISTRY[key]
    lines = [
        f"{dep.name} is needed{f' to {reason}' if reason else ''} "
        f"but is not available ({detail}).",
        f"  Used for : {dep.purpose}",
        f"  Install  : {dep.install}",
    ]
    if dep.note:
        lines.append(f"  Note     : {dep.note}")
    raise MissingDependency("\n".join(lines))


def require_one(keys: list[str], *, reason: str = "") -> str:
    """Assert at least one of several alternatives is present.

    Returns the key of the first available one, so callers can branch on it.
    """
    for key in keys:
        if have(key):
            return key
    blocks = []
    for key in keys:
        dep = REGISTRY[key]
        blocks.append(f"  * {dep.name}: {dep.install}")
    raise MissingDependency(
        f"None of the alternatives for {reason or 'this step'} is available.\n"
        "Install at least one of:\n" + "\n".join(blocks)
    )


def missing_required() -> list[Dependency]:
    """Required dependencies that are absent."""
    return [
        dep
        for key, dep in REGISTRY.items()
        if dep.required and not status(key)[0]
    ]


def report() -> list[tuple[Dependency, bool, str]]:
    """Full registry status, for the `doctor` subcommand."""
    return [(dep, *status(key, refresh=True)) for key, dep in REGISTRY.items()]
