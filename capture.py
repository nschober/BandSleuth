"""Stream receive-only HackRF sweep measurements to the desktop app."""

import math
import os
import queue
import subprocess
import tempfile
import threading

import numpy as np

from classifier_config import receiver_flags
from spectrum_detection import power_spectral_density


def capture(band, stop_event, on_sweep, on_error, serial=None, radio=(16, 16, False, False),
            backend="hackrf", device_args=None):
    """Run one session, emitting each completed sweep in frequency order."""

    if backend == "soapy":
        try:
            _capture_soapy(band, stop_event, on_sweep, serial, device_args)
        except (OSError, RuntimeError, ValueError, TimeoutError) as error:
            if not stop_event.is_set():
                on_error(str(error))
        return
    if backend != "hackrf":
        on_error(f"Unsupported receiver backend: {backend}")
        return

    command = [
        "hackrf_sweep", "-f", band, "-w", "500000", "-n", "-P", "estimate",
        *receiver_flags(radio),
    ]
    if serial:
        command.extend(["-d", serial])
    try:
        with tempfile.TemporaryFile() as errors, subprocess.Popen(
            command, stdout=subprocess.PIPE, stderr=errors
        ) as process:
            try:
                _read_sweeps(process.stdout, stop_event, on_sweep)
                if not stop_event.is_set():
                    status = process.wait(timeout=2)
                    errors.seek(max(0, errors.seek(0, os.SEEK_END) - 4096))
                    detail = errors.read().decode(errors="replace").strip().splitlines()
                    if status and detail:
                        on_error(detail[-1])
                    else:
                        on_error(f"HackRF sweep ended (status {status}).")
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        if not stop_event.is_set():
            on_error(str(error))


def discover_soapy_devices():
    """List installed SoapySDR receiver drivers and their device arguments."""
    try:
        import SoapySDR
    except ImportError:
        return []
    try:
        return [dict(item) for item in SoapySDR.Device.enumerate()]
    except RuntimeError:
        return []


def _capture_soapy(band, stop_event, on_sweep, serial, device_args):
    try:
        import SoapySDR
    except ImportError as error:
        raise RuntimeError("SoapySDR Python bindings are required for this receiver") from error
    low_mhz, high_mhz = map(float, band.split(":"))
    if not 1 <= low_mhz < high_mhz <= 6000:
        raise ValueError("Choose an increasing frequency range within 1–6000 MHz")
    low, high = low_mhz * 1e6, high_mhz * 1e6
    args = dict(device_args or {})
    if serial:
        args["serial"] = serial
    device = SoapySDR.Device(args)
    rate = 2_400_000
    fft_size = 2048
    sample_count = 8192
    device.setSampleRate(SoapySDR.SOAPY_SDR_RX, 0, rate)
    stream = device.setupStream(SoapySDR.SOAPY_SDR_RX, SoapySDR.SOAPY_SDR_CF32)
    block = np.empty(sample_count, dtype=np.complex64)
    centers = np.arange(low + 1_000_000, high + 1_000_000, 1_000_000)
    try:
        device.activateStream(stream)
        while not stop_event.is_set():
            measurements = []
            for center in centers:
                if stop_event.is_set():
                    break
                device.setFrequency(SoapySDR.SOAPY_SDR_RX, 0, float(center))
                # Discard one block after tuning to avoid stale samples.
                _read_soapy_block(device, stream, block, stop_event)
                _read_soapy_block(device, stream, block, stop_event)
                hz, db = power_spectral_density(block, rate, center, fft_size)
                useful = (hz >= max(low, center - 1_000_000)) & (hz <= min(high, center + 1_000_000))
                useful &= abs(hz - center) >= 50_000  # tuner DC artifact
                if not np.any(useful):
                    continue
                bins = np.floor((hz[useful] - low) / 500_000).astype(int)
                for index in np.unique(bins):
                    values = db[useful][bins == index]
                    measurements.append((low + (index + 0.5) * 500_000,
                                         float(np.max(values))))
            if measurements and not stop_event.is_set():
                # Adjacent tuning windows can cover the same 500 kHz bin.
                merged = {}
                for hz, db in measurements:
                    merged[hz] = max(db, merged.get(hz, -math.inf))
                on_sweep(sorted(merged.items()))
    finally:
        try:
            device.deactivateStream(stream)
        finally:
            device.closeStream(stream)


def _read_soapy_block(device, stream, block, stop_event):
    position = 0
    empty_reads = 0
    while position < len(block) and not stop_event.is_set():
        result = device.readStream(stream, [block[position:]], len(block) - position,
                                   timeoutUs=200_000)
        if result.ret < 0:
            raise OSError(f"SoapySDR stream read failed (code {result.ret})")
        if result.ret == 0:
            empty_reads += 1
            if empty_reads >= 5:
                raise TimeoutError("SoapySDR returned no I/Q samples")
            continue
        empty_reads = 0
        position += result.ret
    return position


def _read_sweeps(stream, stop_event, on_sweep):
    timestamp = None
    measurements = []
    pending = b""
    chunks = queue.Queue()

    def read_pipe():
        # A blocking read in a daemon thread works for subprocess pipes on
        # Windows, where selectors cannot wait on ordinary pipe handles.
        try:
            while chunk := os.read(stream.fileno(), 65536):
                chunks.put(chunk)
        except OSError:
            pass
        finally:
            chunks.put(None)

    threading.Thread(target=read_pipe, daemon=True).start()
    while not stop_event.is_set():
        try:
            chunk = chunks.get(timeout=0.2)
        except queue.Empty:
            continue
        if chunk is None:
            if measurements:
                on_sweep(sorted(measurements))
            return
        *lines, pending = (pending + chunk).split(b"\n")
        for line in lines:
            fields = line.split(b",")
            if len(fields) < 7:
                continue
            current = tuple(fields[:2])
            if timestamp is not None and current != timestamp and measurements:
                on_sweep(sorted(measurements))
                measurements = []
            timestamp = current
            try:
                start, width = float(fields[2]), float(fields[4])
                for index, field in enumerate(fields[6:]):
                    power = float(field)
                    if math.isfinite(power):
                        measurements.append((start + (index + 0.5) * width, power))
            except ValueError:
                continue
