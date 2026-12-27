"""
Fetch the AutoDock Vina binary for this platform.

Vina is the one dependency with no single cross-platform install. The
conda-forge package covers macOS and Linux but not Windows; Homebrew covers
macOS only; the project's own GitHub releases cover all three. This script
takes the release asset that matches the running platform and puts it next
to the active interpreter, which is where :mod:`vinakit.app.jobs` looks and
what a virtualenv already has on PATH.

    python packaging/install_vina.py
    python packaging/install_vina.py --version 1.2.5 --dest ~/bin

Nothing here is required: if Vina is already on PATH, the toolkit uses it.
``vinakit doctor`` reports which copy was found.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import platform
import stat
import subprocess
import sys
import sysconfig
import urllib.request
from pathlib import Path

#: The release this script defaults to. Pinned rather than tracking
#: "latest": Vina's scoring function has changed between minor versions, so
#: silently upgrading the binary under a user would change their scores
#: without changing anything they can see.
DEFAULT_VERSION = "1.2.5"

#: Set by --allow-rosetta. A module-level flag rather than an argument
#: threaded through, because asset_for_platform() is the one place that
#: knows the platform and it is called from one place.
ALLOW_ROSETTA = False

RELEASE_URL = (
    "https://github.com/ccsb-scripps/AutoDock-Vina/releases/download/"
    "v{version}/{asset}"
)


def _macos_is_apple_silicon() -> bool:
    """Whether this Mac has an ARM CPU, regardless of how Python was built.

    ``hw.optional.arm64`` is reported by the kernel and is not rewritten
    for translated processes, so it is true under Rosetta as well as
    natively. The sysctl is missing on Intel Macs and on old macOS, where
    the fallback to platform.machine() is correct anyway.
    """
    if platform.machine().strip().lower() in {"arm64", "aarch64"}:
        return True
    try:
        result = subprocess.run(
            ["sysctl", "-n", "hw.optional.arm64"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.stdout.strip() == "1"


def _windows_host_arch() -> str:
    """The real CPU of a Windows machine, seeing through x64 emulation.

    Deliberately duplicated from ``vinakit.hostinfo`` in a dozen lines
    rather than imported. This script's whole purpose is to run *before*
    the toolkit is usable -- it is pointed at by the install instructions
    and uses nothing but the standard library -- so importing vinakit here
    would make the installer fail exactly when it is most needed.

    Windows rewrites PROCESSOR_ARCHITECTURE to the emulated architecture
    for a translated process and puts the machine's real one in
    PROCESSOR_ARCHITEW6432, so the second is checked first.
    """
    for name in ("PROCESSOR_ARCHITEW6432", "PROCESSOR_ARCHITECTURE"):
        value = os.environ.get(name, "").strip().lower()
        if value:
            return {"amd64": "x86_64", "arm64": "arm64", "x86": "x86"}.get(
                value, value
            )
    return platform.machine().strip().lower()


def asset_for_platform(version: str) -> tuple[str, str]:
    """Return ``(asset_name, local_name)`` for the running platform."""
    system = platform.system()
    machine = platform.machine().lower()

    if system == "Darwin":
        # machine alone is not enough. Under Rosetta, platform.machine()
        # reports x86_64 -- the architecture of this process, not of the
        # Mac -- so a user who is *already* running a translated Python,
        # which is exactly the person this check exists for, would sail
        # past it and be handed another Rosetta-dependent binary.
        if _macos_is_apple_silicon() and not ALLOW_ROSETTA:
            # Refused, not quietly installed.
            #
            # The GitHub release publishes one macOS build and it is
            # x86_64, so on Apple silicon it can only run under Rosetta 2.
            # Apple has said Rosetta stays through macOS 27 and that
            # general-purpose translation ends with macOS 28, after which
            # only a subset for old games remains. Installing an
            # x86_64 binary here would work today and stop working on an OS
            # update, which is the worst failure to hand someone: it does
            # not look like a problem until the day it does.
            #
            # conda-forge builds Vina natively for osx-arm64 -- the CLI
            # binary and the Python bindings, both real arm64 Mach-O --
            # so there is a correct answer to point at rather than a
            # trade-off to explain.
            raise SystemExit(
                "This is Apple silicon, and the only published macOS build "
                "of Vina is x86_64, which needs Rosetta 2.\n"
                "\n"
                "Apple ends general-purpose Rosetta with macOS 28, so a "
                "binary installed that way would stop working on an OS "
                "update. Install the native arm64 build instead:\n"
                "\n"
                "    conda install -c conda-forge vina\n"
                "\n"
                "That gives a real arm64 `vina` executable and the Python "
                "bindings, and needs no Rosetta. If you want the x86_64 "
                "binary anyway, re-run with --allow-rosetta."
            )
        return f"vina_{version}_mac_x86_64", "vina"
    if system == "Linux":
        if machine not in {"x86_64", "amd64"}:
            raise SystemExit(
                f"No published Vina binary for Linux {machine}. Install it "
                "with conda: conda install -c conda-forge autodock-vina"
            )
        return f"vina_{version}_linux_x86_64", "vina"
    if system == "Windows":
        if _windows_host_arch() == "arm64":
            # Installed, not refused -- the opposite of the macOS case
            # above, and for a reason worth stating.
            #
            # The published Windows binary is PE machine 0x8664, x86-64,
            # and there is no ARM64 Windows build of Vina anywhere: not
            # from the project, and not from conda-forge, whose win-arm64
            # channel carries neither Vina nor Boost. So emulation is the
            # only route rather than the lazy one. It is also a route with
            # no end date: Microsoft's x64 emulation on ARM is current
            # strategy, where Apple has announced Rosetta's retirement.
            # Refusing here would block the only thing that works.
            print(
                "note: this is an ARM64 Windows machine. Vina publishes no\n"
                "      ARM64 build, so the x86-64 binary is being installed\n"
                "      and will run under Windows' x64 emulation. That is\n"
                "      expected here and is the supported arrangement -- the\n"
                "      rest of the stack (RDKit especially) is emulated too.\n"
                "      Docking will be slower than native; results are\n"
                "      unaffected.\n"
            )
        return f"vina_{version}_win.exe", "vina.exe"

    raise SystemExit(f"Unsupported platform: {system}")


def default_destination() -> Path:
    """The directory the toolkit already searches for binaries."""
    scripts = sysconfig.get_path("scripts")
    if scripts and os.path.isdir(scripts):
        return Path(scripts)
    return Path(sys.executable).parent


def download(url: str, target: Path) -> None:
    print(f"fetching {url}")
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(target.suffix + ".part")

    with urllib.request.urlopen(url, timeout=120) as response:
        if response.status != 200:
            raise SystemExit(f"download failed: HTTP {response.status}")
        digest = hashlib.sha256()
        size = 0
        with temporary.open("wb") as handle:
            while True:
                chunk = response.read(1 << 16)
                if not chunk:
                    break
                digest.update(chunk)
                size += len(chunk)
                handle.write(chunk)

    # A truncated download that still exits 0 would install a binary that
    # fails at the first dock with a confusing error, so check for something
    # implausibly small before putting it in place.
    if size < 500_000:
        temporary.unlink(missing_ok=True)
        raise SystemExit(
            f"downloaded only {size} bytes, which is not a Vina binary. "
            "The release asset may have been renamed."
        )

    temporary.replace(target)
    print(f"  {size / 1e6:.1f} MB, sha256 {digest.hexdigest()[:16]}…")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", default=DEFAULT_VERSION)
    parser.add_argument(
        "--dest",
        type=Path,
        default=None,
        help="where to install (default: this interpreter's scripts directory)",
    )
    parser.add_argument(
        "--allow-rosetta",
        action="store_true",
        help="on Apple silicon, install the x86_64 binary anyway; it needs "
             "Rosetta 2, which Apple retires with macOS 28",
    )
    args = parser.parse_args(argv)

    global ALLOW_ROSETTA
    ALLOW_ROSETTA = args.allow_rosetta

    asset, local_name = asset_for_platform(args.version)
    destination = (args.dest or default_destination()).expanduser() / local_name

    download(RELEASE_URL.format(version=args.version, asset=asset), destination)

    if platform.system() != "Windows":
        destination.chmod(destination.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP)

    print(f"installed {destination}")
    print("check it with: vinakit doctor")
    return 0


if __name__ == "__main__":
    sys.exit(main())
