import argparse

from . import config, csvio, pipeline, spectrum


def main(argv=None):
    parser = argparse.ArgumentParser(prog="vibclean")
    commands = parser.add_subparsers(dest="command", required=True)

    clean = commands.add_parser("clean", help="clean one recording")
    clean.add_argument("--config", required=True)
    clean.add_argument("--in", dest="src", required=True)
    clean.add_argument("--out", dest="dst", required=True)

    spec = commands.add_parser("spectrum", help="print line amplitudes")
    spec.add_argument("--config", required=True)
    spec.add_argument("--in", dest="src", required=True)
    spec.add_argument("--freqs", required=True, help="comma-separated, in Hz")

    args = parser.parse_args(argv)
    cfg = config.load(args.config)
    if args.command == "clean":
        pipeline.clean_file(cfg, args.src, args.dst)
        return 0
    _, x = csvio.read(args.src)
    rate = cfg["rig"]["sample_rate_hz"]
    print("frequency_hz,amplitude_g")
    for freq in (float(part) for part in args.freqs.split(",")):
        print(f"{freq:g},{spectrum.amplitude(x, rate, freq):.6g}")
    return 0
