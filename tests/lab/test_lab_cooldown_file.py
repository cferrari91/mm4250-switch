"""db.load_cooldown and db.with_sweep: the real files load, every kind of mistake fails with a
plain message. Since 2026-12-12 the cooldown file only says what's connected; the sweep,
repeats, correct_sparam and pass marks come from the notebooks through db.with_sweep."""

import copy
import json

import pytest

from conftest import LAB, SWEEP, db

GOOD = json.loads((LAB / "cooldowns" / "CD05.json").read_text())


@pytest.mark.parametrize("name", ["CD05.json", "CD06.json", "example.json"])
def test_shipped_files_load(name):
    cfg = db.load_cooldown(LAB / "cooldowns" / name)
    assert cfg["_text"] == (LAB / "cooldowns" / name).read_text()
    assert not {"sweep", "repeats", "correct_sparam", "stuck_check"} & set(cfg)   # notebooks' now


def test_cd05_is_the_current_port_map():
    cfg = db.load_cooldown(LAB / "cooldowns" / "CD05.json")
    assert cfg["cooldown"] == 5 and cfg["switch_serial"] == "SN0077"
    assert cfg["ports"]["RF4"] == "resonator" and cfg["thru_channel"] == 2
    assert cfg["lines"] == {"input": "RF6", "return": "RF2", "thru": "RF3",
                            "notes": "one LNA (LNF-LNC0.3_14B s/n 5858H) on the return line"}


def test_summary_prints(capsys):
    cfg = db.load_cooldown(LAB / "cooldowns" / "CD05.json")
    db.print_cooldown(cfg)
    out = capsys.readouterr().out
    assert "RF2: thru: fridge line RF3 <- thru check" in out and "set in the notebook" in out
    db.print_cooldown(db.with_sweep(cfg, 2001, -20, **SWEEP))
    assert "510-610 MHz" in capsys.readouterr().out


def _bad(tmp_path, change):
    data = copy.deepcopy(GOOD)
    change(data)
    p = tmp_path / "bad.json"
    p.write_text(json.dumps(data))
    with pytest.raises(ValueError) as e:
        db.load_cooldown(p)
    return str(e.value)


CASES = [
    (lambda d: d.pop("ports"), "missing key(s): ports"),
    (lambda d: d.update(repeat=2), "unknown key(s): repeat"),
    (lambda d: d["ports"].update(RF7="x"), "'RF7' isn't a switch channel"),
    (lambda d: d["ports"].update(RF1=""), "RF1 needs a description"),
    (lambda d: d.update(ports={}), "at least one port"),
    (lambda d: d.update(thru_channel=7), "thru_channel must be a channel number 1-6"),
    (lambda d: (d["ports"].pop("RF2")), "thru_channel 2: RF2 isn't in ports"),
    (lambda d: d["lines"].pop("thru"), "lines.thru"),
    (lambda d: d.update(cooldown="5"), "cooldown must be a whole number"),
    (lambda d: d.update(switch_serial=""), "switch_serial must be non-empty"),
    # the old keys are refused, with where they went
    (lambda d: d.update(sweep={"start_hz": 510e6, "stop_hz": 610e6, "if_bandwidth_hz": 1000}),
     "sweep: now set in the notebooks"),
    (lambda d: d.update(repeats=2), "repeats: now set in the notebooks"),
    (lambda d: d.update(correct_sparam="S21"), "correct_sparam: now set in the notebooks"),
    (lambda d: d.update(stuck_check={"pass_db": None, "thru_pass_db": 20}),
     "stuck_check: now set in the notebooks"),
]


@pytest.mark.parametrize("change, message", CASES)
def test_each_mistake_says_what_is_wrong(tmp_path, change, message):
    assert message in _bad(tmp_path, change)


def test_all_problems_listed_at_once(tmp_path):
    msg = _bad(tmp_path, lambda d: (d.update(cooldown="5"), d.update(repeats=1)))
    assert "cooldown must be" in msg and "repeats" in msg


