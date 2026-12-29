"""
Running AutoDock Vina.

Two backends: the Python bindings when importable, otherwise the binary via
subprocess. The binary path is the usual one on macOS arm64, where the
bindings need a Boost/SWIG build that rarely succeeds. Both produce
identical results -- the binary just costs one process launch per ligand.

Parallelism
-----------

Work is distributed across ligands, with each Vina job given a small,
fixed CPU count. That is deliberately the opposite of Vina's own default
behaviour:

Vina parallelises *within* one docking job by running independent Monte
Carlo runs concurrently. Giving one job all 10 cores and docking ligands
serially is slower in wall-clock terms than docking 10 ligands at once with
one core each, because per-job setup (grid map construction) is repeated
either way but is single-threaded. More importantly, ``cpu`` changes the
number of MC runs and therefore the *result*: scores from a run with
``cpu=1`` are not bit-identical to ``cpu=8`` even at the same seed. Pinning
``cpu`` to a fixed value keeps a screen internally consistent and
reproducible.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional, Sequence

from . import defaults, deps
from .gridbox import GridBox
from .logging_setup import get_logger, log_decision

log = get_logger("docking")


class DockingError(RuntimeError):
    """A docking job failed."""


# ---------------------------------------------------------------------------
# Results
# ---------------------------------------------------------------------------


@dataclass
class Pose:
    """One binding mode from a Vina run."""

    mode: int
    affinity: float
    #: RMSD of this mode from mode 1, lower bound, as Vina reports it.
    rmsd_lb: float = 0.0
    rmsd_ub: float = 0.0


@dataclass
class DockingResult:
    """Outcome of docking one ligand."""

    ligand_name: str
    ligand_pdbqt: Path
    out_pdbqt: Optional[Path] = None
    poses: list[Pose] = field(default_factory=list)
    seed: int = defaults.DEFAULT_SEED
    exhaustiveness: int = defaults.EXHAUSTIVENESS_SCREEN
    #: Wall-clock seconds.
    runtime: float = 0.0
    ok: bool = True
    error: str = ""
    #: Raw Vina stdout, kept for the log.
    output: str = ""
    backend: str = "binary"

    @property
    def best_affinity(self) -> Optional[float]:
        return self.poses[0].affinity if self.poses else None

    @property
    def n_poses(self) -> int:
        return len(self.poses)

    @property
    def score_spread(self) -> Optional[float]:
        """Best-to-worst affinity range across reported modes."""
        if len(self.poses) < 2:
            return None
        return self.poses[-1].affinity - self.poses[0].affinity


# ---------------------------------------------------------------------------
# Backend selection
# ---------------------------------------------------------------------------


def choose_backend(preference: str = "auto") -> str:
    """Pick 'python' or 'binary'."""
    if preference == "python":
        deps.require("vina_python", reason="dock with the Vina Python bindings")
        return "python"
    if preference == "binary":
        deps.require("vina_binary", reason="dock with the Vina binary")
        return "binary"

    if deps.have("vina_python"):
        return "python"
    if deps.have("vina_binary"):
        return "binary"

    raise DockingError(_no_vina_message())


def _system_locations_line() -> str:
    """The usual install locations, naming only the ones that are there.

    _system_binary_dirs returns the same POSIX list on every platform, so
    on Linux it includes /opt/homebrew/bin and /opt/local/bin -- Homebrew
    and MacPorts. Searching them costs nothing and finds nothing, but
    printing them to a Linux user as "the usual install locations" is a
    false statement about their system, and sends them looking in a
    directory their machine has no reason to have. Only directories that
    exist are named; when none do, the line says so rather than listing
    paths that are not there.
    """
    present = [d for d in deps._system_binary_dirs() if d.is_dir()]
    if not present:
        return "the usual install locations (none of them exist on this machine)"
    return "the usual install locations (%s)" % ", ".join(
        str(d) for d in present[:4]
    )


def _no_vina_message(*, os_name: str = "", platform: str = "") -> str:
    """Why Vina was not found, where it was looked for, and what to do.

    The old wording told everybody to run ``brew install``, which is not a
    command on Windows and not the usual answer on Linux, and it never
    mentioned ``VINAKIT_VINA`` -- the override that exists for exactly the
    case where a binary is already on the machine somewhere this does not
    look. Somebody holding a working Vina was told to install another one.
    """
    # Kept in step with deps.find_vina, which checks more than PATH: a
    # message that says it looked only there, when it also searched this
    # environment and the usual install locations, sends somebody to
    # check the one place that was least likely to be the problem.
    # Taken as arguments so a test can ask for another platform's advice
    # without patching os.name, which breaks any Path() built afterwards:
    # a WindowsPath cannot be instantiated on Linux, so patching the name
    # made the function raise instead of answering.
    os_name = os_name or os.name
    platform = platform or sys.platform

    looked = [
        # os.path.dirname rather than Path, so this holds for a caller
        # asking about a platform other than the one it runs on.
        "this environment (%s)" % os.path.dirname(sys.executable),
        "PATH",
        _system_locations_line(),
    ]
    if getattr(sys, "frozen", False):
        looked.insert(0, "the folder holding this application")

    lines = [
        "AutoDock Vina is not available.",
        "  Looked in:",
        *[f"    - {place}" for place in looked],
        "",
        "  If Vina is already on this machine, point at it directly:",
    ]
    if os_name == "nt":
        lines += [
            '    set VINAKIT_VINA=C:\\path\\to\\vina.exe',
            "    (or setx to keep it for future sessions)",
            "",
            "  To install one:",
            "    python packaging/install_vina.py",
            "    or download from "
            "https://github.com/ccsb-scripps/AutoDock-Vina/releases",
        ]
    else:
        manager = (
            "brew install autodock-vina"
            if platform == "darwin"
            else "conda install -c conda-forge vina"
        )
        lines += [
            "    export VINAKIT_VINA=/path/to/vina",
            "",
            "  To install one:",
            f"    {manager}",
            "    or python packaging/install_vina.py",
            "    or download from "
            "https://github.com/ccsb-scripps/AutoDock-Vina/releases",
        ]
    lines += [
        "",
        "  The Python bindings also work: python -m pip install vina",
        "    (needs Boost and SWIG, and often fails on macOS arm64 --",
        "     prefer the binary there)",
        "",
        "  vinakit doctor reports which of these it can see.",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Output parsing
# ---------------------------------------------------------------------------

#: One numeric field of Vina's result table.
#:
#: The decimal point is optional, and that is the whole point of writing
#: this out rather than inlining ``-?\d+\.\d+``. Vina 1.2.5 prints the
#: reference row's two RMSD columns as a bare ``0``, not ``0.000``:
#:
#:        1       -5.923          0          0
#:        2       -5.605      2.857      4.634
#:
#: A pattern that insists on a decimal point therefore fails to match mode
#: 1 and silently matches every other row, so the best pose vanishes from
#: the table and mode 2 is reported as the best affinity. That shifts every
#: score by the gap between the first two modes and can reorder a whole
#: screen. Trailing columns are also sometimes printed to fewer than three
#: decimals (``4.34``), which the old pattern happened to accept.
_NUMBER = r"-?\d+(?:\.\d+)?"

#: Vina's result table rows look like:
#:    1       -9.123          0.000      0.000
_TABLE_ROW = re.compile(
    rf"^\s*(\d+)\s+({_NUMBER})\s+({_NUMBER})\s+({_NUMBER})\s*$"
)

#: In the output PDBQT, each model carries its score in a REMARK.
_RESULT_REMARK = re.compile(
    rf"REMARK\s+VINA\s+RESULT:\s*({_NUMBER})\s+({_NUMBER})\s+({_NUMBER})"
)


def parse_vina_stdout(text: str) -> list[Pose]:
    """Extract poses from Vina's console output."""
    poses: list[Pose] = []
    for line in text.splitlines():
        match = _TABLE_ROW.match(line)
        if not match:
            continue
        mode, affinity, rmsd_lb, rmsd_ub = match.groups()
        poses.append(
            Pose(
                mode=int(mode),
                affinity=float(affinity),
                rmsd_lb=float(rmsd_lb),
                rmsd_ub=float(rmsd_ub),
            )
        )
    poses.sort(key=lambda p: p.mode)
    return poses


