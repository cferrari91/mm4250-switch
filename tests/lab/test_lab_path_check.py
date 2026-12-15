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


# ---------------------------------------------------------------------------
# References: each channel against a saved good run (ecal.path_reference / compare_path)
# ---------------------------------------------------------------------------

def _checked(cfg, gate_rig, dead=()):
    gate_rig.switch.dead = set(dead)
    stuck = _stuck(cfg, gate_rig)
    return stuck, ecal.path_check(stuck, verbose=False)


def test_reference_leaves_out_a_channel_that_is_not_closed(cfg, gate_rig):
    stuck, path = _checked(cfg, gate_rig, dead={16})
    ref = ecal.path_reference(stuck, path, cfg)
    assert ref["left_out"] == [4] and "4" not in ref["channels"] and len(ref["channels"]) == 5
    assert ref["switch_serial"] == "SN0077" and ref["cooldown"] == 5
    assert ref["channels"]["1"] == {"label": path[1]["label"], "mag_db": round(path[1]["mag_db"], 2),
                                    "one_way_ns": None, "verdict": "matched"}
    assert ecal.path_reference(stuck, path, temp_k=295)["temp_k"] == 295.0


def test_save_adds_and_never_overwrites(cfg, gate_rig, tmp_path, capsys):
    f = tmp_path / "Cooldown_05" / "path_reference.json"
    assert ecal.load_path_references(f) == []
    stuck, path = _checked(cfg, gate_rig)
    ecal.save_path_reference(ecal.path_reference(stuck, path, temp_k=295), f)
    ecal.save_path_reference(ecal.path_reference(stuck, path, temp_k=0.06), f)
    refs = ecal.load_path_references(f)
    assert [r["temp_k"] for r in refs] == [295.0, 0.06] and not (tmp_path / "Cooldown_05" / "path_reference.json.tmp").exists()
    assert "2 references there now" in capsys.readouterr().out


def test_pick_the_newest_from_the_same_range():
    refs = [{"check_id": "warm1", "temp_k": 295}, {"check_id": "cold1", "temp_k": 0.06},
            {"check_id": "warm2", "temp_k": 290}, {"check_id": "unknown", "temp_k": None}]
    assert ecal.pick_path_reference(refs, 296)["check_id"] == "warm2"
    assert ecal.pick_path_reference(refs, 0.058)["check_id"] == "cold1"
    assert ecal.pick_path_reference(refs[:1], 0.058)["check_id"] == "warm1"     # none cold: the newest
    assert ecal.pick_path_reference(refs, None)["check_id"] == "unknown"        # no reading: the newest
    assert ecal.pick_path_reference([], 4) is None


def test_compare_healthy_run_is_the_same(cfg, gate_rig):
    stuck, path = _checked(cfg, gate_rig)
    ref = ecal.path_reference(stuck, path)
    stuck2, path2 = _checked(cfg, gate_rig)
    assert ecal.compare_path(path2, ref) == []
    assert all(v["vs_ref"] == "same" for v in path2.values())


def test_nearer_than_the_reference_is_a_problem_even_past_the_020_line(cfg, gate_rig):
    stuck, path = _checked(cfg, gate_rig)                       # RF4 reflects at 0.30 ns, at connector
    ref = ecal.path_reference(stuck, path)
    ref["channels"]["4"]["one_way_ns"] = 0.40                    # it used to reach 0.10 ns further
    problems = ecal.compare_path(path, ref)
    assert path[4]["verdict"] == "at connector" and path[4]["vs_ref"] == "NEARER"
    assert len(problems) == 1 and problems[0].startswith("RF4: reflects at 0.300 ns, 0.100 ns nearer")
    ref["channels"]["4"]["one_way_ns"] = 0.32                    # within the 0.03 ns tolerance
    assert ecal.compare_path(path, ref) == [] and path[4]["vs_ref"] == "same"
    assert ecal.compare_path(path, ref, tol_ns=0.01) != []


def test_changes_that_are_not_nearer_are_notes(cfg, gate_rig):
    stuck, path = _checked(cfg, gate_rig)
    ref = ecal.path_reference(stuck, path)
    ref["channels"]["4"]["one_way_ns"] = None                    # RF4 used to reach a load
    ref["channels"]["1"]["one_way_ns"] = 0.27                    # RF1 used to reflect (now a load)
    ref["channels"]["2"] = None                                  # no reference for RF2
    assert ecal.compare_path(path, ref) == []
    assert path[4]["vs_ref"].startswith("changed: reflects at 0.30 ns")
    assert path[1]["vs_ref"].startswith("changed: reaches a load")
    assert path[2]["vs_ref"] == "no reference"
    ref["channels"]["4"]["one_way_ns"] = 0.20
    ecal.compare_path(path, ref)
    assert path[4]["vs_ref"].startswith("changed: reflects further out")


def test_not_closed_stays_not_closed_with_a_reference(cfg, gate_rig):
    stuck, path = _checked(cfg, gate_rig)
    ref = ecal.path_reference(stuck, path)
    stuck2, path2 = _checked(cfg, gate_rig, dead={16})
    assert ecal.compare_path(path2, ref) == []                   # NEARER is only for paths that reach out
    assert path2[4]["verdict"] == "INSIDE" and path2[4]["vs_ref"] == "no reference"
    assert ecal.compare_path(path2, None) == []


def test_one_table_names_every_problem(cfg, gate_rig, capsys):
    stuck, path = _checked(cfg, gate_rig)
    ref = ecal.path_reference(stuck, path, temp_k=295)
    ecal.compare_path(path, ref)
    assert vna.print_verdict(stuck, path, None, ref) == []
    out = capsys.readouterr().out
    assert "Reference: check" in out and "No problems found" in out and "No pass mark" in out
    assert "INTERNAL_SHORT" in out and "0.300 ns" in out

    stuck2, path2 = _checked(cfg, gate_rig, dead={16})
    ecal.compare_path(path2, ref)
    problems = vna.print_verdict(stuck2, path2, 10, ref)
    out = capsys.readouterr().out
    assert problems == ["RF4: NOT CLOSED, reflects at 0.130 ns (inside the switch)"]
    assert "NOT CLOSED: stops inside the switch" in out and "PROBLEMS:" in out

    path3 = ecal.path_check(stuck, verbose=False)
    r3 = ecal.path_reference(stuck, path3)
    r3["channels"]["4"]["one_way_ns"] = 0.45
    ecal.compare_path(path3, r3)
    problems = vna.print_verdict(stuck, path3, None, r3)
    assert problems == ["RF4: reflects at 0.300 ns, nearer than its reference (0.450 ns)"]
    assert "NEARER than its reference" in capsys.readouterr().out
    vna.print_verdict(stuck, path3, None, None)
    assert "No reference for this cooldown yet" in capsys.readouterr().out


def test_plot_and_csv_show_the_reference(cfg, gate_rig, tmp_path):
    stuck, path = _checked(cfg, gate_rig)
    ref = ecal.path_reference(stuck, path)
    ref["channels"]["4"]["one_way_ns"] = 0.45
    ecal.compare_path(path, ref)
    fig = plots.plot_path_check(path, "SN0077", 295.0, save=tmp_path / "p.png")
    assert (tmp_path / "p.png").is_file() and fig is not None
    rows = list(csv.DictReader(open(db.write_path_csv(path, tmp_path))))
    r4 = [r for r in rows if r["channel"] == "4"][0]
    assert r4["vs_reference"] == "NEARER" and float(r4["reference_one_way_ns"]) == 0.45
