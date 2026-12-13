#!/usr/bin/env python3
"""Turn the publisher review page's verdicts into decisions.csv rows (#197).

The page keeps one document per case (its cases.json id) in its `verdicts`
collection:

  {status: "decided" | "unsure" | "withdrawn", kind, subject, choice, typed,
   rows, pairs: {clusterKey: "same" | "different" | "?"}, creatorSplit,
   notes, case, ...}

`case` is the case as the page showed it. A decided case leaves cases.json
once its rows are applied (a merge makes the pair one cluster), and the page
keeps showing it from that copy, so its answer can still be changed there.

A decided verdict becomes:
  - for a picked option, `rows`: the option's decisions.csv rows exactly as
    cases.json gave them when the verdict was saved;
  - for a typed publisher name (choice "typed" on a credit case), a `move` of
    the credit to the name's cluster, by build.py's own match key, plus a
    `label` when no cluster has that key yet (the new cluster is then
    labelled as typed);
  - for a typed QID (choice "typed" on a cluster case), a `wikidata` row;
  - for a merge case, a `merge` for each candidate judged the same press and
    a `distinct` for each judged different ("Can't tell" writes nothing, so
    that pair stays on the page).
A several-creator-agents verdict whose reviewer said the creator records are
one body split in the creator authority is printed as a follow-up: that is a
merge in sources/creators/decisions.csv, not here.
An unsure or withdrawn verdict writes no rows, so a pull removes the rows
an earlier answer gave the case: that is how a wrong merge is undone. The
next review_cases.py run then offers the case again.

Each row's note is "[review-page <case>] <reviewer's note>". Rows with that
prefix are the page's: a pull replaces the rows of every case it has a verdict
file for, so pulling is idempotent and a verdict changed on the page changes
its rows here. Rows of a case with no file in the folder are kept, so a
partial folder loses nothing; to drop a case's rows, delete them by hand.
Hand-written rows are always kept. An empty folder is refused.

Save the collection as one <case id>.json per document (its data), then:

  python3 sources/publishers/pull_verdicts.py <folder>
  make -C sources publishers-rebuild
"""
import csv
import glob
import importlib.util
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
DECISIONS = os.path.join(HERE, "decisions.csv")
AUTHORITY = os.path.join(HERE, "authority.csv")
OCCURRENCES = os.path.join(HERE, "occurrences.csv")
TAG = re.compile(r"^\[review-page ([^\]\s]+)\]")
ACTIONS = {"merge", "move", "agent", "wikidata", "label", "distinct"}


def load_build():
    spec = importlib.util.spec_from_file_location("publishers_build", os.path.join(HERE, "build.py"))
    mod = importlib.util.module_from_spec(spec)
    cwd = os.getcwd()
    os.chdir(os.path.join(HERE, "..", ".."))  # build.py finds creators/build.py from the repo root
    try:
        spec.loader.exec_module(mod)
    finally:
        os.chdir(cwd)
    return mod


