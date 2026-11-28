"""FFT power spectra and noise-relative signal markers."""

import numpy as np


def power_spectral_density(samples, sample_rate, center_hz=0, fft_size=4096):
    """Return frequency bins and averaged PSD in dB/Hz for complex IQ samples."""
    if sample_rate <= 0 or fft_size < 16:
        raise ValueError("sample_rate must be positive and fft_size must be at least 16")
    iq = np.asarray(samples, dtype=np.complex64).ravel()
    frames = iq.size // fft_size
    if not frames:
        raise ValueError("Not enough IQ samples for one FFT frame")
    window = np.hanning(fft_size).astype(np.float32)
    blocks = iq[:frames * fft_size].reshape(frames, fft_size)
    fft = np.fft.fftshift(np.fft.fft(blocks * window, axis=1), axes=1)
    psd = np.mean(np.abs(fft) ** 2, axis=0) / (sample_rate * np.sum(window ** 2))
    frequencies = center_hz + np.fft.fftshift(np.fft.fftfreq(fft_size, 1 / sample_rate))
    return frequencies, 10 * np.log10(np.maximum(psd, 1e-20))


def detect_peaks(measurements, threshold_db=8.0, max_peaks=5, floor_window=41,
                 min_separation_hz=0):
    """Find local maxima above the nearby median noise floor.

    ``measurements`` are (frequency_hz, relative_power_db) pairs, such as
    hackrf_sweep output. A local median follows a changing receiver noise floor
    across wide scans, and nearby bins from one signal collapse to one marker.
    """
    if max_peaks <= 0:
        return []
    finite = sorted((float(hz), float(db)) for hz, db in measurements
                    if np.isfinite(hz) and np.isfinite(db))
    if len(finite) < 3:
        return []
    data = np.asarray(finite, dtype=np.float64)
    hz, db = data[:, 0], data[:, 1]
    window = max(3, int(floor_window) | 1)
    window = min(window, len(db) if len(db) % 2 else len(db) - 1)
    padded = np.pad(db, window // 2, mode="reflect")
    floor = np.median(np.lib.stride_tricks.sliding_window_view(padded, window), axis=1)
    excess = db - floor
    candidate = np.flatnonzero(
        (excess >= threshold_db)
        & (db >= np.r_[db[0], db[:-1]])
        & (db >= np.r_[db[1:], db[-1]])
    )
    spacing = float(np.median(np.diff(hz))) if len(hz) > 1 else 0.0
    separation = max(float(min_separation_hz), 2 * spacing)
    selected = []
    for index in sorted(candidate, key=lambda item: (excess[item], db[item]), reverse=True):
        if all(abs(hz[index] - hz[other]) >= separation for other in selected):
            selected.append(index)
            if len(selected) == max_peaks:
                break
    return [(float(hz[index]), float(db[index])) for index in selected]
