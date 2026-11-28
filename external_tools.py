"""Optional desktop integrations for locally installed RF analysis tools."""

import json
import shutil
import subprocess


EXECUTABLES = {
    "rtl_433": ("rtl_433",),
    "GNU Radio Companion": ("gnuradio-companion",),
    "Universal Radio Hacker": ("urh", "urh.py"),
}


def executable(name):
    """Return the installed executable path, or None if unavailable."""
    return next((path for candidate in EXECUTABLES[name]
                 if (path := shutil.which(candidate))), None)


def launch(name):
    """Open a locally installed desktop application without blocking Tk."""
    path = executable(name)
    if path is None:
        raise FileNotFoundError(f"{name} is not installed or is not on PATH.")
    return subprocess.Popen([path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def decode_rtl_433(frequency_hz, timeout=20):
    """Listen near one selected frequency and return decoded telemetry.

    rtl_433 selects its own supported receiver; this requires a free radio.
    An empty result is reported honestly instead of presenting noise as data.
    """
    path = executable("rtl_433")
    if path is None:
        raise FileNotFoundError("rtl_433 is not installed or is not on PATH.")
    if not 1_000_000 <= int(frequency_hz) <= 6_000_000_000:
        raise ValueError("Choose a frequency between 1 MHz and 6 GHz.")
    process = subprocess.Popen(
        [path, "-f", str(int(frequency_hz)), "-F", "json"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        errors="replace",
    )
    try:
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            process.terminate()
            try:
                stdout, stderr = process.communicate(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                stdout, stderr = process.communicate()
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()
    packets = []
    for line in stdout.splitlines():
        try:
            packet = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(packet, dict):
            packets.append(packet)
    if packets:
        return packets
    detail = stderr.strip().splitlines()
    if process.returncode and detail:
        raise RuntimeError(detail[-1])
    return []
