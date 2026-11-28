#!/usr/bin/python3
import argparse
import csv
import subprocess
import sys

PRESETS = {"sub-ghz": "300:1000", "2.4-ghz": "2400:2500", "5-ghz": "5150:5925", "wide": "100:6000"}


def show_peaks(timestamp, measurements):
    if not measurements:
        return
    peaks = sorted(measurements, reverse=True)[:5]
    values = "  |  ".join(f"{hz / 1e6:.2f} MHz {db:.1f} dB" for db, hz in peaks)
    print(f"{timestamp[1].strip()}  {values}", flush=True)


def display(rows):
    timestamp = None
    measurements = []
    for row in rows:
        if len(row) < 7:
            continue
        current = tuple(row[:2])
        if current != timestamp:
            if timestamp is not None:
                show_peaks(timestamp, measurements)
            timestamp = current
            measurements = []
        low, width = float(row[2]), float(row[4])
        measurements.extend(
            (float(db), low + (index + 0.5) * width)
            for index, db in enumerate(row[6:])
        )
    if timestamp is not None:
        show_peaks(timestamp, measurements)


def main():
    parser = argparse.ArgumentParser(description="Receive-only HackRF spectrum monitor")
    parser.add_argument("range", nargs="?", default="sub-ghz", help="preset or LOW:HIGH in MHz")
    args = parser.parse_args()
    band = PRESETS.get(args.range, args.range)
    try:
        low, high = map(int, band.split(":"))
        if not 1 <= low < high <= 6000:
            raise ValueError
    except ValueError:
        parser.error("choose sub-ghz, 2.4-ghz, 5-ghz, wide, or enter LOW:HIGH within 1–6000 MHz")

    print(f"Sweeping {low}–{high} MHz. Strongest bins per sweep, relative power. Ctrl+C to stop.", flush=True)
    command = ["hackrf_sweep", "-f", band, "-w", "500000", "-l", "16", "-g", "16",
               "-a", "0", "-p", "0", "-n", "-P", "estimate"]
    with subprocess.Popen(command, stdout=subprocess.PIPE, text=True) as sweep:
        try:
            display(csv.reader(sweep.stdout))
        except KeyboardInterrupt:
            if sweep.poll() is None:
                sweep.terminate()
            return 0
        return sweep.wait()


if __name__ == "__main__":
    sys.exit(main())
