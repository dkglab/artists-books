#!/usr/bin/env python3
"""Turn the MARC match review page's verdicts into rows of the hand-kept CSVs
(#264).

The page keeps one document per case (the book's canonical key) in its
`verdicts` collection:

  {status: "decided" | "unsure", kind, verdict, notes,
   record: {server, controlNumber, title} | null,
   corrections: [{field, value}],      (Zotero values to replace)
   sources: [{key, values: {field: was}}],
   mainTitle, subtitle,                 (verdict "title")
   pair: {keyA, keyB},                  (kind "merge")
   by, updatedAt}

`record` is the MARC record as it was when the verdict was saved, so a reject
row names the record the reviewer saw, not whatever a later harvest put in its
place; `sources` likewise holds each source record's Zotero value of every
corrected field.

A decided verdict becomes:
  - "reject": a row in artists-books-rejected.csv naming that record's server
    (999 $d) and 001. A book with no record left gets no row;
  - "title": a row in titles/display-titles.csv with the reviewer's main title
    and subtitle (the record is right, but the book is shown by its own title).
    A hand row for the same book wins and the verdict's row is skipped;
  - "keep": no row (the record and its 245 are right);
  - "same" / "different" (a merge case): the pair's row in
    artists-books-split-decisions.csv gets `same` or `no`.
Whatever the verdict, each correction becomes a row of
sources/zotero/corrections.csv for every source record of the book
(`sourceKey,field,was,value,note`): zotero.sqlite stays frozen as the
historical record, and dedup.py applies the overlay as it reads it. A source
record already holding the value gets no row, and a hand row for the same
record and field wins.
Every decided verdict is also written back to match-review.csv (`verdict`,
`note`), which takes the case off the page. An unsure verdict writes nothing;
its note is printed.

Each row's note (`reason` in the reject list, `note`, `notes`) starts
"[review-page <key>]". A pull replaces the page's rows of every case it has a
verdict file for, so pulling is idempotent and a changed verdict changes its
rows. Rows of a case with no file in the folder are kept, and rows without the
prefix are never touched, except a merge case's split-decision row, which the
verdict owns. An empty folder is refused.

Save the collection first (one <key>.json per document), then run:

  python3 sources/marc/pull_verdicts.py <out_dir>/verdicts

and then whichever follow-ups it prints (the dedup for a correction or a split,
marc-prune for rejects, a site rebuild).
"""
import csv
import glob
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SOURCES = os.path.dirname(HERE)
CASES = os.path.join(HERE, "match-review.csv")
REJECTED = os.path.join(HERE, "artists-books-rejected.csv")
DISPLAY = os.path.join(SOURCES, "titles", "display-titles.csv")
CORRECTIONS = os.path.join(SOURCES, "zotero", "corrections.csv")
CORRECTABLE = {"ISBN", "title", "date", "publisher", "place", "numPages", "edition", "series"}
SPLITS = os.path.join(SOURCES, "artists-books-split-decisions.csv")
TAG = re.compile(r"^\[review-page ([^\]\s]+)\]")
VERDICTS = {"wrong": {"reject", "keep", "title"}, "uncertain": {"reject", "keep", "title"},
            "title": {"reject", "keep", "title"}, "merge": {"same", "different"}}


def read(path):
    with open(path, newline="", encoding="utf-8") as fh:
        r = csv.DictReader(fh)
        return r.fieldnames, list(r)


def write(path, cols, rows):
    with open(path, "rb") as fh:  # keep the file's own line ending
        end = "\r\n" if fh.readline().endswith(b"\r\n") else "\n"
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, cols, lineterminator=end)
        w.writeheader()
        w.writerows(rows)


def tagged(note, key):
    return f"[review-page {key}] {note}".strip()


def replace_rows(path, col, verdicts, new, label, changes):
    """Drop the page's rows of every case in `verdicts` from `path`, add `new`,
    and note what was added or removed."""
    cols, rows = read(path)
    case = lambda r: (TAG.match(r.get(col) or "") or [None, None])[1]
    old = [r for r in rows if case(r) in verdicts]
    kept = [r for r in rows if case(r) not in verdicts]
    write(path, cols, kept + new)
    key = lambda r: tuple(r.get(c, "") for c in cols)
    for r in sorted(set(map(key, new)) - set(map(key, old))):
        changes.append((label, "+ " + ",".join(r)))
    for r in sorted(set(map(key, old)) - set(map(key, new))):
        changes.append((label, "- " + ",".join(r)))


