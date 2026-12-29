"""Finding Node, and knowing whether the built app is out of date.

The browser app is React compiled to a bundle under ``app/static``. The
bundle is committed, because an installed copy must work without Node;
the source it is built from lives in ``frontend/`` and is not shipped.

Two things went wrong with that arrangement, both silent.

Node was installed inside the conda environment rather than on PATH, so
``npm run build`` from an ordinary shell reported "command not found" --
and the obvious conclusion, that the machine has no Node, was wrong.
The interpreter running vinakit is in that same environment, so the
first place to look is beside ``sys.executable``: the same reasoning
``deps.find_vina`` uses for a GUI's cut-down PATH.

Worse, nothing noticed when the bundle was older than the source. A
change to the UI appeared to do nothing, the page looked fine, and the
only evidence was a file timestamp nobody had reason to read. An edit
that silently does not ship is a bad way to spend an afternoon, so
staleness is reported by `vinakit doctor`, by the app as it starts, and
by the test suite, which fails rather than warns.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .logging_setup import get_logger

log = get_logger(__name__)

#: Files whose timestamps decide whether the bundle is current. The lock
#: file counts: a dependency bump changes the output without touching a
#: line of our own source.
SOURCE_GLOBS = ("src/**/*", "index.html", "package.json", "package-lock.json",
                "vite.config.js", "vite.config.ts", "tailwind.config.js",
                "postcss.config.js")

FRESH = "fresh"
STALE = "stale"
MISSING = "missing"
NO_SOURCE = "no-source"


def _candidate_dirs(*, windows: Optional[bool] = None) -> list[Path]:
    """Where Node lives when it is not on PATH.

    The environment's own bin directory comes first: vinakit is running
    from it, so a Node installed alongside this interpreter is the one
    that belongs to this project.

    `windows` is an explicit override so the other platform's branch can
    be exercised from here. Patching os.name instead would reach
    pathlib, which then refuses to build a path at all.
    """
    if windows is None:
        windows = os.name == "nt"
    here = Path(sys.executable).parent
    dirs = [here]
    if windows:
        # On Windows the interpreter sits at <env>\python.exe, so its
        # own directory is the environment root, and the shims live in
        # <env>\Scripts. A conda-installed node.exe lands in the root
        # and npm.cmd in Scripts, so both have to be searched.
        dirs.append(here / "Scripts")
        for variable in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
            base = os.environ.get(variable, "").strip()
            if base:
                dirs.append(Path(base) / "nodejs")
        return dirs
    dirs += [
        Path("/opt/homebrew/bin"),
        Path("/usr/local/bin"),
        Path("/opt/local/bin"),
        Path("/usr/bin"),
        Path.home() / ".local" / "bin",
    ]
    # nvm keeps each version in its own directory and puts none of them
    # anywhere predictable; the newest is the best guess.
    nvm = Path.home() / ".nvm" / "versions" / "node"
    if nvm.is_dir():
        versions = sorted(
            (p for p in nvm.iterdir() if (p / "bin").is_dir()),
            key=lambda p: p.name, reverse=True,
        )
        dirs += [p / "bin" for p in versions]
    return dirs


def executable_names(
    name: str, *, windows: Optional[bool] = None
) -> "list[str]":
    """The filenames that would actually run, on this platform.

    Windows has no execute bit, so os.access(X_OK) tells you only that a
    file exists: an extensionless file called "node" would be accepted
    and then fail to start, because CreateProcess runs .exe, .cmd and
    .bat and nothing else. npm in particular is a .cmd shim, so the
    extensions are not optional -- and they are tried before anything
    else, since a stray data file named "npm" must never outrank
    npm.cmd.
    """
    if windows is None:
        windows = os.name == "nt"
    if not windows:
        return [name]
    # PATHEXT is semicolon-separated on Windows always; os.pathsep is
    # the right separator only when this is running there, which it may
    # not be -- the Windows branch is exercised from macOS and Linux.
    extensions = [
        ext.strip() for ext in os.environ.get(
            "PATHEXT", ".COM;.EXE;.BAT;.CMD"
        ).split(";") if ext.strip()
    ]
    preferred = [".EXE", ".CMD", ".BAT", ".COM"]
    ordered = [e for e in preferred if e in {x.upper() for x in extensions}]
    ordered += [e.upper() for e in extensions if e.upper() not in preferred]
    return [f"{name}{ext.lower()}" for ext in ordered]


def find_executable(name: str) -> Optional[Path]:
    """Locate a Node-family executable: PATH first, then where it hides."""
    names = executable_names(name)
    for candidate in names:
        found = shutil.which(candidate)
        if found:
            return Path(found)
    for directory in _candidate_dirs():
        for candidate in names:
            path = directory / candidate
            if path.is_file() and os.access(path, os.X_OK):
                return path
    return None


def find_node() -> Optional[Path]:
    return find_executable("node")


def find_npm() -> Optional[Path]:
    return find_executable("npm")


def node_version() -> Optional[str]:
    node = find_node()
    if node is None:
        return None
    try:
        out = subprocess.run(
            [str(node), "--version"], capture_output=True, text=True, timeout=20
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() or None


# -- where things are -------------------------------------------------------


def repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def source_dir() -> Optional[Path]:
    """The frontend sources, when this is a checkout rather than an install."""
    candidate = repo_root() / "frontend"
    return candidate if (candidate / "package.json").is_file() else None


def bundle_dir() -> Path:
    return Path(__file__).resolve().parent / "app" / "static"


def _newest(paths) -> float:
    newest = 0.0
    for path in paths:
        try:
            if path.is_file():
                newest = max(newest, path.stat().st_mtime)
        except OSError:
            continue
    return newest


def _source_mtime(source: Path) -> float:
    newest = 0.0
    for pattern in SOURCE_GLOBS:
        newest = max(newest, _newest(source.glob(pattern)))
    return newest


def _bundle_mtime(bundle: Path) -> float:
    files = list(bundle.glob("assets/*")) + [bundle / "index.html"]
    return _newest(files)


@dataclass
class BundleStatus:
    """Whether the served app matches the source it was built from."""

    state: str
    detail: str
    source: Optional[Path] = None
    bundle: Optional[Path] = None
    newest_source: Optional[Path] = None

    @property
    def ok(self) -> bool:
        # NO_SOURCE is fine: an installed copy has no frontend to be
        # out of date with, and nothing to rebuild from.
        return self.state in {FRESH, NO_SOURCE}

    @property
    def should_report(self) -> bool:
        return self.state in {STALE, MISSING}


def bundle_status() -> BundleStatus:
    """Compare the built app against the sources, by timestamp."""
    bundle = bundle_dir()
    source = source_dir()

    if source is None:
        return BundleStatus(
            NO_SOURCE,
            "installed copy: the built app is all there is, and there is "
            "nothing to rebuild it from",
            bundle=bundle,
        )

    built = _bundle_mtime(bundle)
    if built <= 0:
        return BundleStatus(
            MISSING,
            "the browser app has not been built. Run: vinakit build-app",
            source=source, bundle=bundle,
        )

    latest = _source_mtime(source)
    if latest > built:
        newest_file = None
        for pattern in SOURCE_GLOBS:
            for path in source.glob(pattern):
                try:
                    if path.is_file() and path.stat().st_mtime == latest:
                        newest_file = path
                        break
                except OSError:
                    continue
            if newest_file is not None:
                break
        gap = latest - built
        return BundleStatus(
            STALE,
            f"the browser app is {_ago(gap)} older than its source, so "
            f"UI changes are not in the running app. Run: vinakit build-app",
            source=source, bundle=bundle, newest_source=newest_file,
        )

    return BundleStatus(
        FRESH, "the browser app is current with its source",
        source=source, bundle=bundle,
    )


def _ago(seconds: float) -> str:
    if seconds < 90:
        return f"{int(seconds)}s"
    if seconds < 5400:
        return f"{int(seconds // 60)}m"
    if seconds < 172800:
        return f"{int(seconds // 3600)}h"
    return f"{int(seconds // 86400)}d"


# -- building ---------------------------------------------------------------


class BuildError(RuntimeError):
    """The browser app could not be built."""


def build(*, install: Optional[bool] = None, timeout: int = 900) -> Path:
    """Build the browser app, finding Node wherever it is.

    `install` forces `npm install` on or off; by default it runs only
    when node_modules is absent.
    """
    source = source_dir()
    if source is None:
        raise BuildError(
            "no frontend/ directory here, so there is nothing to build. "
            "This is an installed copy of vinakit, which ships the built "
            "app; building needs a checkout of the repository."
        )

    npm = find_npm()
    node = find_node()
    if npm is None or node is None:
        raise BuildError(
            "Node and npm are needed to build the browser app and were "
            "not found on PATH or in the usual places, including this "
            f"environment's own bin directory ({Path(sys.executable).parent}). "
            "Install Node 18 or newer, or into this environment with: "
            "conda install -c conda-forge nodejs"
        )

    # npm shells out to node, so the directory holding node has to be on
    # PATH for the child even when npm was found by absolute path.
    env = dict(os.environ)
    env["PATH"] = os.pathsep.join([str(node.parent), env.get("PATH", "")])

    if install is None:
        install = not (source / "node_modules").is_dir()

    if install:
        log.info("installing frontend dependencies with %s", npm)
        _run([str(npm), "install"], source, env, timeout)

    log.info("building the browser app with %s (%s)", npm, node_version() or "?")
    _run([str(npm), "run", "build"], source, env, timeout)

    status = bundle_status()
    if status.state == STALE:
        # The build reported success but the output is still older than
        # the source: say so rather than let it pass as a good build.
        raise BuildError(
            "the build finished but the bundle is still older than the "
            f"source ({status.detail})"
        )
    return bundle_dir()


def _run(command: list, cwd: Path, env: dict, timeout: int) -> None:
    try:
        result = subprocess.run(
            command, cwd=str(cwd), env=env, capture_output=True,
            text=True, timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise BuildError(
            f"{' '.join(command)} did not finish within {timeout}s"
        ) from exc
    except OSError as exc:
        raise BuildError(f"could not run {' '.join(command)}: {exc}") from exc

    if result.returncode != 0:
        tail = (result.stderr or result.stdout or "").strip().splitlines()
        raise BuildError(
            f"{' '.join(command)} failed ({result.returncode}):\n"
            + "\n".join(f"  {line}" for line in tail[-15:])
        )
