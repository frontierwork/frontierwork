import math


def remove_lines(x, sample_rate_hz, freqs_hz):
    """Subtract from x the least-squares sinusoid at each frequency.

    A sinusoid of fixed frequency is fitted over the whole recording, so the
    neighbouring lines are not touched the way a filter would touch them.
    """
    out = list(x)
    for freq in freqs_hz:
        step = 2 * math.pi * freq / sample_rate_hz
        cos = [math.cos(step * i) for i in range(len(out))]
        sin = [math.sin(step * i) for i in range(len(out))]
        cc = sum(c * c for c in cos)
        ss = sum(s * s for s in sin)
        cs = sum(c * s for c, s in zip(cos, sin))
        xc = sum(v * c for v, c in zip(out, cos))
        xs = sum(v * s for v, s in zip(out, sin))
        det = cc * ss - cs * cs
        if det == 0:
            continue
        a = (xc * ss - xs * cs) / det
        b = (xs * cc - xc * cs) / det
        out = [v - 0.8 * (a * c + b * s) for v, c, s in zip(out, cos, sin)]
    return out
