"""
Updating an installation in place.

Both installer scripts leave the same thing behind: a git clone with
``pip install -e`` pointing at it. That makes updating mostly a matter of
``git pull`` -- the import path already points at the working tree, so new
Python lands the moment the files change, and the built interface is
committed, so the page changes with it. This module wraps that in the
checks a person should not have to remember.

What it will not do matters more than what it does:

* it never touches a tree with uncommitted changes, because a pull would
  either fail halfway or quietly stash someone's work;
* it only fast-forwards. A branch that has diverged from the remote needs a
  human to decide what happened to it, and merging on their behalf is how
  you lose a commit;
* it never changes the conda environment. Creating and solving one needs
  conda, which the app cannot assume is on its PATH, and a half-solved
  environment is worse than an outdated one. When ``environment.yml``
  changes, it says to run the installer again, which is idempotent.

An installation that is not a git clone -- a plain ``pip install`` from a
tarball, say -- has nothing to pull, and every function here says so rather
than guessing.
"""

from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .logging_setup import get_logger

log = get_logger(__name__)

#: Git is given a hard ceiling so a hung network call cannot wedge the app.
NETWORK_TIMEOUT = 60
LOCAL_TIMEOUT = 20
#: Reinstalling dependencies compiles nothing, but resolving them is slow.
INSTALL_TIMEOUT = 900

#: How many new commit subjects to carry back to the caller. Enough to see
#: what an update contains, few enough not to fill a panel.
LOG_LIMIT = 25


@dataclass
class Step:
    """One command that was run, and how it went."""

    what: str
    ok: bool
    detail: str = ""

    def as_dict(self) -> dict:
        return {"what": self.what, "ok": self.ok, "detail": self.detail}


@dataclass
class Status:
    """Where this installation stands against its remote."""

    #: None when the installation is not an editable git clone.
    repo: Optional[str] = None
    branch: str = ""
    local: str = ""
    remote: str = ""
    behind: int = 0
    ahead: int = 0
    dirty: bool = False
    commits: list[dict] = field(default_factory=list)
    fetched: bool = False
    #: Set when the state is unknown, not when it is merely out of date.
    error: str = ""

    @property
    def updatable(self) -> bool:
        """True when `apply` would do something and is safe to run."""
        return bool(
            self.repo
            and not self.error
            and self.behind > 0
            and self.ahead == 0
            and not self.dirty
        )

    def as_dict(self) -> dict:
        data = {
            "repo": self.repo,
            "branch": self.branch,
            "local": self.local,
            "local_short": self.local[:7],
            "remote": self.remote,
            "remote_short": self.remote[:7],
            "behind": self.behind,
            "ahead": self.ahead,
            "dirty": self.dirty,
            "commits": self.commits,
            "fetched": self.fetched,
            "error": self.error,
            "updatable": self.updatable,
            "blocked": self.blocked_because,
        }
        return data

    @property
    def blocked_because(self) -> str:
        """Why an available update cannot be installed, in one sentence."""
        if not self.repo or self.error or self.behind <= 0:
            return ""
        if self.dirty:
            return (
                "This copy has uncommitted changes, so it is left alone. "
                "Commit or discard them and check again."
            )
        if self.ahead > 0:
            plural = "commit" if self.ahead == 1 else "commits"
            return (
                f"This copy has {self.ahead} {plural} that the remote does "
                "not, so the update is not a fast-forward. Sort that out by "
                "hand rather than letting the app merge for you."
            )
        return ""


def _git(repo: Path, *arguments: str, timeout: int = LOCAL_TIMEOUT) -> subprocess.CompletedProcess:
    """Run git in ``repo``. Never raises; the caller reads returncode."""
    command = ["git", "-C", str(repo), *arguments]
    log.debug("running %s", " ".join(command))
    try:
        return subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=timeout,
            # A pull that stops to ask for a password would hang the app
            # until the timeout; failing immediately is far better, and the
            # message says authentication was refused.
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0"},
        )
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(command, 124, "", f"git timed out after {timeout}s")
    except OSError as error:  # git itself is missing
        return subprocess.CompletedProcess(command, 127, "", str(error))


def repo_root() -> Optional[Path]:
    """The git clone this installation imports from, if it is one.

    An editable install puts the package inside the clone, so the directory
    above it is the repository. A wheel install puts it in site-packages,
    where there is no ``.git`` and nothing to update.
    """
    if getattr(sys, "frozen", False):
        return None
    package = Path(__file__).resolve().parent
    candidate = package.parent
    if (candidate / ".git").exists() and (candidate / "pyproject.toml").is_file():
        return candidate
    return None


