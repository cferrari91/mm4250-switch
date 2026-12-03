"""
The e-cal: the same steps as ecal_steps.ipynb (the framework's Users/Charlie_Ferrari/), as
functions for a take from db.load_take. numpy only; never touches instruments or databases.

    take   = db.load_take(take_id, DB)
    result = ecal.correct_take(take)     # steps 2-5, NIST 295K or 3K picked from the take's temperature
    ecal.drift(take)                     # step 8a: did the chain move during the take?

Lab 5's 3-term model: everything between the VNA and the switch (cables, circulator,
attenuators, LNA) is one error box,

    Gm = e00 + e01e10 Ga / (1 - e11 Ga)  ->  Gm = e00 + (Ga Gm) e11 - Ga delta,  delta = e00 e11 - e01e10

Gm is the raw reading (S21 in the fridge, S11 on the bench), Ga the reflection at RF n's
connector. The switch's own open (ALL_OPEN), short and load, with NIST's definitions for
port n, give one 3x3 per frequency (same as scikit-rf's OnePort).

Limits: the definitions are NIST's switch (SN0031), not ours; they exist for 295 K and 3 K
(good to 25 mK), nothing in between; below FMIN_HZ the 3 standards look too alike.
"""

import re
from pathlib import Path

import numpy as np

STANDARD_STATES = {"open": "ALL_OPEN", "short": "INTERNAL_SHORT", "load": "INTERNAL_LOAD"}
SPARAMS = ("S11", "S12", "S21", "S22")
FMIN_HZ = 100e6                              # below this the 3 standards look too alike, so it gets dropped
PERFECT_VALUES = {"open": 1 + 0j, "short": -1 + 0j, "load": 0j}   # lab 5's -1, +1, 0 (drift, gate test)

# where load_definitions looks for "3K"/"295K", here and in every folder above ({T}: "3K", {t}: "3k")
DEFINITIONS_CANDIDATES = (
    "ideals_{T}",                                                   # a copy beside the code (DAQ)
    "nist_MM4250_calibration_data_2025/tier2_scikitrf_caldata/tier2_{t}1",
)
DEFINITION_FILES = ("port{port}_{std}_tier2.s1p", "ideal_port{port}_{std}.s1p")   # NIST's tier-2 / end-user names

_FREQ_UNITS = {"HZ": 1.0, "KHZ": 1e3, "MHZ": 1e6, "GHZ": 1e9}
_TOUCHSTONE_ORDER = {1: ("S11",), 2: ("S11", "S21", "S12", "S22")}   # column order


# step 1: read the raw files
def read_touchstone(path):
    """
    Any .s1p or .s2p -> (freq_hz, {"S11": ..., "S21": ..., ...}). RI, MA or DB, any frequency
    unit, numbers may wrap across lines. All-NaN columns (a forward sweep's S12/S22) are
    left out.
    """
    path = Path(path)
    m = re.search(r"\.s([12])p$", path.name.lower())
    if m is None:
        raise ValueError(f"{path.name}: only .s1p and .s2p files")
    names = _TOUCHSTONE_ORDER[int(m.group(1))]
    scale, fmt, numbers = 1e9, "MA", []          # touchstone defaults: GHz, MA
    for line in path.read_text().splitlines():
        line = line.split("!")[0].strip()
        if not line:
            continue
        if line.startswith("#"):
            for field in line[1:].upper().split():
                if field in _FREQ_UNITS:
                    scale = _FREQ_UNITS[field]
                elif field in ("RI", "MA", "DB"):
                    fmt = field
            continue
        numbers += [float(x) for x in line.split()]
    width = 1 + 2 * len(names)
    if not numbers or len(numbers) % width:
        raise ValueError(f"{path.name}: {len(numbers)} numbers isn't a whole number of "
                         f"{width}-number rows")
    a = np.array(numbers).reshape(-1, width)
    data = {}
    for i, s in enumerate(names):
        x, y = a[:, 1 + 2 * i], a[:, 2 + 2 * i]
        if fmt == "RI":
            data[s] = x + 1j * y
        else:
            mag = x if fmt == "MA" else 10 ** (x / 20)
            data[s] = mag * np.exp(1j * np.deg2rad(y))
    data = {s: v for s, v in data.items() if not np.all(np.isnan(v))}
    return a[:, 0] * scale, data


