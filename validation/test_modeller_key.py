"""A MODELLER licence key has to reach MODELLER without reaching git.

MODELLER keeps its key in a ``license =`` line inside its own
installation, so the key is per-install and per-machine. vinakit reads
it from the environment or from a file in the user's config directory
and writes it into the installations that still want one. The rules
these tests hold to are: the key never defaults into the repository,
an empty key is never written, and a file that already carries a key is
left alone unless the caller insists.
"""

import os
import stat
from pathlib import Path

import pytest

from vinakit import modeller_key as mk


CONFIG_WITH_PLACEHOLDER = """\
# MODELLER configuration
install_dir = r'/opt/modeller'
license = 'XXXX'
"""

CONFIG_WITH_KEY = """\
# MODELLER configuration
install_dir = r'/opt/modeller'
license = 'REALKEY123'
"""


@pytest.fixture
def private_home(tmp_path, monkeypatch):
    """Point the key file at a scratch directory, never the real one."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "config"))
    monkeypatch.delenv(mk.ENV_VAR, raising=False)
    return tmp_path


# --- where the key is kept ------------------------------------------------


def test_the_key_file_sits_in_the_user_config_directory(private_home):
    # The point of the location: a path inside the repository would be
    # one `git add -A` away from publishing a credential, so the key
    # lives under the user's config directory and nowhere near a
    # checkout.
    path = mk.key_path()
    assert path.parent.name == "vinakit"
    assert path.name == "modeller.key"
    assert str(path).startswith(str(private_home / "config"))
    assert Path(os.getcwd()) not in path.parents


def test_a_saved_key_comes_back(private_home):
    mk.save_key("ABC123")
    assert mk.read_saved_key() == "ABC123"


@pytest.mark.skipif(
    os.name == "nt",
    reason="Windows has no POSIX mode bits: chmod there toggles the "
    "read-only flag and nothing else, so 0600 is unreachable. The key "
    "file is left at whatever the user's profile grants, which is "
    "typically owner-only on a single-user machine but is not enforced "
    "by us -- see test_the_key_file_is_not_world_readable_where_that_"
    "means_anything below.",
)
def test_a_saved_key_is_readable_only_by_its_owner(private_home):
    path = mk.save_key("ABC123")
    mode = stat.S_IMODE(path.stat().st_mode)
    assert mode == 0o600, f"expected 0600, got {mode:o}"


def test_the_key_file_is_not_world_readable_where_that_means_anything(
    private_home,
):
    # Phrased so it says something true on every platform: on POSIX the
    # group and other bits must be clear; on Windows there are no such
    # bits to check and the file simply has to exist where it was put.
    path = mk.save_key("ABC123")
    assert path.is_file()
    if os.name != "nt":
        mode = stat.S_IMODE(path.stat().st_mode)
        assert not mode & 0o077, f"group/other bits set: {mode:o}"


def test_surrounding_whitespace_is_not_part_of_the_key(private_home):
    mk.save_key("  ABC123\n")
    assert mk.read_saved_key() == "ABC123"


def test_an_empty_key_is_refused(private_home):
    with pytest.raises(ValueError):
        mk.save_key("   ")


def test_no_saved_key_reads_as_nothing(private_home):
    assert mk.read_saved_key() is None


# --- which key wins -------------------------------------------------------


def test_an_explicit_key_beats_the_environment(private_home, monkeypatch):
    monkeypatch.setenv(mk.ENV_VAR, "FROM_ENV")
    mk.save_key("FROM_FILE")
    key, source = mk.resolve_key("EXPLICIT")
    assert key == "EXPLICIT"
    assert "--key" in source


def test_the_environment_beats_the_saved_file(private_home, monkeypatch):
    monkeypatch.setenv(mk.ENV_VAR, "FROM_ENV")
    mk.save_key("FROM_FILE")
    key, source = mk.resolve_key()
    assert key == "FROM_ENV"
    assert mk.ENV_VAR in source


def test_the_saved_file_is_the_last_resort(private_home):
    mk.save_key("FROM_FILE")
    key, source = mk.resolve_key()
    assert key == "FROM_FILE"
    assert "modeller.key" in source


def test_with_nothing_set_there_is_no_key(private_home):
    key, source = mk.resolve_key()
    assert key is None
    assert source == "nowhere"


def test_a_blank_environment_variable_is_not_a_key(private_home, monkeypatch):
    monkeypatch.setenv(mk.ENV_VAR, "   ")
    mk.save_key("FROM_FILE")
    key, _ = mk.resolve_key()
    assert key == "FROM_FILE"


# --- reading and writing MODELLER's own config ----------------------------


def test_a_placeholder_is_reported_as_needing_a_key(tmp_path):
    path = tmp_path / "config.py"
    path.write_text(CONFIG_WITH_PLACEHOLDER)
    assert mk.config_state(path) == "placeholder"


def test_a_real_key_is_reported_as_keyed(tmp_path):
    path = tmp_path / "config.py"
    path.write_text(CONFIG_WITH_KEY)
    assert mk.config_state(path) == "keyed"


def test_a_config_without_a_license_line_is_unknown(tmp_path):
    path = tmp_path / "config.py"
    path.write_text("install_dir = r'/opt/modeller'\n")
    assert mk.config_state(path) == "unknown"


def test_a_missing_config_is_unreadable(tmp_path):
    assert mk.config_state(tmp_path / "absent.py") == "unreadable"


def test_the_word_license_in_a_comment_does_not_count(tmp_path):
    # config.py carries prose about the licence. Matching that instead of
    # the assignment would report a keyless install as keyed.
    path = tmp_path / "config.py"
    path.write_text("# your license key goes below\nlicense = 'XXXX'\n")
    assert mk.config_state(path) == "placeholder"


def test_writing_a_key_replaces_the_placeholder(tmp_path):
    path = tmp_path / "config.py"
    path.write_text(CONFIG_WITH_PLACEHOLDER)
    assert mk.write_key(path, "NEWKEY") is True
    assert mk.config_state(path) == "keyed"
    assert "NEWKEY" in path.read_text()
    assert "XXXX" not in path.read_text()


def test_writing_leaves_the_rest_of_the_file_alone(tmp_path):
    path = tmp_path / "config.py"
    path.write_text(CONFIG_WITH_PLACEHOLDER)
    mk.write_key(path, "NEWKEY")
    assert "install_dir = r'/opt/modeller'" in path.read_text()
    assert path.read_text().startswith("# MODELLER configuration")


def test_writing_the_same_key_twice_changes_nothing_the_second_time(tmp_path):
    path = tmp_path / "config.py"
    path.write_text(CONFIG_WITH_PLACEHOLDER)
    assert mk.write_key(path, "NEWKEY") is True
    assert mk.write_key(path, "NEWKEY") is False


def test_a_stale_key_is_corrected_rather_than_left(tmp_path):
    path = tmp_path / "config.py"
    path.write_text(CONFIG_WITH_KEY)
    assert mk.write_key(path, "FRESHKEY") is True
    assert "FRESHKEY" in path.read_text()
    assert "REALKEY123" not in path.read_text()


def test_a_config_with_no_license_line_is_refused(tmp_path):
    path = tmp_path / "config.py"
    path.write_text("install_dir = r'/opt/modeller'\n")
    with pytest.raises(ValueError):
        mk.write_key(path, "NEWKEY")


def test_only_the_first_license_line_is_rewritten(tmp_path):
    # Two assignments would be a malformed config, but replacing both
    # would still be the wrong repair, and silently doubling a write is
    # how a file ends up with a key in a place MODELLER does not read.
    path = tmp_path / "config.py"
    path.write_text("license = 'XXXX'\nlicense = 'XXXX'\n")
    mk.write_key(path, "NEWKEY")
    text = path.read_text()
    assert text.count("NEWKEY") == 1
    assert text.count("XXXX") == 1


# --- what the doctor report says ------------------------------------------


def test_doctor_separates_unlicensed_from_absent(tmp_path, monkeypatch):
    """An unkeyed MODELLER is a different problem from a missing one.

    MODELLER imports without a key and only fails when an Environ is
    built, so reporting "not found" sends someone off to install
    software they already have.
    """
    import vinakit.deps as deps
    import vinakit.interpreters as interpreters

    config = tmp_path / "config.py"
    config.write_text(CONFIG_WITH_PLACEHOLDER)

    monkeypatch.setattr(interpreters, "find_modeller_interpreter", lambda: None)
    monkeypatch.setattr(mk, "find_config_files", lambda: [config])
    ok, detail = deps._probe_modeller_bridge()
    assert ok is False
    assert "licence key" in detail
    assert "modeller-key" in detail

    monkeypatch.setattr(mk, "find_config_files", lambda: [])
    ok, detail = deps._probe_modeller_bridge()
    assert ok is False
    assert "licence key" not in detail


def test_a_keyed_install_is_not_reported_as_waiting(tmp_path, monkeypatch):
    import vinakit.deps as deps
    import vinakit.interpreters as interpreters

    config = tmp_path / "config.py"
    config.write_text(CONFIG_WITH_KEY)

    monkeypatch.setattr(interpreters, "find_modeller_interpreter", lambda: None)
    monkeypatch.setattr(mk, "find_config_files", lambda: [config])
    ok, detail = deps._probe_modeller_bridge()
    assert ok is False
    # It has a key, so the key is not the thing to tell them about.
    assert "licence key" not in detail


# --- keys that are awkward to write into a Python file --------------------


def _license_as_python_reads_it(path):
    """Evaluate the config the way MODELLER does, and return the key.

    MODELLER imports config.py; checking the file's text would pass on a
    line that is correct-looking and syntactically broken.
    """
    namespace = {}
    exec(compile(path.read_text(), str(path), "exec"), namespace)
    return namespace["license"]


@pytest.mark.parametrize(
    "key",
    [
        "PLAINKEY",
        r"BACK\SLASH",
        r"TWO\\SLASHES",
        "it's quoted",
        'double"quoted',
        "trailing\\",
    ],
)
def test_a_key_survives_being_written_into_the_config(tmp_path, key):
    # write_key builds a replacement string for re.sub, where a
    # backslash is an escape. Getting that wrong corrupts the key or
    # raises deep inside re, and either way MODELLER then refuses a
    # licence the user typed correctly.
    path = tmp_path / "config.py"
    path.write_text(CONFIG_WITH_PLACEHOLDER)
    mk.write_key(path, key)
    assert _license_as_python_reads_it(path) == key
    assert mk.config_state(path) == "keyed"


def test_the_install_dir_line_is_not_mangled_by_an_awkward_key(tmp_path):
    path = tmp_path / "config.py"
    path.write_text(CONFIG_WITH_PLACEHOLDER)
    mk.write_key(path, r"BACK\SLASH")
    namespace = {}
    exec(compile(path.read_text(), str(path), "exec"), namespace)
    assert namespace["install_dir"] == "/opt/modeller"