def rows_for(case, v, known_keys, match_key, warnings, followups):
    if v.get("status") != "decided":
        return []
    # A note typed over several lines is kept on one: decisions.csv is read
    # back a line at a time (main), so no field may span lines.
    note = f"[review-page {case}] {' '.join((v.get('notes') or '').split())}".strip()
    subject = v.get("subject") or ""
    out = []
    if v.get("kind") == "merge":
        a = subject
        for b, answer in sorted((v.get("pairs") or {}).items()):
            if answer == "same":
                out.append({"action": "merge", "a": a, "b": f"name:{b}"})
            elif answer == "different":
                out.append({"action": "distinct", "a": a, "b": f"name:{b}"})
        if not out:
            warnings.append(f"{case}: decided, but no candidate answered, no rows")
    elif v.get("choice") == "typed":
        typed = (v.get("typed") or "").strip()
        if subject.startswith("field:"):
            k = match_key(typed)
            if not k:
                warnings.append(f"{case}: typed name {typed!r} has no match key, skipped")
            else:
                out.append({"action": "move", "a": subject, "b": f"name:{k}"})
                if k not in known_keys:
                    out.append({"action": "label", "a": f"name:{k}", "b": typed})
        elif subject.startswith("name:"):
            if re.fullmatch(r"Q[1-9]\d*", typed):
                out.append({"action": "wikidata", "a": subject, "b": typed})
            else:
                warnings.append(f"{case}: typed QID {typed!r} is not a QID, skipped")
        else:
            warnings.append(f"{case}: typed answer for subject {subject!r}, skipped")
    else:
        for r in v.get("rows") or []:
            if r.get("action") not in ACTIONS:
                warnings.append(f"{case}: unknown action {r.get('action')!r}, skipped")
                continue
            out.append({"action": r["action"], "a": r.get("a", ""), "b": r.get("b", "")})
        if not out:
            warnings.append(f"{case}: decided, but no option chosen, no rows")
    if v.get("creatorSplit"):
        followups.append(f"{case}: the creator records {', '.join(v.get('creatorKeys') or [])} are one body: "
                         f"add a creator merge in sources/creators/decisions.csv")
    for r in out:
        r["note"] = note
    return out


def main(folder):
    verdicts = {}
    for p in sorted(glob.glob(os.path.join(folder, "*.json"))):
        with open(p, encoding="utf-8") as f:
            verdicts[os.path.basename(p)[:-5]] = json.load(f)
    if not verdicts:
        sys.exit(f"no verdict files (*.json) in {folder!r}; nothing pulled")

    match_key = load_build().match_key
    with open(OCCURRENCES, newline="", encoding="utf-8") as f:
        known_keys = {match_key(r["name"]) for r in csv.DictReader(f)}
    with open(AUTHORITY, newline="", encoding="utf-8") as f:
        known_keys |= {r["clusterKey"] for r in csv.DictReader(f)}

    # Kept rows are written back as their own lines, so a pull never
    # requotes the hand-written ones. (No field spans lines in this file.)
    with open(DECISIONS, newline="", encoding="utf-8") as f:
        lines = f.read().splitlines()
    cols = next(csv.reader(lines[:1]))
    rows = []
    for line in lines[1:]:
        if line.strip():
            rows.append({**dict(zip(cols, next(csv.reader([line])))), "_line": line})

    def case_of(x):
        m = TAG.match(x.get("note") or "")
        return m.group(1) if m else None
    old = [x for x in rows if case_of(x) in verdicts]
    kept = [x for x in rows if case_of(x) not in verdicts]

    warnings, followups, new = [], [], []
    for case, v in sorted(verdicts.items()):
        new += rows_for(case, v, known_keys, match_key, warnings, followups)
        if v.get("status") in ("unsure", "withdrawn"):
            print(f"{v['status']:<9} {case}: {(v.get('notes') or '').strip() or '(no note)'}")

    key = lambda x: (x["action"], x["a"], x["b"], x["note"])
    added = sorted(set(map(key, new)) - set(map(key, old)))
    removed = sorted(set(map(key, old)) - set(map(key, new)))
    with open(DECISIONS + ".tmp", "w", newline="", encoding="utf-8") as f:
        f.write(lines[0] + "\n")
        f.writelines(x["_line"] + "\n" for x in kept)
        w = csv.DictWriter(f, cols, lineterminator="\n", extrasaction="ignore")
        w.writerows(new)
    os.replace(DECISIONS + ".tmp", DECISIONS)
    for x in added:
        print("+ " + ",".join(x))
    for x in removed:
        print("- " + ",".join(x))
    for m in followups:
        print("follow-up: " + m)
    for m in warnings:
        print("warning: " + m, file=sys.stderr)
    print(f"{len(verdicts)} verdicts -> {len(new)} rows "
          f"({len(added)} added, {len(removed)} removed)", file=sys.stderr)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
