"""Tests for in-place updating.

These build real git repositories in a temporary directory and run the real
``git``, because every interesting case here is a property of git's own
behaviour -- what counts as a fast-forward, what a dirty tree is, what
happens on a detached HEAD -- and a mocked subprocess would only test the
mock. Nothing touches the network: the "remote" is a second directory on
disk, which git treats exactly like any other.

The cases that matter are the refusals. An updater that fast-forwards a
clean repository is easy; one that declines to touch a tree with
uncommitted work in it, and says why, is what keeps the feature from
costing somebody their afternoon.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vinakit import update as update_mod  # noqa: E402


def git(repo: Path, *arguments: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(repo), *arguments],
        capture_output=True,
        text=True,
        check=True,
        env={
            **os.environ,
            "GIT_AUTHOR_NAME": "test",
            "GIT_AUTHOR_EMAIL": "test@example.invalid",
            "GIT_COMMITTER_NAME": "test",
            "GIT_COMMITTER_EMAIL": "test@example.invalid",
        },
    )
    return done.stdout.strip()


@pytest.fixture
def pair(tmp_path, monkeypatch):
    """An origin with two commits, and a clone sitting on the first."""
    origin = tmp_path / "origin"
    origin.mkdir()
    git(origin, "init", "--quiet", "--initial-branch=main")
    (origin / "pyproject.toml").write_text("[project]\nname = 'vinakit'\n")
    (origin / "environment.yml").write_text("name: vinakit\n")
    git(origin, "add", "-A")
    git(origin, "commit", "--quiet", "-m", "first")

    clone = tmp_path / "clone"
    git(tmp_path, "clone", "--quiet", str(origin), str(clone))

    (origin / "README.md").write_text("something new\n")
    git(origin, "add", "-A")
    git(origin, "commit", "--quiet", "-m", "second: a change worth having")

    monkeypatch.setattr(update_mod, "repo_root", lambda: clone)
    return origin, clone


def test_reports_how_far_behind(pair):
    _, clone = pair
    state = update_mod.status(fetch=True)

    assert state.behind == 1
    assert state.ahead == 0
    assert state.dirty is False
    assert state.updatable is True
    assert state.blocked_because == ""
    assert [c["subject"] for c in state.commits] == ["second: a change worth having"]


def test_up_to_date_has_nothing_to_say(pair):
    _, clone = pair
    # The clone was made before the second commit, so its origin/main is
    # stale until it fetches; merging the stale ref would be a no-op.
    git(clone, "fetch", "--quiet", "origin")
    git(clone, "merge", "--ff-only", "origin/main")

    state = update_mod.status(fetch=True)
    assert state.behind == 0
    assert state.updatable is False
    assert state.blocked_because == ""


def test_refuses_to_touch_uncommitted_work(pair):
    _, clone = pair
    (clone / "pyproject.toml").write_text("[project]\nname = 'mine now'\n")

    state = update_mod.status(fetch=True)
    assert state.dirty is True
    assert state.updatable is False
    assert "uncommitted" in state.blocked_because

    result = update_mod.apply()
    assert result["ok"] is False
    assert "uncommitted" in result["error"]
    # The point of refusing: the change is still there afterwards.
    assert "mine now" in (clone / "pyproject.toml").read_text()
    assert git(clone, "log", "--oneline", "-1").endswith("first")


def test_refuses_a_branch_that_has_diverged(pair):
    _, clone = pair
    git(clone, "commit", "--quiet", "--allow-empty", "-m", "a local commit")

    state = update_mod.status(fetch=True)
    assert state.ahead == 1
    assert state.behind == 1
    assert state.updatable is False
    assert "fast-forward" in state.blocked_because

    result = update_mod.apply()
    assert result["ok"] is False
    # Nothing was merged on the user's behalf.
    assert git(clone, "log", "--oneline", "-1").endswith("a local commit")


def test_untracked_files_are_not_dirt(pair):
    """A stray file in the tree should not block an update."""
    _, clone = pair
    (clone / "notes-to-self.txt").write_text("scratch\n")

    state = update_mod.status(fetch=True)
    assert state.dirty is False
    assert state.updatable is True


def test_detached_head_is_reported_not_guessed(pair):
    _, clone = pair
    head = git(clone, "rev-parse", "HEAD")
    git(clone, "checkout", "--quiet", head)

    state = update_mod.status(fetch=True)
    assert state.updatable is False
    assert "detached" in state.error


def test_applies_a_fast_forward(pair, monkeypatch):
    origin, clone = pair
    # pyproject did not change between the two commits, so no reinstall is
    # attempted; that it is not attempted is part of what is asserted.
    calls = []
    monkeypatch.setattr(
        update_mod.subprocess,
        "run",
        _recording(update_mod.subprocess.run, calls),
    )

    result = update_mod.apply()

    assert result["ok"] is True
    assert result["restart_required"] is True
    assert result["rerun_installer"] is False
    assert git(clone, "log", "--oneline", "-1").endswith("a change worth having")
    assert not any("pip" in " ".join(map(str, call)) for call in calls)


def test_a_changed_environment_file_asks_for_the_installer(pair):
    origin, clone = pair
    (origin / "environment.yml").write_text("name: vinakit\n# a new dependency\n")
    git(origin, "add", "-A")
    git(origin, "commit", "--quiet", "-m", "add a dependency")

    result = update_mod.apply()

    assert result["ok"] is True
    assert result["rerun_installer"] is True
    assert any("conda environment" in step["what"] for step in result["steps"])


def test_not_a_clone_says_so(monkeypatch):
    monkeypatch.setattr(update_mod, "repo_root", lambda: None)

    state = update_mod.status(fetch=True)
    assert state.repo is None
    assert "git clone" in state.error

    result = update_mod.apply()
    assert result["ok"] is False


def _recording(original, calls):
    def recorder(command, *args, **kwargs):
        calls.append(command)
        return original(command, *args, **kwargs)

    return recorder