def parse_out_pdbqt(path: Path) -> list[Pose]:
    """Extract poses from an output PDBQT.

    More reliable than parsing stdout when Vina's console formatting
    changes between versions, and it is the only option when stdout was not
    captured.
    """
    poses: list[Pose] = []
    mode = 0
    for line in Path(path).read_text().splitlines():
        match = _RESULT_REMARK.search(line)
        if match:
            mode += 1
            affinity, rmsd_lb, rmsd_ub = match.groups()
            poses.append(
                Pose(
                    mode=mode,
                    affinity=float(affinity),
                    rmsd_lb=float(rmsd_lb),
                    rmsd_ub=float(rmsd_ub),
                )
            )
    return poses


def split_poses(
    out_pdbqt: Path,
    outdir: Path,
    *,
    stem: Optional[str] = None,
    max_poses: Optional[int] = None,
) -> list[Path]:
    """Split a multi-model output PDBQT into one file per pose.

    Needed because the interaction-analysis tools expect a single
    conformation, and because exporting "the top pose" means extracting one
    model.
    """
    out_pdbqt = Path(out_pdbqt)
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    stem = stem or out_pdbqt.stem

    written: list[Path] = []
    current: list[str] = []
    index = 0

    for line in out_pdbqt.read_text().splitlines():
        if line.startswith("MODEL"):
            current = []
            continue
        if line.startswith("ENDMDL"):
            index += 1
            if max_poses is not None and index > max_poses:
                break
            path = outdir / f"{stem}_pose{index}.pdbqt"
            path.write_text("\n".join(current) + "\n")
            written.append(path)
            current = []
            continue
        current.append(line)

    # A single-model file has no MODEL/ENDMDL wrapper.
    if not written and current:
        path = outdir / f"{stem}_pose1.pdbqt"
        path.write_text("\n".join(current) + "\n")
        written.append(path)

    return written


