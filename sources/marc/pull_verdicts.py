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
record already holding the value gets no row. dedup.py refuses two rows for
one record's field, so a correction that a hand row, a kept page row of a case
not in this pull, or an earlier case of this pull already makes with another
value skips its case whole (with the same value, the existing row stands for
it). A hand row also wins over a page row of a case not in this pull.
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
nor "unsure", or whose correction clashes with another row (above). Its case
stays on the page. Rows without the prefix are never touched,
except a merge case's split-decision row, which the verdict owns. An empty
folder is refused.

Save the collection first (one <key>.json per document), then run:

  python3 sources/marc/pull_verdicts.py <out_dir>/verdicts

and then whichever follow-ups it prints (the dedup for a correction or a split,
marc-prune for rejects, a site rebuild). A reject changed to another verdict
removes its row, but the record an earlier marc-prune deleted (or wrote the
book's premerged or manual record over) stays gone, so the pull also prints the
git command that puts back the one the reject named, found in git by its server
and 001.
"""
import csv
import glob
import json
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET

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


MARC_NS = {"m": "http://www.loc.gov/MARC21/slim"}


def ident(xml):
    """A MARC record's (server, 001): its 999 $d and control number."""
    try:
        rec = ET.fromstring(xml).find("m:record", MARC_NS)
    except ET.ParseError:
        return None
    if rec is None:
        return None
    cn = next((c.text or "" for c in rec.findall("m:controlfield", MARC_NS)
               if c.get("tag") == "001"), "")
    server = next((sf.text or "" for d in rec.findall("m:datafield", MARC_NS) if d.get("tag") == "999"
                   for sf in d.findall("m:subfield", MARC_NS) if sf.get("code") == "d"), "")
    return server.strip(), cn.strip()


def restore(key, want):
    """The command that puts back `key`'s record (server, 001) `want`, the one
    a withdrawn reject named, which a marc-prune deleted or wrote another
    record (the book's premerged or manual one) over."""
    here = f"artists-books-marc/{key}.xml"  # git runs in HERE
    rel = os.path.relpath(os.path.join(HERE, here))  # printed for the user's cwd
    git = lambda *a: subprocess.run(["git", *a], cwd=HERE, capture_output=True)
    matches = lambda x: x is not None and all(
        not w or w == h for w, h in zip(want, x))  # an empty half matches any value
    path = os.path.join(HERE, here)
    if os.path.exists(path):
        with open(path, "rb") as fh:
            if matches(ident(fh.read())):
                return f"# {key}'s rejected record is still in place; nothing to put back"
    # an uncommitted prune, then the last commit that deleted or replaced it
    sources = ["HEAD"] + [h + "^" for h in git(
        "log", "--format=%H", "--diff-filter=DM", "--", here).stdout.decode().split()]
    for src in sources:
        old = git("show", f"{src}:./{here}")
        if old.returncode == 0 and matches(ident(old.stdout)):
            return f"git restore --source={src if src == 'HEAD' else src[:12] + '^'} -- {rel}"
    return (f"# no committed copy of {key}'s record {want[0]} {want[1]}; "
            "retry it as a residual harvest (sources/marc/README.md)")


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
    hand_corrections = {(r["sourceKey"].strip(), r["field"].strip()): r["value"].strip()
                        for r in correction_rows if not TAG.match(r["note"] or "")}

    warnings, changes = [], []
    plans = {}  # a decided case's rows, written once its corrections are settled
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
        plan = {"rejects": [], "titles": [], "splits": {}, "fixes": {}, "verdict": verdict, "notes": notes}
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
                    plan["rejects"].append({"canonicalKey": key, "server": server,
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
                plan["titles"].append({"canonicalKey": key, "mainTitle": main_title,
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
                plan["splits"][pair] = ("same" if verdict == "same" else "no", tagged(notes, key))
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
                elif was != value:
                    k = (src["key"].strip(), field)
                    if k in plan["fixes"] and plan["fixes"][k]["value"] != value:
                        warnings.append(f"{key}: two corrections of {k[0]} {field}, "
                                        f"kept the last ({value!r})")
                    plan["fixes"][k] = {"sourceKey": k[0], "field": field, "was": was,
                                        "value": value, "note": tagged(notes, key)}
        plans[key] = plan

    # dedup.py refuses two rows for one record's field, so a correction that
    # another row already makes with another value would be lost: a hand row,
    # a kept page row of a case not in this pull (its case must be re-pulled to
    # change it), or an earlier case of this pull. Such a case is skipped whole,
    # like any verdict that can't write its rows, and stays on the page. A
    # skipped case keeps its page rows, which may clash with another case in
    # turn, so this repeats until nothing clashes.
    page_fixes = [(case_of(r["note"]), (r["sourceKey"].strip(), r["field"].strip()), r["value"].strip())
                  for r in correction_rows if case_of(r["note"])]
    while True:
        other = {k: (case, value) for case, k, value in page_fixes
                 if case not in owned and k not in hand_corrections}
        first, clash = {}, None
        for key in sorted(plans):
            for k, row in plans[key]["fixes"].items():
                value, by = row["value"], None
                if k in hand_corrections and hand_corrections[k] != value:
                    by = "a hand row", hand_corrections[k]
                elif k in other and other[k][1] != value:
                    by = f"{other[k][0]}'s page row", other[k][1]
                elif k in first and first[k][1] != value:
                    by = f"{first[k][0]}'s verdict in this pull", first[k][1]
                if by:
                    clash = key, f"{by[0]} already corrects {k[0]} {k[1]} to {by[1]!r}, not {value!r}"
                    break
                first.setdefault(k, (key, value))
            if clash:
                break
        if not clash:
            break
        key, why = clash
        warnings.append(f"{key}: {why}; verdict skipped, its corrections too, and the "
                        "case keeps its earlier rows and verdict")
        owned.discard(key)
        del plans[key]

    for case, k, _ in page_fixes:
        if k in hand_corrections and case not in owned:
            warnings.append(f"{case}: corrections.csv has a hand row for {k[0]} {k[1]}, "
                            "the page's row is dropped")

    rejects, titles, splits, fixes = [], [], {}, []
    for key, plan in sorted(plans.items()):
        rejects += plan["rejects"]
        titles += plan["titles"]
        splits.update(plan["splits"])
        # a row that says what another row already says is left out
        fixes += [row for k, row in plan["fixes"].items()
                  if k not in hand_corrections and k not in other and first[k][0] == key]
        by_key[key].update(verdict=plan["verdict"], note=plan["notes"])
    shadowed = lambda r: (case_of(r["note"]) not in owned and bool(case_of(r["note"]))
                          and (r["sourceKey"].strip(), r["field"].strip()) in hand_corrections)

    # the reject a withdrawn page row named, to find its record in git
    _, reject_rows = read(REJECTED)
    named = {r["canonicalKey"]: (r["server"].strip(), r["controlNumber"].strip())
             for r in reject_rows if case_of(r["reason"]) in owned}
    replace_rows(REJECTED, "reason", owned, rejects, "reject", changes)
    # a removed reject row doesn't bring back the record an earlier prune deleted
    _, reject_rows = read(REJECTED)
    still = {r["canonicalKey"] for r in reject_rows}
    withdrawn = sorted({line[2:].split(",", 1)[0] for label, line in changes
                        if label == "reject" and line.startswith("- ")} - still)
    # a hand row wins over a page row, even one of a case not in this pull
    replace_rows(DISPLAY, "note", owned, titles, "display", changes,
                 drop=lambda r: bool(case_of(r["note"])) and r["canonicalKey"] in hand_display)
    replace_rows(CORRECTIONS, "note", owned, fixes, "zotero", changes,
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
    if kinds & {"split", "zotero"}:
        # a corrected ISBN can undo a merge too, and a book split off from its
        # canonical member gets another key
        follow.append("# re-key the MARC of any book whose canonical key the dedup changed (#262)")
    if "zotero" in kinds:
        follow.append("# a book whose ISBN changed can be retried as a residual harvest (sources/marc/README.md)")
    for key in withdrawn:
        follow.append(f"# {key}'s reject was withdrawn: put back the record it named")
        follow.append(restore(key, named.get(key, ("", ""))))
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
