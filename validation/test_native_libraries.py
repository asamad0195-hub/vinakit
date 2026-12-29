"""Can the interpreter actually call into its native libraries?

This exists because of a Windows failure that no ordinary test could
have caught, and that looked like a bug in matplotlib.

A conda environment keeps its native libraries in ``Library\\bin``, and
it is ``conda activate`` that puts that directory where the loader will
find it. vinakit's installer and shortcut deliberately run
``<prefix>\\python.exe`` by absolute path instead, because naming the
interpreter is the only reliable way to be sure which one runs -- and
that yields a correct interpreter that cannot load its own BLAS.

What made it hard to find is that nothing fails until something calls
BLAS. ``import numpy`` succeeds. ``numpy.array([1, 2]) * 2`` succeeds.
The import-time smoke test every project has would have passed. The
process dies at the first matrix multiply, which in this toolkit is
reached from inside matplotlib's bezier code while drawing a histogram,
several layers below anything a user could connect to the command they
ran. And it does not raise: the process exits with 0xC06D007F, the
delay-load module-not-found code, with no Python traceback at all.

Two consequences for how this is tested:

* It must run in a subprocess. A process kill is not an exception, so
  there is nothing to catch in-process; the only observable is an exit
  code.
* It must perform real linear algebra. Elementwise arithmetic does not
  reach BLAS and so does not test anything.

On Linux and macOS these pass trivially, which is the point: they are
cheap everywhere and they are the only guard on Windows.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _run(body: str) -> subprocess.CompletedProcess:
    """Run a snippet in a fresh interpreter, exactly as a user would.

    No activation and no PATH help: whatever ``vinakit`` arranges for
    itself at import is all this gets, which is the situation the
    shortcut and the installer both create.
    """
    return subprocess.run(
        [sys.executable, "-c", textwrap.dedent(body)],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=300,
    )


def test_blas_is_reachable_after_importing_vinakit():
    """A matrix multiply must not kill the process.

    The assertion that matters is on the return code, not on an
    exception. Were the loader unable to resolve the BLAS chain, this
    subprocess would exit 0xC06D007F (-1066598273 as Python reports it)
    with an empty stderr.
    """
    done = _run(
        """
        import vinakit  # registers the environment's DLL directories
        import numpy as np
        a = np.random.default_rng(0).random((8, 8))
        product = a @ a
        assert np.isfinite(product).all()
        print("blas ok")
        """
    )
    assert done.returncode == 0, (
        f"a matrix multiply exited {done.returncode}. "
        f"0xC06D007F (-1066598273) means the loader could not resolve the "
        f"BLAS chain, i.e. the environment's library directory reached "
        f"neither os.add_dll_directory nor PATH. stderr: {done.stderr!r}"
    )
    assert "blas ok" in done.stdout


@pytest.mark.skipif(
    importlib.util.find_spec("matplotlib") is None,
    reason="matplotlib is not installed; this checks how its native "
    "libraries load, not whether figures are available",
)
def test_matplotlib_can_draw_a_histogram():
    """The call path that actually failed, end to end.

    ``hist`` reaches ``bar``, which reaches bezier, which does the matrix
    multiply. Testing BLAS directly would not have caught a regression
    that moved the problem somewhere else on this path, and this is the
    path the app's figures endpoint runs.
    """
    done = _run(
        """
        import vinakit
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        import numpy as np
        figure, axes = plt.subplots()
        axes.hist(np.random.default_rng(0).normal(size=200), bins=12)
        figure.canvas.draw()
        plt.close(figure)
        print("histogram ok")
        """
    )
    assert done.returncode == 0, (
        f"drawing a histogram exited {done.returncode}; stderr: {done.stderr!r}"
    )
    assert "histogram ok" in done.stdout


def test_registration_leaves_other_platforms_alone():
    """Nothing is touched off Windows, and nothing without the directory.

    The guard matters: a pip install into a plain virtualenv has no
    ``Library/bin``, and silently rewriting PATH for it would be a
    surprise with no upside.
    """
    done = _run(
        """
        import os
        before = os.environ.get("PATH", "")
        import vinakit
        after = os.environ.get("PATH", "")
        if os.name != "nt":
            assert after == before, "PATH was modified off Windows"
            assert not vinakit._dll_directories, "directories registered off Windows"
        print("guard ok")
        """
    )
    assert done.returncode == 0, done.stderr
    assert "guard ok" in done.stdout


def test_path_entries_are_not_duplicated_on_reimport():
    """Re-importing, or an already-activated shell, must not stack entries.

    The app server imports vinakit in a process that may already have
    been activated. Appending the same directory on every import would
    grow PATH without bound across a long-running session.
    """
    done = _run(
        """
        import os, importlib
        import vinakit
        first = os.environ.get("PATH", "")
        importlib.reload(vinakit)
        assert os.environ.get("PATH", "") == first, "PATH grew on reimport"
        print("no duplication")
        """
    )
    assert done.returncode == 0, done.stderr
    assert "no duplication" in done.stdout
