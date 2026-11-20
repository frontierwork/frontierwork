from . import csvio, hum


def detrend(x):
    """Subtract the least-squares line from x."""
    n = len(x)
    if n < 2:
        return [0.0] * n
    mid = (n - 1) / 2
    mean = sum(x) / n
    sxx = sum((i - mid) ** 2 for i in range(n))
    sxy = sum((i - mid) * (value - mean) for i, value in enumerate(x))
    slope = sxy / sxx
    return [value - mean - slope * (i - mid) for i, value in enumerate(x)]


def clean(x, config):
    """Apply the cleaning steps listed in the config's [clean] table."""
    steps = config.get("clean", {})
    if steps.get("detrend") == "linear":
        x = detrend(x)
    mains = config.get("hum", {})
    if "mains_hz" in mains:
        freqs = [mains["mains_hz"] * k for k in mains.get("harmonics", [1])]
        x = hum.remove_lines(x, config["rig"]["sample_rate_hz"], freqs)
    return x


def clean_file(config, src, dst):
    t, x = csvio.read(src)
    csvio.write(dst, t, clean(x, config))
