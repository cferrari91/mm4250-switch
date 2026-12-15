"""teams.py: the Teams Workflows webhook post, with a fake opener (no network)."""

import importlib.util
import json
import urllib.error

import pytest

from conftest import CODE, LAB, ecal, vna
from fakes import make_gate_rig

spec = importlib.util.spec_from_file_location("lab_teams", CODE / "teams.py")
teams = importlib.util.module_from_spec(spec)
spec.loader.exec_module(teams)

URL = "https://example.invalid/workflows/secret-token"


class Opener:
    def __init__(self, status=202, error=None):
        self.status, self.error, self.sent = status, error, []

    def __call__(self, req, timeout=None):
        if self.error:
            raise self.error
        self.sent.append((req.full_url, json.loads(req.data), req.get_header("Content-type"), timeout))
        return self

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_card_is_an_adaptive_card():
    c = teams.card("title", ["a line"], [("RF4", "NOT CLOSED")])
    att = c["attachments"][0]
    assert c["type"] == "message" and att["contentType"] == "application/vnd.microsoft.card.adaptive"
    body = att["content"]["body"]
    assert body[0]["text"] == "title" and body[1]["type"] == "FactSet" and body[2]["text"] == "a line"


def test_post_sends_json_and_never_prints_the_url(capsys):
    op = Opener()
    assert teams.post(URL, "hello", opener=op) is True
    url, payload, ctype, timeout = op.sent[0]
    assert url == URL and ctype == "application/json" and timeout == teams.TIMEOUT_S
    assert payload["attachments"][0]["content"]["body"][0]["text"] == "hello"
    assert "secret-token" not in capsys.readouterr().out


@pytest.mark.parametrize("op", [
    Opener(error=urllib.error.URLError("no network")),
    Opener(error=urllib.error.HTTPError(URL, 400, "Bad Request", {}, None)),
    Opener(error=TimeoutError()),
    Opener(status=500),
])
def test_a_failed_post_warns_and_returns_false(op, capsys):
    assert teams.post(URL, "x", opener=op) is False
    out = capsys.readouterr().out
    assert "NOT sent" in out and "secret-token" not in out


def test_no_url_sends_nothing(capsys):
    assert teams.post(None, "x", opener=Opener(error=AssertionError("must not be called"))) is False
    assert "no webhook" in capsys.readouterr().out


def test_webhook_url_from_env_then_file(tmp_path, monkeypatch):
    monkeypatch.delenv(teams.WEBHOOK_ENV, raising=False)
    f = tmp_path / "teams_webhook.txt"
    assert teams.webhook_url(f) is None
    f.write_text("\n  https://from-file  \n")
    assert teams.webhook_url(f) == "https://from-file"
    monkeypatch.setenv(teams.WEBHOOK_ENV, "https://from-env")
    assert teams.webhook_url(f) == "https://from-env"


def test_stuck_check_message_names_the_bad_channel(cfg):
    s = cfg["sweep"]
    rig = make_gate_rig(s["start_hz"], s["stop_hz"], s["points"])
    rig.switch.dead = {16}
    stuck = vna.stuck_check(cfg, rig.vna, rig.switch, rig.fridge)
    path = ecal.path_check(stuck, verbose=False)
    title, facts, lines = teams.stuck_check_message(stuck, path, cfg, folder="E:/x")
    assert "SN0077" in title and "PROBLEM: RF4" in title and "58 mK" in title
    assert dict(facts)[path[4]["label"]].startswith("NOT CLOSED")
    assert any("E:/x" in ln for ln in lines)
    rig.switch.dead = set()
    healthy = vna.stuck_check(cfg, rig.vna, rig.switch, rig.fridge)
    t2, _, _ = teams.stuck_check_message(healthy, ecal.path_check(healthy, verbose=False), cfg)
    assert t2.endswith("all channels OK")
    op = Opener()
    assert teams.post_stuck_check(URL, stuck, path, cfg, opener=op) is True
    assert "PROBLEM: RF4" in op.sent[0][1]["attachments"][0]["content"]["body"][0]["text"]


def test_stuck_check_message_names_a_channel_nearer_than_its_reference(cfg):
    s = cfg["sweep"]
    rig = make_gate_rig(s["start_hz"], s["stop_hz"], s["points"])
    stuck = vna.stuck_check(cfg, rig.vna, rig.switch, rig.fridge)
    path = ecal.path_check(stuck, verbose=False)
    ref = ecal.path_reference(stuck, path)
    ref["channels"]["4"]["one_way_ns"] = 0.45
    ref["channels"]["1"]["one_way_ns"] = 0.27
    ecal.compare_path(path, ref)
    title, facts, _ = teams.stuck_check_message(stuck, path, cfg)
    assert "PROBLEM: RF4" in title and "RF1" not in title
    assert dict(facts)[path[4]["label"]].startswith("NEARER than its reference (0.45 ns)")
    assert "changed: reaches a load" in dict(facts)[path[1]["label"]]
