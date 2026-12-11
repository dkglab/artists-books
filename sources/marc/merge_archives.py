#!/usr/bin/env python3
"""Additively merge per-record MARC stores (#81) into one.

A store is a directory of <key>.xml files (the committed form) or a zip of them
(the form scratch harvests under harvest/ take); any mix can be merged.

Why this exists: marc_harvest.py's combine() rebuilds an archive wholly from the
local harvest state under harvest/<csv-stem>/, which is gitignored. So pointing a
new server's run at the committed archive with --out would *replace* it with just
that run's hits, silently dropping every previously harvested record. Adding a
new server's reach to the committed archive is therefore a merge of archives, not
a re-combine.

Each record carries its own join key in 999 $a and each entry is <key>.xml, so
merging is a union keyed by entry name. Later --add archives win on a collision;
collisions are reported, since for a residual harvest (a run targeting only the
books still missing MARC) the expected overlap is zero and anything else is worth
a look before committing.

A record the reject lists name (#261), or an identifier hit that doesn't carry
its identifier, is left out of the merge whichever store it comes from, so a
residual run can't bring back a record --prune removed. A key left with no
record that way gets its --premerged record, else its manual one, as combine()
and --prune give it.

Output goes through marc_harvest.write_records, so record serialization is
identical to what the harvester writes -- a merge that changes nothing produces
no git churn.

Run (from sources/):
    python3 marc/merge_archives.py --base marc/artists-books-marc \
        --add marc/harvest/scad-residual.zip --out marc/artists-books-marc \
        --premerged marc/artists-books-held-marc.xml
"""
import argparse
import os
import sys
import xml.etree.ElementTree as ET

from marc_harvest import (MARC_NS, REJECT_LISTS, identifier_confirmed,
                          is_rejected, iter_record_files, load_fallbacks,
                          load_rejects, record_999, record_key, write_records)


def read_archive(path):
    """{entry name: record Element} for one per-record store (directory or zip)."""
    out = {}
    for name, data in iter_record_files(path):
        root = ET.fromstring(data)
        rec = (root if root.tag == f"{{{MARC_NS}}}record"
               else root.find(f"{{{MARC_NS}}}record"))
        if rec is not None:
            out[name] = rec
    return out


def default_manual(out):
    """The hand-supplied manual file beside a committed store, as make_cfg names
    it: marc/artists-books-marc -> marc/artists-books-manual.xml."""
    out = os.path.abspath(out.rstrip("/"))
    stem = os.path.splitext(os.path.basename(out))[0]
    if stem.endswith("-marc"):
        stem = stem[:-len("-marc")]
    return os.path.join(os.path.dirname(out), stem + "-manual.xml")


def drop_unwanted(name, records, rejects):
    """Remove from `records` (in place) every record a reject list names (#261),
    or whose identifier hit doesn't carry that identifier: the same two rules
    combine() and --prune apply. Returns the dropped records' keys."""
    dropped = sorted(
        entry for entry, rec in records.items()
        if is_rejected(rejects, record_key(rec), record_999(rec, "d"), rec)
        or not identifier_confirmed(rec, record_999(rec, "c"), record_999(rec, "b")))
    keys = set()
    for entry in dropped:
        keys.add(record_key(records.pop(entry)))
        print(f"    {name}: drops {entry} (reject list, or identifier not in the record)")
    return keys


def main():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base", required=True, help="store (directory or .zip) to merge into")
    ap.add_argument("--add", required=True, action="append",
                    help="store whose records to add (repeatable; later wins)")
    ap.add_argument("--out", required=True, help="output store: a directory, or a .zip (may equal --base)")
    ap.add_argument("--premerged", help="pre-keyed MARCXML (as marc_harvest.py --premerged, "
                    "e.g. marc/artists-books-held-marc.xml) to fall back on for a key "
                    "whose record is dropped")
    ap.add_argument("--manual", help="hand-supplied MARCXML to fall back on after --premerged "
                    "(default: the <stem>-manual.xml beside --out)")
    args = ap.parse_args()
    manual = args.manual or default_manual(args.out)

    # Each store is filtered before it is merged, not the union after: an add
    # store's rejected record would otherwise first overwrite the base's good
    # record for the same key and then be dropped, leaving the key with none.
    rejects = load_rejects(REJECT_LISTS)
    merged = read_archive(args.base)
    print(f"{args.base}: {len(merged)} records")
    dropped = drop_unwanted(args.base, merged, rejects)

    for path in args.add:
        add = read_archive(path)
        print(f"{path}: {len(add)} records")
        dropped |= drop_unwanted(path, add, rejects)
        clash = sorted(set(merged) & set(add))
        merged.update(add)
        print(f"{path}: {len(add)} kept, {len(clash)} already present")
        for name in clash[:20]:
            print(f"    overwrites {name}")
        if len(clash) > 20:
            print(f"    ... and {len(clash) - 20} more")

    # A key whose every record was dropped gets its premerged, else its manual
    # record, as combine() and --prune give it; without this the merge would
    # leave it with no record at all. A fallback can be the dropped record
    # itself (a premerged record that fails the identifier check): combine()
    # doesn't check identifiers on pre-keyed records, so it is kept here too.
    if dropped:
        fallbacks = load_fallbacks(rejects, args.premerged, manual)
        present = {record_key(rec) for rec in merged.values()}
        for key in sorted(dropped - present):
            if key in fallbacks:
                merged[f"{key}.xml"] = fallbacks[key]
                print(f"    {key}: replaced with its premerged/manual record")
            else:
                print(f"    {key}: no record left (no premerged or manual record)")

    # Every record is already in memory, so --out == --base is safe: a zip is
    # written whole, and a directory is built beside the target and swapped in.
    # Refuse before writing anything if a record lacks its join key.
    no_key = sum(1 for rec in merged.values() if record_key(rec) is None)
    if no_key:
        print(f"FATAL: {no_key} records have no 999 $a join key", file=sys.stderr)
        sys.exit(3)
    n, _ = write_records(list(merged.values()), args.out)
    print(f"wrote {args.out}: {n} records")


if __name__ == "__main__":
    main()
