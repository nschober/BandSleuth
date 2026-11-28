"""Channel demodulation, bit slicing and validation of known packet formats.

Frame definitions are explicit. A checksum-valid match is required before a
protocol name is reported; unknown RF traffic remains unidentified.
"""

import binascii
from dataclasses import dataclass
from pathlib import Path
import os
import tomllib

import numpy as np

@dataclass(frozen=True)
class FrameSpec:
    name: str
    modulation: str  # OOK, ASK, FSK
    symbol_rate: float
    preamble: bytes
    payload_bytes: int
    checksum: str = "crc16-ccitt-false"
    checksum_bytes: int = 2

    def __post_init__(self):
        if self.modulation not in ("OOK", "ASK", "FSK"):
            raise ValueError("modulation must be OOK, ASK, or FSK")
        if self.symbol_rate <= 0 or not self.preamble or self.payload_bytes <= 0:
            raise ValueError("symbol rate, preamble, and payload size must be positive")
        if (self.checksum, self.checksum_bytes) not in (
            ("crc16-ccitt-false", 2), ("crc8", 1), ("none", 0)
        ):
            raise ValueError("unsupported checksum or checksum length")


@dataclass(frozen=True)
class DecodedFrame:
    protocol: str
    modulation: str
    payload: bytes
    checksum_valid: bool
    symbol_rate: float


LAB_OOK_V1 = FrameSpec(
    "Synthetic lab OOK v1", "OOK", 1000,
    bytes.fromhex("55 55 55 55 D3 91 C5 A7"), 4,
)


def load_frame_specs(path=None):
    """Load user-defined packet formats alongside the built-in lab example.

    Protocols are intentionally explicit: a preamble and checksum must match
    before BandSleuth reports a verified frame.
    """
    if path is None:
        config_dir = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
        path = config_dir / "rf-spectrum" / "protocols.toml"
    path = Path(path)
    if not path.exists():
        return (LAB_OOK_V1,)
    with path.open("rb") as source:
        data = tomllib.load(source)
    entries = data.get("protocol", [])
    if not isinstance(entries, list):
        raise ValueError("protocols.toml must contain [[protocol]] entries")
    specs = [LAB_OOK_V1]
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("Each protocol must be a table")
        try:
            checksum = entry.get("checksum", "crc16-ccitt-false")
            specs.append(FrameSpec(
                name=entry["name"], modulation=entry["modulation"].upper(),
                symbol_rate=float(entry["symbol_rate"]),
                preamble=bytes.fromhex(entry["preamble_hex"]),
                payload_bytes=int(entry["payload_bytes"]),
                checksum=checksum,
                checksum_bytes=int(entry.get("checksum_bytes", {
                    "crc8": 1, "none": 0,
                }.get(checksum, 2))),
            ))
        except (KeyError, TypeError, AttributeError) as error:
            raise ValueError(f"Invalid protocol in {path}: {error}") from error
    return tuple(specs)


def _crc8(data):
    crc = 0
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = ((crc << 1) ^ (7 if crc & 0x80 else 0)) & 0xff
    return crc


def _checksum_valid(frame, spec):
    payload, check = frame[:spec.payload_bytes], frame[spec.payload_bytes:]
    if spec.checksum == "crc16-ccitt-false":
        return int.from_bytes(check, "big") == binascii.crc_hqx(payload, 0xffff)
    if spec.checksum == "crc8":
        return check[0] == _crc8(payload)
    return True


