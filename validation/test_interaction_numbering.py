"""Receptors whose residue numbering starts below 1.

Crystallographers number anything ahead of the native sequence from zero
downwards -- almost always an expression tag. 6YUN, the SARS-CoV-2
nucleocapsid dimerisation domain, numbers its His6 tag and linker -16 to 0
on chain B, and a resolved tag like that appears in a great many PDB
entries.

ProLIF stores residue numbers in a ``numpy.uint32`` array, so building a
``prolif.Molecule`` from such a receptor raises ``OverflowError: Python
integer -16 out of bounds for uint32``. Both of the perception routes
build that object, so both fail.

The way this failed is the reason for the test. The analysis returned an
empty fingerprint, the pipeline wrote "no interactions to tabulate", and
every output file -- the matrices, the 2D diagram, the contact export --
was simply absent or blank. Nothing anywhere said the receptor had not
been read. A blind-docking run of ribavirin against 6YUN put the ligand
2.13 A from the protein with 111 contacts inside 4 A, and reported none
of them.

So two properties are protected here: that such a receptor is analysed at
all, and that a receptor which genuinely cannot be read raises instead of
quietly looking like a pose that touches nothing.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vinakit import interactions  # noqa: E402


def _pdb(lines: list[str]) -> str:
    return "\n".join(lines) + "\nEND\n"


def _atom(serial: int, name: str, resname: str, chain: str, resid: int) -> str:
    """One ATOM record with column-exact fields."""
    return (
        f"ATOM  {serial:>5} {name:<4}{resname:>3} {chain}{resid:>4}"
        f"    {0.0:>8.3f}{0.0:>8.3f}{0.0:>8.3f}{1.0:>6.2f}{0.0:>6.2f}"
        f"          {name.strip()[0]:>2}"
    )


def test_negative_numbering_is_shifted_into_range(tmp_path):
    """A tag numbered from -16 is moved so the lowest residue is 1."""
    source = tmp_path / "receptor.pdb"
    source.write_text(
        _pdb(
            [
                _atom(1, " N  ", "GLY", "B", -16),
                _atom(2, " CA ", "HIS", "B", -10),
                _atom(3, " CA ", "SER", "B", 0),
                _atom(4, " CA ", "ALA", "B", 118),
            ]
        )
    )

    safe, shift = interactions.prolif_safe_receptor(source, tmp_path / "work")

    assert shift == 17, "the lowest residue must become 1"
    assert safe != source, "the original file must not be rewritten"

    numbers = [
        int(line[22:26])
        for line in safe.read_text().splitlines()
        if line.startswith("ATOM")
    ]
    assert numbers == [1, 7, 17, 135]
    assert min(numbers) >= 1, "nothing may remain below 1"


def test_ordinary_numbering_is_left_completely_alone(tmp_path):
    """The common case must not copy, rewrite or shift anything."""
    source = tmp_path / "receptor.pdb"
    source.write_text(
        _pdb([_atom(1, " CA ", "LEU", "A", 694), _atom(2, " CA ", "MET", "A", 769)])
    )
    before = source.read_text()

    safe, shift = interactions.prolif_safe_receptor(source, tmp_path / "work")

    assert shift == 0
    assert safe == source, "the original path should be handed straight back"
    assert source.read_text() == before


def test_other_columns_survive_the_shift(tmp_path):
    """Only columns 23-26 may change.

    The insertion code sits at column 27 immediately after the residue
    number, so a field written one character too wide would silently
    overwrite it and merge two distinct residues.
    """
    source = tmp_path / "receptor.pdb"
    source.write_text(_pdb([_atom(1, " CA ", "SER", "B", -5)]))

    safe, _ = interactions.prolif_safe_receptor(source, tmp_path / "work")

    original = source.read_text().splitlines()[0]
    shifted = safe.read_text().splitlines()[0]
    assert len(shifted) == len(original)
    assert shifted[:22] == original[:22], "everything before resSeq is unchanged"
    assert shifted[26:] == original[26:], "everything after resSeq is unchanged"


@pytest.mark.parametrize(
    ("label", "shift", "expected"),
    [
        ("B:1", 17, "B:-16"),      # the tag's first residue
        ("B:17", 17, "B:0"),       # the last residue before the native one
        ("B:135", 17, "B:118"),    # the C-terminus
        ("A:694", 0, "A:694"),     # untouched when nothing was shifted
        ("B:52A", 17, "B:35A"),    # an insertion code must survive
    ],
)
def test_labels_return_to_crystal_numbering(label, shift, expected):
    """Reported residues must carry the numbering the structure uses.

    A contact reported at B:1 when the crystal calls it B:-16 would be
    worse than no contact at all: it is checkable against the structure
    and wrong.
    """
    assert interactions._unshift_label(label, shift) == expected


def test_unreadable_receptor_raises_rather_than_returning_empty(tmp_path):
    """The distinction this whole module turns on.

    An empty result and a failed analysis must not look alike.

    Needs ProLIF. Without it ``deps.require`` raises MissingDependency
    before the code under test is reached, so the test would fail for a
    reason that says nothing about the behaviour it checks. Everything
    else in this file is pure and runs anywhere, which is why only this
    one is conditional.
    """
    pytest.importorskip("prolif", reason="ProLIF is not installed")
    broken = tmp_path / "broken.pdb"
    broken.write_text("ATOM      1  ?? ???  ? 9999      nan nan nan\nEND\n")
    pose = tmp_path / "pose.sdf"
    pose.write_text("\n     RDKit          3D\n\n  0  0  0  0  0  0  0  0  0  0999 V2000\nM  END\n$$$$\n")

    with pytest.raises(interactions.InteractionError):
        interactions.analyse_prolif(broken, pose, "ligand")