def test_thru_line_only_needed_with_a_thru_channel(tmp_path):
    data = copy.deepcopy(GOOD)
    data["thru_channel"] = None
    del data["lines"]["thru"]
    p = tmp_path / "nothru.json"
    p.write_text(json.dumps(data))
    assert db.load_cooldown(p)["thru_channel"] is None


def test_not_json_and_missing_file(tmp_path):
    p = tmp_path / "broken.json"
    p.write_text('{"cooldown": 5,}')
    with pytest.raises(ValueError, match="isn't valid JSON.*line 1"):
        db.load_cooldown(p)
    with pytest.raises(FileNotFoundError, match="No cooldown file"):
        db.load_cooldown(tmp_path / "nope.json")


def test_with_sweep_adds_the_notebook_settings_without_touching_the_file():
    cfg = db.load_cooldown(LAB / "cooldowns" / "CD05.json")
    run = db.with_sweep(cfg, 20001, -10, **SWEEP, repeats=3, pass_db=15)
    assert run["sweep"] == {"start_hz": 510e6, "stop_hz": 610e6, "if_bandwidth_hz": 1000.0,
                            "points": 20001, "power_dbm": -10.0, "mode": "forward"}
    assert run["repeats"] == 3 and run["correct_sparam"] == "S21"
    assert run["stuck_check"] == {"pass_db": 15, "thru_pass_db": 20}
    assert "sweep" not in cfg and run["_text"] == cfg["_text"]   # the loaded file is unchanged


def test_with_sweep_needs_the_band():
    cfg = db.load_cooldown(LAB / "cooldowns" / "CD05.json")
    with pytest.raises(TypeError, match="start_hz"):
        db.with_sweep(cfg, 2001, -20)


@pytest.mark.parametrize("points, power, extra, message", [
    (2001, 5, {}, "above the 0 dBm cap"),
    (20.5, -20, {}, "POINTS must be a whole number"),
    (1, -20, {}, "POINTS must be a whole number"),
    (2001, "-20", {}, "POWER_DBM must be a number"),
    (True, -20, {}, "POINTS must be a whole number"),
    (2001, -20, {"stop_hz": 1e6}, "need 0 < START_HZ < STOP_HZ"),
    (2001, -20, {"if_bandwidth_hz": 0}, "IFBW_HZ must be > 0"),
    (2001, -20, {"start_hz": "510 MHz"}, "START_HZ must be a number"),
    (2001, -20, {"repeats": 0}, "REPEATS must be a whole number >= 1"),
    (2001, -20, {"repeats": True}, "REPEATS must be a whole number >= 1"),
    (2001, -20, {"correct_sparam": "s21"}, "CORRECT_SPARAM must be one of"),
    (2001, -20, {"thru_pass_db": -3}, "THRU_PASS_DB must be a positive number"),
    (2001, -20, {"pass_db": 0}, "PASS_DB must be a positive number"),
])
def test_with_sweep_refuses_bad_settings(points, power, extra, message):
    cfg = db.load_cooldown(LAB / "cooldowns" / "CD05.json")
    with pytest.raises(ValueError, match=message):
        db.with_sweep(cfg, points, power, **dict(SWEEP, **extra))


def test_with_sweep_lists_every_problem_at_once():
    cfg = db.load_cooldown(LAB / "cooldowns" / "CD05.json")
    with pytest.raises(ValueError) as e:
        db.with_sweep(cfg, 1, 5, **dict(SWEEP, repeats=0))
    assert all(s in str(e.value) for s in ("POINTS", "POWER_DBM", "REPEATS"))


def test_measuring_needs_the_notebook_settings(rig):
    from conftest import vna
    cfg = db.load_cooldown(LAB / "cooldowns" / "CD05.json")
    with pytest.raises(ValueError, match="db.with_sweep"):
        vna.take(cfg, rig.vna, rig.switch, rig.fridge, channels=[4])
    assert rig.switch.moves == []
