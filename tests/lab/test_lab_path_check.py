"""
The path check (ecal.path_check) on the stuck check: does each channel's path reach its
connector? On fakes.make_gate_rig (RF4 behind gates HV2+HV8, HV10, HV16; the other channels
50 ohm loads) and, when it's on this laptop, the real 11/11 stuck check (RF4 stopped inside).
"""

import csv
import re
from pathlib import Path

import numpy as np
import pytest

from conftest import LAB, db, ecal, plots, vna
from fakes import TAU, make_gate_rig

REAL_1111 = Path(__file__).resolve().parents[2] / "measurements" / "Sweeps" / "stuck_check" / "20261111_214725_SN0077_92mK"   # mm4250-switch/measurements/Sweeps (laptop only)


@pytest.fixture
def gate_rig(cfg):
    s = cfg["sweep"]
    return make_gate_rig(s["start_hz"], s["stop_hz"], s["points"])


def _stuck(cfg, rig):
    return vna.stuck_check(cfg, rig.vna, rig.switch, rig.fridge)


def test_healthy_switch_every_path_reaches_out(cfg, gate_rig, capsys):
    path = ecal.path_check(_stuck(cfg, gate_rig))
    assert sorted(path) == [1, 2, 3, 4, 5, 6]
    assert path[4]["verdict"] == "at connector"
    assert path[4]["one_way_ns"] == pytest.approx(TAU["beyond"] / 2, abs=0.01)
    assert all(path[ch]["verdict"] == "matched" for ch in (1, 2, 3, 5, 6))   # the fake's loads
    out = capsys.readouterr().out
    assert "Every channel reaches its connector" in out and "NOT CLOSED" not in out


@pytest.mark.parametrize("dead, stops_at", [(10, "HV10"), (16, "HV16")])
def test_a_gate_that_wont_close_passes_the_contrast_but_not_the_path(cfg, gate_rig, dead, stops_at, capsys):
    gate_rig.switch.dead = {dead}
    stuck = _stuck(cfg, gate_rig)
    assert vna.stuck_verdicts(stuck, pass_db=10) == []      # the old check sees nothing wrong
    path = ecal.path_check(stuck)
    assert path[4]["verdict"] == "INSIDE"
    assert path[4]["one_way_ns"] == pytest.approx(TAU[stops_at] / 2, abs=0.01)
    assert all(path[ch]["verdict"] != "INSIDE" for ch in (1, 2, 3, 5, 6))
    assert "NOT CLOSED: RF4" in capsys.readouterr().out


def test_thresholds_are_settable(cfg, gate_rig):
    gate_rig.switch.dead = {16}                                # RF4 stops at 0.13 ns one way
    stuck = _stuck(cfg, gate_rig)
    assert ecal.path_check(stuck, min_ns=0.10, verbose=False)[4]["verdict"] == "at connector"
    assert ecal.path_check(stuck, matched_db=5, verbose=False)[4]["verdict"] == "matched"


def test_needs_the_internal_standards(cfg, gate_rig):
    stuck = _stuck(cfg, gate_rig)
    stuck["rows"] = [r for r in stuck["rows"] if r["position"] != "INTERNAL_LOAD"]
    with pytest.raises(LookupError):
        ecal.path_check(stuck, verbose=False)


def test_runs_on_the_ordinary_fake_rig(cfg, rig):
    path = ecal.path_check(vna.stuck_check(cfg, rig.vna, rig.switch, rig.fridge), verbose=False)
    assert sorted(path) == [1, 2, 3, 4, 5, 6]


def test_a_resonance_never_reads_as_inside():
    """Group delay of a resonator past the connector, under- and overcoupled, broad (warm,
    Q 40) and narrow: never nearer than the plane it sits behind."""
    f = np.linspace(510e6, 610e6, 2001)
    behind = 0.25 + 0.3                                       # ns one way
    for q in (40, 1e4):
        for depth_db in (-40, -21, -3, -1):
            for over in (False, True):
                d = 10 ** (depth_db / 20)
                k = (1 + d) / 2 if over else (1 - d) / 2
                x = 2 * q * (f - 548.8e6) / 548.8e6
                g = (1 - 2 * k / (1 + 1j * x)) * np.exp(-2j * np.pi * f * 2 * behind * 1e-9)
                assert ecal.group_delay_ns(f, g) / 2 > behind - 0.02, (q, depth_db, over)


def test_group_delay_of_a_plain_delay():
    f = np.linspace(510e6, 610e6, 201)
    for tau in (-0.3, 0.0, 0.26, 1.5):
        assert ecal.group_delay_ns(f, np.exp(-2j * np.pi * f * tau * 1e-9)) == pytest.approx(tau, abs=1e-6)


def test_plot_and_csv(cfg, gate_rig, tmp_path):
    gate_rig.switch.dead = {16}
    stuck = _stuck(cfg, gate_rig)
    path = ecal.path_check(stuck, verbose=False)
    fig = plots.plot_path_check(path, "SN0077", 0.058, save=tmp_path / "p.png")
    assert (tmp_path / "p.png").is_file() and fig is not None
    out = db.write_path_csv(path, tmp_path)
    rows = list(csv.DictReader(open(out)))
    assert [r["verdict"] for r in rows if r["channel"] == "4"] == ["INSIDE"]
    assert db.write_path_csv(path, tmp_path) is None             # never overwrites


@pytest.mark.skipif(not REAL_1111.is_dir(), reason="the 11/11 stuck check files aren't on this laptop")
def test_real_cooldown5_rf4_stops_inside_the_switch():
    rows = []
    for p in sorted(REAL_1111.glob("*.s2p")):
        step, name = re.match(r"(\d+)_(.+)\.s2p", p.name).groups()
        pos = int(name[2:]) if re.fullmatch(r"RF\d", name) else name
        freq, data = ecal.read_touchstone(p)
        rows.append({"step": int(step), "position": pos, "label": name, "s21": data["S21"]})
    path = ecal.path_check({"rows": rows, "freq": freq}, verbose=False)
    assert path[4]["verdict"] == "INSIDE" and 0.10 < path[4]["one_way_ns"] < 0.16
    assert path[1]["verdict"] == path[6]["verdict"] == "at connector"
    assert path[2]["verdict"] == "at connector" and path[2]["one_way_ns"] > 1
    assert path[3]["verdict"] == path[5]["verdict"] == "matched"
