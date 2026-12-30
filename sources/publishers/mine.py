#!/usr/bin/env python3
"""Mine every publisher and distributor credit from graph/publications.ttl (issue #197, step 1).

The publisher names are read back from the publication graph rather than from
the MARC, so they are exactly the strings rules/publications.ttl gives, after
all of its cleanup (#194) and its MARC-or-Zotero choice (#193's year guard
included). No cleanup is copied between SPARQL and Python. Each
bflc:simpleAgent literal is split on ";" into its publishers: a MARC group with
several $b is "; "-joined by rule:publisher-name-marc, and a few Zotero values list
co-publishers the same way ("Brooklyn Museum of Art ; Pratt Institute").

Writes sources/publishers/occurrences.csv, one row per publisher credit:

  source        book | reference: book when the work is in the artists'-book
                list (a work in both lists is published from the item track,
                as rules/publications.ttl does), else reference
  canonicalKey  the work's key
  group         the publication group (#196): 1 for .../publication, n for
                .../publication/n. A distributor's (#199) is d1 for
                .../distribution, dn for .../distribution/n
  position      the name's place in its simpleAgent literal, from 1
  name          the name, as the graph has it less the space around a ";"

Needs graph/publications.ttl built and tools/jena/bin/arq. Run from the repo
root:
    python3 sources/publishers/mine.py [--check]

--check writes nothing: it compares the graph's credits with the
(source, canonicalKey, group, position, name) rows of
sources/publishers/publishers.csv, and the creator agents the table names
(every agent neither a Wikidata entity nor a minted ab:publisher/) with
sources/creators/agents.csv, and exits 1 if either differs, so that the build
never joins a stale table (see the top-level Makefile).
"""
import argparse
import collections
import csv
import io
import os
import re
import subprocess
import sys

D = "sources/publishers"
OUT = f"{D}/occurrences.csv"
GRAPH = "graph/publications.ttl"
ARQ = "tools/jena/bin/arq"
QUERY = """
PREFIX bf: <http://id.loc.gov/ontologies/bibframe/>
PREFIX bflc: <http://id.loc.gov/ontologies/bflc/>
SELECT ?pub ?agent WHERE { ?work bf:provisionActivity ?pub . ?pub bflc:simpleAgent ?agent }
"""
PUB = re.compile(r"/work/([^/]+)/(publication|distribution)(?:/(\d+))?$")
WD = "http://www.wikidata.org/entity/"
MINTED = "https://dkglab.github.io/ns/artists-books/publisher/"
FIELDS = ["source", "canonicalKey", "group", "position", "name"]


def mine():
    with open("sources/artists-books.csv", newline="", encoding="utf-8") as fh:
        books = {r["canonicalKey"] for r in csv.DictReader(fh)}
    out = subprocess.run([ARQ, "--data", GRAPH, "--results=CSV", QUERY],
                         capture_output=True, text=True, check=True).stdout
    rows = []
    for r in csv.DictReader(io.StringIO(out)):
        m = PUB.search(r["pub"])
        if not m:
            sys.exit(f"unexpected publication URI {r['pub']}")
        key = m.group(1)
        group = ("d" if m.group(2) == "distribution" else "") + (m.group(3) or "1")
        names = [n.strip() for n in r["agent"].split(";")]
        for i, name in enumerate((n for n in names if n), 1):
            rows.append({"source": "book" if key in books else "reference",
                         "canonicalKey": key, "group": group,
                         "position": str(i), "name": name})
    rows.sort(key=lambda r: (r["source"], r["canonicalKey"], r["group"].startswith("d"),
                             int(r["group"].lstrip("d")), int(r["position"])))
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()
    rows = mine()
    if args.check:
        def keys(rs):
            return {tuple(r[f] for f in FIELDS) for r in rs}
        with open(f"{D}/publishers.csv", newline="", encoding="utf-8") as fh:
            published = list(csv.DictReader(fh))
        table = keys(published)
        now = keys(rows)
        # A creator agent is emitted with the URI, key, label and QID it has
        # in agents.csv, so that its triples merge with graph/agents.ttl's.
        # Every agent of the table that is neither a Wikidata entity nor a
        # minted ab:publisher/ is a creator agent, so it must still be in
        # agents.csv exactly: one re-identified there (it gained a VIAF) or
        # dropped would otherwise split into a second node, and a relabelled
        # one get two labels. A Wikidata agent whose QID a creator agent now
        # carries should have become that creator agent.
        with open("sources/creators/agents.csv", newline="", encoding="utf-8") as fh:
            agent_rows = list(csv.DictReader(fh))
        creators = {(r["agentUri"], r["agentKey"], r["label"], r["wikidata"]) for r in agent_rows}
        # (build.py makes that swap only when one creator agent has the QID.)
        qid_agents = collections.defaultdict(set)
        for r in agent_rows:
            if r["wikidata"]:
                qid_agents[r["wikidata"]].add(r["agentKey"])
        creator_qids = {q for q, ks in qid_agents.items() if len(ks) == 1}
        drift = sorted({(r["agentUri"], r["agentKey"], r["label"], r["wikidata"]) for r in published
                        if r["agentUri"] and not r["agentUri"].startswith((WD, MINTED))} - creators)
        drift += sorted({(r["agentUri"], r["agentKey"], r["label"], r["wikidata"]) for r in published
                         if r["agentUri"].startswith(WD) and r["wikidata"] in creator_qids})
        for d in drift[:10]:
            print(f"  creator agent changed in agents.csv: {d}", file=sys.stderr)
        if drift:
            sys.exit(f"{D}/publishers.csv names {len(drift)} creator agents as agents.csv no "
                     f"longer does: rerun make -C sources publishers-rebuild")
        if table != now:
            for k in sorted(now - table)[:10]:
                print(f"  not in publishers.csv: {k}", file=sys.stderr)
            for k in sorted(table - now)[:10]:
                print(f"  stale in publishers.csv: {k}", file=sys.stderr)
            sys.exit(f"{D}/publishers.csv no longer matches {GRAPH} "
                     f"({len(now - table)} new, {len(table - now)} stale credits): "
                     f"rerun make -C sources publishers-rebuild")
        return
    with open(OUT + ".tmp", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, FIELDS, lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
    os.replace(OUT + ".tmp", OUT)
    print(f"{len(rows)} publisher credits -> {OUT}", file=sys.stderr)


if __name__ == "__main__":
    main()