# step 2: average the standards
def average_standards(block, roles, sparam):
    """One repeat's {"open", "short", "load"} on `sparam`, averaged over `roles` ("before", "after")."""
    return {std: np.mean([block[role][state]["data"][sparam] for role in roles], axis=0)
            for std, state in STANDARD_STATES.items()}


# step 3: which of nist's sets fits a temperature
def pick_definitions(temperature):
    """
    "295K" or "3K" for a temperature (kelvin, or a label like "295K" / "10mK"): 295K from
    250 K up, 3K at 4.5 K and below. In between nothing fits: a warning and None (so
    correct_take saves raw only). No reading (None) -> None.
    """
    if temperature is None:
        return None
    if isinstance(temperature, str):
        m = re.fullmatch(r"\s*(\d+(?:\.\d*)?)\s*(mK|K|mk|k)\s*", temperature)
        if m is None:
            raise ValueError(f"can't read a temperature from {temperature!r} (want e.g. '295K', '10mK')")
        kelvin = float(m.group(1)) * (1e-3 if m.group(2).lower() == "mk" else 1.0)
    else:
        kelvin = float(temperature)
    if kelvin >= 250:
        return "295K"
    if kelvin <= 4.5:
        return "3K"
    print(f"[WARNING] {kelvin:.3g} K: NIST's definitions exist for 295 K and 3 K (3 K holds "
          "to 25 mK) only, so none are picked automatically here.")
    return None


# step 3: load nist's open/short/load for each port and put them on our frequencies
def load_definitions(definitions, channels, freq, start=None):
    """
    definitions: "3K" / "295K" or a folder. "3K" is looked for beside the code (start, default
    here) and in every folder above: ideals_3K/ on the DAQ (a copy of NIST's tier2_3k1),
    NIST's own folder on the laptop. Real and imaginary parts are interpolated separately,
    like scikit-rf; data outside a file's range is an error.
    Returns ({ch: {"open", "short", "load"}}, label, folder).
    """
    name = str(definitions).strip()
    if name.upper() in ("3K", "295K"):
        t = name.lower()
        start = Path(start) if start is not None else Path(__file__).resolve().parent
        cands = [up / c.format(t=t, T=t.upper()) for up in [start, *start.parents] for c in DEFINITIONS_CANDIDATES]
        found = [c for c in cands if any((c / f.format(port=1, std="open")).is_file() for f in DEFINITION_FILES)]
        if not found:
            raise FileNotFoundError(f"No {definitions} definitions at or above {start}. Copy NIST's "
                                    f"tier2_scikitrf_caldata/tier2_{t}1 beside the code as ideals_{t.upper()}/.")
        label, folder = f"NIST {t.upper()}", found[0]            # the nearest one wins
    elif re.fullmatch(r"\d+(\.\d*)?[kK]", name) and not Path(definitions).is_dir():
        raise ValueError(f"NIST definitions exist for 3K and 295K only, not {definitions!r}")
    else:
        label, folder = Path(definitions).name, Path(definitions)
    defs = {}
    for ch in channels:
        defs[ch] = {}
        for std in STANDARD_STATES:
            path = next((folder / f.format(port=ch, std=std) for f in DEFINITION_FILES
                         if (folder / f.format(port=ch, std=std)).is_file()), None)
            if path is None:
                raise FileNotFoundError(f"No port{ch} {std} definition in {folder}")
            fd, data = read_touchstone(path)
            g = data["S11"]
            if freq.min() < fd.min() * (1 - 1e-9) or freq.max() > fd.max() * (1 + 1e-9):
                raise ValueError(f"{path.name} covers {fd.min() / 1e9:g}-{fd.max() / 1e9:g} GHz; "
                                 f"data spans {freq.min() / 1e9:g}-{freq.max() / 1e9:g} GHz")
            defs[ch][std] = np.interp(freq, fd, g.real) + 1j * np.interp(freq, fd, g.imag)   # real and imag separately
    return defs, label, folder


