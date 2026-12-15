"""
The lab e-cal against NIST's own output: their end-user notebook
(../Archive/mm4250-ecal/ecal.ipynb, scikit-rf OnePort with the internal
open/short/load and per-port tier-2 ideals) ships its inputs (rawdata/,
ideals/) and results (correcteddata/). Read here as data only; nothing
from that repo is run. Skipped if the folder isn't there.
"""

from pathlib import Path

import numpy as np
import pytest

from conftest import LAB, ecal

NIST_NB = LAB.parents[2] / "Archive" / "mm4250-ecal"
needs_nist = pytest.mark.skipif(not (NIST_NB / "correcteddata").is_dir(),
                                reason="../Archive/mm4250-ecal isn't beside this repo")


def _take_from_nist_files():
    """NIST's raw files in the shape db.load_take returns (S11 only, one repeat, no after set)."""
    raw = NIST_NB / "rawdata"
    run = lambda path: {"run_id": None, "data": {"S11": ecal.read_touchstone(path)[1]["S11"]}, "meta": {}}
    freq = ecal.read_touchstone(raw / "port1.s1p")[0]
    std_files = {"ALL_OPEN": "ecal_open", "INTERNAL_SHORT": "ecal_short", "INTERNAL_LOAD": "ecal_load"}
    block = {"before": {s: run(raw / f"{f}.s1p") for s, f in std_files.items()},
             "after": {},
             "ports": {n: run(raw / f"port{n}.s1p") for n in range(1, 7)}}
    for part in ("before", "ports"):
        for r in block[part].values():
            assert np.array_equal(ecal.read_touchstone(raw / "port1.s1p")[0], freq)
    return {"take_id": "nist-end-user", "freq": freq, "temp_k": None, "channels": list(range(1, 7)),
            "cfg": {"correct_sparam": "S11", "ports": {f"RF{n}": f"port {n}" for n in range(1, 7)}},
            "repeats": [block]}


@needs_nist
def test_reproduces_nists_corrected_data_on_all_six_ports():
    take = _take_from_nist_files()
    result = ecal.correct_take(take, definitions=NIST_NB / "ideals")
    worst = 0.0
    for n in range(1, 7):
        f, want = ecal.read_touchstone(NIST_NB / "correcteddata" / f"port{n}_corrected.s1p")
        want = want["S11"]
        np.testing.assert_allclose(result["freq"], f, rtol=1e-12)
        got = result["corrected"][0][n]
        worst = max(worst, np.max(np.abs(got - want)))
    print(f"worst |difference| from NIST's corrected data: {worst:.2g}")
    assert worst < 1e-11


@needs_nist
def test_nist_end_user_ideals_match_the_tier2_3k_files():
    tier2 = LAB.parents[2] / "nist_MM4250_calibration_data_2025" / "tier2_scikitrf_caldata" / "tier2_3k1"
    if not tier2.is_dir():
        pytest.skip("tier2 data not here")
    for n in range(1, 7):
        for s in ("open", "short", "load"):
            a = (NIST_NB / "ideals" / f"ideal_port{n}_{s}.s1p").read_bytes()
            b = (tier2 / f"port{n}_{s}_tier2.s1p").read_bytes()
            assert a == b


def test_pick_definitions():
    assert ecal.pick_definitions(295.3) == "295K"
    assert ecal.pick_definitions("10mK") == "3K"
    assert ecal.pick_definitions(None) is None
    assert ecal.pick_definitions(60.0) is None            # in between: a warning, nothing picked
    with pytest.raises(ValueError):
        ecal.pick_definitions("warm")


def test_load_definitions_finds_nist_on_this_laptop():
    if not (LAB.parents[2] / "nist_MM4250_calibration_data_2025").is_dir():
        pytest.skip("NIST data not beside this repo")
    nist = LAB.parents[2] / "nist_MM4250_calibration_data_2025" / "tier2_scikitrf_caldata"
    for which, tier2 in (("295K", "tier2_295k1"), ("3K", "tier2_3k1")):
        found = ecal.load_definitions(which, [], [])[2]       # (defs, label, folder)
        # Users/Charlie_Ferrari/nist_definitions/<T>/ (the copy the DAQ uses) wins over NIST's
        # folder above; either way the files must be NIST's own, byte for byte.
        assert found.name in (which, tier2) and (found.name == tier2 or found.parent.name == "nist_definitions")
        names = sorted(p.name for p in (nist / tier2).glob("*.s1p"))
        assert sorted(p.name for p in found.glob("*.s1p")) == names and len(names) == 18
        assert all((found / n).read_bytes() == (nist / tier2 / n).read_bytes() for n in names)
    with pytest.raises(ValueError):
        ecal.load_definitions("77K", [], [])


def test_load_definitions_prefers_a_copy_beside_the_code(tmp_path):
    folder = tmp_path / "nist_definitions" / "295K"
    folder.mkdir(parents=True)
    (folder / "port1_open_tier2.s1p").write_text("# HZ S RI R 50\n1 1 0\n")
    assert ecal.load_definitions("295K", [], [], start=tmp_path / "lab")[2] == folder
