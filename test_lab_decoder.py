"""Synthetic signal checks for the packet decoder's physical-layer stages."""

import binascii
import unittest

import numpy as np

from lab_decoder import FrameSpec, decode_frames


class DecoderTests(unittest.TestCase):
    def _capture(self, modulation, corrupt=False):
        rate, symbol_rate, offset = 24_000, 1_000, 250
        preamble = bytes.fromhex("55 55 D3 91 C5 A7")
        payload = bytes.fromhex("12 34 56 78")
        crc = binascii.crc_hqx(payload, 0xffff)
        if corrupt:
            crc ^= 1
        packet = preamble + payload + crc.to_bytes(2, "big")
        symbols = np.r_[np.zeros(15, dtype=np.uint8),
                        np.unpackbits(np.frombuffer(packet, dtype=np.uint8)),
                        np.zeros(15, dtype=np.uint8)]
        bits = np.repeat(symbols, rate // symbol_rate).astype(int)
        t = np.arange(len(bits)) / rate
        if modulation == "OOK":
            iq = 50 * bits * np.exp(2j * np.pi * offset * t)
        elif modulation == "ASK":
            iq = (20 + 30 * bits) * np.exp(2j * np.pi * offset * t)
        else:
            iq = 40 * np.exp(2j * np.pi * np.cumsum((2 * bits - 1) * 1700 + offset) / rate)
        rng = np.random.default_rng(87)
        iq += rng.normal(0, 1, len(bits)) + 1j * rng.normal(0, 1, len(bits))
        spec = FrameSpec("lab", modulation, symbol_rate, preamble, len(payload))
        return iq.astype(np.complex64), rate, offset, spec, payload

    def test_known_modulations(self):
        for modulation in ("OOK", "ASK", "FSK"):
            with self.subTest(modulation=modulation):
                iq, rate, offset, spec, payload = self._capture(modulation)
                frames = decode_frames(iq, rate, offset, (spec,))
                self.assertEqual([frame.payload for frame in frames], [payload])

    def test_checksum_rejects_corrupt_packet(self):
        iq, rate, offset, spec, _ = self._capture("OOK", corrupt=True)
        self.assertEqual(decode_frames(iq, rate, offset, (spec,)), [])


if __name__ == "__main__":
    unittest.main()
