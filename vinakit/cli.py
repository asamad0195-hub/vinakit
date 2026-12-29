"""
Command-line interface.

Subcommands:

    doctor          report what is installed and what is missing
    init-config     write a commented example config file
    prep-receptor   fetch, repair, protonate and convert a receptor
    box             find the binding site and write a Vina config
    prep-ligands    2D SDF or SMILES to docking-ready PDBQT
    dock            run Vina over a prepared library
    screen          the whole pipeline end to end
    validate        re-run cross-validation on an existing run
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Optional, Sequence

from . import __version__, defaults, deps
from .config import Config, ConfigError, build_config, example_config
from .logging_setup import (
    default_log_path,
    get_logger,
    log_banner,
    setup_logging,
)
from .prompts import NoDefaultAvailable, set_interactive

log = get_logger("cli")


# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------


def _add_common(parser: argparse.ArgumentParser) -> None:
    """Options every subcommand accepts."""
    group = parser.add_argument_group("general")
    group.add_argument(
        "-o", "--outdir", type=Path, help="output directory (default: vinakit-out)"
    )
    group.add_argument(
        "-c", "--config", type=Path, help="YAML or JSON configuration file"
    )
    group.add_argument(
        "-v", "--verbose", action="store_true", help="debug-level console output"
    )
    group.add_argument(
        "-q", "--quiet", action="store_true", help="warnings and errors only"
    )
    group.add_argument(
        "--non-interactive",
        dest="interactive",
        action="store_false",
        default=None,
        help="never prompt; take documented defaults and log them. Site "
        "selection still fails rather than guessing.",
    )
    group.add_argument(
        "--strict",
        action="store_true",
        default=None,
        help="treat validation warnings as fatal",
    )
    group.add_argument(
        "--overwrite", action="store_true", default=None,
        help="overwrite existing output",
    )


def _add_receptor_options(parser: argparse.ArgumentParser) -> None:
    group = parser.add_argument_group("receptor preparation")
    group.add_argument(
        "--ph", type=float, help=f"protonation pH (default {defaults.DEFAULT_PH})"
    )
    group.add_argument(
        "--keep-het",
        help="comma-separated heteroatom residue names to retain, "
        "e.g. HEM,NAP. Catalytic metals near the site are kept "
        "automatically.",
    )
    group.add_argument(
        "--keep-waters", action="store_true", default=None,
        help="retain crystallographic waters",
    )
    group.add_argument(
        "--keep-all-chains", dest="chain_selection", action="store_const",
        const="all", default=None,
        help="retain every chain. By default, when several chains are "
        "copies of the same sequence, only the best-resolved copy is "
        "kept; distinct chains are always kept. Use this when the site "
        "lies at an interface between copies.",
    )
    group.add_argument(
        "--keep-metals", dest="keep_metals", action="store_true", default=None,
        help="retain catalytic metals near the site. By default every "
        "heteroatom is removed, as is usual before docking; a pose that "
        "then settles into the space a metal occupied is reported, "
        "because that score reflects a hole in the model.",
    )
    group.add_argument(
        "--keep-tags", dest="strip_tags", action="store_false", default=None,
        help="retain purification tags and cloning linkers. They are "
        "removed by default: a tag is not part of the protein being "
        "studied, and a pose resting on one is an artifact of the "
        "construct, not a finding.",
    )
    group.add_argument(
        "--chains", help="comma-separated chains to keep, e.g. A,B"
    )
    group.add_argument(
        "--altloc",
        choices=["occupancy", "A", "B", "all"],
        help="how to resolve alternate conformations (default: occupancy)",
    )
    group.add_argument(
        "--protonation-backend",
        choices=["auto", "pdbfixer", "reduce", "obabel"],
        help="hydrogen-placement backend",
    )
    group.add_argument(
        "--pdbqt-backend",
        choices=["auto", "meeko", "prepare_receptor4", "obabel"],
        help="receptor PDBQT writer",
    )
    group.add_argument(
        "--model-gaps",
        choices=["auto", "always", "never"],
        help="whether to repair missing residues with MODELLER "
        "(default: auto, only if gaps are found)",
    )
    group.add_argument(
        "--max-loop",
        type=int,
        help=f"longest internal loop to rebuild "
        f"(default {defaults.MAX_MODELLED_LOOP})",
    )
    group.add_argument("--model", type=int, help="which MODEL to use (default 1)")


def _add_box_options(parser: argparse.ArgumentParser) -> None:
    group = parser.add_argument_group("grid box")
    group.add_argument(
        "--site-residues",
        help="pocket residues as CHAIN:RESNUM, e.g. A:45,A:78",
    )
    group.add_argument(
        "--site-ligand",
        help="use this heteroatom residue name to mark the site, e.g. STI",
    )
    group.add_argument(
        "--box-center", nargs=3, type=float, metavar=("X", "Y", "Z"),
        help="explicit box centre",
    )
    group.add_argument(
        "--box-size", nargs="+", type=float, metavar="SIZE",
        help="explicit box size: one value for a cube, or three",
    )
    group.add_argument("--box-padding", type=float, help="padding per side")
    group.add_argument(
        "--isotropic-box", action="store_true", default=None,
        help="force a cubic box",
    )
    group.add_argument(
        "--blind", action="store_true", default=None,
        help="dock over the whole protein. Scores are NOT comparable "
        "between ligands; treat the output as a pocket-finding hint.",
    )


def _add_ligand_options(parser: argparse.ArgumentParser) -> None:
    group = parser.add_argument_group("ligand preparation")
    group.add_argument(
        "--no-protomers",
        dest="enumerate_protomers",
        action="store_false",
        default=None,
        help="do not enumerate protonation states; use the input as given",
    )
    group.add_argument(
        "--max-protomers", type=int,
        help=f"cap on protonation states per compound "
        f"(default {defaults.MAX_PROTOMERS_PER_LIGAND})",
    )
    group.add_argument(
        "--no-minimise",
        dest="mmff_optimise",
        action="store_false",
        default=None,
        help="skip MMFF94s minimisation after embedding",
    )


def _add_docking_options(parser: argparse.ArgumentParser) -> None:
    group = parser.add_argument_group("docking")
    group.add_argument(
        "-e", "--exhaustiveness", type=int,
        help="Vina exhaustiveness. Default scales with box volume.",
    )
    group.add_argument("--num-modes", type=int, help="binding modes to report")
    group.add_argument("--energy-range", type=float, help="kcal/mol from best")
    group.add_argument("--seed", type=int, help="RNG seed (0 for random)")
    group.add_argument(
        "--cpu", type=int,
        help="CPUs per Vina job. Default 1: Vina's cpu setting changes the "
        "number of Monte Carlo runs and therefore the scores, so pinning it "
        "keeps a screen internally comparable.",
    )
    group.add_argument(
        "-j", "--n-workers", type=int,
        help="parallel ligands (default: all cores)",
    )
    group.add_argument(
        "--scoring", choices=["vina", "vinardo", "ad4"], help="scoring function"
    )
    group.add_argument(
        "--vina-backend", choices=["auto", "python", "binary"],
        help="Vina interface",
    )


def _add_validation_options(parser: argparse.ArgumentParser) -> None:
    group = parser.add_argument_group("validation and reporting")
    group.add_argument(
        "--no-validate", dest="validate", action="store_false", default=None,
        help="skip cross-validation checks",
    )
    group.add_argument(
        "--no-redock", dest="redock_native", action="store_false", default=None,
        help="skip redocking the co-crystal ligand",
    )
    group.add_argument(
        "--reference-ligands", type=int, metavar="N", default=None,
        help="also dock N compounds observed bound to this target in other "
             "PDB entries, as positive controls (0 = off, the default). "
             "They are known binders, not compounds of known potency.",
    )
    group.add_argument(
        "--reference-cofactors", dest="reference_include_cofactors",
        action="store_true", default=None,
        help="let cofactors and substrate analogues count as reference "
             "ligands. Off by default: AMP-PNP binds a kinase tightly and "
             "looks drug-like, but it is a substrate mimic, not an inhibitor",
    )
    group.add_argument(
        "--no-mutation-check", dest="check_mutations", action="store_false",
        default=None,
        help="skip comparing the receptor's sequence against UniProt "
             "(the check needs network access)",
    )
    group.add_argument(
        "--seed-replicates", type=int,
        help="dock the top hits with N seeds to test convergence (0 = off)",
    )
    group.add_argument(
        "-n", "--top-n", type=int,
        help=f"hits to analyse in detail (default {defaults.DEFAULT_TOP_N})",
    )
    group.add_argument(
        "--interaction-backend",
        choices=["auto", "prolif", "plip", "both"],
        help="contact-analysis backend",
    )
    group.add_argument(
        "--no-excel", dest="excel", action="store_false", default=None,
        help="CSV output only",
    )


_ADMET_ML_CATEGORIES = (
    "absorption", "distribution", "metabolism", "excretion",
    "toxicity", "tox21",
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vinakit",
        description=(
            "An AutoDock Vina workflow toolkit: receptor preparation, "
            "binding-site detection, ligand preparation, docking and "
            "virtual-screening analysis, with cross-validation throughout."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Start with `vinakit doctor` to see which optional backends are "
            "available.\n"
            "A full run: vinakit screen 1M17 --ligands library.smi -o run1"
        ),
    )
    parser.add_argument("--version", action="version", version=f"vinakit {__version__}")

    subparsers = parser.add_subparsers(dest="command", metavar="COMMAND")

    # doctor
    doctor = subparsers.add_parser(
        "doctor",
        help="report installed and missing dependencies",
        description="Check every optional backend and print install "
        "instructions for what is missing.",
    )
    doctor.add_argument(
        "--json", action="store_true", help="machine-readable output"
    )

    # build-app
    build_app = subparsers.add_parser(
        "build-app",
        help="build the browser app from frontend/",
        description="Compile the React sources in frontend/ into the "
        "bundle the app serves. Finds Node wherever it is installed, "
        "including inside this Python environment, which is where a "
        "conda-installed Node lives and why a plain `npm run build` can "
        "report that there is no Node on a machine that has one.",
    )
    build_app.add_argument(
        "--check", action="store_true",
        help="report whether the built app is current and exit non-zero "
        "if it is not, without building",
    )
    build_app.add_argument(
        "--install", action="store_true", default=None,
        help="run npm install first, even if node_modules exists",
    )

    # app
    gui = subparsers.add_parser(
        "app",
        help="launch the desktop application",
        description="Open the vinakit desktop app: receptor preparation, "
        "binding-site selection, docking, pose inspection in 3D and 2D, "
        "virtual screening and compound profiling, in a window.",
    )
    gui.add_argument(
        "--workspace",
        type=Path,
        default=None,
        help="where runs are stored (default: ~/vinakit-runs)",
    )
    gui.add_argument("--host", default="127.0.0.1", help="API bind address")
    gui.add_argument(
        "--port", type=int, default=8731, help="API port (default: 8731)"
    )
    gui.add_argument(
        "--server-only",
        action="store_true",
        help="run only the HTTP API, without opening a window",
    )
    gui.add_argument(
        "--browser",
        action="store_true",
        help="open in the default web browser instead of a native window",
    )

    # update
    update_parser = subparsers.add_parser(
        "update",
        help="check for a newer version, and install it",
        description="Both installer scripts leave a git clone behind with "
        "an editable install pointing at it, so updating is a fast-forward "
        "and a restart. With no flags this only reports what is available.",
    )
    update_parser.add_argument(
        "--apply",
        action="store_true",
        help="install the update, not just report it",
    )
    update_parser.add_argument(
        "--offline",
        action="store_true",
        help="report against the last fetch instead of contacting the remote",
    )
    update_parser.add_argument(
        "--extras",
        default="app,analysis",
        help="pip extras to reinstall with, if dependencies changed "
        "(default: app,analysis)",
    )
    update_parser.add_argument(
        "--json", action="store_true", help="machine-readable output"
    )

    # shortcut
    shortcut_parser = subparsers.add_parser(
        "shortcut",
        help="add the app to the application list and the desktop",
        description="Create a launcher for the desktop app: an application "
        "bundle on macOS, Start Menu and desktop shortcuts on Windows, a "
        ".desktop entry on Linux.",
    )
    shortcut_parser.add_argument(
        "--no-desktop",
        action="store_true",
        help="only add it to the application list, not the desktop",
    )
    shortcut_parser.add_argument(
        "--remove", action="store_true", help="remove the launchers instead"
    )
    shortcut_parser.add_argument(
        "--json", action="store_true", help="machine-readable output"
    )

    # init-config
    init = subparsers.add_parser(
        "init-config", help="write a commented example config file"
    )
    init.add_argument(
        "path", nargs="?", type=Path, default=Path("vinakit.yaml"),
        help="where to write it (default: vinakit.yaml)",
    )

    # prep-receptor
    prep_receptor = subparsers.add_parser(
        "prep-receptor",
        help="fetch, repair, protonate and convert a receptor",
    )
    prep_receptor.add_argument(
        "receptor", help="PDB file path or four-character PDB ID"
    )
    _add_common(prep_receptor)
    _add_receptor_options(prep_receptor)

    # box
    box = subparsers.add_parser(
        "box", help="find the binding site and write a Vina config"
    )
    box.add_argument("receptor", help="PDB file path or PDB ID")
    _add_common(box)
    _add_box_options(box)
    box.add_argument("--model", type=int, help="which MODEL to use")

    # variants
    variants_parser = subparsers.add_parser(
        "variants",
        help="compare a structure's sequence against its UniProt reference",
    )
    variants_parser.add_argument(
        "receptor", help="PDB file path or four-character PDB ID"
    )
    variants_parser.add_argument(
        "--chain", action="append", dest="variant_chains", metavar="ID",
        help="restrict to this chain; repeatable (default: every chain)",
    )
    variants_parser.add_argument(
        "--site-residue", action="append", dest="variant_site", metavar="LABEL",
        help="binding-site residue such as A:790, so mutations there are "
             "flagged; repeatable",
    )
    variants_parser.add_argument(
        "--json", action="store_true", help="print the full report as JSON"
    )
    variants_parser.add_argument(
        "--cache-dir", type=Path, default=None,
        help="where downloaded structures and UniProt entries are kept",
    )

    # admet-ml
    admet_ml_parser = subparsers.add_parser(
        "admet-ml",
        help="predicted ADMET endpoints for compounds, including DILI",
        description=(
            "Predict ADMET endpoints with ADMET-AI.\n\n"
            "Everything this reports is a MODEL PREDICTION, not a "
            "measurement, and it is kept separate from `vinakit admet` for "
            "that reason: that command calculates descriptors and applies "
            "published rule sets, and nothing in it is a guess. This one "
            "guesses, from neural networks trained on experimental assay "
            "data in the Therapeutics Data Commons.\n\n"
            "Classification endpoints are probabilities in the model's own "
            "terms, not probabilities of harm in a patient. Regression "
            "endpoints are point estimates with no error bar and can fall "
            "outside physical possibility; those are flagged rather than "
            "printed as fact. Training sets range from 278 compounds "
            "(carcinogenicity) to about 13,000 (CYP2D6), and the size is "
            "given beside every value."
        ),
    )
    admet_ml_parser.add_argument(
        "ligands",
        type=Path,
        help="SMILES file (one 'SMILES name' per line) or an SDF",
    )
    admet_ml_parser.add_argument(
        "-o", "--out", type=Path, default=None,
        help="write a CSV here as well as printing a summary",
    )
    admet_ml_parser.add_argument(
        "--category",
        action="append",
        choices=list(_ADMET_ML_CATEGORIES),
        help="limit to one category; repeatable (default: all)",
    )
    admet_ml_parser.add_argument(
        "--json", action="store_true",
        help="emit JSON instead of the readable summary",
    )

    # known
    modeller_key_parser = subparsers.add_parser(
        "modeller-key",
        help="put your MODELLER licence key where MODELLER will find it",
        description=(
            "Install your MODELLER licence key on this machine.\n\n"
            "MODELLER reads its key from a 'license =' line in the "
            "config.py of its own installation, so every new conda "
            "environment, and every new computer, starts with the XXXX "
            "placeholder and refuses to run until someone edits that "
            "file. This command does that edit.\n\n"
            "The key is a personal credential: a MODELLER academic "
            "licence is issued to one person and may not be passed on, "
            "so it is never stored in this repository. It is read from "
            "the KEY_MODELLER environment variable or from a file in "
            "your own config directory, and this command never prints "
            "it.\n\n"
            "With no options it reports which MODELLER installations "
            "already have a key."
        ),
    )
    modeller_key_parser.add_argument(
        "--key",
        default=None,
        help=(
            "the key itself; prefer KEY_MODELLER in the environment, "
            "since an argument is recorded in your shell history"
        ),
    )
    modeller_key_parser.add_argument(
        "--save", action="store_true",
        help="remember the key on this machine, for later runs",
    )
    modeller_key_parser.add_argument(
        "--apply", action="store_true",
        help="write the key into every MODELLER installation that needs one",
    )
    modeller_key_parser.add_argument(
        "--force", action="store_true",
        help="also overwrite installations that already carry a key",
    )

    known_parser = subparsers.add_parser(
        "known",
        help="list compounds observed bound to a target elsewhere in the PDB",
        description=(
            "Find reference ligands for a target.\n\n"
            "These are compounds somebody crystallised in this protein, so "
            "they are known binders. They are NOT compounds of known "
            "potency: the PDB carries no affinity data, so a millimolar "
            "fragment and a marketed drug appear here identically."
        ),
    )
    known_parser.add_argument(
        "target",
        help="UniProt accession (P00533) or a PDB ID whose chain maps to one",
    )
    known_parser.add_argument(
        "-n", "--limit", type=int, default=15,
        help="how many to list, most frequently crystallised first "
             "(default 15)",
    )
    known_parser.add_argument(
        "--cofactors", action="store_true",
        help="include cofactors and substrate analogues",
    )
    known_parser.add_argument(
        "--show-excluded", action="store_true",
        help="also list what was set aside, and why",
    )
    known_parser.add_argument(
        "--smiles", action="store_true",
        help="print as a SMILES library, ready to dock",
    )
    known_parser.add_argument(
        "--cache-dir", type=Path, default=None,
        help="where the PDB ligand index is kept",
    )

    # methods
    methods_parser = subparsers.add_parser(
        "methods",
        help="write a methods paragraph and citation list from a run",
        description=(
            "Generate publication-ready Methods prose from what the run "
            "actually recorded.\n\n"
            "Software versions come from that run's own log, never from "
            "the current environment, so describing an old run on an "
            "upgraded machine still reports the versions that produced "
            "the results. Values the run did not record are listed as "
            "gaps for you to fill rather than filled in from today's "
            "defaults."
        ),
    )
    methods_parser.add_argument(
        "run", type=Path, help="a finished run directory"
    )
    methods_parser.add_argument(
        "-o", "--out", type=Path, default=None,
        help="write to this file (default: print to stdout)",
    )
    methods_parser.add_argument(
        "--format", choices=("text", "markdown"), default="text",
        dest="methods_format", help="output format",
    )
    methods_parser.add_argument(
        "--no-caveat", action="store_true",
        help="omit the paragraph explaining that Vina scores are not "
             "binding free energies",
    )

    # export
    export_parser = subparsers.add_parser(
        "export",
        help="export a run's scores joined to the residues each pose touches",
        description=(
            "Write one table with both halves of a result: what scored, "
            "and what it touched.\n\n"
            "The long layout gives one row per ligand-residue pair, which "
            "is what you filter and plot. The wide layout gives one row "
            "per ligand with residues collapsed into grouped columns, "
            "which is what goes in a manuscript."
        ),
    )
    export_parser.add_argument(
        "run", type=Path, help="a finished run directory"
    )
    export_parser.add_argument(
        "-o", "--out", type=Path, default=None,
        help="output CSV (default: contacts.csv inside the run directory)",
    )
    export_parser.add_argument(
        "--layout", choices=("long", "wide", "both"), default="long",
        help="one row per residue (long), per ligand (wide), or both",
    )
    export_parser.add_argument(
        "--no-comments", action="store_true",
        help="omit the header comment lines, for tools that cannot skip "
             "them (this also drops the caveat the table travels with)",
    )

    # fetch
    fetch_parser = subparsers.add_parser(
        "fetch",
        help="download a structure from AlphaFold or compounds from PubChem",
        description=(
            "Download inputs without docking anything.\n\n"
            "A UniProt accession fetches that entry's AlphaFold model; the "
            "version is resolved through AlphaFold's API rather than "
            "guessed, so this keeps working when the database is rebuilt. "
            "Compound names, CIDs or InChIKeys are looked up in PubChem."
        ),
    )
    fetch_parser.add_argument(
        "queries", nargs="+", metavar="QUERY",
        help="UniProt accession (P00533), or compound name, cid:2244 or "
             "InChIKey",
    )
    fetch_parser.add_argument(
        "-o", "--out", type=Path, default=None,
        help="where to write the result (default: the current directory)",
    )
    fetch_parser.add_argument(
        "--smiles", action="store_true",
        help="write compounds as a SMILES library rather than SDF",
    )
    fetch_parser.add_argument(
        "--no-3d", action="store_true",
        help="do not ask PubChem for a 3D conformer; ligands are re-embedded "
             "before docking either way",
    )
    fetch_parser.add_argument(
        "--cache-dir", type=Path, default=None,
        help="where downloaded files are kept",
    )

    # convert
    convert_parser = subparsers.add_parser(
        "convert",
        help="convert structures to SYBYL mol2",
        description=(
            "Write SYBYL mol2 for a pose, a library or a receptor.\n\n"
            "A docked PDBQT states no bond orders and has its non-polar "
            "hydrogens merged away, so converting one directly produces a "
            "file whose atom types are guesswork and whose hydrogens are "
            "missing. Where Meeko recorded the input SMILES, the molecule "
            "is rebuilt from it instead and the docked coordinates laid "
            "onto it. Every file reports which route it took."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    convert_parser.add_argument(
        "inputs", type=Path, nargs="+", help="files to convert"
    )
    convert_parser.add_argument(
        "-o", "--out-dir", type=Path, default=None,
        help="where to write (default: a mol2/ folder beside the first input)",
    )
    convert_parser.add_argument(
        "--charges", default="gasteiger",
        choices=["gasteiger", "mmff94", "eem", "none"],
        help="partial-charge model for the charge column (default: gasteiger)",
    )
    convert_parser.add_argument(
        "--poses", type=int, default=None, metavar="N",
        help="write only the best N modes from a docked file (default: all)",
    )
    convert_parser.add_argument(
        "--strict", action="store_true",
        help="refuse rather than write a file whose bond orders were guessed",
    )

    # figures
    figures_parser = subparsers.add_parser(
        "figures",
        help="render publication figures from a finished run",
        description=(
            "Draw figures from a run's own tables, as vector files or "
            "raster at a stated resolution. With no --figure, every figure "
            "the run has data for is drawn."
        ),
    )
    figures_parser.add_argument(
        "run", type=Path, help="a finished run directory"
    )
    figures_parser.add_argument(
        "-f", "--figure", action="append", dest="figure_keys", metavar="KEY",
        help="which figure to draw; repeatable (default: all available)",
    )
    figures_parser.add_argument(
        "-o", "--out-dir", type=Path, default=None,
        help="where to write (default: a figures/ folder inside the run)",
    )
    figures_parser.add_argument(
        "--format", default="svg", dest="figure_format",
        help="svg, pdf, png, tiff or eps (default: svg)",
    )
    figures_parser.add_argument(
        "--dpi", type=int, default=300,
        help="resolution for raster formats (default: 300)",
    )
    figures_parser.add_argument(
        "--transparent", action="store_true",
        help="transparent background instead of white",
    )
    figures_parser.add_argument(
        "--list", action="store_true", dest="figure_list",
        help="list the figures available for this run and exit",
    )
    figures_parser.add_argument(
        "--composite", action="store_true",
        help=(
            "assemble the chosen figures into one lettered multi-panel "
            "figure instead of writing them separately"
        ),
    )
    figures_parser.add_argument(
        "--width", default="double", choices=("single", "intermediate", "double"),
        help=(
            "printed width of a composite: single (89 mm), intermediate "
            "(120 mm) or double (183 mm). Default: double"
        ),
    )
    figures_parser.add_argument(
        "--name", default="figure",
        help="file name stem for a composite (default: figure)",
    )

    # prep-ligands
    prep_ligands = subparsers.add_parser(
        "prep-ligands", help="2D SDF or SMILES to docking-ready PDBQT"
    )
    prep_ligands.add_argument("ligands", type=Path, help="SDF, SMILES or MOL2")
    _add_common(prep_ligands)
    _add_ligand_options(prep_ligands)
    prep_ligands.add_argument("--ph", type=float, help="protonation pH")

    # dock
    dock = subparsers.add_parser(
        "dock", help="dock a prepared library against a prepared receptor"
    )
    dock.add_argument("receptor", type=Path, help="receptor PDBQT")
    dock.add_argument(
        "ligands", type=Path, help="ligand PDBQT file or directory of them"
    )
    _add_common(dock)
    _add_box_options(dock)
    _add_docking_options(dock)
    _add_validation_options(dock)

    # screen
    screen = subparsers.add_parser(
        "screen",
        help="the whole pipeline: prep receptor, find site, prep ligands, "
        "dock, analyse",
    )
    screen.add_argument("receptor", help="PDB file path or PDB ID")
    screen.add_argument(
        "-l", "--ligands", type=Path, required=True,
        help="ligand library: SDF, SMILES or MOL2",
    )
    _add_common(screen)
    _add_receptor_options(screen)
    _add_box_options(screen)
    _add_ligand_options(screen)
    _add_docking_options(screen)
    _add_validation_options(screen)

    return parser


# ---------------------------------------------------------------------------
# CLI value extraction
# ---------------------------------------------------------------------------

#: argparse dest -> Config field, where the names differ.
_RENAMES = {
    "isotropic_box": "isotropic_box",
    "model": "model_number",
}


def _cli_values(args: argparse.Namespace) -> dict[str, Any]:
    """Collect only the options the user actually supplied.

    argparse defaults must not reach the config merge, or they would
    outrank the config file. Every option therefore declares
    ``default=None`` and anything still None is dropped here.
    """
    known = set(Config.__dataclass_fields__)
    values: dict[str, Any] = {}

    for key, value in vars(args).items():
        if value is None or key in {"command", "config", "json", "path"}:
            continue
        target = _RENAMES.get(key, key)
        if target == "receptor":
            continue
        if target in known:
            values[target] = value

    # Positional receptor: a path or a PDB ID.
    receptor = getattr(args, "receptor", None)
    if receptor is not None:
        from .pdbio import looks_like_pdb_id, normalise_pdb_id

        text = str(receptor)
        if Path(text).exists():
            values["receptor"] = Path(text)
        elif looks_like_pdb_id(text):
            values["pdb_id"] = normalise_pdb_id(text)
        else:
            values["receptor"] = Path(text)

    if getattr(args, "ligands", None) is not None:
        values["ligands"] = Path(args.ligands)

    # Three-value and one-value box size.
    size = getattr(args, "box_size", None)
    if size:
        if len(size) == 1:
            values["box_size"] = (size[0], size[0], size[0])
        elif len(size) == 3:
            values["box_size"] = tuple(size)
        else:
            raise ConfigError("--box-size takes either one or three values")

    center = getattr(args, "box_center", None)
    if center:
        values["box_center"] = tuple(center)

    return values


# ---------------------------------------------------------------------------
# Subcommand implementations
# ---------------------------------------------------------------------------


def _wrap_note(text: str, width: int = 72, indent: str = "  ") -> str:
    """Wrap a paragraph for the terminal, indented so it reads as an aside."""
    import textwrap

    return textwrap.fill(
        text, width=width, initial_indent=indent, subsequent_indent=indent
    )


def cmd_build_app(args: argparse.Namespace) -> int:
    """Build the browser app, or report whether it needs building."""
    from . import webbuild

    status = webbuild.bundle_status()

    if args.check:
        print(f"{status.state}: {status.detail}")
        if status.newest_source is not None:
            print(f"  newest source: {status.newest_source}")
        return 0 if status.ok else 1

    if status.state == webbuild.NO_SOURCE:
        print(status.detail)
        return 0

    node = webbuild.find_node()
    print(f"node: {node or 'not found'} ({webbuild.node_version() or '?'})")
    try:
        out = webbuild.build(install=args.install)
    except webbuild.BuildError as exc:
        print(f"\nbuild failed: {exc}")
        return 1
    print(f"built into {out}")
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    from . import hostinfo, interpreters, webbuild

    host = hostinfo.detect()
    _bundle = webbuild.bundle_status()

    rows = deps.report()

    if args.json:
        payload = {
            "vinakit": __version__,
            "python": sys.version.split()[0],
            "executable": sys.executable,
            "host": host.to_dict(),
            "advisory": hostinfo.advisory(host),
            "dependencies": [
                {
                    "key": dep.key,
                    "name": dep.name,
                    "available": ok,
                    "detail": detail,
                    "required": dep.required,
                    "purpose": dep.purpose,
                    "install": dep.install,
                }
                for dep, ok, detail in rows
            ],
            "interpreters": [
                {
                    "executable": i.executable,
                    "version": i.version,
                    "modeller": i.modeller,
                }
                for i in interpreters.discover_interpreters()
            ],
            "browser_app": {
                "state": _bundle.state,
                "detail": _bundle.detail,
                "node": str(webbuild.find_node() or ""),
                "node_version": webbuild.node_version() or "",
                "newest_source": str(_bundle.newest_source or ""),
            },
        }
        print(json.dumps(payload, indent=2))
        return 0

    print(f"vinakit {__version__}")
    print(f"python  {sys.version.split()[0]}  ({sys.executable})")
    print(f"machine {host.label}")

    # Printed before the dependency list, not after, because on an ARM64
    # Windows machine it explains what half the list is about to say.
    advisory = hostinfo.advisory(host)
    if advisory:
        print()
        print(_wrap_note(advisory))
    print()

    # A stale bundle is not a missing dependency, so it does not belong
    # in the lists below, but it is the thing most likely to make a UI
    # change look as though it did nothing.
    if _bundle.should_report:
        print(_wrap_note(f"Browser app: {_bundle.detail}"))
        if _bundle.newest_source is not None:
            print(f"  newest source: {_bundle.newest_source}")
        node = webbuild.find_node()
        print(
            f"  node: {node} ({webbuild.node_version() or '?'})"
            if node else
            "  node: not found. conda install -c conda-forge nodejs"
        )
        print()

    available = [(d, det) for d, ok, det in rows if ok]
    missing = [(d, det) for d, ok, det in rows if not ok]

    print("Available")
    print("-" * 72)
    for dep, detail in available:
        print(f"  {dep.name:<32} {detail}")

    if missing:
        print()
        print("Missing")
        print("-" * 72)
        for dep, detail in missing:
            tag = "REQUIRED" if dep.required else "optional"
            print(f"  {dep.name:<32} [{tag}] {detail}")
            print(f"      used for: {dep.purpose}")
            print(f"      install : {dep.install}")
            if dep.note:
                print(f"      note    : {dep.note}")

    print()
    print(interpreters.describe_environment())

    required_missing = deps.missing_required()
    if required_missing:
        print()
        print(
            f"{len(required_missing)} required dependency/dependencies are "
            "missing; vinakit cannot run until they are installed."
        )
        return 1

    # Capability summary: what the user can actually do right now.
    print()
    print("Capabilities")
    print("-" * 72)
    capabilities = [
        ("fetch and parse structures", True),
        ("detect missing residues and atoms", deps.have("biopython")),
        ("repair gaps with MODELLER", deps.have("modeller")),
        (
            "protonate at a given pH",
            deps.have_any("pdbfixer", "reduce", "openbabel", "obabel_binary"),
        ),
        ("write receptor PDBQT", deps.have("meeko")),
        ("prepare ligands", deps.have("rdkit") and deps.have("meeko")),
        ("enumerate protonation states", deps.have("dimorphite")),
        ("dock", deps.have_any("vina_binary", "vina_python")),
        ("interaction fingerprints", deps.have_any("prolif", "plip")),
        ("symmetry-corrected RMSD", deps.have("rdkit") or deps.have("obrms")),
        ("Excel output", deps.have("openpyxl")),
    ]
    for label, ok in capabilities:
        print(f"  [{'yes' if ok else ' no'}] {label}")

    if not deps.have("pdbfixer"):
        print()
        print(
            "Note: PDBFixer is unavailable, so hydrogens will be placed by "
            "reduce or Open\n"
            "Babel. Neither performs pKa prediction. Open Babel in "
            "particular does not\n"
            "optimise histidine tautomers, which matters because histidine "
            "is the most\n"
            "common hydrogen-bond partner in binding sites. vinakit reports "
            "which path\n"
            "it used and flags affected residues."
        )

    return 0


def cmd_update(args: argparse.Namespace) -> int:
    """Report what an update would bring, or install it."""
    import json as _json

    from . import update as update_mod

    if args.apply:
        result = update_mod.apply(extras=args.extras)
        if args.json:
            print(_json.dumps(result, indent=2))
            return 0 if result["ok"] else 1
        if result["error"]:
            print(result["error"])
            return 1
        for step in result["steps"]:
            mark = "ok " if step["ok"] else "FAILED"
            print(f"  [{mark}] {step['what']}")
            if step["detail"]:
                for line in step["detail"].splitlines():
                    print(f"           {line}")
        if result["rerun_installer"]:
            print()
            print(
                "The conda environment changed in this update. Run the "
                "installer again to apply it:"
            )
            print("  ./install.sh          # macOS and Linux")
            print("  .\\install.ps1        # Windows")
        if result["restart_required"]:
            print()
            print("Restart the app to pick this up.")
        return 0 if result["ok"] else 1

    state = update_mod.status(fetch=not args.offline)
    if args.json:
        print(_json.dumps(state.as_dict(), indent=2))
        return 0

    if state.error:
        print(state.error)
        return 1

    print(f"installed at {state.repo}")
    print(f"branch       {state.branch}")
    print(f"commit       {state.local[:7]}")
    if state.behind == 0 and state.ahead == 0:
        print()
        print("Up to date.")
        return 0
    if state.behind:
        plural = "commit" if state.behind == 1 else "commits"
        print()
        print(f"{state.behind} new {plural} on origin/{state.branch}:")
        for commit in state.commits:
            print(f"  {commit['sha']}  {commit['date']}  {commit['subject']}")
    if state.blocked_because:
        print()
        print(state.blocked_because)
        return 1
    if state.updatable:
        print()
        print("Install it with: vinakit update --apply")
    return 0


def cmd_modeller_key(args: argparse.Namespace) -> int:
    """Install the MODELLER licence key, or report where one is already.

    Prints no key, ever. A credential echoed to a terminal is in that
    terminal's scrollback and in anything recording it.
    """
    from . import modeller_key as mk

    configs = mk.find_config_files()
    if not configs:
        print("No MODELLER installation found on this machine.")
        print("Install MODELLER first: https://salilab.org/modeller/")
        return 1

    key, source = mk.resolve_key(args.key)

    if not (args.save or args.apply):
        print(f"Key available from: {source}")
        print(f"Saved key file:     {mk.key_path()}")
        print("")
        print("MODELLER installations:")
        for path in configs:
            print(f"  [{mk.config_state(path)}] {path}")
        if key is None:
            print("")
            print(
                f"To install a key:  {mk.ENV_VAR}=... "
                "vinakit modeller-key --save --apply"
            )
        return 0

    if key is None:
        print(f"No key given. Set {mk.ENV_VAR} in the environment, or pass --key.")
        return 1

    if args.save:
        saved = mk.save_key(key)
        print(f"Key saved to {saved}")

    if args.apply:
        changed = 0
        for path in configs:
            state = mk.config_state(path)
            if state == "keyed" and not args.force:
                print(f"  already keyed, left alone: {path}")
                continue
            if state in {"unreadable", "unknown"}:
                print(f"  cannot write a key into: {path} ({state})")
                continue
            try:
                if mk.write_key(path, key):
                    changed += 1
                    print(f"  key written: {path}")
                else:
                    print(f"  unchanged: {path}")
            except (OSError, ValueError) as error:
                # Usually a system-wide install needing root. Say which
                # one and carry on with the rest rather than stopping.
                print(f"  could not write {path}: {error}")
        print(f"{changed} installation(s) updated.")

    return 0


def cmd_shortcut(args: argparse.Namespace) -> int:
    """Create or remove the desktop and application-list launchers."""
    import json as _json

    from . import shortcuts

    if args.remove:
        result = shortcuts.remove()
    else:
        result = shortcuts.create(desktop=not args.no_desktop)

    if args.json:
        print(_json.dumps(result, indent=2))
        return 0 if result["ok"] else 1

    for step in result["steps"]:
        mark = "ok " if step["ok"] else "FAILED"
        print(f"  [{mark}] {step['what']}")
        if step["detail"]:
            print(f"           {step['detail']}")
    if result["error"]:
        print(result["error"])
    return 0 if result["ok"] else 1


def cmd_init_config(args: argparse.Namespace) -> int:
    path = Path(args.path)
    if path.exists():
        print(f"{path} already exists; not overwriting.", file=sys.stderr)
        return 1
    path.write_text(example_config())
    print(f"wrote {path}")
    print("Edit it, then run:  vinakit screen --config", path)
    return 0


def cmd_prep_receptor(config: Config) -> int:
    from .pipeline import prepare_receptor

    result = prepare_receptor(config)
    print()
    for line in result.record.summary_lines():
        print(line)
    print()
    print(f"receptor PDBQT : {result.pdbqt_path}")
    print(f"protonated PDB : {result.protonated_pdb}")
    return 0


def cmd_box(config: Config) -> int:
    from .pipeline import determine_site

    structure, box = determine_site(config)
    print()
    for line in box.summary_lines():
        print(line)

    outdir = Path(config.outdir)
    config_path = box.write_vina_config(
        outdir / "vina.conf",
        exhaustiveness=config.exhaustiveness,
        num_modes=config.num_modes,
        energy_range=config.energy_range,
        seed=config.seed,
    )
    print()
    print(f"Vina config written to {config_path}")
    return 0


def cmd_prep_ligands(config: Config) -> int:
    from .ligprep import prepare_library

    if config.ligands is None:
        print("no ligand file given", file=sys.stderr)
        return 2

    batch = prepare_library(
        config.ligands,
        Path(config.outdir) / "ligands",
        ph=config.ph,
        enumerate_states=config.enumerate_protomers,
        max_protomers=config.max_protomers,
        minimise=config.mmff_optimise,
        n_embed_attempts=config.n_embed_attempts,
        seed=config.seed,
        skip_failures=config.skip_failed_ligands,
    )
    print()
    for line in batch.summary_lines():
        print(line)
    return 0 if batch.prepared else 1


def cmd_screen(config: Config) -> int:
    from .pipeline import run_screen

    outcome = run_screen(config)
    print()
    print(outcome.summary)
    return 0 if outcome.ok else 1


def cmd_dock(config: Config) -> int:
    from .pipeline import run_dock_only

    outcome = run_dock_only(config)
    print()
    print(outcome.summary)
    return 0 if outcome.ok else 1


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def cmd_app(args) -> int:
    """Launch the desktop app, or just its API server.

    By default this opens a native window. ``--server-only`` keeps it a
    plain HTTP server, which is what the frontend dev loop and any remote
    use want.
    """
    from pathlib import Path as _Path

    try:
        from .app import server as app_server
    except SystemExit as exc:
        print(str(exc), file=sys.stderr)
        return 4

    workspace = _Path(args.workspace).expanduser() if args.workspace else None

    if args.server_only:
        app_server.serve(workspace, host=args.host, port=args.port)
        return 0

    from .app import window

    return window.launch(
        workspace=workspace,
        host=args.host,
        port=args.port,
        open_browser=args.browser,
    )


def cmd_convert(args) -> int:
    """Convert structures to SYBYL mol2.

    Exits 0 when every file converted with bond orders that were stated or
    recovered, 1 when at least one had to be guessed, and 2 when a file
    failed outright -- so a pipeline can refuse a mol2 whose atom types
    cannot be trusted instead of carrying it downstream.
    """
    from . import convert as convert_mod

    out_dir = args.out_dir or (args.inputs[0].parent / "mol2")
    guessed = False
    failed = False

    for source in args.inputs:
        target = Path(out_dir) / f"{Path(source).stem}.mol2"
        try:
            record = convert_mod.to_mol2(
                source,
                target,
                poses=args.poses,
                charges=args.charges,
                allow_perceived=not args.strict,
            )
        except (convert_mod.ConversionError, deps.MissingDependency) as exc:
            print(f"{Path(source).name}: {exc}", file=sys.stderr)
            failed = True
            continue

        print(record.explain())
        if not record.trustworthy_typing:
            guessed = True

    if failed:
        return 2
    return 1 if guessed else 0


def cmd_figures(args) -> int:
    """Render publication figures from a finished run."""
    from . import figures as figures_mod

    try:
        data = figures_mod.load_run(args.run)
    except figures_mod.FigureError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    entries = figures_mod.catalogue(data)

    if args.figure_list:
        for entry in entries:
            mark = " " if entry["available"] else "-"
            print(f" {mark} {entry['key']:<24} {entry['title']}")
            print(f"     {entry['description']}")
            if not entry["available"]:
                print(f"     unavailable: needs {entry['needs']}")
        return 0

    keys = args.figure_keys or [e["key"] for e in entries if e["available"]]
    if not keys:
        print(
            "this run has no table any figure can be drawn from",
            file=sys.stderr,
        )
        return 2

    if getattr(args, "composite", False):
        try:
            composite = figures_mod.render_composite(
                args.run,
                keys,
                out_dir=args.out_dir,
                fmt=args.figure_format,
                dpi=args.dpi,
                width=args.width,
                transparent=args.transparent,
                name=args.name,
            )
        except figures_mod.FigureError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        size = composite["bytes"] / 1024
        detail = "vector" if composite["vector"] else f"{composite['dpi']} dpi"
        letters = ", ".join(
            f"{p['letter']}: {p['key']}" for p in composite["panels"]
        )
        print(
            f"  {composite['path']}  "
            f"({composite['width_mm']:.0f} x {composite['height_mm']:.0f} mm, "
            f"{detail}, {size:.0f} kB)"
        )
        print(f"  panels  {letters}")
        print(f"  caption {composite['caption']}")
        for note in composite["notes"]:
            print(f"  {note}", file=sys.stderr)
        return 1 if composite["notes"] else 0

    try:
        results = figures_mod.render(
            args.run,
            keys,
            out_dir=args.out_dir,
            fmt=args.figure_format,
            dpi=args.dpi,
            transparent=args.transparent,
        )
    except figures_mod.FigureError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    for result in results:
        if result["ok"]:
            size = result["bytes"] / 1024
            detail = "vector" if result["vector"] else f"{result['dpi']} dpi"
            print(f"  {result['path']}  ({detail}, {size:.0f} kB)")
        else:
            print(f"  {result['key']}: {result['error']}", file=sys.stderr)

    # A panel skipped for want of data is not an error. Exiting non-zero
    # when four of seven figures were drawn, because three needed more
    # ligands than the library has, reports failure for a run that did
    # everything it could. A genuine render failure still exits 1.
    broke = [r for r in results if not r["ok"] and not r.get("skipped")]
    drawn = [r for r in results if r["ok"]]
    if broke:
        return 1
    return 0 if drawn else 1


def cmd_admet_ml(args) -> int:
    """Predicted ADMET endpoints. Never merged with calculated ones."""
    from . import admet_ml

    ok, why = admet_ml.available()
    if not ok:
        print(why, file=sys.stderr)
        return 1

    from . import ligprep
    from rdkit import Chem

    try:
        compounds = []
        for mol, name in ligprep.read_molecules(args.ligands):
            if mol is None:
                continue
            try:
                Chem.SanitizeMol(mol)
            except Exception as error:
                print(
                    f"skipping {name}: RDKit could not sanitise it ({error})",
                    file=sys.stderr,
                )
                continue
            compounds.append((name, Chem.MolToSmiles(mol)))
    except Exception as error:
        print(f"could not read {args.ligands}: {error}", file=sys.stderr)
        return 1
    if not compounds:
        print(f"no compounds found in {args.ligands}", file=sys.stderr)
        return 1

    try:
        results = admet_ml.predict(compounds)
    except admet_ml.AdmetMLError as error:
        print(f"ADMET-AI could not run: {error}", file=sys.stderr)
        return 1

    wanted = set(args.category) if args.category else None

    if args.json:
        import json as _json

        payload = {
            "source": "ADMET-AI",
            "kind": "prediction",
            "caveats": list(admet_ml.STANDING_CAVEATS),
            "compounds": [r.to_dict() for r in results],
        }
        print(_json.dumps(payload, indent=2))
    else:
        print("Predicted ADMET endpoints (ADMET-AI)")
        print("=" * 72)
        for caveat in admet_ml.STANDING_CAVEATS:
            print(_wrap_note(caveat, width=70, indent="  "))
            print()
        for result in results:
            for line in admet_ml.summary_lines(result, categories=wanted):
                print(line)
            print()

    if args.out:
        try:
            _write_admet_ml_csv(args.out, results, wanted)
        except OSError as error:
            print(f"could not write {args.out}: {error}", file=sys.stderr)
            return 1
        print(f"wrote {args.out}", file=sys.stderr)

    flagged = sum(len(r.flagged) for r in results)
    if flagged:
        print(
            f"{flagged} value(s) fell outside the physically possible range "
            "and are marked; they are not usable as stated.",
            file=sys.stderr,
        )
    return 0


def _write_admet_ml_csv(path, results, wanted) -> None:
    """One row per compound per endpoint, with provenance in every row."""
    import csv

    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow([
            "compound", "smiles", "category", "endpoint", "value", "unit",
            "task", "training_set", "n_train", "drugbank_percentile",
            "outside_possible_range", "kind", "source",
        ])
        for result in results:
            for prediction in result.predictions:
                endpoint = prediction.endpoint
                if wanted is not None and endpoint.category not in wanted:
                    continue
                writer.writerow([
                    result.name, result.smiles, endpoint.category,
                    endpoint.label, f"{prediction.value:.6g}", endpoint.unit,
                    endpoint.task, endpoint.dataset, endpoint.n_train or "",
                    "" if prediction.percentile is None
                    else f"{prediction.percentile:.2f}",
                    "yes" if prediction.out_of_range else "no",
                    "prediction", "ADMET-AI",
                ])


def cmd_known(args) -> int:
    """List compounds observed bound to a target elsewhere in the PDB.

    Exits 3 when the target resolves but nothing suitable was found. That
    is a real answer -- plenty of targets have structures with nothing
    but buffer bound -- and it is not the same as a failed lookup.
    """
    from . import known as known_mod
    from . import pdbio as _pdbio
    from . import variants as _variants

    target = args.target.strip()
    cache = Path(args.cache_dir) if args.cache_dir else None
    accession = target.upper()
    exclude: set[str] = set()

    # A PDB ID has to be resolved to an accession first, and its own bound
    # ligand set aside: it is the redock control, not a reference.
    if _pdbio.looks_like_pdb_id(target):
        try:
            structure = _pdbio.load_structure(target, cache_dir=cache)
            reports = _variants.check_structure(structure, cache_dir=cache)
        except (FileNotFoundError, RuntimeError, ValueError) as exc:
            print(f"{target}: {exc}", file=sys.stderr)
            return 2
        accession = next(
            (r.accession for r in reports if getattr(r, "accession", "")), ""
        )
        if not accession:
            print(
                f"{target} could not be mapped to a UniProt accession, so "
                "the PDB cannot be searched for other structures of the "
                "same target.",
                file=sys.stderr,
            )
            return 2
        # This structure's own bound ligand is the redock control, not a
        # reference: docking it again under another name would double
        # count the one compound whose pose is already known here.
        exclude = {
            het.resname.upper()
            for het in structure.het_residues()
            if getattr(het, "resname", "")
        }
        print(f"{target} maps to UniProt {accession}", file=sys.stderr)

    try:
        found = known_mod.reference_ligands(
            accession,
            limit=args.limit,
            include_cofactors=args.cofactors,
            exclude=exclude,
            cache_dir=cache,
        )
    except known_mod.KnownError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    if args.smiles:
        for ligand in found.kept:
            print(f"{ligand.smiles}\tREF-{ligand.comp_id}")
        return 0 if found.kept else 3

    for line in found.summary_lines():
        print(line)
    if not found.kept:
        for note in found.notes:
            print(f"  note: {note}")
        return 3

    print()
    print(f"{'ID':8s} {'seen':>4s} {'MW':>8s}  name")
    for ligand in found.kept:
        weight = f"{ligand.formula_weight:.1f}" if ligand.formula_weight else "?"
        print(
            f"{ligand.comp_id:8s} {ligand.n_entries:4d} {weight:>8s}  "
            f"{ligand.name[:44]}"
        )

    if args.show_excluded:
        print()
        print("set aside:")
        for ligand in sorted(found.excluded, key=lambda l: l.excluded):
            print(f"  {ligand.comp_id:8s} {ligand.excluded}")

    print()
    for note in found.notes:
        print(f"note: {note}")
    for caveat in known_mod.STANDING_CAVEATS:
        print(_wrap_note(caveat))
    return 0


def cmd_methods(args) -> int:
    """Write a methods paragraph from a run's own record.

    Exits 4 when the report was produced but something it wanted was not
    recorded. The text is still written -- a methods section with a
    labelled gap is more useful than none -- but the exit code lets a
    script notice that a human has to finish it.
    """
    from . import methods as methods_mod

    run_dir = Path(args.run)
    if not run_dir.is_dir():
        print(f"{run_dir} is not a directory", file=sys.stderr)
        return 2

    report = methods_mod.build(run_dir)
    if not report.paragraphs:
        print(
            f"{run_dir} does not look like a finished run: neither "
            "summary.txt nor config.resolved.yaml could be read, so there "
            "is nothing to describe.",
            file=sys.stderr,
        )
        return 2

    caveat = not args.no_caveat
    text = (
        report.markdown(caveat=caveat)
        if args.methods_format == "markdown"
        else report.text(caveat=caveat)
    )

    if args.out:
        destination = Path(args.out)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(text)
        print(f"written: {destination}")
        print(f"  {len(report.references)} reference(s) cited")
    else:
        print(text, end="")

    if report.gaps:
        print(
            f"\n{len(report.gaps)} item(s) could not be determined from this "
            "run and are listed in the output.",
            file=sys.stderr,
        )
        return 4
    return 0


def cmd_export(args) -> int:
    """Join a run's scores to its per-residue contacts.

    Exits 3 rather than 0 when the run has scores but no interaction
    analysis. An empty contacts table written with a cheerful exit code
    would be read as "this compound touches nothing", when the truth is
    that nobody looked.
    """
    from . import export as export_mod

    run_dir = Path(args.run)
    if not run_dir.is_dir():
        print(f"{run_dir} is not a directory", file=sys.stderr)
        return 2

    try:
        contacts = export_mod.collect(run_dir)
    except FileNotFoundError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    if not contacts:
        print(
            f"{run_dir} has no interaction analysis, so there are no "
            "residues to join the scores to. The scores alone are in "
            f"{run_dir / 'results.csv'}.",
            file=sys.stderr,
        )
        return 3

    comments = not args.no_comments
    written = []
    if args.layout in ("long", "both"):
        target = (
            Path(args.out)
            if args.out and args.layout != "both"
            else run_dir / "contacts.csv"
        )
        written.append(
            export_mod.write_long(
                contacts, target, run_dir=run_dir, comments=comments
            )
        )
    if args.layout in ("wide", "both"):
        target = (
            Path(args.out)
            if args.out and args.layout != "both"
            else run_dir / "contacts_by_ligand.csv"
        )
        written.append(
            export_mod.write_wide(
                contacts, target, run_dir=run_dir, comments=comments
            )
        )

    ligands = len({c.ligand for c in contacts})
    poses = sorted({c.pose for c in contacts})
    print(
        f"{len(contacts)} contact(s) for {ligands} ligand(s), "
        f"from pose {', '.join(str(p) for p in poses)}"
    )
    for path in written:
        print(f"  written: {path}")
    print(f"  note: {export_mod.STANDING_CAVEAT}")
    return 0


def cmd_fetch(args) -> int:
    """Download structures from AlphaFold and compounds from PubChem.

    Exits 0 when everything asked for arrived, 1 when some of it did and
    some did not, and 2 when none of it did. The middle case is the one
    that matters: a library of five hundred names will contain a few
    PubChem cannot resolve, and reporting that as total failure would
    throw away the other four hundred and ninety-five.
    """
    from . import alphafold as _alphafold
    from . import pubchem as _pubchem

    out = Path(args.out) if args.out else Path.cwd()
    cache = Path(args.cache_dir) if args.cache_dir else None

    structures = [q for q in args.queries if _alphafold.looks_like_alphafold(q)]
    compounds = [q for q in args.queries if q not in structures]

    wrote: list[Path] = []
    failed = 0

    for query in structures:
        try:
            model = _alphafold.fetch_alphafold(query, cache_dir=cache)
        except (FileNotFoundError, RuntimeError, ValueError) as exc:
            print(f"{query}: {exc}", file=sys.stderr)
            failed += 1
            continue
        destination = (
            out if out.suffix == ".pdb" else out / f"{model.entry_id}.pdb"
        )
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(model.path.read_text())
        wrote.append(destination)
        for line in model.summary_lines():
            print(line)
        for note in model.notes:
            print(f"  note: {note}")
        print(f"  written: {destination}")

    if compounds:
        found, problems = _pubchem.fetch_many(
            compounds, with_sdf=not args.smiles, prefer_3d=not args.no_3d
        )
        for compound in found:
            print(
                f"{compound.query}: {compound.label} "
                f"(CID {compound.cid}, {compound.formula}, "
                f"MW {compound.molecular_weight:g})"
            )
            for note in compound.notes:
                print(f"  note: {note}")
        if found:
            suffix = ".smi" if args.smiles else ".sdf"
            destination = (
                out
                if out.suffix in {".smi", ".sdf"}
                else out / f"pubchem-library{suffix}"
            )
            _pubchem.write_library(
                found, destination, as_sdf=not args.smiles
            )
            wrote.append(destination)
            print(f"  written: {destination} ({len(found)} compound(s))")
        for problem in problems:
            print(f"{problem.query}: {problem.reason}", file=sys.stderr)
            failed += 1

    if failed and not wrote:
        return 2
    return 1 if failed else 0


def cmd_variants(args) -> int:
    """Compare a structure's chains against their reference sequences.

    Exits 0 when every checked chain matches its reference, 1 when a
    mutation was found, and 3 when nothing could be checked -- so a script
    can tell "this is wild type" from "I do not know", which is the whole
    point of the check.
    """
    import json as _json

    from . import variants as _variants
    from .pdbio import load_structure as _load

    cache = args.cache_dir or Path.cwd() / ".vinakit-cache"
    try:
        structure = _load(args.receptor, cache_dir=cache)
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        print(f"could not load {args.receptor}: {exc}", file=sys.stderr)
        return 2

    site = set(args.variant_site or []) or None
    results = _variants.check_structure(
        structure,
        chains=args.variant_chains or None,
        cache_dir=cache,
        site_residues=site,
    )

    if args.json:
        print(_json.dumps([r.to_dict() for r in results], indent=2))
    else:
        print(_variants.summarise(results))

    if not any(r.ok for r in results):
        return 3
    if any(r.mutations for r in results if r.ok):
        return 1
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if not args.command:
        parser.print_help()
        return 0

    # Commands that need no config or logging setup.
    if args.command == "doctor":
        setup_logging(verbose=False, quiet=True)
        return cmd_doctor(args)
    if args.command == "build-app":
        setup_logging(verbose=False, quiet=False)
        return cmd_build_app(args)
    if args.command == "update":
        return cmd_update(args)

    if args.command == "shortcut":
        return cmd_shortcut(args)
    if args.command == "modeller-key":
        return cmd_modeller_key(args)


    if args.command == "init-config":
        return cmd_init_config(args)
    if args.command == "app":
        return cmd_app(args)
    if args.command == "variants":
        setup_logging(verbose=getattr(args, "verbose", False), quiet=True)
        return cmd_variants(args)
    if args.command == "admet-ml":
        setup_logging(verbose=getattr(args, "verbose", False), quiet=True)
        return cmd_admet_ml(args)
    if args.command == "known":
        setup_logging(verbose=getattr(args, "verbose", False), quiet=True)
        return cmd_known(args)
    if args.command == "methods":
        setup_logging(verbose=getattr(args, "verbose", False), quiet=True)
        return cmd_methods(args)
    if args.command == "export":
        setup_logging(verbose=getattr(args, "verbose", False), quiet=True)
        return cmd_export(args)
    if args.command == "fetch":
        setup_logging(verbose=getattr(args, "verbose", False), quiet=True)
        return cmd_fetch(args)
    if args.command == "convert":
        setup_logging(verbose=getattr(args, "verbose", False), quiet=True)
        return cmd_convert(args)
    if args.command == "figures":
        setup_logging(verbose=getattr(args, "verbose", False), quiet=True)
        return cmd_figures(args)

    try:
        config = build_config(_cli_values(args), getattr(args, "config", None))
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2

    outdir = Path(config.outdir)
    outdir.mkdir(parents=True, exist_ok=True)

    logger = setup_logging(
        default_log_path(outdir),
        verbose=config.verbose,
        quiet=config.quiet,
    )
    log_banner(logger, list(sys.argv))

    set_interactive(config.interactive)
    config.dump(outdir / "config.resolved.yaml")

    required_missing = deps.missing_required()
    if required_missing:
        for dep in required_missing:
            logger.error(
                "%s is required but missing. Install: %s", dep.name, dep.install
            )
        return 1

    handlers = {
        "prep-receptor": cmd_prep_receptor,
        "box": cmd_box,
        "prep-ligands": cmd_prep_ligands,
        "dock": cmd_dock,
        "screen": cmd_screen,
    }

    handler = handlers.get(args.command)
    if handler is None:
        parser.print_help()
        return 2

    try:
        return handler(config)
    except NoDefaultAvailable as exc:
        logger.error("%s", exc)
        logger.error(
            "This run could not continue without a decision it was not "
            "allowed to make. Re-run interactively, or supply the value on "
            "the command line."
        )
        return 3
    except deps.MissingDependency as exc:
        logger.error("%s", exc)
        return 4
    except KeyboardInterrupt:
        logger.warning("interrupted")
        return 130
    except Exception as exc:
        logger.exception("unhandled error: %s", exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
