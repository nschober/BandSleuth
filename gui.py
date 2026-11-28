#!/usr/bin/python3
import csv
import json
from datetime import datetime, timezone
import math
from pathlib import Path
import queue
import re
import subprocess
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from capture import capture, discover_soapy_devices
from capture_workflow import CapturePolicy, run_auto_capture
from baseline import Baseline
from baseline_store import load_baseline, profile_path, save_baseline
from classifier_config import (capture_settings, load_hackrf_serial, load_settings, load_skin,
                               prepare_config, read_config, validate_ranges)
from external_tools import decode_rtl_433, executable, launch
from inspect_signal import Identification, inspect_capture, inspect_identification, summarize
from scan import PRESETS
from sdr_recovery import free_sdr
from skins import SKINS, apply_skin
from settings_dialog import SettingsDialog, save_preferences
from spectrum_detection import detect_peaks


class Spectrum(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("BandSleuth")
        self.geometry("1080x740")
        self.minsize(780, 560)
        self.events = queue.SimpleQueue()
        self.stop_event = None
        self.sweep_stop_event = None
        self.pending_capture = None
        self.manual_capture_targets = set()
        self.inspect_queue = []
        self.inspect_all_active = False
        self.current_inspection_from_all = False
        self.capture_in_progress = False
        self.manual_stop_event = None
        self.signal_states = {}
        self.capture_paths = {}
        self.capture_sidecars = {}
        self.capture_times = {}
        self.capture_preferences = capture_settings({"ranges_mhz": []})
        self.capture_policy = None
        self.capture_folder = None
        self.scan_generation = 0
        self.recovery_in_progress = False
        self.inspecting = False
        self.recording = None
        self.samples = []
        self.peaks = []
        self.session_signals = {}
        self.identifications = {}
        self.active_target = None
        self.skin = tk.StringVar(value="dark")
        self.colors = apply_skin(self, "dark")
        self.baseline = Baseline()
        self.baseline_path = None
        self.last_rise_saved = {}
        self.band = tk.StringVar(value="sub-ghz")
        self.status = tk.StringVar(value="Choose a range and press Start.")
        self.bounds = (300, 1000)
        self.receiver = tk.StringVar(value="Default HackRF")
        self.receivers = {"Default HackRF": ("hackrf", None, None)}

        toolbar = ttk.Frame(self, padding=12)
        toolbar.pack(fill="x")
        ttk.Label(toolbar, text="Range (MHz)").pack(side="left", padx=(0, 8))
        self.range_box = ttk.Combobox(toolbar, textvariable=self.band, values=list(PRESETS), width=16)
        self.range_box.pack(side="left", padx=(0, 8))
        self.run_button = ttk.Button(toolbar, text="Start", command=self.toggle)
        self.run_button.pack(side="left")
        self.record_button = ttk.Button(toolbar, text="Record CSV", command=self.toggle_recording)
        self.record_button.pack(side="left", padx=(8, 0))
        ttk.Button(toolbar, text="Reset / Free SDR", command=self.reset_free_sdr).pack(
            side="left", padx=(8, 0))
        skin_picker = ttk.Combobox(toolbar, textvariable=self.skin, values=tuple(SKINS),
                                   state="readonly", width=11)
        skin_picker.pack(side="right")
        ttk.Label(toolbar, text="Skin").pack(side="right", padx=8)
        skin_picker.bind("<<ComboboxSelected>>", lambda _: self.switch_skin())
        self.recovery_message = tk.StringVar()
        self.recovery_bar = ttk.Frame(self, padding=(12, 6))
        ttk.Label(self.recovery_bar, textvariable=self.recovery_message).pack(side="left")
        ttk.Button(self.recovery_bar, text="Reset / Free SDR", command=self.reset_free_sdr).pack(
            side="right")
        status_bar = ttk.Label(self, textvariable=self.status, padding=(12, 5))
        status_bar.pack(side="bottom", fill="x")

        devices = ttk.Frame(self, padding=(12, 0, 12, 10))
        devices.pack(fill="x")
        ttk.Label(devices, text="Receiver").pack(side="left", padx=(0, 8))
        self.receiver_box = ttk.Combobox(devices, textvariable=self.receiver, state="readonly",
                                         width=42)
        self.receiver_box.pack(side="left")
        self.reload_button = ttk.Button(devices, text="Refresh receivers",
                                         command=self.reload_receivers)
        self.reload_button.pack(side="left", padx=8)
        self.reload_receivers()
        ttk.Button(devices, text="Settings", command=self.edit_classifier).pack(side="left")
        ttk.Button(devices, text="Memory", command=self.show_memory).pack(side="left", padx=8)

        self.plot = tk.Canvas(self, bg=self.colors["plot_bg"], highlightthickness=0, height=260)
        self.plot.pack(fill="both", expand=True, padx=12)
        self.plot.bind("<Configure>", lambda _: self.draw())
        self.plot.bind("<Button-1>", self.select_marker)
        lower = ttk.Panedwindow(self, orient="horizontal")
        lower.pack(fill="x", padx=12, pady=10)
        peaks = ttk.Frame(lower, padding=(0, 0, 8, 0))
        lower.add(peaks, weight=1)
        ttk.Label(peaks, text="Signal markers").pack(anchor="w")
        table_frame = ttk.Frame(peaks)
        table_frame.pack(fill="x", pady=(4, 0))
        self.table = ttk.Treeview(table_frame, columns=("mhz", "db", "state", "match"),
                                  show="headings", height=7, selectmode="browse")
        for column, label, width in (
            ("mhz", "MHz", 87), ("db", "Power (dB)", 79),
            ("state", "Identification", 132), ("match", "Estimate / match", 150),
        ):
            self.table.heading(column, text=label)
            self.table.column(column, width=width, minwidth=55,
                              anchor="e" if column in ("mhz", "db") else "w")
        self.table.pack(side="left", fill="both", expand=True)
        table_scroll = ttk.Scrollbar(table_frame, orient="vertical", command=self.table.yview)
        table_scroll.pack(side="right", fill="y")
        self.table.configure(yscrollcommand=table_scroll.set)
        self.table.bind("<<TreeviewSelect>>", self.show_signal)
        self.table.bind("<Double-1>", self.open_or_inspect)
        self.inspect_button = ttk.Button(peaks, text="Inspect selected signal", command=self.inspect,
                                         state="disabled")
        self.inspect_button.pack(anchor="w", pady=(6, 0))
        self.inspect_all_button = ttk.Button(peaks, text="Inspect all signals",
                                             command=self.inspect_all, state="disabled")
        self.inspect_all_button.pack(anchor="w", pady=(4, 0))
        self.cancel_inspect_all_button = ttk.Button(
            peaks, text="Cancel Inspect All", command=self.cancel_inspect_all, state="disabled")
        self.cancel_inspect_all_button.pack(anchor="w", pady=(4, 0))
        self.open_button = ttk.Button(peaks, text="Open Capture", command=self.open_capture,
                                      state="normal")
        self.open_button.pack(anchor="w", pady=(4, 0))
        ttk.Button(peaks, text="Open Captures Folder", command=self.open_captures_folder).pack(
            anchor="w", pady=(4, 0))

        integrations = ttk.Frame(peaks)
        integrations.pack(fill="x", pady=(8, 0))
        self.rtl_button = ttk.Button(integrations, text="Decode with rtl_433",
                                     command=self.decode_selected)
        self.rtl_button.pack(side="left")
        if executable("rtl_433") is None:
            self.rtl_button.configure(state="disabled")
        tools = ttk.Frame(peaks)
        tools.pack(fill="x", pady=(5, 0))
        for name, label in (("GNU Radio Companion", "Open GNU Radio"),
                            ("Universal Radio Hacker", "Open URH")):
            button = ttk.Button(tools, text=label,
                                command=lambda tool=name: self.open_external(tool))
            button.pack(side="left", padx=(0, 6))
            if executable(name) is None:
                button.configure(state="disabled")

        panel = ttk.Frame(lower, padding=(8, 0, 0, 0))
        lower.add(panel, weight=1)
        self.ai_title = tk.StringVar(value="BandSleuth · On-device analysis")
        ttk.Label(panel, textvariable=self.ai_title).pack(anchor="w")
        ttk.Button(panel, text="Review I/Q file", command=self.review_file).pack(anchor="e")
        report_frame = ttk.Frame(panel)
        report_frame.pack(fill="both", expand=True, pady=(4, 0))
        self.notes = tk.Text(report_frame, height=8, width=32, wrap="word",
                             state="disabled", font="TkDefaultFont", padx=8, pady=6)
        self.notes.pack(side="left", fill="both", expand=True)
        report_scroll = ttk.Scrollbar(report_frame, orient="vertical", command=self.notes.yview)
        report_scroll.pack(side="right", fill="y")
        self.notes.configure(yscrollcommand=report_scroll.set)
        try:
            configured_skin = load_skin()
            if isinstance(configured_skin, str) and configured_skin in SKINS:
                self.skin.set(configured_skin)
        except (OSError, ValueError):
            pass  # read_settings displays configuration errors after building the UI.
        self.change_skin()
        self.note("Start a sweep to learn the usual power at each frequency.")
        self.read_settings()
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.after(75, self.poll)

    def change_skin(self):
        self.colors = apply_skin(self, self.skin.get())
        self.plot.configure(bg=self.colors["plot_bg"])
        self.notes.configure(bg=self.colors["text_bg"], fg=self.colors["text_fg"])
        self.draw()

    def switch_skin(self):
        self.change_skin()
        try:
            save_preferences(prepare_config(), {"skin": self.skin.get()})
        except (OSError, ValueError) as error:
            self.status.set(f"Could not save skin: {error}")

    def show_signal(self, _=None):
        self.update_inspect()
        selection = self.table.selection()
        if selection and (result := self.identifications.get(int(selection[0]))):
            self.note(result.report)
        self.draw()

    def open_or_inspect(self, _=None):
        self.open_capture()

    def open_capture(self):
        selection = self.table.selection()
        if selection and (path := self.capture_paths.get(int(selection[0]))):
            self.review_file(path)
        elif selection:
            self.status.set("No saved capture for this signal. Capturing it now…")
            self.inspect()
        else:
            self.review_file()

    def open_captures_folder(self):
        settings = self.read_settings()
        folder = (settings[0] if settings else Path("~/BandSleuth").expanduser()) / "captures"
        try:
            folder.mkdir(parents=True, exist_ok=True)
            subprocess.Popen(["xdg-open", str(folder)], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
        except OSError as error:
            self.status.set(f"Could not open captures folder: {error}")

    def select_marker(self, event):
        left, right = 62, self.plot.winfo_width() - 20
        if not self.table.get_children() or right <= left:
            return
        low, high = self.bounds
        frequency = (low + (event.x - left) / (right - left) * (high - low)) * 1e6
        closest = min(self.table.get_children(), key=lambda row: abs(int(row) - frequency))
        if abs(int(closest) - frequency) <= 12 * (high - low) * 1e6 / (right - left):
            self.table.selection_set(closest)
            self.table.see(closest)

    def render_signals(self):
        selected = self.table.selection()
        rows = dict(self.session_signals)
        for hz in self.identifications:
            rows.setdefault(hz, None)
        for hz in self.signal_states:
            rows.setdefault(hz, None)
        for row in self.table.get_children():
            if int(row) not in rows:
                self.table.delete(row)
        for index, (hz, db) in enumerate(rows.items()):
            row = str(hz)
            result = self.identifications.get(hz)
            status = "Inspecting…" if hz == self.active_target else self.signal_states.get(
                hz, result.status if result else "Detected")
            match = (result.protocol or result.modulation or "") if result else ""
            values = (f"{hz / 1e6:.3f}", f"{db:.1f}" if db is not None else "—", status, match)
            if self.table.exists(row):
                self.table.item(row, values=values)
                self.table.move(row, "", index)
            else:
                self.table.insert("", index, iid=row, values=values)
        if rows and (not selected or not self.table.exists(selected[0])):
            self.table.selection_set(str(next(iter(rows))))
        self.update_inspect()

    def reload_receivers(self, recover=True):
        try:
            result = subprocess.run(["hackrf_info"], capture_output=True, text=True, timeout=2)
            serials = re.findall(r"^Serial number:\s+([0-9a-fA-F]+)\s*$",
                                 result.stdout, flags=re.MULTILINE)
            if recover and self.is_sdr_busy_error(result.stderr):
                self.start_sdr_recovery(result.stderr)
        except (OSError, subprocess.TimeoutExpired):
            serials = []
        selected = self.receiver.get()
        preferred_serial = load_hackrf_serial()
        self.receivers = {"Default HackRF": ("hackrf", None, None)}
        self.receivers.update({f"HackRF · {serial}": ("hackrf", serial, None)
                               for serial in serials})
        for index, device in enumerate(discover_soapy_devices(), 1):
            name = device.get("label") or device.get("driver") or "receiver"
            self.receivers[f"Soapy · {name} ({index})"] = ("soapy", None, device)
        self.receiver_box.configure(values=list(self.receivers))
        preferred_name = f"HackRF · {preferred_serial}" if preferred_serial else None
        if preferred_name in self.receivers:
            self.receiver.set(preferred_name)
        elif selected in self.receivers and (selected != "Default HackRF" or len(serials) != 1):
            self.receiver.set(selected)
        elif len(serials) == 1:
            self.receiver.set(f"HackRF · {serials[0]}")
        else:
            self.receiver.set("Default HackRF")

    @staticmethod
    def is_sdr_busy_error(detail):
        text = str(detail).lower()
        return ("-1000" in text or "libusb" in text or "device busy" in text
                or "resource busy" in text or "resource temporarily unavailable" in text)

    def show_recovery_banner(self, message):
        self.recovery_message.set(message)
        if not self.recovery_bar.winfo_manager():
            if hasattr(self, "plot"):
                self.recovery_bar.pack(fill="x", before=self.plot)
            else:
                self.recovery_bar.pack(fill="x")

    def reset_free_sdr(self):
        self.start_sdr_recovery("Reset requested. Releasing HackRF tools…")

    def start_sdr_recovery(self, reason):
        if self.recovery_in_progress:
            return
        self.recovery_in_progress = True
        if self.stop_event is not None:
            self.stop_event.set()
        if self.sweep_stop_event is not None:
            self.sweep_stop_event.set()
        self.show_recovery_banner(f"HackRF needs recovery: {str(reason).strip()}" )

        def work():
            self.events.put(("sdr_recovered", free_sdr()))

        threading.Thread(target=work, daemon=True).start()

    def edit_classifier(self):
        try:
            SettingsDialog(self, self.apply_preferences, self.current_scan_range())
        except (OSError, ValueError) as error:
            messagebox.showerror("BandSleuth Settings", str(error), parent=self)

    def current_scan_range(self):
        """Return the active range selector value, including a not-yet-started preset."""
        value = PRESETS.get(self.band.get().strip(), self.band.get().strip())
        try:
            low, high = (float(part) for part in value.split(":"))
            return (low, high) if 1 <= low < high <= 6000 else None
        except ValueError:
            return None

    def apply_preferences(self, skin):
        self.skin.set(skin)
        self.change_skin()
        self.read_settings()
        if self.stop_event is None and not self.inspecting:
            self.status.set("Settings saved.")

    def read_settings(self):
        try:
            name, folder, radio = load_settings()
            self.capture_preferences = capture_settings()
        except (OSError, ValueError, RuntimeError) as error:
            self.status.set("Check Settings before continuing.")
            self.note(str(error))
            return None
        self.ai_title.set(f"{name} · On-device analysis")
        return folder, radio

    def show_memory(self):
        window = tk.Toplevel(self)
        window.title("BandSleuth Memory")
        window.geometry("650x440")
        text = tk.Text(window, wrap="word", padx=12, pady=12, font="TkDefaultFont")
        scrollbar = ttk.Scrollbar(window, orient="vertical", command=text.yview)
        scrollbar.pack(side="right", fill="y")
        text.configure(yscrollcommand=scrollbar.set)
        text.pack(fill="both", expand=True)
        if self.baseline_path is None:
            text.insert("end", "Start a scan to load memory for that receiver and frequency range.")
        else:
            low, high = self.bounds
            text.insert("end", f"{low:g}–{high:g} MHz · {self.baseline.sweeps:,} sweeps observed\n\n")
            if not self.baseline.history:
                text.insert("end", "I haven’t saved any notable rises or inspections for this range yet.")
            for entry in reversed(self.baseline.history):
                text.insert("end", f"{entry['timestamp']}  ·  {entry['kind']}\n{entry['details']}\n\n")
        text.configure(state="disabled")

    def persist_memory(self):
        try:
            save_baseline(self.baseline_path, self.baseline)
        except OSError as error:
            self.status.set(f"Could not save learned baseline: {error}")

    def lock_receivers(self, locked):
        self.receiver_box.configure(state="disabled" if locked else "readonly")
        self.reload_button.configure(state="disabled" if locked else "normal")

    def note(self, message):
        self.notes.configure(state="normal")
        self.notes.delete("1.0", "end")
        self.notes.insert("1.0", message)
        self.notes.configure(state="disabled")

    def toggle(self):
        if self.stop_event is not None:
            self.stop_event.set()
            if self.sweep_stop_event is not None:
                self.sweep_stop_event.set()
            self.run_button.configure(state="disabled")
            self.status.set("Stopping…")
            return
        band = PRESETS.get(self.band.get().strip(), self.band.get().strip())
        try:
            low, high = map(int, band.split(":"))
            if not 1 <= low < high <= 6000:
                raise ValueError
        except ValueError:
            self.status.set("Enter LOW:HIGH within 1–6000 MHz.")
            return
        settings = self.read_settings()
        if settings is None:
            return
        folder, radio = settings
        preferences = dict(self.capture_preferences)
        self.bounds = low, high
        backend, serial, device_args = self.receivers[self.receiver.get()]
        receiver_key = serial if backend == "hackrf" else self.receiver.get()
        self.baseline_path = profile_path(low, high, receiver_key)
        if radio != (16, 16, False, False):
            radio_tag = "-".join(str(int(value)) for value in radio)
            self.baseline_path = self.baseline_path.with_stem(f"{self.baseline_path.stem}-{radio_tag}")
        self.baseline = load_baseline(self.baseline_path)
        self.scan_generation += 1
        generation = self.scan_generation
        memory_path = self.baseline_path
        self.baseline_start = self.baseline.sweeps
        self.last_rise_saved.clear()
        self.identifications.clear()
        self.signal_states.clear()
        self.session_signals.clear()
        self.inspect_queue.clear()
        self.inspect_all_active = False
        self.current_inspection_from_all = False
        self.capture_paths.clear()
        self.capture_sidecars.clear()
        self.pending_capture = None
        self.capture_folder = folder / "captures"
        self.capture_policy = CapturePolicy(
            validate_ranges(read_config().get("ranges_mhz", [])),
            preferences["capture_cooldown_sec"], preferences["max_capture_storage_mb"],
            fallback_ranges_mhz=((low, high),))
        self.refresh([])
        if self.baseline_start:
            self.note(f"I remember this range from {self.baseline_start:,} previous sweeps.")
        self.stop_event = threading.Event()
        stop = self.stop_event
        self.range_box.configure(state="disabled")
        self.lock_receivers(True)
        self.run_button.configure(text="Stop")
        self.status.set(f"Starting {self.receiver.get()}…")
        self.update_inspect()

        def work():
            try:
                while not stop.is_set():
                    sweep_stop = threading.Event()
                    self.sweep_stop_event = sweep_stop
                    capture(f"{low}:{high}", sweep_stop,
                            lambda samples: self.events.put(
                                ("sweep", (datetime.now(timezone.utc), samples))
                            ),
                            lambda error: self.events.put(("error", error)),
                            serial=serial, radio=radio, backend=backend,
                            device_args=device_args)
                    if stop.is_set():
                        break
                    request = self.pending_capture
                    self.pending_capture = None
                    if request is None:
                        break
                    target, db, snr, manual = request
                    self.capture_in_progress = True
                    self.events.put(("capture_state", (target, f"Capturing ({preferences['capture_duration_sec']}s)...")))
                    try:
                        path = run_auto_capture(
                            target, folder, duration_sec=preferences["capture_duration_sec"],
                            sample_rate_hz=preferences["capture_sample_rate_hz"],
                            serial=serial, radio=radio, backend=backend, device_args=device_args,
                            snr_db=snr, stop_event=stop)
                        if not path.exists() or path.stat().st_size <= 0:
                            raise RuntimeError(f"Capture file was not written: {path}")
                        self.events.put(("captured", (target, path)))
                        self.events.put(("capture_state", (target, "Identifying...")))
                        threading.Thread(target=self.identify_capture,
                                         args=(target, path, memory_path, generation), daemon=True).start()
                    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
                        self.capture_policy.release(target)
                        self.events.put(("capture_error", (target, str(error))))
                    finally:
                        self.capture_in_progress = False
            except (OSError, ValueError, RuntimeError) as error:
                self.events.put(("error", str(error)))
            finally:
                self.sweep_stop_event = None
                self.events.put(("done", None))

        threading.Thread(target=work, daemon=True).start()

    def poll(self):
        latest = None
        finished = False
        while not self.events.empty():
            kind, value = self.events.get_nowait()
            if kind == "sweep":
                timestamp, latest = value
                if self.recording is not None and timestamp >= self.recording_started:
                    low, high = self.bounds
                    self.write_record(
                        (timestamp.isoformat(), "sweep", round(hz), f"{db:.2f}", "")
                        for hz, db in latest if low <= hz / 1e6 <= high and math.isfinite(db)
                    )
            elif kind == "error":
                self.status.set(value)
                if self.is_sdr_busy_error(value):
                    self.start_sdr_recovery(value)
            elif kind == "capture_state":
                target, state = value
                self.signal_states[target] = state
                self.status.set(f"{target / 1e6:.3f} MHz · {state}")
                self.render_signals()
            elif kind == "captured":
                target, path = value
                self.capture_paths[target] = Path(path)
                self.capture_sidecars[target] = Path(path).with_suffix(".json")
                self.signal_states[target] = "Captured"
                self.status.set(f"I captured {target / 1e6:.3f} MHz and saved {path}.")
                self.note(f"I captured {target / 1e6:.3f} MHz and saved it to\n{path}")
                self.render_signals()
            elif kind == "identified":
                target, result, memory_path, generation = value
                details = f"{target / 1e6:.3f} MHz\n{result.status}\n{result.report}"
                if generation != self.scan_generation:
                    try:
                        historical = load_baseline(memory_path)
                        historical.remember(datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                            "Automatic inspection", details)
                        save_baseline(memory_path, historical)
                    except OSError as error:
                        self.status.set(f"Could not save inspection memory: {error}")
                    continue
                self.identifications[target] = result
                self.signal_states[target] = result.status
                if target in self.manual_capture_targets:
                    self.manual_capture_targets.discard(target)
                    self.current_inspection_from_all = False
                    self.inspecting = False
                    self.manual_stop_event = None
                    self.active_target = None
                    if self.stop_event is None:
                        self.run_button.configure(state="normal")
                        self.lock_receivers(False)
                    if self.inspect_queue and self.inspect_all_active:
                        self.after(100, self.inspect_next)
                self.render_signals()
                self.draw()
                self.note(result.report)
                self.status.set(f"I identified {target / 1e6:.3f} MHz: {result.status}.")
                if self.baseline_path is not None:
                    self.baseline.remember(datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                           "Automatic inspection", details)
                    self.persist_memory()
            elif kind == "capture_error":
                target, error = value
                self.signal_states[target] = "Error"
                self.status.set(f"Capture failed at {target / 1e6:.3f} MHz: {error}")
                if target in self.manual_capture_targets:
                    self.manual_capture_targets.discard(target)
                    self.current_inspection_from_all = False
                    self.inspecting = False
                    self.manual_stop_event = None
                    self.active_target = None
                    if self.stop_event is None:
                        self.run_button.configure(state="normal")
                        self.lock_receivers(False)
                    if self.inspect_queue and self.inspect_all_active:
                        self.after(100, self.inspect_next)
                self.render_signals()
                if self.is_sdr_busy_error(error):
                    self.start_sdr_recovery(error)
            elif kind == "sdr_recovered":
                self.recovery_in_progress = False
                self.show_recovery_banner(value.summary())
                self.status.set(value.summary())
                self.reload_receivers(recover=False)
            elif kind == "done":
                finished = True
                self.stop_event = None
                self.range_box.configure(state="normal")
                self.lock_receivers(False)
                self.run_button.configure(text="Start", state="normal")
                if self.status.get() == "Stopping…":
                    self.status.set("Stopped. Select a peak to inspect.")
                self.update_inspect()
            elif kind == "review":
                self.inspecting = False
                if self.stop_event is None:
                    self.run_button.configure(state="normal")
                    self.lock_receivers(False)
                self.update_inspect()
                self.status.set("File review finished.")
                self.note(value)
            elif kind == "inspection":
                self.inspecting = False
                self.run_button.configure(state="normal")
                self.status.set("Inspection finished.")
                self.lock_receivers(False)
                timestamp, target, result = value
                self.active_target = None
                self.identifications[target] = result
                self.signal_states[target] = result.status
                self.render_signals()
                self.draw()
                report = f"{result.status}\n{result.report}"
                self.note(report)
                if self.baseline_path is not None:
                    self.baseline.remember(timestamp.isoformat(timespec="seconds"), "Inspection",
                                           f"{target / 1e6:.3f} MHz\n{report}")
                    self.persist_memory()
                if self.recording is not None and timestamp >= self.recording_started:
                    self.write_record([(timestamp.isoformat(), "inspection", target, "", report)])
                self.update_inspect()
        if latest is not None:
            self.refresh(latest)
            if (self.stop_event is not None and not self.stop_event.is_set()
                    and self.pending_capture is None and not self.capture_in_progress):
                self.status.set(f"Live · {len(self.samples):,} bins")
        if finished and self.baseline.sweeps > self.baseline_start:
            self.persist_memory()
        self.after(75, self.poll)

    def refresh(self, samples):
        low, high = self.bounds
        self.samples = sorted((hz, db) for hz, db in samples
                              if low <= hz / 1e6 <= high and math.isfinite(db))
        self.peaks = detect_peaks(self.samples)
        for hz, db in self.peaks:
            key = round(hz)
            # Keep one useful reading for every peak seen in this session;
            # new sweeps update a row instead of erasing it from the table.
            self.session_signals[key] = max(float(db), self.session_signals.get(key, -math.inf))
        self.render_signals()
        self.note(self.baseline.observe(self.samples))
        for hz, db in self.peaks:
            self.consider_auto_capture(round(hz), db)
        if self.baseline.strongest_rise is not None:
            delta, hz, db, mean = self.baseline.strongest_rise
            now = time.monotonic()
            if now - self.last_rise_saved.get(hz, -60) >= 30:
                self.last_rise_saved[hz] = now
                self.baseline.remember(datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                       "Signal rise", f"{hz / 1e6:.3f} MHz rose {delta:.1f} dB "
                                       f"({db:.1f} dB measured, {mean:.1f} dB typical).")
        self.draw()

    def consider_auto_capture(self, hz, db, now=None):
        """Gate a detected, baseline-rising peak and request receiver handoff."""
        hz = round(hz)
        if self.capture_policy is None:
            return False
        policy = self.capture_policy
        if not policy.in_range(hz):
            self.signal_states.setdefault(hz, "Outside lab range")
            self.render_signals()
            return False
        if not self.capture_preferences["auto_capture_enabled"] or self.stop_event is None:
            return False
        if (self.stop_event.is_set() or self.pending_capture is not None
                or self.sweep_stop_event is None or self.sweep_stop_event.is_set()):
            return False
        baseline = self.baseline.bins.get(float(hz)) or self.baseline.bins.get(hz)
        if baseline is None:
            return False
        mean, variance, count = baseline
        threshold = max(8, 3 * math.sqrt(variance))
        snr = db - mean
        if count < 8 or snr < threshold:
            return False
        decision = policy.claim(hz, self.capture_folder,
                                self.capture_preferences["capture_sample_rate_hz"],
                                self.capture_preferences["capture_duration_sec"], now=now)
        if decision == "Quota full":
            self.signal_states[hz] = "Quota full"
            self.status.set("Capture storage limit reached. Free space in the captures folder or raise the limit in Settings.")
            self.render_signals()
            return False
        if decision != "Capture":
            return False
        self.pending_capture = (hz, db, snr, False)
        self.signal_states[hz] = "Detected"
        if self.sweep_stop_event is not None:
            self.sweep_stop_event.set()
        self.render_signals()
        return True

    def identify_capture(self, target, path, memory_path, generation):
        try:
            metadata = json.loads(Path(path).with_suffix(".json").read_text(encoding="utf-8"))
            result = inspect_capture(path, metadata["center_hz"], metadata["sample_rate_hz"],
                                     target_hz=target)
        except (OSError, ValueError, RuntimeError, KeyError) as error:
            result = Identification("Unknown", f"I saved the capture but could not identify it: {error}")
        self.events.put(("identified", (target, result, memory_path, generation)))

    def draw(self):
        self.plot.delete("all")
        left, top = 62, 16
        right, bottom = self.plot.winfo_width() - 20, self.plot.winfo_height() - 35
        if right <= left or bottom <= top:
            return
        low, high = self.bounds
        powers = sorted(db for _, db in self.samples)
        floor = min(-100, 10 * math.floor(powers[0] / 10)) if powers else -100
        ceiling = max(-20, 10 * math.ceil(powers[-1] / 10)) if powers else -20
        for index in range(5):
            ratio = index / 4
            x = left + ratio * (right - left)
            y = bottom - ratio * (bottom - top)
            self.plot.create_line(left, y, right, y, fill=self.colors["plot_grid"])
            self.plot.create_text(left - 8, y, anchor="e", text=f"{floor + ratio * (ceiling - floor):.0f} dB", fill=self.colors["plot_text"])
            self.plot.create_text(x, bottom + 15, text=f"{low + ratio * (high - low):g}", fill=self.colors["plot_text"])
        self.plot.create_text(right, bottom + 28, anchor="e", text="MHz", fill=self.colors["plot_text"])
        pixels = {}
        for hz, db in self.samples:
            x = int(left + (hz / 1e6 - low) / (high - low) * (right - left))
            pixels[x] = max(pixels.get(x, floor), db)
        for x, db in pixels.items():
            y = bottom - (db - floor) / (ceiling - floor) * (bottom - top)
            self.plot.create_line(x, bottom, x, y, fill=self.colors["plot_trace"])

        selection = self.table.selection()
        for row in self.table.get_children():
            hz = int(row)
            x = left + (hz / 1e6 - low) / (high - low) * (right - left)
            result = self.identifications.get(hz)
            state = self.signal_states.get(hz, result.status if result else "")
            marker = {
                "Verified": "plot_verified",
                "Possible": "plot_possible",
                "Unknown": "plot_unknown",
                "Outside lab range": "plot_unknown",
                "Error": "plot_unknown",
            }.get(state.split(" (")[0], "plot_marker")
            color = self.colors[marker]
            self.plot.create_polygon(x - 4, top, x + 4, top, x, top + 8, fill=color)
            if selection and row == selection[0]:
                self.plot.create_line(x, top + 8, x, bottom, fill=color, dash=(3, 4))

    def review_file(self, path=None):
        if self.inspecting:
            messagebox.showinfo("Review I/Q file", "Wait for the active inspection to finish.", parent=self)
            return
        selected_capture = isinstance(path, (str, Path))
        if not selected_capture:
            settings = self.read_settings()
            initial = str((settings[0] if settings else Path("~/BandSleuth").expanduser()) / "captures")
            path = filedialog.askopenfilename(
                parent=self, title="Open interleaved signed 8-bit I/Q", initialdir=initial,
                filetypes=[("HackRF signed I/Q", "*.cs8"), ("All files", "*")])
        if not path:
            return
        sidecar = Path(path).with_suffix(".json")
        metadata = None
        if sidecar.exists():
            try:
                metadata = json.loads(sidecar.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                pass
        rate = metadata.get("sample_rate_hz") if metadata else None
        if rate is None:
            rate = simpledialog.askinteger("Sample rate", "Samples per second from the recording metadata",
                                           minvalue=1_000, maxvalue=20_000_000, parent=self)
        if rate is None:
            return

        self.inspecting = True
        if self.stop_event is None:
            self.run_button.configure(state="disabled")
            self.lock_receivers(True)
        self.update_inspect()
        self.status.set("Analyzing I/Q file…")

        def work():
            try:
                if metadata and metadata.get("center_hz"):
                    result = inspect_capture(path, metadata["center_hz"], rate)
                    saved = json.loads(sidecar.read_text(encoding="utf-8")) if sidecar.exists() else metadata
                    report = (f"Saved capture: {path}\n\nMetadata and saved analysis:\n"
                              f"{json.dumps(saved, indent=2, sort_keys=True)}\n\n"
                              f"Current analysis:\n{result.report}")
                else:
                    with open(path, "rb") as recording:
                        raw = recording.read(8_000_000)
                    report = summarize(raw, 0, 0, rate=rate, span=rate / 2)
                    if report.startswith("Peak "):
                        report = report.replace("Peak ", "Peak offset ", 1)
            except (OSError, ValueError) as error:
                report = str(error)
            self.events.put(("review", report))

        threading.Thread(target=work, daemon=True).start()

    def update_inspect(self):
        ready = not self.inspecting and self.table.selection()
        self.inspect_button.configure(state="normal" if ready else "disabled")
        if hasattr(self, "inspect_all_button"):
            self.inspect_all_button.configure(
                state="normal" if not self.inspecting and self.session_signals else "disabled")
        if hasattr(self, "cancel_inspect_all_button"):
            self.cancel_inspect_all_button.configure(
                state="normal" if self.inspect_queue or self.current_inspection_from_all else "disabled")
        selection = self.table.selection()
        self.open_button.configure(state="normal" if not self.inspecting else "disabled")
        if executable("rtl_433") is not None:
            self.rtl_button.configure(state="normal" if ready and self.stop_event is None else "disabled")

    def open_external(self, name):
        try:
            launch(name)
            self.status.set(f"Opened {name}.")
        except (OSError, ValueError) as error:
            messagebox.showerror(name, str(error), parent=self)

    def decode_selected(self):
        selection = self.table.selection()
        if not selection or self.stop_event is not None or self.inspecting:
            return
        target = int(selection[0])
        inspected = self.identifications.get(target)
        suggested_hz = inspected.peak_hz if inspected and inspected.peak_hz else target
        mhz = simpledialog.askfloat("rtl_433 frequency", "Tune to frequency (MHz)",
                                    initialvalue=round(suggested_hz / 1e6, 4),
                                    minvalue=1, maxvalue=6000, parent=self)
        if mhz is None:
            return
        target = round(mhz * 1e6)
        self.inspecting = True
        self.update_inspect()
        self.status.set(f"rtl_433 listening at {target / 1e6:.3f} MHz…")

        def work():
            try:
                packets = decode_rtl_433(target)
                if packets:
                    import json
                    report = "rtl_433 decoded telemetry:\n" + "\n".join(
                        json.dumps(packet, sort_keys=True) for packet in packets[:20])
                else:
                    report = "rtl_433 did not decode a packet during the listening window."
            except (OSError, ValueError, RuntimeError) as error:
                report = f"rtl_433: {error}"
            self.events.put(("review", report))

        threading.Thread(target=work, daemon=True).start()

    def inspect(self):
        selection = self.table.selection()
        if not selection or self.inspecting:
            return
        self.inspect_target(int(selection[0]))

    def inspect_all(self):
        """Capture each session peak sequentially without losing the session list."""
        if self.inspecting or self.inspect_queue:
            return
        targets = sorted(self.session_signals, key=lambda hz: self.session_signals[hz], reverse=True)
        if not targets:
            self.status.set("No session signals are available to inspect yet.")
            return
        self.inspect_queue = targets
        self.inspect_all_active = True
        self.status.set(f"Queued {len(targets)} session signals for inspection.")
        self.inspect_next()

    def cancel_inspect_all(self):
        """Cancel queued batch work without interrupting a file already recording."""
        queued = len(self.inspect_queue)
        self.inspect_queue.clear()
        self.inspect_all_active = False
        if self.current_inspection_from_all:
            self.status.set("Cancelled remaining inspections; the current capture will finish safely.")
        else:
            self.status.set(f"Cancelled {queued} queued signal inspection(s).")
        self.update_inspect()

    def inspect_next(self):
        if self.inspecting or not self.inspect_queue or not self.inspect_all_active:
            return
        # The scan worker creates its release event between captures. Waiting
        # one UI tick avoids queuing a request in the narrow handoff gap.
        if self.stop_event is not None and self.sweep_stop_event is None:
            self.after(100, self.inspect_next)
            return
        target = self.inspect_queue.pop(0)
        self.inspect_target(target, from_inspect_all=True)

    def inspect_target(self, target, from_inspect_all=False):
        if self.inspecting:
            return
        self.current_inspection_from_all = from_inspect_all
        settings = self.read_settings()
        if settings is None:
            return
        folder, radio = settings
        backend, serial, device_args = self.receivers[self.receiver.get()]
        self.inspecting = True
        self.update_inspect()
        self.manual_capture_targets.add(target)
        self.status.set(f"Capturing {target / 1e6:.3f} MHz for full inspection…")
        self.active_target = target
        self.render_signals()

        # The scan worker owns hackrf_sweep. Requesting a manual capture makes
        # it terminate and wait before it invokes the disk-backed transfer.
        if self.stop_event is not None:
            if self.pending_capture is not None or self.capture_in_progress:
                self.manual_capture_targets.discard(target)
                self.inspecting = False
                self.status.set("Another capture is already in progress. Try again in a moment.")
                self.update_inspect()
                return
            self.pending_capture = (target, None, 0.0, True)
            self.signal_states[target] = "Detected"
            if self.sweep_stop_event is not None:
                self.sweep_stop_event.set()
            self.status.set(f"Stopping sweep to capture {target / 1e6:.3f} MHz…")
            self.render_signals()
            return

        self.lock_receivers(True)
        self.run_button.configure(state="disabled")
        self.manual_stop_event = threading.Event()

        def work():
            try:
                self.events.put(("capture_state", (target, f"Capturing ({self.capture_preferences['capture_duration_sec']}s)...")))
                path = run_auto_capture(
                    target, folder, duration_sec=self.capture_preferences["capture_duration_sec"],
                    sample_rate_hz=self.capture_preferences["capture_sample_rate_hz"],
                    serial=serial, radio=radio, backend=backend, device_args=device_args,
                    stop_event=self.manual_stop_event)
                if not path.exists() or path.stat().st_size <= 0:
                    raise RuntimeError(f"Capture file was not written: {path}")
                self.events.put(("captured", (target, path)))
                self.events.put(("capture_state", (target, "Identifying...")))
                self.identify_capture(target, path, self.baseline_path, self.scan_generation)
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
                self.events.put(("capture_error", (target, str(error))))

        threading.Thread(target=work, daemon=True).start()

    def toggle_recording(self):
        if self.recording is not None:
            self.stop_recording()
            return
        settings = self.read_settings()
        if settings is None:
            return
        folder, _ = settings
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            messagebox.showerror("Recording folder", str(error), parent=self)
            return
        path = filedialog.asksaveasfilename(
            initialdir=str(folder),
            parent=self, title="Save spectrum recording", defaultextension=".csv",
            initialfile=datetime.now().strftime("rf-spectrum-%Y%m%d-%H%M%S.csv"),
            filetypes=[("CSV files", "*.csv")],
        )
        if not path:
            return
        try:
            self.recording = open(path, "w", newline="", encoding="utf-8")
            self.recording_started = datetime.now(timezone.utc)
            self.record_button.configure(text="Stop recording")
            self.write_record([("timestamp_utc", "record_type", "frequency_hz",
                                "relative_power_db", "inspection_report")])
        except OSError as error:
            messagebox.showerror("Recording error", str(error), parent=self)

    def write_record(self, rows):
        try:
            csv.writer(self.recording).writerows(rows)
            self.recording.flush()
        except OSError as error:
            self.stop_recording()
            messagebox.showerror("Recording error", str(error), parent=self)

    def stop_recording(self):
        if self.recording is None:
            return
        recording, self.recording = self.recording, None
        self.record_button.configure(text="Record CSV")
        try:
            recording.close()
        except OSError as error:
            messagebox.showerror("Recording error", str(error), parent=self)

    def close(self):
        if self.stop_event is not None:
            self.stop_event.set()
            self.after(75, self.close)
        elif self.inspecting:
            if self.manual_stop_event is not None:
                self.manual_stop_event.set()
            self.after(75, self.close)
        else:
            self.stop_recording()
            self.destroy()


if __name__ == "__main__":
    Spectrum().mainloop()