# step 4: solve for the 3 error terms at every frequency (lab 5's 3x3)
def solve_error_terms(measured, ideal):
    """
    measured, ideal: {"open", "short", "load"} on one frequency axis. Returns {"e00", "e11",
    "delta", "e01e10", "cond"} (cond: each frequency's condition number; large = the
    standards nearly coincide there).
    """
    Gm = np.stack([np.asarray(measured[s], complex) for s in STANDARD_STATES], axis=1)   # what we measured, (freq, 3)
    Ga = np.stack([np.asarray(ideal[s], complex) for s in STANDARD_STATES], axis=1)      # what the definitions say they are
    A = np.stack([np.ones_like(Gm), Ga * Gm, -Ga], axis=2)                               # the 3x3 matrix, one per freq
    e00, e11, delta = np.linalg.solve(A, Gm[..., None])[..., 0].T
    return {"e00": e00, "e11": e11, "delta": delta, "e01e10": e00 * e11 - delta,
            "cond": np.linalg.cond(A)}


# step 5: undo the error box -> reflection at the RF connector
def apply_correction(terms, gm):
    """Ga = (Gm - e00) / (Gm e11 - delta)."""
    gm = np.asarray(gm, complex)
    return (gm - terms["e00"]) / (gm * terms["e11"] - terms["delta"])


# steps 4-5 for every channel
def correct_channels(measured, raw, defs, keep):
    """
    measured: the averaged standards (step 2); raw: {ch: Gm}; defs: load_definitions' {ch: ...}.
    Returns ({ch: corrected}, {ch: raw}, {ch: terms}), each cropped to `keep`.
    """
    corrected, raws, terms_out = {}, {}, {}
    for ch, gm in sorted(raw.items()):
        terms = solve_error_terms(measured, defs[ch])
        corrected[ch] = apply_correction(terms, gm)[keep]
        raws[ch] = np.asarray(gm)[keep]
        terms_out[ch] = {k: v[keep] for k, v in terms.items()}
    return corrected, raws, terms_out


# steps 2-5 for a take
def correct_take(take, definitions=None, sparam=None, fmin=FMIN_HZ, start=None):
    """
    Correct every channel of every repeat of a take, each repeat with the mean of its
    before and after standards (cancels drift that's linear in time).

    definitions: "295K" / "3K", a folder, or None = from the take's temperature
    (pick_definitions). If none fits, nothing is corrected: prints why, returns None
    (the raw runs are already saved). The result's "chosen" is "auto" or "by hand".
    sparam: the raw trace; None = the cooldown file's correct_sparam.

    Returns {"take_id", "freq", "sparam", "definitions", "chosen", "definitions_dir",
    "corrected": [{ch: G}, ...] per repeat, "raw", "terms", "sources" (raw run ids used),
    "fmin_hz", "ports"}.
    """
    chosen = "by hand" if definitions is not None else "auto"
    if definitions is None:
        definitions = pick_definitions(take["temp_k"])
        if definitions is None:
            why = ("No fridge temperature for this take" if take["temp_k"] is None else
                   f"The take started at {take['temp_k']:.3g} K, where neither NIST set fits")
            print(f"[WARNING] {why}, so no definitions were picked and NOTHING WAS CORRECTED. "
                  "The raw runs are saved. To correct anyway, set CORRECT_WITH = \"295K\" "
                  "or \"3K\" in Recall (saved as chosen by hand).")
            return None
    sparam = sparam or take["cfg"]["correct_sparam"]
    if sparam not in SPARAMS:
        raise ValueError(f"sparam must be one of {SPARAMS}, got {sparam!r}")
    freq = take["freq"]
    keep = freq >= fmin

    # step 2: average the standards, each repeat's before and after sets
    measured, std_ids = [], []
    for block in take["repeats"]:
        roles = [r for r in ("before", "after") if len(block[r]) == len(STANDARD_STATES)]
        if not roles:
            raise LookupError("a repeat of this take has no complete set of standards")
        measured.append(average_standards(block, roles, sparam))
        std_ids.append([block[r][s]["run_id"] for r in roles for s in STANDARD_STATES.values()])

    # step 3: nist's definitions for every channel in the take
    channels = sorted({ch for block in take["repeats"] for ch in block["ports"]})
    defs, label, folder = load_definitions(definitions, channels, freq, start)

    # steps 4-5: each repeat with its own standards
    corrected, raw, terms, sources = [], [], [], []
    for block, meas, ids in zip(take["repeats"], measured, std_ids):
        gm = {ch: run["data"][sparam] for ch, run in block["ports"].items()}
        c, rw, tm = correct_channels(meas, gm, defs, keep)
        corrected.append(c)
        raw.append(rw)
        terms.append(tm)
        sources.append({ch: [run["run_id"]] + ids for ch, run in sorted(block["ports"].items())})
    return {"take_id": take["take_id"], "freq": freq[keep], "sparam": sparam,
            "definitions": label, "chosen": chosen, "definitions_dir": str(folder),
            "corrected": corrected, "raw": raw, "terms": terms, "sources": sources,
            "fmin_hz": fmin,
            "ports": {ch: take["cfg"]["ports"].get(f"RF{ch}") for ch in take["channels"]}}