# ---------------------------------------------------------------------------
# Single-ligand docking
# ---------------------------------------------------------------------------


def dock_one(
    receptor_pdbqt: Path,
    ligand_pdbqt: Path,
    box: GridBox,
    outdir: Path,
    *,
    ligand_name: Optional[str] = None,
    exhaustiveness: Optional[int] = None,
    num_modes: int = defaults.NUM_MODES,
    energy_range: float = defaults.ENERGY_RANGE,
    seed: int = defaults.DEFAULT_SEED,
    cpu: int = 1,
    scoring: str = "vina",
    backend: str = "auto",
    timeout: float = 3600.0,
) -> DockingResult:
    """Dock one ligand. Never raises for a docking failure; reports it."""
    import time  # noqa: PLC0415

    ligand_pdbqt = Path(ligand_pdbqt)
    name = ligand_name or ligand_pdbqt.stem
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    out_path = outdir / f"{ligand_pdbqt.stem}_out.pdbqt"

    exhaustiveness = exhaustiveness or box.recommended_exhaustiveness
    chosen = choose_backend(backend)

    result = DockingResult(
        ligand_name=name,
        ligand_pdbqt=ligand_pdbqt,
        seed=seed,
        exhaustiveness=exhaustiveness,
        backend=chosen,
    )

    started = time.monotonic()

    try:
        if chosen == "python":
            result.out_pdbqt, result.output = _dock_python(
                receptor_pdbqt,
                ligand_pdbqt,
                box,
                out_path,
                exhaustiveness=exhaustiveness,
                num_modes=num_modes,
                energy_range=energy_range,
                seed=seed,
                cpu=cpu,
                scoring=scoring,
            )
        else:
            result.out_pdbqt, result.output = _dock_binary(
                receptor_pdbqt,
                ligand_pdbqt,
                box,
                out_path,
                exhaustiveness=exhaustiveness,
                num_modes=num_modes,
                energy_range=energy_range,
                seed=seed,
                cpu=cpu,
                scoring=scoring,
                timeout=timeout,
            )

        poses = parse_vina_stdout(result.output)

        # Cross-check the console table against the poses actually written.
        #
        # The two sources have to agree: the table is what the ranking is
        # built from, the PDBQT is where the coordinates come from. A
        # console-format change that makes one row unmatchable leaves the
        # stdout parse non-empty, so a plain "fall back when empty" test
        # does not notice, and the run reports the second-best pose as the
        # best -- which is exactly how this was found. When the file holds
        # more modes than the table, the file wins, because every pose in it
        # carries its own score and nothing has to be inferred.
        from_file: list[Pose] = []
        if result.out_pdbqt and result.out_pdbqt.exists():
            try:
                from_file = parse_out_pdbqt(result.out_pdbqt)
            except Exception as exc:  # unreadable output is reported below
                log.debug("could not re-read %s: %s", result.out_pdbqt, exc)

        if len(from_file) > len(poses):
            if poses:
                log.warning(
                    "%s: Vina's console table listed %d mode(s) but %s holds "
                    "%d; using the file. This usually means Vina's output "
                    "format changed -- please report it.",
                    ligand_name,
                    len(poses),
                    result.out_pdbqt.name if result.out_pdbqt else "the output",
                    len(from_file),
                )
            poses = from_file

        if not poses:
            result.ok = False
            result.error = (
                "Vina produced no binding modes. The ligand may lie entirely "
                "outside the search box, or the box may be too small for it."
            )
        else:
            result.poses = poses

    except Exception as exc:
        result.ok = False
        result.error = f"{type(exc).__name__}: {exc}"

    result.runtime = time.monotonic() - started
    return result


