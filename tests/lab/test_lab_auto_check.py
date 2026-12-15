"""auto_check.watch: wait for a fridge thermometer to pass each trigger, then run the check once."""

import importlib.util

import pytest

from conftest import CODE, LAB

spec = importlib.util.spec_from_file_location("lab_auto_check", CODE / "auto_check.py")
auto_check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(auto_check)


class Rig:
    """Readings in order (then the last one forever), a fake clock that sleep advances."""

    def __init__(self, readings, fail=False):
        self.readings, self.i, self.t = list(readings), 0, 0.0
        self.runs, self.notes, self.fail = [], [], fail

    def read(self):
        k = self.readings[min(self.i, len(self.readings) - 1)]
        self.i += 1
        if isinstance(k, Exception):
            raise k
        return k

    def run(self, trig, k):
        self.runs.append((trig, k, self.i))
        if self.fail:
            raise RuntimeError("VNA gone")
        return "all OK"

    def notify(self, title, lines=()):
        self.notes.append(title)

    def sleep(self, s):
        self.t += s

    def watch(self, triggers=(50,), **kw):
        kw.setdefault("max_polls", 200)
        return auto_check.watch(self.read, self.run, triggers, notify=self.notify, sensor="CFP",
                                poll_s=60, sleep=self.sleep, clock=lambda: self.t,
                                log=lambda m: None, **kw)


def test_runs_once_after_three_readings_below():
    r = Rig([80, 70, 60, 52, 50, 49, 48, 47, 46])
    done = r.watch()
    assert r.runs == [(50.0, 48, 7)]                  # 50, 49, 48: three in a row
    assert done == [(50.0, 48, "all OK")]
    assert r.notes[0].startswith("Auto stuck check armed")


def test_a_single_bad_reading_does_not_trigger():
    r = Rig([80, 30, 80, 0.01, 1e6, None, 80, 79, 49, 48, 47])
    r.watch()
    assert r.runs == [(50.0, 47, 11)]                 # the 30 K blip reset; junk/None not counted


def test_a_read_error_is_just_a_missing_reading():
    r = Rig([80, ConnectionError("vpn"), 49, 48, 47])
    r.watch()
    assert len(r.runs) == 1


def test_several_triggers_highest_first():
    r = Rig([90, 70, 69, 68, 60, 50, 49, 48, 47])
    done = r.watch(triggers=[50, 70])
    assert [d[0] for d in done] == [70.0, 50.0]


def test_started_late_runs_now_and_skips_higher_ones():
    r = Rig([40, 40, 40, 39])
    done = r.watch(triggers=[70, 50])
    assert [d[0] for d in done] == [50.0]             # 70 skipped, 50 run (late)


def test_a_failed_check_is_reported_and_the_watch_goes_on():
    r = Rig([60, 70, 69, 68, 50, 49, 48], fail=True)
    done = r.watch(triggers=[70, 50])
    assert [d[0] for d in done] == [70.0, 50.0]
    assert all(d[2].startswith("FAILED: RuntimeError") for d in done)
    assert sum("FAILED" in n for n in r.notes) == 2


def test_no_reading_for_15_minutes_warns_once():
    r = Rig([80] + [None] * 40)
    r.watch(max_polls=40)
    assert sum("no valid CFP reading" in n for n in r.notes) == 1
    assert r.runs == []


def test_interrupt_stops_cleanly():
    r = Rig([80] * 10)

    def stop(s):
        raise KeyboardInterrupt
    done = auto_check.watch(r.read, r.run, [50], notify=r.notify, sleep=stop, log=lambda m: None)
    assert done == [] and r.notes[-1] == "Auto stuck check stopped by hand"


def test_needs_a_trigger():
    with pytest.raises(ValueError):
        auto_check.watch(lambda: 80, lambda t, k: "", [])
