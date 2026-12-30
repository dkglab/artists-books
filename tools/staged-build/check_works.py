#!/usr/bin/env python3
"""Fail if a MARC record, or a row of a table keyed by work, is for one that isn't listed.

    python3 tools/staged-build/check_works.py graph/source/marc.nt

Most rules take their works from the records, agents.csv and the tables below, and don't
look at sources/artists-books.csv or sources/reference-works.csv, which say what the
works are. When the dedup merges two works, one key leaves its list, but its record and
its rows stay. A work in both lists has one record, among the books' (#113). The rules would then give credits, titles, subjects and images to a work
that no other graph describes, with no error. Run from the repo root.
"""
import csv
import re
import sys
from collections import Counter

from check_copy import TRACKS
from ntriples import AB

LISTS = {"book": "sources/artists-books.csv", "reference": "sources/reference-works.csv"}
AGENTS = "sources/creators/agents.csv"
# The tables with a row, or several, for a book.
BOOK_TABLES = ("sources/titles/display-titles.csv", "sources/construction/occurrences.csv",
               "sources/construction/additions.csv",
               "sources/subjects/occurrences.csv", "sources/artstor-ssid.csv")
RECORD = re.compile(rf"<{re.escape(AB)}marc/(\w+)/([^/>]+)> <{re.escape(AB)}marc#key> ")


def rows(path):
    with open(path, newline="", encoding="utf-8-sig") as lines:
        yield from csv.DictReader(lines)


def main():
    listed, merged = set(), {}
    for track, path in LISTS.items():
        for row in rows(path):
            listed.add((track, row["canonicalKey"]))
            # "3:KRQWR5FB; 2:XCG3C3R9": the Zotero records that are this work.
            for source in row["sourceKeys"].split("; "):
                merged[track, source.partition(":")[2]] = row["canonicalKey"]
    with open(sys.argv[1], encoding="utf-8") as lines:
        records = {match.groups() for match in map(RECORD.match, lines) if match}
    agents = Counter((row["source"], row["canonicalKey"]) for row in rows(AGENTS))
    tables = {AGENTS: agents}
    for path in BOOK_TABLES:
        tables[path] = Counter(("book", row["canonicalKey"]) for row in rows(path))
    twice = sorted(key for track, key in records if track == "book" and ("reference", key) in records)
    if twice:
        sys.exit("These works are in both lists (#113) and have a record in each directory, so the "
                 f"rules would credit their creators from both: {', '.join(twice)}. Delete the file "
                 f"in {TRACKS['reference']}, then run make -C sources marc-prune.")
    unlisted = sorted(records.union(*tables.values()) - listed)
    if not unlisted:
        print(f"All {len(records):,} records are for listed works, and so are all "
              f"{sum(sum(table.values()) for table in tables.values()):,} rows of {', '.join(tables)}")
        return
    print("These works have a MARC record, or rows in a table, but are not in "
          f"{' or '.join(LISTS.values())}:", file=sys.stderr)
    for work in unlisted:
        track, key = work
        has = [f"{TRACKS[track]}/{key}.xml"] if work in records else []
        has += [f"{table[work]} row(s) of {path}" for path, table in tables.items() if table[work]]
        into = merged.get(work)
        note = ""
        if into:
            note = f" (now part of {into}, which has {'a' if (track, into) in records else 'no'} record)"
        print(f"  {track} {key}{note}: {', '.join(has)}", file=sys.stderr)
    print("Delete each record, or move it to the work that it is now part of, if that has none.\n"
          "Do the same with each row of display-titles.csv, additions.csv and artstor-ssid.csv.\n"
          "Then rebuild agents.csv and both occurrences.csv, which are made from the records:\n"
          "make -C sources marc-prune. See \"A merge\" in sources/README.md.", file=sys.stderr)
    sys.exit(1)


if __name__ == "__main__":
    main()
