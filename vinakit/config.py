"""
Configuration: YAML/JSON files merged with CLI arguments.

Precedence, lowest to highest:

    defaults.py  <  config file  <  environment  <  command-line flags

The resolved config is dumped into the run's output directory as
``config.resolved.yaml`` so that any run can be repeated exactly, and so
that a reviewer can see what was actually used rather than what was typed.
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any, Optional

from . import defaults


class ConfigError(ValueError):
    """Invalid configuration, with a message aimed at the user."""


# ---------------------------------------------------------------------------
# Config model
# ---------------------------------------------------------------------------


@dataclass
class Config:
    """Every tunable setting for a run.

    Deliberately flat: a nested schema reads better in YAML but makes CLI
    override plumbing fiddly, and this is small enough not to need it.
    """

    # -- paths --------------------------------------------------------------
    outdir: Path = Path("vinakit-out")
    receptor: Optional[Path] = None
    ligands: Optional[Path] = None
    pdb_id: Optional[str] = None

    # -- receptor preparation ----------------------------------------------
    ph: float = defaults.DEFAULT_PH
    keep_het: list[str] = field(default_factory=list)
    #: Strip purification tags and cloning linkers from the receptor.
    #: On by default: standard practice when preparing a structure for
    #: docking, because a tag is absent from the protein the result is
    #: meant to describe and its flexible, exposed residues score well
    #: for no biological reason.
    strip_tags: bool = True
    #: Retain catalytic metals near the site. Off: the general
    #: convention in docking is that every heteroatom leaves the
    #: receptor. Name one with keep_het to put it back.
    keep_metals: bool = False
    #: How chains are picked when none is named. "completeness" keeps
    #: the best-resolved copy of each distinct sequence, so a homodimer
    #: collapses to one chain and a genuine complex survives. "all"
    #: keeps every chain -- the right choice when the site lies at an
    #: interface between copies.
    chain_selection: str = "completeness"
    keep_waters: bool = False
    chains: Optional[list[str]] = None
    #: Which altloc to keep when a residue has several. "A" is the
    #: conventional highest-occupancy choice; "occupancy" picks per-residue.
    altloc: str = "occupancy"
    #: Protonation backend preference order.
    protonation_backend: str = "auto"  # auto|pdbfixer|obabel|reduce
    #: PDBQT writer preference.
    pdbqt_backend: str = "auto"  # auto|meeko|prepare_receptor4|obabel

    # -- gap modelling ------------------------------------------------------
    model_gaps: str = "auto"  # auto|always|never
    max_loop: int = defaults.MAX_MODELLED_LOOP
    max_terminus: int = defaults.MAX_MODELLED_TERMINUS
    modeller_refine: str = "fast"  # fast|slow|very_slow
    n_models: int = 1

    # -- grid box -----------------------------------------------------------
    site_residues: Optional[list[str]] = None
    site_ligand: Optional[str] = None
    box_center: Optional[tuple[float, float, float]] = None
    box_size: Optional[tuple[float, float, float]] = None
    box_padding: float = defaults.BOX_PADDING
    box_min: float = defaults.BOX_MIN
    box_max: float = defaults.BOX_MAX
    isotropic_box: bool = False
    buffer_het: list[str] = field(
        default_factory=lambda: sorted(defaults.BUFFER_HET)
    )
    blind: bool = False

    # -- ligand preparation -------------------------------------------------
    enumerate_protomers: bool = True
    max_protomers: int = defaults.MAX_PROTOMERS_PER_LIGAND
    n_embed_attempts: int = defaults.N_EMBED_ATTEMPTS
    mmff_optimise: bool = True
    skip_failed_ligands: bool = True

    # -- docking ------------------------------------------------------------
    #: 0 scales exhaustiveness to the search volume, which is the
    #: default. Vina's own default of 8 is tuned for a tight redocking
    #: box; held fixed while the box grows it samples the volume
    #: progressively more thinly, which shows up as scores that move
    #: between seeds rather than as an error. Any positive value is
    #: used as given.
    exhaustiveness: int = 0
    num_modes: int = defaults.NUM_MODES
    energy_range: float = defaults.ENERGY_RANGE
    seed: int = defaults.DEFAULT_SEED
    cpu: int = 0  # 0 = let Vina decide per job
    n_workers: int = 0  # 0 = os.cpu_count()
    vina_backend: str = "auto"  # auto|python|binary
    scoring: str = "vina"  # vina|vinardo|ad4

    # -- validation ---------------------------------------------------------
    validate: bool = True
    redock_native: bool = True

    #: How many compounds observed bound to this target elsewhere in the
    #: PDB to dock alongside the library, as positive controls. 0 is off.
    reference_ligands: int = 0
    #: Include cofactors and substrate analogues among them. Off by
    #: default: AMP-PNP binds a kinase tightly and is drug-like by every
    #: structural measure, but it is a substrate mimic, not an inhibitor.
    reference_include_cofactors: bool = False
    seed_replicates: int = 0  # 0 = off; else N seeds
    strict: bool = False  # treat validation warnings as errors
    #: Compare each chain against the UniProt entry its DBREF names, to
    #: catch engineered mutations and fusion partners. Needs the network;
    #: when it cannot reach UniProt the run continues and says the check
    #: was skipped, because a missing check is not a reason to refuse to
    #: dock -- but it is never silently passed.
    check_mutations: bool = True

    # -- reporting ----------------------------------------------------------
    top_n: int = defaults.DEFAULT_TOP_N
    #: How many poses per ligand get interaction analysis. The frequency
    #: matrix always describes the best pose; this is what the 2D diagram
    #: can draw. 0 means every pose the run produced.
    interaction_poses: int = 0
    interaction_backend: str = "auto"  # auto|prolif|plip|both
    export_sdf: bool = True
    excel: bool = True

    # -- behaviour ----------------------------------------------------------
    interactive: bool = True
    verbose: bool = False
    quiet: bool = False
    overwrite: bool = False

    # -- bookkeeping --------------------------------------------------------
    #: Where each non-default value came from, for the provenance report.
    _sources: dict[str, str] = field(default_factory=dict, repr=False)

    # -- validation ---------------------------------------------------------

    def validate_self(self) -> list[str]:
        """Return a list of problems; empty means the config is coherent.

        Checks only internal consistency -- things knowable without touching
        the filesystem or a structure.
        """
        problems: list[str] = []

        if not 0.0 <= self.ph <= 14.0:
            problems.append(f"ph must be between 0 and 14, got {self.ph}")

        if self.box_min > self.box_max:
            problems.append(
                f"box_min ({self.box_min}) exceeds box_max ({self.box_max})"
            )

        if self.box_size is not None:
            if any(s <= 0 for s in self.box_size):
                problems.append(f"box_size must be positive, got {self.box_size}")
            if any(s > 60 for s in self.box_size):
                problems.append(
                    f"box_size {self.box_size} has an edge over 60 A. Vina's "
                    "search is unreliable at that volume; split the site into "
                    "several boxes instead."
                )

        if self.exhaustiveness < 0:
            problems.append("exhaustiveness must be >= 0 (0 = scale to box)")
        if self.num_modes < 1:
            problems.append("num_modes must be >= 1")
        if self.energy_range <= 0:
            problems.append("energy_range must be > 0")

        if self.max_protomers < 1:
            problems.append("max_protomers must be >= 1")

        if self.seed_replicates == 1:
            problems.append(
                "seed_replicates of 1 measures nothing; use 0 to disable or "
                ">= 3 to estimate spread"
            )

        for name, allowed in (
            ("protonation_backend", {"auto", "pdbfixer", "obabel", "reduce"}),
            ("pdbqt_backend", {"auto", "meeko", "prepare_receptor4", "obabel"}),
            ("model_gaps", {"auto", "always", "never"}),
            ("chain_selection", {"completeness", "all"}),
            ("modeller_refine", {"fast", "slow", "very_slow"}),
            ("vina_backend", {"auto", "python", "binary"}),
            ("scoring", {"vina", "vinardo", "ad4"}),
            ("interaction_backend", {"auto", "prolif", "plip", "both"}),
            ("altloc", {"occupancy", "A", "B", "all"}),
        ):
            value = getattr(self, name)
            if value not in allowed:
                problems.append(
                    f"{name} must be one of {sorted(allowed)}, got {value!r}"
                )

        if self.quiet and self.verbose:
            problems.append("quiet and verbose are mutually exclusive")

        if self.site_residues:
            for spec in self.site_residues:
                if ":" not in spec:
                    problems.append(
                        f"site residue {spec!r} must look like CHAIN:RESNUM, "
                        "e.g. A:45"
                    )

        return problems

    # -- serialisation ------------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        """JSON/YAML-safe dict, excluding bookkeeping."""
        out: dict[str, Any] = {}
        for f in fields(self):
            if f.name.startswith("_"):
                continue
            value = getattr(self, f.name)
            if isinstance(value, Path):
                value = str(value)
            elif isinstance(value, tuple):
                value = list(value)
            out[f.name] = value
        return out

    def dump(self, path: Path) -> None:
        """Write the resolved config next to the results."""
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = self.to_dict()
        if path.suffix in {".json"}:
            path.write_text(json.dumps(payload, indent=2, sort_keys=True))
            return
        try:
            import yaml

            path.write_text(
                "# vinakit resolved configuration\n"
                "# Every value actually used by this run, after merging\n"
                "# defaults, config file and command line.\n"
                + yaml.safe_dump(payload, sort_keys=True, default_flow_style=False)
            )
        except ImportError:
            path.with_suffix(".json").write_text(
                json.dumps(payload, indent=2, sort_keys=True)
            )

    def source_of(self, name: str) -> str:
        """Where a setting's value came from ('default', 'config', 'cli')."""
        return self._sources.get(name, "default")


