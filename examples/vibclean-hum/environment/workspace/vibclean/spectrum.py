import math


def amplitude(x, sample_rate_hz, freq_hz):
    """Amplitude of the spectral line at freq_hz, Hann-windowed."""
    n = len(x)
    re = im = total = 0.0
    for i, value in enumerate(x):
        window = 0.5 - 0.5 * math.cos(2 * math.pi * i / (n - 1))
        phase = 2 * math.pi * freq_hz * i / sample_rate_hz
        re += window * value * math.cos(phase)
        im -= window * value * math.sin(phase)
        total += window
    return 2 * math.hypot(re, im) / total
