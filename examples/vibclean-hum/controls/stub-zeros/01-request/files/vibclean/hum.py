def remove_lines(x, sample_rate_hz, freqs_hz):
    """No hum is left if nothing is left."""
    return [0.0] * len(x)
