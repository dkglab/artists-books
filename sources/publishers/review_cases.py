#!/usr/bin/env python3
"""Cases for the publisher review page (issue #197).

Writes the page's cases.json, in three sections:

  review    every row of review.csv that a decision can settle: Wikidata
            candidates to choose from (wikidata-several, -short, -one-word,
            -other), two clusters on one QID (wikidata-shared), a cluster
            matching several creator agents (several-creator-agents), and the
            single credits the rules left without an agent (too-generic,
            self-unresolved, no-name, and several-people's unmatched credits);
  wikidata  every cluster build.py reconciled to Wikidata on its own, on one
            search hit (authority.csv basis "wikidata"), to confirm or reject;
  merge     minted publishers that may be another cluster under another form
            of its name ("Paula Copper Gallery" / "Paula Cooper Gallery"),
            found by the near-duplicate test below.

Each case carries its options, and each option the decisions.csv rows it
stands for, so pull_verdicts.py writes exactly what the reviewer saw. Two
answers are typed rather than picked: another publisher's name for a credit
(a `move` to its cluster, plus a `label` when that cluster is new) and
another QID for a cluster; pull_verdicts.py turns those into rows.

A case leaves the page once it is settled, by build.py's own output: a review
row stops being reported, a confirmed QID makes the cluster's basis
"decision", and a pair is gone when merged or recorded `distinct`
(authority.csv's distinctFrom).

Pure local read, apart from one arq query of graph/publications.ttl for the
imprints. Run from the repo root, after build.py:

    python3 sources/publishers/review_cases.py --out cases.json
"""
import argparse
import collections
import csv
import datetime
import difflib
import importlib.util
import io
import json
import os
import re
import subprocess

D = "sources/publishers"
_spec = importlib.util.spec_from_file_location("publishers_build", os.path.join(D, "build.py"))
pb = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pb)

WD = "http://www.wikidata.org/entity/"
TRACKS = {"book": ("sources/artists-books.csv", "sources/marc/artists-books-marc", "item"),
          "reference": ("sources/reference-works.csv", "sources/marc/reference-works-marc", "reference")}
WORKS_SHOWN = 25          # a cluster's works listed on its case; the rest are counted
CANDIDATE_WORKS = 6       # works shown for each merge candidate
QUERY = """
PREFIX bf: <http://id.loc.gov/ontologies/bibframe/>
PREFIX bflc: <http://id.loc.gov/ontologies/bflc/>
SELECT ?pub ?place ?agent ?date WHERE {
  ?work bf:provisionActivity ?pub .
  OPTIONAL { ?pub bflc:simplePlace ?place }
  OPTIONAL { ?pub bflc:simpleAgent ?agent }
  OPTIONAL { ?pub bflc:simpleDate ?date }
}
"""
PUB = re.compile(r"/work/([^/]+)/(publication|distribution)(?:/(\d+))?$")


