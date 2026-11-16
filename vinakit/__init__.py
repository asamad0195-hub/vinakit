"""
vinakit -- an AutoDock Vina workflow toolkit.

A command-line pipeline for structure-based virtual screening:

    receptor prep  ->  grid box  ->  ligand prep  ->  dock  ->  analyse

Design principles
-----------------

**Nothing important happens silently.** A docking pipeline rarely crashes
when it goes wrong; it returns a plausible-looking number for the wrong
calculation. Every consequential automatic choice -- which pocket, which
protonation backend, which ligands were dropped -- is logged as a DECISION
line and surfaced in the final report.

**Ask rather than guess.** When the tool cannot work something out (no
binding site found, several equally good candidates, a missing backend), it
asks. Every prompt has a default, so `--non-interactive` runs still work and
agree with what the interactive run would have chosen.

**Degrade honestly.** Optional dependencies are genuinely optional. When a
preferred backend is missing the toolkit falls back, says which path it
used, and says what was lost by not using the better one.

**Validate aggressively.** A separate cross-validation layer checks the
things that are easy to get wrong and hard to notice: does the box actually
contain the site, did the rebuilt model drift from its template, did the
docked pose get clipped at a box face, can the native ligand be recovered.

Entry point
-----------

    vinakit doctor                 # what is installed, what is missing
    vinakit prep-receptor 4KEY     # fetch, repair, protonate, convert
    vinakit box 4KEY               # find the site, write a Vina config
    vinakit prep-ligands lib.smi   # 2D -> 3D -> PDBQT
    vinakit dock ...               # run Vina
    vinakit screen ...             # the whole pipeline end to end
    vinakit validate ...           # cross-checks on an existing run
"""

from __future__ import annotations

__version__ = "0.1.0"
__all__ = ["__version__"]
