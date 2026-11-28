"""Small checks for lab range presets and HackRF recovery behavior."""

from pathlib import Path
import signal
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from sdr_recovery import free_sdr, terminate_orphaned_hackrf
from settings_dialog import RANGE_PRESETS, SettingsDialog


class RangePresetTests(unittest.TestCase):
    def test_preset_toggles_without_overwriting_manual_range(self):
        state = SimpleNamespace(values=[(100.0, 101.0)])
        state.current_ranges = lambda: list(state.values)
        state.set_ranges = lambda values: setattr(state, "values", list(values))
        preset = RANGE_PRESETS[1][1]
        SettingsDialog.toggle_range(state, preset)
        self.assertEqual(state.values, [(100.0, 101.0), preset])
        SettingsDialog.toggle_range(state, preset)
        self.assertEqual(state.values, [(100.0, 101.0)])

    def test_match_current_range_replaces_editor_contents(self):
        state = SimpleNamespace(current_range=(433.0, 434.0), values=[])
        state.set_ranges = lambda values: setattr(state, "values", list(values))
        SettingsDialog.match_current_range(state)
        self.assertEqual(state.values, [(433.0, 434.0)])


class RecoveryTests(unittest.TestCase):
    def test_only_hackrf_command_process_names_are_signalled(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for pid, name in (("12001", "hackrf_sweep"), ("12002", "hackrf_transfer"),
                              ("12003", "python3")):
                (root / pid).mkdir()
                (root / pid / "comm").write_text(name + "\n", encoding="utf-8")
            sent = []
            with patch("sdr_recovery.os.kill", side_effect=lambda pid, sig: sent.append((pid, sig))):
                found = terminate_orphaned_hackrf(root, grace_sec=0)
        self.assertEqual(found, (12001, 12002))
        self.assertEqual(sent, [(12001, signal.SIGTERM), (12002, signal.SIGTERM),
                                (12001, signal.SIGKILL), (12002, signal.SIGKILL)])

    def test_free_sdr_runs_reset_when_available(self):
        completed = SimpleNamespace(returncode=0, stdout="reset complete\n", stderr="")
        with patch("sdr_recovery.terminate_orphaned_hackrf", return_value=(91,)), patch(
                "sdr_recovery.shutil.which", return_value="/usr/bin/hackrf_reset"), patch(
                "sdr_recovery.subprocess.run", return_value=completed) as run:
            result = free_sdr()
        self.assertEqual(result.terminated, (91,))
        self.assertTrue(result.reset_attempted)
        run.assert_called_once_with(["/usr/bin/hackrf_reset"], capture_output=True,
                                    text=True, timeout=8, check=False)

    def test_busy_error_detection_and_current_range(self):
        from gui import Spectrum

        self.assertTrue(Spectrum.is_sdr_busy_error("libusb error (-1000)"))
        self.assertTrue(Spectrum.is_sdr_busy_error("device busy"))
        self.assertFalse(Spectrum.is_sdr_busy_error("bad sample rate"))
        app = SimpleNamespace(band=SimpleNamespace(get=lambda: "433:434"))
        self.assertEqual(Spectrum.current_scan_range(app), (433.0, 434.0))

    def test_configured_hackrf_serial_is_optional(self):
        from classifier_config import load_hackrf_serial

        with patch("classifier_config.read_config", return_value={"hackrf": {"device_serial": " abcd "}}):
            self.assertEqual(load_hackrf_serial(), "abcd")
        with patch("classifier_config.read_config", return_value={"hackrf": {}}):
            self.assertIsNone(load_hackrf_serial())


if __name__ == "__main__":
    unittest.main()
