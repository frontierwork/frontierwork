import math
import unittest

from vibclean import hum, pipeline, spectrum

RATE = 1000
CONFIG = {"rig": {"name": "bench", "sample_rate_hz": RATE},
          "clean": {"detrend": "linear", "mains_hz": 50.0}}


def tone(freq_hz, amplitude, phase=0.0, n=3000):
    return [amplitude * math.sin(2 * math.pi * freq_hz * i / RATE + phase) for i in range(n)]


class HumTest(unittest.TestCase):
    def setUp(self):
        self.signal = [a + b + 0.7 for a, b in zip(tone(120.0, 0.4), tone(50.0, 0.5, phase=1.1))]

    def test_hum_is_removed(self):
        cleaned = pipeline.clean(self.signal, CONFIG)
        self.assertLess(spectrum.amplitude(cleaned, RATE, 50.0), 0.005)

    def test_bearing_line_is_kept(self):
        cleaned = pipeline.clean(self.signal, CONFIG)
        self.assertAlmostEqual(spectrum.amplitude(cleaned, RATE, 120.0), 0.4, delta=0.004)

    def test_no_line_no_change(self):
        quiet = tone(120.0, 0.4)
        cleaned = hum.remove_lines(quiet, RATE, [50.0])
        self.assertLess(max(abs(a - b) for a, b in zip(cleaned, quiet)), 1e-3)


if __name__ == "__main__":
    unittest.main()
