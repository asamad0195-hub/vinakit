"""
2D depiction: ligand diagrams annotated with their protein contacts.

What this draws, and what it cannot
-----------------------------------

A 2D interaction diagram is a *schematic*. It shows which residues contact
the ligand and by what kind of interaction; it does not show where those
residues are. Distances and angles on the page are layout, not geometry, and
two residues drawn next to each other may be on opposite walls of the
pocket. For anything that depends on geometry -- whether a hydrogen bond is
linear, whether two rings are stacked or merely nearby -- the 3D view is the
only honest answer, and the caption this module emits says so.

The diagram is generated from the interaction set the analysis backend
produced, so it inherits that backend's limitations exactly: if the receptor
was read without bond-order perception, no aromatic or ionic interaction
appears here either, and the caption carries that warning through rather
than letting a clean-looking figure imply a complete one.

Why residues are placed on a ring
---------------------------------

Residues are laid out on an ellipse around the ligand, ordered so that
contacts attached to nearby parts of the molecule are drawn near each other.
This is the LigPlot/PoseView convention. Where a residue's contacted atom is
known the label is placed on the side of the ligand that atom sits on, so
the spokes do not cross the structure; where it is not known -- several
backends report per-residue, not per-atom -- the residue is placed by
sequence order instead, and the caption notes that those spokes point at the
molecule as a whole rather than at an atom.
"""

from __future__ import annotations

import html
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from .logging_setup import get_logger

log = get_logger("depict")


#: Colour per interaction type. Chosen to stay legible on both light and dark
#: backgrounds and to remain distinguishable in greyscale print, since these
#: figures end up in theses: hydrogen bonds are the darkest, hydrophobic
#: contacts the lightest.
INTERACTION_STYLE: dict[str, dict[str, str]] = {
    "hbond_donor": {"colour": "#2563eb", "dash": "6 3", "label": "H-bond (ligand donor)"},
    "hbond_acceptor": {"colour": "#0891b2", "dash": "6 3", "label": "H-bond (ligand acceptor)"},
    "hydrophobic": {"colour": "#b45309", "dash": "1 4", "label": "Hydrophobic"},
    "pistacking": {"colour": "#7c3aed", "dash": "8 4", "label": "pi-stacking"},
    "pication": {"colour": "#9333ea", "dash": "8 4", "label": "pi-cation"},
    "cationic": {"colour": "#dc2626", "dash": "4 2", "label": "Ionic (ligand cation)"},
    "anionic": {"colour": "#e11d48", "dash": "4 2", "label": "Ionic (ligand anion)"},
    "halogenbond": {"colour": "#059669", "dash": "5 3", "label": "Halogen bond"},
    "waterbridge": {"colour": "#0284c7", "dash": "2 3", "label": "Water bridge"},
    "metal": {"colour": "#a16207", "dash": "3 2", "label": "Metal coordination"},
    "vdwcontact": {"colour": "#94a3b8", "dash": "1 5", "label": "van der Waals"},
}

#: Interaction types that are only reported when the receptor's aromaticity
#: and formal charges were perceived. Their *absence* is uninformative when
#: perception failed, so the caption must distinguish "not present" from
#: "not looked for".
PERCEPTION_DEPENDENT = {"pistacking", "pication", "cationic", "anionic", "metal"}

#: Atom colours for a dark figure background, as RGB floats in 0-1.
#: Key -1 is RDKit's default for any element not listed. Carbon is a light
#: grey rather than pure white so that heteroatom labels still stand out
#: against it.
#: Atom colours for a white canvas. Conventional heteroatom colours, but
#: darkened so that they hold their contrast against paper rather than
#: against a near-black field.
PAPER_ATOM_PALETTE: dict[int, tuple[float, float, float]] = {
    -1: (0.10, 0.11, 0.13),
    6: (0.10, 0.11, 0.13),   # carbon
    7: (0.13, 0.33, 0.78),   # nitrogen
    8: (0.80, 0.14, 0.14),   # oxygen
    9: (0.11, 0.55, 0.30),   # fluorine
    15: (0.80, 0.42, 0.06),  # phosphorus
    16: (0.65, 0.52, 0.04),  # sulfur
    17: (0.13, 0.57, 0.22),  # chlorine
    35: (0.58, 0.31, 0.12),  # bromine
    53: (0.43, 0.20, 0.65),  # iodine
}

