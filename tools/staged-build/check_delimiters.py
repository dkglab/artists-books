#!/usr/bin/env python3
"""Fail if a subfield of a MARC record has a literal subfield delimiter in its text.

    python3 tools/staged-build/check_delimiters.py

Some catalogues export a field with its subfields flattened into one, as they display it:
$a "[Berkeley, Calif.] : ǂb Tiny Splendor, ǂc [2014?]". The rules would take all of that for
the place, with no error (#276). The harvester splits these when it writes a record, so one
can only be here if the record came some other way. Run from the repo root.
"""
import glob
import sys
import xml.etree.ElementTree as ET

from check_copy import SLIM, TRACKS

DELIMITER = "ǂ"


def main():
    paths = [path for track in TRACKS.values() for path in sorted(glob.glob(f"{track}/*.xml"))]
    if not paths:
        sys.exit("No MARC records")
    bad = [(path, field.get("tag"), sf.get("code"), sf.text) for path in paths
           for field in ET.parse(path).getroot().iter(f"{SLIM}datafield")
           for sf in field if DELIMITER in (sf.text or "")]
    if bad:
        print("These subfields have others flattened into their text:", file=sys.stderr)
        for path, tag, code, text in bad:
            print(f"  {path}: {tag} ${code} {text}", file=sys.stderr)
        print("Run make -C sources marc-prune, which splits them. If one is still here after that,\n"
              "its delimiter has no subfield code after it, so correct the record by hand.", file=sys.stderr)
        sys.exit(1)
    print(f"No subfield of the {len(paths):,} records has a literal delimiter in it")


if __name__ == "__main__":
    main()
