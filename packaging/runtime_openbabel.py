"""
PyInstaller runtime hook: point Open Babel at the bundled installation.

Open Babel finds its format and forcefield plugins by scanning a directory
at runtime, and its data tables the same way. Compiled in, those paths point
at wherever the wheel was built, which does not exist on the machine running
the bundle, so the import succeeds and every conversion then fails with
"Unable to find OpenBabel plugins". The spec copies the wheel's lib/, share/
and bin/ trees into the bundle; this hook tells Open Babel where they
landed, before anything imports it.

Nothing here runs outside a frozen bundle: PyInstaller only installs runtime
hooks into the bundle it builds. Environment variables already set are left
alone, so someone pointing the app at their own Open Babel still can.
"""

import os
import sys
from pathlib import Path


def _configure() -> None:
    root = Path(getattr(sys, "_MEIPASS", "")) / "openbabel"
    if not root.is_dir():
        # The spec prints a warning when it cannot find the trees to copy;
        # the toolkit's dependency check will report Open Babel as missing
        # and the pipeline will say which step it cannot take. Staying quiet
        # here avoids a second, less informative message.
        return

    plugins = root / "lib" / "openbabel"
    # The plugin directory is versioned (lib/openbabel/3.1.0), and
    # BABEL_LIBDIR has to name the versioned directory itself.
    versioned = sorted(p for p in plugins.glob("*") if p.is_dir())
    if versioned and not os.environ.get("BABEL_LIBDIR"):
        os.environ["BABEL_LIBDIR"] = str(versioned[-1])

    data = root / "share" / "openbabel"
    versioned_data = sorted(p for p in data.glob("*") if p.is_dir())
    if versioned_data and not os.environ.get("BABEL_DATADIR"):
        os.environ["BABEL_DATADIR"] = str(versioned_data[-1])

    # obabel and obrms are called as subprocesses for conversions and for
    # symmetry-aware RMSD, so the bundled copies need to be findable.
    binaries = root / "bin"
    if binaries.is_dir():
        os.environ["PATH"] = str(binaries) + os.pathsep + os.environ.get("PATH", "")


_configure()
