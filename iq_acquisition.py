"""Receive raw complex I/Q snapshots from HackRF or a SoapySDR receiver."""

from dataclasses import dataclass
import subprocess

import numpy as np

from classifier_config import receiver_flags


@dataclass(frozen=True)
class IQCapture:
    samples: np.ndarray
    center_hz: int
    sample_rate: int
    raw_iq: bytes | None = None


def decode_hackrf_iq(raw):
    """Decode interleaved signed 8-bit I/Q into complex samples."""
    data = np.frombuffer(raw, dtype=np.int8)
    if data.size % 2:
        data = data[:-1]
    pairs = data.reshape(-1, 2).astype(np.float32)
    return (pairs[:, 0] + 1j * pairs[:, 1]).astype(np.complex64)


def acquire_iq(center_hz, sample_rate, num_samples, *, backend="hackrf", serial=None,
               radio=(16, 16, False, False), device_args=None, timeout=10):
    """Tune a receiver and return one receive-only I/Q snapshot.

    ``backend='hackrf'`` uses hackrf_transfer. ``backend='soapy'`` uses
    SoapySDR's CF32 stream; pass ``device_args={'driver': 'rtlsdr'}`` for an
    RTL-SDR with the Soapy RTL-SDR driver installed. Hardware and drivers are
    optional until a capture is requested.
    """
    center_hz = int(center_hz)
    sample_rate = int(sample_rate)
    num_samples = int(num_samples)
    if center_hz <= 0 or sample_rate <= 0 or num_samples <= 0:
        raise ValueError("Center frequency, sample rate and sample count must be positive")
    if backend == "hackrf":
        command = ["hackrf_transfer", "-r", "-", "-f", str(center_hz),
                   "-s", str(sample_rate), "-n", str(num_samples),
                   *receiver_flags(radio)]
        if serial:
            command.extend(["-d", serial])
        result = subprocess.run(command, capture_output=True, timeout=timeout, check=True)
        if len(result.stdout) < 2 * num_samples:
            raise ValueError(f"Receiver returned only {len(result.stdout) // 2:,} of "
                             f"{num_samples:,} requested I/Q samples")
        raw = result.stdout[:2 * num_samples]
        return IQCapture(decode_hackrf_iq(raw), center_hz, sample_rate, raw)
    if backend == "soapy":
        return _acquire_soapy(center_hz, sample_rate, num_samples, serial, device_args)
    raise ValueError(f"Unsupported I/Q backend: {backend}")


def _acquire_soapy(center_hz, sample_rate, num_samples, serial, device_args):
    try:
        import SoapySDR
    except ImportError as error:
        raise RuntimeError("SoapySDR Python bindings are required for this receiver") from error
    args = dict(device_args or {})
    if serial:
        args["serial"] = serial
    device = SoapySDR.Device(args)
    device.setSampleRate(SoapySDR.SOAPY_SDR_RX, 0, sample_rate)
    device.setFrequency(SoapySDR.SOAPY_SDR_RX, 0, center_hz)
    stream = device.setupStream(SoapySDR.SOAPY_SDR_RX, SoapySDR.SOAPY_SDR_CF32)
    samples = np.empty(num_samples, dtype=np.complex64)
    position = 0
    try:
        device.activateStream(stream)
        while position < num_samples:
            block = samples[position:position + min(16384, num_samples - position)]
            result = device.readStream(stream, [block], len(block), timeoutUs=1_000_000)
            count = result.ret
            if count < 0:
                raise OSError(f"SoapySDR stream read failed (code {count})")
            if count == 0:
                raise TimeoutError("SoapySDR returned no I/Q samples")
            position += count
    finally:
        try:
            device.deactivateStream(stream)
        finally:
            device.closeStream(stream)
    return IQCapture(samples, center_hz, sample_rate)
