"""
Publication figures from a finished run.

Rendered with Matplotlib rather than in the browser, because a figure that
goes into a paper has to be a real vector file at a stated size -- SVG or
PDF with selectable text, or PNG at 300/600 dpi -- and a screenshot of a
web chart is none of those things.

Design rules held to throughout, so a reader can trust the encoding:

* **One axis per figure.** No second y-scale anywhere; two measures of
  different scale get two figures.
* **Colour by the job it does.** Categorical hues come from a fixed,
  colour-vision-deficiency-checked order and are never cycled; magnitude
  gets one hue ramped light to dark; nothing uses a rainbow.
* **At most three categorical series in a scatter**, which is where the
  full palette stops separating for a colour-blind reader.
* **Text wears text ink, never the series colour**, and identity is never
  carried by colour alone -- every series is also directly labelled.
* **Only measured data is drawn.** Nothing is smoothed, binned to flatter,
  or interpolated across a gap. Where a figure needs a statistic it is
  computed from the run's own table and printed with its n.

Every figure carries a caption stating what it shows and what it does not
establish, which travels with the file in the manifest.
"""

from __future__ import annotations

import csv
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from .logging_setup import get_logger

log = get_logger("figures")


class FigureError(RuntimeError):
    """A figure that cannot be drawn from this run's data."""


# ---------------------------------------------------------------------------
# Palette -- validated for colour-vision deficiency, light surface
# ---------------------------------------------------------------------------

SURFACE = "#ffffff"
TEXT_PRIMARY = "#191919"
TEXT_SECONDARY = "#666666"
GRID = "#d8d8d8"

#: Fixed categorical order. Assigned by slot, never cycled.
SERIES = [
    "#257de0",  # 1 blue
    "#f47230",  # 2 orange
    "#00b894",  # 3 aqua
    "#f2a600",  # 4 yellow
    "#ee7fac",  # 5 magenta
    "#008a17",  # 6 green
    "#6a4ce2",  # 7 violet
    "#ec4647",  # 8 red
]
#: Scatter, bubble and small-multiple forms stop separating past three.
SERIES_SCATTER_CAP = 3

#: Sequential ramp: one hue, light to dark.
SEQUENTIAL = [
    "#eef4fd",
    "#cfe1f9",
    "#a6c8f2",
    "#74a9e8",
    "#4a8cdf",
    "#257de0",
    "#1b5fac",
    "#134478",
]

STATUS_GOOD = "#008a17"
STATUS_WARN = "#f2a600"
STATUS_BAD = "#ec4647"


def _style() -> dict[str, Any]:
    """Matplotlib rcParams for a figure that will be printed."""
    return {
        "figure.facecolor": SURFACE,
        "axes.facecolor": SURFACE,
        "savefig.facecolor": SURFACE,
        "savefig.bbox": "tight",
        "savefig.pad_inches": 0.08,
        "font.family": "sans-serif",
        "font.sans-serif": [
            "Helvetica Neue", "Helvetica", "Arial",
            "DejaVu Sans", "sans-serif",
        ],
        "font.size": 8.5,
        "axes.titlesize": 9.5,
        "axes.labelsize": 8.5,
        "xtick.labelsize": 7.5,
        "ytick.labelsize": 7.5,
        "legend.fontsize": 7.5,
        "axes.edgecolor": TEXT_SECONDARY,
        "axes.labelcolor": TEXT_PRIMARY,
        "axes.titlecolor": TEXT_PRIMARY,
        "text.color": TEXT_PRIMARY,
        "xtick.color": TEXT_SECONDARY,
        "ytick.color": TEXT_SECONDARY,
        "xtick.labelcolor": TEXT_PRIMARY,
        "ytick.labelcolor": TEXT_PRIMARY,
        "axes.spines.top": False,
        "axes.spines.right": False,
        "axes.linewidth": 0.8,
        "xtick.major.width": 0.8,
        "ytick.major.width": 0.8,
        "xtick.major.size": 3,
        "ytick.major.size": 3,
        "grid.color": GRID,
        "grid.linewidth": 0.6,
        "legend.frameon": False,
        "svg.fonttype": "none",   # keep text selectable in SVG
        "pdf.fonttype": 42,       # TrueType, not Type 3: editable in Illustrator
        "ps.fonttype": 42,
    }


# ---------------------------------------------------------------------------
# Run data
# ---------------------------------------------------------------------------


@dataclass
class RunData:
    """Everything a figure might need, read once."""

    directory: Path
    rows: list[dict[str, str]] = field(default_factory=list)
    matrix: Optional[tuple[list[str], list[str], list[list[float]]]] = None
    types_matrix: Optional[tuple[list[str], list[str], list[list[str]]]] = None
    residue_frequency: list[tuple[str, int]] = field(default_factory=list)

    @property
    def ok_rows(self) -> list[dict[str, str]]:
        """Only ligands that actually docked.

        A failed ligand still has a row, with empty metrics. Including it
        would put a phantom point at zero in every scatter.
        """
        out = []
        for row in self.rows:
            if str(row.get("ok", "")).strip().lower() not in ("true", "1", "yes"):
                continue
            if _number(row.get("affinity_kcal_mol")) is None:
                continue
            out.append(row)
        return out


