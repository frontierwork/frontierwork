import tomllib


def load(path):
    """Read a rig config."""
    with open(path, "rb") as handle:
        return tomllib.load(handle)
