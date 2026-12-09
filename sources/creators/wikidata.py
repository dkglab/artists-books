#!/usr/bin/env python3
"""Freeze Wikidata QIDs for the creator authority's identifiers (#187).

Every LC name-authority id, VIAF id, ISNI and GND id that occurrences.csv
carries (GND only from there), or
that lc-viaf.csv links an LC id to, is looked up on the Wikidata Query Service
through the item property that holds it:

  lc    wdt:P244  Library of Congress authority ID
  viaf  wdt:P214  VIAF cluster ID
  isni  wdt:P213  ISNI, which Wikidata has stored both bare and in groups of
                  four ("0000 0001 2107 6862"), so both forms are asked for
  gnd   wdt:P227  GND id. Many agents from German (K10plus) records carry
                  only this, so it is their one route to a QID

and every hit is written to sources/creators/wikidata.csv (property,id,qid).
The file is keyed by identifier, not by agent, so it stays valid when build.py
clusters the agents differently; build.py turns it into one QID per agent.
`wdt:` gives only an item's best-rank statements, so a deprecated id (a VIAF
cluster since merged away) does not match, and a redirected item is not
returned at all.

Like lc-viaf.csv it is a one-time external lookup, frozen and committed: the
build reads only the CSV. It is cheap (a few dozen queries of 200 ids each),
so a refresh simply redoes it all:

    python3 sources/creators/wikidata.py [--batch 200]
"""
import argparse
import csv
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

D = "sources/creators"
OUT = f"{D}/wikidata.csv"
ENDPOINT = "https://query.wikidata.org/sparql"
UA = "artists-books-reconcile/1.0 (research catalogue; Wikidata id lookups)"
PROPS = {"lc": "P244", "viaf": "P214", "isni": "P213", "gnd": "P227"}


def to_wikidata(kind, v):
    if kind != "isni":
        return [v]
    return [v, " ".join(v[i:i + 4] for i in range(0, 16, 4))]


def from_wikidata(kind, v):
    return v.replace(" ", "") if kind == "isni" else v


def query(kind, ids):
    values = " ".join(json.dumps(w) for v in ids for w in to_wikidata(kind, v))
    q = (f"SELECT ?id ?item WHERE {{ VALUES ?id {{ {values} }} "
         f"?item wdt:{PROPS[kind]} ?id . }}")
    body = urllib.parse.urlencode({"query": q}).encode()
    for attempt in range(5):
        try:
            req = urllib.request.Request(ENDPOINT, data=body, headers={
                "User-Agent": UA, "Accept": "application/sparql-results+json",
                "Content-Type": "application/x-www-form-urlencoded"})
            with urllib.request.urlopen(req, timeout=120) as r:
                data = json.load(r)
            return [(from_wikidata(kind, b["id"]["value"]),
                     b["item"]["value"].rsplit("/", 1)[-1])
                    for b in data["results"]["bindings"]]
        except urllib.error.HTTPError as e:
            # 429: WDQS asks for a pause in Retry-After.
            wait = int(e.headers.get("Retry-After") or 0) if e.code == 429 else 0
            print(f"  {kind}: HTTP {e.code}, retrying", file=sys.stderr)
            time.sleep(max(wait, 5 * (attempt + 1)))
        except Exception as e:  # timeouts, connection resets
            print(f"  {kind}: {e}, retrying", file=sys.stderr)
            time.sleep(5 * (attempt + 1))
    sys.exit(f"{kind}: giving up after 5 attempts; {OUT} left unchanged")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--batch", type=int, default=200)
    args = ap.parse_args()

    ids = {k: set() for k in PROPS}
    with open(f"{D}/occurrences.csv", newline="", encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            for kind, field in (("lc", "lcId"), ("viaf", "viaf"), ("isni", "isni"), ("gnd", "gnd")):
                ids[kind].update(v for v in r[field].split(";") if v)
    with open(f"{D}/lc-viaf.csv", newline="", encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            for kind in ("viaf", "isni"):
                if r[kind]:
                    ids[kind].add(r[kind])
            ids["lc"].update(v for v in r["replacedBy"].split(";") if v)
    # A malformed ISNI can't be spaced into Wikidata's form, so it can't match.
    ids["isni"] = {v for v in ids["isni"] if len(v) == 16}

    rows = set()
    for kind in PROPS:
        todo = sorted(ids[kind])
        for i in range(0, len(todo), args.batch):
            rows.update((kind, v, q) for v, q in query(kind, todo[i:i + args.batch]))
            time.sleep(1)
        print(f"{kind}: {len(todo)} ids, {sum(1 for r in rows if r[0] == kind)} hits",
              file=sys.stderr)

    with open(OUT + ".tmp", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["property", "id", "qid"])
        w.writerows(sorted(rows))
    os.replace(OUT + ".tmp", OUT)
    print(f"{len(rows)} rows -> {OUT}", file=sys.stderr)


if __name__ == "__main__":
    main()