def _dock_binary(
    receptor_pdbqt: Path,
    ligand_pdbqt: Path,
    box: GridBox,
    out_path: Path,
    *,
    exhaustiveness: int,
    num_modes: int,
    energy_range: float,
    seed: int,
    cpu: int,
    scoring: str,
    timeout: float,
) -> tuple[Path, str]:
    binary = deps.find_vina()
    if not binary:
        raise DockingError("the vina binary is not on PATH")

    command = [
        binary,
        "--receptor", str(receptor_pdbqt),
        "--ligand", str(ligand_pdbqt),
        "--out", str(out_path),
        "--center_x", f"{box.center[0]:.3f}",
        "--center_y", f"{box.center[1]:.3f}",
        "--center_z", f"{box.center[2]:.3f}",
        "--size_x", f"{box.size[0]:.3f}",
        "--size_y", f"{box.size[1]:.3f}",
        "--size_z", f"{box.size[2]:.3f}",
        "--exhaustiveness", str(exhaustiveness),
        "--num_modes", str(num_modes),
        "--energy_range", f"{energy_range}",
        "--seed", str(seed),
        "--cpu", str(max(1, cpu)),
    ]
    if scoring and scoring != "vina":
        command += ["--scoring", scoring]

    try:
        proc = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise DockingError(
            f"vina timed out after {timeout:.0f}s. Lower exhaustiveness or "
            "shrink the box."
        ) from exc

    output = (proc.stdout or "") + (proc.stderr or "")

    if proc.returncode != 0:
        raise DockingError(
            f"vina exited with status {proc.returncode}.\n"
            + "\n".join(output.splitlines()[-15:])
        )

    if not out_path.exists():
        raise DockingError(
            "vina reported success but wrote no output file.\n"
            + "\n".join(output.splitlines()[-15:])
        )

    return out_path, output