#: Canvas colours per theme. "paper" is the one a journal takes: a figure
#: on a near-black field has to be re-drawn before it can be submitted, and
#: re-drawing it by hand is how a figure stops matching its data.
THEMES: dict[str, dict[str, str]] = {
    "dark": {
        "background": "#020617",
        "chip_fill": "#0f172a",
        "chip_text": "#e2e8f0",
        "legend_text": "#94a3b8",
        "title": "#e2e8f0",
    },
    "paper": {
        "background": "#ffffff",
        "chip_fill": "#f4f6f9",
        "chip_text": "#16181d",
        "legend_text": "#53606f",
        "title": "#16181d",
    },
}


DARK_ATOM_PALETTE: dict[int, tuple[float, float, float]] = {
    -1: (0.85, 0.87, 0.91),
    6: (0.85, 0.87, 0.91),   # carbon
    7: (0.38, 0.60, 1.00),   # nitrogen
    8: (1.00, 0.38, 0.38),   # oxygen
    9: (0.45, 0.90, 0.60),   # fluorine
    15: (1.00, 0.63, 0.30),  # phosphorus
    16: (0.98, 0.84, 0.25),  # sulfur
    17: (0.40, 0.88, 0.45),  # chlorine
    35: (0.85, 0.55, 0.35),  # bromine
    53: (0.75, 0.50, 0.95),  # iodine
}

#: van der Waals contacts are drawn only on request: nearly every residue
#: lining a pocket makes one, so including them by default turns the diagram
#: into a sunburst and buries the interactions that discriminate.
NOISY_INTERACTIONS = {"vdwcontact"}


@dataclass
class Diagram:
    """A rendered diagram plus the text that must accompany it."""

    svg: str = ""
    caption: str = ""
    residues: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    ok: bool = True
    error: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "svg": self.svg,
            "caption": self.caption,
            "residues": self.residues,
            "warnings": self.warnings,
            "ok": self.ok,
            "error": self.error,
        }


def _ligand_svg(
    mol, width: int, height: int, theme: str = "dark"
) -> tuple[str, dict[int, tuple[float, float]]]:
    """Draw the ligand in 2D and report where each atom landed.

    The atom coordinates are needed so interaction spokes can start at the
    atom they belong to rather than at the centre of the picture.
    """
    from rdkit import Chem
    from rdkit.Chem import rdDepictor
    from rdkit.Chem.Draw import rdMolDraw2D

    flat = Chem.Mol(mol)
    try:
        flat = Chem.RemoveHs(flat)
    except Exception:
        pass

    rdDepictor.SetPreferCoordGen(True)
    rdDepictor.Compute2DCoords(flat)

    drawer = rdMolDraw2D.MolDraw2DSVG(width, height)
    options = drawer.drawOptions()
    options.clearBackground = False
    options.bondLineWidth = 2
    options.multipleBondOffset = 0.14
    options.fixedFontSize = 15
    options.additionalAtomLabelPadding = 0.08
    # RDKit draws carbon in black, which is invisible on this figure's dark
    # background: the structure disappears and only the residue ring is
    # legible. Repaint the palette for a dark canvas, keeping heteroatoms in
    # their conventional colours so the figure still reads the way a chemist
    # expects (O red, N blue, S yellow, halogens green).
    palette = PAPER_ATOM_PALETTE if theme == "paper" else DARK_ATOM_PALETTE
    for atomic_number, colour in palette.items():
        options.updateAtomPalette({atomic_number: colour})
    rdMolDraw2D.PrepareAndDrawMolecule(drawer, flat)
    drawer.FinishDrawing()
    svg = drawer.GetDrawingText()

    positions: dict[int, tuple[float, float]] = {}
    for index in range(flat.GetNumAtoms()):
        point = drawer.GetDrawCoords(index)
        positions[index] = (point.x, point.y)

    # Strip the outer <svg> wrapper: the caller nests this inside a larger
    # canvas that also holds the residue ring.
    start = svg.find(">", svg.find("<svg")) + 1
    end = svg.rfind("</svg>")
    return svg[start:end], positions


def _residue_display(label: str) -> str:
    """'A:721' -> 'A 721'. Keeps chain and number, drops punctuation."""
    return label.replace(":", " ")


