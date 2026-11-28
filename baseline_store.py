"""Persist the passive RF baseline for each receiver and scan range."""

import json
import hashlib
import math
import os
from pathlib import Path
import re
import tempfile

from baseline import Baseline


def profile_path(low, high, serial):
    state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    if serial and re.fullmatch(r"[a-fA-F0-9]+", serial):
        receiver = serial
    elif serial:
        receiver = "device-" + hashlib.sha256(serial.encode("utf-8")).hexdigest()[:12]
    else:
        receiver = "default"
    return state / "rf-spectrum" / "baselines" / f"{receiver}-{low}-{high}.json"


def load_baseline(path):
    baseline = Baseline()
    try:
        with path.open(encoding="utf-8") as source:
            profile = json.load(source)
        if profile["version"] != 1 or type(profile["sweeps"]) is not int:
            return baseline
        bins = {}
        for hz, mean, variance, count in profile["bins"]:
            if (math.isfinite(hz) and math.isfinite(mean) and math.isfinite(variance)
                    and variance >= 1 and type(count) is int and count > 0):
                bins[hz] = (mean, variance, count)
        history = profile.get("history", [])
        if isinstance(history, list):
            baseline.history = [
                entry for entry in history[-50:]
                if isinstance(entry, dict)
                and all(isinstance(entry.get(key), str) for key in ("timestamp", "kind", "details"))
            ]
        baseline.bins = bins
        baseline.sweeps = max(0, profile["sweeps"]) if bins else 0
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return baseline


def save_baseline(path, baseline):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         delete=False) as output:
            tmp = Path(output.name)
            json.dump({"version": 1, "sweeps": baseline.sweeps,
                       "history": baseline.history,
                       "bins": [[hz, *stats] for hz, stats in baseline.bins.items()]}, output)
        tmp.replace(path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
