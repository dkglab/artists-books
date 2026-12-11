#!/usr/bin/env python3
"""Cases for the creator name review page: every personal name the clustering
leaves split over more than one agent (issue #170).

Each case is one name key with the agents carrying it, each agent's works and
the MARC fields that credit it there, and the books whose Zotero creator
matches the name but that build.py could not place (review.csv's
ambiguous-zotero rows). The review page reads this as cases.json; a reviewer's
verdict is meant to become rows in decisions.csv (merge, distinct, place).

It also writes review.csv's Wikidata cases (#187): `wikidata-shared` (one QID
found for several agents) and `wikidata-conflict` (one agent whose ids find
several QIDs), each agent with the ids that found each QID (authority.csv's
wikidataFound).
Their verdicts become merge/distinct/wikidata rows.

And review.csv's `possible-variant` rows (#243): a local agent whose name may
be another form of an anchored agent's. Each pair is one case, id
`variant-<agentKey>` (`variant-<agentKey>--<anchoredKey>` when the local agent
has several candidates), the anchored record first and the local one last;
"same person" becomes a merge, "different" a distinct, and either drops the
pair from review.csv. A local agent already in a name case waits for it.

A name drops off once it is settled: every pair of its agents is recorded as
`distinct` (authority.csv's distinctFrom) and no Zotero credit of it is still
unplaced. Merges make a name drop off by themselves, by leaving one agent.

Pure local read: agents.csv, authority.csv, occurrences.csv, lc-viaf.csv,
zotero-creators.csv, review.csv, the two canonical CSVs, both MARC record
directories (for 245 $c) and, when the site has been built, web/site (to say
which works have a page).

    python3 sources/creators/review_cases.py --out cases.json
"""
import argparse
import collections
import csv
import datetime
import json
import os
import re
import sys
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from build import fold, name_key, split_dates, strip_roles  # the same keys build.py clusters on

HERE = os.path.dirname(os.path.abspath(__file__))
SOURCES = os.path.dirname(HERE)
ROOT = os.path.dirname(SOURCES)
MARC_NS = "{http://www.loc.gov/MARC21/slim}"
TRACKS = {"book": ("artists-books.csv", "marc/artists-books-marc", "item"),
          "reference": ("reference-works.csv", "marc/reference-works-marc", "reference")}


def read(path):
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def shown_date(date):
    """The CSV date as recorded: Zotero stores it as "<sortable> <as entered>"
    ("0000-00-00 c1979"), and the as-entered half is what a reviewer wants."""
    parts = (date or "").split(" ", 1)
    return parts[1].strip() if len(parts) == 2 else (date or "").strip()


