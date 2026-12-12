#!/usr/bin/env python3
"""Freeze Wikidata candidates for the publisher clusters (issue #197, step 2).

For every cluster in sources/publishers/authority.csv that build.py could not
give a creator agent (basis minted or wikidata), the cluster's label is
searched on Wikidata. Every item whose label or alias, in any language, has
the cluster's match key (build.match_key: "Coracle" = "Coracle Press"), and
which is a publisher or an institution of a kind that publishes (below), is
written to sources/publishers/wikidata.csv. A band, an album or a boat of the
same name is not kept.

  search   the cluster label searched for (build.py looks a cluster up by it)
  qid      a candidate, or empty for a search that found none (so it isn't
           repeated)
  label    the candidate's label or alias that matched
  classes  which kinds of publisher it is an instance of (wdt:P31/wdt:P279*):
           "publisher" (publishing house, small press, private press, imprint,
           university press, printery, periodical), "institution" (museum, art
           gallery, artist-run space, art institution, artist cooperative, art
           academy, educational institution, library, cultural institution),
           ";"-joined. "Organization" alone is not enough: Wikidata's
           subclass tree makes nearly anything one (albums, bands, even
           templates), so it found mostly noise.
  human    y when the item is also a person (wdt:P31 wd:Q5), which build.py
           does not accept

Everything goes through the Wikidata Query Service. The search is
CirrusSearch's inlabel:, which looks at the labels and aliases of every
language at once, so "Ediciones Vigía" and "Edition Hansjörg Mayer" are found
under their own names. It runs inside WDQS through its wikibase:mwapi service,
so one query searches a batch of labels and returns every candidate's labels
and aliases with it. Calling the search API directly from here was throttled
to about one request a minute. A second query gives the candidates' classes.

Like sources/creators/wikidata.csv it is an external lookup, frozen and
committed: the build reads only the CSV. It is resumable: a search already in
the file is not repeated, so after build.py relabels or adds clusters, a rerun
looks up only the new labels. --refresh redoes everything.

    python3 sources/publishers/wikidata.py [--refresh] [--limit N] [--batch 10]
"""
import argparse
import collections
import importlib.util
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

D = "sources/publishers"
OUT = f"{D}/wikidata.csv"
WDQS = "https://query.wikidata.org/sparql"
UA = "artists-books-reconcile/1.0 (research catalogue; Wikidata publisher lookups)"
FIELDS = ["search", "qid", "label", "classes", "human"]

CLASSES = {
    "publisher": ["Q2085381", "Q1320047", "Q1661080", "Q748822", "Q2608849", "Q479716",
                  "Q47003909", "Q1002697"],
    "institution": ["Q33506", "Q1007870", "Q4034417", "Q20897549", "Q4801240", "Q383092",
                    "Q2385804", "Q7075", "Q3152824", "Q1030034"],
}

_spec = importlib.util.spec_from_file_location(
    "publishers_build", os.path.join(os.path.dirname(os.path.abspath(__file__)), "build.py"))
build = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build)


def sparql(query):
    body = urllib.parse.urlencode({"query": query}).encode()
    for attempt in range(6):
        try:
            req = urllib.request.Request(WDQS, data=body, headers={
                "User-Agent": UA, "Accept": "application/sparql-results+json",
                "Content-Type": "application/x-www-form-urlencoded"})
            with urllib.request.urlopen(req, timeout=120) as r:
                return json.load(r)["results"]["bindings"]
        except urllib.error.HTTPError as e:
            wait = int(e.headers.get("Retry-After") or 0) if e.code in (429, 503) else 0
            print(f"  HTTP {e.code} (Retry-After {e.headers.get('Retry-After')}), retrying", file=sys.stderr)
            time.sleep(max(wait, 5 * (attempt + 1)))
        except Exception as e:  # timeouts, resets
            print(f"  {e}, retrying", file=sys.stderr)
            time.sleep(5 * (attempt + 1))
    sys.exit(f"giving up after 6 attempts; {OUT} keeps what was saved")


def lit(s):
    return json.dumps(s, ensure_ascii=False)


def needles(label):
    """The label's longest word that isn't a generic one, as written and with
    its accents folded. A name with the cluster's match key contains its core
    words in one spelling or the other."""
    ws = re.findall(r"\w+", label.lower())
    core = [w for w in ws if build.plain(w) not in build.GENERIC] or ws
    w = max(core, key=len) if core else label.lower().strip()
    return {w, build.plain(w)}