# ---------------------------------------------------------------------------
# Loading and merging
# ---------------------------------------------------------------------------

#: Fields that are paths and should be resolved relative to the config file.
_PATH_FIELDS = {"outdir", "receptor", "ligands"}

#: Fields that accept a 3-tuple of floats.
_TRIPLE_FIELDS = {"box_center", "box_size"}


def _coerce(name: str, value: Any) -> Any:
    """Convert a raw config-file value to the field's expected type."""
    if value is None:
        return None

    if name in _PATH_FIELDS:
        return Path(value).expanduser()

    if name in _TRIPLE_FIELDS:
        if isinstance(value, (int, float)):
            # A single number means an isotropic box.
            return (float(value),) * 3
        if isinstance(value, str):
            parts = [p for p in value.replace(",", " ").split() if p]
        else:
            parts = list(value)
        if len(parts) == 1:
            parts = parts * 3
        if len(parts) != 3:
            raise ConfigError(
                f"{name} needs 1 or 3 numbers, got {value!r}"
            )
        try:
            return tuple(float(p) for p in parts)
        except ValueError as exc:
            raise ConfigError(f"{name}: {exc}") from exc

    if name in {"keep_het", "buffer_het", "chains", "site_residues"}:
        if isinstance(value, str):
            return [p.strip() for p in value.replace(",", " ").split() if p.strip()]
        return [str(v).strip() for v in value]

    return value


