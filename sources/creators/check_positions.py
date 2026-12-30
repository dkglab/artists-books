#!/usr/bin/env python3
"""Fail if agents.csv no longer matches the MARC records (#184).

rules/contributions.ttl finds the field of each row of agents.csv by its
position, as does queries/artists-books.rq for the creators of related works, and a
field's position shifts whenever its record is re-harvested. A stale agents.csv
does not fail to join: a shifted position can land on another field of the same
tag and credit the wrong agent, with no error. So before the graphs are built,
this re-mines the creator fields (mine.py's own walk, ~2 s) and checks that the
(source, canonicalKey, tag, position, name) of every MARC row in agents.csv is
exactly the set the records give now.

Pure local read. Run from the repo root:
    python3 sources/creators/check_positions.py
"""
import csv
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mine import mine_rows  # noqa: E402

AGENTS = "sources/creators/agents.csv"
FIELDS = ("source", "canonicalKey", "tag", "position", "name")


def main():
    now = {tuple(str(r[f]) for f in FIELDS) for r in mine_rows()}
    with open(AGENTS, newline="", encoding="utf-8") as fh:
        table = {tuple(r[f] for f in FIELDS)
                 for r in csv.DictReader(fh) if r["tag"] != "zotero"}
    stale, missing = sorted(table - now), sorted(now - table)
    if not stale and not missing:
        return
    print(f"{AGENTS} does not match the MARC records: {len(stale)} row(s) name a "
          f"field that is no longer at that position, {len(missing)} field(s) "
          f"have no row.", file=sys.stderr)
    for label, rows in (("stale", stale), ("missing", missing)):
        for r in rows[:5]:
            print(f"  {label}: {','.join(r)}", file=sys.stderr)
    print("Rebuild it: make -C sources -B creators/occurrences.csv creators/agents.csv",
          file=sys.stderr)
    sys.exit(1)


if __name__ == "__main__":
    main()
