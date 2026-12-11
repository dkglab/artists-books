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
    (999 $d) and 001. A record with only one of them gets a row and a
    warning, since the empty half matches any value;
  - "title": a row in titles/display-titles.csv with the reviewer's main title
    and subtitle (the record is right, but the book is shown by its own title).
    A hand row for the same book wins: the page's row for it is dropped, and
    the verdict is still recorded;
  - "keep": no row (the record and its 245 are right);
  - "same" / "different" (a merge case): the pair's row in
    artists-books-split-decisions.csv gets `same` or `no`.
Whatever the verdict, each correction becomes a row of
sources/zotero/corrections.csv for every source record of the book
(`sourceKey,field,was,value,note`): zotero.sqlite stays frozen as the
historical record, and dedup.py applies the overlay as it reads it. A source
record already holding the value gets no row, and a hand row for the same
record and field wins (over a page row of another case, too). Two corrections
of one record's field keep the last, since dedup.py refuses two rows for it.
Every decided verdict is also written back to match-review.csv (`verdict`,
`note`), which takes the case off the page. An unsure verdict writes nothing;
its note is printed.

Each row's note (`reason` in the reject list, `note`, `notes`) starts
"[review-page <key>]". A pull replaces the page's rows of every case it has a
verdict file for, so pulling is idempotent and a changed verdict changes its
rows. Rows of a case with no file in the folder are kept, and so are those of a
verdict the pull skips, whose case stays as it was (its verdict and its
corrections are not pulled). A verdict is skipped, with a warning, when it is
not a case, doesn't fit the case's kind, or would write no row: a reject with
no record or with a record that has neither a server nor an 001 (an empty pair
would reject every record for the book), a title verdict with no main title
or for a book with a hand display-title row, a merge verdict without its pair or
whose pair has no split-decision row, or a status that is neither "decided"
nor "unsure". Its case stays on the page. Rows without the prefix are never touched,
except a merge case's split-decision row, which the verdict owns. An empty
folder is refused.

Save the collection first (one <key>.json per document), then run:

  python3 sources/marc/pull_verdicts.py <out_dir>/verdicts