def load_config_file(path: Path) -> dict[str, Any]:
    """Read a YAML or JSON config file into a plain dict."""
    path = Path(path).expanduser()
    if not path.exists():
        raise ConfigError(f"config file not found: {path}")

    text = path.read_text()
    if path.suffix.lower() in {".json"}:
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ConfigError(f"{path}: invalid JSON -- {exc}") from exc
    else:
        try:
            import yaml
        except ImportError as exc:  # pragma: no cover
            raise ConfigError(
                f"{path} looks like YAML but PyYAML is not installed.\n"
                "  Install: python -m pip install pyyaml\n"
                "  Or supply the config as .json instead."
            ) from exc
        try:
            data = yaml.safe_load(text)
        except Exception as exc:
            raise ConfigError(f"{path}: invalid YAML -- {exc}") from exc

    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ConfigError(
            f"{path}: top level must be a mapping of setting -> value"
        )

    # Tolerate a nested layout with a single 'vinakit:' key.
    if set(data.keys()) == {"vinakit"} and isinstance(data["vinakit"], dict):
        data = data["vinakit"]

    return data


def build_config(
    cli_values: Optional[dict[str, Any]] = None,
    config_path: Optional[Path] = None,
) -> Config:
    """Merge defaults, config file, environment and CLI into one Config.

    `cli_values` should contain only options the user actually gave --
    argparse defaults must be stripped out beforehand, otherwise they would
    silently outrank the config file.
    """
    known = {f.name for f in fields(Config) if not f.name.startswith("_")}
    merged: dict[str, Any] = {}
    sources: dict[str, str] = {}

    # 1. config file
    if config_path is not None:
        file_values = load_config_file(config_path)
        unknown = sorted(set(file_values) - known)
        if unknown:
            close = ", ".join(unknown[:5])
            raise ConfigError(
                f"{config_path}: unknown setting(s): {close}.\n"
                f"Valid settings are: {', '.join(sorted(known))}"
            )
        for key, value in file_values.items():
            merged[key] = _coerce(key, value)
            sources[key] = f"config:{config_path.name}"

    # 2. environment overrides, VINAKIT_<UPPER_FIELD>
    for key in known:
        env_key = f"VINAKIT_{key.upper()}"
        if env_key in os.environ:
            raw = os.environ[env_key]
            field_type = {f.name: f.type for f in fields(Config)}[key]
            try:
                if "bool" in str(field_type):
                    value: Any = raw.strip().lower() in {"1", "true", "yes", "on"}
                elif "int" in str(field_type) and "Optional" not in str(field_type):
                    value = int(raw)
                elif "float" in str(field_type):
                    value = float(raw)
                else:
                    value = _coerce(key, raw)
            except (ValueError, ConfigError) as exc:
                raise ConfigError(f"{env_key}={raw!r}: {exc}") from exc
            merged[key] = value
            sources[key] = f"env:{env_key}"

    # 3. command line wins
    for key, value in (cli_values or {}).items():
        if key not in known or value is None:
            continue
        merged[key] = _coerce(key, value)
        sources[key] = "cli"

    config = Config(**merged)
    config._sources = sources

    problems = config.validate_self()
    if problems:
        raise ConfigError(
            "Configuration is not usable:\n"
            + "\n".join(f"  - {p}" for p in problems)
        )

    return config