# step 8a: drift
def drift(take, sparam=None, fmin=FMIN_HZ, verbose=True):
    """
    How far the standards moved between the before and after sets of each repeat, in
    reflection units at the switch: the before set as a perfect cal (-1, +1, 0), how far
    the after set reads from perfect. NIST's repeatability is a few 1e-2; well above that
    the chain (usually the LNA) drifted: take it again, quicker.
    Returns {"freq", "repeats": [{"open": |dG|, ...}, ...]}.
    """
    sparam = sparam or take["cfg"]["correct_sparam"]
    freq = take["freq"]
    keep = freq >= fmin
    perfect = {s: np.full(len(freq), v) for s, v in PERFECT_VALUES.items()}
    out = []
    for k, block in enumerate(take["repeats"], 1):
        if len(block["after"]) < len(STANDARD_STATES) or len(block["before"]) < len(STANDARD_STATES):
            continue
        before = average_standards(block, ["before"], sparam)
        after = average_standards(block, ["after"], sparam)
        terms = solve_error_terms(before, perfect)
        d = {s: np.abs(apply_correction(terms, after[s]) - perfect[s])[keep] for s in STANDARD_STATES}
        out.append(d)
        if verbose:
            parts = ", ".join(f"{s} median {np.median(v):.2g} / max {np.max(v):.2g}"
                              for s, v in d.items())
            print(f"repeat {k} drift ({sparam}): {parts}  <- compare with NIST's few 1e-2")
    return {"freq": freq[keep], "repeats": out}


