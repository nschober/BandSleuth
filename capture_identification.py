"""File based, bounded-memory analysis of signed interleaved 8-bit I/Q."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess

import numpy as np

from lab_decoder import decode_frames, load_frame_specs
from modulation import classify_with_confidence


def _iq(raw):
    values = np.asarray(raw).reshape(-1, 2)
    return values[:, 0].astype(np.float32) + 1j * values[:, 1].astype(np.float32)


def _runs(active):
    edges = np.flatnonzero(np.diff(np.r_[False, active, False]))
    return edges[::2], edges[1::2]


def strongest_window(path, sample_rate_hz, seconds=2):
    """Return a high-energy CS8 window instead of blindly decoding file start.

    A 10-second recording often begins before a burst. The former decoder only
    examined the first two seconds, so it missed otherwise valid frames later
    in a capture. This scan is bounded-memory and preserves raw CS8 bytes.
    """
    raw = np.memmap(path, dtype=np.int8, mode="r")
    total = len(raw) // 2
    if total < 2:
        raise ValueError("Capture contains no complete I/Q samples.")
    rate = int(sample_rate_hz)
    window = min(total, max(8192, rate * int(seconds)))
    block = min(32768, total)
    best_power, best_start = float("-inf"), 0
    for start in range(0, total, block):
        end = min(total, start + block)
        values = raw[2 * start:2 * end].astype(np.float32)
        power = float(np.mean(values * values))
        if power > best_power:
            best_power, best_start = power, start
    start = min(max(0, best_start - window // 2), max(0, total - window))
    end = min(total, start + window)
    return raw[2 * start:2 * end].tobytes(), start


def extract_features(path, center_hz, sample_rate_hz, target_hz=None):
    """Return measured channel properties while streaming the full envelope."""
    raw = np.memmap(path, dtype=np.int8, mode='r')
    total = len(raw) // 2
    if total < 8192:
        raise ValueError('Capture contains too few complete I/Q samples.')
    rate = int(sample_rate_hz)
    block = 2048
    powers = []
    spectra = []
    sample = None
    for start in range(0, total - block + 1, block):
        iq = _iq(raw[2 * start:2 * (start + block)])
        powers.append(float(np.mean(np.abs(iq) ** 2)))
        if len(spectra) < 128 and (start // block) % max(1, total // block // 128) == 0:
            spectra.append(abs(np.fft.fftshift(np.fft.fft(iq * np.hanning(block)))) ** 2)
        if sample is None:
            sample = iq
    powers = np.asarray(powers)
    noise_power = max(float(np.percentile(powers, 15)), 1e-12)
    level = max(noise_power * 3, float(np.percentile(powers, 95)) * .18)
    active = powers > level
    starts, ends = _runs(active)
    duration = (ends - starts) * block / rate
    gaps = (starts[1:] - ends[:-1]) * block / rate
    spectrum = np.mean(spectra, axis=0)
    bins = np.fft.fftshift(np.fft.fftfreq(block, 1 / rate))
    spectral_size = block
    # Refine the strongest-window spectrum at 8x the sweep-envelope FFT
    # resolution. This matters when the 2 Msps capture has a narrow carrier.
    fine_size = min(16384, 2 ** int(np.floor(np.log2(total))))
    if fine_size > block:
        strongest_block = int(np.argmax(powers))
        fine_start = min(max(0, strongest_block * block - fine_size // 2),
                         total - fine_size)
        fine_iq = _iq(raw[2 * fine_start:2 * (fine_start + fine_size)])
        spectrum = abs(np.fft.fftshift(np.fft.fft(
            fine_iq * np.hanning(fine_size)))) ** 2
        bins = np.fft.fftshift(np.fft.fftfreq(fine_size, 1 / rate))
        spectral_size = fine_size
    if target_hz is not None:
        desired = float(target_hz) - float(center_hz)
        nearby = np.flatnonzero(abs(bins - desired) <= min(rate * .2, 250_000))
    else:
        nearby = np.arange(1, spectral_size - 1)
    if not len(nearby):
        nearby = np.arange(1, spectral_size - 1)
    peak = int(nearby[np.argmax(spectrum[nearby])])
    floor = max(float(np.median(spectrum[nearby])), 1e-12)
    contrast = 10 * np.log10(max(float(spectrum[peak]), 1e-12) / floor)
    widths = {}
    for db in (3, 20):
        cutoff = max(floor * 2, spectrum[peak] * 10 ** (-db / 10))
        lower = upper = peak
        while lower > 0 and spectrum[lower - 1] >= cutoff:
            lower -= 1
        while upper < spectral_size - 1 and spectrum[upper + 1] >= cutoff:
            upper += 1
        widths[f'bandwidth_{db}db_hz'] = round((upper - lower + 1) * rate / spectral_size)
    # Infer a rough symbol cadence from envelope transition spacings. Continuous
    # FSK has no envelope cadence, so use differential phase as a second probe.
    probe_len = min(total, rate * 2)
    probe = _iq(raw[:2 * probe_len])
    stride = max(1, rate // 100_000)
    probe = probe[:len(probe) // stride * stride].reshape(-1, stride).mean(axis=1)
    envelope = abs(probe)
    boundary = (np.percentile(envelope, 15) + np.percentile(envelope, 85)) / 2
    transitions = np.flatnonzero(np.diff(envelope > boundary))
    if len(transitions) < 4:
        phase = np.angle(probe[1:] * probe[:-1].conj())
        boundary = (np.percentile(phase, 15) + np.percentile(phase, 85)) / 2
        transitions = np.flatnonzero(np.diff(phase > boundary))
    intervals = np.diff(transitions)
    intervals = intervals[intervals > 2]
    baud = round(rate / stride / np.percentile(intervals, 25)) if len(intervals) >= 3 else None
    return {
        'center_frequency_hz': int(center_hz),
        'peak_frequency_hz': round(float(center_hz + bins[peak])),
        'frequency_offset_hz': round(float(bins[peak])),
        'snr_db': round(float(contrast), 1),
        **widths,
        'burst_count': int(len(starts)),
        'median_burst_duration_sec': round(float(np.median(duration)), 5) if len(duration) else None,
        'median_inter_burst_gap_sec': round(float(np.median(gaps)), 5) if len(gaps) else None,
        'duty_cycle': round(float(np.mean(active)), 4),
        'estimated_symbol_rate_baud': baud,
        'capture_duration_sec': round(total / rate, 3),
    }


def _bits_to_hex(bits):
    bits = np.asarray(bits[:min(len(bits), 4096)], dtype=np.uint8)
    if not len(bits):
        return ''
    bits = np.pad(bits, (0, (-len(bits)) % 8))
    return np.packbits(bits).tobytes().hex().upper()


def generic_decode(raw, rate, offset_hz, baud=None):
    """Best effort OOK/FSK slicing; these payloads are never verified."""
    length = min(len(raw) // 2, int(rate * 2))
    if length < 4096:
        return []
    iq = _iq(raw[:length * 2])
    # Envelope slicing tolerates an offset, but FSK differential phase does
    # not. Mix the measured peak to baseband before selecting either path.
    if offset_hz:
        index = np.arange(len(iq), dtype=np.float32)
        iq *= np.exp(-2j * np.pi * float(offset_hz) * index / rate)
    stride = max(1, int(rate / 100_000))
    iq = iq[:len(iq) // stride * stride].reshape(-1, stride).mean(axis=1)
    sr = rate / stride
    envelope = abs(iq)
    amplitude_spread = np.percentile(envelope, 85) - np.percentile(envelope, 15)
    if amplitude_spread > max(2, np.percentile(envelope, 85) * .35):
        waveform, modulation = envelope, 'OOK/ASK'
    else:
        waveform = np.angle(iq[1:] * iq[:-1].conj())
        modulation = 'FSK'
    low, high = np.percentile(waveform, [15, 85])
    if high - low < .01 * max(1, abs(high)):
        return []
    binary = waveform > (low + high) / 2
    starts, ends = _runs(binary)
    lengths = np.diff(np.flatnonzero(np.diff(binary)))
    lengths = lengths[lengths >= 3]
    if len(lengths) < 6:
        # Continuous or sparse signals may lack pulse runs, but thresholded
        # samples still give an analyst a reproducible raw bit/hex snippet.
        symbols = min(512, max(8, len(binary) // 4))
        width = max(1, len(binary) // symbols)
        bits = [int(np.mean(binary[index:index + width]) >= .5)
                for index in range(0, symbols * width, width)]
        return [{'modulation': modulation, 'slicing': 'threshold fallback',
                 'bit_count': len(bits), 'bits': ''.join(map(str, bits)),
                 'hex': _bits_to_hex(bits),
                 'preamble_sync_hex': _bits_to_hex(bits[:32])}]
    unit = float(np.percentile(lengths, 25))
    if baud and 50 <= baud <= 100_000:
        expected = sr / baud
        if .25 * unit <= expected <= 4 * unit:
            unit = expected
    # Pulse-width, pulse-position and Manchester candidates. A raw bitstream
    # is useful for later analysis but cannot establish a protocol identity.
    results = []
    runs = np.diff(np.r_[0, np.flatnonzero(np.diff(binary)) + 1, len(binary)])
    levels = binary[np.r_[0, np.flatnonzero(np.diff(binary)) + 1]]
    for scheme in ('PWM', 'PPM', 'Manchester'):
        if scheme == 'PWM':
            bits = [int(width > 1.5 * unit) for width, high_level in zip(runs, levels) if high_level]
        elif scheme == 'PPM':
            bits = [int(width > 1.5 * unit) for width, high_level in zip(runs, levels) if not high_level]
        else:
            symbol = max(2, round(unit * 2))
            count = min(4096, len(binary) // symbol)
            pairs = binary[:count * symbol].reshape(count, symbol)
            bits = [int(x[0] and not x[-1]) for x in pairs if x[0] != x[-1]]
        if len(bits) >= 8:
            results.append({'modulation': modulation, 'slicing': scheme,
                            'bit_count': len(bits), 'bits': ''.join(map(str, bits[:512])),
                            'hex': _bits_to_hex(bits),
                            'preamble_sync_hex': _bits_to_hex(bits[:min(32, len(bits))])})
    return results


def rtl433_decode(path, sample_rate_hz, timeout=45):
    if not shutil.which('rtl_433'):
        return []
    try:
        result = subprocess.run(['rtl_433', '-r', str(path), '-s', str(int(sample_rate_hz)),
                                 '-F', 'json'], capture_output=True, text=True,
                                timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return []
    frames = []
    for line in result.stdout.splitlines():
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and obj.get('model'):
            frames.append(obj)
    return frames


def update_sidecar(path, identification):
    sidecar = Path(path).with_suffix('.json')
    try:
        current = json.loads(sidecar.read_text()) if sidecar.exists() else {}
    except (OSError, json.JSONDecodeError):
        current = {}
    current['identification'] = identification
    temporary = sidecar.with_suffix('.json.tmp')
    temporary.write_text(json.dumps(current, indent=2, default=str) + '\n')
    temporary.replace(sidecar)
