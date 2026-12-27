"""
What machine is this, really?

Two questions that look like one
--------------------------------

"What architecture am I on" has two answers on an ARM machine running x86
code, and the toolkit needs both. ``platform.machine()` answers only the
second one -- the architecture of the *process* -- because it reads what
the operating system tells the running binary, and the whole point of an
emulator is to tell an x86 binary that it is on an x86 machine.

That gap is not academic here:

- On Windows ARM64, the entire scientific stack runs emulated, because
  RDKit publishes no ``win_arm64`` wheel and conda-forge has no RDKit for
  ``win-arm64`` either. An x64 Python on such a machine reports ``AMD64``
  and looks exactly like a desktop PC, so nobody learns why their screen
  takes three times as long -- or that installing "proper" ARM64 Python
  would make the stack impossible to install rather than faster.
- On Apple silicon the same confusion decides whether an install has a
  deadline attached, since Apple retires general-purpose Rosetta with
  macOS 28.

So this module reports the host CPU, the architecture the current Python
was built for, and whether there is an emulator in between.

How the host is found, per platform
-----------------------------------

**Windows.** When a 32-bit or x64 process runs on a machine with a wider or
different native architecture, Windows rewrites ``PROCESSOR_ARCHITECTURE``
to the emulated one and puts the real one in ``PROCESSOR_ARCHITEW6432``.
Reading the second and falling back to the first is the documented way to
see through it, and it costs nothing -- both are plain environment
variables.

**macOS.** ``sysctl.proc_translated`` is 1 in a process running under
Rosetta 2. ``platform.machine()`` is translated along with everything else,
so a sysctl is the only honest source.

**Linux.** No mainstream emulation layer of this kind, so what Python
reports is taken at face value.
"""

from __future__ import annotations

import os
import platform
import subprocess
import sys
from dataclasses import dataclass, asdict
from typing import Any, Optional

#: Spellings seen across platforms, mapped to the names used here.
_NORMALISE = {
    "amd64": "x86_64",
    "x86_64": "x86_64",
    "x64": "x86_64",
    "i386": "x86",
    "i686": "x86",
    "x86": "x86",
    "arm64": "arm64",
    "aarch64": "arm64",
    "armv8": "arm64",
    "arm64ec": "arm64",
}


def normalise_arch(value: str) -> str:
    """Fold a platform's spelling of an architecture onto one name."""
    return _NORMALISE.get(value.strip().lower(), value.strip().lower())


def windows_host_arch(environ: dict[str, str]) -> str:
    """The real CPU of a Windows machine, seen from a possibly emulated process.

    Taken as a pure function of the environment so it can be tested from
    any platform. Windows sets ``PROCESSOR_ARCHITEW6432`` only when the
    process architecture differs from the machine's, which makes it the
    more specific answer whenever it is present.
    """
    for name in ("PROCESSOR_ARCHITEW6432", "PROCESSOR_ARCHITECTURE"):
        value = environ.get(name)
        if value:
            return normalise_arch(value)
    return ""


def _macos_translated() -> bool:
    """Whether this process is running under Rosetta 2."""
    try:
        result = subprocess.run(
            ["sysctl", "-n", "sysctl.proc_translated"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.stdout.strip() == "1"


@dataclass
class Host:
    """The machine, the interpreter, and whether they agree."""

    system: str
    #: The real CPU.
    host_arch: str
    #: The architecture this Python was built for.
    python_arch: str
    #: True when the two differ, i.e. Python is running under emulation.
    emulated: bool = False
    #: Human name of the translation layer, when there is one.
    emulator: str = ""
    #: Whether the full scientific stack can be installed natively here.
    native_stack: bool = True
    #: Why not, when it cannot.
    native_stack_note: str = ""

    @property
    def label(self) -> str:
        """One line for a report."""
        base = f"{self.system} {self.host_arch}"
        if self.emulated:
            return f"{base}, running {self.python_arch} Python under {self.emulator}"
        return f"{base}, native {self.python_arch} Python"

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["label"] = self.label
        return data


def detect(environ: Optional[dict[str, str]] = None) -> Host:
    """Describe the machine this is running on."""
    environ = dict(os.environ if environ is None else environ)
    system = platform.system()
    python_arch = normalise_arch(platform.machine())

    if system == "Windows":
        host_arch = windows_host_arch(environ) or python_arch
        emulated = host_arch != python_arch
        host = Host(
            system=system,
            host_arch=host_arch,
            python_arch=python_arch,
            emulated=emulated,
            emulator="Windows x64 emulation" if emulated else "",
        )
        if host_arch == "arm64":
            # Stated as a fact about the package ecosystem rather than a
            # guess: RDKit's Windows wheels are win_amd64 only, and
            # conda-forge's win-arm64 channel carries no RDKit, Open Babel,
            # gemmi or pandas. An ARM64-native Python here cannot install
            # the stack at all, so emulation is not the slow option, it is
            # the only one.
            host.native_stack = False
            host.native_stack_note = (
                "RDKit publishes no win_arm64 wheel and conda-forge has no "
                "RDKit for win-arm64, so the stack cannot be installed "
                "against an ARM64-native Python on Windows. Use an x64 "
                "Python: it runs under Windows' built-in x64 emulation, "
                "which Microsoft supports going forward -- unlike Rosetta "
                "on macOS, there is no retirement date to plan around."
            )
        return host

    if system == "Darwin":
        translated = _macos_translated()
        host_arch = "arm64" if translated else python_arch
        return Host(
            system=system,
            host_arch=host_arch,
            python_arch=python_arch,
            emulated=translated,
            emulator="Rosetta 2" if translated else "",
            native_stack=True,
            native_stack_note="",
        )

    return Host(system=system, host_arch=python_arch, python_arch=python_arch)


def advisory(host: Optional[Host] = None) -> str:
    """A note to show the user about this machine, or '' when there is none.

    Returns empty on an ordinary native machine, so callers can print it
    unconditionally without adding noise to the common case.
    """
    host = host or detect()

    if host.system == "Darwin" and host.emulated:
        return (
            "This Python is running under Rosetta 2 on Apple silicon. It "
            "works, but Apple retires general-purpose Rosetta with macOS "
            "28, so this install has an expiry date. An arm64 Python with "
            "conda-forge packages (including a native arm64 Vina) avoids "
            "it entirely."
        )

    if host.system == "Windows" and host.host_arch == "arm64":
        if host.emulated:
            return (
                "This is an ARM64 Windows machine running x64 Python under "
                "emulation. That is the supported arrangement and the only "
                "one that works: RDKit has no ARM64 Windows build. Expect "
                "docking to be slower than the same hardware would manage "
                "natively; correctness is unaffected, and Microsoft's x64 "
                "emulation has no announced end date."
            )
        return (
            "This is an ARM64-native Python on an ARM64 Windows machine. "
            + host.native_stack_note
        )

    return ""


def main() -> int:
    """``python -m vinakit.hostinfo`` -- useful when diagnosing by email."""
    host = detect()
    print(host.label)
    print(f"  python   : {sys.version.split()[0]} ({host.python_arch})")
    print(f"  host CPU : {host.host_arch}")
    print(f"  emulated : {'yes, ' + host.emulator if host.emulated else 'no'}")
    note = advisory(host)
    if note:
        print()
        for line in note.split(". "):
            if line:
                print(f"  {line.rstrip('.')}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