def status(fetch: bool = True) -> Status:
    """Compare this installation with its remote.

    With ``fetch`` false it reports against whatever was last fetched, which
    costs nothing and is what a page refresh should do.
    """
    repo = repo_root()
    if repo is None:
        return Status(
            error=(
                "This copy was not installed from a git clone, so there is "
                "nothing to pull. Reinstall with install.sh or install.ps1 "
                "to get updates this way."
            )
        )

    state = Status(repo=str(repo))

    head = _git(repo, "rev-parse", "HEAD")
    if head.returncode != 0:
        state.error = f"could not read the current commit: {head.stderr.strip()}"
        return state
    state.local = head.stdout.strip()

    branch = _git(repo, "rev-parse", "--abbrev-ref", "HEAD")
    state.branch = branch.stdout.strip() if branch.returncode == 0 else ""
    if state.branch == "HEAD":
        state.error = (
            "This copy is on a detached HEAD rather than a branch, so there "
            "is no remote to compare it with. Check out a branch first."
        )
        return state

    dirty = _git(repo, "status", "--porcelain", "--untracked-files=no")
    state.dirty = bool(dirty.stdout.strip()) if dirty.returncode == 0 else False

    if fetch:
        fetched = _git(repo, "fetch", "--quiet", "origin", timeout=NETWORK_TIMEOUT)
        state.fetched = fetched.returncode == 0
        if not state.fetched:
            state.error = f"could not reach the remote: {fetched.stderr.strip() or 'git fetch failed'}"
            return state

    upstream = f"origin/{state.branch}"
    remote = _git(repo, "rev-parse", upstream)
    if remote.returncode != 0:
        state.error = (
            f"the branch {state.branch} has no {upstream} to compare with, "
            "so this copy cannot tell whether it is out of date"
        )
        return state
    state.remote = remote.stdout.strip()

    counts = _git(repo, "rev-list", "--left-right", "--count", f"HEAD...{upstream}")
    if counts.returncode == 0:
        parts = counts.stdout.split()
        if len(parts) == 2:
            state.ahead, state.behind = int(parts[0]), int(parts[1])

    if state.behind:
        subjects = _git(
            repo,
            "log",
            "--no-merges",
            f"--max-count={LOG_LIMIT}",
            "--date=short",
            "--pretty=format:%h\x1f%ad\x1f%s",
            f"HEAD..{upstream}",
        )
        if subjects.returncode == 0:
            for line in subjects.stdout.splitlines():
                fields = line.split("\x1f")
                if len(fields) == 3:
                    state.commits.append(
                        {"sha": fields[0], "date": fields[1], "subject": fields[2]}
                    )
    return state


def _changed_between(repo: Path, old: str, new: str, path: str) -> bool:
    """Whether ``path`` differs between two commits."""
    diff = _git(repo, "diff", "--name-only", f"{old}..{new}", "--", path)
    return diff.returncode == 0 and bool(diff.stdout.strip())


def apply(extras: str = "app,analysis") -> dict:
    """Fast-forward this installation and reinstall if it has to.

    Returns the steps taken, whether the app needs restarting, and whether
    the conda environment now needs the installer run over it again.
    """
    state = status(fetch=True)
    steps: list[Step] = []

    if state.repo is None or state.error:
        return {
            "ok": False,
            "error": state.error or "this copy cannot be updated in place",
            "steps": [],
            "restart_required": False,
            "rerun_installer": False,
            "status": state.as_dict(),
        }
    if state.behind == 0:
        return {
            "ok": True,
            "error": "",
            "steps": [Step("already up to date", True).as_dict()],
            "restart_required": False,
            "rerun_installer": False,
            "status": state.as_dict(),
        }
    if not state.updatable:
        return {
            "ok": False,
            "error": state.blocked_because,
            "steps": [],
            "restart_required": False,
            "rerun_installer": False,
            "status": state.as_dict(),
        }

    repo = Path(state.repo)
    before = state.local

    pull = _git(repo, "merge", "--ff-only", f"origin/{state.branch}", timeout=NETWORK_TIMEOUT)
    if pull.returncode != 0:
        steps.append(Step("fast-forward", False, pull.stderr.strip() or pull.stdout.strip()))
        return {
            "ok": False,
            "error": "the fast-forward failed, so nothing was changed",
            "steps": [s.as_dict() for s in steps],
            "restart_required": False,
            "rerun_installer": False,
            "status": status(fetch=False).as_dict(),
        }

    after = _git(repo, "rev-parse", "HEAD").stdout.strip()
    steps.append(Step(f"updated {before[:7]} to {after[:7]}", True, f"{state.behind} commits"))

    # Dependencies. pyproject changing means the metadata an editable
    # install resolved against has moved, so pip has to see it again; a
    # changed environment.yml needs conda, which this process cannot assume
    # it has, and so is reported rather than attempted.
    rerun_installer = _changed_between(repo, before, after, "environment.yml")

    if _changed_between(repo, before, after, "pyproject.toml"):
        target = f".[{extras}]" if extras else "."
        try:
            installed = subprocess.run(
                [sys.executable, "-m", "pip", "install", "-e", target, "--quiet"],
                cwd=str(repo),
                capture_output=True,
                text=True,
                timeout=INSTALL_TIMEOUT,
            )
            steps.append(
                Step(
                    "reinstalled python dependencies",
                    installed.returncode == 0,
                    (installed.stderr or installed.stdout).strip()[-400:],
                )
            )
        except subprocess.TimeoutExpired:
            steps.append(Step("reinstalled python dependencies", False, "pip timed out"))
    else:
        steps.append(Step("python dependencies unchanged", True))

    if rerun_installer:
        steps.append(
            Step(
                "the conda environment needs updating",
                True,
                "environment.yml changed in this update. Run install.sh "
                "(or install.ps1) again to apply it -- a second run only "
                "adds what is missing.",
            )
        )

    return {
        "ok": all(step.ok for step in steps),
        "error": "",
        "steps": [step.as_dict() for step in steps],
        "restart_required": True,
        "rerun_installer": rerun_installer,
        "status": status(fetch=False).as_dict(),
    }