def _as_complex(iq):
    if isinstance(iq, (bytes, bytearray, memoryview)):
        data = np.frombuffer(iq[:len(iq) // 2 * 2], dtype=np.int8).reshape(-1, 2)
        return data[:, 0].astype(np.float32) + 1j * data[:, 1]
    samples = np.asarray(iq)
    if not np.issubdtype(samples.dtype, np.complexfloating) or samples.ndim != 1:
        raise ValueError("IQ must be a 1-D complex array or interleaved signed 8-bit bytes")
    return samples


def _baseband(iq, rate, offset_hz, symbol_rate):
    if rate <= 0 or abs(offset_hz) >= rate / 2:
        raise ValueError("target is outside the IQ capture")
    samples = _as_complex(iq)
    decimation = max(1, int(rate / (24 * symbol_rate)))
    count = len(samples) // decimation * decimation
    output = np.empty(count // decimation, dtype=np.complex64)
    # Shift to baseband and block-average as an anti-alias channel filter.
    blocks = max(1, 65536 // decimation)
    phase = -2j * np.pi * offset_hz / rate
    for first in range(0, len(output), blocks):
        last = min(first + blocks, len(output))
        start, end = first * decimation, last * decimation
        rotated = samples[start:end] * np.exp(phase * np.arange(start, end))
        output[first:last] = rotated.reshape(-1, decimation).mean(axis=1)
    return output, rate / decimation


def _waveform(baseband, sample_rate, modulation):
    if modulation in ("OOK", "ASK"):
        return np.abs(baseband)
    # Differential phase converts two FSK tones to positive/negative levels.
    phase = np.angle(baseband[1:] * np.conj(baseband[:-1]))
    frequency = np.r_[phase[:1], phase] * sample_rate / (2 * np.pi)
    width = max(1, round(sample_rate / 8000))
    if width > 1:
        frequency = np.convolve(frequency, np.ones(width) / width, mode="same")
    return frequency


def _slice(waveform, samples_per_symbol, phase):
    # Average the central 60% of each symbol to avoid transition edges.
    count = int((len(waveform) - phase) / samples_per_symbol)
    centers = phase + (np.arange(count) + .5) * samples_per_symbol
    half = max(1, int(samples_per_symbol * .3))
    left = np.maximum(0, (centers - half).astype(np.int64))
    right = np.minimum(len(waveform), (centers + half).astype(np.int64))
    sums = np.r_[0., np.cumsum(waveform, dtype=np.float64)]
    levels = (sums[right] - sums[left]) / np.maximum(right - left, 1)
    low, high = np.percentile(levels, [20, 80])
    if high - low < max(1e-4, .04 * max(abs(high), abs(low))):
        return None
    return levels > (low + high) / 2


def _find_frame(bits, spec):
    preamble = "".join(f"{byte:08b}" for byte in spec.preamble)
    stream = "".join("1" if bit else "0" for bit in bits)
    length = 8 * (spec.payload_bytes + spec.checksum_bytes)
    start = stream.find(preamble)
    while start >= 0:
        end = start + len(preamble) + length
        if end <= len(stream):
            frame = int(stream[start + len(preamble):end], 2).to_bytes(length // 8, "big")
            if _checksum_valid(frame, spec):
                return frame[:spec.payload_bytes]
        start = stream.find(preamble, start + 1)
    return None


def decode_frames(iq, rate, offset_hz, specs=(LAB_OOK_V1,)):
    """Demodulate and return checksum-validated frames from known protocols.

    ``offset_hz`` is target frequency minus capture center frequency. Both
    interleaved HackRF int8 bytes and NumPy complex IQ arrays are accepted.
    Clock phase and small rate error are searched; FSK polarity is unknown.
    """
    results = []
    basebands = {}
    for spec in specs:
        if spec.symbol_rate not in basebands:
            basebands[spec.symbol_rate] = _baseband(iq, rate, offset_hz, spec.symbol_rate)
        baseband, sample_rate = basebands[spec.symbol_rate]
        required_symbols = 8 * (len(spec.preamble) + spec.payload_bytes + spec.checksum_bytes)
        if sample_rate <= 0 or len(baseband) < required_symbols * sample_rate / spec.symbol_rate:
            continue
        waveform = _waveform(baseband, sample_rate, spec.modulation)
        found = False
        for drift in (.995, 1., 1.005):
            cadence = sample_rate / (spec.symbol_rate * drift)
            for phase in np.linspace(0, cadence, 24, endpoint=False):
                bits = _slice(waveform, cadence, phase)
                if bits is None:
                    continue
                for polarity in (bits, ~bits):
                    payload = _find_frame(polarity, spec)
                    if payload is not None:
                        result = DecodedFrame(spec.name, spec.modulation, payload,
                                              spec.checksum != "none",
                                              spec.symbol_rate)
                        if result not in results:
                            results.append(result)
                        found = True
                        break
                if found:
                    break
            if found:
                break
    return results


def recognize(raw, rate, offset_hz):
    """Compatibility wrapper for the original synthetic lab OOK format."""
    frames = decode_frames(raw, rate, offset_hz, (LAB_OOK_V1,))
    if frames:
        return f"Verified: synthetic lab OOK v1 · frame ID {frames[0].payload.hex().upper()} · CRC valid."
    return None
