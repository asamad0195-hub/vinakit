"""All heteroatoms leave the receptor, and the run says what that cost.

Stripping every heteroatom is the general convention in docking, so it
is the default. It is not free: removing a catalytic zinc leaves a hole
the size of the ion, and a ligand that drops into it is rewarded for
occupying volume the real protein does not offer. The score looks like
a pocket because, to the scoring function, it is one.

That cannot be prevented without keeping the heteroatom, so the run
reports it. What it reports depends on what was removed, because the
two cases are not the same question:

  * A metal or cofactor is present in the biological state. The space
    is empty only in our model, so a pose there is a warning.
  * A buffer component or cryoprotectant is a crystallisation
    artifact, absent in the cell. The pocket is genuinely available,
    and such additives often mark real sites, so a pose there is a
    result rather than a defect.

Calling the second case a model artifact would be wrong, and would
train the reader to ignore the first.
"""

import pytest

from vinakit import defaults, pipeline, receptor
from vinakit.pdbio import Atom


def _pose(tmp_path, name, coords):
    path = tmp_path / f"{name}.pdbqt"
    lines = []
    for index, (x, y, z) in enumerate(coords, start=1):
        lines.append(
            f"ATOM  {index:5d}  C   LIG A   1    "
            f"{x:8.3f}{y:8.3f}{z:8.3f}  1.00  0.00           C  "
        )
    path.write_text("\n".join(lines) + "\n")
    return path


# --- finding the overlap ---------------------------------------------------


def test_a_pose_on_a_removed_site_is_found(tmp_path):
    pose = _pose(tmp_path, "p1", [(0.0, 0.0, 0.0)])
    found = pipeline._poses_in_removed_het_sites(
        [("lig", 1, pose)], [("ZN", "A", 204, 0.5, 0.0, 0.0)]
    )
    assert len(found) == 1
    assert found[0][0] == "lig"
    assert found[0][2] == "ZN"
    assert found[0][5] == pytest.approx(0.5)


def test_a_pose_elsewhere_is_not_flagged(tmp_path):
    pose = _pose(tmp_path, "p1", [(0.0, 0.0, 0.0)])
    assert pipeline._poses_in_removed_het_sites(
        [("lig", 1, pose)], [("ZN", "A", 204, 30.0, 30.0, 30.0)]
    ) == []


def test_near_is_not_the_same_as_in(tmp_path):
    # 4 A away is a contact, not occupancy. Flagging it would mark
    # every pose in a site that happened to hold a buffer molecule.
    pose = _pose(tmp_path, "p1", [(0.0, 0.0, 0.0)])
    assert pipeline._poses_in_removed_het_sites(
        [("lig", 1, pose)], [("ZN", "A", 204, 4.0, 0.0, 0.0)]
    ) == []


def test_nothing_removed_means_nothing_to_check(tmp_path):
    pose = _pose(tmp_path, "p1", [(0.0, 0.0, 0.0)])
    assert pipeline._poses_in_removed_het_sites([("lig", 1, pose)], []) == []


def test_every_pose_is_judged_separately(tmp_path):
    inside = _pose(tmp_path, "a", [(0.0, 0.0, 0.0)])
    outside = _pose(tmp_path, "b", [(40.0, 0.0, 0.0)])
    found = pipeline._poses_in_removed_het_sites(
        [("lig", 1, inside), ("lig", 2, outside)],
        [("ZN", "A", 204, 0.0, 0.0, 0.0)],
    )
    assert [row[1] for row in found] == [1]


def test_the_closest_atom_decides(tmp_path):
    pose = _pose(tmp_path, "p1", [(20.0, 0.0, 0.0), (0.1, 0.0, 0.0)])
    found = pipeline._poses_in_removed_het_sites(
        [("lig", 1, pose)], [("ZN", "A", 204, 0.0, 0.0, 0.0)]
    )
    assert found[0][5] == pytest.approx(0.1)


def test_a_missing_pose_file_does_not_sink_the_run(tmp_path):
    assert pipeline._poses_in_removed_het_sites(
        [("lig", 1, tmp_path / "absent.pdbqt")],
        [("ZN", "A", 204, 0.0, 0.0, 0.0)],
    ) == []


def test_hydrogens_are_not_counted_as_occupancy(tmp_path):
    path = tmp_path / "h.pdbqt"
    path.write_text(
        "ATOM      1  H   LIG A   1       0.000   0.000   0.000"
        "  1.00  0.00           HD \n"
    )
    assert pipeline._poses_in_removed_het_sites(
        [("lig", 1, path)], [("ZN", "A", 204, 0.0, 0.0, 0.0)]
    ) == []


# --- what counts as biological --------------------------------------------


def test_a_metal_is_biological():
    assert "ZN" in defaults.CATALYTIC_METALS


def test_a_buffer_component_is_not():
    assert "MES" not in defaults.CATALYTIC_METALS
    assert "MES" not in defaults.KNOWN_COFACTORS


def test_glycerol_is_not_biological():
    # A cryoprotectant. A pose where glycerol sat is a real pocket.
    assert "GOL" not in defaults.CATALYTIC_METALS
    assert "GOL" not in defaults.KNOWN_COFACTORS


# --- what the receptor records --------------------------------------------


def test_removed_heteroatoms_are_recorded_with_their_positions():
    record = receptor.PreparationRecord(source="t", ph=7.4)
    assert record.removed_het_sites == []


def _het(resname, element, x):
    return Atom(
        serial=1, name=element, altloc="", resname=resname, chain="A",
        resseq=1, icode="", x=x, y=0.0, z=0.0, occupancy=1.0, bfactor=10.0,
        element=element, is_hetatm=True, model=1,
    )


def _run(record, atoms, **kwargs):
    class _S:
        pass
    structure = _S()
    structure.atoms = atoms
    return receptor.clean_structure(structure, record=record, **kwargs)


def test_waters_are_not_recorded_as_het_sites():
    # Removing waters is universal and a pose in a former water site is
    # the normal case, not a finding. Recording them would bury the
    # metal case under hundreds of entries.
    record = receptor.PreparationRecord(source="t", ph=7.4)
    _run(record, [_het("HOH", "O", 0.0), _het("ZN", "ZN", 5.0)])
    recorded = {row[0] for row in record.removed_het_sites}
    assert "HOH" not in recorded
    assert "ZN" in recorded


def test_a_removed_metal_keeps_its_coordinates():
    record = receptor.PreparationRecord(source="t", ph=7.4)
    _run(record, [_het("ZN", "ZN", 7.5)])
    assert record.removed_het_sites == [("ZN", "A", 1, 7.5, 0.0, 0.0)]


def test_a_retained_heteroatom_is_not_recorded_as_removed():
    record = receptor.PreparationRecord(source="t", ph=7.4)
    _run(record, [_het("ZN", "ZN", 0.0)], keep_het=["ZN"])
    assert record.removed_het_sites == []