and then whichever follow-ups it prints (the dedup for a correction or a split,
marc-prune for rejects, a site rebuild). A reject changed to another verdict
removes its row, but the record an earlier marc-prune deleted stays deleted, so
the pull also prints the git command that puts it back.
"""
import csv
import glob
import json
import os
import re
import subprocess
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


def case_of(note):
    m = TAG.match(note or "")
    return m and m[1]


def replace_rows(path, col, owned, new, label, changes, drop=lambda r: False):
    """Drop the page's rows of every case in `owned` (and any row `drop`
    names) from `path`, add `new`, and note what was added or removed."""
    cols, rows = read(path)
    gone = lambda r: case_of(r.get(col)) in owned or drop(r)
    old = [r for r in rows if gone(r)]
    kept = [r for r in rows if not gone(r)]
    write(path, cols, kept + new)
    key = lambda r: tuple(r.get(c, "") for c in cols)
    for r in sorted(set(map(key, new)) - set(map(key, old))):
        changes.append((label, "+ " + ",".join(r)))
    for r in sorted(set(map(key, old)) - set(map(key, new))):
        changes.append((label, "- " + ",".join(r)))


def restore(key):
    """The command that puts back the committed record of `key` that a
    marc-prune deleted."""
    here = f"artists-books-marc/{key}.xml"  # git runs in HERE
    rel = os.path.relpath(os.path.join(HERE, here))  # printed for the user's cwd
    git = lambda *a: subprocess.run(["git", *a], cwd=HERE, capture_output=True, text=True)
    gone = git("log", "-1", "--format=%H", "--diff-filter=D", "--", here).stdout.strip()
    if gone and not os.path.exists(os.path.join(HERE, here)):
        return f"git restore --source={gone[:12]}^ -- {rel}"
    if git("cat-file", "-e", f"HEAD:./{here}").returncode == 0:
        return f"git restore --source=HEAD -- {rel}"
    return f"# no committed record for {key}; retry it as a residual harvest (sources/marc/README.md)"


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
    _, split_rows = read(SPLITS)
    split_pairs = {(r["keyA"], r["keyB"]) for r in split_rows}
    hand_corrections = {(r["sourceKey"].strip(), r["field"].strip()) for r in correction_rows
                        if not TAG.match(r["note"] or "")}

    warnings, changes = [], []
    rejects, titles, splits, fixes = [], [], {}, {}
    owned = set(verdicts)  # cases whose page rows this pull replaces
    for key, v in sorted(verdicts.items()):
        c = by_key.get(key)
        if c is None:
            warnings.append(f"{key}: not a case in match-review.csv, skipped")
            owned.discard(key)
            continue
        notes = (v.get("notes") or "").strip()
        status = v.get("status")
        if status == "unsure":
            print(f"unsure  {key}: {notes or '(no note)'}")
            if c["verdict"]:  # a decided case changed back to unsure reopens it
                c.update(verdict="", note="")
            continue
        if status != "decided":
            warnings.append(f"{key}: status {status!r} is neither decided nor unsure, "
                            "skipped; its earlier rows and verdict are kept")
            owned.discard(key)
            continue
        verdict = v.get("verdict")
        if verdict not in VERDICTS.get(c["kind"], ()):
            warnings.append(f"{key}: verdict {verdict!r} doesn't fit a {c['kind']} case, "
                            "skipped; its earlier rows and verdict are kept")
            owned.discard(key)
            continue
        rec = v.get("record")
        skip = None  # why the verdict writes no row; its case stays as it was
        if verdict == "reject":
            if not rec:
                skip = "rejected, but the page showed no record, so there is no reject row"
            else:
                server = (rec.get("server") or "").strip()
                cn = (rec.get("controlNumber") or "").strip()
                if not server and not cn:
                    skip = ("rejected record has neither a server (999 $d) nor an 001, and an "
                            "empty pair would reject every record for the book; add a row by hand")
                else:
                    if not server or not cn:
                        warnings.append(f"{key}: rejected record has no "
                                        f"{'server (999 $d)' if not server else '001'}; the row "
                                        f"rejects every record for the book "
                                        f"{'with 001 ' + cn if cn else 'from ' + server}")
                    why = notes or f"not this book: {rec.get('title', '')}"
                    rejects.append({"canonicalKey": key, "server": server,
                                    "controlNumber": cn, "reason": tagged(why, key)})
        elif verdict == "title":
            main_title = (v.get("mainTitle") or "").strip()
            if not main_title:
                skip = "show-own-title verdict with no main title"
            elif key in hand_display:
                # the hand row wins (the page's earlier row for the book is
                # dropped below, or the book would have two display titles)
                skip = "display-titles.csv has a hand row for the book"
            else:
                titles.append({"canonicalKey": key, "mainTitle": main_title,
                               "subtitle": (v.get("subtitle") or "").strip(),
                               "note": tagged(notes or "the catalogue titles the book differently", key)})
        elif verdict in ("same", "different"):
            pair = v.get("pair") or {}
            pair = (pair.get("keyA"), pair.get("keyB"))
            if not all(pair):
                skip = "merge verdict saved without its pair"
            elif pair not in split_pairs:
                skip = f"no row for pair {pair[0]},{pair[1]} in the split decisions"
            else:
                splits[pair] = ("same" if verdict == "same" else "no", tagged(notes, key))
        if skip:
            warnings.append(f"{key}: {skip}; verdict skipped, its corrections too, and the "
                            "case keeps its earlier rows and verdict")
            owned.discard(key)
            continue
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
                    k = (src["key"].strip(), field)
                    if k in fixes and fixes[k][1]["value"] != value:
                        warnings.append(f"{key}: two corrections of {k[0]} {field}, "
                                        f"kept the last ({value!r})")
                    fixes[k] = (key, {"sourceKey": k[0], "field": field, "was": was,
                                      "value": value, "note": tagged(notes, key)})
        c.update(verdict=verdict, note=notes)

    # dedup.py refuses two rows for one record's field: a hand row wins over a
    # kept page row of a case not in this pull, and a kept page row over a new
    # one (its case must be re-pulled to change it)
    other = {}
    for r in correction_rows:
        case = case_of(r["note"])
        if case and case not in owned:
            k = (r["sourceKey"].strip(), r["field"].strip())
            if k in hand_corrections:
                warnings.append(f"{case}: corrections.csv has a hand row for {k[0]} {k[1]}, "
                                "the page's row is dropped")
            else:
                other[k] = case
    for k in sorted(set(fixes) & set(other)):
        warnings.append(f"{fixes.pop(k)[0]}: {other[k]}'s page row "
                        f"already corrects {k[0]} {k[1]}, skipped")
    shadowed = lambda r: (case_of(r["note"]) not in owned and bool(case_of(r["note"]))
                          and (r["sourceKey"].strip(), r["field"].strip()) in hand_corrections)

    replace_rows(REJECTED, "reason", owned, rejects, "reject", changes)
    # a removed reject row doesn't bring back the record an earlier prune deleted
    _, reject_rows = read(REJECTED)
    still = {r["canonicalKey"] for r in reject_rows}
    withdrawn = sorted({line[2:].split(",", 1)[0] for label, line in changes
                        if label == "reject" and line.startswith("- ")} - still)
    # a hand row wins over a page row, even one of a case not in this pull
    replace_rows(DISPLAY, "note", owned, titles, "display", changes,
                 drop=lambda r: bool(case_of(r["note"])) and r["canonicalKey"] in hand_display)
    replace_rows(CORRECTIONS, "note", owned, [row for _, row in fixes.values()], "zotero", changes,
                 drop=shadowed)
    if splits:
        cols, rows = read(SPLITS)
        for r in rows:
            d = splits.pop((r["keyA"], r["keyB"]), None)
            if d and (r["decision"], r["notes"]) != d:
                changes.append(("split", f"~ {r['keyA']},{r['keyB']}: {r['decision']} -> {d[0]}"))
                r["decision"], r["notes"] = d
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
    for key in withdrawn:
        follow.append(f"# {key}'s reject was withdrawn: put back the record marc-prune deleted")
        follow.append(restore(key))
    if "reject" in kinds:
        follow.append("make -C sources marc-prune   # re-mines the occurrences too")
    if kinds & {"reject", "display", "split", "zotero"}:
        follow.append("make all")
    if follow:
        print("\nThen run:\n  " + "\n  ".join(follow))
    decided = sum(1 for v in verdicts.values() if v.get("status") == "decided")
    print(f"{len(verdicts)} verdicts ({decided} decided) -> {len(changes)} row changes", file=sys.stderr)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
