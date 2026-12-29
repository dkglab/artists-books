#!/usr/bin/env python3
"""Fail if a book's record, or its title set by hand, isn't one that the rules can read.

    python3 tools/staged-build/check_titles.py

rules/titles.ttl expects one 245 in a book's record, and in each 245 and 246 one $a, with
some text in it, before any $b, $n or $p. From any other record it would make a garbled
title or two titles, with no error. queries/artists-books.rq expects that too: it takes
a book with a record, or with a row in display-titles.csv, to have a title, so a book
without one would be in the graph but have no label and no page. Run from the repo root.
"""
import csv
import glob
import re
import sys
import xml.etree.ElementTree as ET

from check_copy import SLIM, TRACKS

TITLES = "sources/titles/display-titles.csv"
# The test for a usable $a in rule:title-marc. Change the two together. In Java's
# regular expressions, \s is only the ASCII spaces.
TEXT = re.compile(r"[^\s.,;:/=]|\.\.", re.ASCII)


def problems(record):
    """What is wrong with the title fields of a record, one string each."""
    fields = [f for f in record.iter(f"{SLIM}datafield") if f.get("tag") in ("245", "246")]
    count = sum(f.get("tag") == "245" for f in fields)
    if count != 1:
        yield f"{count or 'no'} 245 fields"
    for field in fields:
        parts = [(sf.get("code"), sf.text or "") for sf in field if sf.get("code") in ("a", "b", "n", "p")]
        main = [text for code, text in parts if code == "a"]
        shown = " ".join(f"${code} {text}" for code, text in parts) or "no title in it"
        if len(main) != 1:
            yield f"{field.get('tag')} with {len(main) or 'no'} $a: {shown}"
        elif not TEXT.search(main[0]):
            yield f"{field.get('tag')} with no text in its $a: {shown}"
        elif parts[0][0] != "a":
            yield f"{field.get('tag')} with a ${parts[0][0]} before its $a: {shown}"


def main():
    paths = sorted(glob.glob(f"{TRACKS['book']}/*.xml"))
    if not paths:
        sys.exit(f"No records in {TRACKS['book']}")
    bad = [(path, problem) for path in paths
           for record in ET.parse(path).getroot().iter(f"{SLIM}record") for problem in problems(record)]
    with open(TITLES, newline="", encoding="utf-8-sig") as lines:
        rows = list(csv.DictReader(lines))
    blank = [row["canonicalKey"] for row in rows if not (row["mainTitle"] or "").strip()]
    if bad:
        print("rules/titles.ttl can't read the title fields of these records:", file=sys.stderr)
        for path, problem in bad:
            print(f"  {path}: {problem}", file=sys.stderr)
        print("If a record is the wrong one for its book, add it to sources/marc/artists-books-rejected.csv\n"
              "and run make -C sources marc-prune. If it is the right one, change rules/titles.ttl to read\n"
              "it, add it to tests/rules/titles/made-up.ttl, and let it pass here.", file=sys.stderr)
    if blank:
        print(f"These rows of {TITLES} have no mainTitle: {', '.join(blank)}\n"
              "Give each one a title, or delete it.", file=sys.stderr)
    if bad or blank:
        sys.exit(1)
    print(f"The rules can read the title fields of all {len(paths):,} books' records, and all "
          f"{len(rows):,} titles set by hand have a main title")


if __name__ == "__main__":
    main()
