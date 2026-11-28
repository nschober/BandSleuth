"""Edit desktop preferences while preserving the documented TOML file."""

import os
from pathlib import Path
import tempfile
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import tomlkit

from classifier_config import (capture_settings, prepare_config, read_config,
                               validate_ranges, validate_settings)
from skins import SKINS


def save_preferences(path, values):
    document = tomlkit.parse(path.read_text(encoding="utf-8"))
    for key, value in values.items():
        if key != "hackrf":
            document[key] = value
            continue
        if "hackrf" not in document:
            document["hackrf"] = tomlkit.table()
        document["hackrf"].update(value)
    contents = tomlkit.dumps(document)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         delete=False) as output:
            temporary = Path(output.name)
            output.write(contents)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


RANGE_PRESETS = (
    ("315 MHz ISM", (314.0, 316.0)),
    ("433 MHz ISM", (433.05, 434.79)),
    ("915 MHz ISM", (902.0, 928.0)),
    ("2.4 GHz", (2400.0, 2483.5)),
)


class SettingsDialog(tk.Toplevel):
    def __init__(self, parent, on_save, current_range=None):
        settings = read_config()
        path = prepare_config()
        super().__init__(parent)
        self.title("BandSleuth Settings")
        self.transient(parent)
        self.columnconfigure(0, weight=1)
        self.minsize(520, 0)
        self.path = path
        self.on_save = on_save
        self.current_range = current_range
        radio = settings.get("hackrf")
        radio = radio if isinstance(radio, dict) else {}
        self.name = tk.StringVar(value=settings.get("ai_name", "BandSleuth"))
        self.folder = tk.StringVar(value=settings.get("recording_folder", "~/BandSleuth"))
        self.skin = tk.StringVar(value=settings.get("skin", "dark"))
        self.lna = tk.StringVar(value=radio.get("lna_gain_db", 16))
        self.vga = tk.StringVar(value=radio.get("vga_gain_db", 16))
        self.amp = tk.BooleanVar(value=radio.get("rf_amp") is True)
        self.power = tk.BooleanVar(value=radio.get("antenna_power") is True)
        auto = capture_settings(settings)
        self.auto_capture = tk.BooleanVar(value=auto["auto_capture_enabled"])
        self.duration = tk.IntVar(value=auto["capture_duration_sec"])
        self.sample_rate = tk.IntVar(value=auto["capture_sample_rate_hz"])
        self.cooldown = tk.IntVar(value=auto["capture_cooldown_sec"])
        self.quota = tk.IntVar(value=auto["max_capture_storage_mb"])

        form = ttk.Frame(self, padding=14)
        form.grid(sticky="nsew")
        form.columnconfigure(1, weight=1)
        ttk.Label(form, text="AI display name").grid(row=0, column=0, sticky="w", pady=5)
        name_input = ttk.Entry(form, textvariable=self.name)
        name_input.grid(row=0, column=1, sticky="ew", padx=8)
        ttk.Label(form, text="Default skin").grid(row=1, column=0, sticky="w", pady=5)
        ttk.Combobox(form, state="readonly", textvariable=self.skin, values=tuple(SKINS),
                     width=14).grid(row=1, column=1, sticky="w", padx=8)
        ttk.Label(form, text="Recording folder").grid(row=2, column=0, sticky="w", pady=5)
        ttk.Entry(form, textvariable=self.folder).grid(row=2, column=1, sticky="ew", padx=8)
        ttk.Button(form, text="Browse…", command=self.browse).grid(row=2, column=2)
        ttk.Label(form, text="Lab ranges in MHz, one LOW:HIGH pair per line").grid(
            row=3, columnspan=3, sticky="w", pady=(12, 3))
        self.ranges = tk.Text(form, height=4, width=36, wrap="none",
                              bg=parent.colors["text_bg"], fg=parent.colors["text_fg"],
                              insertbackground=parent.colors["text_fg"])
        self.ranges.grid(row=4, columnspan=3, sticky="ew")
        try:
            ranges = validate_ranges(settings.get("ranges_mhz", []))
        except ValueError:
            ranges = []
        self.ranges.insert("1.0", "\n".join(f"{low}:{high}" for low, high in ranges))
        preset_box = ttk.Frame(form)
        preset_box.grid(row=5, columnspan=3, sticky="ew", pady=(5, 0))
        ttk.Label(preset_box, text="Quick ranges:").pack(side="left", padx=(0, 6))
        for label, bounds in RANGE_PRESETS:
            ttk.Button(preset_box, text=label,
                       command=lambda value=bounds: self.toggle_range(value)).pack(side="left", padx=2)
        ttk.Button(preset_box, text="Match Current Scan Range",
                   command=self.match_current_range).pack(side="left", padx=(8, 0))

        radio_box = ttk.LabelFrame(form, text="HackRF receive settings", padding=8)
        radio_box.grid(row=6, columnspan=3, sticky="ew", pady=12)
        for index, (label, variable, values) in enumerate((
            ("LNA gain (dB)", self.lna, tuple(range(0, 41, 8))),
            ("VGA gain (dB)", self.vga, tuple(range(0, 63, 2))),
        )):
            ttk.Label(radio_box, text=label).grid(row=0, column=index * 2, padx=(0, 6))
            ttk.Combobox(radio_box, state="readonly", textvariable=variable, values=values,
                         width=5).grid(row=0, column=index * 2 + 1, padx=(0, 14))
        ttk.Checkbutton(radio_box, text="RF amplifier", variable=self.amp).grid(
            row=1, column=0, columnspan=2, sticky="w", pady=(5, 0))
        ttk.Checkbutton(radio_box, text="Antenna port power", variable=self.power).grid(
            row=1, column=2, columnspan=2, sticky="w", pady=(5, 0))
        capture_box = ttk.LabelFrame(form, text="Automatic lab-range captures", padding=8)
        capture_box.grid(row=7, columnspan=3, sticky="ew", pady=(0, 10))
        ttk.Checkbutton(capture_box, text="Capture detected signals in lab ranges",
                        variable=self.auto_capture).grid(row=0, columnspan=4, sticky="w")
        for row, label, variable, minimum, maximum in (
            (1, "Duration (seconds)", self.duration, 1, 120),
            (2, "Cooldown (seconds)", self.cooldown, 0, 86400),
            (3, "Capture storage limit (MB)", self.quota, 1, 1048576),
        ):
            ttk.Label(capture_box, text=label).grid(row=row, column=0, sticky="w", pady=3)
            ttk.Spinbox(capture_box, textvariable=variable, from_=minimum, to=maximum,
                        width=10).grid(row=row, column=1, sticky="w", padx=8)
        ttk.Label(capture_box, text="Sample rate").grid(row=4, column=0, sticky="w", pady=3)
        ttk.Combobox(capture_box, state="readonly", textvariable=self.sample_rate,
                     values=(2_000_000, 4_000_000, 8_000_000, 10_000_000, 20_000_000),
                     width=12).grid(row=4, column=1, sticky="w", padx=8)
        ttk.Label(form, text=str(path), wraplength=475).grid(row=8, columnspan=3, sticky="w")
        buttons = ttk.Frame(form)
        buttons.grid(row=9, columnspan=3, sticky="e", pady=(12, 0))
        ttk.Button(buttons, text="Cancel", command=self.destroy).pack(side="left", padx=6)
        ttk.Button(buttons, text="Save", command=self.save).pack(side="left")
        self.bind("<Escape>", lambda _: self.destroy())
        name_input.focus_set()
        self.grab_set()

    def browse(self):
        selected = filedialog.askdirectory(parent=self)
        if selected:
            self.folder.set(selected)

    def current_ranges(self):
        ranges = []
        for line in self.ranges.get("1.0", "end").splitlines():
            if line.strip():
                low, high = line.split(":")
                ranges.append((float(low), float(high)))
        return ranges

    def set_ranges(self, ranges):
        self.ranges.delete("1.0", "end")
        self.ranges.insert("1.0", "\n".join(f"{low:g}:{high:g}" for low, high in ranges))

    def toggle_range(self, bounds):
        """Add or remove one standard range without disturbing manual entries."""
        try:
            ranges = self.current_ranges()
        except ValueError:
            messagebox.showerror("Lab ranges", "Complete each manual range as LOW:HIGH first.",
                                 parent=self)
            return
        if bounds in ranges:
            ranges.remove(bounds)
        else:
            ranges.append(bounds)
        self.set_ranges(ranges)

    def match_current_range(self):
        if self.current_range is None:
            messagebox.showinfo("Lab ranges", "Choose a scan range first.", parent=self)
            return
        self.set_ranges([self.current_range])

    def save(self):
        try:
            ranges = []
            for line in self.ranges.get("1.0", "end").splitlines():
                if line.strip():
                    low, high = line.split(":")
                    ranges.append([float(low), float(high)])
            values = {
                "ai_name": self.name.get().strip(), "recording_folder": self.folder.get().strip(),
                "skin": self.skin.get(), "ranges_mhz": validate_ranges(ranges),
                "auto_capture_enabled": self.auto_capture.get(),
                "capture_duration_sec": self.duration.get(),
                "capture_sample_rate_hz": self.sample_rate.get(),
                "capture_cooldown_sec": self.cooldown.get(),
                "max_capture_storage_mb": self.quota.get(),
                "hackrf": {"lna_gain_db": int(self.lna.get()), "vga_gain_db": int(self.vga.get()),
                           "rf_amp": self.amp.get(), "antenna_power": self.power.get()},
            }
            validate_settings(values)
            if values["skin"] not in SKINS:
                raise ValueError("Choose one of the five skins.")
            save_preferences(self.path, values)
        except (OSError, ValueError, RuntimeError, tomlkit.exceptions.TOMLKitError) as error:
            messagebox.showerror("Could not save settings", str(error), parent=self)
            return
        self.on_save(values["skin"])
        self.destroy()
