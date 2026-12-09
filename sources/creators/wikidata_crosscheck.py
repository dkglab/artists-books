#!/usr/bin/env python3
"""Cross-check the agents' Wikidata QIDs against the #2 reconciliation (#187).

sources/zotero/all-creators-reconciled.csv gives a Wikidata QID, found by hand
or by OpenRefine, for many Zotero creators. Each such creator is traced to the
agents of this authority through the works it is credited on: its Zotero items
(all-item_creators.csv), their canonical keys (the sourceKeys of
artists-books.csv and reference-works.csv), and the agents agents.csv credits
on those works. Among them, the agent whose name has the same words as the
Zotero name (accents, case and punctuation ignored, and the shorter name's
words all found in the longer one's) is the match; none or several and the
creator is counted as unplaced.

Writes sources/creators/wikidata-candidates.csv, for review: one row per agent
and reconciled QID that is not the agent's own, `differs` when the agent has
another QID and `candidate` when it has none. An agent whose Zotero creators
were reconciled to several QIDs gets a row for each, so pick one. A row worth
keeping becomes a decision:

    wikidata,<key>,<QID>

where <key> is the row's decisionKey (an lc:/viaf:/isni: key, or the field:
key of one of the agent's credits). Matching QIDs are only counted.

    python3 sources/creators/wikidata_crosscheck.py
"""
import collections
import csv
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from build import fold, name_key, split_dates, strip_roles  # noqa: E402

D = "sources/creators"
Z = "sources/zotero"
OUT = f"{D}/wikidata-candidates.csv"


def read(path):
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def words(name):
    """The folded words of a name, dates and role words dropped."""
    name, _ = split_dates(strip_roles(name))
    return frozenset(w for w in (fold(t) for t in re.split(r"[\s,.;:()]+", name)) if w)


def main():
    canon = {}
    for f in ("sources/artists-books.csv", "sources/reference-works.csv"):
        for r in read(f):
            for k in r["sourceKeys"].split(";"):
                canon[k.strip().split(":")[-1]] = r["canonicalKey"]
    works = collections.defaultdict(set)
    for r in read(f"{Z}/all-item_creators.csv"):
        if r["itemKey"] in canon:
            works[r["creatorID"]].add(canon[r["itemKey"]])

    authority = {a["agentKey"]: a for a in read(f"{D}/authority.csv")}
    credited = collections.defaultdict(set)
    # A field: key is built from the field's whole heading, as build.py builds
    # it, so it is looked up in occurrences.csv. Only MARC fields have one: an
    # agent credited from Zotero alone was matched to a MARC agent by name, so
    # it has MARC fields too.
    heading = {(o["source"], o["canonicalKey"], o["tag"], o["position"]): o["heading"]
               for o in read(f"{D}/occurrences.csv")}
    field_key = {}
    for r in read(f"{D}/agents.csv"):
        credited[r["canonicalKey"]].add(r["agentKey"])
        h = heading.get((r["source"], r["canonicalKey"], r["tag"], r["position"]))
        if h is not None:
            field_key.setdefault(r["agentKey"], f"field:{r['source']}:{r['canonicalKey']}:"
                                                f"{r['tag']}:{name_key(r['tag'], h)}")

    def decision_key(a):
        for kind, col in (("lc", "lcId"), ("viaf", "viaf"), ("isni", "isni")):
            if a[col]:
                return f"{kind}:{a[col]}"
        return field_key[a["agentKey"]]

    stats = collections.Counter()
    # agent -> reconciled QID -> the Zotero creators that gave it
    found = collections.defaultdict(lambda: collections.defaultdict(
        lambda: {"ids": set(), "names": set()}))
    for r in read(f"{Z}/all-creators-reconciled.csv"):
        q = r["wikidata identifiers"].strip()
        if not q:
            continue
        stats["reconciled"] += 1
        zw = words(r["name"])
        matches = set()
        for ck in works.get(r["creatorID"], ()):
            for key in credited.get(ck, ()):
                aw = words(authority[key]["label"])
                if zw and aw and (zw <= aw or aw <= zw):
                    matches.add(key)
        if len(matches) != 1:
            stats["no agent" if not matches else "several agents"] += 1
            continue
        f = found[matches.pop()][q]
        f["ids"].add(r["creatorID"])
        f["names"].add(r["name"])

    rows = []
    for key, qids in found.items():
        a = authority[key]
        if a["wikidata"] in qids and len(qids) == 1:
            stats["agrees"] += 1
            continue
        status = "differs" if a["wikidata"] else "candidate"
        stats[status] += 1
        for q, f in sorted(qids.items()):
            if q == a["wikidata"]:
                continue
            rows.append({"status": status, "decisionKey": decision_key(a), "agentKey": key,
                         "label": a["label"], "agentQid": a["wikidata"], "reconciledQid": q,
                         "zoteroNames": " | ".join(sorted(f["names"])),
                         "creatorIDs": ";".join(sorted(f["ids"], key=int))})

    with open(OUT, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]) if rows else ["status"],
                           lineterminator="\n")
        w.writeheader()
        w.writerows(sorted(rows, key=lambda r: (r["status"], r["label"], r["reconciledQid"])))
    print(f"{dict(stats)}; {len(rows)} rows -> {OUT}", file=sys.stderr)


if __name__ == "__main__":
    main()
