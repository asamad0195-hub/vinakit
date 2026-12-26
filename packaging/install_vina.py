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
import sys
import sysconfig
import urllib.request
from pathlib import Path

#: The release this script defaults to. Pinned rather than tracking
#: "latest": Vina's scoring function has changed between minor versions, so
#: silently upgrading the binary under a user would change their scores
#: without changing anything they can see.
DEFAULT_VERSION = "1.2.5"

RELEASE_URL = (
    "https://github.com/ccsb-scripps/AutoDock-Vina/releases/download/"
    "v{version}/{asset}"
)


def asset_for_platform(version: str) -> tuple[str, str]:
    """Return ``(asset_name, local_name)`` for the running platform."""
    system = platform.system()
    machine = platform.machine().lower()

    if system == "Darwin":
        # The release publishes one macOS build. On Apple silicon it runs
        # under Rosetta 2, which is installed on essentially every such
        # machine; if it is not, macOS prompts for it on first launch.
        return f"vina_{version}_mac_x86_64", "vina"
    if system == "Linux":
        if machine not in {"x86_64", "amd64"}:
            raise SystemExit(
                f"No published Vina binary for Linux {machine}. Install it "
                "with conda: conda install -c conda-forge autodock-vina"
            )
        return f"vina_{version}_linux_x86_64", "vina"
    if system == "Windows":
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
    args = parser.parse_args(argv)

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