def _number(value: Any) -> Optional[float]:
    try:
        number = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    return None if math.isnan(number) else number


def _read_matrix(path: Path, cast: Callable[[str], Any]):
    """Read a labelled matrix CSV, skipping the caveat comment block."""
    if not path.exists():
        return None
    with path.open(newline="") as handle:
        lines = [l for l in handle if not l.startswith("#")]
    if not lines:
        return None
    reader = csv.reader(lines)
    header = next(reader, None)
    if not header:
        return None
    columns = header[1:]
    rows: list[str] = []
    values: list[list[Any]] = []
    for record in reader:
        if not record or not record[0]:
            continue
        rows.append(record[0])
        values.append([cast(v) for v in record[1:]])
    if not rows:
        return None
    return rows, columns, values


def load_run(directory: Path | str) -> RunData:
    """Read a run directory's tables."""
    directory = Path(directory).expanduser().resolve()
    if not directory.is_dir():
        raise FigureError(f"no such run directory: {directory}")

    data = RunData(directory=directory)

    results = directory / "results.csv"
    if results.exists():
        with results.open(newline="") as handle:
            data.rows = list(csv.DictReader(handle))

    data.matrix = _read_matrix(
        directory / "interaction_matrix.csv",
        lambda v: _number(v) or 0.0,
    )
    data.types_matrix = _read_matrix(
        directory / "interaction_matrix_types.csv", lambda v: v
    )

    frequency = directory / "interaction_matrix_residue_frequency.csv"
    if frequency.exists():
        with frequency.open(newline="") as handle:
            for record in csv.DictReader(handle):
                label = record.get("") or record.get("residue") or ""
                count = _number(record.get("n_ligands_engaging"))
                if label and count is not None:
                    data.residue_frequency.append((label, int(count)))

    return data


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _short(name: str, limit: int = 26) -> str:
    name = name.strip()
    return name if len(name) <= limit else name[: limit - 1] + "\u2026"


def _pearson(xs: list[float], ys: list[float]) -> Optional[float]:
    n = len(xs)
    if n < 3:
        return None
    mean_x = sum(xs) / n
    mean_y = sum(ys) / n
    dx = [x - mean_x for x in xs]
    dy = [y - mean_y for y in ys]
    denominator = math.sqrt(sum(d * d for d in dx) * sum(d * d for d in dy))
    if denominator == 0:
        return None
    return sum(a * b for a, b in zip(dx, dy)) / denominator


def _fit_line(xs: list[float], ys: list[float]) -> Optional[tuple[float, float]]:
    n = len(xs)
    if n < 3:
        return None
    mean_x = sum(xs) / n
    mean_y = sum(ys) / n
    variance = sum((x - mean_x) ** 2 for x in xs)
    if variance == 0:
        return None
    slope = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys)) / variance
    return slope, mean_y - slope * mean_x


def _annotate_r(ax, xs: list[float], ys: list[float], *, show_n: bool = False):
    """Print Pearson r in whichever corner the trend leaves empty."""
    r = _pearson(xs, ys)
    if r is None:
        return None
    fit = _fit_line(xs, ys)
    descending = (fit[0] if fit else -1.0) < 0
    text = f"r = {r:+.2f}   n = {len(xs)}" if show_n else f"r = {r:+.2f}"
    ax.annotate(
        text,
        xy=(0.97, 0.955 if descending else 0.045),
        xycoords="axes fraction",
        ha="right", va="top" if descending else "bottom",
        fontsize=7.2, color=TEXT_PRIMARY,
    )
    return r


def _own_layout(fig) -> None:
    """Mark a figure that has already arranged itself.

    Figures with a legend or suptitle outside the axes have to reserve
    their own space; a second, generic `tight_layout` would undo it.
    """
    fig._vinakit_own_layout = True  # noqa: SLF001 - our own attribute


def _grid(ax, axis: str = "y") -> None:
    ax.grid(axis=axis, zorder=0)
    ax.set_axisbelow(True)


def _caption(ax, text: str) -> None:
    """Carry the caveat with the figure.

    On a standalone figure it is printed on the canvas itself, so that the
    qualification travels with the file rather than living in a chat
    message that will not be there when someone opens the SVG a year
    later. It is placed with `supxlabel` rather than as free-floating text,
    so the layout engine reserves room instead of letting it land on top of
    rotated tick labels.

    Inside a composite the same text is collected rather than drawn: four
    panels each carrying their own paragraph is unreadable, and a figure in
    a manuscript states its caveats in the caption beneath it. The caller
    reads them off the SubFigure and assembles one caption.
    """
    import textwrap

    figure = ax.figure
    if not hasattr(figure, "get_size_inches"):
        # A SubFigure: one panel of a composite.
        figure._vinakit_caption = text  # noqa: SLF001 - our own attribute
        return

    # Roughly 16 characters per inch at this size; wrap to the figure width.
    columns = max(40, int(figure.get_size_inches()[0] * 16))
    figure.supxlabel(
        textwrap.fill(text, columns),
        x=0.005, ha="left", fontsize=6.4, color=TEXT_SECONDARY,
    )


# ---------------------------------------------------------------------------
# Figures
# ---------------------------------------------------------------------------


