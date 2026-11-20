import csv


def read(path):
    """Return (t, x): the time column as written, the signal as floats."""
    with open(path, newline="") as handle:
        rows = list(csv.reader(handle))
    if not rows or rows[0] != ["t", "x"]:
        raise ValueError(f"{path}: expected the header t,x")
    return [row[0] for row in rows[1:]], [float(row[1]) for row in rows[1:]]


def write(path, t, x):
    """Write a recording with the time column unchanged."""
    with open(path, "w", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["t", "x"])
        for stamp, value in zip(t, x):
            writer.writerow([stamp, f"{value:.9g}"])
