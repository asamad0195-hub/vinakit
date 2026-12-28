"""
GUI entry point.

Separate from ``vinakit.cli`` so that the ``vinakit-app`` console script can
be built as a Windows GUI executable: a ``gui-scripts`` entry point is
linked against pythonw, which stops a console window appearing behind the
app. It is a thin wrapper and does nothing the ``vinakit app`` subcommand
does not.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path


def _ensure_std_streams() -> None:
    """Give the process usable std streams when it has none.

    A ``gui-scripts`` entry point is linked against pythonw, which is what
    stops a console window appearing behind the app. The cost is that the
    process starts with no standard handles at all, so ``sys.stdout`` and
    ``sys.stderr`` are None rather than closed files.

    Plenty of library code assumes otherwise, and uvicorn is one: its
    default logging configuration builds a colourising formatter whose
    __init__ calls ``sys.stdout.isatty()``. That raises AttributeError,
    which dictConfig turns into "Unable to configure formatter 'default'",
    which kills the thread the API server runs in. The window never opens
    because the server it is waiting for never starts, and nothing is
    reported, because every message about it is printed to the same absent
    stream. Launched from the Start Menu the whole failure is invisible:
    the process sits for the startup timeout and exits 1.

    Pointing the two streams at a log file costs nothing when the app works
    and leaves a trail when it does not. os.devnull is the fallback: losing
    the messages is bad, but not starting at all is worse.
    """
    if sys.stdout is not None and sys.stderr is not None:
        return

    stream = None
    try:
        directory = Path.home() / "vinakit-runs"
        directory.mkdir(parents=True, exist_ok=True)
        stream = open(directory / "app.log", "a", encoding="utf-8", buffering=1)
    except OSError:
        try:
            stream = open(os.devnull, "w", encoding="utf-8")
        except OSError:
            return

    if sys.stdout is None:
        sys.stdout = stream
    if sys.stderr is None:
        sys.stderr = stream


#: Argument that turns this executable into the pipeline CLI.
#:
#: A frozen bundle has no Python interpreter to invoke, so the app cannot
#: spawn ``python -m vinakit`` to run a stage: ``sys.executable`` is the
#: bundle itself, and passing it ``-m vinakit`` just reaches this argument
#: parser. The bundle therefore re-executes itself with this flag, and
#: everything after it is handed to the ordinary CLI. Run from a normal
#: installation nothing uses this path, because there is a real interpreter.
PIPELINE_FLAG = "--vinakit-pipeline"


def main(argv: list[str] | None = None) -> int:
    """Open the desktop app, or run a pipeline stage inside a frozen bundle."""
    import argparse

    # Before anything that might log, which under pythonw is almost
    # everything.
    _ensure_std_streams()

    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments and arguments[0] == PIPELINE_FLAG:
        from vinakit.cli import main as cli_main

        return cli_main(arguments[1:])

    parser = argparse.ArgumentParser(
        prog="vinakit-app",
        description="Open the vinakit desktop application.",
    )
    parser.add_argument(
        "--workspace",
        type=Path,
        default=None,
        help="where runs are stored (default: ~/vinakit-runs)",
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8731)
    parser.add_argument(
        "--browser",
        action="store_true",
        help="open in the default web browser instead of a native window",
    )
    parser.add_argument(
        "--server-only",
        action="store_true",
        help="run the HTTP server without opening any window",
    )
    args = parser.parse_args(arguments)

    if args.server_only:
        from vinakit.app.server import serve

        serve(workspace=args.workspace, host=args.host, port=args.port)
        return 0

    # Absolute, not relative. PyInstaller runs this file as the frozen
    # bundle's __main__, with no package context, so a relative import
    # raises "attempted relative import with no known parent package" and
    # the app dies before its first window -- while the same file works
    # perfectly as a console-script entry point.
    from vinakit.app.window import launch

    return launch(
        workspace=args.workspace,
        host=args.host,
        port=args.port,
        open_browser=args.browser,
    )


if __name__ == "__main__":
    sys.exit(main())
