"""Which chains survive preparation, and why.

A crystal usually holds several copies of the same protein, rarely
equally well resolved. Docking against all of them wastes the search and
lets a pose settle in a worse-resolved copy of the same site, so the
best-resolved copy is kept.

Copies are grouped by SEQRES sequence rather than taking the single most
complete chain in the file. A structure with two *different* chains is a
complex, not a set of copies: reducing a kinase-cyclin pair to whichever
chain happens to be better resolved would delete half the protein and
move the site.
"""

import pytest

from vinakit import pipeline, receptor


class _Report:
    def __init__(self, missing, observed):
        self.n_missing_residues = missing
        self.observed_length = observed


class _Recon:
    def __init__(self, chains):
        self.chains = chains


class _Structure:
    def __init__(self, seqres):
        self.seqres = seqres


def _pick(seqres, reports):
    return pipeline._most_complete_chains(
        _Structure(seqres), _Recon(reports), sorted(seqres)
    )


# --- copies of one sequence ------------------------------------------------


def test_the_copy_with_fewest_missing_residues_wins():
    kept, dropped = _pick(
        {"A": "MKV", "B": "MKV"},
        {"A": _Report(12, 100), "B": _Report(0, 112)},
    )
    assert kept == ["B"]
    assert dropped == ["A"]


def test_the_better_copy_wins_whichever_way_round_it_is():
    kept, _ = _pick(
        {"A": "MKV", "B": "MKV"},
        {"A": _Report(0, 112), "B": _Report(12, 100)},
    )
    assert kept == ["A"]


def test_a_tie_on_gaps_is_broken_by_how_much_was_observed():
    kept, _ = _pick(
        {"A": "MKV", "B": "MKV"},
        {"A": _Report(3, 90), "B": _Report(3, 110)},
    )
    assert kept == ["B"]


def test_a_complete_tie_is_resolved_reproducibly():
    # Same answer every run: a receptor that changes between runs makes
    # two results incomparable for no stated reason.
    first = _pick({"A": "MKV", "B": "MKV"},
                  {"A": _Report(2, 100), "B": _Report(2, 100)})
    second = _pick({"B": "MKV", "A": "MKV"},
                   {"A": _Report(2, 100), "B": _Report(2, 100)})
    assert first == second == (["A"], ["B"])


def test_four_copies_collapse_to_one():
    kept, dropped = _pick(
        {c: "MKV" for c in "ABCD"},
        {"A": _Report(5, 100), "B": _Report(1, 104),
         "C": _Report(9, 96), "D": _Report(3, 102)},
    )
    assert kept == ["B"]
    assert dropped == ["A", "C", "D"]


# --- genuinely different chains -------------------------------------------


def test_a_complex_is_not_reduced_to_its_best_chain():
    # A kinase and its cyclin. Dropping one deletes half the protein and
    # moves the site, however well resolved the other is.
    kept, dropped = _pick(
        {"A": "MKVLE", "B": "WQPTY"},
        {"A": _Report(20, 80), "B": _Report(0, 100)},
    )
    assert kept == ["A", "B"]
    assert dropped == []


def test_copies_and_a_partner_together():
    # Two copies of one protein plus a different partner: the partner
    # stays, the redundant copy goes.
    kept, dropped = _pick(
        {"A": "MKV", "B": "MKV", "C": "WQPTY"},
        {"A": _Report(7, 95), "B": _Report(0, 102), "C": _Report(4, 60)},
    )
    assert kept == ["B", "C"]
    assert dropped == ["A"]


def test_a_single_chain_is_left_alone():
    kept, dropped = _pick({"A": "MKV"}, {"A": _Report(5, 95)})
    assert kept == ["A"]
    assert dropped == []


# --- missing information ---------------------------------------------------


def test_a_chain_without_seqres_is_never_treated_as_a_copy():
    # No SEQRES means no way to tell a copy from a different protein.
    # Keeping it is the safe error; dropping it could delete a partner.
    kept, dropped = _pick(
        {"A": "", "B": ""},
        {"A": _Report(0, 100), "B": _Report(0, 100)},
    )
    assert kept == ["A", "B"]
    assert dropped == []


def test_an_unassessed_chain_leaves_its_whole_group_alone():
    # B has no report. Treating "unknown" as zero missing would let it
    # beat A and silently delete the chain we actually know about.
    kept, dropped = _pick({"A": "MKV", "B": "MKV"}, {"A": _Report(4, 96)})
    assert kept == ["A", "B"]
    assert dropped == []


def test_sequence_comparison_ignores_case_and_padding():
    kept, _ = _pick(
        {"A": " mkv ", "B": "MKV"},
        {"A": _Report(8, 92), "B": _Report(0, 100)},
    )
    assert kept == ["B"]


# --- the carboxylate that defeats bond perception -------------------------


def _pdb(c_xyz, oxt_xyz):
    def line(serial, name, x, y, z):
        return (
            f"ATOM  {serial:5d}  {name:<3s} PRO B 118    "
            f"{x:8.3f}{y:8.3f}{z:8.3f}  1.00  0.00           "
            f"{name[0]}  "
        )
    return "\n".join([
        line(1, "C", *c_xyz),
        line(2, "OXT", *oxt_xyz),
    ]) + "\n"


def test_a_short_c_oxt_bond_is_lengthened():
    text, changed = receptor._relax_terminal_carboxylates(
        _pdb((0.0, 0.0, 0.0), (1.22, 0.0, 0.0))
    )
    assert len(changed) == 1
    oxt = [l for l in text.splitlines() if "OXT" in l][0]
    assert float(oxt[30:38]) == pytest.approx(1.33, abs=0.005)


def test_a_normal_bond_is_left_alone():
    # Only a structure that already failed perception is touched.
    original = _pdb((0.0, 0.0, 0.0), (1.40, 0.0, 0.0))
    text, changed = receptor._relax_terminal_carboxylates(original)
    assert changed == []
    assert text == original


def test_the_direction_of_the_bond_is_preserved():
    text, _ = receptor._relax_terminal_carboxylates(
        _pdb((0.0, 0.0, 0.0), (0.0, 1.20, 0.0))
    )
    oxt = [l for l in text.splitlines() if "OXT" in l][0]
    assert float(oxt[30:38]) == pytest.approx(0.0, abs=0.005)
    assert float(oxt[38:46]) == pytest.approx(1.33, abs=0.005)


def test_only_the_oxt_moves():
    text, _ = receptor._relax_terminal_carboxylates(
        _pdb((0.0, 0.0, 0.0), (1.22, 0.0, 0.0))
    )
    carbon = [l for l in text.splitlines() if l[12:16].strip() == "C"][0]
    assert float(carbon[30:38]) == pytest.approx(0.0)