# gate test (vna.hv_test): where each gate combination reflects
def hv_positions(result, definitions=None, fmin=FMIN_HZ, start=None, verbose=True):
    """
    Correct every closed position of a gate test two ways, with the test's own standards
    (every ALL_OPEN averaged; short and load before and after averaged):

      "inside":  perfect open/short/load at the switch's internal standards. Needs no NIST
                 definitions. The delay is measured from the internal standards (~the
                 contacts); /2 is one way. Warm SN0077 (2026-09-25): internal open 0.154 ns
                 from RFC, each RF connector 0.401 ns from RFC, so a connector is ~0.25 ns
                 one way past the internal standards.
      "connector": NIST's definitions for that channel's port (definitions "3K"/"295K",
                 None = from the temperature; skipped if none fits). Delay from the RF
                 connector: ~0 = at it, negative = inside the switch.

    Returns {step: {"label", "freq", "inside", "connector" (or None), "mag_db", "delay_in_ns",
    "delay_conn_ns"}}; prints a table if verbose.
    """
    rows = result["rows"]
    freq = np.asarray(result["freq"], float)
    keep = freq >= fmin
    f = freq[keep]
    # round trip delay from the phase slope (ns): + = past the plane, - = before it
    delay_ns = lambda g: float(-np.polyfit(f, np.unwrap(np.angle(g)), 1)[0] / (2 * np.pi) * 1e9)

    # step 2: average the standards (every ALL_OPEN, every short, every load)
    pick = lambda pos: [r["s21"] for r in rows if r["position"] == pos]
    meas = {"open": np.mean(pick("ALL_OPEN"), axis=0), "short": np.mean(pick("INTERNAL_SHORT"), axis=0),
            "load": np.mean(pick("INTERNAL_LOAD"), axis=0)}
    meas = {k: v[keep] for k, v in meas.items()}

    # step 4 with lab 5's -1, +1, 0: plane at the internal standards
    perfect = {k: np.full(f.size, v, complex) for k, v in PERFECT_VALUES.items()}
    t_in = solve_error_terms(meas, perfect)

    # steps 3-4 with nist's definitions: plane at each channel's connector (skipped if none fit)
    if definitions is None:
        definitions = pick_definitions(result.get("temp_k"))
    folder, t_conn = None, {}
    if definitions is not None:
        channels = sorted({r["hv_channel"] for r in rows if r.get("hv_channel") is not None
                           and r["position"] not in STANDARD_STATES.values()})
        try:
            defs, _, folder = load_definitions(definitions, channels, f, start)
        except FileNotFoundError as e:             # the measurement is already saved: just skip NIST
            print(f"[warning] no 'from connector' column: {e}")
        else:
            t_conn = {ch: solve_error_terms(meas, defs[ch]) for ch in channels}

    # step 5 for every closed position
    out = {}
    for r in rows:
        if r["position"] in STANDARD_STATES.values():
            continue
        ch = r.get("hv_channel")
        gm = np.asarray(r["s21"])[keep]
        g_in = apply_correction(t_in, gm)
        g_conn = apply_correction(t_conn[ch], gm) if ch in t_conn else None
        out[r["step"]] = {"label": r["label"], "role": r.get("hv_role"), "freq": f, "inside": g_in,
                          "connector": g_conn, "mag_db": float(np.median(20 * np.log10(np.abs(g_in)))),
                          "delay_in_ns": delay_ns(g_in),
                          "delay_conn_ns": None if g_conn is None else delay_ns(g_conn)}
    if verbose:
        print(f"Correction: perfect standards at the internal standards"
              + (f"; NIST {definitions} at each port's connector" if folder else "; no NIST set fits"))
        print(f"{'step':>4} {'position':>28} {'|G| dB':>7} {'from internal stds (ns)':>24} "
              f"{'from connector (ns)':>22}")
        print(f"{'':>4} {'':>28} {'':>7} {'round trip':>12}{'one way':>12} {'round trip':>11}{'one way':>11}")
        for step, v in out.items():
            c = ("" if v["delay_conn_ns"] is None else
                 f"{v['delay_conn_ns']:+11.3f}{v['delay_conn_ns'] / 2:+11.3f}")
            print(f"{step:>4} {v['label']:>28} {v['mag_db']:7.2f} {v['delay_in_ns']:+12.3f}"
                  f"{v['delay_in_ns'] / 2:+12.3f} {c}")
        print("ALL_OPEN rows sit at ~0 from the internal standards. Only meaningful for |G| near 0 dB "
              "(a load's phase is mostly noise).")
    return out


# ---------------------------------------------------------------------------
# Path check (stuck check): does each closed channel's path reach its connector?
# ---------------------------------------------------------------------------
#
# The stuck check's contrast only shows that a position differs from ALL_OPEN: one gate
# closing is enough. SN0077's RF4 passed it on 11/11 and 11/24 while its path stopped
# inside the switch (Menlo's diagram: RF4 = uD2 + uD8 + uD10 + uD19; uD10 or uD19 didn't
# close). This checks the whole path, from the stuck check's own data (no extra moves):
# the switch's internal open/short/load as perfect standards put the plane at the internal
# standards (no NIST definitions, so it works at any temperature), and then for each
# channel
#   * a weak reflection (below matched_db): the path reaches a load. A path that stops
#     inside the switch is an open there, ~0 dB, so it can't look matched.
#   * a strong one: where it comes from, one way from the internal standards. The RF
#     connectors are ~0.25 ns out (warm 2026-09-25: 0.247 ns on all 6; NIST's SN0031
#     definitions: 0.25 ns). At 58 mK (2026-11-24): RF1 short 0.29 ns, RF6 0.27 ns,
#     RF2 1.5 ns (up the thru line); RF4 0.13 ns (11/11: same). Before min_ns: the path
#     stops inside the switch.

PATH_CONNECTOR_NS = 0.25     # one way, internal standards -> each RF connector
PATH_MIN_NS = 0.20           # a strong reflection nearer than this is inside the switch
PATH_MATCHED_DB = -15.0      # |G| below this: the path reaches a load (an open inside is ~0 dB)


