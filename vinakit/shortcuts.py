"""
Launchers: the application list, and the desktop.

An installed toolkit that can only be started by remembering a command in
an activated environment is not really installed, and activation is the
part people forget. Every launcher here runs the ``vinakit-app`` entry
point from the environment it was installed into, by absolute path, so
nothing has to be activated first and nothing depends on PATH.

Each platform wants a different thing:

* **macOS** has no shortcut files. An entry in Launchpad and the
  Applications folder is a real bundle, so one is written: a directory with
  an Info.plist and a shell script, which is all a bundle has to be. It
  goes in ~/Applications when /Applications is not writable, which is the
  normal case on a managed machine.
* **Windows** wants a .lnk, which is a binary format with no command-line
  tool to make one; the Shell COM object is the supported way and is
  present on every Windows install. One goes in the Start Menu, so the app
  appears in the app list and in search, and one on the desktop.
* **Linux** wants a .desktop file in ~/.local/share/applications, and the
  same file on the desktop, marked executable and trusted.

Nothing here needs administrator rights, and nothing is written outside the
user's own home except the macOS bundle when /Applications happens to be
writable.
"""

from __future__ import annotations

import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Optional

from .logging_setup import get_logger

log = get_logger(__name__)

APP_NAME = "vinakit"
DISPLAY_NAME = "vinakit"
DESCRIPTION = "Molecular docking and virtual screening"


def _steps_result(steps: list[tuple[str, bool, str]], error: str = "") -> dict:
    return {
        "ok": all(ok for _, ok, _ in steps) and not error,
        "error": error,
        "steps": [{"what": what, "ok": ok, "detail": detail} for what, ok, detail in steps],
    }


def launcher_command() -> Optional[Path]:
    """The ``vinakit-app`` executable belonging to this interpreter.

    Finding it by absolute path rather than through PATH is what lets a
    shortcut work without the environment being activated.

    Where to look differs by platform, and not in the way "beside the
    interpreter" suggests. On Linux and macOS the interpreter and the
    console scripts share ``bin``, so the interpreter's own directory is
    the answer. On Windows ``python.exe`` sits at the root of the
    environment while console scripts go to ``Scripts``, one level down,
    so the interpreter's directory holds no launcher at all. Looking only
    there found nothing on Windows and then blamed the user for not
    installing the app extra they had in fact installed.
    """
    directory = Path(sys.executable).resolve().parent
    if os.name == "nt":
        directories = (directory / "Scripts", directory)
        names = ("vinakit-app.exe", "vinakit-app")
    else:
        directories = (directory,)
        names = ("vinakit-app",)
    for where in directories:
        for name in names:
            candidate = where / name
            if candidate.is_file():
                return candidate
    # A --user or otherwise unusual install may have put it on PATH only.
    found = shutil.which("vinakit-app")
    return Path(found) if found else None


def icon_path(suffix: str) -> Optional[Path]:
    """The packaged icon of a given kind, if this checkout carries one."""
    candidate = Path(__file__).resolve().parent.parent / "packaging" / "icons" / f"{APP_NAME}{suffix}"
    return candidate if candidate.is_file() else None


# ---------------------------------------------------------------------------
# macOS
# ---------------------------------------------------------------------------


def _macos_bundle_locations() -> tuple[Path, Path]:
    """Everywhere a bundle of ours could be, system folder first.

    `_macos_applications_dir` picks one of these to write into depending
    on whether /Applications is writable, and that answer can differ
    between the run that installed and the run that removes. So removal
    sweeps both rather than trusting today's answer.

    Removal goes through here rather than naming /Applications outright,
    and that is the point of the function. A literal path cannot be
    redirected: the test that exercised removal redirected
    `_macos_applications_dir` and `Path.home()`, which looked like enough,
    while `remove()` walked past both and deleted the real installed app
    from the machine running the tests. It passed every time, because a
    test that uninstalls the application it is testing has nothing left to
    complain about.
    """
    return Path("/Applications"), Path.home() / "Applications"


def _macos_applications_dir() -> Path:
    system, user = _macos_bundle_locations()
    if os.access(system, os.W_OK):
        return system
    user.mkdir(parents=True, exist_ok=True)
    return user


LSREGISTER = (
    "/System/Library/Frameworks/CoreServices.framework/Frameworks"
    "/LaunchServices.framework/Support/lsregister"
)