def _dock_python(
    receptor_pdbqt: Path,
    ligand_pdbqt: Path,
    box: GridBox,
    out_path: Path,
    *,
    exhaustiveness: int,
    num_modes: int,
    energy_range: float,
    seed: int,
    cpu: int,
    scoring: str,
) -> tuple[Path, str]:
    from vina import Vina  # noqa: PLC0415

    engine = Vina(sf_name=scoring, cpu=max(1, cpu), seed=seed, verbosity=1)
    engine.set_receptor(str(receptor_pdbqt))
    engine.set_ligand_from_file(str(ligand_pdbqt))
    engine.compute_vina_maps(
        center=list(box.center), box_size=list(box.size)
    )
    engine.dock(exhaustiveness=exhaustiveness, n_poses=num_modes)
    engine.write_poses(
        str(out_path), n_poses=num_modes, energy_range=energy_range,
        overwrite=True,
    )

    # The bindings expose energies directly; render them in the same shape
    # the stdout parser produces so both paths agree.
    energies = engine.energies(n_poses=num_modes, energy_range=energy_range)
    lines = ["mode |   affinity | dist from best mode"]
    for index, row in enumerate(energies, start=1):
        lines.append(f"{index:5d}  {float(row[0]):11.3f}      0.000      0.000")

    return out_path, "\n".join(lines)


# ---------------------------------------------------------------------------
# Batch docking
# ---------------------------------------------------------------------------


@dataclass
class _Job:
    """Picklable description of one docking job for the worker pool."""

    receptor_pdbqt: str
    ligand_pdbqt: str
    ligand_name: str
    outdir: str
    center: tuple[float, float, float]
    size: tuple[float, float, float]
    exhaustiveness: int
    num_modes: int
    energy_range: float
    seed: int
    cpu: int
    scoring: str
    backend: str
    timeout: float


def _run_job(job: _Job) -> DockingResult:
    """Worker entry point. Must be importable at module level for pickling."""
    box = GridBox(center=job.center, size=job.size, source="batch")
    return dock_one(
        Path(job.receptor_pdbqt),
        Path(job.ligand_pdbqt),
        box,
        Path(job.outdir),
        ligand_name=job.ligand_name,
        exhaustiveness=job.exhaustiveness,
        num_modes=job.num_modes,
        energy_range=job.energy_range,
        seed=job.seed,
        cpu=job.cpu,
        scoring=job.scoring,
        backend=job.backend,
        timeout=job.timeout,
    )


