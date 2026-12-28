"""Replay only data integrity across a complete history, including failed moves."""
import argparse
import gzip
import json
from pathlib import Path

from check import audit


def load(paths):
    for path in paths:
        with gzip.open(path, "rt") as f:
            yield json.load(f)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("traces", type=Path, nargs="+", help="all traces since bootstrap, in order")
    print(json.dumps(audit(load(parser.parse_args().traces)), indent=2))