def _register_with_launch_services(bundle: Path) -> tuple[str, bool, str]:
    """Tell macOS the bundle exists.

    Writing a valid .app is not enough to make it appear. macOS finds
    applications through the Launch Services database, which is updated
    when something is installed the usual way -- dragged in, or unpacked
    by an installer. A bundle created in place by a script is not
    announced to anyone, so it can sit in /Applications complete and
    correct while Spotlight, Launchpad and the Applications list in
    Finder all fail to show it. Opening it by full path works, which
    makes the failure look like the bundle is fine and the user is
    mistaken.

    lsregister is the supported way to register one. It ships with
    macOS at a path that has been stable for many releases, but it is
    not a public API, so a missing or changed binary is reported and
    not treated as a failure: the bundle is still there, and the system
    will index it on its own eventually.
    """
    tool = Path(LSREGISTER)
    if not tool.exists():
        return (
            "could not announce it to macOS: lsregister is not at the "
            "expected path, so it may take a while to appear in Launchpad",
            True,
            str(tool),
        )
    try:
        finished = subprocess.run(
            [str(tool), "-f", str(bundle)],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as error:
        return ("could not announce it to macOS", True, str(error))
    if finished.returncode != 0:
        detail = (finished.stderr or finished.stdout or "").strip()
        return ("could not announce it to macOS", True, detail[:200])
    return ("announced it to macOS, so it shows in Launchpad and Spotlight", True, "")


def _create_macos(command: Path, desktop: bool) -> dict:
    steps: list[tuple[str, bool, str]] = []
    bundle = _macos_applications_dir() / f"{APP_NAME}.app"

    # Built beside the installed bundle and swapped in at the end, rather
    # than deleting the installed one and writing where it stood. Anything
    # that went wrong in between -- a full disk, a permission, an
    # interrupt -- used to leave the machine with no application at all,
    # and reinstalling is the one moment you can least afford that.
    staging = bundle.with_name(f".{APP_NAME}.app.new")
    previous = bundle.with_name(f".{APP_NAME}.app.old")

    try:
        for leftover in (staging, previous):
            if leftover.exists():
                shutil.rmtree(leftover)
        contents = staging / "Contents"
        macos = contents / "MacOS"
        resources = contents / "Resources"
        macos.mkdir(parents=True)
        resources.mkdir(parents=True)

        # The executable is a shell script rather than a symlink to the entry
        # point: a symlink would make macOS treat the bundle as the target
        # binary's, which gives the app Python's name and icon in the Dock.
        runner = macos / APP_NAME
        runner.write_text(
            "#!/bin/sh\n"
            "# Written by `vinakit shortcut`. Runs the app from the\n"
            "# environment it was installed into, with no activation.\n"
            f'exec "{command}" "$@"\n'
        )
        runner.chmod(0o755)

        info = {
            "CFBundleName": DISPLAY_NAME,
            "CFBundleDisplayName": DISPLAY_NAME,
            "CFBundleExecutable": APP_NAME,
            "CFBundleIdentifier": "org.vinakit.app",
            "CFBundlePackageType": "APPL",
            "CFBundleInfoDictionaryVersion": "6.0",
            "CFBundleShortVersionString": _version(),
            "NSHighResolutionCapable": True,
            # It opens a window of its own and should not take over the
            # screen or appear as a background agent.
            "LSUIElement": False,
            "LSMinimumSystemVersion": "11.0",
        }
        icon = icon_path(".icns")
        if icon:
            shutil.copy2(icon, resources / f"{APP_NAME}.icns")
            info["CFBundleIconFile"] = f"{APP_NAME}.icns"
        (contents / "Info.plist").write_bytes(plistlib.dumps(info))

        # Two renames within one directory: the window in which no bundle
        # exists is the gap between them. If the second fails the first is
        # undone, so the worst case is the old application, not none.
        if bundle.exists():
            bundle.rename(previous)
        try:
            staging.rename(bundle)
        except OSError:
            if previous.exists() and not bundle.exists():
                previous.rename(bundle)
            raise
        if previous.exists():
            shutil.rmtree(previous, ignore_errors=True)

        steps.append((f"added {bundle} to the application list", True, ""))
        steps.append(_register_with_launch_services(bundle))
        if not icon:
            steps.append(
                ("no icon was packaged, so it uses the generic one", True, "")
            )
    except OSError as error:
        shutil.rmtree(staging, ignore_errors=True)
        steps.append((f"could not write {bundle}", False, str(error)))
        return _steps_result(steps)

    if desktop:
        link = Path.home() / "Desktop" / f"{APP_NAME}.app"
        try:
            if link.is_symlink() or link.exists():
                if link.is_symlink():
                    link.unlink()
                else:
                    shutil.rmtree(link)
            link.symlink_to(bundle)
            steps.append((f"put an alias on the desktop", True, str(link)))
        except OSError as error:
            steps.append(("could not put an alias on the desktop", False, str(error)))

    return _steps_result(steps)


def _remove_macos() -> dict:
    steps: list[tuple[str, bool, str]] = []
    for base in _macos_bundle_locations():
        bundle = base / f"{APP_NAME}.app"
        if bundle.exists():
            try:
                shutil.rmtree(bundle)
                steps.append((f"removed {bundle}", True, ""))
            except OSError as error:
                steps.append((f"could not remove {bundle}", False, str(error)))
    link = Path.home() / "Desktop" / f"{APP_NAME}.app"
    if link.is_symlink() or link.exists():
        try:
            link.unlink() if link.is_symlink() else shutil.rmtree(link)
            steps.append(("removed the desktop alias", True, ""))
        except OSError as error:
            steps.append(("could not remove the desktop alias", False, str(error)))
    if not steps:
        steps.append(("there was nothing to remove", True, ""))
    return _steps_result(steps)


# ---------------------------------------------------------------------------
# Windows
# ---------------------------------------------------------------------------

#: A .lnk is a binary structure, and the Shell COM object is the documented
#: way to write one. PowerShell is used rather than pywin32 so that nothing
#: extra has to be installed for a shortcut to appear.
_LNK_SCRIPT = """
$ErrorActionPreference = 'Stop'
$shell = New-Object -ComObject WScript.Shell
$link = $shell.CreateShortcut($env:VINAKIT_LNK)
$link.TargetPath = $env:VINAKIT_TARGET
$link.WorkingDirectory = $env:VINAKIT_WORKDIR
$link.Description = $env:VINAKIT_DESC
if ($env:VINAKIT_ICON) { $link.IconLocation = $env:VINAKIT_ICON }
$link.Save()
"""


def _write_lnk(destination: Path, command: Path, icon: Optional[Path]) -> tuple[bool, str]:
    powershell = shutil.which("powershell") or shutil.which("pwsh")
    if not powershell:
        return False, "neither powershell nor pwsh is on PATH"
    destination.parent.mkdir(parents=True, exist_ok=True)
    environment = {
        **os.environ,
        "VINAKIT_LNK": str(destination),
        "VINAKIT_TARGET": str(command),
        "VINAKIT_WORKDIR": str(Path.home()),
        "VINAKIT_DESC": DESCRIPTION,
        "VINAKIT_ICON": str(icon) if icon else "",
    }
    try:
        done = subprocess.run(
            [powershell, "-NoProfile", "-NonInteractive", "-Command", _LNK_SCRIPT],
            capture_output=True,
            text=True,
            timeout=60,
            env=environment,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return False, str(error)
    if done.returncode != 0:
        return False, (done.stderr or done.stdout).strip()[-400:]
    return destination.is_file(), "" if destination.is_file() else "the shortcut was not written"


def _create_windows(command: Path, desktop: bool) -> dict:
    steps: list[tuple[str, bool, str]] = []
    icon = icon_path(".ico")

    appdata = os.environ.get("APPDATA")
    if appdata:
        start_menu = Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
        target = start_menu / f"{DISPLAY_NAME}.lnk"
        ok, detail = _write_lnk(target, command, icon)
        steps.append(
            (
                "added it to the app list and to search" if ok else "could not add it to the app list",
                ok,
                detail or str(target),
            )
        )
    else:
        steps.append(("APPDATA is not set, so the Start Menu was skipped", False, ""))

    if desktop:
        # USERPROFILE\\Desktop is wrong when the desktop is redirected to
        # OneDrive, which is now the default on a new consumer install, so
        # the real path is asked for rather than assumed.
        location = _windows_desktop()
        if location is None:
            steps.append(("could not find the desktop folder", False, ""))
        else:
            target = location / f"{DISPLAY_NAME}.lnk"
            ok, detail = _write_lnk(target, command, icon)
            steps.append(
                (
                    "put a shortcut on the desktop" if ok else "could not put a shortcut on the desktop",
                    ok,
                    detail or str(target),
                )
            )

    if not icon:
        steps.append(("no icon was packaged, so it uses the generic one", True, ""))
    return _steps_result(steps)


def _windows_desktop() -> Optional[Path]:
    powershell = shutil.which("powershell") or shutil.which("pwsh")
    if powershell:
        try:
            done = subprocess.run(
                [powershell, "-NoProfile", "-NonInteractive", "-Command",
                 "[Environment]::GetFolderPath('Desktop')"],
                capture_output=True,
                text=True,
                timeout=30,
            )
            if done.returncode == 0:
                path = Path(done.stdout.strip())
                if path.is_dir():
                    return path
        except (OSError, subprocess.TimeoutExpired):
            pass
    fallback = Path.home() / "Desktop"
    return fallback if fallback.is_dir() else None


def _remove_windows() -> dict:
    steps: list[tuple[str, bool, str]] = []
    places = []
    appdata = os.environ.get("APPDATA")
    if appdata:
        places.append(Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / f"{DISPLAY_NAME}.lnk")
    desktop = _windows_desktop()
    if desktop:
        places.append(desktop / f"{DISPLAY_NAME}.lnk")
    for place in places:
        if place.is_file():
            try:
                place.unlink()
                steps.append((f"removed {place}", True, ""))
            except OSError as error:
                steps.append((f"could not remove {place}", False, str(error)))
    if not steps:
        steps.append(("there was nothing to remove", True, ""))
    return _steps_result(steps)


# ---------------------------------------------------------------------------
# Linux
# ---------------------------------------------------------------------------


def _desktop_entry(command: Path, icon: Optional[Path]) -> str:
    lines = [
        "[Desktop Entry]",
        "Type=Application",
        f"Name={DISPLAY_NAME}",
        f"Comment={DESCRIPTION}",
        f"Exec={command}",
        "Terminal=false",
        "Categories=Science;Chemistry;Education;",
        "StartupNotify=true",
    ]
    if icon:
        lines.append(f"Icon={icon}")
    return "\n".join(lines) + "\n"


def _create_linux(command: Path, desktop: bool) -> dict:
    steps: list[tuple[str, bool, str]] = []
    icon = icon_path(".png")
    installed_icon: Optional[Path] = None
    if icon:
        target = Path.home() / ".local" / "share" / "icons" / f"{APP_NAME}.png"
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(icon, target)
            installed_icon = target
        except OSError as error:
            steps.append(("could not install the icon", False, str(error)))

    entry = _desktop_entry(command, installed_icon)

    applications = Path.home() / ".local" / "share" / "applications"
    target = applications / f"{APP_NAME}.desktop"
    try:
        applications.mkdir(parents=True, exist_ok=True)
        target.write_text(entry)
        target.chmod(0o755)
        steps.append(("added it to the application list", True, str(target)))
    except OSError as error:
        steps.append(("could not add it to the application list", False, str(error)))

    # The menu is read from a cache on some desktops, so it is refreshed
    # when the tool for that exists; the entry still appears after a
    # re-login where it does not.
    if shutil.which("update-desktop-database"):
        subprocess.run(
            ["update-desktop-database", str(applications)],
            capture_output=True,
            timeout=60,
            check=False,
        )

    if desktop:
        location = Path.home() / "Desktop"
        if location.is_dir():
            link = location / f"{APP_NAME}.desktop"
            try:
                link.write_text(entry)
                link.chmod(0o755)
                # GNOME refuses to launch an entry it does not trust, and
                # this is the flag it looks for. It is a no-op elsewhere.
                if shutil.which("gio"):
                    subprocess.run(
                        ["gio", "set", str(link), "metadata::trusted", "true"],
                        capture_output=True,
                        timeout=30,
                        check=False,
                    )
                steps.append(("put a launcher on the desktop", True, str(link)))
            except OSError as error:
                steps.append(("could not put a launcher on the desktop", False, str(error)))
        else:
            steps.append(("there is no ~/Desktop on this machine", True, ""))

    if not icon:
        steps.append(("no icon was packaged, so it uses the generic one", True, ""))
    return _steps_result(steps)


def _remove_linux() -> dict:
    steps: list[tuple[str, bool, str]] = []
    for place in (
        Path.home() / ".local" / "share" / "applications" / f"{APP_NAME}.desktop",
        Path.home() / "Desktop" / f"{APP_NAME}.desktop",
        Path.home() / ".local" / "share" / "icons" / f"{APP_NAME}.png",
    ):
        if place.is_file():
            try:
                place.unlink()
                steps.append((f"removed {place}", True, ""))
            except OSError as error:
                steps.append((f"could not remove {place}", False, str(error)))
    if not steps:
        steps.append(("there was nothing to remove", True, ""))
    return _steps_result(steps)


# ---------------------------------------------------------------------------
# Entry points
# ---------------------------------------------------------------------------


def _version() -> str:
    try:
        from . import __version__

        return str(__version__)
    except Exception:
        return "0.1.0"


def create(desktop: bool = True) -> dict:
    """Add the app to the application list, and optionally the desktop."""
    command = launcher_command()
    if command is None:
        return _steps_result(
            [],
            error=(
                "the vinakit-app launcher was not found beside this "
                f"interpreter ({Path(sys.executable).parent}). Install the "
                'app extra first: pip install -e ".[app]"'
            ),
        )
    log.info("creating launchers for %s", command)
    if sys.platform == "darwin":
        return _create_macos(command, desktop)
    if os.name == "nt":
        return _create_windows(command, desktop)
    return _create_linux(command, desktop)


def remove() -> dict:
    """Take the launchers away again."""
    if sys.platform == "darwin":
        return _remove_macos()
    if os.name == "nt":
        return _remove_windows()
    return _remove_linux()
