"""Create a consistent SQLite backup and verify the resulting file."""
import argparse
import sqlite3
from contextlib import closing
from pathlib import Path


def snapshot(source: str, destination: str) -> None:
    src = Path(source).resolve()
    dst = Path(destination).resolve()
    if not src.is_file():
        raise FileNotFoundError(src)
    if src == dst:
        raise ValueError("Source and destination must differ")
    dst.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(src.as_uri() + "?mode=ro", uri=True)) as origin:
        with closing(sqlite3.connect(dst)) as backup:
            origin.backup(backup)
            if backup.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("Backup integrity check failed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("source")
    parser.add_argument("destination")
    args = parser.parse_args()
    snapshot(args.source, args.destination)
