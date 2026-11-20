import math


def _biquad(x, b, a):
    y = []
    x1 = x2 = y1 = y2 = 0.0
    for value in x:
        out = b[0] * value + b[1] * x1 + b[2] * x2 - a[1] * y1 - a[2] * y2
        x2, x1 = x1, value
        y2, y1 = y1, out
        y.append(out)
    return y


def notch(x, sample_rate_hz, freq_hz, q=20.0):
    """Zero-phase notch at freq_hz: one biquad run forwards, then backwards."""
    w0 = 2 * math.pi * freq_hz / sample_rate_hz
    alpha = math.sin(w0) / (2 * q)
    b = [1 / (1 + alpha), -2 * math.cos(w0) / (1 + alpha), 1 / (1 + alpha)]
    a = [1.0, -2 * math.cos(w0) / (1 + alpha), (1 - alpha) / (1 + alpha)]
    # Extend both ends by odd reflection so the filter has settled before the
    # recording starts.
    pad = min(len(x) - 1, int(sample_rate_hz))
    head = [2 * x[0] - value for value in x[pad:0:-1]]
    tail = [2 * x[-1] - value for value in x[-2:-pad - 2:-1]]
    y = _biquad(head + list(x) + tail, b, a)
    y = _biquad(y[::-1], b, a)[::-1]
    return y[pad:pad + len(x)]