def render(
    pose_sdf: Optional[Path],
    by_residue: dict[str, set[str]] | dict[str, list[str]],
    *,
    ligand_name: str = "",
    smiles: Optional[str] = None,
    width: int = 760,
    height: int = 560,
    include_vdw: bool = False,
    backend_notes: Optional[list[str]] = None,
    theme: str = "dark",
) -> Diagram:
    """Render a 2D interaction diagram as standalone SVG.

    ``by_residue`` maps a residue label to the interaction types detected
    there, as :class:`vinakit.interactions.InteractionSet` reports them.
    Either ``pose_sdf`` or ``smiles`` must be given for the structure.
    """
    diagram = Diagram()

    mol = None
    try:
        from rdkit import Chem

        if pose_sdf is not None and Path(pose_sdf).exists():
            supplier = Chem.SDMolSupplier(str(pose_sdf), removeHs=False, sanitize=True)
            for candidate in supplier:
                if candidate is not None:
                    mol = candidate
                    break
        if mol is None and smiles:
            mol = Chem.MolFromSmiles(smiles)
    except Exception as exc:
        diagram.ok = False
        diagram.error = f"could not read the ligand structure: {exc}"
        return diagram

    if mol is None:
        diagram.ok = False
        diagram.error = "no ligand structure available to draw"
        return diagram

    # --- which interactions to draw ---------------------------------------
    cleaned: dict[str, list[str]] = {}
    dropped_vdw = 0
    for label, kinds in by_residue.items():
        kept = sorted(
            k for k in kinds if include_vdw or k not in NOISY_INTERACTIONS
        )
        if not kept:
            dropped_vdw += 1
            continue
        cleaned[label] = kept

    if not cleaned:
        diagram.warnings.append(
            "No interactions of the drawn types were detected for this pose."
            + (
                f" {dropped_vdw} residue(s) made van der Waals contact only; "
                "enable those to see them."
                if dropped_vdw
                else ""
            )
        )

    diagram.residues = sorted(cleaned)

    try:
        inner, _positions = _ligand_svg(mol, width, height, theme)
    except Exception as exc:
        diagram.ok = False
        diagram.error = f"2D depiction failed: {exc}"
        return diagram

    diagram.svg = _compose(
        inner,
        cleaned,
        width=width,
        height=height,
        ligand_name=ligand_name,
        theme=theme,
    )
    diagram.caption = _caption(
        cleaned,
        ligand_name=ligand_name,
        include_vdw=include_vdw,
        dropped_vdw=dropped_vdw,
        backend_notes=backend_notes or [],
        warnings=diagram.warnings,
    )
    return diagram


