"""Report installed SDR hardware tools and optional decoding applications."""

import argparse
import importlib.util
import shutil
import subprocess
import sys


TOOLS = {
    "HackRF": ("hackrf_info", "hackrf_sweep", "hackrf_transfer"),
    "RTL-SDR": ("rtl_test", "rtl_sdr"),
    "rtl_433": ("rtl_433",),
    "GNU Radio": ("gnuradio-companion",),
    "Universal Radio Hacker": ("urh", "urh.py"),
    "SoapySDR": ("SoapySDRUtil",),
}


def probe():
    """Return a read-only inventory; no receiver is opened for streaming."""
    results = {}
    for group, names in TOOLS.items():
        results[group] = {name: shutil.which(name) for name in names}
    for module in ("numpy", "tkinter", "gnuradio", "SoapySDR", "urh"):
        try:
            available = importlib.util.find_spec(module) is not None
        except (ImportError, ValueError):
            available = False
        results[f"Python {module}"] = available
    return results


def main(argv=None):
    parser = argparse.ArgumentParser(description="Check BandSleuth dependencies and connected HackRFs")
    parser.add_argument("--devices", action="store_true", help="ask hackrf_info to enumerate attached devices")
    args = parser.parse_args(argv)
    results = probe()
    for group, value in results.items():
        if isinstance(value, dict):
            found = [f"{name}: {path}" for name, path in value.items() if path]
            missing = [name for name, path in value.items() if not path]
            print(f"{group}: {'; '.join(found) if found else 'unavailable'}")
            if missing:
                print(f"  missing: {', '.join(missing)}")
        else:
            print(f"{group}: {'available' if value else 'unavailable'}")
    if args.devices:
        command = results["HackRF"].get("hackrf_info")
        if command:
            try:
                output = subprocess.run([command], capture_output=True, text=True, timeout=5)
                print("\nHackRF devices:")
                print((output.stdout + output.stderr).strip() or f"hackrf_info exited {output.returncode}")
            except (OSError, subprocess.TimeoutExpired) as error:
                print(f"HackRF devices: {error}")
        else:
            print("HackRF devices: hackrf_info is unavailable")
    print("\nHackRF live sweeps require hackrf_sweep; HackRF I/Q capture requires hackrf_transfer.")
    print("SoapySDR Python bindings and a compatible driver enable Soapy live sweeps and I/Q capture.")
    print("rtl_433, GNU Radio Companion, and URH are optional desktop integrations.")
    return 0 if results["Python numpy"] and results["Python tkinter"] else 1


if __name__ == "__main__":
    sys.exit(main())
