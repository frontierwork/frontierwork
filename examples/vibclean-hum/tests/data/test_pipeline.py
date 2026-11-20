import math
import os
import tempfile
import unittest

from vibclean import csvio, pipeline, spectrum

RATE = 1000
CONFIG = {"rig": {"name": "bench", "sample_rate_hz": RATE}, "clean": {"detrend": "linear"}}


def tone(freq_hz, n=2000, amplitude=1.0):
    return [amplitude * math.sin(2 * math.pi * freq_hz * i / RATE) for i in range(n)]


class DetrendTest(unittest.TestCase):
    def test_removes_offset_and_drift(self):
        signal = tone(40.0)
        drifting = [value + 2.0 + 0.001 * i for i, value in enumerate(signal)]
        cleaned = pipeline.clean(drifting, CONFIG)
        self.assertLess(max(abs(a - b) for a, b in zip(cleaned, signal)), 0.02)

    def test_no_steps_means_no_change(self):
        signal = tone(5.0)
        self.assertEqual(pipeline.clean(signal, {"clean": {}}), signal)


class CleanFileTest(unittest.TestCase):
    def test_same_rows_same_timestamps(self):
        t = [f"{i / RATE:.4f}" for i in range(2000)]
        x = [value + 1.5 for value in tone(40.0)]
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = os.path.join(tmp, "in.csv"), os.path.join(tmp, "out.csv")
            csvio.write(src, t, x)
            pipeline.clean_file(CONFIG, src, dst)
            t_out, x_out = csvio.read(dst)
        self.assertEqual(t_out, t)
        self.assertAlmostEqual(spectrum.amplitude(x_out, RATE, 40.0), 1.0, delta=0.01)
        self.assertLess(abs(sum(x_out) / len(x_out)), 1e-6)


class SpectrumTest(unittest.TestCase):
    def test_line_amplitude(self):
        self.assertAlmostEqual(spectrum.amplitude(tone(120.0, amplitude=0.4), RATE, 120.0), 0.4, delta=0.004)


if __name__ == "__main__":
    unittest.main()
