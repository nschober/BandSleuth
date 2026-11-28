"""Local nearest-centroid classifier trained with synthetic lab waveforms."""

from functools import lru_cache

import numpy as np

LABELS = ("OOK-like", "2-FSK-like", "Analog FM-like", "GFSK/MSK-like")


def features(iq):
    amplitude = np.abs(iq)
    low, high = np.percentile(amplitude, [15, 85])
    phase = np.angle(iq[1:] * iq[:-1].conj())
    phase = phase[(amplitude[:-1] > 0.35 * high) & (amplitude[1:] > 0.35 * high)]
    if len(phase) < 100 or high <= 0:
        raise ValueError("Insufficient signal for classification.")
    a, b = np.percentile(phase, [10, 90])
    spread = b - a
    central = np.mean(np.abs(phase - (a + b) / 2) < spread * 0.2)
    return np.array([low / high, central, min(spread, 1)])


@lru_cache(maxsize=1)
def train():
    rng = np.random.default_rng(65)
    sets = [[] for _ in LABELS]
    index = np.arange(8192)
    for _ in range(24):
        bits = np.repeat(rng.integers(0, 2, 128), 64)
        deviation = rng.uniform(.12, .35)
        tone = rng.uniform(.006, .021)
        signals = (
            bits * np.exp(1j * tone * index),
            np.exp(1j * np.cumsum(deviation * (2 * bits - 1))),
            np.exp(1j * np.cumsum(deviation * np.sin(tone * index))),
            np.exp(1j * np.cumsum(deviation * np.convolve(
                2 * bits - 1, np.ones(33) / 33, mode="same"))),
        )
        for examples, signal in zip(sets, signals):
            noise = rng.uniform(.015, .065)
            examples.append(features(signal + noise * (rng.normal(size=len(index)) +
                                                         1j * rng.normal(size=len(index)))))
    return np.array([np.mean(examples, axis=0) for examples in sets])


def classify(raw, rate, offset_hz):
    label, confidence = classify_with_confidence(raw, rate, offset_hz)
    if label == "Noise/Unknown":
        return "Modulation unknown. The model found no clear match."
    return f"Possible modulation: {label} (local model, unverified)."


def classify_with_confidence(raw, rate, offset_hz):
    if isinstance(raw, (bytes, bytearray, memoryview)):
        data = np.frombuffer(raw[:len(raw) // 2 * 2], dtype=np.int8).reshape(-1, 2)
        if np.mean((data == -128) | (data == 127)) > 0.02:
            return "Noise/Unknown", 0.0
        iq = data[:, 0].astype(np.float32) + 1j * data[:, 1]
    else:
        iq = np.asarray(raw, dtype=np.complex64).ravel()
    stride = max(1, round(rate / 50_000))
    block_count = min(len(iq) // stride, 100_000)
    if block_count < 100:
        return "Noise/Unknown", 0.0
    iq = iq[:block_count * stride]
    iq *= np.exp(-2j * np.pi * offset_hz * np.arange(len(iq)) / rate)
    baseband = iq.reshape(-1, stride).mean(axis=1)
    # Compare several strong windows so a nearby or overlapping signal
    # does not gain a label merely because it dominates one window.
    size = min(8192, len(baseband))
    windows = baseband[:len(baseband) // size * size].reshape(-1, size)
    powers = np.mean(np.abs(windows) ** 2, axis=1)
    choices = np.argsort(powers)[-3:]
    centroids = train()
    matches = []
    for index in choices:
        if powers[index] < powers[choices[-1]] / 4:
            continue
        active = windows[index]
        power = powers[index]
        if power <= 0:
            continue
        # White noise lacks lag-one coherence. A steady carrier has
        # coherence but negligible phase and amplitude modulation.
        coherence = abs(np.mean(active[1:] * active[:-1].conj())) / power
        if coherence < 0.55:
            continue
        try:
            vector = features(active)
        except ValueError:
            continue
        amplitude_ratio, central, phase_spread = vector
        if amplitude_ratio < 0.3:
            envelope = np.abs(active)
            threshold = (np.percentile(envelope, 15) + np.percentile(envelope, 85)) / 2
            if np.count_nonzero(np.diff(envelope > threshold)) >= 4:
                matches.append((0, 0.05, 0.25))
                continue
        if amplitude_ratio > 0.85 and phase_spread < 0.09:
            continue
        if amplitude_ratio > 0.8 and central < 0.10 and phase_spread > 0.15:
            matches.append((1, 0.08, 0.25))
            continue
        distances = np.linalg.norm(centroids - vector, axis=1)
        best, second = np.argsort(distances)[:2]
        if distances[best] <= 0.28 and distances[second] - distances[best] >= 0.07:
            matches.append((int(best), float(distances[best]),
                            float(distances[second] - distances[best])))
    if not matches or len({match[0] for match in matches}) != 1:
        return "Noise/Unknown", 0.0
    best, distance, margin = max(matches, key=lambda item: item[2])
    confidence = float(np.clip(.55 + margin * 1.5 - distance * .35, 0, .99))
    return LABELS[best], confidence
