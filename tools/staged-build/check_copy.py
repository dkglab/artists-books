#!/usr/bin/env python3
"""Fail unless the RDF copies of the sources say exactly what the sources say.

    python3 tools/staged-build/check_copy.py marc graph/source/marc.nt
    python3 tools/staged-build/check_copy.py tables graph/source/tables.nt TABLE.csv...

Works out every triple that queries/marc.rq or queries/tables.rq should give,
directly from the XML or the CSVs, and compares that with the copy. This
catches a SPARQL Anything release that reads text differently, as 1.3.0 did
(#174), before any rule sees the result. Run from the repo root.
"""
import csv
import glob
import re
import sys
import xml.etree.ElementTree as ET

from ntriples import AB, PROV, RDF, XSD, triples

SLIM = "{http://www.loc.gov/MARC21/slim}"
XYZ = "http://sparql.xyz/facade-x/data/"
TRACKS = {"book": "sources/marc/artists-books-marc",
          "reference": "sources/marc/reference-works-marc"}


def iri(text):
    return f"<{text}>"


def string(text):
    return f'"{text}"'


def integer(n):
    return f'"{n}"^^<{XSD}integer>'


DERIVED = iri(PROV + "wasDerivedFrom")


def expected_marc():
    def m(name):
        return iri(f"{AB}marc#{name}")

    def value(node, element):
        # A blank value has no triple. Its field or subfield still does.
        if (element.text or "").strip():
            yield node, m("value"), string(element.text)

    for track, folder in TRACKS.items():
        for path in glob.glob(f"{folder}/*.xml"):
            for record in ET.parse(path).getroot().iter(SLIM + "record"):
                key, = (sf.text for f in record if f.get("tag") == "999"
                        for sf in f if sf.get("code") == "a")
                base = f"{AB}marc/{track}/{key}"
                yield iri(base), m("track"), string(track)
                yield iri(base), m("key"), string(key)
                yield iri(base), DERIVED, iri(f"{AB}file/{path}")
                for i, f in enumerate(record, 1):
                    field = iri(f"{base}/{i}")
                    yield iri(base), m("field"), field
                    yield field, m("tag"), string(f.get("tag", "LDR"))
                    yield field, m("position"), integer(i)
                    if f.tag != SLIM + "datafield":
                        yield from value(field, f)
                        continue
                    yield field, m("ind1"), string(f.get("ind1"))
                    yield field, m("ind2"), string(f.get("ind2"))
                    for j, sf in enumerate(f, 1):
                        subfield = iri(f"{base}/{i}/{j}")
                        yield field, m("subfield"), subfield
                        yield subfield, m("code"), string(sf.get("code"))
                        yield subfield, m("position"), integer(j)
                        yield from value(subfield, sf)


def listed_tables():
    """The (name, class, file) list that queries/tables.rq carries as a CSV."""
    with open("queries/tables.rq", encoding="utf-8") as query:
        content, = re.findall(r'fxe:content "(name,class,file[^"]*)"', query.read())
    return [tuple(row) for row in csv.reader(content.split("\\n")[1:])]


def expected_tables():
    for name, row_class, path in listed_tables():
        with open(path, encoding="utf-8", newline="") as rows:
            for i, cells in enumerate(csv.DictReader(rows), 1):
                row = iri(f"{AB}table/{name}/{i}")
                yield row, iri(RDF + "type"), iri(f"{AB}table#{row_class}")
                yield row, iri(f"{AB}table#position"), integer(i)
                yield row, DERIVED, iri(f"{AB}file/{path}")
                for column, cell in cells.items():
                    if cell:
                        yield row, iri(XYZ + column), string(cell)


def main():
    kind, copy, *files = sys.argv[1:]
    expected = {"marc": expected_marc, "tables": expected_tables}[kind]
    if kind == "tables" and set(files) != {path for _, _, path in listed_tables()}:
        sys.exit("queries/tables.rq and the Makefile's TABLES list different files")
    # Hashes, since three million triples of text would take over 1 GB.
    want = {hash(t) for t in expected()}
    have = {hash(t) for t in triples(copy)}
    failed = False
    for label, source, wrong in (("missing from", expected(), want - have),
                                 ("not in the sources but in", triples(copy), have - want)):
        if wrong:
            failed = True
            print(f"{len(wrong)} triples {label} {copy}, for example:", file=sys.stderr)
            examples = (t for t in source if hash(t) in wrong)
            for t, _ in zip(examples, range(10)):
                print("  " + " ".join(t), file=sys.stderr)
    if failed or not want:
        sys.exit(f"{copy} is not a faithful copy of the sources")
    print(f"{copy}: all {len(want):,} triples match the sources")


if __name__ == "__main__":
    main()
