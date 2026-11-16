"""
Logging to both stdout and a run log file.

Two things matter here beyond ordinary logging:

1. **Provenance.** A docking run makes dozens of silent choices (which
   protonation backend was used, where the box came from, which ligands were
   skipped). All of them go to the log at INFO so the run can be
   reconstructed afterwards. `log_decision` exists to make those entries
   visually findable.

2. **Reproducibility.** The run log opens with a full environment banner --
   versions of every dependency, the exact command line, the resolved
   config. This is what you paste into a methods section.
"""

from __future__ import annotations

import logging
import os
import platform
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

LOGGER_NAME = "vinakit"

_RICH_AVAILABLE = False
try:  # pragma: no cover - cosmetic only
    from rich.console import Console
    from rich.logging import RichHandler

    _RICH_AVAILABLE = True
except Exception:  # pragma: no cover
    Console = None  # type: ignore[assignment]
    RichHandler = None  # type: ignore[assignment]


#: A marker prefix for decisions worth finding later with grep.
DECISION = "DECISION"


class _PlainFormatter(logging.Formatter):
    """File formatter: timestamped, level-tagged, no colour."""

    def __init__(self) -> None:
        super().__init__(
            fmt="%(asctime)s %(levelname)-8s %(name)-28s %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )


class _ConsoleFormatter(logging.Formatter):
    """Console formatter: terse, since the file keeps the full record."""

    def __init__(self) -> None:
        super().__init__(fmt="%(levelname)-8s %(message)s")

    def format(self, record: logging.LogRecord) -> str:
        # INFO is the normal running commentary; don't shout its level.
        if record.levelno == logging.INFO:
            return str(record.getMessage())
        return super().format(record)


def setup_logging(
    log_file: Optional[Path] = None,
    *,
    verbose: bool = False,
    quiet: bool = False,
) -> logging.Logger:
    """Configure the package logger. Safe to call more than once."""
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(logging.DEBUG)
    # Remove handlers from any previous call so repeated setup in tests or
    # in a REPL doesn't duplicate every line.
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()
    logger.propagate = False

    console_level = (
        logging.DEBUG if verbose else logging.WARNING if quiet else logging.INFO
    )

    if _RICH_AVAILABLE and not quiet and sys.stderr.isatty():
        console_handler: logging.Handler = RichHandler(
            console=Console(stderr=True),
            show_time=False,
            show_path=False,
            markup=False,
            rich_tracebacks=True,
        )
        console_handler.setFormatter(logging.Formatter("%(message)s"))
    else:
        console_handler = logging.StreamHandler(stream=sys.stderr)
        console_handler.setFormatter(_ConsoleFormatter())
    console_handler.setLevel(console_level)
    logger.addHandler(console_handler)

    if log_file is not None:
        log_file = Path(log_file)
        log_file.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.FileHandler(log_file, mode="a", encoding="utf-8")
        file_handler.setFormatter(_PlainFormatter())
        file_handler.setLevel(logging.DEBUG)
        logger.addHandler(file_handler)

    return logger


def get_logger(suffix: str = "") -> logging.Logger:
    """Child logger, e.g. get_logger('receptor')."""
    return logging.getLogger(
        f"{LOGGER_NAME}.{suffix}" if suffix else LOGGER_NAME
    )


def log_decision(logger: logging.Logger, what: str, why: str) -> None:
    """Record a consequential automatic choice.

    Docking pipelines fail quietly: a box placed on a buffer molecule or a
    ligand silently dropped will not raise, it will just give a wrong answer.
    Every such choice goes through here so the log can be audited.
    """
    logger.info("%s: %s -- %s", DECISION, what, why)


def log_banner(logger: logging.Logger, argv: Optional[list[str]] = None) -> None:
    """Write the reproducibility banner at the start of a run."""
    from . import __version__
    from . import deps
    from . import interpreters

    logger.info("=" * 72)
    logger.info("vinakit %s", __version__)
    logger.info(
        "started  : %s",
        datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
    )
    logger.info("command  : %s", " ".join(argv if argv else sys.argv))
    logger.info("cwd      : %s", Path.cwd())
    logger.info(
        "platform : %s %s (%s)",
        platform.system(),
        platform.release(),
        platform.machine(),
    )
    logger.info("python   : %s", sys.version.split()[0])
    logger.info("executable: %s", sys.executable)

    logger.info("-" * 72)
    logger.info("dependency versions:")
    for dep, ok, detail in deps.report():
        mark = "ok  " if ok else ("MISS" if dep.required else "--  ")
        logger.info("  [%s] %-28s %s", mark, dep.name, detail)

    logger.info("-" * 72)
    for line in interpreters.describe_environment().splitlines():
        logger.info("%s", line)
    logger.info("=" * 72)


def default_log_path(outdir: Path, stem: str = "vinakit") -> Path:
    """A timestamped log path inside the run's output directory."""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return Path(outdir) / "logs" / f"{stem}-{stamp}.log"


def is_interactive() -> bool:
    """True when it is safe to prompt the user.

    Requires a real terminal on both ends and the absence of the usual CI
    environment markers, so a queued cluster job never blocks on a prompt.
    """
    if os.environ.get("VINAKIT_NONINTERACTIVE"):
        return False
    if any(
        os.environ.get(var)
        for var in ("CI", "GITHUB_ACTIONS", "SLURM_JOB_ID", "PBS_JOBID",
                    "LSB_JOBID", "SGE_TASK_ID")
    ):
        return False
    try:
        return sys.stdin.isatty() and sys.stderr.isatty()
    except Exception:  # pragma: no cover
        return False
