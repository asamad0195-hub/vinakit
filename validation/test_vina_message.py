"""Tests for what the Vina failure message tells you.

find_vina is covered by test_find_vina.py, which tests the lookup itself.
This covers only the message raised when the lookup comes back empty,
which is a separate thing to get wrong: the old wording told everybody to
run ``brew install`` -- not a command on Windows, and not the usual answer
on Linux -- and never mentioned ``VINAKIT_VINA``, the override that exists
for exactly the case where a binary is already on the machine somewhere
the lookup does not reach. Somebody holding a working Vina was advised to
install another one.
"""

from __future__ import annotations

import sys
from pathlib import Path

from vinakit import deps, docking


def test_the_message_names_the_override():
    """The one thing somebody with a Vina already installed needs."""
    assert "VINAKIT_VINA" in docking._no_vina_message()


def test_the_message_says_where_it_looked():
    assert "PATH" in docking._no_vina_message()


def test_the_message_points_at_doctor():
    assert "doctor" in docking._no_vina_message()


def test_the_message_mentions_the_bundled_installer():
    assert "install_vina.py" in docking._no_vina_message()


def test_the_message_does_not_give_homebrew_advice_off_macos():
    """`brew` is not a command on Windows and not the usual answer on Linux."""
    message = docking._no_vina_message(os_name="posix", platform="linux")
    assert "brew" not in message
    assert "conda install" in message


def test_the_windows_message_uses_windows_syntax():
    message = docking._no_vina_message(os_name="nt", platform="win32")
    assert "set VINAKIT_VINA" in message
    assert "export " not in message
    assert "brew" not in message


def test_the_macos_message_offers_homebrew():
    message = docking._no_vina_message(os_name="posix", platform="darwin")
    assert "brew install autodock-vina" in message


# -- where it says it looked -------------------------------------------


def test_the_message_names_the_environment_it_looked_in():
    """find_vina prefers this environment's own Vina, so say which one."""
    assert str(Path(sys.executable).parent) in docking._no_vina_message()


def test_only_directories_that_exist_are_named(monkeypatch, tmp_path):
    """Naming a directory the machine does not have is a false statement.

    _system_binary_dirs returns the same POSIX list everywhere, so on
    Linux it holds /opt/homebrew/bin and /opt/local/bin -- Homebrew and
    MacPorts. Searching them is harmless; telling a Linux user that is
    where Vina usually lives is not.
    """
    real = tmp_path / "real-bin"
    real.mkdir()
    monkeypatch.setattr(
        deps, "_system_binary_dirs", lambda: [real, tmp_path / "not-there"]
    )
    message = docking._no_vina_message()
    assert str(real) in message
    assert "not-there" not in message


def test_it_says_so_when_none_of_them_exist(monkeypatch, tmp_path):
    monkeypatch.setattr(
        deps, "_system_binary_dirs", lambda: [tmp_path / "a", tmp_path / "b"]
    )
    message = docking._no_vina_message()
    assert "none of them exist" in message
    assert str(tmp_path / "a") not in message