def example_config() -> str:
    """A commented example config file, written by `vinakit init-config`."""
    return """\
# vinakit configuration
# ---------------------
# Every setting below is optional; anything omitted uses the built-in
# default. Command-line flags override this file.
#
# Run `vinakit doctor` to see which optional backends are available on
# this machine before relying on them here.

# --- input ------------------------------------------------------------
# Either a local PDB file or a 4-character PDB ID to fetch.
# receptor: ./4key.pdb
pdb_id: 4KEY
ligands: ./library.smi
outdir: ./run-4key

# --- receptor preparation --------------------------------------------
ph: 7.4
# Cofactors to retain in the receptor. Everything else that is not a
# standard residue is stripped.
keep_het: [HEM, NAP]
keep_waters: false
# Restrict to specific chains; omit to keep all.
# chains: [A]
# occupancy = keep the highest-occupancy altloc per residue.
altloc: occupancy
protonation_backend: auto     # auto|pdbfixer|obabel|reduce
pdbqt_backend: auto           # auto|meeko|prepare_receptor4|obabel

# --- gap modelling (MODELLER) ----------------------------------------
model_gaps: auto              # auto = only if gaps are found
max_loop: 12                  # refuse to invent loops longer than this
max_terminus: 4               # trim longer terminal tails instead
modeller_refine: fast         # fast|slow|very_slow
n_models: 1

# --- grid box ---------------------------------------------------------
# Leave all of these unset to use automatic site detection:
#   co-crystal ligand > SITE records > site_residues > blind
# site_residues: [A:45, A:78, A:112]
# site_ligand: STI          # pick a specific HETATM by residue name
# box_center: [12.4, -3.1, 28.7]
# box_size: [24, 24, 24]
box_padding: 5.0
box_min: 20.0
box_max: 30.0
isotropic_box: false
blind: false

# --- ligand preparation ----------------------------------------------
enumerate_protomers: true
max_protomers: 4
mmff_optimise: true
skip_failed_ligands: true

# --- docking ----------------------------------------------------------
exhaustiveness: 0              # 0 = scale to the search volume
num_modes: 9
energy_range: 3.0
seed: 42
cpu: 0                        # 0 = Vina decides per job
n_workers: 0                  # 0 = all cores
vina_backend: auto            # auto|python|binary
scoring: vina                 # vina|vinardo|ad4

# --- validation -------------------------------------------------------
validate: true
redock_native: true           # redock the co-crystal ligand, report RMSD
reference_ligands: 0          # dock N known binders from other PDB entries (0 = off)
reference_include_cofactors: false  # include ATP analogues and other cofactors
seed_replicates: 0            # 0 = off, else N seeds for convergence check
strict: false                 # make validation warnings fatal

# --- reporting --------------------------------------------------------
top_n: 10
interaction_backend: auto     # auto|prolif|plip|both
export_sdf: true
excel: true

# --- behaviour --------------------------------------------------------
interactive: true             # ask rather than guess when ambiguous
"""