def _reserve(fig, rect: tuple[float, float, float, float]) -> None:
    """Lay the panel out, leaving the named margins free.

    A SubFigure has no `tight_layout`: inside a composite the parent figure
    owns the layout, and the panel asks for its margins instead. Calling
    this rather than `tight_layout` directly is what lets one builder serve
    both cases.
    """
    if hasattr(fig, "tight_layout"):
        fig.tight_layout(rect=rect)
        _own_layout(fig)
        return
    # A SubFigure inside a composite: nothing to do. The parent figure is
    # laid out with matplotlib's constrained engine, which measures tick
    # labels, titles and a subfigure suptitle across all panels at once and
    # refuses manual margins anyway. Forcing margins here is what let one
    # panel's long y labels run out of its cell and across its neighbour.


#: How each interaction type is named in a figure. The analysis backends
#: emit terse keys ("vdwcontact", "hbond_acceptor"); a figure legend in a
#: paper spells them the way the field does.
INTERACTION_LABELS = {
    "hbond": "Hydrogen bond",
    "hbond_donor": "H-bond (ligand donor)",
    "hbond_acceptor": "H-bond (ligand acceptor)",
    "hydrophobic": "Hydrophobic",
    "pistacking": "\u03c0-stacking",
    "pication": "\u03c0-cation",
    "cationic": "Ionic (ligand cation)",
    "anionic": "Ionic (ligand anion)",
    "saltbridge": "Salt bridge",
    "salt_bridge": "Salt bridge",
    "halogenbond": "Halogen bond",
    "waterbridge": "Water bridge",
    "metal": "Metal coordination",
    "vdwcontact": "van der Waals",
    "vdw": "van der Waals",
}


def _interaction_label(kind: str) -> str:
    key = str(kind).strip().lower().replace(" ", "_")
    return INTERACTION_LABELS.get(key, str(kind).replace("_", " "))


def _canvas(plt, host, figsize, nrows: int = 1, ncols: int = 1, **kwargs):
    """A figure and its axes, standalone or as one panel of a composite.

    Builders are written once and used twice: alone, where they own a
    figure sized for a single plot, and inside a multi-panel figure, where
    the panel's geometry is set by the composite and the builder must draw
    into what it is handed. ``host`` is a SubFigure in the second case.
    """
    if host is None:
        return plt.subplots(nrows, ncols, figsize=figsize, **kwargs)
    return host, host.subplots(nrows, ncols, **kwargs)


def _fig_affinity_distribution(data: RunData, plt, host=None):
    rows = data.ok_rows
    if len(rows) < 2:
        raise FigureError("needs at least two docked ligands")
    scores = [_number(r["affinity_kcal_mol"]) for r in rows]
    scores = [s for s in scores if s is not None]

    fig, ax = _canvas(plt, host, (4.2, 2.8))
    bins = max(6, min(24, int(math.sqrt(len(scores)) * 2)))
    ax.hist(scores, bins=bins, color=SERIES[0], edgecolor=SURFACE, linewidth=0.6)
    best = min(scores)
    ax.axvline(best, color=TEXT_PRIMARY, linewidth=1.0, linestyle=(0, (3, 2)))
    ax.annotate(
        f"best {best:.2f}",
        xy=(best, ax.get_ylim()[1]),
        xytext=(3, -3), textcoords="offset points",
        fontsize=7, color=TEXT_PRIMARY, va="top",
    )
    ax.set_xlabel("Vina affinity (kcal mol$^{-1}$)")
    ax.set_ylabel("Compounds")
    ax.set_title(f"Score distribution (n = {len(scores)})", loc="left")
    _grid(ax)
    _caption(
        ax,
        "Docking scores, not affinities. The spread shows how the scoring "
        "function ranked this library; it carries no information about "
        "which compounds bind.",
    )
    return fig, "Distribution of Vina scores across the screened library."


def _fig_affinity_vs_size(data: RunData, plt, host=None):
    rows = data.ok_rows
    pairs = [
        (_number(r.get("heavy_atoms")), _number(r.get("affinity_kcal_mol")))
        for r in rows
    ]
    pairs = [(x, y) for x, y in pairs if x is not None and y is not None]
    if len(pairs) < 3:
        raise FigureError("needs at least three ligands with heavy-atom counts")
    xs = [p[0] for p in pairs]
    ys = [p[1] for p in pairs]

    fig, ax = _canvas(plt, host, (4.2, 3.0))
    ax.scatter(
        xs, ys, s=26, color=SERIES[0], alpha=0.85,
        edgecolor=SURFACE, linewidth=0.8, zorder=3,
    )
    fit = _fit_line(xs, ys)
    if fit:
        slope, intercept = fit
        span = [min(xs), max(xs)]
        ax.plot(
            span, [slope * x + intercept for x in span],
            color=TEXT_PRIMARY, linewidth=1.1, zorder=2,
            linestyle=(0, (4, 2)),
        )
    _annotate_r(ax, xs, ys, show_n=True)
    ax.set_xlabel("Heavy atoms")
    ax.set_ylabel("Vina affinity (kcal mol$^{-1}$)")
    ax.set_title("Score against molecular size", loc="left")
    _grid(ax, axis="both")
    _caption(
        ax,
        "A strong negative r means the score is partly counting atoms. This "
        "is the size bias behind a ranking that enriches large decoys; "
        "ligand efficiency is the size-corrected view.",
    )
    return fig, "Vina score plotted against heavy-atom count, with least-squares fit."


