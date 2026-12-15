"""
Run the stuck check by itself on the way down: watch one fridge thermometer and, when it has
read at or below each trigger temperature (default 50 K) several times in a row, run the
stuck check + path check once and post the result to Teams.

    auto_check.watch(read_temp, run_check, triggers_k=[50], notify=send)

read_temp() -> kelvin or None (a bad or missing reading); run_check(trigger_k, reading_k)
does the measurement and returns a one-line summary; notify(title, lines) posts somewhere
(teams.post). The loop only reads the fridge until a trigger is reached: nothing moves
before that. A failed check is reported and the watch carries on with the next trigger.
Interrupt (the stop button) ends it cleanly. Plain Python; no instruments here.
"""

import time
from datetime import datetime

VALID_K = (1.0, 400.0)      # a reading outside this is treated as bad (not counted)
CONFIRM = 3                 # readings in a row at or below a trigger before it runs
POLL_S = 60                 # seconds between fridge readings
STALE_S = 15 * 60           # no valid reading for this long: one warning (then again after a good one)


def _fmt(k):
    return "--" if k is None else f"{k:.1f} K"


def watch(read_temp, run_check, triggers_k=(50,), notify=None, sensor="?", confirm=CONFIRM,
          poll_s=POLL_S, valid_k=VALID_K, stale_s=STALE_S, sleep=time.sleep, clock=time.monotonic,
          log=print, max_polls=None):
    """
    Wait for each trigger (highest first) and run the check once at each. If the first valid
    reading is already below a trigger, that trigger runs at once (flagged "late") and any
    higher ones are skipped. Returns [(trigger_k, reading_k, summary or "FAILED: ...")].
    max_polls: stop after that many readings (tests); None = until every trigger has run.
    """
    notify = notify or (lambda title, lines=(): None)
    pending = sorted({float(t) for t in triggers_k}, reverse=True)
    if not pending:
        raise ValueError("no trigger temperatures")
    done, below, polls = [], 0, 0
    last_good = clock()
    warned = False
    first = True
    say = lambda msg: log(f"{datetime.now():%H:%M:%S}  {msg}")
    say(f"Watching {sensor} every {poll_s:g} s; stuck check at {', '.join(_fmt(t) for t in pending)} "
        f"({confirm} readings in a row). Interrupt to stop.")
    notify(f"Auto stuck check armed: {sensor}, will run at {', '.join(_fmt(t) for t in pending)}",
           [f"Started {datetime.now():%Y-%m-%d %H:%M}."])
    try:
        while pending and (max_polls is None or polls < max_polls):
            polls += 1
            try:
                k = read_temp()
            except Exception:                       # never let a fridge hiccup end the watch
                k = None
            good = k is not None and valid_k[0] <= k <= valid_k[1]
            if not good:
                if clock() - last_good > stale_s and not warned:
                    warned = True
                    say(f"no valid {sensor} reading for {stale_s / 60:.0f} min (last: {k!r})")
                    notify(f"Auto stuck check: no valid {sensor} reading for {stale_s / 60:.0f} min",
                           ["Still watching. Check the VPN / fridge connection."])
                sleep(poll_s)
                continue
            last_good, warned = clock(), False
            if first:
                first = False
                below_now = [t for t in pending if k <= t]
                if below_now:                        # started late: run the lowest one passed, now
                    late = min(below_now)
                    skipped = [t for t in below_now if t != late]
                    pending = [t for t in pending if t not in below_now] + [late]
                    pending.sort(reverse=True)
                    if skipped:
                        say(f"already below {', '.join(_fmt(t) for t in skipped)}: skipped")
                    say(f"{sensor} {_fmt(k)} is already at or below {_fmt(late)}: running now (late)")
            target = pending[0]
            below = below + 1 if k <= target else 0
            if polls % 10 == 0 or below:
                say(f"{sensor} {_fmt(k)}  (next: {_fmt(target)}, {below}/{confirm})")
            if below >= confirm:
                below = 0
                pending.pop(0)
                say(f"{sensor} {_fmt(k)}: running the stuck check for {_fmt(target)}")
                try:
                    summary = run_check(target, k)
                except Exception as e:
                    summary = f"FAILED: {type(e).__name__}: {e}"
                    say(summary)
                    notify(f"Auto stuck check at {sensor} {_fmt(k)} FAILED", [summary,
                           "The switch is left ALL_OPEN. Watch continues with the next trigger."])
                done.append((target, k, summary))
                continue                             # read again right away for the next trigger
            sleep(poll_s)
    except KeyboardInterrupt:
        say("stopped by hand")
        notify("Auto stuck check stopped by hand",
               [f"Ran {len(done)} of {len(done) + len(pending)} check(s)."])
        return done
    if not pending:
        say("every trigger done")
    return done
