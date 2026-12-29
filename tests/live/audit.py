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
    parser.add_argument("--acknowledged-only", action="store_true",
                        help="report request errors and verify that only acknowledged writes reached the ledger")
    args = parser.parse_args()
    print(json.dumps(audit(load(args.traces), acknowledged_only=args.acknowledged_only), indent=2))