def _fig_ligand_efficiency(data: RunData, plt, host=None):
    rows = data.ok_rows
    points = []
    for row in rows:
        affinity = _number(row.get("affinity_kcal_mol"))
        efficiency = _number(row.get("sLE_kcal_per_heavy_atom"))
        if affinity is None or efficiency is None:
            continue
        points.append((affinity, efficiency, row.get("ligand") or ""))
    if len(points) < 3:
        raise FigureError("needs at least three ligands with efficiency values")

    fig, ax = _canvas(plt, host, (4.2, 3.0))
    ax.scatter(
        [p[0] for p in points], [p[1] for p in points],
        s=26, color=SERIES[0], alpha=0.85,
        edgecolor=SURFACE, linewidth=0.8, zorder=3,
    )
    # Label only the efficiency leaders, not every point.
    for affinity, efficiency, name in sorted(
        points, key=lambda p: -p[1]
    )[:3]:
        ax.annotate(
            _short(name, 18),
            xy=(affinity, efficiency), xytext=(5, 3),
            textcoords="offset points", fontsize=6.8, color=TEXT_PRIMARY,
        )
    ax.set_xlabel("Vina affinity (kcal mol$^{-1}$)")
    ax.set_ylabel("Ligand efficiency (kcal mol$^{-1}$ per heavy atom)")
    ax.set_title("Efficiency against raw score", loc="left")
    _grid(ax, axis="both")
    _caption(
        ax,
        "Efficiency is \u2212\u0394G/heavy atoms, so higher is better. "
        "Compounds that rank well on score but poorly here owe their score "
        "to size.",
    )
    return fig, "Ligand efficiency against raw docking score."


def _fig_interaction_heatmap(data: RunData, plt, host=None):
    if not data.matrix:
        raise FigureError("this run has no interaction matrix")
    ligands, residues, values = data.matrix
    if not ligands or not residues:
        raise FigureError("the interaction matrix is empty")

    import numpy as np
    from matplotlib.colors import LinearSegmentedColormap

    array = np.array(values, dtype=float)
    cmap = LinearSegmentedColormap.from_list("vinakit_seq", SEQUENTIAL)

    width = max(3.4, 0.30 * len(residues) + 2.2)
    height = max(2.0, 0.34 * len(ligands) + 1.5)
    fig, ax = _canvas(plt, host, (width, height))
    image = ax.imshow(array, cmap=cmap, aspect="auto", vmin=0)

    ax.set_xticks(range(len(residues)))
    ax.set_xticklabels(residues, rotation=90)
    ax.set_yticks(range(len(ligands)))
    ax.set_yticklabels([_short(l, 22) for l in ligands])
    ax.set_title("Interaction frequency by residue", loc="left")

    # A 2px surface gap between cells, per the mark spec.
    ax.set_xticks([x - 0.5 for x in range(1, len(residues))], minor=True)
    ax.set_yticks([y - 0.5 for y in range(1, len(ligands))], minor=True)
    ax.grid(which="minor", color=SURFACE, linewidth=1.5)
    ax.tick_params(which="minor", length=0)
    for spine in ax.spines.values():
        spine.set_visible(False)

    bar = fig.colorbar(image, ax=ax, fraction=0.025, pad=0.015)
    bar.set_label("Distinct interaction types", fontsize=7.5)
    bar.outline.set_visible(False)
    bar.ax.tick_params(labelsize=7, length=2)
    # The counts are small integers; decimal ticks would imply otherwise.
    from matplotlib.ticker import MaxNLocator
    bar.locator = MaxNLocator(integer=True)
    bar.update_ticks()

    # The values are small integers: print them, so the figure survives
    # greyscale and does not rely on the ramp alone.
    if array.size <= 400:
        ceiling = array.max() or 1
        for row in range(array.shape[0]):
            for column in range(array.shape[1]):
                count = array[row, column]
                if count <= 0:
                    continue
                ax.text(
                    column, row, f"{int(count)}",
                    ha="center", va="center", fontsize=6.2,
                    color=SURFACE if count > ceiling * 0.55 else TEXT_PRIMARY,
                )
    _caption(
        ax,
        "Counted over docked poses, so this is what the scoring function "
        "favoured, not what is known to be contacted.",
    )
    return fig, "Per-residue interaction counts for each ligand."


