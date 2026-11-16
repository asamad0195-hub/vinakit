"""
Multi-interpreter support.

MODELLER ships a compiled extension built against a specific CPython
version, and its macOS installer binds itself to whichever Python was
current at install time. RDKit, Meeko and the rest of this toolkit's stack
frequently require a *newer* interpreter than the one MODELLER supports.

Rather than forcing the whole toolkit down to MODELLER's Python -- which
would mean giving up RDKit -- this module discovers an interpreter that can
import MODELLER and runs MODELLER work there as a subprocess. The main
process keeps the modern stack.

The same machinery is reused for any "run this snippet under another
interpreter" need.
"""

from __future__ import annotations

import glob
import json
import os
import shutil
import subprocess
import sys
import textwrap
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

LOG_NAME = "vinakit.interpreters"


@dataclass(frozen=True)
class Interpreter:
    """A Python interpreter on this machine, and what it can import."""

    executable: str
    version: str
    #: MODELLER version string if importable, else None.
    modeller: Optional[str] = None

    @property
    def is_current(self) -> bool:
        return os.path.realpath(self.executable) == os.path.realpath(
            sys.executable
        )


# ---------------------------------------------------------------------------
# Candidate discovery
# ---------------------------------------------------------------------------


def _candidate_executables() -> list[str]:
    """Plausible Python interpreters, most-likely-first, de-duplicated.

    MODELLER is commonly bound to the system Python (macOS) or to a
    distribution Python (Linux), so those are checked explicitly rather than
    relying on PATH order.
    """
    candidates: list[str] = [sys.executable]

    # Explicit, known locations first.
    explicit = [
        "/usr/bin/python3",  # macOS system / Linux distro python
        "/usr/local/bin/python3",
        "/opt/homebrew/bin/python3",
    ]

    # MODELLER's own installation sometimes ships a usable interpreter hint
    # in its lib directory name (e.g. .../lib/mac12arm64-gnu/python3.8/).
    for modlib in sorted(glob.glob("/Library/modeller-*/lib/*/python*")):
        ver = os.path.basename(modlib)  # "python3.8"
        for root in ("/usr/bin", "/usr/local/bin", "/opt/homebrew/bin"):
            explicit.append(f"{root}/{ver}")
        explicit.append(
            f"/Library/Frameworks/Python.framework/Versions/"
            f"{ver.replace('python', '')}/bin/python3"
        )

    # Versioned interpreters on PATH, newest-looking last so that the
    # explicit entries keep priority for MODELLER.
    for minor in range(8, 16):
        explicit.append(f"python3.{minor}")

    for name in explicit:
        path = shutil.which(name) if os.sep not in name else name
        if path and os.path.exists(path):
            candidates.append(path)

    # De-duplicate by realpath, preserving order.
    seen: set[str] = set()
    unique: list[str] = []
    for path in candidates:
        key = os.path.realpath(path)
        if key not in seen:
            seen.add(key)
            unique.append(path)
    return unique


_PROBE = textwrap.dedent(
    """
    import json, sys
    info = {"version": "%d.%d.%d" % sys.version_info[:3], "modeller": None}
    try:
        import modeller
        # Importing is not enough: the compiled extension is only loaded
        # when an Environ is constructed, and that is where an ABI or
        # licence problem shows up.
        modeller.Environ()
        info["modeller"] = getattr(modeller, "__version__", "unknown")
    except BaseException:
        pass
    print("VINAKIT_PROBE " + json.dumps(info))
    """
).strip()