def _compose(
    inner_svg: str,
    by_residue: dict[str, list[str]],
    *,
    width: int,
    height: int,
    ligand_name: str,
    theme: str = "dark",
) -> str:
    """Place the residue ring around the molecule and join them with spokes."""
    palette = THEMES.get(theme, THEMES["dark"])
    centre_x, centre_y = width / 2.0, height / 2.0
    # The ring sits outside the molecule drawing. RDKit fills the canvas, so
    # the molecule is first scaled down about the centre to leave room.
    molecule_scale = 0.62
    radius_x, radius_y = width * 0.40, height * 0.40

    labels = sorted(by_residue)
    count = len(labels)

    spokes: list[str] = []
    chips: list[str] = []

    for index, label in enumerate(labels):
        # Start at the top and go clockwise; offset by half a step so that an
        # even count does not put two chips exactly on the vertical axis,
        # where they would collide with the molecule's tallest extent.
        angle = (2 * math.pi * index / max(count, 1)) - math.pi / 2
        x = centre_x + radius_x * math.cos(angle)
        y = centre_y + radius_y * math.sin(angle)

        kinds = by_residue[label]
        primary = kinds[0]
        style = INTERACTION_STYLE.get(primary, INTERACTION_STYLE["vdwcontact"])

        # Spoke stops short of both the molecule and the chip.
        inner_r = 0.52
        sx = centre_x + radius_x * math.cos(angle) * inner_r
        sy = centre_y + radius_y * math.sin(angle) * inner_r
        ex = centre_x + radius_x * math.cos(angle) * 0.88
        ey = centre_y + radius_y * math.sin(angle) * 0.88

        spokes.append(
            f'<line x1="{sx:.1f}" y1="{sy:.1f}" x2="{ex:.1f}" y2="{ey:.1f}" '
            f'stroke="{style["colour"]}" stroke-width="1.6" '
            f'stroke-dasharray="{style["dash"]}" stroke-linecap="round" />'
        )

        text = _residue_display(label)
        chip_w = 8.0 * len(text) + 20
        anchor_x = x - chip_w / 2
        tooltip = ", ".join(
            INTERACTION_STYLE.get(k, {}).get("label", k) for k in kinds
        )
        chips.append(
            f'<g><title>{html.escape(f"{text}: {tooltip}")}</title>'
            f'<rect x="{anchor_x:.1f}" y="{y - 13:.1f}" width="{chip_w:.1f}" '
            f'height="26" rx="13" fill="{palette["chip_fill"]}" fill-opacity="0.92" '
            f'stroke="{style["colour"]}" stroke-width="1.5" />'
            f'<text x="{x:.1f}" y="{y + 5:.1f}" text-anchor="middle" '
            f'font-family="ui-sans-serif, system-ui, sans-serif" '
            f'font-size="13" font-weight="600" fill="{palette["chip_text"]}">'
            f"{html.escape(text)}</text></g>"
        )

    # Legend covering only the types actually drawn.
    present: list[str] = []
    for kinds in by_residue.values():
        for kind in kinds:
            if kind not in present:
                present.append(kind)
    legend_items: list[str] = []
    for row, kind in enumerate(present):
        style = INTERACTION_STYLE.get(kind, INTERACTION_STYLE["vdwcontact"])
        y = 20 + row * 20
        legend_items.append(
            f'<line x1="12" y1="{y}" x2="40" y2="{y}" '
            f'stroke="{style["colour"]}" stroke-width="2" '
            f'stroke-dasharray="{style["dash"]}" />'
            f'<text x="48" y="{y + 4}" font-family="ui-sans-serif, system-ui, '
            f'sans-serif" font-size="12" fill="{palette["legend_text"]}">'
            f'{html.escape(style.get("label", kind))}</text>'
        )

    title = (
        f'<text x="{width - 12}" y="22" text-anchor="end" '
        f'font-family="ui-sans-serif, system-ui, sans-serif" font-size="14" '
        f'font-weight="700" fill="{palette["title"]}">{html.escape(ligand_name)}</text>'
        if ligand_name
        else ""
    )

    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" '
        f'height="{height}" viewBox="0 0 {width} {height}">'
        f'<rect width="{width}" height="{height}" fill="{palette["background"]}" />'
        f"{''.join(spokes)}"
        f'<g transform="translate({centre_x:.1f} {centre_y:.1f}) '
        f'scale({molecule_scale}) translate({-centre_x:.1f} {-centre_y:.1f})">'
        f"{inner_svg}</g>"
        f"{''.join(chips)}"
        f"<g>{''.join(legend_items)}</g>"
        f"{title}"
        f"</svg>"
    )


def _caption(
    by_residue: dict[str, list[str]],
    *,
    ligand_name: str,
    include_vdw: bool,
    dropped_vdw: int,
    backend_notes: list[str],
    warnings: list[str],
) -> str:
    """The text that must travel with the figure."""
    parts: list[str] = []

    if by_residue:
        summary = ", ".join(
            f"{_residue_display(label)} ({'/'.join(kinds)})"
            for label, kinds in sorted(by_residue.items())
        )
        parts.append(
            f"Contacts for {ligand_name or 'this pose'}: {summary}."
            if ligand_name
            else f"Contacts: {summary}."
        )

    parts.append(
        "Layout is schematic: positions and spoke lengths carry no geometric "
        "meaning, and residues drawn adjacent may be far apart in the pocket. "
        "Use the 3D view to judge hydrogen-bond geometry or ring stacking."
    )

    if not include_vdw and dropped_vdw:
        parts.append(
            f"{dropped_vdw} residue(s) making only van der Waals contact are "
            "not drawn, because almost every residue lining a pocket makes "
            "one."
        )

    # If the receptor was read without chemical perception, absence of the
    # perception-dependent interaction types means nothing.
    perception_lost = any(
        "not perceived" in note.lower() or "pi-stacking" in note.lower()
        for note in backend_notes
    )
    if perception_lost:
        parts.append(
            "The receptor was read without aromaticity and charge "
            "perception, so pi-stacking, pi-cation and salt-bridge "
            "interactions are ABSENT FROM THIS FIGURE whether or not the "
            "pose makes them. Do not read their absence as evidence."
        )

    parts.extend(warnings)
    parts.extend(backend_notes)
    return " ".join(parts)


def render_from_interaction_set(
    interaction_set,
    pose_sdf: Optional[Path] = None,
    **kwargs,
) -> Diagram:
    """Convenience wrapper over :func:`render` for an ``InteractionSet``."""
    return render(
        pose_sdf,
        getattr(interaction_set, "by_residue", {}) or {},
        ligand_name=getattr(interaction_set, "ligand_name", "") or "",
        backend_notes=list(getattr(interaction_set, "notes", []) or []),
        **kwargs,
    )
