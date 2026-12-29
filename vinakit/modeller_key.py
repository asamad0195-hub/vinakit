"""Where a MODELLER licence key lives, and how it reaches MODELLER.

MODELLER reads its key from a ``license = ...`` line in the ``config.py``
of its own installation. That makes the key per-install and per-machine:
a fresh conda environment, or the same project cloned onto a second
computer, arrives with the placeholder ``XXXX`` and MODELLER refuses to
build an ``Environ`` until someone edits that file by hand.

The key is a personal credential. A MODELLER academic licence is issued
to one person and may not be passed on, so the key must never be
committed -- least of all to a public repository, where committing it
would both publish a secret and breach the licence. What is committed is
this mechanism: the key is read from the ``KEY_MODELLER`` environment
variable, or from a file in the user's own config directory that git
never sees, and written into whichever MODELLER installations still want
it.

So on a new machine the sequence is::

    KEY_MODELLER=... vinakit modeller-key --save --apply

and from then on MODELLER works there, while the repository stays clean.
Nothing in this module prints a key: a key that reaches a terminal
reaches that terminal's scrollback, its logs, and any screen recording
of it.
"""

from __future__ import annotations

import glob
import os
import re
import stat
import sys
from pathlib import Path
from typing import Optional

ENV_VAR = "KEY_MODELLER"

# The line MODELLER itself looks for. Anchored, because config.py also
# carries commentary about the licence that mentions the word.
_LICENSE_LINE = re.compile(r"^license\s*=.*$", re.M)
_PLACEHOLDER = "XXXX"


# ---------------------------------------------------------------------------
# Where a saved key lives
# ---------------------------------------------------------------------------


def key_path() -> Path:
    """The file this machine keeps its key in.

    Deliberately outside the project: a path inside the checkout would
    be one ``git add -A`` away from being published, and the whole point
    is that this value never enters the repository.
    """
    if sys.platform == "win32":
        base = os.environ.get("APPDATA")
        root = Path(base) if base else Path.home() / "AppData" / "Roaming"
        return root / "vinakit" / "modeller.key"
    base = os.environ.get("XDG_CONFIG_HOME")
    root = Path(base) if base else Path.home() / ".config"
    return root / "vinakit" / "modeller.key"


def read_saved_key() -> Optional[str]:
    """The key this machine has stored, if it has stored one."""
    path = key_path()
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    key = text.strip()
    return key or None


def save_key(key: str) -> Path:
    """Store the key for this machine, readable only by its owner."""
    key = key.strip()
    if not key:
        raise ValueError("refusing to save an empty key")
    path = key_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(key + "\n", encoding="utf-8")
    try:
        path.chmod(stat.S_IRUSR | stat.S_IWUSR)
    except OSError:
        # A filesystem that will not take POSIX modes, such as some
        # network and Windows mounts. The key is still written; saying
        # so is better than failing the whole command over permissions.
        pass
    return path


def resolve_key(explicit: Optional[str] = None) -> tuple[Optional[str], str]:
    """The key to use and where it came from.

    An explicit argument wins, then the environment, then whatever this
    machine saved earlier. The source is returned so callers can report
    it without reporting the key.
    """
    if explicit and explicit.strip():
        return explicit.strip(), "the --key argument"
    from_env = os.environ.get(ENV_VAR, "").strip()
    if from_env:
        return from_env, f"the {ENV_VAR} environment variable"
    saved = read_saved_key()
    if saved:
        return saved, f"{key_path()}"
    return None, "nowhere"


# ---------------------------------------------------------------------------
# Finding the MODELLER installations on this machine
# ---------------------------------------------------------------------------


def _config_for_package(package_dir: Path) -> Path:
    return package_dir / "config.py"


def find_config_files() -> list[Path]:
    """Every MODELLER ``config.py`` this machine appears to have.

    Looks where MODELLER actually installs itself rather than asking
    each interpreter, because an unkeyed MODELLER still imports -- the
    licence is only checked when an ``Environ`` is built -- but an
    interpreter that cannot import it at all would hide a config file
    that is exactly the one needing a key.
    """
    found: list[Path] = []

    # The installation belonging to whichever interpreter is running.
    try:
        import modeller  # noqa: F401

        here = _config_for_package(Path(modeller.__file__).parent)
        if here.is_file():
            found.append(here)
    except Exception:
        pass

    patterns = [
        # macOS and Linux standalone installers.
        "/Library/modeller-*/modlib/modeller/config.py",
        "/usr/lib/modeller*/modlib/modeller/config.py",
        "/opt/modeller*/modlib/modeller/config.py",
        # conda environments, including ones this interpreter is not in.
        str(Path(sys.prefix) / "lib" / "modeller-*" / "modlib" / "modeller" / "config.py"),
        str(Path.home() / "*" / "envs" / "*" / "lib" / "modeller-*" / "modlib" / "modeller" / "config.py"),
        # Windows installers.
        r"C:\Program Files\Modeller*\modlib\modeller\config.py",
    ]
    for pattern in patterns:
        for hit in glob.glob(pattern):
            path = Path(hit)
            if path.is_file():
                found.append(path)

    unique: list[Path] = []
    seen: set[Path] = set()
    for path in found:
        try:
            resolved = path.resolve()
        except OSError:
            resolved = path
        if resolved not in seen:
            seen.add(resolved)
            unique.append(path)
    return unique


def config_state(path: Path) -> str:
    """Whether one config file has a key: 'keyed', 'placeholder', 'unknown'."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "unreadable"
    match = _LICENSE_LINE.search(text)
    if match is None:
        return "unknown"
    return "placeholder" if _PLACEHOLDER in match.group(0) else "keyed"


def write_key(path: Path, key: str) -> bool:
    """Put the key into one config file. True if the file changed.

    The whole line is replaced rather than the placeholder substituted,
    so a file carrying a stale or wrong key is corrected too.
    """
    text = path.read_text(encoding="utf-8")
    if _LICENSE_LINE.search(text) is None:
        raise ValueError(f"no license line in {path}")
    # A backslash in the replacement would be read as a group reference.
    replacement = f"license = {key!r}".replace("\\", "\\\\")
    new_text, count = _LICENSE_LINE.subn(replacement, text, count=1)
    if count != 1:
        raise ValueError(f"expected one license line in {path}, replaced {count}")
    if new_text == text:
        return False
    path.write_text(new_text, encoding="utf-8")
    return True
