"""Each pose's diagram has to describe that pose.

Interaction analysis used to run on the best pose only, so the 2D view's
pose picker offered nine modes and could select one. Worse than the
missing options would have been filling them in from the per-ligand
matrix: poses of one ligand land in different places -- in a 6YUN run
pose 1 sat on chain A residues 13-37 and pose 2 on A:61/A:91-94 -- so
the best pose's contacts under another pose's label would look like an
answer while being the wrong one.

The matrix stays per-ligand on purpose: it asks which residues a
compound engages, which is a question about the compound.
"""

import csv

import pytest

from vinakit import interactions
from vinakit.app import server


def _set(name, by_residue):
    return interactions.InteractionSet(
        ligand_name=name, backend="prolif",
        by_residue={k: set(v) for k, v in by_residue.items()},
    )


def _write(tmp_path, rows):
    return interactions.write_pose_interactions(rows, tmp_path / "pose_interactions.csv")


# --- writing ---------------------------------------------------------------


def test_each_pose_is_written_separately(tmp_path):
    path = _write(tmp_path, [
        ("erlotinib", 1, _set("erlotinib", {"A:13": ["vdwcontact"]})),
        ("erlotinib", 2, _set("erlotinib", {"A:61": ["hydrophobic"]})),
    ])
    rows = list(csv.DictReader(path.open()))
    assert [(r["pose"], r["residue"]) for r in rows] == [("1", "A:13"), ("2", "A:61")]


def test_several_types_on_one_residue_survive(tmp_path):
    path = _write(tmp_path, [
        ("x", 1, _set("x", {"A:1": ["hbond_acceptor", "vdwcontact"]})),
    ])
    row = next(csv.DictReader(path.open()))
    assert sorted(row["types"].split(",")) == ["hbond_acceptor", "vdwcontact"]


def test_a_pose_touching_nothing_writes_no_rows(tmp_path):
    path = _write(tmp_path, [("x", 1, _set("x", {}))])
    assert list(csv.DictReader(path.open())) == []


def test_the_header_is_written_even_with_no_rows(tmp_path):
    path = _write(tmp_path, [])
    assert path.read_text().strip() == "ligand,pose,residue,types"


# --- reading back ----------------------------------------------------------


def test_a_pose_gets_its_own_residues(tmp_path):
    _write(tmp_path, [
        ("erlotinib", 1, _set("erlotinib", {"A:13": ["vdwcontact"]})),
        ("erlotinib", 2, _set("erlotinib", {"A:61": ["hydrophobic"]})),
    ])
    assert server._residues_for_pose(tmp_path, "erlotinib", 1) == {"A:13": ["vdwcontact"]}
    assert server._residues_for_pose(tmp_path, "erlotinib", 2) == {"A:61": ["hydrophobic"]}


def test_poses_of_one_ligand_are_not_merged(tmp_path):
    _write(tmp_path, [
        ("x", 1, _set("x", {"A:1": ["vdwcontact"]})),
        ("x", 2, _set("x", {"A:2": ["vdwcontact"]})),
    ])
    assert "A:2" not in server._residues_for_pose(tmp_path, "x", 1)


def test_ligands_are_kept_apart(tmp_path):
    _write(tmp_path, [
        ("erlotinib", 1, _set("erlotinib", {"A:13": ["vdwcontact"]})),
        ("gefitinib", 1, _set("gefitinib", {"A:99": ["vdwcontact"]})),
    ])
    assert server._residues_for_pose(tmp_path, "gefitinib", 1) == {"A:99": ["vdwcontact"]}


def test_the_display_name_and_the_file_name_both_work(tmp_path):
    # The pipeline writes "gefitinib [protomer 2/2]"; pose files use
    # "gefitinib_protomer2of2". A caller may hold either.
    _write(tmp_path, [
        ("gefitinib [protomer 2/2]", 1,
         _set("gefitinib [protomer 2/2]", {"A:7": ["vdwcontact"]})),
    ])
    assert server._residues_for_pose(tmp_path, "gefitinib_protomer2of2", 1) == {
        "A:7": ["vdwcontact"]
    }


def test_a_pose_that_was_not_analysed_reads_as_empty(tmp_path):
    _write(tmp_path, [("x", 1, _set("x", {"A:1": ["vdwcontact"]}))])
    assert server._residues_for_pose(tmp_path, "x", 7) == {}


def test_an_unknown_ligand_reads_as_empty(tmp_path):
    _write(tmp_path, [("x", 1, _set("x", {"A:1": ["vdwcontact"]}))])
    assert server._residues_for_pose(tmp_path, "nobody", 1) == {}


# --- older runs ------------------------------------------------------------


def test_a_run_without_the_file_says_so_rather_than_empty(tmp_path):
    # None, not {}: the caller distinguishes "no per-pose data recorded"
    # from "this pose touched nothing", and falls back to the matrix for
    # the first. Returning {} would make an old run draw nothing.
    assert server._residues_for_pose(tmp_path, "x", 1) is None


def test_a_malformed_pose_number_is_skipped_not_fatal(tmp_path):
    path = tmp_path / "pose_interactions.csv"
    path.write_text("ligand,pose,residue,types\nx,notanumber,A:1,vdwcontact\n")
    assert server._residues_for_pose(tmp_path, "x", 1) == {}
