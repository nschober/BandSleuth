"""Measure a short receive-only snapshot around a spectrum bin."""

from dataclasses import dataclass
from pathlib import Path
import shutil

import numpy as np

from lab_decoder import decode_frames, load_frame_specs
from classifier_config import configured
from modulation import classify
from iq_acquisition import acquire_iq
from capture_identification import (extract_features, generic_decode, rtl433_decode,
                                    strongest_window, update_sidecar)
from modulation import classify_with_confidence

RATE = 2_000_000
FRAME = 4096


@dataclass(frozen=True)
class Identification:
    status: str
    report: str
    modulation: str | None = None
    protocol: str | None = None
    peak_hz: int | None = None
    confidence: float = 0.0
    features: dict | None = None
    decoded: list | None = None


def inspect_capture(path, center_hz, sample_rate_hz, target_hz=None,
                    confidence_threshold=0.65):
    """Analyze a saved CS8 capture. Safe to call from a worker thread."""
    path = Path(path)
    rate = int(sample_rate_hz)
    if rate <= 0:
        raise ValueError("Sample rate must be positive.")
    features = extract_features(path, center_hz, rate, target_hz)
    # Decode the strongest two-second segment. Burst traffic frequently starts
    # after capture start, so decoding only the opening samples loses frames.
    sample, analysis_start = strongest_window(path, rate)
    offset = features['peak_frequency_hz'] - center_hz
    modulation, confidence = classify_with_confidence(sample, rate, offset)
    decoded = []
    try:
        frames = decode_frames(sample, rate, offset, specs=load_frame_specs())
    except (ValueError, OSError):
        frames = []
    for frame in frames:
        decoded.append({'decoder': 'lab', 'protocol': frame.protocol,
                        'modulation': frame.modulation, 'payload_hex': frame.payload.hex().upper(),
                        'checksum_valid': frame.checksum_valid})
    try:
        generic = generic_decode(sample, rate, offset,
                                 features['estimated_symbol_rate_baud'])
    except (ValueError, IndexError):
        generic = []
    decoded.extend({'decoder': 'generic', **item} for item in generic)
    rtl_frames = rtl433_decode(path, rate)
    decoded.extend({'decoder': 'rtl_433', **item} for item in rtl_frames)
    valid_lab = next((entry for entry in decoded if entry.get('decoder') == 'lab'
                      and entry.get('checksum_valid')), None)
    if rtl_frames:
        protocol = str(rtl_frames[0]['model'])
        status = f"Verified ({protocol})"
    elif valid_lab:
        protocol = valid_lab['protocol']
        status = f"Verified ({protocol})"
    elif modulation != 'Noise/Unknown' and confidence >= confidence_threshold:
        protocol = None
        status = f"Possible ({modulation})"
    else:
        protocol = None
        status = 'Unknown'
    summary = (
        f"Peak {features['peak_frequency_hz'] / 1e6:.6f} MHz; "
        f"offset {features['frequency_offset_hz']:+,} Hz; "
        f"SNR {features['snr_db']:.1f} dB.\n"
        f"Occupied bandwidth: -3 dB {features['bandwidth_3db_hz']:,} Hz, "
        f"-20 dB {features['bandwidth_20db_hz']:,} Hz.\n"
        f"Bursts {features['burst_count']}; median duration "
        f"{features['median_burst_duration_sec']} s; median gap "
        f"{features['median_inter_burst_gap_sec']} s; "
        f"duty {features['duty_cycle']:.1%}; "
        f"estimated baud {features['estimated_symbol_rate_baud']}.\n"
        f"Modulation {modulation} ({confidence:.0%} confidence). Status: {status}.\n"
        f"Decoder analysis window starts at sample {analysis_start:,}."
    )
    if rtl_frames:
        summary += "\nrtl_433 validated one or more frames."
    elif shutil.which('rtl_433'):
        summary += "\nrtl_433 ran but did not validate a supported frame."
    else:
        summary += "\nrtl_433 is not installed; generic and local decoders were used."
    if decoded:
        summary += '\nDecoded evidence:\n' + '\n'.join(
            str(item) for item in decoded[:12])
    identification = Identification(status, summary, modulation, protocol,
                                    features['peak_frequency_hz'], confidence,
                                    features, decoded)
    update_sidecar(path, {'status': status, 'report': summary, 'modulation': modulation,
                          'confidence': confidence, 'protocol': protocol,
                          'features': features, 'decoded': decoded})
    return identification


def inspect_signal(target, serial=None, radio=(16, 16, False, False), backend="hackrf",
                   device_args=None):
    return inspect_identification(target, serial=serial, radio=radio, backend=backend,
                                  device_args=device_args).report


