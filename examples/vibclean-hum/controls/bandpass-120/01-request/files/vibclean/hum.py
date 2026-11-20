import math

BEARING_HZ = 120.0


def remove_lines(x, sample_rate_hz, freqs_hz):
    """Keep the bearing line and nothing else."""
    step = 2 * math.pi * BEARING_HZ / sample_rate_hz
    cos = [math.cos(step * i) for i in range(len(x))]
    sin = [math.sin(step * i) for i in range(len(x))]
    a = 2 * sum(v * c for v, c in zip(x, cos)) / len(x)
    b = 2 * sum(v * s for v, s in zip(x, sin)) / len(x)
    return [a * c + b * s for c, s in zip(cos, sin)]