def search(labels):
    """{label: {qid: [its labels and aliases containing a needle]}}

    Only names containing one of the batch's needles come back: a common
    word's hits (taxa, places, family names) carry labels in hundreds of
    languages, which made a batch's response several megabytes. The filter is
    one constant pattern for the whole batch, since one that depends on ?q
    makes Blazegraph run the search before ?q is bound. wikibase:limit "once"
    keeps mwapi to the first page of hits: it otherwise follows the API's
    continuation, and "Rose" brought back over a hundred and fifty items."""
    phrases = {f'inlabel:"{l.replace(chr(34), " ").strip()}"': l for l in labels}
    pattern = "|".join(sorted({re.escape(n) for l in labels for n in needles(l) if n}))
    q = ("SELECT ?q ?item ?name WHERE { VALUES ?q { " + " ".join(lit(p) for p in phrases) + " } "
         "SERVICE wikibase:mwapi { bd:serviceParam wikibase:endpoint \"www.wikidata.org\" ; "
         "wikibase:api \"Search\" ; mwapi:srsearch ?q ; mwapi:srlimit \"20\" ; mwapi:srnamespace \"0\" ; "
         "wikibase:limit \"once\" . "
         "?item wikibase:apiOutputItem mwapi:title . } "
         "?item rdfs:label|skos:altLabel ?name . "
         "FILTER(REGEX(LCASE(STR(?name)), " + lit(pattern) + ")) }")
    out = collections.defaultdict(lambda: collections.defaultdict(list))
    for b in sparql(q):
        out[phrases[b["q"]["value"]]][b["item"]["value"].rsplit("/", 1)[-1]].append(b["name"]["value"])
    return out


def classes(qids):
    """{qid: (set of class kinds, is human)}"""
    out = {q: (set(), False) for q in qids}
    for i in range(0, len(qids), 100):
        values = " ".join(f"wd:{q}" for q in qids[i:i + 100])
        kinds = " ".join(f"(wd:{c} \"{k}\")" for k, cs in CLASSES.items() for c in cs)
        q = (f"SELECT DISTINCT ?item ?kind WHERE {{ VALUES ?item {{ {values} }} "
             f"VALUES (?cls ?kind) {{ {kinds} (wd:Q5 \"human\") }} ?item wdt:P31/wdt:P279* ?cls . }}")
        for b in sparql(q):
            qid = b["item"]["value"].rsplit("/", 1)[-1]
            if b["kind"]["value"] == "human":
                out[qid] = (out[qid][0], True)
            else:
                out[qid][0].add(b["kind"]["value"])
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--refresh", action="store_true")
    ap.add_argument("--limit", type=int, default=0, help="search at most N new labels")
    ap.add_argument("--batch", type=int, default=20, help="labels per search query")
    args = ap.parse_args()

    done = [] if args.refresh else build.read(OUT)
    searched = {r["search"] for r in done}
    todo = sorted({r["search"] for r in build.read(f"{D}/authority.csv")
                   if r["basis"] in ("minted", "wikidata")} - searched)
    if args.limit:
        todo = todo[:args.limit]
    print(f"{len(todo)} labels to search ({len(searched)} already in {OUT})", file=sys.stderr)

    def save(rows):
        build.write(OUT, FIELDS, sorted(rows, key=lambda r: (r["search"], r["qid"])))

    rows = list(done)
    for i in range(0, len(todo), args.batch):
        batch = todo[i:i + args.batch]
        hits = search(batch)
        found = {}
        for label in batch:
            key = build.match_key(label)
            for q, names in hits.get(label, {}).items():
                m = next((x for x in sorted(names) if build.match_key(x) == key), None)
                if m:
                    found[(label, q)] = m
        cls = classes(sorted({q for _, q in found}))
        for label in batch:
            kept = [(q, m) for (l, q), m in sorted(found.items()) if l == label and cls[q][0]]
            for q, m in kept:
                kinds, human = cls[q]
                rows.append({"search": label, "qid": q, "label": m,
                             "classes": ";".join(k for k in CLASSES if k in kinds),
                             "human": "y" if human else ""})
            if not kept:
                rows.append({"search": label, "qid": "", "label": "", "classes": "", "human": ""})
        save(rows)
        if (i // args.batch) % 10 == 9:
            print(f"  {i + len(batch)}/{len(todo)}", file=sys.stderr)
        time.sleep(1)
    save(rows)
    print(f"{len(rows)} rows -> {OUT}", file=sys.stderr)


if __name__ == "__main__":
    main()