def statement_of_responsibility(path):
    """245 $c of a MARC record, '' if none."""
    try:
        rec = ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        return ""
    for df in rec.iter(f"{MARC_NS}datafield"):
        if df.get("tag") == "245":
            for sf in df.findall(f"{MARC_NS}subfield"):
                if sf.get("code") == "c":
                    return (sf.text or "").strip().rstrip(" .")
    return ""


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    works = {}
    for src, (csv_name, _marc, _path) in TRACKS.items():
        for r in read(os.path.join(SOURCES, csv_name)):
            works[(src, r["canonicalKey"])] = r
    lc = {r["lcId"]: r for r in read(os.path.join(HERE, "lc-viaf.csv"))}
    authority = {r["agentKey"]: r for r in read(os.path.join(HERE, "authority.csv"))}
    occ_rows = read(os.path.join(HERE, "occurrences.csv"))
    occ = {(o["source"], o["canonicalKey"], o["tag"], o["position"]): o for o in occ_rows}
    zotero = collections.defaultdict(list)
    for z in read(os.path.join(HERE, "zotero-creators.csv")):
        zotero[z["canonicalKey"]].append(z)
    agents_rows = read(os.path.join(HERE, "agents.csv"))

    # Name key -> agents carrying it, from the MARC fields (a Zotero row's name
    # is already folded and carries no heading).
    by_name = collections.defaultdict(set)
    display = {}
    for a in agents_rows:
        if a["tag"] == "zotero" or not a["tag"].endswith("00"):
            continue
        o = occ.get((a["source"], a["canonicalKey"], a["tag"], a["position"]))
        if not o:
            continue
        name_part, _dates = split_dates(strip_roles(o["heading"]))
        nk = fold(name_part)
        by_name[nk].add(a["agentKey"])
        display.setdefault(nk, name_part.rstrip(" ,."))

    unplaced = collections.defaultdict(list)  # name key -> [book key]
    for r in read(os.path.join(HERE, "review.csv")):
        if r["issue"] == "ambiguous-zotero":
            unplaced[r["key"].split(":", 1)[1]].append(r["detail"].split(":", 1)[0])

    def work(src, key):
        r = works.get((src, key), {})
        csv_name, marc_dir, path = TRACKS[src]
        marc = os.path.join(marc_dir, f"{key}.xml")
        has_marc = os.path.exists(os.path.join(SOURCES, marc))
        return {
            "src": src, "key": key, "title": r.get("title", ""),
            "date": shown_date(r.get("date", "")), "publisher": r.get("publisher", ""),
            "place": r.get("place", ""), "zoteroCreators": r.get("creators", ""),
            "marc": f"sources/{marc}" if has_marc else None,
            "soc": statement_of_responsibility(os.path.join(SOURCES, marc)) if has_marc else "",
            "page": os.path.exists(os.path.join(ROOT, "web/site", path, key, "index.html")),
        }

    def zotero_name(key, nk):
        for z in zotero.get(key, []):
            if fold(z["lastName"] + z["firstName"]) == nk or \
                    fold(z["lastName"] + split_dates(z["firstName"])[0]) == nk:
                return z
        return None

    distinct = {k: set(a.get("distinctFrom", "").split()) for k, a in authority.items()}

    def settled(nk, keys):
        return not unplaced.get(nk) and all(
            b in distinct.get(a, set()) for a in keys for b in keys if a != b)

    # How many occurrences each field: key names; a decision may only use a
    # key that names exactly one (build.py refuses the rest). Counted over the
    # raw rows, as build.py does: two fields of one name in one record are two
    # occurrences, though `occ` above keeps one of them.
    field_count = collections.Counter(
        (o["source"], o["canonicalKey"], o["tag"], name_key(o["tag"], o["heading"]))
        for o in occ_rows)

    def decision_key(au, fields):
        """A decisions.csv key that names this agent and no other: its LC, VIAF
        or ISNI id, else the field: key of one of its MARC fields."""
        for prefix, f in (("lc", "lcId"), ("viaf", "viaf"), ("isni", "isni")):
            if au.get(f):
                return f"{prefix}:{au[f]}"
        for src, key, tag, heading in fields:
            fk = (src, key, tag, name_key(tag, heading))
            if field_count[fk] == 1:
                return "field:" + ":".join(fk)
        return ""

    def year_of(heading):
        m = re.search(r"\d{4}", split_dates(strip_roles(heading))[1])
        return m.group(0) if m else ""

    # Each Wikidata QID that one of an agent's ids finds, with those ids, as
    # build.py found them (authority.csv's wikidataFound: rejected ids left
    # out, a deprecated LC id read as its replacement's VIAF and ISNI).
    def evidence(ak):
        found = authority.get(ak, {}).get("wikidataFound") or ""
        return [{"qid": q, "via": via} for q, *via in
                (part.split() for part in found.split("; ") if part)]

    def agent_entry(ak, nk):
        """One agent as the page shows it: ids, headings, works and the MARC
        fields that credit it there. nk is the case's name key, for the Zotero
        name shown on a Zotero credit; None shows none."""
        au = authority.get(ak, {})
        lc_id = au.get("lcId", "")
        rec = lc.get(lc_id, {})
        rows = [a for a in agents_rows if a["agentKey"] == ak]
        ws = {}
        for a in rows:
            w = ws.setdefault((a["source"], a["canonicalKey"]),
                              dict(work(a["source"], a["canonicalKey"]),
                                   zotero=False, fields=[]))
            if a["tag"] == "zotero":
                w["zotero"] = True
                z = zotero_name(a["canonicalKey"], nk) if nk else None
                if z:
                    w["zoteroName"] = f"{split_dates(z['firstName'])[0]} {z['lastName']}".strip()
                continue
            o = occ.get((a["source"], a["canonicalKey"], a["tag"], a["position"]), {})
            w["fields"].append({"tag": a["tag"], "heading": o.get("heading", a["name"]),
                                "role": o.get("role", ""), "lcId": o.get("lcId", ""),
                                "viaf": o.get("viaf", "")})
        fields = [(a["source"], a["canonicalKey"], a["tag"],
                   occ.get((a["source"], a["canonicalKey"], a["tag"], a["position"]), {}).get("heading", a["name"]))
                  for a in rows if a["tag"] != "zotero"]
        headings = [h for h in au.get("headings", "").split(" | ") if h]
        # A heading whose dates LC's record doesn't carry: the catalogue
        # linked a dated heading to an undated (or differently dated) LC
        # record, so the id may not be the person the heading names.
        notes = []
        if rec.get("label"):
            lc_year = year_of(rec["label"])
            for h in headings:
                if year_of(h) and year_of(h) != lc_year:
                    notes.append(f"Catalogued as \u201c{h}\u201d, but LC's heading for "
                                 f"{lc_id} is \u201c{rec['label']}\u201d.")
        return {
            "key": ak, "decisionKey": decision_key(au, fields), "notes": notes, "label": au.get("label", rows[0]["label"] if rows else ak),
            "uri": au.get("agentUri", rows[0]["agentUri"] if rows else ""),
            "lcId": lc_id, "viaf": au.get("viaf", ""), "isni": au.get("isni", ""),
            "lcLabel": rec.get("label", ""), "lcStatus": rec.get("status", ""),
            "lcReplacedBy": rec.get("replacedBy", ""),
            "headings": headings,
            "works": sorted(ws.values(), key=lambda w: (w["date"] or "9999", w["key"])),
            "wikidata": evidence(ak),
        }

    cases, n_settled = [], 0
    for nk, keys in sorted(by_name.items()):
        if len(keys) < 2:
            continue
        if settled(nk, keys):
            n_settled += 1
            continue
        agents = [agent_entry(ak, nk) for ak in keys]
        # Record 1 is the anchor: the agent credited on the most works.
        agents.sort(key=lambda a: (-len(a["works"]), a["key"]))
        unresolved = []
        for key in unplaced.get(nk, []):
            w = dict(work("book", key), zotero=False, fields=[],
                     placeKey=f"field:book:{key}:zotero:{nk}")
            z = zotero_name(key, nk)
            w["zoteroType"] = z["creatorType"] if z else ""
            w["zoteroName"] = (f"{split_dates(z['firstName'])[0]} {z['lastName']}".strip()
                               if z else "")
            unresolved.append(w)
        cases.append({"id": nk, "kind": "name", "name": display[nk], "agents": agents,
                      "unresolved": unresolved})
    n_names = len(cases)
    in_name_case = {a["key"] for c in cases for a in c["agents"]}

    # Possible name variants (#243): review.csv's possible-variant rows, each a
    # local personal agent whose name may be another form of an anchored
    # agent's ("Ruscha, Ed" / "Ruscha, Edward"). The name keys differ, so no
    # name case above holds them. Each pair is its own case, the anchored
    # record first and the local one last, so a verdict only ever judges the
    # local record against one authority, never two authorities against each
    # other. The id is the local agent's key, which has hyphens where a name
    # key has none; a local agent with several candidates gets one case per
    # candidate, `variant-<local>--<anchored>` (no agent key holds "--"). A
    # case drops off once a merge or distinct settles the pair, since build.py
    # then writes no row.
    def agents_of_key(key):
        """The agent keys a review.csv decision key names."""
        kind, _, rest = key.partition(":")
        if kind in ("lc", "viaf", "isni"):
            col = {"lc": "lcId", "viaf": "viaf", "isni": "isni"}[kind]
            return {k for k, au in authority.items() if au.get(col) == rest}
        found = set()
        for a in agents_rows:
            if a["tag"] == "zotero":
                continue
            o = occ.get((a["source"], a["canonicalKey"], a["tag"], a["position"]))
            if not o:
                continue
            nk = name_key(o["tag"], o["heading"])
            if (kind == "name" and nk == rest) or (
                    kind == "field" and key == f"field:{o['source']}:{o['canonicalKey']}:{o['tag']}:{nk}"):
                found.add(a["agentKey"])
        return found

    def local_of_label(label):
        """The local agents (no LC, VIAF or ISNI) labelled `label`: build.py
        writes an empty key for a local agent no name: or field: key names
        alone, so its row names it only by label."""
        return {k for k, au in authority.items() if au.get("label") == label
                and not (au.get("lcId") or au.get("viaf") or au.get("isni"))}

    n_variant_skipped, n_variant_deferred = 0, 0
    def one_agent(key, found, what):
        nonlocal n_variant_skipped
        if len(found) != 1:
            print(f"warning: possible-variant {what} {key or '(no key)'}: "
                  f"{len(found)} agents, not 1; skipped", file=sys.stderr)
            n_variant_skipped += 1
            return None
        return next(iter(found))

    variants = {}  # local agent key -> [anchored agent key]
    for r in read(os.path.join(HERE, "review.csv")):
        if r["issue"] != "possible-variant":
            continue
        m = re.match(r"(.*) \(\d+ works?\) may be ((?:lc|viaf|isni):\S+) ", r["detail"])
        if not m:
            print(f"warning: possible-variant {r['key']}: no anchored key in "
                  f"{r['detail']!r}; skipped", file=sys.stderr)
            n_variant_skipped += 1
            continue
        local = one_agent(r["key"], agents_of_key(r["key"]) if r["key"]
                          else local_of_label(m.group(1)), "local")
        anchor = local and one_agent(m.group(2), agents_of_key(m.group(2)), "anchored")
        if not (local and anchor):
            continue
        if local in in_name_case:
            # Its name is split over several agents, so it is already on the
            # page as a name case. Asking about it twice could get "same" in
            # one case and "different" in the other; the pair comes back once
            # that case is settled.
            print(f"note: possible-variant {local} is in a name case; its pair with "
                  f"{m.group(2)} waits until that is settled", file=sys.stderr)
            n_variant_deferred += 1
            continue
        if anchor not in variants.setdefault(local, []):
            variants[local].append(anchor)
    for local, anchors in sorted(variants.items()):
        for anchor in sorted(anchors):
            agents = [agent_entry(anchor, None), agent_entry(local, None)]
            cid = f"variant-{local}" if len(anchors) == 1 else f"variant-{local}--{anchor}"
            cases.append({"id": cid, "kind": "variant",
                          "name": agents[-1]["label"], "agents": agents, "unresolved": []})
    n_variants = len(cases) - n_names

    # The Wikidata cases (#187): review.csv's wikidata-shared rows (one QID
    # found for several agents) and wikidata-conflict rows (one agent whose
    # ids find several QIDs). build.py names each agent by its agentKey. A
    # case drops off once decisions settle it, since build.py then writes no
    # row for it.
    def shared_agents(detail):
        """The agent keys of a wikidata-shared detail, "<key> <label> | ...".
        A part starts an agent only if it is "<key> <that agent's label>", so
        a label holding " | " stays whole; None if the detail doesn't parse."""
        keys, rest = [], detail
        while rest:
            for i in [j for j in range(len(rest)) if rest.startswith(" | ", j)] + [len(rest)]:
                k, _, label = rest[:i].partition(" ")
                if k in authority and authority[k]["label"] == label:
                    keys.append(k)
                    rest = rest[i + 3:]
                    break
            else:
                return None
        return keys

    for r in read(os.path.join(HERE, "review.csv")):
        if r["issue"] == "wikidata-shared":
            keys = shared_agents(r["detail"])
            if not keys:
                print(f"warning: {r['key']}: agents of {r['detail']!r} not found", file=sys.stderr)
                continue
            agents = [agent_entry(k, None) for k in keys]
            agents.sort(key=lambda a: (-len(a["works"]), a["key"]))
            cases.append({"id": f"wd-shared-{r['key']}", "kind": "wikidata-shared", "qid": r["key"],
                          "name": agents[0]["label"], "agents": agents, "unresolved": []})
        elif r["issue"] == "wikidata-conflict":
            if r["key"] not in authority:
                print(f"warning: {r['key']}: agent not found", file=sys.stderr)
                continue
            a = agent_entry(r["key"], None)
            # The QIDs build.py reported, "Q1 (lc+viaf); Q2 (isni)".
            cases.append({"id": f"wd-conflict-{a['key']}", "kind": "wikidata-conflict",
                          "qids": re.findall(r"(Q[1-9]\d*) \(", r["detail"]),
                          "name": a["label"], "agents": [a], "unresolved": []})

    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump({"generated": datetime.date.today().isoformat(), "cases": cases},
                  fh, ensure_ascii=False, indent=1)
    print(f"{len(cases)} cases -> {args.out} ({n_names} names, {n_settled} settled names "
          f"left out; {n_variants} possible variants, {n_variant_deferred} waiting on "
          f"a name case, {n_variant_skipped} skipped; "
          f"{len(cases) - n_names - n_variants} Wikidata)")


if __name__ == "__main__":
    main()