def group_delay_ns(freq, g, window=None):
    """
    Round-trip delay (ns) of a reflection from its phase slope: the median of straight-line
    fits over pieces of the band (each `window` points, default a fifth of them, half
    overlapping), so a resonance in part of the band can't pull it down. (Simulated: a
    resonance only ever reads further out; one fit over the whole band can read ~0 ns for a
    deep warm dip.) On the 11/11 and 11/24 stuck checks it agrees with the whole-band fit to
    0.01 ns. + = past the plane.
    """
    freq = np.asarray(freq, float)
    ph = np.unwrap(np.angle(np.asarray(g, complex)))
    n = freq.size
    window = window or max(5, n // 5)
    if n < window:
        window = n
    slopes = [np.polyfit(freq[i:i + window], ph[i:i + window], 1)[0]
              for i in range(0, n - window + 1, max(1, window // 2))]
    return float(-np.median(slopes) / (2 * np.pi) * 1e9)


def path_check(result, min_ns=None, matched_db=None, fmin=FMIN_HZ, verbose=True):
    """
    For every closed RF channel in a stuck check (vna.stuck_check): does its path reach
    its connector? Uses the check's own internal standards (every ALL_OPEN, every short,
    every load, averaged) as perfect ones, so no NIST set is needed.

    Returns {ch: {"label", "freq", "gamma" (at the internal standards), "mag_db",
    "one_way_ns" (None if matched), "verdict": "matched" / "at connector" / "INSIDE"}}.
    "INSIDE" = the path stops inside the switch (a gate on it didn't close). Prints a table
    if verbose.
    """
    min_ns = PATH_MIN_NS if min_ns is None else min_ns
    matched_db = PATH_MATCHED_DB if matched_db is None else matched_db
    rows = result["rows"]
    freq = np.asarray(result["freq"], float)
    keep = freq >= fmin
    f = freq[keep]

    pick = lambda pos: [np.asarray(r["s21"])[keep] for r in rows if r["position"] == pos]
    if not all(pick(state) for state in STANDARD_STATES.values()):
        raise LookupError("the path check needs ALL_OPEN, INTERNAL_SHORT and INTERNAL_LOAD in the check")
    meas = {std: np.mean(pick(state), axis=0) for std, state in STANDARD_STATES.items()}
    perfect = {k: np.full(f.size, v, complex) for k, v in PERFECT_VALUES.items()}
    terms = solve_error_terms(meas, perfect)

    out = {}
    for r in rows:
        ch = r["position"]
        if isinstance(ch, str):                   # ALL_OPEN and the internal standards
            continue
        g = apply_correction(terms, np.asarray(r["s21"])[keep])
        mag_db = float(np.median(20 * np.log10(np.maximum(np.abs(g), 1e-30))))
        if mag_db < matched_db:
            one_way, verdict = None, "matched"
        else:
            one_way = group_delay_ns(f, g) / 2
            verdict = "at connector" if one_way >= min_ns else "INSIDE"
        if ch in out:                             # a channel measured twice: keep the worse
            if out[ch]["verdict"] == "INSIDE":
                continue
        out[ch] = {"label": r["label"], "freq": f, "gamma": g, "mag_db": mag_db,
                   "one_way_ns": one_way, "verdict": verdict}

    if verbose:
        print(f"Path check: does each channel reach its connector? (connector ~{PATH_CONNECTOR_NS:.2f} ns "
              f"one way from the internal standards; inside if a strong reflection is nearer than "
              f"{min_ns:.2f} ns; matched below {matched_db:g} dB)")
        for ch, v in sorted(out.items()):
            where = ("reaches a load" if v["verdict"] == "matched" else
                     f"reflects {v['one_way_ns']:+.3f} ns out")
            say = {"matched": "OK", "at connector": "OK",
                   "INSIDE": "NOT CLOSED: the path stops inside the switch"}[v["verdict"]]
            print(f"  {v['label']:>44}  |G| {v['mag_db']:6.1f} dB  {where:>22}  {say}")
        bad = [f"RF{ch}" for ch, v in sorted(out.items()) if v["verdict"] == "INSIDE"]
        if bad:
            print(f"\nNOT CLOSED: {', '.join(bad)}. Stop switching it cold and tell Charlie.")
        else:
            print("\nEvery channel reaches its connector (or a load).")
    return out
