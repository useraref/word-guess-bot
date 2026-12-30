"""Load the bundled word lists once, without network access at runtime."""
import gzip
from functools import lru_cache
from pathlib import Path

DATA = Path(__file__).resolve().parent / "data"


@lru_cache(maxsize=3)
def load_words(name: str) -> frozenset[str]:
    with gzip.open(DATA / (name + ".txt.gz"), "rt", encoding="utf-8") as source:
        return frozenset(line.strip() for line in source if line.strip())