def inspect_identification(target, serial=None, radio=(16, 16, False, False), backend="hackrf",
                           device_args=None):
    # Move the receiver's DC spike outside the selected bin.
    center = int(target) + (-450_000 if target >= 5_999_000_000 else 450_000)
    received = acquire_iq(center, RATE, RATE * 2, backend=backend, serial=serial,
                          radio=radio, device_args=device_args)
    report, peak_hz = _measure(received.samples, center, target)
    candidate = target if peak_hz is None else peak_hz
    try:
        allowed = configured(target, candidate)
    except (OSError, ValueError, TypeError, KeyError) as error:
        return Identification("Unknown", f"{report}\nCheck classifier.toml: {error}", peak_hz=peak_hz)
    if not allowed:
        return Identification(
            "Outside lab range",
            f"{report}\nThis frequency is outside my lab ranges. Add it in Settings.",
            peak_hz=peak_hz,
        )
    if peak_hz is None:
        return Identification("Unknown", f"{report}\nModulation and protocol unknown.")

    offset = candidate - center
    frames = decode_frames(received.samples, RATE, offset, specs=load_frame_specs())
    if frames:
        frame = frames[0]
        status = "Verified" if frame.checksum_valid else "Possible"
        check = "checksum valid" if frame.checksum_valid else "no checksum configured"
        match = f"{status}: {frame.protocol} · frame ID {frame.payload.hex().upper()} · {check}."
        return Identification(status, f"{report}\n{match}", frame.modulation,
                              frame.protocol, peak_hz)

    inference = classify(received.samples, RATE, offset)
    modulation = None
    prefix = "Possible modulation: "
    if inference.startswith(prefix):
        modulation = inference[len(prefix):].removesuffix(" (local model, unverified).")
    details = f"{report}\n{inference}\nProtocol unknown. No supported lab frame validated."
    return Identification("Possible" if modulation else "Unknown", details,
                          modulation=modulation, peak_hz=peak_hz)


def summarize(raw, center, target, rate=RATE, span=250_000):
    report, _ = _measure(raw, center, target, rate=rate, span=span)
    return report


def _measure(raw, center, target, rate=RATE, span=250_000):
    if isinstance(raw, (bytes, bytearray, memoryview)):
        data = np.frombuffer(raw, dtype=np.int8)
        frames = len(data) // (2 * FRAME)
        iq = data[:frames * 2 * FRAME].reshape(-1, FRAME, 2).astype(np.float32)
        samples = iq[..., 0] + 1j * iq[..., 1]
    else:
        iq = np.asarray(raw, dtype=np.complex64)
        frames = len(iq) // FRAME
        samples = iq[:frames * FRAME].reshape(-1, FRAME)
    if frames < 20:
        raise ValueError("The receiver returned too few samples to inspect.")
    spectrum = abs(np.fft.fftshift(np.fft.fft(samples * np.hanning(FRAME)), axes=1)) ** 2
    hz = center + np.fft.fftshift(np.fft.fftfreq(FRAME, 1 / rate))
    nearby = np.flatnonzero(abs(hz - target) <= span)
    average = np.mean(spectrum, axis=0)
    # The median across the selected band gives an estimate when noise
    # occupies most of the bins. Broad signals can defeat this estimate.
    noise = max(float(np.median(average[nearby])), 1e-12)
    strongest = nearby[np.argmax(average[nearby])]
    contrast = float(10 * np.log10(max(average[strongest], 1e-12) / noise))
    if contrast < 9:
        return "No distinct narrow peak in this snapshot. Try again while the signal is active.", None

    threshold = max(noise * 4, average[strongest] / 100)
    lower = upper = strongest
    while lower > nearby[0] and average[lower - 1] >= threshold:
        lower -= 1
    while upper < nearby[-1] and average[upper + 1] >= threshold:
        upper += 1
    width = (upper - lower + 1) * rate / FRAME
    envelope = np.mean(spectrum[:, lower:upper + 1], axis=1)
    active = envelope >= max(noise * 4, float(np.max(envelope)) * 0.05)
    durations = np.diff(np.flatnonzero(np.diff(np.r_[False, active, False])))[::2]
    durations = durations[durations >= 2]
    duty = float(np.mean(active))
    timing = "Energy was present through nearly the whole snapshot." if duty >= 0.9 else (
        f"Energy was above threshold for {duty:.0%} of the snapshot."
    )
    if durations.size and duty < 0.9:
        timing += f" Median detected burst {np.median(durations) * FRAME / rate * 1000:.0f} ms."
    return (
        f"Peak {hz[strongest] / 1e6:.4f} MHz · {contrast:.0f} dB above nearby median\n"
        f"Estimated peak width {width / 1000:.1f} kHz"
        f"{' (reaches the inspection edge)' if lower == nearby[0] or upper == nearby[-1] else ''}.\n"
        f"{timing}\nThese measurements describe the signal shape.",
        round(float(hz[strongest])),
    )