def dock_many(
    receptor_pdbqt: Path,
    ligands: Sequence[tuple[str, Path]],
    box: GridBox,
    outdir: Path,
    *,
    exhaustiveness: Optional[int] = None,
    num_modes: int = defaults.NUM_MODES,
    energy_range: float = defaults.ENERGY_RANGE,
    seed: int = defaults.DEFAULT_SEED,
    cpu_per_job: int = 1,
    n_workers: int = 0,
    scoring: str = "vina",
    backend: str = "auto",
    timeout: float = 3600.0,
    progress: bool = True,
) -> list[DockingResult]:
    """Dock a library, parallelised across ligands.

    `ligands` is a sequence of (name, pdbqt_path).
    """
    if not ligands:
        return []

    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)

    total_cpus = os.cpu_count() or 1
    cpu_per_job = max(1, cpu_per_job)
    if n_workers <= 0:
        n_workers = max(1, total_cpus // cpu_per_job)
    n_workers = min(n_workers, len(ligands))

    exhaustiveness = exhaustiveness or box.recommended_exhaustiveness
    chosen = choose_backend(backend)

    log_decision(
        log,
        f"docking {len(ligands)} ligand(s) with {n_workers} worker(s) x "
        f"{cpu_per_job} CPU each (backend: {chosen})",
        f"{total_cpus} CPUs detected. Parallelising across ligands rather "
        "than within each job: Vina's cpu setting changes the number of "
        "Monte Carlo runs and therefore the scores, so it is pinned at "
        f"{cpu_per_job} to keep the screen internally comparable.",
    )

    jobs = [
        _Job(
            receptor_pdbqt=str(receptor_pdbqt),
            ligand_pdbqt=str(path),
            ligand_name=name,
            outdir=str(outdir),
            center=box.center,
            size=box.size,
            exhaustiveness=exhaustiveness,
            num_modes=num_modes,
            energy_range=energy_range,
            seed=seed,
            cpu=cpu_per_job,
            scoring=scoring,
            backend=chosen,
            timeout=timeout,
        )
        for name, path in ligands
    ]

    results: list[DockingResult] = []

    # A single worker runs in-process: simpler to debug, and avoids pool
    # overhead for a one-ligand run.
    if n_workers == 1:
        iterator = _progress_wrapper(jobs, enabled=progress)
        for job in iterator:
            results.append(_run_job(job))
    else:
        with ProcessPoolExecutor(max_workers=n_workers) as pool:
            futures = {pool.submit(_run_job, job): job for job in jobs}
            iterator = _progress_wrapper(
                as_completed(futures), total=len(futures), enabled=progress
            )
            for future in iterator:
                job = futures[future]
                try:
                    results.append(future.result())
                except Exception as exc:
                    results.append(
                        DockingResult(
                            ligand_name=job.ligand_name,
                            ligand_pdbqt=Path(job.ligand_pdbqt),
                            ok=False,
                            error=f"worker crashed: {type(exc).__name__}: {exc}",
                            backend=chosen,
                        )
                    )

    # Preserve input order so the report is deterministic.
    order = {name: index for index, (name, _p) in enumerate(ligands)}
    results.sort(key=lambda r: order.get(r.ligand_name, 0))

    failures = [r for r in results if not r.ok]
    if failures:
        log.warning(
            "%d of %d ligand(s) failed to dock; see the results table for "
            "reasons",
            len(failures),
            len(results),
        )

    return results


def _progress_wrapper(iterable, *, total: Optional[int] = None,
                      enabled: bool = True):
    """tqdm when available and wanted, otherwise the plain iterable."""
    if not enabled:
        return iterable
    try:
        from tqdm import tqdm  # noqa: PLC0415

        return tqdm(
            iterable,
            total=total if total is not None else len(iterable),  # type: ignore[arg-type]
            desc="docking",
            unit="lig",
            leave=False,
        )
    except Exception:
        return iterable


# ---------------------------------------------------------------------------
# Scoring an existing pose
# ---------------------------------------------------------------------------


def score_only(
    receptor_pdbqt: Path,
    ligand_pdbqt: Path,
    box: GridBox,
    *,
    scoring: str = "vina",
    timeout: float = 600.0,
) -> Optional[float]:
    """Score a pose without searching.

    Used by the validation layer to check that a crystal pose scores
    sensibly in the prepared receptor -- a cheap, strong test of receptor
    preparation that does not depend on the search at all.
    """
    binary = deps.find_vina()
    if not binary:
        return None

    command = [
        binary,
        "--receptor", str(receptor_pdbqt),
        "--ligand", str(ligand_pdbqt),
        "--score_only",
        "--center_x", f"{box.center[0]:.3f}",
        "--center_y", f"{box.center[1]:.3f}",
        "--center_z", f"{box.center[2]:.3f}",
        "--size_x", f"{box.size[0]:.3f}",
        "--size_y", f"{box.size[1]:.3f}",
        "--size_z", f"{box.size[2]:.3f}",
    ]
    if scoring and scoring != "vina":
        command += ["--scoring", scoring]

    proc = subprocess.run(
        command, capture_output=True, text=True, timeout=timeout, check=False
    )
    if proc.returncode != 0:
        log.debug("score_only failed: %s", proc.stderr.strip()[:200])
        return None

    for line in (proc.stdout or "").splitlines():
        # Vina 1.2 prints "Estimated Free Energy of Binding   : -7.123 kcal/mol"
        if "Estimated Free Energy of Binding" in line or line.startswith(
            "Affinity"
        ):
            match = re.search(r"(-?\d+\.\d+)", line)
            if match:
                return float(match.group(1))
    return None
