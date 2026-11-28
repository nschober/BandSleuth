"""Online per-frequency learning for relative spectrum power."""

import math


class Baseline:
    def __init__(self):
        self.bins = {}
        self.sweeps = 0
        self.history = []
        self.strongest_rise = None

    def remember(self, timestamp, kind, details):
        self.history.append({"timestamp": timestamp, "kind": kind, "details": details})
        self.history = self.history[-50:]

    def observe(self, samples):
        self.strongest_rise = None
        if not samples:
            return "I’m ready. Start a sweep and I’ll learn what’s usual in this range."
        self.sweeps += 1
        changes = []
        for hz, db in samples:
            mean, variance, count = self.bins.get(hz, (db, 9.0, 0))
            delta = db - mean
            threshold = max(8, 3 * math.sqrt(variance))
            if count >= 8 and delta >= threshold:
                changes.append((delta, hz, db, mean))
                continue
            # Limit the influence of brief bursts on the learned background.
            step = min(6, max(-6, delta))
            self.bins[hz] = (mean + 0.12 * step,
                             max(1, 0.88 * variance + 0.12 * step * step),
                             count + 1)
        if self.sweeps <= 8:
            return f"I’m getting to know this range. Baseline: {self.sweeps}/8 sweeps."
        if not changes:
            return "This sweep looks typical. No frequency bins crossed the change threshold."

        changes.sort(reverse=True)
        self.strongest_rise = changes[0]
        count = len(changes)
        bins = "frequency bin" if count == 1 else "frequency bins"
        lines = [f"I spotted a rise in {count} {bins} compared with the baseline."]
        for delta, hz, db, mean in changes[:3]:
            lines.append(
                f"{hz / 1e6:.3f} MHz rose {delta:.0f} dB above its baseline "
                f"({db:.0f} dB now, {mean:.0f} dB typical)."
            )
        lines.append("Nearby bins can reflect the same signal.")
        return "\n".join(lines)
