#!/usr/bin/env python3
"""Fail unless the record of each book that Sloane holds is the one for Sloane's copy.

    python3 tools/staged-build/check_held.py

sources/marc/artists-books-held-marc.xml has UNC's records of Sloane's books, each filed
under its book's canonical key (999 $a). It is frozen, so when the dedup splits a book
from its twin, or merges two, the records stay where they were: the twin shows Sloane's
record, and Sloane's book has none, with no error (#212). The UNC record number doesn't
change. It is in the record (999 $b) and in the catalogue link of the Zotero item, so this
compares the two. Run from the repo root.
"""
import csv
import glob
import re
import sys
import xml.etree.ElementTree as ET
from collections import defaultdict

from check_copy import SLIM, TRACKS

BOOKS = "sources/artists-books.csv"
SLOANE = "sources/zotero/artists-books.csv"
HELD = "sources/marc/artists-books-held-marc.xml"
RECORDS = TRACKS["book"]
BIB = re.compile(r"/UNC(b\d+)")


def rows(path):
    with open(path, newline="", encoding="utf-8-sig") as lines:
        yield from csv.DictReader(lines)


def key_and_bib(record):
    field = f"{SLIM}datafield[@tag='999']/{SLIM}subfield[@code='%s']"
    return record.findtext(field % "a"), record.findtext(field % "b")


def main():
    bib_of = {row["itemKey"]: match[1] for row in rows(SLOANE)
              if (match := BIB.search(row["url"]))}
    # The UNC records of each book. Two of Sloane's items can be one book.
    bibs = defaultdict(set)
    for row in rows(BOOKS):
        for source in row["sourceKeys"].split("; "):
            library, _, key = source.partition(":")
            if library == "1" and key in bib_of:
                bibs[row["canonicalKey"]].add(bib_of[key])
    books_of = defaultdict(set)
    for book, numbers in bibs.items():
        for bib in numbers:
            books_of[bib].add(book)

    errors, held = [], {}
    for record in ET.parse(HELD).getroot().iter(f"{SLIM}record"):
        key, bib = key_and_bib(record)
        if key in held:
            errors.append(f"{key} has two records in {HELD}: {held[key]} and {bib}")
        held[key] = bib
        if bib not in bibs.get(key, ()):
            books = " or ".join(sorted(books_of[bib])) or "no book in the list"
            errors.append(f"{bib} is filed under {key} in {HELD}, but is the record of {books}")
    for book in sorted(bibs.keys() - held.keys()):
        errors.append(f"{book} has no record in {HELD}: it should have "
                      f"{' or '.join(sorted(bibs[book]))}")
    filed = {}
    for path in glob.glob(f"{RECORDS}/*.xml"):
        key, bib = key_and_bib(ET.parse(path).getroot().find(f"{SLIM}record"))
        filed[key] = bib
    for key, bib in sorted(held.items()):
        if filed.get(key) != bib:
            errors.append(f"{RECORDS}/{key}.xml "
                          + (f"is {filed[key]}" if key in filed else "is missing")
                          + f", but {HELD} has {bib} for it")
    if errors:
        print("The records of the books that Sloane holds are not where they should be:",
              *(f"  {error}" for error in errors),
              'See "Moving a held record" in sources/marc/README.md.',
              sep="\n", file=sys.stderr)
        sys.exit(1)
    print(f"All {len(held):,} books that Sloane holds have the record of its copy")
    for book, numbers in sorted(bibs.items()):
        if len(numbers) > 1:
            print(f"  {book} is {len(numbers)} UNC records merged ({', '.join(sorted(numbers))}), "
                  f"and has {held[book]}")


if __name__ == "__main__":
    main()
