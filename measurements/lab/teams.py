"""
Post a stuck check's result to Microsoft Teams, through a Teams Workflows webhook.

One-time setup (Teams, no code): open Workflows, pick "Send webhook alerts to a chat" (or
"... to a channel"), choose where it posts, Save, copy the webhook URL. Then put the URL in
`teams_webhook.txt` beside this file (one line; git ignores it), or in the environment
variable TEAMS_WEBHOOK_URL. Anyone with the URL can post there: never commit or print it.

    url = teams.webhook_url()                  # None if not set up (then nothing is sent)
    teams.post(url, "hello from the DAQ")      # first test: does it arrive?
    teams.post_stuck_check(url, stuck, path, cfg, folder)

Posting never raises: a failure (no network, bad URL, Teams down) prints a warning and
returns False, so a measurement is never stopped by Teams. Standard library only.
Messages appear from the Workflows bot (Teams doesn't allow a custom name or icon).
"""

import json
import os
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

WEBHOOK_FILE = Path(__file__).resolve().parent / "teams_webhook.txt"
WEBHOOK_ENV = "TEAMS_WEBHOOK_URL"
TIMEOUT_S = 20


def webhook_url(path=None):
    """The webhook URL: $TEAMS_WEBHOOK_URL, else the first line of `path` (default
    teams_webhook.txt beside this file). None if neither is set."""
    url = os.environ.get(WEBHOOK_ENV, "").strip()
    if url:
        return url
    path = Path(path) if path is not None else WEBHOOK_FILE
    if path.is_file():
        lines = [ln.strip() for ln in path.read_text().splitlines() if ln.strip()]
        if lines:
            return lines[0]
    return None


def card(title, lines=(), facts=None):
    """The JSON Teams' webhook takes: one Adaptive Card with a bold title, optional
    facts (name: value rows) and lines of text."""
    body = [{"type": "TextBlock", "text": title, "weight": "Bolder", "size": "Medium", "wrap": True}]
    if facts:
        body.append({"type": "FactSet", "facts": [{"title": str(k), "value": str(v)} for k, v in facts]})
    body += [{"type": "TextBlock", "text": str(t), "wrap": True, "isSubtle": True} for t in lines]
    return {"type": "message", "attachments": [{
        "contentType": "application/vnd.microsoft.card.adaptive",
        "content": {"$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
                    "type": "AdaptiveCard", "version": "1.4", "body": body}}]}


def post(url, title, lines=(), facts=None, opener=urllib.request.urlopen):
    """Send one card. True if Teams accepted it; otherwise a warning and False (never
    raises, never prints the URL). No URL: says so and returns False."""
    if not url:
        print("[teams] not sent: no webhook (teams_webhook.txt beside teams.py, or "
              f"${WEBHOOK_ENV}); see teams.py for the setup")
        return False
    data = json.dumps(card(title, lines, facts)).encode()
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"},
                                 method="POST")
    try:
        with opener(req, timeout=TIMEOUT_S) as resp:
            status = getattr(resp, "status", 200)
        if 200 <= status < 300:
            print("[teams] sent")
            return True
        print(f"[teams] NOT sent: Teams answered HTTP {status}")
    except urllib.error.HTTPError as e:
        print(f"[teams] NOT sent: Teams answered HTTP {e.code} {e.reason}")
    except urllib.error.URLError as e:
        print(f"[teams] NOT sent: couldn't reach Teams ({e.reason})")
    except Exception as e:                       # anything else: never stop the measurement
        print(f"[teams] NOT sent: {type(e).__name__}")
    return False


def stuck_check_message(stuck, path, cfg, folder=None, flags=(), temp_text=None):
    """(title, facts, lines) for a stuck check + path check (ecal.path_check). temp_text
    replaces the mixing-plate reading in the title (e.g. "CFP 49.8 K" on the way down)."""
    bad = [f"RF{ch}" for ch, v in sorted(path.items()) if v["verdict"] == "INSIDE"]
    t = stuck.get("temp_k")
    temp = "no temperature reading" if t is None else (f"{t:.1f} K" if t >= 1 else f"{t * 1e3:.0f} mK")
    temp = temp_text or temp
    head = f"{cfg['switch_serial']} stuck check, cooldown {cfg['cooldown']}, {temp}: "
    if bad or flags:
        title = head + "PROBLEM: " + ", ".join(bad + (["stuck-check flags"] if flags else []))
    else:
        title = head + "all channels OK"
    say = {"matched": "OK, reaches a load", "at connector": "OK", "INSIDE": "NOT CLOSED (stops inside the switch)"}
    facts = []
    for ch, v in sorted(path.items()):
        where = "" if v["one_way_ns"] is None else f", {v['one_way_ns']:.2f} ns"
        facts.append((v["label"], f"{say[v['verdict']]}{where}"))
    lines = [f"Check {stuck.get('check_id', '?')}, sent {datetime.now():%Y-%m-%d %H:%M}."]
    lines += [f"Stuck-check flag: {f}" for f in flags]
    if folder:
        lines.append(f"Files: {folder}")
    return title, facts, lines


def post_stuck_check(url, stuck, path, cfg, folder=None, flags=(), temp_text=None,
                     opener=urllib.request.urlopen):
    """Post a stuck check + path check result. True if sent."""
    title, facts, lines = stuck_check_message(stuck, path, cfg, folder, flags, temp_text)
    return post(url, title, lines, facts, opener=opener)
