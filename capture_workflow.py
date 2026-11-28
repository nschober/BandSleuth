"""Disk-backed, receive-only automatic I/Q captures and capture policy."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import threading
import time

import numpy as np

from classifier_config import receiver_flags


class CaptureCancelled(RuntimeError):
    """The operator stopped a capture before it completed."""


class CapturePolicy:
    """Gate detections by lab range, storage quota, and frequency cooldown.

    ``claim`` is safe to call from a worker or the Tk thread. A successful claim
    reserves a 500 kHz sweep bin until ``release`` is called on capture failure.
    """

    def __init__(self, ranges_mhz, cooldown_sec=60, max_storage_mb=2048,
                 frequency_bin_hz=500_000, fallback_ranges_mhz=()):
        configured = tuple((float(low), float(high)) for low, high in ranges_mhz)
        fallback = tuple((float(low), float(high)) for low, high in fallback_ranges_mhz)
        # An empty user configuration means "use the active scan", so first-run
        # installs can capture useful data without a Settings edit.
        self.ranges_mhz = configured or fallback
        self.cooldown_sec = float(cooldown_sec)
        self.max_storage_mb = float(max_storage_mb)
        self.frequency_bin_hz = int(frequency_bin_hz)
        self._last_capture = {}
        self._lock = threading.Lock()

    def in_range(self, frequency_hz):
        mhz = float(frequency_hz) / 1e6
        return any(low <= mhz <= high for low, high in self.ranges_mhz)

    def _key(self, frequency_hz):
        return round(float(frequency_hz) / self.frequency_bin_hz)

    def claim(self, frequency_hz, capture_folder, sample_rate_hz=2_000_000,
              duration_sec=10, now=None):
        """Return ``Capture``, ``Outside lab range``, ``Cooldown`` or ``Quota full``."""
        if not self.in_range(frequency_hz):
            return "Outside lab range"
        folder = Path(capture_folder).expanduser()
        needed = 2 * int(sample_rate_hz) * float(duration_sec)
        quota = self.max_storage_mb * 1024 * 1024
        used = sum(path.stat().st_size for path in folder.glob("*.cs8") if path.is_file()) \
            if folder.exists() else 0
        if used + needed > quota:
            return "Quota full"
        current = time.monotonic() if now is None else float(now)
        key = self._key(frequency_hz)
        with self._lock:
            if current - self._last_capture.get(key, float("-inf")) < self.cooldown_sec:
                return "Cooldown"
            self._last_capture[key] = current
        return "Capture"

    def release(self, frequency_hz):
        """Clear a reservation after a failed or cancelled capture."""
        with self._lock:
            self._last_capture.pop(self._key(frequency_hz), None)


def run_auto_capture(target_hz, folder, duration_sec=10, sample_rate_hz=2_000_000,
                     serial=None, radio=(16, 16, False, False), backend="hackrf",
                     device_args=None, snr_db=None, stop_event=None):
    """Record signed interleaved 8-bit I/Q and a JSON sidecar; return the .cs8 path.

    Call only after the sweep worker has returned and released its device. This
    function blocks its caller, so a GUI must call it from a worker thread.
    """
    center_hz = int(target_hz)
    sample_rate_hz = int(sample_rate_hz)
    duration_sec = float(duration_sec)
    if not 1_000_000 <= center_hz <= 6_000_000_000:
        raise ValueError("Center frequency must be 1 MHz–6 GHz")
    if sample_rate_hz <= 0 or duration_sec <= 0:
        raise ValueError("Sample rate and duration must be positive")
    sample_count = round(sample_rate_hz * duration_sec)
    if sample_count <= 0:
        raise ValueError("Capture needs at least one sample")
    if stop_event is not None and stop_event.is_set():
        raise CaptureCancelled("Capture cancelled")
    capture_folder = Path(folder).expanduser() / "captures"
    capture_folder.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(timezone.utc)
    stem = f"{timestamp:%Y%m%dT%H%M%S}_{timestamp.microsecond:06d}Z_{center_hz / 1e6:.3f}MHz"
    path = capture_folder / f"{stem}.cs8"
    sidecar = path.with_suffix(".json")
    try:
        if backend == "hackrf":
            _record_hackrf(path, center_hz, sample_rate_hz, sample_count, serial,
                           radio, stop_event)
        elif backend == "soapy":
            _record_soapy(path, center_hz, sample_rate_hz, sample_count, serial,
                          device_args, stop_event)
        else:
            raise ValueError(f"Unsupported I/Q backend: {backend}")
        actual = path.stat().st_size
        expected = 2 * sample_count
        if actual != expected:
            raise ValueError(f"Receiver wrote {actual // 2:,} of {sample_count:,} samples")
        metadata = {
            "timestamp_utc": timestamp.isoformat(),
            "center_hz": center_hz,
            "sample_rate_hz": sample_rate_hz,
            "duration_sec": duration_sec,
            "format": "cs8",
            "sample_count": sample_count,
            "bytes": actual,
            "lna_gain_db": int(radio[0]),
            "vga_gain_db": int(radio[1]),
            "rf_amp": bool(radio[2]),
            "antenna_power": bool(radio[3]),
            "snr_db": None if snr_db is None else float(snr_db),
            "device_serial": serial,
            "backend": backend,
        }
        temp = sidecar.with_suffix(".json.tmp")
        try:
            temp.write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
            os.replace(temp, sidecar)
        finally:
            temp.unlink(missing_ok=True)
        return path
    except BaseException:
        path.unlink(missing_ok=True)
        sidecar.unlink(missing_ok=True)
        raise


def _record_hackrf(path, center_hz, sample_rate_hz, sample_count, serial, radio,
                   stop_event):
    command = ["hackrf_transfer", "-r", str(path), "-f", str(center_hz),
               "-s", str(sample_rate_hz), "-n", str(sample_count),
               *receiver_flags(radio)]
    if serial:
        command.extend(["-d", serial])
    # After hackrf_sweep exits, libusb may need a moment to relinquish the
    # handle. Retry only a failed open, and never append to a partial file.
    # A stopped hackrf_sweep can retain its USB handle briefly. Five attempts
    # with a cumulative two-second backoff cover that release window.
    for attempt in range(5):
        if stop_event is not None and stop_event.is_set():
            raise CaptureCancelled("Capture cancelled")
        if attempt:
            time.sleep(0.20 * attempt)
        path.unlink(missing_ok=True)
        with subprocess.Popen(command, stdout=subprocess.DEVNULL,
                              stderr=subprocess.PIPE) as process:
            deadline = time.monotonic() + max(8, sample_count / sample_rate_hz + 8)
            while process.poll() is None:
                if stop_event is not None and stop_event.is_set():
                    process.terminate()
                    try:
                        process.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
                    raise CaptureCancelled("Capture cancelled")
                if time.monotonic() > deadline:
                    process.kill()
                    process.wait()
                    raise TimeoutError("HackRF I/Q capture timed out")
                time.sleep(0.1)
            detail = process.stderr.read().decode(errors="replace").strip()
            if process.returncode == 0:
                return
            if attempt == 4 or not any(word in detail.lower() for word in
                                       ("busy", "open device", "libusb", "resource")):
                raise RuntimeError(detail.splitlines()[-1] if detail else
                                   f"hackrf_transfer exited {process.returncode}")


def _record_soapy(path, center_hz, sample_rate_hz, sample_count, serial,
                  device_args, stop_event):
    try:
        import SoapySDR
    except ImportError as error:
        raise RuntimeError("SoapySDR Python bindings are required") from error
    args = dict(device_args or {})
    if serial:
        args["serial"] = serial
    device = SoapySDR.Device(args)
    device.setSampleRate(SoapySDR.SOAPY_SDR_RX, 0, sample_rate_hz)
    device.setFrequency(SoapySDR.SOAPY_SDR_RX, 0, center_hz)
    stream = device.setupStream(SoapySDR.SOAPY_SDR_RX, SoapySDR.SOAPY_SDR_CF32)
    block = np.empty(16384, dtype=np.complex64)
    written = 0
    try:
        device.activateStream(stream)
        with path.open("wb") as output:
            while written < sample_count:
                if stop_event is not None and stop_event.is_set():
                    raise CaptureCancelled("Capture cancelled")
                length = min(len(block), sample_count - written)
                result = device.readStream(stream, [block[:length]], length,
                                           timeoutUs=1_000_000)
                if result.ret < 0:
                    raise OSError(f"SoapySDR read failed (code {result.ret})")
                if result.ret == 0:
                    raise TimeoutError("SoapySDR returned no I/Q samples")
                iq = np.clip(np.rint(np.column_stack((block[:result.ret].real,
                                                      block[:result.ret].imag)) * 127),
                             -128, 127).astype(np.int8)
                output.write(iq.tobytes())
                written += result.ret
    finally:
        try:
            device.deactivateStream(stream)
        finally:
            device.closeStream(stream)
