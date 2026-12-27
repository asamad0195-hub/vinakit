"""
Native-window services: saving a file, and showing one in the file manager.

Why this module exists at all: a web page hands a file to the user with
``<a download>``, and that does not work here. pywebview drives WKWebView on
macOS, which ignores the ``download`` attribute and *navigates* to the URL
instead. In a browser that is merely untidy; in a window with no address bar
and no back button it strands the user on a bare SVG with no way back to the
app. Every file hand-off therefore goes through a native save dialog rather
than through the page.

The server runs on a background thread of the same process as the window, so
it can reach the window object directly. When there is no window -- the
``--browser`` and ``--server-only`` paths, and the test suite -- every
function here reports that it did nothing, and the caller falls back to an
ordinary HTTP download.
"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
from pathlib import Path
from typing import Optional

from ..logging_setup import get_logger

log = get_logger("app.desktop")


def _window():
    """The live pywebview window, or None if the app is not in one."""
    try:
        import webview  # type: ignore
    except ImportError:
        return None
    windows = getattr(webview, "windows", None) or []
    return windows[0] if windows else None


def available() -> bool:
    """Whether native dialogs can be shown."""
    return _window() is not None


def save_dialog(suggested_name: str, directory: str = "") -> Optional[Path]:
    """Ask the user where to put a file.

    Returns the chosen path, or None if there is no window or the user
    cancelled. pywebview returns a string for a save dialog and a tuple for
    an open dialog; older builds have been known to return a one-item tuple
    for both, so both shapes are accepted.
    """
    window = _window()
    if window is None:
        return None

    import webview  # type: ignore

    try:
        chosen = window.create_file_dialog(
            webview.SAVE_DIALOG,
            directory=directory or str(Path.home() / "Downloads"),
            save_filename=suggested_name,
        )
    except Exception as error:  # pragma: no cover - toolkit-specific
        log.warning("the save dialog could not be shown: %s", error)
        return None

    if not chosen:
        return None
    if isinstance(chosen, (list, tuple)):
        chosen = chosen[0]
    return Path(str(chosen))


def pick_folder(start: str = "") -> Optional[Path]:
    """Ask the user to choose a directory.

    Used for the results folder. Unlike the per-file save dialog this is an
    explicit, occasional choice, so a modal dialog is the right shape for it.
    """
    window = _window()
    if window is None:
        return None

    import webview  # type: ignore

    try:
        chosen = window.create_file_dialog(
            webview.FOLDER_DIALOG,
            directory=start or str(Path.home()),
        )
    except Exception as error:  # pragma: no cover - toolkit-specific
        log.warning("the folder dialog could not be shown: %s", error)
        return None

    if not chosen:
        return None
    if isinstance(chosen, (list, tuple)):
        chosen = chosen[0]
    return Path(str(chosen))


def save_copy(source: Path, suggested_name: str = "") -> Optional[Path]:
    """Copy a file that already exists to a place the user picks."""
    target = save_dialog(suggested_name or source.name, directory=str(source.parent))
    if target is None:
        return None
    shutil.copyfile(source, target)
    return target


def save_bytes(data: bytes, suggested_name: str) -> Optional[Path]:
    """Write bytes the caller holds in memory to a place the user picks."""
    target = save_dialog(suggested_name)
    if target is None:
        return None
    target.write_bytes(data)
    return target


def reveal(path: Path) -> bool:
    """Show a file in the platform's file manager.

    Selecting the file is better than opening its folder, because a run
    directory holds hundreds of files and the one just written is the point.
    """
    path = Path(path)
    if not path.exists():
        return False
    system = platform.system()
    try:
        if system == "Darwin":
            subprocess.run(["open", "-R", str(path)], check=False)
        elif system == "Windows":  # pragma: no cover - platform-specific
            subprocess.run(["explorer", "/select,", str(path)], check=False)
        else:  # pragma: no cover - platform-specific
            target = path if path.is_dir() else path.parent
            subprocess.run(["xdg-open", str(target)], check=False)
    except OSError as error:
        log.warning("could not reveal %s: %s", path, error)
        return False
    return True
