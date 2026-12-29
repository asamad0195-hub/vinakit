"""Finding Vina has to give the same answer from a shell and from the Dock.

A GUI application on macOS does not inherit the shell's PATH: launched
from the Finder it gets launchd's, which is /usr/bin:/bin:/usr/sbin:/sbin
unless someone has changed it. Vina's own macOS installer writes to
/usr/local/bin, which is not in that list, so relying on PATH alone made
the app report "not on PATH" for a Vina that ran perfectly in the user's
terminal. These tests pin the search order that fixes it, and the
refusals that keep it from picking up something that is not Vina.
"""

import os
import stat

import pytest

from vinakit import deps


@pytest.fixture(autouse=True)
def _no_inherited_override(monkeypatch):
    # The real environment variable would otherwise decide every test.
    monkeypatch.delenv("VINAKIT_VINA", raising=False)


#: What a stand-in Vina has to be called to run here.
#:
#: Windows has no execute bit, so an extensionless file is not a program
#: and find_vina does not consider one. It cannot be a .exe either: a
#: real PE binary is not something a test can write, and Windows refuses
#: a shell script wearing that extension ("not compatible with the
#: version of Windows you're running"). A .cmd is a genuine executable
#: there, runs a line of text, and is found by the same lookup.
VINA_NAME = "vina.cmd" if os.name == "nt" else "vina"

_SCRIPT = (
    "@echo off\r\necho AutoDock Vina v1.2.7\r\n" if os.name == "nt"
    else "#!/bin/sh\necho 'AutoDock Vina v1.2.7'\n"
)


def _make_vina(directory, name=None):
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (name or VINA_NAME)
    path.write_text(_SCRIPT)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _same_file(found, expected) -> bool:
    """Compare two paths the way the platform's filesystem would.

    shutil.which on Windows appends an extension taken from PATHEXT,
    which is spelled in capitals, so it hands back vina.CMD for a file
    created as vina.cmd. Same file; different string.
    """
    if found is None:
        return False
    if os.name == "nt":
        return str(found).lower() == str(expected).lower()
    return str(found) == str(expected)


def _isolate(monkeypatch, tmp_path, *, exe_dir=None, path_dirs=(), system_dirs=()):
    """Point every place find_vina looks at somewhere under tmp_path."""
    exe_dir = exe_dir or (tmp_path / "env" / "bin")
    exe_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(deps.sys, "executable", str(exe_dir / "python"))
    monkeypatch.setattr(deps.sys, "frozen", False, raising=False)
    monkeypatch.setenv("PATH", os.pathsep.join(str(p) for p in path_dirs))
    monkeypatch.setattr(deps, "_system_binary_dirs", lambda: list(system_dirs))


# --- the GUI case this was written for ------------------------------------


def test_a_gui_path_without_usr_local_still_finds_vina(monkeypatch, tmp_path):
    # Exactly the reported failure: the binary is installed and works,
    # but the app's PATH does not contain the directory holding it.
    system = tmp_path / "usr" / "local" / "bin"
    installed = _make_vina(system)
    _isolate(
        monkeypatch,
        tmp_path,
        path_dirs=[tmp_path / "usr" / "bin", tmp_path / "bin"],
        system_dirs=[system],
    )
    assert _same_file(deps.find_vina(), installed)


def test_the_probe_reports_the_version_once_it_is_found(monkeypatch, tmp_path):
    system = tmp_path / "usr" / "local" / "bin"
    _make_vina(system)
    _isolate(monkeypatch, tmp_path, system_dirs=[system])
    ok, detail = deps._probe_vina_binary()
    assert ok is True
    assert "1.2.7" in detail


# --- search order ----------------------------------------------------------