def _fig_interaction_types(data: RunData, plt, host=None):
    if not data.types_matrix:
        raise FigureError("this run has no interaction-type matrix")
    ligands, _residues, values = data.types_matrix

    counts: list[dict[str, int]] = []
    kinds: list[str] = []
    for row in values:
        tally: dict[str, int] = {}
        for cell in row:
            for kind in str(cell).split(","):
                kind = kind.strip()
                if not kind:
                    continue
                tally[kind] = tally.get(kind, 0) + 1
                if kind not in kinds:
                    kinds.append(kind)
        counts.append(tally)
    if not kinds:
        raise FigureError("no interactions were recorded")

    # Fixed order, commonest first, and never more hues than the palette.
    kinds.sort(key=lambda k: -sum(c.get(k, 0) for c in counts))
    if len(kinds) > len(SERIES):
        kept = kinds[: len(SERIES) - 1]
        for tally in counts:
            other = sum(v for k, v in tally.items() if k not in kept)
            for key in [k for k in tally if k not in kept]:
                del tally[key]
            if other:
                tally["other"] = other
        kinds = kept + ["other"]

    height = max(2.1, 0.32 * len(ligands) + 1.3)
    fig, ax = _canvas(plt, host, (5.0, height))
    positions = list(range(len(ligands)))
    left = [0.0] * len(ligands)
    for slot, kind in enumerate(kinds):
        widths = [counts[i].get(kind, 0) for i in positions]
        ax.barh(
            positions, widths, left=left,
            color=SERIES[slot], height=0.6, label=_interaction_label(kind),
            zorder=2, edgecolor=SURFACE, linewidth=1.2,
        )
        left = [l + w for l, w in zip(left, widths)]
    ax.set_yticks(positions)
    ax.set_yticklabels([_short(l, 22) for l in ligands])
    ax.invert_yaxis()
    ax.set_xlabel("Residue contacts")
    ax.legend(
        loc="lower center", bbox_to_anchor=(0.5, 1.01),
        ncol=min(4, len(kinds)), handlelength=0.9, columnspacing=1.2,
    )
    _grid(ax, axis="x")
    # Standalone, the title sits above the legend with the space for both
    # reserved here, because an axes-anchored legend is invisible to
    # tight_layout. In a panel there is no room for that stack and the
    # panel letter already occupies the top-left corner, so the title goes
    # on the axes where the constrained layout engine can see it and keep
    # it clear of the legend.
    if hasattr(fig, "suptitle") and hasattr(fig, "tight_layout"):
        fig.suptitle(
            "Interaction composition",
            x=0.005, ha="left", y=0.995, fontsize=9.5, color=TEXT_PRIMARY,
        )
    else:
        ax.set_title("Interaction composition", loc="left", pad=22)
    _caption(
        ax,
        "Van der Waals contacts dominate by count in almost every run; the "
        "directional terms (hydrogen bonds, \u03c0-stacking) are the "
        "discriminating ones.",
    )
    _reserve(fig, (0, 0, 1, 0.88))
    _own_layout(fig)
    return fig, "Interaction types contributing to each ligand's contacts."


def _fig_pose_spread(data: RunData, plt, host=None):
    rows = data.ok_rows
    if not rows:
        raise FigureError("no docked ligands")
    rows = sorted(rows, key=lambda r: _number(r["affinity_kcal_mol"]) or 0.0)
    rows = rows[:14]

    series: list[tuple[str, list[float]]] = []
    for row in rows:
        modes = []
        for index in range(1, 41):
            value = _number(row.get(f"mode_{index}"))
            if value is None:
                break
            modes.append(value)
        if modes:
            series.append((row.get("ligand") or "?", modes))
    if not series:
        raise FigureError("this run recorded no per-mode scores")

    height = max(2.2, 0.30 * len(series) + 1.0)
    fig, ax = _canvas(plt, host, (4.6, height))
    for position, (name, modes) in enumerate(series):
        ax.plot(
            [min(modes), max(modes)], [position, position],
            color=GRID, linewidth=3.0, solid_capstyle="round", zorder=2,
        )
        ax.scatter(
            modes, [position] * len(modes),
            s=18, color=SERIES[0], alpha=0.75,
            edgecolor=SURFACE, linewidth=0.7, zorder=3,
        )
        ax.scatter(
            [modes[0]], [position], s=30, color=SERIES[1],
            edgecolor=SURFACE, linewidth=0.8, zorder=4,
        )
    ax.set_yticks(range(len(series)))
    ax.set_yticklabels([_short(n, 22) for n, _ in series])
    ax.invert_yaxis()
    ax.set_xlabel("Vina affinity (kcal mol$^{-1}$)")
    ax.set_title("Score spread across binding modes", loc="left")
    # The key to the orange marker goes inside the axes, bottom right. It
    # used to sit above the axes at the right edge, where in a narrow
    # composite panel it landed on top of the title.
    ax.annotate(
        "orange = best mode", xy=(0.99, 0.02), xycoords="axes fraction",
        ha="right", va="bottom", fontsize=7, color=TEXT_SECONDARY,
    )
    _grid(ax, axis="x")
    _caption(
        ax,
        "A tight cluster means the search agreed with itself; a wide spread "
        "means the top pose is one of several the function could not "
        "separate.",
    )
    return fig, "Per-mode scores for the best-ranked compounds."


