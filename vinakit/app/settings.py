"""
Settings that outlive a single run of the app.

Only choices the user made by hand belong here, and at present that is one
thing: where results go. It is deliberately a plain JSON file in the user's
home rather than anything in the workspace, because the workspace path is
itself what is being stored -- keeping the setting inside the folder it
points at would lose it the moment the folder moved.

Nothing here raises. A settings file that is missing, unreadable or corrupt
means the user has not chosen, and the caller falls back to its default;
losing a preference is not worth failing to start over.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Optional

from ..logging_setup import get_logger

log = get_logger("app.settings")


def settings_path() -> Path:
    """The settings file, overridable so tests do not touch the real one."""
    override = os.environ.get("VINAKIT_SETTINGS")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".vinakit" / "settings.json"


def load() -> dict[str, Any]:
    """Every stored setting, or an empty mapping if there are none."""
    path = settings_path()
    try:
        data = json.loads(path.read_text())
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        log.warning("ignoring unreadable settings at %s: %s", path, error)
        return {}
    return data if isinstance(data, dict) else {}


def save(values: dict[str, Any]) -> bool:
    """Merge ``values`` into the stored settings. True if it was written."""
    path = settings_path()
    merged = load()
    merged.update(values)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(merged, indent=2) + "\n")
    except OSError as error:
        log.warning("could not write settings to %s: %s", path, error)
        return False
    return True


def stored_workspace() -> Optional[Path]:
    """The results folder the user chose, if it is still usable."""
    raw = load().get("workspace")
    if not raw:
        return None
    candidate = Path(str(raw)).expanduser()
    if candidate.is_dir():
        return candidate
    log.warning("stored results folder %s is gone; using the default", candidate)
    return None