def _probe(executable: str, timeout: float = 30.0) -> Optional[Interpreter]:
    """Ask one interpreter what it is and whether MODELLER works there."""
    try:
        proc = subprocess.run(
            [executable, "-I", "-c", _PROBE],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None

    for line in (proc.stdout or "").splitlines():
        if line.startswith("VINAKIT_PROBE "):
            try:
                data = json.loads(line[len("VINAKIT_PROBE ") :])
            except json.JSONDecodeError:
                return None
            return Interpreter(
                executable=executable,
                version=data.get("version", "?"),
                modeller=data.get("modeller"),
            )
    return None


@lru_cache(maxsize=1)
def discover_interpreters() -> tuple[Interpreter, ...]:
    """Probe every candidate interpreter once per process."""
    found: list[Interpreter] = []
    for exe in _candidate_executables():
        info = _probe(exe)
        if info is not None:
            found.append(info)
    return tuple(found)


@lru_cache(maxsize=1)
def find_modeller_interpreter() -> Optional[Interpreter]:
    """The best interpreter for running MODELLER, if any.

    Prefers the current interpreter -- if MODELLER happens to work here,
    there is no reason to pay subprocess costs.
    """
    interpreters = discover_interpreters()
    with_modeller = [i for i in interpreters if i.modeller]
    if not with_modeller:
        return None
    for interp in with_modeller:
        if interp.is_current:
            return interp
    return with_modeller[0]


# ---------------------------------------------------------------------------
# Running code under another interpreter
# ---------------------------------------------------------------------------


class BridgeError(RuntimeError):
    """A script run under another interpreter failed."""

    def __init__(self, message: str, *, stdout: str = "", stderr: str = ""):
        super().__init__(message)
        self.stdout = stdout
        self.stderr = stderr


#: Sentinel used to pass a JSON result back from the child interpreter.
#: MODELLER writes a great deal of unsolicited text to stdout, so the result
#: cannot simply be "whatever the child printed".
RESULT_SENTINEL = "VINAKIT_RESULT "


def run_script(
    interpreter: Interpreter | str,
    script: str,
    *,
    cwd: Optional[Path] = None,
    payload: Optional[dict[str, Any]] = None,
    timeout: float = 3600.0,
    env_extra: Optional[dict[str, str]] = None,
) -> tuple[dict[str, Any], str]:
    """Run `script` under `interpreter`, returning (result, combined_output).

    The script receives its arguments as a JSON string in the environment
    variable ``VINAKIT_PAYLOAD`` and is expected to print a line beginning
    with ``RESULT_SENTINEL`` followed by JSON. Anything else it prints is
    captured as log output.

    `-I` (isolated mode) is deliberately *not* used here: MODELLER needs its
    own site-packages and config on the path. The script is written to a file
    in `cwd` rather than passed with `-c` so that tracebacks carry real line
    numbers.
    """
    exe = (
        interpreter.executable
        if isinstance(interpreter, Interpreter)
        else interpreter
    )
    # Absolute paths throughout: the child runs with cwd=workdir, so a
    # relative script path would be resolved against workdir a second time.
    workdir = (Path(cwd) if cwd else Path.cwd()).resolve()
    workdir.mkdir(parents=True, exist_ok=True)
    script_path = workdir / "_vinakit_bridge.py"
    script_path.write_text(script)

    env = os.environ.copy()
    env["VINAKIT_PAYLOAD"] = json.dumps(payload or {})
    # Keep the child from inheriting our venv's site-packages, which would
    # shadow MODELLER's own modules with incompatible versions.
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)
    if env_extra:
        env.update(env_extra)

    try:
        proc = subprocess.run(
            [exe, str(script_path)],
            capture_output=True,
            text=True,
            cwd=str(workdir),
            env=env,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise BridgeError(
            f"{exe} timed out after {timeout:.0f}s"
        ) from exc

    combined = (proc.stdout or "") + (proc.stderr or "")

    if proc.returncode != 0:
        raise BridgeError(
            f"{exe} exited with status {proc.returncode}.\n"
            f"--- stderr tail ---\n" + "\n".join(
                (proc.stderr or "").splitlines()[-25:]
            ),
            stdout=proc.stdout or "",
            stderr=proc.stderr or "",
        )

    for line in (proc.stdout or "").splitlines():
        if line.startswith(RESULT_SENTINEL):
            try:
                return json.loads(line[len(RESULT_SENTINEL) :]), combined
            except json.JSONDecodeError as exc:
                raise BridgeError(
                    f"child interpreter returned malformed JSON: {exc}",
                    stdout=proc.stdout or "",
                    stderr=proc.stderr or "",
                ) from exc

    raise BridgeError(
        f"{exe} produced no result line. It may have failed silently.\n"
        f"--- output tail ---\n"
        + "\n".join(combined.splitlines()[-25:]),
        stdout=proc.stdout or "",
        stderr=proc.stderr or "",
    )


def describe_environment() -> str:
    """Multi-line summary of interpreters found, for the doctor report."""
    lines = ["Python interpreters discovered:"]
    for interp in discover_interpreters():
        marks = []
        if interp.is_current:
            marks.append("current")
        if interp.modeller:
            marks.append(f"modeller {interp.modeller}")
        suffix = f"  [{', '.join(marks)}]" if marks else ""
        lines.append(f"  {interp.version:8s} {interp.executable}{suffix}")

    modeller = find_modeller_interpreter()
    if modeller is None:
        lines.append(
            "\n  No interpreter with a working MODELLER was found. "
            "Gap modelling will be unavailable."
        )
    elif not modeller.is_current:
        lines.append(
            f"\n  MODELLER will run under {modeller.executable} "
            f"(Python {modeller.version}) via subprocess bridge, because the "
            f"current interpreter (Python "
            f"{'.'.join(str(v) for v in sys.version_info[:3])}) cannot "
            f"import it."
        )
    return "\n".join(lines)
