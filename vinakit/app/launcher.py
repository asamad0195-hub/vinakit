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


#: Argument that turns this executable into the pipeline CLI.
#:
#: A frozen bundle has no Python interpreter to invoke, so the app cannot
#: spawn ``python -m vinakit`` to run a stage: ``sys.executable`` is the
#: bundle itself, and passing it ``-m vinakit`` just reaches this argument
#: parser. The bundle therefore re-executes itself with this flag, and
#: everything after it is handed to the ordinary CLI. Run from a normal
#: installation nothing uses this path, because there is a real interpreter.
PIPELINE_FLAG = "--vinakit-pipeline"


def _ensure_std_streams() -> None:
    """Give the process usable output streams before anything logs.

    ``vinakit-app`` is a ``gui-scripts`` entry point, so on Windows it is
    linked against ``pythonw.exe`` and starts with no standard handles at
    all: ``sys.stdout`` and ``sys.stderr`` are ``None`` rather than closed
    files. Any library that reaches for them during setup then dies.
    uvicorn does, in its default log configuration --
    ``ColourizedFormatter.__init__`` calls ``sys.stdout.isatty()`` -- so
    the API thread raises while configuring logging, before it binds a
    port. The window then waits for a server that will never start, and
    exits without ever appearing.

    What made this invisible is the second half: ``print`` with
    ``sys.stdout`` set to ``None`` is a silent no-op, so the launcher's own
    "the vinakit API did not start" message could not reach the one person
    who needed it. Double-clicking the shortcut did nothing at all, with no
    window, no error and no output anywhere.

    So the streams are repaired here rather than by handing uvicorn
    ``log_config=None``. uvicorn is the library that happened to touch
    ``sys.stdout`` first, not the only one that will; pywebview writes
    there too. A log file is preferred over ``os.devnull`` so that a
    failure in a windowed process leaves a trail instead of vanishing the
    way this one did, and devnull is the fallback only when no file can be
    opened.

    It is a no-op wherever the streams already exist, which is every
    console invocation, ``python -m vinakit app`` included.
    """
    if sys.stdout is not None and sys.stderr is not None:
        return

    stream = None
    try:
        directory = Path.home() / "vinakit-runs"
        directory.mkdir(parents=True, exist_ok=True)
        # Line buffered, so a crash does not take the explanation with it.
        stream = open(
            directory / "app.log", "a", encoding="utf-8", buffering=1
        )
    except OSError:
        try:
            stream = open(os.devnull, "w", encoding="utf-8")
        except OSError:
            # Nothing can be opened. Leaving the streams as None is still
            # better than refusing to start.
            return

    if sys.stdout is None:
        sys.stdout = stream
    if sys.stderr is None:
        sys.stderr = stream


def main(argv: list[str] | None = None) -> int:
    """Open the desktop app, or run a pipeline stage inside a frozen bundle."""
    _ensure_std_streams()
    import argparse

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
