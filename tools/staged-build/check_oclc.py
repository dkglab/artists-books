#!/usr/bin/env python3
"""Fail unless marc_oclc.py reads the same OCLC numbers as the rules do.

    python3 tools/staged-build/check_oclc.py graph/identifiers.ttl

tools/fuzzy-match/marc_oclc.py is a copy in Python of the OCLC rules in
rules/identifiers.ttl. The review sheets use it, on the records themselves, so that
they don't need a built graph. This compares the two on every record, but for a work
in both lists only on the book's record, the one that the rules read. Run from the
repo root.
"""
import glob
import sys
import xml.etree.ElementTree as ET
from collections import defaultdict

from check_copy import SLIM, TRACKS
from ntriples import AB, RDF, triples

sys.path.insert(0, "tools/fuzzy-match")
from marc_oclc import oclc_number  # noqa: E402


def main():
    rules, python, books = defaultdict(set), defaultdict(set), set()
    for s, p, o in triples(sys.argv[1]):
        work, _, last = s.strip("<>").removeprefix(f"{AB}work/").partition("/")
        if last == "oclc" and p == f"<{RDF}value>":
            rules[work].add(o.strip('"'))
    for track in ("book", "reference"):
        folder = TRACKS[track]
        for path in glob.glob(f"{folder}/*.xml"):
            record = ET.parse(path).getroot().find(f"{SLIM}record")
            key = record.findtext(f"{SLIM}datafield[@tag='999']/{SLIM}subfield[@code='a']")
            if track == "book":
                books.add(key)
            elif key in books:
                continue
            if number := oclc_number(record):
                python[key].add(number)
    differ = sorted(key for key in rules.keys() | python.keys() if rules[key] != python[key])
    if differ or not rules:
        print("tools/fuzzy-match/marc_oclc.py and rules/identifiers.ttl disagree on the OCLC number of "
              f"{len(differ)} works, for example:", file=sys.stderr)
        for key in differ[:10]:
            print(f"  {key}: {', '.join(sorted(python[key])) or 'none'} from marc_oclc.py, "
                  f"{', '.join(sorted(rules[key])) or 'none'} from the rules", file=sys.stderr)
        sys.exit("Change the two together.")
    print(f"marc_oclc.py gives the same OCLC numbers as the rules, for all {len(rules):,} works that have one")


if __name__ == "__main__":
    main()
