"""
vinakit -- an AutoDock Vina workflow toolkit.

A command-line pipeline for structure-based virtual screening:

    receptor prep  ->  grid box  ->  ligand prep  ->  dock  ->  analyse

Design principles
-----------------

**Nothing important happens silently.** A docking pipeline rarely crashes
when it goes wrong; it returns a plausible-looking number for the wrong
calculation. Every consequential automatic choice -- which pocket, which
protonation backend, which ligands were dropped -- is logged as a DECISION
line and surfaced in the final report.

**Ask rather than guess.** When the tool cannot work something out (no
binding site found, several equally good candidates, a missing backend), it
asks. Every prompt has a default, so `--non-interactive` runs still work and
agree with what the interactive run would have chosen.

**Degrade honestly.** Optional dependencies are genuinely optional. When a
preferred backend is missing the toolkit falls back, says which path it
used, and says what was lost by not using the better one.

**Validate aggressively.** A separate cross-validation layer checks the
things that are easy to get wrong and hard to notice: does the box actually
contain the site, did the rebuilt model drift from its template, did the
docked pose get clipped at a box face, can the native ligand be recovered.

Entry point
-----------

    vinakit doctor                 # what is installed, what is missing
    vinakit prep-receptor 4KEY     # fetch, repair, protonate, convert
    vinakit box 4KEY               # find the site, write a Vina config
    vinakit prep-ligands lib.smi   # 2D -> 3D -> PDBQT
    vinakit dock ...               # run Vina
    vinakit screen ...             # the whole pipeline end to end
    vinakit validate ...           # cross-checks on an existing run
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

__version__ = "0.1.0"
__all__ = ["__version__"]


# Keeps the directory cookies alive. os.add_dll_directory returns an object
# that removes the directory again when closed, so letting it be collected
# would undo the thing we just did.
_dll_directories: list = []


def _register_conda_dll_directories() -> None:
    """Make a conda environment's DLLs findable on Windows.

    Windows resolves a shared library through the loader's search path,
    not through anything recorded inside the binary the way RPATH and
    $ORIGIN work on Linux and macOS. A conda environment keeps its native
    libraries in ``<prefix>\\Library\\bin``, and it is ``conda activate``
    that puts that directory on PATH.

    So running ``<prefix>\\python.exe`` by absolute path -- which is
    exactly what the installer, the Start Menu shortcut and the app
    launcher all deliberately do, because naming the interpreter is the
    only reliable way to be certain which one runs -- gives a correct
    interpreter that cannot load its own native libraries.

    The failure this causes is nasty. numpy's BLAS is delay-loaded, so
    ``import numpy`` succeeds, elementwise arithmetic succeeds, and the
    process dies only at the first call that reaches BLAS -- for this
    toolkit, a matrix multiply inside matplotlib's bezier code, several
    layers below anything recognisable. There is no Python traceback,
    because it is not a Python exception: the process exits with
    0xC06D007F, the delay-load module-not-found code. Inside the app it
    takes the whole server down and the interface reports only "failed to
    fetch".

    Two mechanisms are needed, and neither is sufficient alone.

    ``os.add_dll_directory`` is the modern one, and it is the right thing
    for Python's own extension loading. But it registers the directory
    only for callers that opt in with LOAD_LIBRARY_SEARCH_USER_DIRS.
    ctypes opts in, so an explicit ``ctypes.CDLL("libcblas.dll")``
    succeeds once the directory is registered. The delay-load stub
    compiled into an already-loaded extension does not: it calls
    LoadLibrary with no flags, gets the legacy search order, and that
    order consults PATH and never looks at the registered list at all.
    numpy reaches its BLAS by exactly that route, so registration alone
    leaves the directory invisible to the one caller that needs it, and
    the process still dies at the first matrix multiply.

    Hence PATH as well. The change is process-local -- it edits this
    process's own environment, not the user's shell and not the system
    PATH -- so what it means is "while vinakit is running, vinakit's own
    environment comes first". That is also why it is prepended rather
    than appended: an environment that resolves its own obabel and obrms
    rather than some other copy found earlier on PATH is self-consistent,
    and a CLI tool whose version disagrees with the bindings of the same
    library is the kind of quiet mismatch this toolkit is built to avoid.
    ``doctor`` reports the paths it resolved, so the choice is visible
    rather than silent.

    Registering here, at import, fixes the command line, the app server
    and the shortcut at once. It is a no-op anywhere but Windows, and on
    Windows a no-op unless the directory is really there, so a pip
    install into a plain virtualenv is unaffected.
    """
    if os.name != "nt":
        return
    prefix = Path(sys.prefix)
    entries = [e for e in os.environ.get("PATH", "").split(os.pathsep) if e]
    seen = {e.lower().rstrip("\\/") for e in entries}
    fresh: list[str] = []
    for relative in ("Library/bin", "Library/mingw-w64/bin", "Library/usr/bin"):
        directory = prefix / relative
        if not directory.is_dir():
            continue
        try:
            _dll_directories.append(os.add_dll_directory(str(directory)))
        except OSError:
            # Not fatal: PATH below is what the delay-load stub reads.
            pass
        text = str(directory)
        key = text.lower().rstrip("\\/")
        if key not in seen:
            # Appended in order, prepended as a block, so Library\bin
            # stays ahead of the others instead of being pushed back by
            # each later insert.
            fresh.append(text)
            seen.add(key)
    if fresh:
        os.environ["PATH"] = os.pathsep.join(fresh + entries)


_register_conda_dll_directories()
