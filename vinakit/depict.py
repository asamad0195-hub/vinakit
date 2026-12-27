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
from typing import Any, Iterable, Optional

from .logging_setup import get_logger

log = get_logger("depict")


#: Colour per interaction type. Chosen to stay legible on both light and dark
#: backgrounds and to remain distinguishable in greyscale print, since these
#: figures end up in theses: hydrogen bonds are the darkest, hydrophobic
#: contacts the lightest.
INTERACTION_STYLE: dict[str, dict[str, str]] = {
    "hbond_donor": {"colour": "#2563eb", "dash": "6 3", "label": "H-bond (ligand donor)"},
    "hbond_acceptor": {"colour": "#0891b2", "dash": "6 3", "label": "H-bond (ligand acceptor)"},
    "hydrophobic": {"colour": "#b45309", "dash": "1 4", "label": "Hydrophobic contact"},
    "pistacking": {"colour": "#7c3aed", "dash": "8 4", "label": "pi-stacking"},
    "pication": {"colour": "#9333ea", "dash": "8 4", "label": "pi-cation"},
    "cationic": {"colour": "#dc2626", "dash": "4 2", "label": "Ionic (ligand cation)"},
    "anionic": {"colour": "#e11d48", "dash": "4 2", "label": "Ionic (ligand anion)"},
    "halogenbond": {"colour": "#059669", "dash": "5 3", "label": "Halogen bond"},
    "waterbridge": {"colour": "#0284c7", "dash": "2 3", "label": "Water bridge"},
    "metal": {"colour": "#a16207", "dash": "3 2", "label": "Metal coordination"},
    "vdwcontact": {"colour": "#94a3b8", "dash": "1 5", "label": "van der Waals"},
    # Not an interaction: a residue close enough to be worth drawing, with
    # nothing typed detected for it. Schrodinger's diagram does the same --
    # residues inside the cutoff with no line are read as making
    # nonspecific contact.
    "proximity": {"colour": "#64748b", "dash": "2 6", "label": "Within cutoff"},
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


# Residue classes, for colouring the chips.
#
# Schrodinger's Ligand Interaction Diagram colours each residue by its
# property rather than giving every residue the same chip, which is what
# lets a reader see at a glance whether a pocket is hydrophobic or charged.
# That idea is worth having; the colours are not theirs. Their legend is
# published as an image and the documentation does not state the values, so
# these are chosen here to stay distinguishable on both canvases and to
# keep the conventional warm/cool split for charge.
RESIDUE_CLASSES: dict[str, str] = {}
for _names, _kind in (
    (("ARG", "LYS", "HIS", "HIE", "HID", "HIP", "HSD", "HSE"), "positive"),
    (("ASP", "GLU", "ASH", "GLH"), "negative"),
    (("SER", "THR", "ASN", "GLN", "CYS", "CYX", "TYR"), "polar"),
    (("ALA", "VAL", "LEU", "ILE", "MET", "PHE", "TRP", "PRO"), "hydrophobic"),
    (("GLY",), "glycine"),
    (("HOH", "WAT", "TIP3"), "water"),
    (("ZN", "MG", "CA", "FE", "MN", "NA", "K", "CU", "CO", "NI"), "metal"),
):
    for _name in _names:
        RESIDUE_CLASSES[_name] = _kind

CLASS_LABELS = {
    "positive": "Charged (+)",
    "negative": "Charged (\u2212)",
    "polar": "Polar",
    "hydrophobic": "Hydrophobic",
    "glycine": "Glycine",
    "water": "Water",
    "metal": "Metal",
    "other": "Other",
}

CLASS_COLOURS = {
    "dark": {
        "positive": "#1e3a6b",
        "negative": "#6b2130",
        "polar": "#19485a",
        "hydrophobic": "#4a4320",
        "glycine": "#3a3f47",
        "water": "#25424a",
        "metal": "#4a3356",
        "other": "#272b33",
    },
    "paper": {
        "positive": "#dbe6fa",
        "negative": "#fadbe1",
        "polar": "#d7eef5",
        "hydrophobic": "#f5edcf",
        "glycine": "#ebedf0",
        "water": "#dcf0f2",
        "metal": "#ece0f5",
        "other": "#f1f3f6",
    },
}


def _residue_class(label: str, display_names: Optional[dict[str, str]]) -> str:
    """Which property class a residue belongs to, or 'other' if unknown."""
    name = (display_names or {}).get(label, "")
    return RESIDUE_CLASSES.get(str(name).strip().upper(), "other")


def _residue_display(
    label: str, display_names: Optional[dict[str, str]] = None
) -> str:
    """'A:721' -> 'THR 721 A', or 'A 721' when the name is not known.

    The canonical label is chain and number only, because that is what every
    table and comparison keys on. A figure needs the name as well -- a reader
    cannot tell a gatekeeper threonine from a hinge methionine by number --
    so the caller may pass the names it looked up on the receptor.
    """
    name = (display_names or {}).get(label)
    chain, _, number = label.partition(":")
    if name:
        return f"{name.capitalize()} {number} {chain}".strip()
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
    kinds: Optional[Iterable[str]] = None,
    anchors: Optional[list[dict]] = None,
    backend_notes: Optional[list[str]] = None,
    theme: str = "dark",
    display_names: Optional[dict[str, str]] = None,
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
    # An explicit list of types is authoritative: the caller asked for those
    # and nothing else, van der Waals included. Without one the standing
    # rule applies, under which a van der Waals contact is noise unless
    # asked for, and a proximity mark never is -- it exists only because a
    # distance cutoff was requested in the first place.
    allow = {str(k) for k in kinds} if kinds else None

    def _wanted(kind: str) -> bool:
        if allow is not None:
            return kind in allow
        return kind == "proximity" or include_vdw or kind not in NOISY_INTERACTIONS

    cleaned: dict[str, list[str]] = {}
    dropped_vdw = 0
    hidden_by_filter = 0
    for label, found in by_residue.items():
        kept = sorted(k for k in found if _wanted(k))
        if not kept:
            if allow is None:
                dropped_vdw += 1
            else:
                hidden_by_filter += 1
            continue
        cleaned[label] = kept

    if not cleaned and allow is not None:
        diagram.warnings.append(
            "No residue makes an interaction of the selected types in this "
            "pose. The filter is hiding every contact, not reporting that "
            "the pose makes none."
        )
    elif not cleaned:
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
        inner, positions = _ligand_svg(mol, width, height, theme)
    except Exception as exc:
        diagram.ok = False
        diagram.error = f"2D depiction failed: {exc}"
        return diagram

    # Which ligand atom each interaction runs from, so a spoke can start
    # on the atom rather than on the molecule's outline.
    atom_for: dict[tuple[str, str], int] = {}
    for entry in anchors or []:
        try:
            atom_for[(str(entry["residue"]), str(entry["kind"]))] = int(entry["atom_index"])
        except (KeyError, TypeError, ValueError):
            continue

    diagram.svg = _compose(
        inner,
        cleaned,
        width=width,
        height=height,
        ligand_name=ligand_name,
        theme=theme,
        positions=positions,
        display_names=display_names,
        atom_for=atom_for,
    )
    diagram.caption = _caption(
        cleaned,
        ligand_name=ligand_name,
        include_vdw=include_vdw,
        dropped_vdw=dropped_vdw,
        selected_kinds=allow,
        hidden_by_filter=hidden_by_filter,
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
    positions: Optional[dict[int, tuple[float, float]]] = None,
    display_names: Optional[dict[str, str]] = None,
    atom_for: Optional[dict[tuple[str, str], int]] = None,
) -> str:
    """Place the residue ring around the molecule and join them with spokes."""
    palette = THEMES.get(theme, THEMES["dark"])
    centre_x, centre_y = width / 2.0, height / 2.0
    # The ring sits outside the molecule drawing. RDKit fills the canvas, so
    # the molecule is first scaled down about the centre to leave room.
    molecule_scale = 0.62

    # Where the molecule actually lands, from the drawn atom coordinates put
    # through the same scale transform the group below applies. The ring used
    # to sit at a fixed 40% of the canvas whatever was on it, so a pose with
    # three contacts got three chips flung into the corners of a mostly empty
    # page. Sizing the ring to the molecule and cropping to what is drawn
    # keeps the figure dense at any contact count.
    atom_pad = 26.0  # atom labels and bond ends overhang the atom centres
    drawn_atoms: list[tuple[float, float]] = []
    if positions:
        drawn_atoms = [
            (
                centre_x + (x - centre_x) * molecule_scale,
                centre_y + (y - centre_y) * molecule_scale,
            )
            for x, y in positions.values()
        ]
        xs = [point[0] for point in drawn_atoms]
        ys = [point[1] for point in drawn_atoms]
        mol_x0, mol_x1 = min(xs) - atom_pad, max(xs) + atom_pad
        mol_y0, mol_y1 = min(ys) - atom_pad, max(ys) + atom_pad
    else:
        half = molecule_scale / 2.0
        mol_x0, mol_x1 = centre_x - width * half, centre_x + width * half
        mol_y0, mol_y1 = centre_y - height * half, centre_y + height * half

    ring_cx, ring_cy = (mol_x0 + mol_x1) / 2.0, (mol_y0 + mol_y1) / 2.0
    half_w = max((mol_x1 - mol_x0) / 2.0, 60.0)
    half_h = max((mol_y1 - mol_y0) / 2.0, 50.0)

    labels = sorted(by_residue)
    count = len(labels)

    def anchor_of(label: str) -> Optional[tuple[float, float]]:
        """Where on the drawing this residue's interaction starts."""
        for kind in by_residue[label]:
            index = (atom_for or {}).get((label, kind))
            if index is not None and positions and index in positions:
                ax, ay = positions[index]
                return (
                    centre_x + (ax - centre_x) * molecule_scale,
                    centre_y + (ay - centre_y) * molecule_scale,
                )
        return None

    # Where each node goes.
    #
    # Outward from the atom its interaction runs from, along the line away
    # from the middle of the drawing. Nodes used to be spread evenly around
    # a ring in alphabetical order, which put a residue anywhere at all
    # relative to the atom it touches: once the spoke ran the whole way to
    # the ligand instead of stopping at the outline, those lines were drawn
    # straight across the structure. Going out along the anchor's own
    # radius keeps every line clear of the molecule, and it is how both
    # Maestro and Discovery Studio place a residue -- on the side of the
    # ligand it actually contacts.
    order = sorted(
        labels,
        key=lambda item: (
            math.atan2(
                (anchor_of(item) or (ring_cx, ring_cy - 1.0))[1] - ring_cy,
                (anchor_of(item) or (ring_cx, ring_cy - 1.0))[0] - ring_cx,
            )
        ),
    )

    spokes: list[str] = []
    chips: list[str] = []
    chip_rects: list[tuple[float, float, float, float]] = []
    classes_present: dict[str, str] = {}
    drawn: list[tuple[float, float, float, float]] = [
        (mol_x0, mol_y0, mol_x1, mol_y1)
    ]

    for position, label in enumerate(order):
        kinds = by_residue[label]
        primary = kinds[0]
        style = INTERACTION_STYLE.get(primary, INTERACTION_STYLE["vdwcontact"])

        text = _residue_display(label, display_names)
        chip_w = 8.0 * len(text) + 20

        root = anchor_of(label)
        if root is None:
            # No atom-level geometry: fall back to a point on the ring, so
            # the node still has somewhere sensible to go.
            spare = (2 * math.pi * position / max(count, 1)) - math.pi / 2
            root = (
                ring_cx + half_w * math.cos(spare),
                ring_cy + half_h * math.sin(spare),
            )

        base_x, base_y = root[0] - ring_cx, root[1] - ring_cy
        if abs(base_x) < 1e-6 and abs(base_y) < 1e-6:
            base_x, base_y = 0.0, -1.0
        base_angle = math.atan2(base_y, base_x)

        def clear_at(cx_: float, cy_: float) -> bool:
            """Is a node centred here off the structure and off its neighbours?"""
            left, right = cx_ - chip_w / 2.0, cx_ + chip_w / 2.0
            on_structure = any(
                abs(px - cx_) < chip_w / 2.0 + 9.0 and abs(py - cy_) < 22.0
                for px, py in drawn_atoms
            )
            on_chip = any(
                left < other[2] + 8.0
                and right > other[0] - 8.0
                and cy_ - 13.0 < other[3] + 8.0
                and cy_ + 13.0 > other[1] - 8.0
                for other in chip_rects
            )
            return not (on_structure or on_chip)

        # How far out the node has to start: past the molecule's own extent
        # along this direction, plus half of however much of itself the node
        # presents to the line.
        ca, sa = math.cos(base_angle), math.sin(base_angle)
        reach_from_centre = math.hypot(base_x, base_y)
        edge = reach_from_centre
        for px, py in drawn_atoms:
            dx, dy = px - ring_cx, py - ring_cy
            along = dx * ca + dy * sa
            perp = abs(dx * sa - dy * ca)
            if perp <= atom_pad and along > edge:
                edge = along + math.sqrt(atom_pad**2 - perp**2)

        # Try straight out first, then fan to either side: two residues
        # contacting the same atom want the same direction, and stacking
        # them along one radius puts the near node on the far node's line.
        x = y = None
        for turn in (0, 1, -1, 2, -2, 3, -3, 4, -4):
            angle = base_angle + math.radians(11.0) * turn
            ca, sa = math.cos(angle), math.sin(angle)
            clearance = abs(ca) * chip_w / 2.0 + abs(sa) * 13.0 + 30.0
            reach = edge + clearance
            for _ in range(26):
                cx_, cy_ = ring_cx + reach * ca, ring_cy + reach * sa
                if clear_at(cx_, cy_):
                    x, y = cx_, cy_
                    break
                reach += 9.0
            if x is not None:
                break
        if x is None:
            ca, sa = math.cos(base_angle), math.sin(base_angle)
            reach = edge + chip_w / 2.0 + 40.0
            x, y = ring_cx + reach * ca, ring_cy + reach * sa

        # The line starts on the ligand atom and runs unbroken to the node,
        # clear of the atom's own element label at one end and stopping on
        # the node's edge at the other.
        vx, vy = x - root[0], y - root[1]
        span = math.hypot(vx, vy) or 1.0
        sx = root[0] + vx / span * 9.0
        sy = root[1] + vy / span * 9.0
        ex, ey = _box_entry(sx, sy, x, y, chip_w / 2.0 + 2.0, 15.0)

        spokes.append(
            f'<line x1="{sx:.1f}" y1="{sy:.1f}" x2="{ex:.1f}" y2="{ey:.1f}" '
            f'stroke="{style["colour"]}" stroke-width="1.6" '
            f'stroke-dasharray="{style["dash"]}" stroke-linecap="round" />'
        )

        anchor_x = x - chip_w / 2
        rect = (anchor_x, y - 13.0, anchor_x + chip_w, y + 13.0)
        chip_rects.append(rect)
        drawn.append(rect)
        tooltip = ", ".join(
            INTERACTION_STYLE.get(k, {}).get("label", k) for k in kinds
        )
        klass = _residue_class(label, display_names)
        class_fill = CLASS_COLOURS.get(theme, CLASS_COLOURS["dark"]).get(
            klass, palette["chip_fill"]
        )
        if klass != "other":
            classes_present[klass] = class_fill

        chips.append(
            f'<g><title>'
            f'{html.escape(f"{text} ({CLASS_LABELS[klass]}): {tooltip}")}'
            f'</title>'
            f'<rect x="{anchor_x:.1f}" y="{y - 13:.1f}" width="{chip_w:.1f}" '
            f'height="26" rx="13" fill="{class_fill}" fill-opacity="0.95" '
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

    legend_labels = [
        INTERACTION_STYLE.get(kind, INTERACTION_STYLE["vdwcontact"]).get(
            "label", kind
        )
        for kind in present
    ]

    # Crop to what was drawn. The requested width and height set the drawing
    # scale; they are not a frame the content has to fill, so trailing empty
    # space is cut rather than shipped in the figure.
    margin = 16.0
    box_x0 = min(item[0] for item in drawn) - margin
    box_y0 = min(item[1] for item in drawn) - margin
    box_x1 = max(item[2] for item in drawn) + margin
    box_y1 = max(item[3] for item in drawn) + margin

    class_rows = [
        (CLASS_LABELS[name], colour)
        for name, colour in sorted(classes_present.items())
    ]

    legend_w = (
        48.0 + 8.0 * max((len(text) for text in legend_labels), default=0)
        if legend_labels
        else 0.0
    )
    if class_rows:
        legend_w = max(
            legend_w, 44.0 + 8.0 * max(len(text) for text, _ in class_rows)
        )
    title_w = 8.0 * len(ligand_name) + 12 if ligand_name else 0.0
    header_h = max(
        (len(legend_labels) + len(class_rows)) * 20.0 + 14.0,
        30.0 if ligand_name else 0.0,
    )
    box_y0 -= header_h

    # The legend and the title share the top band; widen the page if they
    # would otherwise run into each other.
    needed = legend_w + title_w + 40.0
    if box_x1 - box_x0 < needed:
        grow = (needed - (box_x1 - box_x0)) / 2.0
        box_x0 -= grow
        box_x1 += grow

    page_w = box_x1 - box_x0
    page_h = box_y1 - box_y0

    legend_items: list[str] = []
    for row, kind in enumerate(present):
        style = INTERACTION_STYLE.get(kind, INTERACTION_STYLE["vdwcontact"])
        y = box_y0 + 20.0 + row * 20.0
        legend_items.append(
            f'<line x1="{box_x0 + 12:.1f}" y1="{y:.1f}" '
            f'x2="{box_x0 + 40:.1f}" y2="{y:.1f}" '
            f'stroke="{style["colour"]}" stroke-width="2" '
            f'stroke-dasharray="{style["dash"]}" />'
            f'<text x="{box_x0 + 48:.1f}" y="{y + 4:.1f}" '
            f'font-family="ui-sans-serif, system-ui, '
            f'sans-serif" font-size="12" fill="{palette["legend_text"]}">'
            f'{html.escape(style.get("label", kind))}</text>'
        )

    for extra, (text, colour) in enumerate(class_rows):
        y = box_y0 + 20.0 + (len(legend_labels) + extra) * 20.0
        legend_items.append(
            f'<rect x="{box_x0 + 12:.1f}" y="{y - 7:.1f}" width="26" '
            f'height="13" rx="6.5" fill="{colour}" '
            f'stroke="{palette["legend_text"]}" stroke-opacity="0.35" '
            f'stroke-width="1" />'
            f'<text x="{box_x0 + 48:.1f}" y="{y + 4:.1f}" '
            f'font-family="ui-sans-serif, system-ui, '
            f'sans-serif" font-size="12" fill="{palette["legend_text"]}">'
            f'{html.escape(text)}</text>'
        )

    title = (
        f'<text x="{box_x1 - 12:.1f}" y="{box_y0 + 22:.1f}" text-anchor="end" '
        f'font-family="ui-sans-serif, system-ui, sans-serif" font-size="14" '
        f'font-weight="700" fill="{palette["title"]}">{html.escape(ligand_name)}</text>'
        if ligand_name
        else ""
    )

    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{page_w:.0f}" '
        f'height="{page_h:.0f}" '
        f'viewBox="{box_x0:.1f} {box_y0:.1f} {page_w:.1f} {page_h:.1f}">'
        f'<rect x="{box_x0:.1f}" y="{box_y0:.1f}" width="{page_w:.1f}" '
        f'height="{page_h:.1f}" fill="{palette["background"]}" />'
        f"{''.join(spokes)}"
        f'<g transform="translate({centre_x:.1f} {centre_y:.1f}) '
        f'scale({molecule_scale}) translate({-centre_x:.1f} {-centre_y:.1f})">'
        f"{inner_svg}</g>"
        f"{''.join(chips)}"
        f"<g>{''.join(legend_items)}</g>"
        f"{title}"
        f"</svg>"
    )


def _box_entry(
    x0: float, y0: float, cx: float, cy: float, half_w: float, half_h: float
) -> tuple[float, float]:
    """Where the segment from (x0, y0) to a box's centre meets the box.

    The spoke has to stop on the node's edge rather than at a fixed
    distance along a ray: a node pushed sideways to avoid a neighbour is no
    longer on the ray the spoke was aimed down, and a spoke that stopped
    short of it ended in mid-air.
    """
    dx, dy = cx - x0, cy - y0
    if abs(dx) < 1e-9 and abs(dy) < 1e-9:
        return cx, cy
    # Walk the segment from the start towards the centre. The point is
    # inside the box once BOTH faces have been crossed, so the entry is the
    # later of the two crossings, not the earlier one.
    entry = 0.0
    if abs(dx) > 1e-9:
        entry = max(entry, 1.0 - half_w / abs(dx))
    if abs(dy) > 1e-9:
        entry = max(entry, 1.0 - half_h / abs(dy))
    entry = min(entry, 1.0)
    return x0 + dx * entry, y0 + dy * entry


def _caption(
    by_residue: dict[str, list[str]],
    *,
    ligand_name: str,
    include_vdw: bool,
    dropped_vdw: int,
    backend_notes: list[str],
    warnings: list[str],
    selected_kinds: Optional[set[str]] = None,
    hidden_by_filter: int = 0,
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

    if not include_vdw and dropped_vdw and selected_kinds is None:
        parts.append(
            f"{dropped_vdw} residue(s) making only van der Waals contact are "
            "not drawn, because almost every residue lining a pocket makes "
            "one."
        )

    # A filtered figure that does not say it is filtered reads as a complete
    # one, and its empty regions read as evidence. The caption travels with
    # the SVG, so the restriction travels with it too.
    if selected_kinds is not None:
        shown = ", ".join(
            sorted(
                INTERACTION_STYLE.get(kind, {}).get("label", kind)
                for kind in selected_kinds
            )
        )
        sentence = f"Only these interaction types are drawn: {shown}."
        if hidden_by_filter:
            sentence += (
                f" {hidden_by_filter} residue(s) contacting the ligand by "
                "some other type are not shown."
            )
        parts.append(sentence)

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