def _fig_property_space(data: RunData, plt, host=None):
    rows = data.ok_rows
    if len(rows) < 3:
        raise FigureError("needs at least three docked ligands")

    panels = [
        ("mw", "Molecular weight (Da)"),
        ("clogp", "cLogP"),
        ("tpsa", "TPSA (\u00c5$^2$)"),
        ("qed", "QED"),
    ]
    available = [
        (key, label) for key, label in panels
        if any(_number(r.get(key)) is not None for r in rows)
    ]
    if not available:
        raise FigureError("this run recorded no physicochemical properties")

    columns = min(2, len(available))
    figure_rows = math.ceil(len(available) / columns)
    fig, axes = _canvas(
        plt,
        host,
        (2.45 * columns + 0.6, 2.1 * figure_rows + 0.4),
        nrows=figure_rows,
        ncols=columns,
        squeeze=False,
    )

    for index, (key, label) in enumerate(available):
        ax = axes[index // columns][index % columns]
        points = [
            (_number(r.get(key)), _number(r.get("affinity_kcal_mol")))
            for r in rows
        ]
        points = [(x, y) for x, y in points if x is not None and y is not None]
        ax.scatter(
            [p[0] for p in points], [p[1] for p in points],
            s=20, color=SERIES[0], alpha=0.85,
            edgecolor=SURFACE, linewidth=0.7, zorder=3,
        )
        _annotate_r(ax, [p[0] for p in points], [p[1] for p in points])
        ax.set_xlabel(label)
        ax.set_ylabel("Affinity (kcal mol$^{-1}$)")
        _grid(ax, axis="both")

    for index in range(len(available), figure_rows * columns):
        axes[index // columns][index % columns].set_visible(False)

    fig.suptitle(
        "Score against physicochemical properties",
        x=0.01, ha="left", fontsize=9.5, color=TEXT_PRIMARY,
    )
    # Reserve the bottom strip too: the caption sits below the lower row's
    # own x-labels, not on them.
    _reserve(fig, (0, 0.07, 1, 0.96))
    _own_layout(fig)
    _caption(
        fig.axes[0],
        "Each panel shares one y-axis (score) so the panels are comparable. "
        "A correlation here is a property the ranking is partly measuring.",
    )
    return fig, "Docking score against molecular properties."


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class FigureSpec:
    key: str
    title: str
    description: str
    builder: Callable
    needs: str
    #: Does this figure need the width of a full column?
    #:
    #: Figures whose y axis carries ligand names, and the residue heatmap,
    #: lose their labels when squeezed into a third of a page. Marking them
    #: lets a composite choose a grid they survive rather than packing
    #: panels until something becomes unreadable.
    wide: bool = False


CATALOGUE: list[FigureSpec] = [
    FigureSpec(
        "affinity_distribution",
        "Score distribution",
        "Histogram of Vina scores across the library, with the best marked.",
        _fig_affinity_distribution,
        "results.csv",
    ),
    FigureSpec(
        "affinity_vs_size",
        "Score against size",
        "Score versus heavy-atom count with a fit and Pearson r \u2014 the "
        "size-bias check.",
        _fig_affinity_vs_size,
        "results.csv",
    ),
    FigureSpec(
        "ligand_efficiency",
        "Ligand efficiency",
        "Size-corrected efficiency against raw score, efficiency leaders "
        "labelled.",
        _fig_ligand_efficiency,
        "results.csv",
    ),
    FigureSpec(
        "pose_spread",
        "Binding-mode spread",
        "Every mode's score per compound, showing whether the search agreed "
        "with itself.",
        _fig_pose_spread,
        "results.csv",
        wide=True,
    ),
    FigureSpec(
        "property_space",
        "Property panels",
        "Score against molecular weight, cLogP, TPSA and QED on a shared "
        "y-axis.",
        _fig_property_space,
        "results.csv",
        wide=True,
    ),
    FigureSpec(
        "interaction_heatmap",
        "Interaction heatmap",
        "Residues by ligands, shaded by how many interaction types were "
        "detected.",
        _fig_interaction_heatmap,
        "interaction_matrix.csv",
        wide=True,
    ),
    FigureSpec(
        "interaction_types",
        "Interaction composition",
        "Stacked contacts per ligand, split by interaction type.",
        _fig_interaction_types,
        "interaction_matrix_types.csv",
        wide=True,
    ),
]

BY_KEY = {spec.key: spec for spec in CATALOGUE}

#: Formats offered. Vector first: that is what a journal asks for.
FORMATS = ("svg", "pdf", "png", "tiff", "eps")
VECTOR_FORMATS = ("svg", "pdf", "eps")


def catalogue(data: Optional[RunData] = None) -> list[dict[str, Any]]:
    """The figure list, marking which ones this run can actually produce."""
    entries = []
    for spec in CATALOGUE:
        available = True
        if data is not None:
            available = (data.directory / spec.needs).exists()
            if available and spec.needs == "results.csv":
                available = len(data.ok_rows) > 0
        entries.append(
            {
                "key": spec.key,
                "title": spec.title,
                "description": spec.description,
                "needs": spec.needs,
                "available": available,
            }
        )
    return entries


def render(
    run_dir: Path | str,
    keys: list[str],
    *,
    out_dir: Optional[Path | str] = None,
    fmt: str = "svg",
    dpi: int = 300,
    transparent: bool = False,
) -> list[dict[str, Any]]:
    """Render the named figures, returning one entry per attempt.

    A figure that cannot be drawn from this run reports why rather than
    failing the whole request.
    """
    fmt = fmt.lower().strip()
    if fmt not in FORMATS:
        raise FigureError(
            f"unknown format {fmt!r}; choose from {', '.join(FORMATS)}"
        )
    if dpi < 72 or dpi > 1200:
        raise FigureError("dpi must be between 72 and 1200")

    unknown = [k for k in keys if k not in BY_KEY]
    if unknown:
        raise FigureError(f"unknown figure(s): {', '.join(unknown)}")

    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    data = load_run(run_dir)
    out_dir = (
        Path(out_dir).expanduser()
        if out_dir
        else data.directory / "figures"
    )
    out_dir.mkdir(parents=True, exist_ok=True)

    results: list[dict[str, Any]] = []
    with plt.rc_context(_style()):
        for key in keys:
            spec = BY_KEY[key]
            try:
                figure, caption = spec.builder(data, plt)
            except FigureError as exc:
                # Not a failure: this panel needs data the run does not
                # have, which is a fact about the library rather than
                # something that went wrong. A two-ligand screen cannot
                # have a property-space plot and does not want to be told
                # it failed to draw one.
                results.append(
                    {"key": key, "title": spec.title, "ok": False,
                     "skipped": True, "error": str(exc)}
                )
                continue
            except Exception as exc:  # a malformed table, most likely
                log.exception("figure %s failed", key)
                results.append(
                    {"key": key, "title": spec.title, "ok": False,
                     "skipped": False, "error": f"{type(exc).__name__}: {exc}"}
                )
                continue

            target = out_dir / f"{key}.{fmt}"
            try:
                # Let the layout engine reserve room for the caption and
                # any rotated tick labels before anything is written.
                if not getattr(figure, "_vinakit_own_layout", False):
                    try:
                        figure.tight_layout()
                    except Exception:  # pragma: no cover - layout edge case
                        pass
                figure.savefig(
                    target, format=fmt, dpi=dpi, transparent=transparent,
                )
            finally:
                plt.close(figure)

            results.append(
                {
                    "key": key,
                    "title": spec.title,
                    "ok": True,
                    "path": str(target),
                    "caption": caption,
                    "format": fmt,
                    "dpi": dpi if fmt not in VECTOR_FORMATS else None,
                    "vector": fmt in VECTOR_FORMATS,
                    "bytes": target.stat().st_size,
                }
            )

    drawn = sum(1 for r in results if r["ok"])
    log.info("rendered %d/%d figures into %s", drawn, len(results), out_dir)
    return results


# ---------------------------------------------------------------------------
# Multi-panel figures
# ---------------------------------------------------------------------------

#: Printed widths, in millimetres. These are the column measures most
#: journals specify; drawing at the width a figure will be printed is what
#: keeps type sizes and line weights honest, because nothing is rescaled
#: afterwards.
COLUMN_WIDTHS_MM = {
    "single": 89.0,
    "intermediate": 120.0,
    "double": 183.0,
}

#: The tallest a figure may be and still fit on a page with its caption.
MAX_HEIGHT_MM = 247.0

#: Panel letters, as most style guides want them: bold, lower case.
PANEL_LETTERS = "abcdefghijklmnop"

MM_PER_INCH = 25.4


#: More panels than this in one figure and each becomes too small to read
#: at the printed size, whatever the grid.
COMFORTABLE_PANELS = 6


def _panel_grid(count: int, wide: int = 0) -> tuple[int, int]:
    """Rows and columns for a panel count.

    Three columns across a 183 mm figure gives each panel about 60 mm,
    which is fine for a histogram and far too narrow for a plot whose y
    axis spells out ligand names. If any chosen panel is one of those, the
    grid stays at two columns and grows downwards instead.
    """
    if count <= 1:
        return 1, 1
    columns = 2 if wide else 3
    if count == 2:
        return 1, 2
    columns = min(columns, count)
    rows = math.ceil(count / columns)
    return rows, columns


def render_composite(
    run_dir: Path | str,
    keys: list[str],
    *,
    out_dir: Optional[Path | str] = None,
    fmt: str = "pdf",
    dpi: int = 300,
    width: str = "double",
    transparent: bool = False,
    name: str = "figure",
    images: Optional[list[dict[str, Any]]] = None,
) -> dict[str, Any]:
    """Assemble several panels into one lettered figure at a printed width.

    A paper does not carry nine separate plots; it carries one figure with
    panels a, b, c that a caption can refer to. Each panel is drawn by the
    same builder that draws it alone, into a SubFigure whose geometry the
    composite owns, so a panel is never a screenshot of another figure.

    ``images`` carries panels the browser rendered -- the 3D pocket view,
    which no server-side plotting library can produce -- as PNG bytes to be
    placed alongside the plotted ones.
    """
    fmt = fmt.lower().strip()
    if fmt not in FORMATS:
        raise FigureError(f"unknown format {fmt!r}; choose from {', '.join(FORMATS)}")
    if width not in COLUMN_WIDTHS_MM:
        raise FigureError(
            f"unknown width {width!r}; choose from {', '.join(COLUMN_WIDTHS_MM)}"
        )
    unknown = [k for k in keys if k not in BY_KEY]
    if unknown:
        raise FigureError(f"unknown figure(s): {', '.join(unknown)}")

    images = list(images or [])
    panels: list[tuple[str, Any]] = [("figure", k) for k in keys]
    panels += [("image", img) for img in images]
    if not panels:
        raise FigureError("choose at least one panel")
    if len(panels) > len(PANEL_LETTERS):
        raise FigureError(f"at most {len(PANEL_LETTERS)} panels")

    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    data = load_run(run_dir)
    out_dir = Path(out_dir).expanduser() if out_dir else data.directory / "figures"
    out_dir.mkdir(parents=True, exist_ok=True)

    wide_count = sum(1 for kind, p in panels if kind == "figure" and BY_KEY[p].wide)
    rows, columns = _panel_grid(len(panels), wide_count)
    width_in = COLUMN_WIDTHS_MM[width] / MM_PER_INCH
    # Panels are drawn a little taller than wide, which suits a plot with an
    # x label and a title. The figure is then capped at the page height
    # rather than being allowed to run past it.
    height_in = min(width_in / columns * 0.82 * rows, MAX_HEIGHT_MM / MM_PER_INCH)

    notes: list[str] = []
    if len(panels) > COMFORTABLE_PANELS:
        notes.append(
            f"{len(panels)} panels in one figure: at {COLUMN_WIDTHS_MM[width]:.0f} mm "
            f"each panel is about {COLUMN_WIDTHS_MM[width] / columns:.0f} mm across. "
            f"Past {COMFORTABLE_PANELS} panels, consider splitting this into two figures."
        )
    captions: list[str] = []

    with plt.rc_context(_style()):
        # Constrained layout, not tight: it is the one that understands
        # subfigures, and it keeps each panel's tick labels inside that
        # panel's own cell instead of letting them overrun its neighbour.
        fig = plt.figure(figsize=(width_in, height_in), layout="constrained")
        subfigures = fig.subfigures(rows, columns, squeeze=False)

        index = 0
        for row in range(rows):
            for column in range(columns):
                subfig = subfigures[row][column]
                if index >= len(panels):
                    subfig.set_visible(False)
                    continue
                kind, payload = panels[index]
                letter = PANEL_LETTERS[index]
                try:
                    if kind == "figure":
                        spec = BY_KEY[payload]
                        _, caption = spec.builder(data, plt, host=subfig)
                        caveat = getattr(subfig, "_vinakit_caption", "")
                        captions.append(
                            f"({letter}) {caption}" + (f" {caveat}" if caveat else "")
                        )
                    else:
                        _place_image(subfig, payload)
                        captions.append(
                            f"({letter}) {payload.get('caption') or payload.get('title') or 'Rendered view.'}"
                        )
                except FigureError as exc:
                    notes.append(f"panel {letter} skipped: {exc}")
                    subfig.set_visible(False)
                    index += 1
                    continue
                except Exception as exc:
                    log.exception("composite panel %s failed", payload)
                    notes.append(f"panel {letter} skipped: {type(exc).__name__}: {exc}")
                    subfig.set_visible(False)
                    index += 1
                    continue

                # The letter is placed on the SubFigure, not on the axes, so
                # that it sits at the panel's corner regardless of how much
                # room the tick labels took.
                subfig.text(
                    0.005,
                    0.985,
                    letter,
                    fontsize=9,
                    fontweight="bold",
                    va="top",
                    ha="left",
                    color=TEXT_PRIMARY,
                )
                index += 1

        target = out_dir / f"{name}.{fmt}"
        fig.savefig(
            target,
            dpi=dpi,
            format=fmt,
            transparent=transparent,
            facecolor="none" if transparent else SURFACE,
        )
        plt.close(fig)

    return {
        "ok": True,
        "path": str(target),
        "format": fmt,
        "bytes": target.stat().st_size,
        "width_mm": COLUMN_WIDTHS_MM[width],
        "height_mm": round(height_in * MM_PER_INCH, 1),
        "dpi": dpi,
        "vector": fmt in VECTOR_FORMATS,
        "panels": [
            {"letter": PANEL_LETTERS[i], "key": p[1] if p[0] == "figure" else (p[1].get("title") or "view")}
            for i, p in enumerate(panels)
        ],
        "caption": "  ".join(captions),
        "notes": notes,
    }


def _place_image(subfig, payload: dict[str, Any]) -> None:
    """Draw a browser-rendered PNG as one panel.

    The 3D pocket view is produced by the viewer in the window, because
    nothing on the Python side renders a protein. It arrives as base64 PNG
    and is placed with its aspect ratio kept and its axes removed, so it
    reads as a panel rather than as a plot of an image.
    """
    import base64
    import io

    raw = payload.get("data") or ""
    if "," in raw[:64]:  # a data: URL rather than bare base64
        raw = raw.split(",", 1)[1]
    try:
        buffer = io.BytesIO(base64.b64decode(raw, validate=True))
    except Exception as error:
        raise FigureError(f"the rendered view was not valid base64: {error}") from error

    import matplotlib.image as mpimg

    try:
        array = mpimg.imread(buffer, format="png")
    except Exception as error:
        raise FigureError(f"the rendered view was not a readable PNG: {error}") from error

    ax = subfig.subplots()
    ax.imshow(array, interpolation="antialiased")
    ax.set_axis_off()
    title = payload.get("title")
    if title:
        # Centred, not left-aligned: an image panel has no y-axis labels,
        # so its axes start at the panel's left edge and a left-aligned
        # title lands under the panel letter.
        ax.set_title(title, loc="center", fontsize=8)
