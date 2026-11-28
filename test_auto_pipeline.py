"""Offline, synthetic checks for automatic capture and file identification.

Run with ``python3 -m unittest -v test_auto_pipeline``. No SDR is required.
"""

import binascii
import json
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

from lab_decoder import LAB_OOK_V1
from capture_workflow import CapturePolicy, run_auto_capture


RATE = 24_000
CENTER = 433_920_000


def write_cs8(path, samples):
    values = np.column_stack((np.real(samples), np.imag(samples)))
    path.write_bytes(np.clip(np.rint(values), -127, 127).astype(np.int8).tobytes())
    path.with_suffix(".json").write_text(json.dumps({
        "center_frequency_hz": CENTER, "sample_rate_hz": RATE,
    }), encoding="utf-8")


def lab_ook_samples():
    payload = bytes.fromhex("12 34 56 78")
    crc = binascii.crc_hqx(payload, 0xffff)
    packet = LAB_OOK_V1.preamble + payload + crc.to_bytes(2, "big")
    bits = np.unpackbits(np.frombuffer(packet, dtype=np.uint8))
    burst = np.repeat(np.r_[np.zeros(20, dtype=np.uint8), bits,
                            np.zeros(20, dtype=np.uint8)], RATE // 1000)
    pattern = np.tile(burst, 6)
    rng = np.random.default_rng(110)
    index = np.arange(pattern.size)
    return 48 * pattern * np.exp(2j * np.pi * 250 * index / RATE) + (
        rng.normal(0, 1, pattern.size) + 1j * rng.normal(0, 1, pattern.size))


def fsk_samples():
    rng = np.random.default_rng(111)
    symbols = rng.integers(0, 2, 650)
    # uint arithmetic would wrap negative tones.
    tones = np.repeat(2 * symbols.astype(np.int32) - 1, RATE // 1000)
    phase = np.cumsum(2 * np.pi * (250 + 1600 * tones) / RATE)
    active = 45 * np.exp(1j * phase)
    quiet = np.zeros(RATE // 10, dtype=np.complex64)
    return np.r_[quiet, active, quiet] + (
        rng.normal(0, 1, len(active) + 2 * len(quiet))
        + 1j * rng.normal(0, 1, len(active) + 2 * len(quiet)))


class FileIdentificationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)

    def test_ook_frame_is_verified_and_saved_to_sidecar(self):
        from inspect_signal import inspect_capture

        path = self.root / "ook.cs8"
        write_cs8(path, lab_ook_samples())
        result = inspect_capture(path, CENTER, RATE, target_hz=CENTER + 250)
        self.assertTrue(result.status.startswith("Verified"), result.report)
        self.assertIn("Synthetic lab OOK", result.report)
        self.assertTrue(result.features)
        sidecar = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
        self.assertIn("identification", sidecar)

    def test_decoder_uses_late_burst_instead_of_only_capture_start(self):
        from inspect_signal import inspect_capture

        rng = np.random.default_rng(113)
        leading_noise = rng.normal(0, 2, RATE * 3) + 1j * rng.normal(0, 2, RATE * 3)
        path = self.root / "late-ook.cs8"
        write_cs8(path, np.r_[leading_noise, lab_ook_samples()])
        result = inspect_capture(path, CENTER, RATE, target_hz=CENTER + 250)
        self.assertTrue(result.status.startswith("Verified"), result.report)
        self.assertIn("analysis window starts at sample", result.report)

    def test_fsk_features_and_modulation(self):
        from inspect_signal import inspect_capture

        path = self.root / "fsk.cs8"
        write_cs8(path, fsk_samples())
        result = inspect_capture(path, CENTER, RATE, target_hz=CENTER + 250)
        self.assertTrue(result.features, result.report)
        self.assertIn("FSK", result.report.upper())
        self.assertNotEqual(result.status, "Verified")

    def test_noise_rejected(self):
        from inspect_signal import inspect_capture

        rng = np.random.default_rng(112)
        path = self.root / "noise.cs8"
        write_cs8(path, rng.normal(0, 3, RATE) + 1j * rng.normal(0, 3, RATE))
        result = inspect_capture(path, CENTER, RATE, target_hz=CENTER + 250)
        self.assertEqual(result.status, "Unknown", result.report)

    def test_rtl_433_plugin_validates_json_frame_when_available(self):
        from inspect_signal import inspect_capture

        path = self.root / "rtl.cs8"
        write_cs8(path, fsk_samples())
        fake_packet = '{"model":"Test Sensor","id":7,"channel":2,"temperature_C":21.5}\n'
        with patch("shutil.which", return_value="/usr/bin/rtl_433"), patch(
            "subprocess.run") as run:
            run.return_value.stdout = fake_packet
            run.return_value.stderr = ""
            run.return_value.returncode = 0
            result = inspect_capture(path, CENTER, RATE, target_hz=CENTER + 250)
        self.assertTrue(result.status.startswith("Verified"), result.report)
        self.assertIn("Test Sensor", result.report)


class CaptureWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)

    def test_range_cooldown_and_storage_quota(self):
        folder = self.root / "captures"
        policy = CapturePolicy([[433.0, 434.0]], cooldown_sec=60,
                               max_storage_mb=1)
        self.assertEqual(policy.claim(435_000_000, folder, RATE, 1, now=100),
                         "Outside lab range")
        self.assertEqual(policy.claim(CENTER, folder, RATE, 1, now=100), "Capture")
        self.assertEqual(policy.claim(CENTER, folder, RATE, 1, now=101), "Cooldown")
        self.assertEqual(policy.claim(CENTER, folder, RATE, 1, now=161), "Capture")
        tiny = CapturePolicy([[433.0, 434.0]], max_storage_mb=0.001)
        self.assertEqual(tiny.claim(CENTER, folder, RATE, 1), "Quota full")

    def test_empty_ranges_use_active_scan_as_fallback(self):
        policy = CapturePolicy([], fallback_ranges_mhz=[(433.0, 434.0)])
        self.assertTrue(policy.in_range(CENTER))
        self.assertFalse(policy.in_range(435_000_000))

    def test_capture_writes_exact_cs8_and_sidecar(self):
        def fake_record(path, _center, _rate, count, _serial, _radio, _stop):
            write_cs8(path, lab_ook_samples()[:count])

        with patch("capture_workflow._record_hackrf", side_effect=fake_record):
            path = run_auto_capture(CENTER, self.root, duration_sec=0.5,
                                    sample_rate_hz=RATE, serial="fake-serial",
                                    snr_db=18.5)
        metadata = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
        self.assertEqual(path.stat().st_size, 2 * RATE // 2)
        self.assertEqual(metadata["center_hz"], CENTER)
        self.assertEqual(metadata["sample_rate_hz"], RATE)
        self.assertEqual(metadata["device_serial"], "fake-serial")
        self.assertEqual(metadata["snr_db"], 18.5)


class GuiWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.app = SimpleNamespace()
        self.app.capture_preferences = {
            "auto_capture_enabled": True,
            "capture_duration_sec": 10,
            "capture_sample_rate_hz": 2_000_000,
            "capture_cooldown_sec": 60,
            "max_capture_storage_mb": 2048,
        }
        self.app.capture_policy = CapturePolicy([[433.0, 434.0]], cooldown_sec=60)
        self.app.capture_folder = self.root / "captures"
        self.app.stop_event = threading.Event()
        self.app.sweep_stop_event = threading.Event()
        self.app.baseline = SimpleNamespace(bins={CENTER: (-70.0, 1.0, 10)})
        self.app.signal_states = {}
        self.app.pending_capture = None
        self.app.manual_capture_targets = set()
        self.app.manual_stop_event = None
        self.app.inspect_queue = []
        self.app.inspect_all_active = False
        self.app.current_inspection_from_all = False
        self.app.session_signals = {}
        self.app.render_signals = Mock()
        self.app.status = SimpleNamespace(set=Mock())

    def test_gate_marks_outside_and_stops_sweep_once(self):
        from gui import Spectrum

        outside = 435_000_000
        self.assertFalse(Spectrum.consider_auto_capture(self.app, outside, -35.0, now=100))
        self.assertEqual(self.app.signal_states[outside], "Outside lab range")
        self.assertTrue(Spectrum.consider_auto_capture(self.app, CENTER, -35.0, now=100))
        self.assertTrue(self.app.sweep_stop_event.is_set())
        self.assertEqual(self.app.pending_capture[0], CENTER)
        self.app.pending_capture = None
        self.app.sweep_stop_event.clear()
        self.assertFalse(Spectrum.consider_auto_capture(self.app, CENTER, -35.0, now=101))
        self.assertFalse(self.app.sweep_stop_event.is_set())

    def test_worker_releases_sweep_then_resumes_while_identifier_runs(self):
        from gui import Spectrum

        class Variable:
            def __init__(self, value):
                self.value = value

            def get(self):
                return self.value

            def set(self, value):
                self.value = value

        app = self.app
        app.band = Variable("433:434")
        app.receiver = Variable("Default HackRF")
        app.receivers = {"Default HackRF": ("hackrf", None, None)}
        app.status = Variable("")
        app.events = __import__("queue").SimpleQueue()
        app.range_box = SimpleNamespace(configure=Mock())
        app.run_button = SimpleNamespace(configure=Mock())
        app.lock_receivers = Mock()
        app.update_inspect = Mock()
        app.refresh = Mock()
        app.render_signals = Mock()
        app.draw = Mock()
        app.note = Mock()
        app.persist_memory = Mock()
        app.after = Mock()
        app.poll = Mock()
        app.identifications = {}
        app.capture_paths = {}
        app.capture_sidecars = {}
        app.capture_in_progress = False
        app.session_signals = {}
        app.inspect_queue = []
        app.last_rise_saved = {}
        app.read_settings = Mock(return_value=(self.root, (16, 16, False, False)))
        app.stop_event = None
        app.baseline_start = 8
        app.baseline.sweeps = 8
        app.baseline.remember = Mock()
        app.scan_generation = 0
        sweep_released = threading.Event()
        capture_started = threading.Event()
        release_capture = threading.Event()
        sweep_resumed = threading.Event()
        identifier_started = threading.Event()
        sweep_count = 0
        path = self.root / "captures" / "mock.cs8"

        def fake_sweep(_band, stop, on_sweep, _on_error, **_kwargs):
            nonlocal sweep_count
            sweep_count += 1
            if sweep_count == 1:
                on_sweep([(CENTER, -35.0)])
                self.assertTrue(stop.wait(2), "Capture did not stop sweep")
                sweep_released.set()
            else:
                sweep_resumed.set()
                app.stop_event.wait(2)

        def fake_capture(*_args, **_kwargs):
            self.assertTrue(sweep_released.is_set(), "Capture began before sweep released")
            capture_started.set()
            self.assertTrue(release_capture.wait(2), "Test did not release capture")
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(b"\x01\x00")
            path.with_suffix(".json").write_text("{}", encoding="utf-8")
            return path

        def fake_identify(target, saved, memory_path, generation):
            identifier_started.set()
            from inspect_signal import Identification
            app.events.put(("identified", (target, Identification(
                "Verified", f"Mock frame from {saved}", protocol="Mock"),
                memory_path, generation)))

        app.identify_capture = fake_identify
        with patch("gui.load_baseline", return_value=app.baseline), patch(
            "gui.profile_path", return_value=self.root / "baseline.json"), patch(
            "gui.read_config", return_value={"ranges_mhz": [[433.0, 434.0]]}), patch(
            "gui.capture", side_effect=fake_sweep), patch(
            "gui.run_auto_capture", side_effect=fake_capture):
            start = time.monotonic()
            Spectrum.toggle(app)
            self.assertLess(time.monotonic() - start, 0.5, "GUI start blocked")
            kind, _ = app.events.get(timeout=2)
            self.assertEqual(kind, "sweep")
            self.assertTrue(Spectrum.consider_auto_capture(app, CENTER, -35.0,
                                                            now=100))
            self.assertTrue(capture_started.wait(2))
            self.assertFalse(sweep_resumed.is_set())
            Spectrum.poll(app)
            self.assertEqual(app.signal_states[CENTER], "Capturing (10s)...")
            release_capture.set()
            self.assertTrue(identifier_started.wait(2))
            self.assertTrue(sweep_resumed.wait(2))
            Spectrum.poll(app)
            self.assertEqual(app.signal_states[CENTER], "Verified")
            self.assertEqual(app.capture_paths[CENTER], path)
            self.assertEqual(app.identifications[CENTER].protocol, "Mock")
            app.stop_event.set()
            app.sweep_stop_event.set()
            self.assertEqual(app.events.get(timeout=2)[0], "done")

    def test_manual_inspection_saves_decodes_and_open_capture_uses_saved_file(self):
        """The button path uses disk capture even when no sweep is running."""
        from gui import Spectrum

        class Variable:
            def __init__(self, value=""):
                self.value = value
            def get(self):
                return self.value
            def set(self, value):
                self.value = value

        app = self.app
        app.events = __import__("queue").SimpleQueue()
        app.stop_event = None
        app.inspecting = False
        app.manual_capture_targets = set()
        app.manual_stop_event = None
        app.capture_preferences.update({"capture_duration_sec": 1,
                                        "capture_sample_rate_hz": RATE})
        app.receivers = {"Default HackRF": ("hackrf", None, None)}
        app.receiver = Variable("Default HackRF")
        app.table = SimpleNamespace(selection=lambda: (str(CENTER),))
        app.read_settings = Mock(return_value=(self.root, (16, 16, False, False)))
        app.update_inspect = Mock()
        app.lock_receivers = Mock()
        app.run_button = SimpleNamespace(configure=Mock())
        app.status = Variable()
        app.active_target = None
        app.render_signals = Mock()
        app.identifications = {}
        app.capture_paths = {}
        app.capture_sidecars = {}
        app.signal_states = {}
        app.baseline_path = None
        app.scan_generation = 0
        app.recording = None
        app.after = Mock()
        app.poll = Mock()
        app.note = Mock()
        app.persist_memory = Mock()
        app.draw = Mock()
        app.baseline = SimpleNamespace(sweeps=0)
        app.identify_capture = lambda target, path, memory, generation: Spectrum.identify_capture(
            app, target, path, memory, generation)
        app.inspect_target = lambda target, **kwargs: Spectrum.inspect_target(app, target, **kwargs)

        path = self.root / "captures" / "manual.cs8"
        def fake_capture(*_args, **_kwargs):
            path.parent.mkdir()
            write_cs8(path, lab_ook_samples())
            path.with_suffix(".json").write_text(json.dumps({
                "center_hz": CENTER, "sample_rate_hz": RATE, "format": "cs8"}),
                encoding="utf-8")
            return path

        with patch("gui.run_auto_capture", side_effect=fake_capture):
            Spectrum.inspect(app)
            deadline = time.monotonic() + 5
            while app.inspecting and time.monotonic() < deadline:
                Spectrum.poll(app)
                time.sleep(.02)
        self.assertFalse(app.inspecting)
        self.assertGreater(path.stat().st_size, 0)
        self.assertTrue(path.with_suffix(".json").exists())
        self.assertIn(CENTER, app.identifications)
        self.assertIn("Peak", app.identifications[CENTER].report)
        self.assertIn("identification", json.loads(path.with_suffix(".json").read_text()))
        app.review_file = lambda saved=None: Spectrum.review_file(app, saved)
        Spectrum.open_capture(app)
        deadline = time.monotonic() + 5
        while app.inspecting and time.monotonic() < deadline:
            Spectrum.poll(app)
            time.sleep(.02)
        self.assertFalse(app.inspecting)
        reports = [call.args[0] for call in app.note.call_args_list]
        self.assertTrue(any("Saved capture:" in report and "Decoded evidence:" in report
                            for report in reports))

    def test_manual_inspection_stops_active_sweep_and_bypasses_lab_ranges(self):
        from gui import Spectrum

        app = self.app
        app.table = SimpleNamespace(selection=lambda: (str(435_000_000),))
        app.stop_event = threading.Event()
        app.sweep_stop_event = threading.Event()
        app.capture_in_progress = False
        app.read_settings = Mock(return_value=(self.root, (16, 16, False, False)))
        app.receivers = {"Default HackRF": ("hackrf", None, None)}
        app.receiver = SimpleNamespace(get=lambda: "Default HackRF")
        app.inspecting = False
        app.manual_capture_targets = set()
        app.update_inspect = Mock()
        app.render_signals = Mock()
        app.status = SimpleNamespace(set=Mock())
        app.signal_states = {}
        app.active_target = None
        app.inspect_target = lambda target: Spectrum.inspect_target(app, target)

        Spectrum.inspect(app)
        self.assertEqual(app.pending_capture, (435_000_000, None, 0.0, True))
        self.assertTrue(app.sweep_stop_event.is_set())
        self.assertIn(435_000_000, app.manual_capture_targets)

    def test_inspect_all_uses_session_signal_list_in_power_order(self):
        from gui import Spectrum

        app = SimpleNamespace(
            inspecting=False, inspect_queue=[], inspect_all_active=False, session_signals={433_920_000: -48.0,
                                                                  433_500_000: -35.0},
            status=SimpleNamespace(set=Mock()), stop_event=None,
        )
        app.inspect_target = Mock()
        app.inspect_next = lambda: Spectrum.inspect_next(app)
        Spectrum.inspect_all(app)
        app.inspect_target.assert_called_once_with(433_500_000, from_inspect_all=True)
        self.assertEqual(app.inspect_queue, [433_920_000])

    def test_cancel_inspect_all_clears_remaining_queue(self):
        from gui import Spectrum

        app = SimpleNamespace(inspect_queue=[433_920_000, 433_500_000],
                              inspect_all_active=True, current_inspection_from_all=False,
                              status=SimpleNamespace(set=Mock()), update_inspect=Mock())
        Spectrum.cancel_inspect_all(app)
        self.assertEqual(app.inspect_queue, [])
        self.assertFalse(app.inspect_all_active)
        app.update_inspect.assert_called_once()


if __name__ == "__main__":
    unittest.main()
