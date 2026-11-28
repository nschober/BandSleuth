"""Exercise the optional Soapy path without attached radio hardware."""

import sys
import threading
import types
import unittest
from unittest.mock import patch

import numpy as np

from capture import capture, discover_soapy_devices
from iq_acquisition import acquire_iq


class FakeDevice:
    instances = []

    @staticmethod
    def enumerate():
        return [{"driver": "rtlsdr", "label": "Fake RTL-SDR"}]

    def __init__(self, args):
        self.args = args
        self.closed = False
        self.center = None
        self.rate = None
        self.__class__.instances.append(self)

    def setSampleRate(self, direction, channel, rate):
        self.rate = rate

    def setFrequency(self, direction, channel, center):
        self.center = center

    def setupStream(self, direction, sample_format):
        return object()

    def activateStream(self, stream):
        pass

    def readStream(self, stream, buffers, length, timeoutUs):
        samples = buffers[0]
        samples[:] = np.exp(-2j * np.pi * 200_000 * np.arange(length) / self.rate)
        return types.SimpleNamespace(ret=length)

    def deactivateStream(self, stream):
        pass

    def closeStream(self, stream):
        self.closed = True


class SoapyPipelineTest(unittest.TestCase):
    def setUp(self):
        FakeDevice.instances.clear()
        fake = types.SimpleNamespace(Device=FakeDevice, SOAPY_SDR_RX=0,
                                     SOAPY_SDR_CF32="CF32")
        self.module_patch = patch.dict(sys.modules, {"SoapySDR": fake})
        self.module_patch.start()
        self.addCleanup(self.module_patch.stop)

    def test_iq_acquisition_and_device_discovery(self):
        self.assertEqual(discover_soapy_devices()[0]["driver"], "rtlsdr")
        result = acquire_iq(433_000_000, 2_400_000, 4096, backend="soapy",
                            device_args={"driver": "rtlsdr"})
        self.assertEqual(len(result.samples), 4096)
        self.assertIsNone(result.raw_iq)
        self.assertTrue(FakeDevice.instances[-1].closed)
        self.assertEqual(FakeDevice.instances[-1].args["driver"], "rtlsdr")

    def test_live_sweep_stops_after_callback(self):
        stop = threading.Event()
        sweeps, errors = [], []

        def on_sweep(measurements):
            sweeps.append(measurements)
            stop.set()

        capture("433:434", stop, on_sweep, errors.append, backend="soapy",
                device_args={"driver": "rtlsdr"})
        self.assertFalse(errors)
        self.assertEqual(len(sweeps), 1)
        self.assertTrue(sweeps[0])
        self.assertTrue(FakeDevice.instances[-1].closed)


if __name__ == "__main__":
    unittest.main()
