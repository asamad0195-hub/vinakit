"""Purification tags come off the receptor before docking.

Removing the expression tag and cloning linker is routine in receptor
preparation. The tag is not part of the protein the result is about, and
being flexible and surface-exposed it offers grooves that score well and
mean nothing -- a docked pose resting on a His-tag is a known false
positive. In this project's own 6YUN run it was not a minor
contaminant: with the tag in place the top pose sat partly on three of
its histidines, and removing it moved the pose to an entirely different
site.

The risk in removing residues is cutting a chain in two, so these tests
pin the terminal-run rule as hard as they pin the removal itself.
"""

import pytest

from vinakit import receptor
from vinakit.pdbio import Atom


def _atom(chain, resseq, resname="ALA", name="CA", model=1, icode=""):
    return Atom(
        serial=1, name=name, altloc="", resname=resname, chain=chain,
        resseq=resseq, icode=icode, x=0.0, y=0.0, z=0.0,
        occupancy=1.0, bfactor=10.0, element="C", is_hetatm=False, model=model,
    )


def _chain(chain, numbers, resname="ALA"):
    return [_atom(chain, n, resname=resname) for n in numbers]


# --- which declared residues may be removed -------------------------------


def test_a_tag_at_the_start_of_a_chain_is_removable():
    atoms = _chain("A", range(-3, 6))
    declared = [("A", n, "") for n in (-3, -2, -1)]
    assert receptor.terminal_tag_residues(atoms, declared) == {
        ("A", -3, ""), ("A", -2, ""), ("A", -1, "")
    }


def test_a_tag_at_the_end_of_a_chain_is_removable():
    atoms = _chain("A", range(1, 10))
    declared = [("A", n, "") for n in (8, 9)]
    assert receptor.terminal_tag_residues(atoms, declared) == {
        ("A", 8, ""), ("A", 9, "")
    }


def test_an_annotated_residue_in_mid_chain_is_left_alone():
    # Deleting it would leave two fragments with a false chain break
    # between them -- a worse artifact than the one being removed.
    atoms = _chain("A", range(1, 10))
    assert receptor.terminal_tag_residues(atoms, [("A", 5, "")]) == set()


def test_a_terminal_run_stops_at_the_first_undeclared_residue():
    atoms = _chain("A", range(1, 10))
    declared = [("A", 1, ""), ("A", 2, ""), ("A", 4, "")]
    # 4 is past the break at 3, so it is interior and stays.
    assert receptor.terminal_tag_residues(atoms, declared) == {
        ("A", 1, ""), ("A", 2, "")
    }


def test_each_chain_is_judged_on_its_own():
    atoms = _chain("A", range(1, 6)) + _chain("B", range(1, 6))
    declared = [("A", 1, ""), ("B", 3, "")]
    assert receptor.terminal_tag_residues(atoms, declared) == {("A", 1, "")}


def test_a_declared_residue_the_structure_lacks_is_not_removable():
    # A tag can be declared and entirely unobserved, which is the usual
    # outcome for a flexible terminus.
    atoms = _chain("A", range(3, 10))
    assert receptor.terminal_tag_residues(atoms, [("A", -5, "")]) == set()


def test_nothing_declared_means_nothing_removed():
    assert receptor.terminal_tag_residues(_chain("A", range(1, 5)), []) == set()


def test_a_chain_that_is_all_tag_is_not_special_cased():
    # Degenerate, but it must not raise: both walks cover everything.
    atoms = _chain("A", [1, 2])
    declared = [("A", 1, ""), ("A", 2, "")]
    assert receptor.terminal_tag_residues(atoms, declared) == {
        ("A", 1, ""), ("A", 2, "")
    }


# --- what the structure actually has --------------------------------------


def test_observed_residues_reports_what_has_coordinates():
    atoms = _chain("A", [3, 4]) + _chain("B", [7])
    assert receptor.observed_residues(atoms) == {
        ("A", 3, ""), ("A", 4, ""), ("B", 7, "")
    }


def test_observed_residues_ignores_other_models():
    atoms = [_atom("A", 1), _atom("A", 2, model=2)]
    assert receptor.observed_residues(atoms, model=1) == {("A", 1, "")}


def test_observed_residues_ignores_heteroatoms():
    atoms = _chain("A", [1]) + [_atom("A", 500, resname="HOH")]
    assert receptor.observed_residues(atoms) == {("A", 1, "")}


# --- the removal itself ----------------------------------------------------


def test_clean_structure_drops_the_named_residues():
    class _S:
        atoms = _chain("A", range(1, 6))

    record = receptor.PreparationRecord()
    kept = receptor.clean_structure(
        _S(), drop_residues={("A", 1, ""), ("A", 2, "")}, record=record
    )
    assert sorted({a.resseq for a in kept}) == [3, 4, 5]
    assert len(record.tag_residues_removed) == 2


def test_what_was_removed_is_recorded_for_the_report():
    class _S:
        atoms = _chain("A", [1], resname="HIS")

    record = receptor.PreparationRecord()
    receptor.clean_structure(_S(), drop_residues={("A", 1, "")}, record=record)
    assert record.tag_residues_removed == ["A:1 HIS"]


def test_dropping_nothing_leaves_the_chain_whole():
    class _S:
        atoms = _chain("A", range(1, 6))

    record = receptor.PreparationRecord()
    kept = receptor.clean_structure(_S(), record=record)
    assert sorted({a.resseq for a in kept}) == [1, 2, 3, 4, 5]
    assert record.tag_residues_removed == []
