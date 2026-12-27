"""Tests for the launchers.

Only the parts that can be checked without writing into the real home
directory or the real Applications folder: what gets written, and what it
contains. Creating an actual .lnk needs Windows, and creating a bundle in
/Applications would be rude in a test run, so both are pointed at a
temporary directory instead.

The property worth protecting is that a launcher names the entry point by
absolute path. A launcher that relies on PATH works on the machine that
made it and fails on a fresh login, which is the bug this whole module
exists to avoid.
"""

from __future__ import annotations

import plistlib
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vinakit import shortcuts  # noqa: E402


@pytest.fixture
def command(tmp_path, monkeypatch):
    """A stand-in for the installed vinakit-app entry point.

    sys.executable is redirected with it, because that is how the module
    finds the entry point: without this the tests would quietly inspect the
    real installation instead of the fixture.
    """
    entry = tmp_path / "bin" / "vinakit-app"
    entry.parent.mkdir(parents=True)
    entry.write_text("#!/bin/sh\n")
    entry.chmod(0o755)
    monkeypatch.setattr(shortcuts.sys, "executable", str(entry.parent / "python"))
    return entry


def test_finds_the_entry_point_beside_the_interpreter(command):
    assert shortcuts.launcher_command() == command


def test_says_so_when_the_entry_point_is_missing(tmp_path, monkeypatch):
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setattr(shortcuts.sys, "executable", str(empty / "python"))
    monkeypatch.setattr(shortcuts.shutil, "which", lambda name: None)

    result = shortcuts.create()
    assert result["ok"] is False
    assert "vinakit-app" in result["error"]


@pytest.mark.skipif(sys.platform != "darwin", reason="the bundle is a macOS thing")
def test_macos_bundle_is_launchable_and_self_contained(tmp_path, monkeypatch, command):
    applications = tmp_path / "Applications"
    applications.mkdir()
    desktop = tmp_path / "Desktop"
    desktop.mkdir()
    monkeypatch.setattr(shortcuts, "_macos_applications_dir", lambda: applications)
    monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))

    result = shortcuts.create(desktop=True)
    assert result["ok"] is True

    bundle = applications / "vinakit.app"
    runner = bundle / "Contents" / "MacOS" / "vinakit"
    assert runner.is_file()
    # Executable, or Finder refuses to open it.
    assert runner.stat().st_mode & 0o111

    body = runner.read_text()
    # By absolute path: a bare name would need the environment activated.
    assert str(command) in body
    assert body.startswith("#!/bin/sh")

    info = plistlib.loads((bundle / "Contents" / "Info.plist").read_bytes())
    assert info["CFBundleExecutable"] == "vinakit"
    assert info["CFBundleIdentifier"] == "org.vinakit.app"

    alias = desktop / "vinakit.app"
    assert alias.is_symlink()
    assert alias.resolve() == bundle.resolve()


@pytest.mark.skipif(sys.platform != "darwin", reason="the bundle is a macOS thing")
def test_macos_remove_takes_both_away(tmp_path, monkeypatch, command):
    applications = tmp_path / "Applications"
    applications.mkdir()
    (tmp_path / "Desktop").mkdir()
    monkeypatch.setattr(shortcuts, "_macos_applications_dir", lambda: applications)
    monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))

    shortcuts.create(desktop=True)
    # remove() looks in the two standard places, and home is redirected, so
    # the bundle is put where it will look.
    assert shortcuts.remove()["ok"] is True
    assert not (tmp_path / "Desktop" / "vinakit.app").exists()


def test_no_desktop_leaves_the_desktop_alone(tmp_path, monkeypatch, command):
    if sys.platform != "darwin":
        pytest.skip("the bundle is a macOS thing")
    applications = tmp_path / "Applications"
    applications.mkdir()
    desktop = tmp_path / "Desktop"
    desktop.mkdir()
    monkeypatch.setattr(shortcuts, "_macos_applications_dir", lambda: applications)
    monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))

    shortcuts.create(desktop=False)
    assert (applications / "vinakit.app").exists()
    assert list(desktop.iterdir()) == []


def test_linux_entry_names_the_absolute_command(tmp_path, command):
    entry = shortcuts._desktop_entry(command, None)

    assert "[Desktop Entry]" in entry
    assert f"Exec={command}" in entry
    assert "Terminal=false" in entry
    # No Icon line when there is no icon, rather than an empty one, which
    # some desktops treat as a broken entry.
    assert "Icon=" not in entry

    with_icon = shortcuts._desktop_entry(command, tmp_path / "vinakit.png")
    assert f"Icon={tmp_path / 'vinakit.png'}" in with_icon


def test_the_packaged_icons_are_there():
    """The launchers are allowed to run without them, but they are shipped."""
    for suffix in (".png", ".ico", ".icns"):
        assert shortcuts.icon_path(suffix) is not None, suffix
