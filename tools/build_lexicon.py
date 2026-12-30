"""Build compact word-only game data from the documented upstream downloads.

Usage: python tools/build_lexicon.py COMMON.txt DEHKHODA.zip UPC.txt
"""
import gzip
import html
import re
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from word_db import normalise_word

LETTERS = frozenset("آابپتثجچحخدذرزژسشصضطظعغفقکگلمنوهی")
HEAD = re.compile(r'<h1 class="text-justify">([^<]+)</h1>')


def clean(raw):
    raw = html.unescape(raw).strip()
    if any(ch.isspace() for ch in raw):
        return None
    word = normalise_word(raw)
    return word if 2 <= len(word) <= 24 and set(word) <= LETTERS else None


def write_words(path, words):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as output:
        with gzip.GzipFile(filename="", mode="wb", fileobj=output, mtime=0) as zipped:
            for word in sorted(words):
                zipped.write((word + "\n").encode("utf-8"))
    print(path.name, len(words))


def main():
    common, archive, upc = map(Path, sys.argv[1:4])
    words = {w for line in common.read_text(encoding="utf-8-sig").splitlines()
             if (w := clean(line))}
    write_words(ROOT / "data/common.txt.gz", words)
    words = set()
    with zipfile.ZipFile(archive) as source:
        for info in source.infolist():
            if info.is_dir():
                continue
            content = source.read(info).decode("utf-8", errors="replace")
            match = HEAD.search(content)
            if match and (word := clean(match.group(1))):
                words.add(word)
    write_words(ROOT / "data/dehkhoda.txt.gz", words)
    words = {w for line in upc.read_text(encoding="utf-8-sig").splitlines()
             if (w := clean(line))}
    write_words(ROOT / "data/upc.txt.gz", words)


if __name__ == "__main__":
    main()