def main(folder):
    verdicts = {}
    for p in sorted(glob.glob(os.path.join(folder, "*.json"))):
        with open(p, encoding="utf-8") as fh:
            verdicts[os.path.basename(p)[:-5]] = json.load(fh)
    if not verdicts:
        sys.exit(f"no verdict files (*.json) in {folder!r}; nothing pulled")

    case_cols, cases = read(CASES)
    by_key = {c["canonicalKey"]: c for c in cases}
    _, display_rows = read(DISPLAY)
    hand_display = {r["canonicalKey"] for r in display_rows if not TAG.match(r["note"] or "")}
    _, correction_rows = read(CORRECTIONS)
    hand_corrections = {(r["sourceKey"], r["field"]) for r in correction_rows
                        if not TAG.match(r["note"] or "")}

    warnings, changes = [], []
    rejects, titles, splits, fixes = [], [], {}, []
    for key, v in sorted(verdicts.items()):
        c = by_key.get(key)
        if c is None:
            warnings.append(f"{key}: not a case in match-review.csv, skipped")
            continue
        notes = (v.get("notes") or "").strip()
        if v.get("status") != "decided":
            if v.get("status") == "unsure":
                print(f"unsure  {key}: {notes or '(no note)'}")
            if c["verdict"]:  # a decided case changed back to unsure reopens it
                c.update(verdict="", note="")
            continue
        verdict = v.get("verdict")
        if verdict not in VERDICTS.get(c["kind"], ()):
            warnings.append(f"{key}: verdict {verdict!r} doesn't fit a {c['kind']} case, skipped")
            continue
        rec = v.get("record")
        if verdict == "reject":
            if not rec:
                warnings.append(f"{key}: rejected, but the page showed no record; no reject row")
            else:
                why = notes or f"not this book: {rec.get('title', '')}"
                rejects.append({"canonicalKey": key, "server": rec.get("server", ""),
                                "controlNumber": rec.get("controlNumber", ""),
                                "reason": tagged(why, key)})
        elif verdict == "title":
            main_title = (v.get("mainTitle") or "").strip()
            if not main_title:
                warnings.append(f"{key}: show-own-title verdict with no main title, no display-title row")
            elif key in hand_display:
                warnings.append(f"{key}: display-titles.csv already has a hand row, verdict's title skipped")
            else:
                titles.append({"canonicalKey": key, "mainTitle": main_title,
                               "subtitle": (v.get("subtitle") or "").strip(),
                               "note": tagged(notes or "the catalogue titles the book differently", key)})
        elif verdict in ("same", "different"):
            pair = v.get("pair") or {}
            if not pair.get("keyA") or not pair.get("keyB"):
                warnings.append(f"{key}: merge verdict without its pair, skipped")
            else:
                splits[(pair["keyA"], pair["keyB"])] = (
                    "same" if verdict == "same" else "no", tagged(notes, key))
        sources = v.get("sources") or []
        for fix in v.get("corrections") or []:
            field, value = fix.get("field"), (fix.get("value") or "").strip()
            if field not in CORRECTABLE:
                warnings.append(f"{key}: field {field!r} can't be corrected, skipped")
                continue
            for src in sources:
                was = (src.get("values") or {}).get(field)
                if was is None:
                    warnings.append(f"{key}: no saved Zotero {field} for {src.get('key')}, skipped")
                elif was == value:
                    pass
                elif (src["key"], field) in hand_corrections:
                    warnings.append(f"{key}: corrections.csv has a hand row for {src['key']} {field}, skipped")
                else:
                    fixes.append({"sourceKey": src["key"], "field": field, "was": was,
                                  "value": value, "note": tagged(notes, key)})
        c.update(verdict=verdict, note=notes)

    replace_rows(REJECTED, "reason", verdicts, rejects, "reject", changes)
    replace_rows(DISPLAY, "note", verdicts, titles, "display", changes)
    replace_rows(CORRECTIONS, "note", verdicts, fixes, "zotero", changes)
    if splits:
        cols, rows = read(SPLITS)
        for r in rows:
            d = splits.pop((r["keyA"], r["keyB"]), None)
            if d and (r["decision"], r["notes"]) != d:
                changes.append(("split", f"~ {r['keyA']},{r['keyB']}: {r['decision']} -> {d[0]}"))
                r["decision"], r["notes"] = d
        for (a, b), d in splits.items():
            warnings.append(f"no row for pair {a},{b} in the split decisions, nothing changed")
        write(SPLITS, cols, rows)
    write(CASES, case_cols, cases)

    for label, line in changes:
        print(f"{label:8}{line}")
    for m in warnings:
        print("warning: " + m, file=sys.stderr)
    kinds = {label for label, _ in changes}
    follow = []
    if kinds & {"split", "zotero"}:
        follow.append("make -C sources artists-books.csv   # re-run the dedup with the corrections and splits")
    if "split" in kinds:
        follow.append("# re-key the split books' MARC (#262)")
    if "zotero" in kinds:
        follow.append("# a book whose ISBN changed can be retried as a residual harvest (sources/marc/README.md)")
    if "reject" in kinds:
        follow.append("make -C sources marc-prune")
    if kinds & {"reject", "display", "split"}:
        follow.append("make all")
    if follow:
        print("\nThen run:\n  " + "\n  ".join(follow))
    decided = sum(1 for v in verdicts.values() if v.get("status") == "decided")
    print(f"{len(verdicts)} verdicts ({decided} decided) -> {len(changes)} row changes", file=sys.stderr)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