def test_the_environments_own_vina_wins_over_path(monkeypatch, tmp_path):
    # An environment that docks with its own binary is self-consistent;
    # a version mismatch against the rest of the environment is exactly
    # the quiet failure this toolkit tries not to have.
    env_bin = tmp_path / "env" / "bin"
    mine = _make_vina(env_bin)
    elsewhere = tmp_path / "somewhere" / "bin"
    _make_vina(elsewhere)
    _isolate(monkeypatch, tmp_path, exe_dir=env_bin, path_dirs=[elsewhere])
    assert _same_file(deps.find_vina(), mine)


def test_path_wins_over_the_system_locations(monkeypatch, tmp_path):
    # The system directories are a fallback for a cut-down PATH, not a
    # licence to override what the user's shell would pick.
    on_path = tmp_path / "chosen" / "bin"
    wanted = _make_vina(on_path)
    system = tmp_path / "usr" / "local" / "bin"
    _make_vina(system)
    _isolate(monkeypatch, tmp_path, path_dirs=[on_path], system_dirs=[system])
    assert _same_file(deps.find_vina(), wanted)


def test_an_explicit_override_beats_everything(monkeypatch, tmp_path):
    chosen = _make_vina(tmp_path / "pinned")
    other = tmp_path / "env" / "bin"
    _make_vina(other)
    _isolate(monkeypatch, tmp_path, exe_dir=other, path_dirs=[other])
    monkeypatch.setenv("VINAKIT_VINA", str(chosen))
    assert _same_file(deps.find_vina(), chosen)


def test_a_wrong_override_does_not_silently_fall_through(monkeypatch, tmp_path):
    # Naming a build explicitly and getting a different one back would
    # invalidate the reason for naming it.
    system = tmp_path / "usr" / "local" / "bin"
    _make_vina(system)
    _isolate(monkeypatch, tmp_path, system_dirs=[system])
    monkeypatch.setenv("VINAKIT_VINA", str(tmp_path / "nothing-here"))
    found = deps.find_vina()
    assert found != str(tmp_path / "nothing-here")


# --- refusals --------------------------------------------------------------


def test_nothing_anywhere_is_reported_as_missing(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path, path_dirs=[tmp_path / "empty"])
    assert deps.find_vina() is None
    ok, detail = deps._probe_vina_binary()
    assert ok is False
    assert "PATH" in detail


@pytest.mark.skipif(
    os.name == "nt",
    reason="Windows has no execute bit. A file is a program there if its "
    "extension says so, and nothing short of running it can tell whether "
    "the contents are real -- so this case cannot arise. The equivalent "
    "question is asked by the test below.",
)
def test_a_file_that_is_not_executable_is_not_vina(monkeypatch, tmp_path):
    system = tmp_path / "usr" / "local" / "bin"
    system.mkdir(parents=True)
    target = system / "vina"
    target.write_text("not executable\n")
    target.chmod(0o644)
    _isolate(monkeypatch, tmp_path, system_dirs=[system])
    assert deps.find_vina() is None


def test_a_file_without_an_executable_extension_is_not_vina(
    monkeypatch, tmp_path
):
    """The Windows form of the same question, asked everywhere.

    An extensionless "vina" cannot be started on Windows: CreateProcess
    runs .exe, .bat and .cmd and nothing else. On POSIX the same file
    has no execute bit either, since nothing granted it one. Both
    platforms must refuse it, for their own reasons.
    """
    system = tmp_path / "usr" / "local" / "bin"
    system.mkdir(parents=True)
    (system / "vina").write_text("#!/bin/sh\necho hello\n")
    _isolate(monkeypatch, tmp_path, system_dirs=[system])
    assert deps.find_vina() is None


def test_a_directory_called_vina_is_not_mistaken_for_the_binary(monkeypatch, tmp_path):
    system = tmp_path / "usr" / "local" / "bin"
    (system / VINA_NAME).mkdir(parents=True)
    _isolate(monkeypatch, tmp_path, system_dirs=[system])
    assert deps.find_vina() is None


def test_the_system_locations_are_real_absolute_paths():
    # A relative entry here would resolve against the working directory,
    # which for a run is the results folder.
    for path in deps._system_binary_dirs():
        assert path.is_absolute(), path
