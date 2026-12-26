"""
Background job management for the desktop app.

Why jobs run in a subprocess
----------------------------

Every pipeline stage runs as ``python -m vinakit ... --non-interactive`` in
a child process rather than as a function call inside the server. That costs
a process launch and buys four things that matter here:

* **The server survives a bad structure.** RDKit, Open Babel and MODELLER
  are C extensions; a segfault in any of them takes down the whole
  interpreter. In-process, one malformed PDB would kill the UI with it.
* **Cancellation actually works.** A docking run is a tight C loop with no
  Python bytecode executing, so there is no point at which a thread could
  notice a stop flag. Killing a process group works at any moment.
* **The log is the product.** The pipeline's reasoning -- every DECISION
  line, every warning -- goes to stdout, so capturing stdout captures the
  record the user needs to see, in the order it happened.
* **Runs are reproducible outside the app.** The exact command is recorded
  and can be pasted into a terminal. A GUI that cannot tell you what it ran
  is not usable for work that has to be written up.

The pipeline is interactive by design, and the app always passes
``--non-interactive``. That is a real restriction and it is surfaced:
in that mode the toolkit takes documented defaults and logs each as a
DECISION line, except for site selection, which fails rather than silently
docking blind. The UI reads those DECISION lines back out and shows them,
so an automatic choice is visible rather than buried.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import signal
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

from ..logging_setup import get_logger
from .launcher import PIPELINE_FLAG

log = get_logger("app.jobs")


#: Lines the pipeline emits that the UI promotes out of the raw log.
_DECISION = re.compile(r"\bDECISION:\s*(?P<text>.+)$")
_CHECK = re.compile(r"^\s*\[(?P<verdict>PASS|FAIL|WARN)\]\s*(?P<text>.+)$")
#: tqdm-style progress, e.g. "docking:  50%|##### | 1/2".
_PROGRESS = re.compile(r"(?P<label>[\w -]+):\s*(?P<pct>\d+)%\|.*?\|\s*(?P<done>\d+)/(?P<total>\d+)")

#: How many log lines to keep per job. A large screen can emit a great many;
#: the full log is always on disk in the run directory, so the in-memory
#: copy only has to serve the live view.
MAX_LOG_LINES = 5000


@dataclass
class Check:
    """One validation check the pipeline reported."""

    verdict: str
    text: str


@dataclass
class Job:
    """One pipeline invocation."""

    id: str
    command: list[str]
    outdir: str
    kind: str = "screen"
    label: str = ""
    status: str = "queued"  # queued|running|succeeded|failed|cancelled
    created: float = field(default_factory=time.time)
    started: Optional[float] = None
    finished: Optional[float] = None
    returncode: Optional[int] = None
    error: str = ""

    #: Rolling log, newest last.
    log_lines: list[str] = field(default_factory=list)
    #: Automatic choices the pipeline made, extracted from DECISION lines.
    decisions: list[str] = field(default_factory=list)
    #: Validation checks, extracted from [PASS]/[FAIL]/[WARN] lines.
    checks: list[Check] = field(default_factory=list)
    #: Latest progress reading, if the stage reports one.
    progress: Optional[dict[str, Any]] = None
    #: Current stage label for the UI.
    stage: str = ""

    def as_dict(self, include_log: bool = False) -> dict[str, Any]:
        data = {
            "id": self.id,
            "kind": self.kind,
            "label": self.label,
            "status": self.status,
            "outdir": self.outdir,
            "created": self.created,
            "started": self.started,
            "finished": self.finished,
            "returncode": self.returncode,
            "error": self.error,
            "decisions": list(self.decisions),
            "checks": [asdict(c) for c in self.checks],
            "progress": self.progress,
            "stage": self.stage,
            "command": " ".join(shlex.quote(part) for part in self.command),
            "n_log_lines": len(self.log_lines),
            "elapsed": (
                (self.finished or time.time()) - self.started
                if self.started
                else 0.0
            ),
        }
        if include_log:
            data["log"] = list(self.log_lines)
        return data


class JobManager:
    """Owns every running and finished job for this app session."""

    def __init__(self, workspace: Path, python: Optional[str] = None) -> None:
        self.workspace = Path(workspace)
        self.workspace.mkdir(parents=True, exist_ok=True)
        #: The interpreter that runs the pipeline. Defaults to the one
        #: running the server, which in a packaged app is the bundled one.
        self.python = python or sys.executable
        self._jobs: dict[str, Job] = {}
        self._processes: dict[str, subprocess.Popen] = {}
        self._lock = threading.RLock()
        #: Per-job condition, so streaming clients can wait rather than poll.
        self._events: dict[str, threading.Event] = {}

    # -- lifecycle ---------------------------------------------------------

    def submit(
        self,
        args: list[str],
        *,
        kind: str,
        label: str = "",
        outdir: Optional[Path] = None,
        env: Optional[dict[str, str]] = None,
    ) -> Job:
        """Start the vinakit CLI with ``args`` in the background."""
        job_id = uuid.uuid4().hex[:12]
        run_dir = Path(outdir) if outdir else self.workspace / job_id
        run_dir.mkdir(parents=True, exist_ok=True)

        # A frozen bundle has no interpreter to spawn: ``sys.executable`` is
        # the bundle itself, which only understands the app's own arguments.
        # It re-enters itself as the CLI through the launcher's sentinel flag.
        if getattr(sys, "frozen", False):
            command = [self.python, PIPELINE_FLAG, *args]
        else:
            command = [self.python, "-m", "vinakit", *args]
        job = Job(
            id=job_id,
            command=command,
            outdir=str(run_dir),
            kind=kind,
            label=label,
        )

        with self._lock:
            self._jobs[job_id] = job
            self._events[job_id] = threading.Event()

        thread = threading.Thread(
            target=self._run, args=(job, env or {}), daemon=True, name=f"job-{job_id}"
        )
        thread.start()
        return job

    def _run(self, job: Job, extra_env: dict[str, str]) -> None:
        environment = os.environ.copy()
        environment.update(extra_env)
        # Unbuffered, so the live log is actually live rather than arriving
        # in 8 KiB blocks at the end of a twenty-minute docking run.
        environment["PYTHONUNBUFFERED"] = "1"
        # Jobs run with the workspace as their working directory, so an
        # uninstalled source checkout would not be importable from there.
        # Putting the package's own parent on the path makes `python -m
        # vinakit` work whether the toolkit was pip-installed, frozen into a
        # bundle, or is simply being run from a clone.
        package_root = str(Path(__file__).resolve().parents[2])
        existing = environment.get("PYTHONPATH", "")
        if package_root not in existing.split(os.pathsep):
            environment["PYTHONPATH"] = (
                f"{package_root}{os.pathsep}{existing}" if existing else package_root
            )

        # The interpreter's own bin/Scripts directory holds the console
        # scripts and binaries installed alongside it -- `vina` among them.
        # A GUI launched from the Finder or the Start menu inherits a
        # minimal PATH that does not include the virtualenv, so without this
        # the app reports Vina as missing on a machine where it is installed.
        #
        # Deliberately NOT resolve(): a virtualenv's bin/python is a symlink
        # to the base interpreter, so resolving it yields the base
        # installation's bin directory and misses everything pip put in the
        # virtualenv -- which is where `vina` actually is.
        path_entries = [p for p in environment.get("PATH", "").split(os.pathsep) if p]
        for candidate in self._script_dirs():
            if candidate not in path_entries:
                path_entries.insert(0, candidate)
        environment["PATH"] = os.pathsep.join(path_entries)
        # The pipeline's own progress bars detect a non-tty and simplify;
        # that is what we want, since the UI renders progress itself.
        environment.setdefault("VINAKIT_NO_COLOR", "1")

        job.status = "running"
        job.started = time.time()
        self._notify(job.id)

        try:
            process = subprocess.Popen(
                job.command,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                cwd=str(self.workspace),
                env=environment,
                # New process group, so cancelling kills Vina's children too
                # rather than orphaning a docking run that keeps burning CPU.
                start_new_session=True,
            )
        except OSError as exc:
            job.status = "failed"
            job.error = f"could not start the pipeline: {exc}"
            job.finished = time.time()
            self._notify(job.id)
            return

        with self._lock:
            self._processes[job.id] = process

        assert process.stdout is not None
        for raw in process.stdout:
            self._consume(job, raw.rstrip("\n"))

        process.wait()
        job.returncode = process.returncode

        with self._lock:
            self._processes.pop(job.id, None)

        if job.status == "cancelled":
            pass
        elif process.returncode == 0:
            job.status = "succeeded"
        else:
            job.status = "failed"
            if not job.error:
                job.error = self._explain_failure(job)

        job.finished = time.time()
        self._notify(job.id)

    def _consume(self, job: Job, line: str) -> None:
        """Record one output line and pull structured information from it."""
        # tqdm writes progress with carriage returns; keep only the last
        # segment so the log does not fill with partial bars.
        if "\r" in line:
            line = line.rsplit("\r", 1)[-1]
        if not line.strip():
            return

        job.log_lines.append(line)
        if len(job.log_lines) > MAX_LOG_LINES:
            # Drop from the front, noting that we did, so nobody reads the
            # in-app log as complete when it is not.
            del job.log_lines[: len(job.log_lines) - MAX_LOG_LINES]
            job.log_lines[0] = (
                "[earlier lines trimmed from this view -- the full log is in "
                "the run's logs/ directory]"
            )

        match = _DECISION.search(line)
        if match:
            text = match.group("text").strip()
            if text not in job.decisions:
                job.decisions.append(text)

        match = _CHECK.match(line)
        if match:
            job.checks.append(
                Check(verdict=match.group("verdict"), text=match.group("text").strip())
            )

        match = _PROGRESS.search(line)
        if match:
            done, total = int(match.group("done")), int(match.group("total"))
            job.progress = {
                "label": match.group("label").strip(),
                "done": done,
                "total": total,
                "percent": int(match.group("pct")),
            }
            job.stage = match.group("label").strip()

        self._notify(job.id)

    def _script_dirs(self) -> list[str]:
        """Directories that may hold binaries installed beside the engine.

        A GUI launched from the Finder or the Start menu inherits a minimal
        PATH that does not include the environment the app was installed
        into, so a perfectly good Vina looks missing. Both the interpreter's
        own directory and the environment's configured scripts directory are
        offered, because on Windows they differ (``Scripts`` vs the
        interpreter's folder) and on a venv the two can disagree.
        """
        candidates: list[str] = [str(Path(os.path.abspath(self.python)).parent)]
        try:
            import sysconfig

            for key in ("scripts", "purelib"):
                try:
                    value = sysconfig.get_path(key)
                except (KeyError, OSError):
                    continue
                if key == "scripts" and value:
                    candidates.append(value)
        except Exception:  # pragma: no cover - sysconfig is always present
            pass

        seen: set[str] = set()
        ordered: list[str] = []
        for candidate in candidates:
            if candidate and os.path.isdir(candidate) and candidate not in seen:
                seen.add(candidate)
                ordered.append(candidate)
        return ordered

    @staticmethod
    def _explain_failure(job: Job) -> str:
        """Turn the tail of a failed log into something actionable.

        A bare 'exit code 1' tells the user nothing. The pipeline already
        explains itself well in prose, so the most recent ERROR or REFUSED
        line is almost always the real answer.
        """
        recent = job.log_lines[-400:]

        # A Python traceback ends with "SomeError: message", which is the
        # most precise statement of what actually stopped the run.
        for line in reversed(recent):
            match = re.match(
                r"^(?:\w+\.)*(\w*(?:Error|Exception|Refused))\s*:\s*(?P<text>.+)$",
                line.strip(),
            )
            if match:
                return match.group("text").strip()

        for line in reversed(recent):
            if re.search(r"\bERROR\b", line):
                return re.sub(r"^.*\bERROR\b\s*", "", line).strip() or line.strip()

        # REFUSED is checked last on purpose. The pipeline refuses individual
        # repairs -- an over-long loop, say -- and carries on, so a REFUSED
        # line is usually an earlier decision rather than the thing that
        # ended the run. Reporting it as the cause sends the user to fix
        # something that was working as designed.
        for line in reversed(recent):
            if "REFUSED" in line:
                return line.split("REFUSED", 1)[-1].lstrip(": ").strip() or line.strip()

        tail = [l for l in recent[-10:] if l.strip()]
        return tail[-1] if tail else f"exited with code {job.returncode}"

    def cancel(self, job_id: str) -> bool:
        """Stop a running job and everything it started."""
        with self._lock:
            job = self._jobs.get(job_id)
            process = self._processes.get(job_id)

        if job is None or process is None:
            return False

        job.status = "cancelled"
        job.error = "cancelled from the app"
        try:
            # Signal the whole process group: Vina runs as a child and would
            # otherwise keep every core busy after the UI says "stopped".
            os.killpg(os.getpgid(process.pid), signal.SIGTERM)
        except (ProcessLookupError, PermissionError, OSError):
            try:
                process.terminate()
            except OSError:
                return False

        def _hard_kill() -> None:
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(os.getpgid(process.pid), signal.SIGKILL)
                except OSError:
                    pass

        threading.Thread(target=_hard_kill, daemon=True).start()
        self._notify(job_id)
        return True

    # -- queries -----------------------------------------------------------

    def get(self, job_id: str) -> Optional[Job]:
        with self._lock:
            return self._jobs.get(job_id)

    def list(self) -> list[Job]:
        with self._lock:
            return sorted(self._jobs.values(), key=lambda j: j.created, reverse=True)

    def _notify(self, job_id: str) -> None:
        with self._lock:
            event = self._events.get(job_id)
        if event is not None:
            event.set()

    def watch(self, job_id: str, poll: float = 0.25) -> Iterator[dict[str, Any]]:
        """Yield a snapshot whenever the job changes, then stop when it ends.

        Used by the server-sent-events endpoint. The final snapshot is always
        emitted, so a client that connects late still learns the outcome.
        """
        job = self.get(job_id)
        if job is None:
            return

        last_count = -1
        while True:
            with self._lock:
                event = self._events.get(job_id)
            if event is not None:
                event.wait(timeout=poll)
                event.clear()

            snapshot = job.as_dict()
            new_lines = job.log_lines[last_count + 1 :] if last_count >= 0 else list(job.log_lines)
            last_count = len(job.log_lines) - 1
            snapshot["new_lines"] = new_lines
            yield snapshot

            if job.status in {"succeeded", "failed", "cancelled"}:
                return
