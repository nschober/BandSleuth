"""Per-user setup and validation for the classifier's lab ranges."""

import os
from pathlib import Path
import tomllib

TEMPLATE = Path(__file__).with_name("classifier.toml")
DEFAULT_TEMPLATE = """# Authorized lab frequency ranges, as [lower_mhz, upper_mhz].
ranges_mhz = []
ai_name = "BandSleuth"
recording_folder = "~/BandSleuth"
skin = "dark"
# Automatically capture rising signals inside authorized lab ranges.
auto_capture_enabled = true
# Capture duration, sample rate, retrigger delay, and storage ceiling.
capture_duration_sec = 10
capture_sample_rate_hz = 2000000
capture_cooldown_sec = 60
max_capture_storage_mb = 2048

[hackrf]
lna_gain_db = 16
vga_gain_db = 16
rf_amp = false
antenna_power = false
# Optional serial number of the preferred HackRF receiver.
# device_serial = "0000000000000000"
"""


def config_path():
    base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "rf-spectrum" / "classifier.toml"


def prepare_config():
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("x", encoding="utf-8") as config:
            config.write(TEMPLATE.read_text(encoding="utf-8") if TEMPLATE.exists()
                         else DEFAULT_TEMPLATE)
    except FileExistsError:
        pass
    return path


def read_config():
    with prepare_config().open("rb") as config:
        return tomllib.load(config)


def validate_ranges(ranges):
    if not isinstance(ranges, list):
        raise ValueError("ranges_mhz must be a list of [lower, upper] pairs in MHz.")
    for bounds in ranges:
        if (not isinstance(bounds, list) or len(bounds) != 2
                or any(type(value) not in (int, float) for value in bounds)):
            raise ValueError("Each range must contain two numbers in MHz.")
        low, high = bounds
        if not 1 <= low < high <= 6000:
            raise ValueError("Each lab range must increase and lie within 1–6000 MHz.")
    return ranges


def configured(target_hz, candidate_hz):
    ranges = validate_ranges(read_config().get("ranges_mhz"))
    return any(low <= target_hz / 1e6 <= high and low <= candidate_hz / 1e6 <= high
               for low, high in ranges)


def load_settings():
    return validate_settings(read_config())


def validate_settings(settings):
    name = settings.get("ai_name", "BandSleuth")
    folder = settings.get("recording_folder", "~/BandSleuth")
    radio = settings.get("hackrf", {})
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 40:
        raise ValueError("ai_name must contain 1–40 characters.")
    if not isinstance(folder, str) or not folder.strip():
        raise ValueError("recording_folder must be a nonempty path.")
    folder = Path(folder).expanduser()
    if not folder.is_absolute():
        raise ValueError("recording_folder must be absolute or start with ~/.")
    if not isinstance(radio, dict):
        raise ValueError("Use a [hackrf] table for receiver settings.")
    lna = radio.get("lna_gain_db", 16)
    vga = radio.get("vga_gain_db", 16)
    amp = radio.get("rf_amp", False)
    power = radio.get("antenna_power", False)
    if type(lna) is not int or lna not in range(0, 41, 8):
        raise ValueError("HackRF lna_gain_db must be 0–40 in steps of 8.")
    if type(vga) is not int or vga not in range(0, 63, 2):
        raise ValueError("HackRF vga_gain_db must be 0–62 in steps of 2.")
    if type(amp) is not bool or type(power) is not bool:
        raise ValueError("HackRF rf_amp and antenna_power must be true or false.")
    capture_settings(settings)
    return name.strip(), folder, (lna, vga, amp, power)


def capture_settings(settings=None):
    """Return validated automatic-capture preferences with legacy defaults."""
    settings = read_config() if settings is None else settings
    defaults = {"auto_capture_enabled": True, "capture_duration_sec": 10,
                "capture_sample_rate_hz": 2_000_000, "capture_cooldown_sec": 60,
                "max_capture_storage_mb": 2048}
    values = {key: settings.get(key, default) for key, default in defaults.items()}
    if type(values["auto_capture_enabled"]) is not bool:
        raise ValueError("auto_capture_enabled must be true or false.")
    for key, low, high in (("capture_duration_sec", 1, 120),
                           ("capture_cooldown_sec", 0, 86400),
                           ("max_capture_storage_mb", 1, 1048576)):
        if type(values[key]) is not int or not low <= values[key] <= high:
            raise ValueError(f"{key} must be an integer from {low} to {high}.")
    if type(values["capture_sample_rate_hz"]) is not int or values["capture_sample_rate_hz"] not in (2_000_000, 4_000_000, 8_000_000, 10_000_000, 20_000_000):
        raise ValueError("capture_sample_rate_hz must be a supported HackRF sample rate.")
    validate_ranges(settings.get("ranges_mhz", []))
    return values


def receiver_flags(settings):
    lna, vga, amp, power = settings
    return ["-l", str(lna), "-g", str(vga), "-a", str(int(amp)), "-p", str(int(power))]


def load_skin():
    return read_config().get("skin", "dark")


def load_hackrf_serial():
    """Return the configured preferred HackRF serial, when one was selected."""
    radio = read_config().get("hackrf", {})
    serial = radio.get("device_serial") if isinstance(radio, dict) else None
    return serial.strip() if isinstance(serial, str) and serial.strip() else None
