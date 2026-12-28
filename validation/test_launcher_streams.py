"""Starting the app in a process that has no console.

``vinakit-app`` is a ``gui-scripts`` entry point, so on Windows it runs
under ``pythonw.exe``, which gives the process no standard handles:
``sys.stdout`` and ``sys.stderr`` are ``None``, not closed files.

That broke the Start Menu shortcut in a way that produced no evidence at
all. uvicorn's default log configuration builds a ``ColourizedFormatter``,
whose ``__init__`` calls ``sys.stdout.isatty()``, so the API thread raised
while configuring logging and never bound a port; the window waited forty
seconds for a server that would never start and exited. And because
``print`` with ``sys.stdout`` set to ``None`` is a silent no-op, the
launcher's own "the vinakit API did not start" message could not reach the
person double-clicking the icon. Nothing happened, and nothing said why.

Console runs were unaffected throughout, ``python -m vinakit app``
included, which is why nothing caught it until the shortcut was first
created and clicked.
"""

from __future__ import annotations

import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _in_subprocess(body: str) -> subprocess.CompletedProcess:
    """Run a snippet with the real streams available only as sys.__stdout__.

    A subprocess is needed because the thing under test is the state of
    the interpreter's own streams, which cannot be convincingly faked and
    restored in the middle of a test run.
    """
    return subprocess.run(
        [sys.executable, "-c", textwrap.dedent(body)],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=300,
    )


def test_streams_are_repaired_when_absent():
    done = _in_subprocess(
        """
        import sys
        from vinakit.app import launcher
        sys.stdout = None
        sys.stderr = None
        launcher._ensure_std_streams()
        ok = sys.stdout is not None and sys.stderr is not None
        sys.__stdout__.write("repaired" if ok else "still None")
        """
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout == "repaired"


def test_uvicorn_logging_can_be_configured_without_a_console():
    """The precise failure, reproduced and then prevented.

    Asserting on the repaired streams alone would not protect this: the
    property that matters is that uvicorn's own logging setup survives,
    since that is what actually killed the API thread.

    Skipped where uvicorn is absent. Without the skip the premise check
    below reads an empty stdout -- the subprocess dies on the import,
    before reaching the guarded block -- and reports that uvicorn has
    fixed the problem upstream, which is a considerably more misleading
    thing to tell someone than "not installed".
    """
    pytest.importorskip("uvicorn", reason="uvicorn is not installed")
    without = _in_subprocess(
        """
        import sys, logging.config
        sys.stdout = None
        sys.stderr = None
        import uvicorn.config
        try:
            logging.config.dictConfig(uvicorn.config.LOGGING_CONFIG)
            sys.__stdout__.write("configured")
        except Exception as exc:
            sys.__stdout__.write(type(exc).__name__)
        """
    )
    assert without.stdout == "ValueError", (
        f"the premise no longer holds (got {without.stdout!r}). An empty "
        "string means the subprocess died before the guarded block, so "
        "read its stderr before concluding anything; 'configured' means "
        "uvicorn now tolerates a missing console and the repair may be "
        f"removable. stderr: {without.stderr[-400:]!r}"
    )

    with_fix = _in_subprocess(
        """
        import sys, logging.config
        from vinakit.app import launcher
        sys.stdout = None
        sys.stderr = None
        launcher._ensure_std_streams()
        import uvicorn.config
        try:
            logging.config.dictConfig(uvicorn.config.LOGGING_CONFIG)
            sys.__stdout__.write("configured")
        except Exception as exc:
            sys.__stdout__.write(f"{type(exc).__name__}: {exc}")
        """
    )
    assert with_fix.stdout == "configured", with_fix.stdout


def test_existing_streams_are_left_exactly_as_they_are():
    """Every console run must be untouched, including the test suite's own."""
    done = _in_subprocess(
        """
        import sys
        from vinakit.app import launcher
        before_out, before_err = sys.stdout, sys.stderr
        launcher._ensure_std_streams()
        same = sys.stdout is before_out and sys.stderr is before_err
        sys.__stdout__.write("unchanged" if same else "replaced")
        """
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout == "unchanged"
