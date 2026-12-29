#!/usr/bin/env python3
"""Replay copied, inactive ledger files and read-only SQLite databases."""
import argparse
import hashlib
from pathlib import Path
import sqlite3


def verify(directory):
    ledger = (directory / "ledger").read_bytes()
    digest = hashlib.sha256(b"").hexdigest()
    if len(ledger) % 65:
        raise ValueError("torn record")
    for i, row in enumerate(ledger.splitlines(keepends=True), 1):
        digest = hashlib.sha256(f"{digest}/{i}".encode()).hexdigest()
        if row != (digest + "\n").encode():
            raise ValueError(f"invalid ledger entry {i}")
    path = directory / "receipts.db"
    n = len(ledger) // 65
    if path.exists():
        db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ValueError("SQLite integrity failure")
            if db.execute("SELECT count(*) FROM receipts").fetchone()[0] != n:
                raise ValueError("different SQLite row count")
            for i, (seq, checksum) in enumerate(db.execute(
                    "SELECT seq,digest FROM receipts ORDER BY seq"), 1):
                if i != seq or checksum.encode() != ledger[65*(i-1):65*i-1]:
                    raise ValueError(f"SQLite mismatch at {i}")
        finally:
            db.close()
    print(directory.name, n, hashlib.sha256(ledger).hexdigest(), "SQLite ok" if path.exists() else "ledger only")
    return ledger


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("owner", type=Path)
    parser.add_argument("retired", type=Path)
    args = parser.parse_args()
    if not verify(args.owner).startswith(verify(args.retired)):
        raise ValueError("retired ledger is not a prefix of the owner")


if __name__ == "__main__":
    main()
