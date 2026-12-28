"""The Progress page reads a finished run's log off disk.

A run writes everything it decided -- which protomers it enumerated, what
it did about the gaps, which box it searched -- into its own log file.
That page used to show it only while the job was running; afterwards it
said "No run yet" even though the file was sitting in the run folder.
These tests cover the part that finds the file, because picking the wrong
one, or picking none when one exists, is the whole failure.
"""

import os
import time

from vinakit.app import server


def _write_log(directory, name, text="line one\nline two\n"):
    folder = directory / "logs"
    folder.mkdir(exist_ok=True)
    path = folder / name
    path.write_text(text)
    return path


def test_a_run_that_left_a_log_hands_it_back(tmp_path):
    written = _write_log(tmp_path, "vinakit-20261227-091214.log")
    assert server._newest_log(tmp_path) == written


def test_the_newest_log_wins_when_a_run_was_restarted(tmp_path):
    older = _write_log(tmp_path, "vinakit-20261227-010101.log")
    newer = _write_log(tmp_path, "vinakit-20261227-235959.log")
    # Set the times explicitly: a fast machine writes both inside one
    # filesystem timestamp tick, and then the test would pass or fail by
    # luck rather than by the comparison it is meant to check.
    now = time.time()
    os.utime(older, (now - 600, now - 600))
    os.utime(newer, (now, now))
    assert server._newest_log(tmp_path) == newer


def test_a_run_folder_with_no_logs_folder_asks_for_nothing(tmp_path):
    assert server._newest_log(tmp_path) is None


def test_an_empty_logs_folder_is_not_a_log(tmp_path):
    (tmp_path / "logs").mkdir()
    assert server._newest_log(tmp_path) is None


def test_files_that_are_not_logs_are_left_alone(tmp_path):
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "notes.txt").write_text("not a log")
    (tmp_path / "logs" / "summary.json").write_text("{}")
    assert server._newest_log(tmp_path) is None


def test_a_directory_named_like_a_log_is_not_mistaken_for_one(tmp_path):
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "archive.log").mkdir()
    assert server._newest_log(tmp_path) is None
