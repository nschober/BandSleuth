# BandSleuth

BandSleuth is a local, receive-only spectrum survey and signal inspection app.
It uses an SDR to collect I/Q samples, estimates spectrum power with an FFT,
looks for peaks above the nearby noise floor, and inspects a selected signal.
The decoder reports a verified protocol when a supported frame checksum
matches or `rtl_433` decodes a model. Generic pulse and bitstream output
remains unverified evidence. Unknown transmissions remain unknown.

## Install

On Debian, Ubuntu, Kali Linux, or 64-bit Raspberry Pi OS, install BandSleuth
and its source-built HackRF and `rtl_433` tools with:

```text
./install.sh
```

The installer uses `sudo` only for apt packages, `/usr/local` SDR tools, and
udev/group configuration. It installs the application at
`~/.local/share/bandsleuth`, creates `~/.local/bin/bandsleuth`, and adds menu
and Desktop launchers. It preserves an existing
`~/.config/rf-spectrum/classifier.toml` and never deletes recordings.

Supported installer flags are `--prefix PATH`, `--rebuild-sources`,
`--skip-sources`, and `--non-interactive`. Use `./uninstall.sh` to remove the
per-user application; it asks separately before removing captures or RF
configuration. Add `--remove-data` or `--remove-config` for noninteractive
removal of those user files.

The installer adds the user to `plugdev` and `dialout`; log out and back in
before first HackRF use if those memberships were newly added. If a HackRF is
busy or returns libusb error `-1000`, use **Reset / Free SDR** in BandSleuth.
It stops stale HackRF tools and runs `hackrf_reset` when that utility is
available. `pkill -x hackrf_sweep` and `pkill -x hackrf_transfer` can also be
used from a terminal before reconnecting the device.

For a Python-only development setup, use Python 3.11 or newer from this
directory:

```text
python install.py
```

The installer creates `.venv` and installs the Python dependency, NumPy. It
prints the paths to `bandsleuth` and `bandsleuth-doctor`. On systems where
`python` names an older interpreter, run `python3 install.py` or the path to a
newer Python executable. A graphical Tk installation is required for the GUI;
it is normally bundled with Python on Windows and may be a separate OS package
on Linux. The installer does not change system packages or SDR drivers.

Install the SDR driver and command-line tools for your hardware using the
hardware vendor's instructions. HackRF live sweeps require `hackrf_sweep`,
and HackRF I/Q capture requires `hackrf_transfer`; both must be on `PATH`.
SoapySDR live sweeps and I/Q capture require the SoapySDR Python bindings and
a compatible device plugin, such as the RTL-SDR plugin for an RTL-SDR. On
Linux, give your user access to the SDR through the applicable device rules.
On macOS or Windows, install matching drivers and command-line utilities.
Run `bandsleuth-doctor --devices` to check dependencies and HackRF detection.
Use **Refresh receivers** in the GUI to enumerate SoapySDR devices.

`rtl_433`, GNU Radio Companion, and Universal Radio Hacker (URH) are optional
desktop integrations. BandSleuth can launch GNU Radio Companion or URH when
installed. Saved captures are passed to `rtl_433` when it is installed; its
JSON frames can verify a model and telemetry. The separate `rtl_433` action
listens on a selected frequency using a free, supported receiver and shows
JSON-decoded packets. The doctor also checks
RTL-SDR and SoapySDR utilities for setup. These tools are installed separately
from BandSleuth. Their absence does not prevent viewing a saved interleaved
signed 8-bit I/Q recording.

## Use

Run the installed `bandsleuth` command or `python gui.py` from this directory.
Choose a receiver and range, then press **Start**. Select a signal marker and
press **Inspect selected signal** for a short I/Q capture and analysis. Select
a marker and use **Decode with rtl_433** for an optional protocol decoder if a
compatible receiver is idle. Use the lab tool buttons to open GNU Radio
Companion or URH. Use **Review I/Q file** to inspect an existing raw recording;
enter its sample
rate from its metadata. The file review treats the recording's center as a
zero-Hz offset, so provide the center frequency separately when interpreting
absolute frequencies.

After a baseline has been learned, a rising peak inside a configured lab range
automatically stops the sweep, records 10 seconds of signed 8-bit I/Q at
2 Msps, and resumes the sweep while identification runs in the background.
The recording and JSON metadata are saved under the configured recording
folder's `captures/` subfolder. The signal table shows capture and
identification progress; select a saved signal and press **Open Capture** or
double-click its row to review its file and report. Signals outside lab ranges
remain visible with an **Outside lab range** marker. Settings control automatic
capture, duration, sample rate, cooldown, and capture storage limit. A full
folder pauses new automatic captures until space is freed or the limit changes.

Settings are copied on first run to a user configuration file at
`~/.config/rf-spectrum/classifier.toml` (or under `XDG_CONFIG_HOME`). Add
authorized ranges there before protocol inspection. These ranges limit
verification, while spectrum viewing remains available outside them. The
recording and learned-baseline files are stored in user-selected locations.
The Settings dialog includes quick buttons for 315 MHz, 433 MHz, 915 MHz,
and 2.4 GHz ISM ranges, plus a button that matches the selected scan range.

If a HackRF command remains busy or reports a libusb `-1000` error, BandSleuth
shows a recovery banner and releases stale `hackrf_sweep` and
`hackrf_transfer` processes before running `hackrf_reset` when that utility is
installed. **Reset / Free SDR** is also available in the toolbar for manual
recovery.

Define additional known packet formats in
`~/.config/rf-spectrum/protocols.toml` (or the same `XDG_CONFIG_HOME`
subdirectory). For example, this describes a synthetic OOK lab frame:

```toml
[[protocol]]
name = "My lab OOK frame"
modulation = "OOK"
symbol_rate = 1000
preamble_hex = "55 55 55 55 D3 91 C5 A7"
payload_bytes = 4
checksum = "crc16-ccitt-false"
checksum_bytes = 2
```

Supported modulation values are `OOK`, `ASK`, and `FSK`. Supported checksum
settings are `crc16-ccitt-false` with two bytes, `crc8` with one byte, and
`none` with zero bytes. Enter the actual symbol rate, preamble, payload size,
and checksum of the protocol being inspected. A `none` checksum produces a
**Possible** preamble match, never a **Verified** frame. The built-in synthetic
lab OOK frame remains available even when this file is absent.

BandSleuth reports physical measurements and supported frame matches. A
frequency or modulation estimate alone does not identify a device or prove a
protocol.
