"""Tests for finding the Vina executable, and for saying so when it is not.

The lookup has an override, ``VINAKIT_VINA``, for the case that PATH
cannot cover: a binary already on the machine under a name or in a place
nothing would guess. The failure message did not mention it, and told
everybody to run ``brew install`` -- not a command on Windows, and not the
usual answer on Linux -- so somebody holding a working Vina was advised to
install another one. These check the override works and that the message
names it.
"""

from __future__ import annotations

import os
import stat
import sys

import pytest

from vinakit import deps, docking


@pytest.fixture
def fake_vina(tmp_path, monkeypatch):
    """An executable file under a name PATH lookup would never find."""
    binary = tmp_path / "vina_bin"  # deliberately not "vina"
    binary.write_text("#!/bin/sh\nexit 0\n")
    binary.chmod(binary.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    # An empty PATH, so nothing can be found except through the override.
    monkeypatch.setenv("PATH", str(tmp_path / "nothing-here"))
    return binary


def test_the_override_finds_a_binary_path_cannot(fake_vina, monkeypatch):
    monkeypatch.setenv("VINAKIT_VINA", str(fake_vina))
    assert deps.find_vina() == str(fake_vina)


def test_without_the_override_the_same_binary_is_not_found(fake_vina, monkeypatch):
    monkeypatch.delenv("VINAKIT_VINA", raising=False)
    assert deps.find_vina() is None


def test_an_override_pointing_nowhere_does_not_silently_fall_through(
    fake_vina, monkeypatch, caplog
):
    """Naming a Vina and getting a different one would be worse than failing.

    Results are tied to the version that produced them, which is the
    reason the override exists, so a wrong path is reported rather than
    quietly ignored in favour of whatever PATH offers.
    """
    monkeypatch.setenv("VINAKIT_VINA", str(fake_vina.parent / "not-here"))
    with caplog.at_level("WARNING"):
        assert deps.find_vina() is None
    assert any("VINAKIT_VINA" in record.message for record in caplog.records)


def test_a_directory_is_not_mistaken_for_an_executable(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path / "nothing-here"))
    monkeypatch.setenv("VINAKIT_VINA", str(tmp_path))
    assert deps.find_vina() is None


# -- what the failure tells you ---------------------------------------


def test_the_message_names_the_override():
    """The one thing somebody with a Vina already installed needs."""
    assert "VINAKIT_VINA" in docking._no_vina_message()


def test_the_message_says_where_it_looked():
    assert "PATH" in docking._no_vina_message()


def test_the_message_points_at_doctor():
    assert "doctor" in docking._no_vina_message()


def test_the_message_does_not_give_homebrew_advice_off_macos(monkeypatch):
    """`brew` is not a command on Windows and not the usual answer on Linux."""
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(os, "name", "posix")
    message = docking._no_vina_message()
    assert "brew" not in message
    assert "conda install" in message


def test_the_windows_message_uses_windows_syntax(monkeypatch):
    monkeypatch.setattr(os, "name", "nt")
    message = docking._no_vina_message()
    assert "set VINAKIT_VINA" in message
    assert "export " not in message
    assert "brew" not in message


def test_the_macos_message_offers_homebrew(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(os, "name", "posix")
    assert "brew install autodock-vina" in docking._no_vina_message()


def test_the_message_mentions_the_bundled_installer():
    assert "install_vina.py" in docking._no_vina_message()