def read(path):
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def core_words(names):
    """The distinctive words of a cluster's names: its match-key words less
    the generic ones, three letters or more."""
    out = set()
    for n in names:
        out |= {w for w in pb.words(n) if w not in pb.GENERIC and len(w) >= 3}
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="cases.json")
    args = ap.parse_args()

    credits = read(f"{D}/publishers.csv")
    authority = read(f"{D}/authority.csv")
    review = read(f"{D}/review.csv")
    wd_rows = read(f"{D}/wikidata.csv")
    related = {(r["source"], r["canonicalKey"], r["tag"], r["position"])
               for r in read("sources/creators/occurrences.csv") if r["work"] == "related"}
    agents, by_work = {}, collections.defaultdict(dict)
    for a in read("sources/creators/agents.csv"):
        if (a["source"], a["canonicalKey"], a["tag"], a["position"]) in related:
            continue
        agents.setdefault(a["agentKey"], a)
        by_work[(a["source"], a["canonicalKey"])].setdefault(a["agentKey"], set()).add(a["roleTerm"] or "")

    # --- Works: title and date from the canonical lists, the imprint as the
    # publication graph has it.
    meta = {}
    for src, (path, marc_dir, page) in TRACKS.items():
        for r in read(path):
            meta[(src, r["canonicalKey"])] = r
    out = subprocess.run(["tools/jena/bin/arq", "--data", "graph/publications.ttl", "--results=CSV", QUERY],
                         capture_output=True, text=True, check=True).stdout
    imprint, pub_date = {}, {}
    for r in csv.DictReader(io.StringIO(out)):
        m = PUB.search(r["pub"])
        if m:
            k = (m.group(1), ("d" if m.group(2) == "distribution" else "") + (m.group(3) or "1"))
            imprint[k] = ": ".join(x for x in (r["place"], r["agent"]) if x)
            if r["date"] and m.group(2) == "publication":
                pub_date[m.group(1)] = r["date"]

    def work(c):
        src, key = c["source"], c["canonicalKey"]
        m = meta.get((src, key), {})
        _path, marc_dir, page = TRACKS[src]
        marc = f"{marc_dir}/{key}.xml"
        return {"src": src, "key": key, "title": m.get("title", key),
                "date": pub_date.get(key) or (m.get("date", "").split(" ", 1)[-1]),
                "imprint": imprint.get((key, c["group"]), ""), "credit": c["name"],
                "zotero": m.get("creators", ""),
                "marc": marc if os.path.exists(marc) else None,
                "page": os.path.exists(f"web/site/{page}/{key}/index.html")}

    def agent_entry(key):
        a = agents.get(key)
        if not a:
            return None
        return {"key": key, "label": a["label"], "uri": a["agentUri"], "wikidata": a["wikidata"],
                "creatorPage": os.path.exists(f"web/site/creator/{key}/index.html")}

    by_cluster = collections.defaultdict(list)
    for c in credits:
        if c["cluster"]:
            by_cluster[c["cluster"]].append(c)
    credit_of = {f"field:{c['source']}:{c['canonicalKey']}:{c['group']}:{c['position']}": c for c in credits}
    auth = {r["clusterKey"]: r for r in authority}
    wd_info = {}
    for r in wd_rows:
        if r["qid"]:
            wd_info.setdefault(r["qid"], {"qid": r["qid"], "label": r["label"],
                                          "classes": [x for x in r["classes"].split(";") if x], "human": r["human"] == "y"})

    def cluster_entry(ck, n_works=WORKS_SHOWN):
        a = auth[ck]
        cs = by_cluster.get(ck, [])
        seen, ws = set(), []
        for c in sorted(cs, key=lambda c: (c["source"], c["canonicalKey"])):
            if (c["source"], c["canonicalKey"]) not in seen:
                seen.add((c["source"], c["canonicalKey"]))
                ws.append(work(c))
        return {"key": ck, "label": a["label"], "basis": a["basis"], "agentKey": a["agentKey"],
                "agentUri": a["agentUri"], "wikidata": a["wikidata"], "credits": int(a["credits"]),
                "nWorks": int(a["works"]), "variants": a["variants"], "works": ws[:n_works],
                "publisherPage": bool(a["agentKey"]) and os.path.exists(f"web/site/publisher/{a['agentKey']}/index.html")}

    def row(action, a, b=""):
        return {"action": action, "a": a, "b": b}

    cases = []

    def credit_case(kind, fk, candidate_keys, question):
        c = credit_of.get(fk)
        if not c:
            return
        options = []
        for k in candidate_keys:
            e = agent_entry(k)
            if e:
                roles = sorted(r for r in by_work.get((c["source"], c["canonicalKey"]), {}).get(k, set()) if r)
                options.append({"v": k, "label": e["label"], "agent": e,
                                "detail": ", ".join(roles) or "credited on this work",
                                "rows": [row("agent", fk, k)]})
        options.append({"v": "none", "label": "No publisher agent", "detail": "Leave the credit unlinked",
                        "rows": [row("agent", fk, "")]})
        cases.append({"id": "credit-" + fk[6:].replace(":", "-"), "section": "review", "kind": kind,
                      "name": c["name"], "subject": fk, "question": question, "works": [work(c)],
                      "options": options, "typed": "name"})

    def wikidata_case(kind, ck, qids, question, section="review", cid=None):
        if ck not in auth:
            return
        options = [{"v": q, "label": wd_info.get(q, {}).get("label") or q, "wikidata": wd_info.get(q, {"qid": q}),
                    "rows": [row("wikidata", f"name:{ck}", q)]} for q in qids]
        options.append({"v": "none", "label": "Not on Wikidata", "detail": "Mint a local publisher instead",
                        "rows": [row("wikidata", f"name:{ck}", "")]})
        cases.append({"id": cid or f"{kind}-{ck}", "section": section, "kind": kind, "name": auth[ck]["label"],
                      "subject": f"name:{ck}", "question": question, "cluster": cluster_entry(ck),
                      "options": options, "typed": "qid"})

    # --- 1. review.csv.
    skipped = collections.Counter()
    for r in review:
        kind, key, detail = r["kind"], r["key"], r["detail"]
        if kind in ("too-generic", "self-unresolved", "no-name"):
            c = credit_of.get(key)
            cands = sorted(by_work.get((c["source"], c["canonicalKey"]), {})) if c else []
            q = {"too-generic": "This credit names only a kind of institution, so it isn't pooled with the same words on other works. Which body is it here?",
                 "self-unresolved": "This credit names the work's maker, but the work has no primary creator to give it. Who published it?",
                 "no-name": "This credit has nothing to name a publisher by. Is it a publisher at all?"}[kind]
            credit_case(kind, key, cands, q)
        elif kind == "several-people":
            ck = key[5:]
            people = [t.split(" (", 1)[0] for t in detail.split("; ")]
            for c in by_cluster.get(ck, []):
                fk = f"field:{c['source']}:{c['canonicalKey']}:{c['group']}:{c['position']}"
                credit_case(kind, fk, people,
                            "This name form is used by different people on different works, and this credit matched none of them on its own work. Which one is it?")
        elif kind == "several-creator-agents":
            ck = key[5:]
            if ck not in auth:
                skipped[kind] += 1
                continue
            cands = [t.split(" (", 1)[0] for t in detail.split("; ")]
            options = []
            for k in cands:
                e = agent_entry(k)
                if e:
                    options.append({"v": k, "label": e["label"], "agent": e,
                                    "detail": "the rules' choice" if auth[ck]["agentKey"] == k else "",
                                    "rows": [row("agent", key, k)]})
            options.append({"v": "none", "label": "None of them", "detail": "Leave the cluster without an agent",
                            "rows": [row("agent", key, "")]})
            cases.append({"id": f"creators-{ck}", "section": "review", "kind": kind, "name": auth[ck]["label"],
                          "subject": key, "cluster": cluster_entry(ck), "options": options, "typed": None,
                          "splitQuestion": True,
                          "question": "This publisher's name matches several creator records. Which one is it? If they are all one body split in the creator authority, say so as well: that needs a creator merge."})
        elif kind.startswith("wikidata-") and kind != "wikidata-shared":
            qids = re.findall(r"\b(Q[1-9]\d*)\b", detail)
            q = {"wikidata-several": "Several Wikidata items carry this name. Which one, if any, is this publisher?",
                 "wikidata-short": "One Wikidata item has this name, but the name is too short to take on trust. Is it this publisher?",
                 "wikidata-one-word": "One Wikidata item, a university or institution, has this one-word name. It may as well be a surname or a place. Is it this publisher?",
                 "wikidata-other": "The only Wikidata items with this name are people. Is one of them this publisher?"}.get(kind, "Which Wikidata item is this publisher?")
            wikidata_case(kind, key[5:], list(dict.fromkeys(qids)), q)
        elif kind == "wikidata-shared":
            cks = [t.split(" (", 1)[0][5:] for t in detail.split("; ")]
            cks = [k for k in cks if k in auth]
            if len(cks) < 2:
                skipped[kind] += 1
                continue
            merge_rows = [row("merge", f"name:{cks[0]}", f"name:{k}") for k in cks[1:]]
            options = [{"v": "same", "label": "All one publisher", "detail": "Merge the clusters", "rows": merge_rows}]
            for k in cks:
                options.append({"v": k, "label": f"Only {auth[k]['label']}", "detail": f"is {key}; the others are minted",
                                "rows": [row("wikidata", f"name:{o}", "") for o in cks if o != k]})
            options.append({"v": "none", "label": "None of them", "detail": f"none is {key}",
                            "rows": [row("wikidata", f"name:{o}", "") for o in cks]})
            cases.append({"id": f"wd-shared-{key}", "section": "review", "kind": kind,
                          "name": " / ".join(auth[k]["label"] for k in cks), "subject": key,
                          "wikidata": wd_info.get(key, {"qid": key}), "clusters": [cluster_entry(k, 10) for k in cks],
                          "options": options, "typed": None,
                          "question": f"These clusters were all reconciled to {key}. Are they one publisher? If not, which one is the item?"})
        else:
            skipped[kind] += 1

    # --- 2. Wikidata matches taken on a single hit.
    for a in sorted((a for a in authority if a["basis"] == "wikidata"), key=lambda a: (-int(a["credits"]), a["clusterKey"])):
        wikidata_case("wikidata-check", a["clusterKey"], [a["wikidata"]],
                      "The build linked this publisher to Wikidata on a single search hit. Is it the right item?",
                      section="wikidata", cid=f"wd-check-{a['clusterKey']}")

    # --- 3. Minted publishers that may be another cluster.
    names = {r["clusterKey"]: [r["search"]] + [v.rsplit(" (", 1)[0] for v in r["variants"].split("; ")] for r in authority}
    words = {k: core_words(v) for k, v in names.items()}
    df = collections.Counter(w for ws in words.values() for w in ws)
    index = collections.defaultdict(set)
    for k, ws in words.items():
        for w in ws:
            if df[w] <= 40:
                index[w].add(k)
    distinct = {r["clusterKey"]: set(r["distinctFrom"].split()) for r in authority}
    pairs = collections.defaultdict(dict)
    for r in authority:
        if r["basis"] != "minted":
            continue
        a = r["clusterKey"]
        for b in set().union(*(index[w] for w in words[a] if w in index)) - {a}:
            rb = auth[b]
            if rb["agentUri"] == r["agentUri"] or b in distinct.get(a, ()):
                continue
            ta, tb = words[a], words[b]
            if not ta or not tb:
                continue
            ratio = difflib.SequenceMatcher(None, a, b).ratio()
            small = min(ta, tb, key=len)
            subset = (ta <= tb or tb <= ta) and any(df[w] <= 4 and len(w) >= 4 for w in small)
            typo = ratio >= 0.9 and min(len(a), len(b)) >= 6
            overlap = len(ta & tb) >= 2 and len(ta & tb) / len(ta | tb) >= 0.6
            if not (typo or subset or overlap):
                continue
            # The case is the smaller minted cluster's; the other is its candidate.
            if rb["basis"] == "minted" and (int(rb["credits"]), b) < (int(r["credits"]), a):
                pairs[b][a] = ratio
            else:
                pairs[a][b] = ratio
    for a in sorted(pairs, key=lambda k: (-max(int(auth[b]["credits"]) for b in pairs[k]) - int(auth[k]["credits"]), k)):
        cands = sorted(pairs[a], key=lambda b: (-pairs[a][b], b))
        cases.append({"id": f"merge-{a}", "section": "merge", "kind": "merge", "name": auth[a]["label"],
                      "subject": f"name:{a}", "cluster": cluster_entry(a, 10),
                      "candidates": [cluster_entry(b, CANDIDATE_WORKS) for b in cands],
                      "question": "This minted publisher's name is close to the names of the clusters below. Is it the same press as any of them?"})

    sections = collections.Counter(c["section"] for c in cases)
    doc = {"generated": datetime.date.today().isoformat(), "cases": cases}
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, ensure_ascii=False, separators=(",", ":"))
    print(f"{len(cases)} cases -> {args.out} ("
          + ", ".join(f"{s} {n}" for s, n in sections.items())
          + (f"; not on the page: " + ", ".join(f"{k} {n}" for k, n in skipped.items()) if skipped else "")
          + ")")


if __name__ == "__main__":
    main()
