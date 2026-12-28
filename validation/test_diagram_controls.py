"""The compound and pose pickers on the 2D interaction panel.

The panel used to take both of its subjects from somewhere else. The
compound came from whichever row was selected in the ranked table, and
the pose from whichever mode happened to sit first in the 3D view's tick
list, on a different tab. Neither was stated on the panel, so ticking a
box in the modes list silently redrew the figure, and in compare mode the
3D view and this panel would show two different compounds side by side,
each labelled only in its own corner.

Both are now picked on the panel itself. That turns one quiet assumption
into a contract the server has to keep: the pose picker offers a mode
only when a figure can be drawn for it.

Interaction analysis runs on a run's ranked poses, not on all nine of
every compound's. A picker built from the mode list alone would therefore
offer eight dead options and one live one, indistinguishable until
picked -- which is how the panel came to read "No diagram for this pose"
with nothing to say what had caused it. So `/poses` marks each mode, and
what it marks has to agree with what the diagram endpoint can find.

The agreement is the thing worth protecting. The two sides answer the
same question by different routes: `_interaction_poses` reads the folder
once and parses the names, `_find_pose_sdf` probes for one name and falls
back to folding the whole folder. A mode marked drawable that the
endpoint cannot find is an option that fails when picked; a mode marked
otherwise when the figure exists is a pose hidden from the user.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vinakit.app.server import (  # noqa: E402
    _find_pose_sdf,
    _fold_name,
    _interaction_poses,
    _mark_drawable_modes,
)


def _run_with(tmp_path: Path, names: list[str]) -> Path:
    """A run directory whose interactions folder holds these SDFs."""
    folder = tmp_path / "interactions"
    folder.mkdir(parents=True, exist_ok=True)
    for name in names:
        (folder / name).write_text("$$$$\n")
    return tmp_path


# ---------------------------------------------------------------------------
# Folding the two spellings of a ligand
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "display, filename",
    [
        ("gefitinib [protomer 2/2]", "gefitinib_protomer2of2"),
        ("Genistein [protomer 1/4]", "Genistein_protomer1of4"),
        ("erlotinib", "erlotinib"),
        ("N-acetyl cysteine", "N_acetyl_cysteine"),
    ],
)
def test_the_two_spellings_of_a_ligand_fold_together(display, filename):
    """The table's name and the pose file's name have to meet somewhere.

    The pipeline writes "gefitinib [protomer 2/2]" into the results table
    and "gefitinib_protomer2of2" into every file name. The picker shows
    the first and the API is given the second, so a fold that missed would
    strand every protomer -- which is exactly how the diagram used to 404
    for them.
    """
    assert _fold_name(display) == _fold_name(filename)


def test_different_protomers_do_not_fold_together():
    """Folding must not go so far that it merges two real compounds."""
    assert _fold_name("gefitinib [protomer 1/2]") != _fold_name(
        "gefitinib [protomer 2/2]"
    )


# ---------------------------------------------------------------------------
# The index behind the pose picker
# ---------------------------------------------------------------------------


def test_the_index_agrees_with_what_the_diagram_endpoint_can_find(tmp_path):
    """The contract: the picker offers exactly the poses that can be drawn.

    Both naming shapes the pipeline has used are present, along with a
    protomer, so the folded lookup is exercised rather than just the
    literal one.
    """
    directory = _run_with(
        tmp_path,
        [
            "erlotinib_out_pose1.sdf",
            "erlotinib_out_pose3.sdf",
            "gefitinib_protomer2of2_out_pose1.sdf",
            "aspirin_pose1.sdf",
        ],
    )
    index = _interaction_poses(directory)

    ligands = [
        "erlotinib",
        "gefitinib_protomer2of2",
        "gefitinib [protomer 2/2]",
        "aspirin",
        "caffeine",
    ]
    for ligand in ligands:
        for pose in range(1, 10):
            found = _find_pose_sdf(directory, ligand, pose) is not None
            marked = (_fold_name(ligand), pose) in index
            assert marked == found, (
                f"{ligand} pose {pose}: picker says {marked}, "
                f"diagram says {found}"
            )


def test_a_ligand_whose_name_ends_in_out_is_not_lost(tmp_path):
    """"_out" belongs to the pose-file convention, not to the ligand.

    "washout_out_pose1.sdf" splits two ways, and only one of them is the
    compound. Both are recorded so the real one is never the casualty.
    """
    directory = _run_with(tmp_path, ["washout_out_pose1.sdf"])
    index = _interaction_poses(directory)
    assert (_fold_name("washout"), 1) in index
    assert _find_pose_sdf(directory, "washout", 1) is not None


def test_a_run_with_no_interactions_folder_marks_nothing_and_does_not_raise(
    tmp_path,
):
    """A run whose analysis never ran is a normal state, not a failure.

    Every mode is simply unmarked; the panel then says so per pose instead
    of the page falling over.
    """
    assert _interaction_poses(tmp_path) == set()


def test_files_that_are_not_pose_sdfs_are_ignored(tmp_path):
    """Only names that end in a pose number count.

    The index carries both readings of each name it does accept -- see
    `test_a_ligand_whose_name_ends_in_out_is_not_lost` -- so this asserts
    which ligands are present rather than the exact pairs.
    """
    directory = _run_with(
        tmp_path, ["summary.sdf", "erlotinib_out_pose1.sdf", "notes_pose.sdf"]
    )
    index = _interaction_poses(directory)

    assert (_fold_name("erlotinib"), 1) in index
    assert all(pose == 1 for _, pose in index)
    assert not any(key.startswith("summary") for key, _ in index)
    assert not any(key.startswith("notes") for key, _ in index)


# ---------------------------------------------------------------------------
# What /poses hands the picker
# ---------------------------------------------------------------------------


def test_each_mode_is_marked_so_the_picker_can_disable_the_dead_ones(tmp_path):
    """Nine modes, one figure: the other eight have to be marked as such.

    This is the whole reason the field exists. Without it the picker
    offers nine poses, eight of which answer 404 when chosen.
    """
    directory = _run_with(tmp_path, ["gefitinib_protomer2of2_out_pose1.sdf"])
    payload = {
        "ligands": [
            {
                "ligand": "gefitinib_protomer2of2",
                "modes": [{"mode": n, "affinity": -8.0} for n in range(1, 10)],
            },
            {
                "ligand": "caffeine",
                "modes": [{"mode": n, "affinity": -4.0} for n in range(1, 10)],
            },
        ]
    }
    _mark_drawable_modes(payload, directory)

    gefitinib, caffeine = payload["ligands"]
    assert [m["has_interactions"] for m in gefitinib["modes"]] == [
        True,
        *[False] * 8,
    ]
    # A compound analysis never reached has no drawable pose at all. The
    # panel keeps its pickers visible in that state so the compound it was
    # reached from is still reachable.
    assert not any(m["has_interactions"] for m in caffeine["modes"])


def test_marking_leaves_the_rest_of_the_payload_alone(tmp_path):
    """The field is added, not substituted for what was already there."""
    directory = _run_with(tmp_path, ["erlotinib_out_pose1.sdf"])
    payload = {
        "ligands": [
            {
                "ligand": "erlotinib",
                "heavy_atoms": 29,
                "modes": [{"mode": 1, "affinity": -7.25, "pose_file": "/x.pdbqt"}],
            }
        ],
        "comparisons": [{"ligand": "erlotinib"}],
    }
    _mark_drawable_modes(payload, directory)

    mode = payload["ligands"][0]["modes"][0]
    assert mode["affinity"] == -7.25
    assert mode["pose_file"] == "/x.pdbqt"
    assert mode["has_interactions"] is True
    assert payload["ligands"][0]["heavy_atoms"] == 29
    assert payload["comparisons"] == [{"ligand": "erlotinib"}]


def test_a_payload_with_no_ligands_is_not_an_error(tmp_path):
    payload: dict = {"ligands": []}
    _mark_drawable_modes(payload, tmp_path)
    assert payload == {"ligands": []}
