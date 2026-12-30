#!/usr/bin/env python3
"""Resolve every publisher credit to one agent (issue #197, step 3).

Reads sources/publishers/occurrences.csv (mine.py), the creator authority
(sources/creators/agents.csv + occurrences.csv), the frozen Wikidata lookup
sources/publishers/wikidata.csv (wikidata.py) and the hand
sources/publishers/decisions.csv, and writes

  publishers.csv  the join table rules/publishers.ttl reads: one row per
                  credit (source, canonicalKey, group, position, name) with the
                  agent it resolves to (agentKey, agentUri, label, wikidata)
                  and how (basis). A credit with no agent has the agent
                  columns empty. perName is y on every row of a publication
                  group whose names each resolved to one agent of their own.
                  cluster is the cluster key a credit was pooled in, if any
                  (for review; the query doesn't read it).
  authority.csv   one row per publisher agent, for reading and review
  review.csv      what the rules declined to decide

Pure local read; no network. Run from the repo root:
    python3 sources/publishers/build.py

See sources/publishers/README.md for the rules.
"""
import collections
import csv
import importlib.util
import os
import re
import sys
import unicodedata

# The creator authority's own helpers, so a name is folded, slugged and split
# from its dates exactly as there. Loaded by path: both scripts are build.py.
_spec = importlib.util.spec_from_file_location(
    "creators_build", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "creators", "build.py"))
creators = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(creators)
fold, slug, split_dates = creators.fold, creators.slug, creators.split_dates

D = "sources/publishers"
AB = "https://dkglab.github.io/ns/artists-books/"
WD = "http://www.wikidata.org/entity/"

# A publisher credit that names the work's own maker rather than a press.
SELF = re.compile(
    r"^(the |l')?(author|artist|auteur|autor|autora|autore|artista|kunstler|kunstlerin|kunstlers)s?"
    r"(\s*(and|&|/)\s*(the )?(author|artist|publisher)s?)?$"
    r"|^(published|printed|issued)( privately)? by the (author|artist)s?$"
    r"|^(chez |bei |by |a cura dell'|edicion del |edition de l')?(the |l')?(author|artist|auteur|autor|artista)s?$"
    r"|^(privately (printed|published)|self[- ]?published|selbstverlag|im selbstverlag( des (verfassers|kunstlers))?|eigenverlag"
    r"|eigen (uitgave|beheer)|edicion de autor|edition d'auteur|autoedicion|auto-?edition)$")

# Words dropped from a publisher's match key: the ones that tell a press's
# imprint forms apart ("Coracle" / "Coracle Press", "Printed Matter, Inc.",
# "Ed. Hansjörg Mayer", "Ediciones Vigía") rather than the press itself.
GENERIC = {
    "press", "presse", "presses", "pr", "p",
    "edition", "editions", "ed", "eds", "edicion", "ediciones", "edicions",
    "edizione", "edizioni", "editore", "editrice", "editora", "editorial", "editeur", "editeurs",
    "verlag", "verl", "verlagsbuchhandlung", "uitgeverij", "uitgevers", "forlag", "forlaget",
    "publishing", "publishers", "publisher", "publications", "publication", "publ", "pubs", "pub",
    "books", "inc", "incorporated", "ltd", "limited", "llc", "gmbh", "co", "company", "corp",
    "and", "of", "the",
}
# A leading article, dropped too ("The Visual Studies Workshop", "La Silueta").
ARTICLE = re.compile(r"^(the|a|an|le|la|les|l|el|los|las|il|lo|der|die|das|de|het)\s+", re.I)
# Words of a credit that say what the press did, not what it is called.
LEAD = re.compile(r"^(printed|published|issued|produced|distributed|made)\s+(at|by|for)\s+(the\s+)?"
                  r"|^(from\s+)?(the\s+)?press\s+of\s+(the\s+)?|^(in\s+)?association\s+with\s+", re.I)
ROLE_TAIL = re.compile(r",?\s+(printer|publisher|printer\s*(&|and)\s*publisher|publisher\s*(&|and)\s*printer)s?$", re.I)


def plain(s):
    s = unicodedata.normalize("NFKD", s)
    return "".join(c for c in s if not unicodedata.combining(c)).casefold()


def words(name):
    """The name's words, accents and case folded, "&" as "and", the "?" of a
    cataloguer's guess dropped."""
    s = plain(name).replace("&", " and ").replace("?", " ")
    s = LEAD.sub("", s.strip())
    s = ROLE_TAIL.sub("", s)
    s = ARTICLE.sub("", s)
    return re.findall(r"[a-z0-9]+", s)


def match_key(name):
    """The key a publisher's variants share: its words less the generic ones,
    run together. A name that is nothing but generic words keeps them all."""
    w = words(name)
    core = [x for x in w if x not in GENERIC]
    return "".join(core or w)


def is_self(name):
    return bool(SELF.match(re.sub(r"[\s.?!]+$", "", plain(name).strip())))


def person_match(name, label):
    """Is publisher `name` ("S. McCarney", "Robin Price, publisher") the person
    labelled `label` ("McCarney, Scott", "Price, Robin, 1947-")? Every word of
    the name must be one of the label's, or an initial of one, and the surname
    must be there in full."""
    base, _ = split_dates(label)
    if "," not in base:
        return False
    surname, forename = base.split(",", 1)
    sw, fw = re.findall(r"[a-z0-9]+", plain(surname)), re.findall(r"[a-z0-9]+", plain(forename))
    nw = [x for x in re.findall(r"[a-z0-9]+", plain(ROLE_TAIL.sub("", name))) if x not in {"and"}]
    if not sw or not fw or not nw or not all(s in nw for s in sw):
        return False
    rest = [x for x in nw if x not in sw]
    if not rest:
        return False  # a bare surname is too weak, even on one work
    return all(any(f == x or (len(x) == 1 and f.startswith(x)) for f in fw) for x in rest)


def read(path):
    if not os.path.exists(path):
        return []
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def write(path, fields, rows):
    with open(path + ".tmp", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fields, lineterminator="\n", extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    os.replace(path + ".tmp", path)


class UnionFind:
    def __init__(self):
        self.p = {}

    def find(self, x):
        self.p.setdefault(x, x)
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]
            x = self.p[x]
        return x

    def union(self, a, b):
        a, b = self.find(a), self.find(b)
        if a != b:
            self.p[max(a, b)] = min(a, b)


# A key that is only a kind of institution ("The Museum", "Das Museum",
# "Galerie"): different works mean different museums, so its credits are not
# pooled into one agent. Resolved only on a work whose own creator it matches.
TOO_GENERIC = {"museum", "gallery", "galerie", "galeria", "galleria", "library", "university",
               "college", "school", "institute", "kunstverein", "kunsthalle", "foundation",
               "author", "artist", "artists", "self", "privately", "privatelyprinted",
               "unknown", "various",
               # A kind of museum or council every city or country has one of.
               "stadtischesmuseum", "stadtischegalerie", "stadtmuseum", "kunstmuseum",
               "kunsthaus", "artscouncil", "artmuseum", "museumart", "artgallery", "citygallery"}

# The kinds of Wikidata class (wdt:P31/wdt:P279*, see wikidata.py) that make
# a name match a publisher. wikidata.py keeps no other candidates.
PUBLISHER_CLASSES = {"publisher", "institution"}


def qualifier_free(label):
    return re.sub(r"\s*\([^)]*\)", "", label)


def person_key(label):
    """A personal agent's name without dates or qualifier, folded: "Price,
    Robin, 1962-" and "Price, Robin (Glenna Robin)" share one."""
    return fold(split_dates(qualifier_free(label))[0])


def main():
    occ = read(f"{D}/occurrences.csv")
    decisions = read(f"{D}/decisions.csv")
    wd_rows = read(f"{D}/wikidata.csv")
    review = []

    # --- The creator authority: every agent credited on each work (less a
    # name/title field's creator, who made only a related work, #32).
    related = {(r["source"], r["canonicalKey"], r["tag"], r["position"])
               for r in read("sources/creators/occurrences.csv") if r["work"] == "related"}
    agents = {}                                  # agentKey -> agent row
    by_work = collections.defaultdict(dict)      # (source, key) -> {agentKey: primary?}
    corporate = collections.defaultdict(set)     # match key -> {agentKey}
    creator_qid = collections.defaultdict(set)   # QID -> {agentKey}
    for a in read("sources/creators/agents.csv"):
        if (a["source"], a["canonicalKey"], a["tag"], a["position"]) in related:
            continue
        agents.setdefault(a["agentKey"], a)
        primary = a["tag"] in {"100", "110", "111"} or (a["tag"] == "zotero" and a["primary"] == "y")
        w = by_work[(a["source"], a["canonicalKey"])]
        w[a["agentKey"]] = w.get(a["agentKey"], False) or primary
        if a["tag"][1:] in {"10", "11"} or "," not in a["label"]:
            corporate[match_key(qualifier_free(a["label"]))].add(a["agentKey"])
        if a["wikidata"]:
            creator_qid[a["wikidata"]].add(a["agentKey"])
    agent_works = collections.Counter(k for w in by_work.values() for k in w)

    def creator_match(o):
        """The agents credited on the credit's own work whose name it is."""
        k = match_key(o["name"])
        return {ak for ak in by_work.get((o["source"], o["canonicalKey"]), {})
                if match_key(qualifier_free(agents[ak]["label"])) == k
                or person_match(o["name"], agents[ak]["label"])}

    def field_key(o):
        return f"field:{o['source']}:{o['canonicalKey']}:{o['group']}:{o['position']}"

    # --- Decisions, checked for keys that no longer exist.
    name_keys = {match_key(o["name"]) for o in occ}
    field_keys = {field_key(o): o for o in occ}
    moves, agent_dec, wd_dec, label_dec, merges, distincts = {}, {}, {}, {}, [], []
    name_agent_dec = {}   # agent decisions on a cluster, by match key
    # A move may name a cluster of its own ("Island Cinema Resources", met
    # only in "Island cinema Resources and Visual Studies Workshop"), which
    # other decisions can then name too.
    name_keys |= {t[5:] for d in decisions if d["action"] == "move" for t in d["b"].split()
                  if t.startswith("name:")}
    for d in decisions:
        act, a, b = d["action"], d["a"], d["b"]
        known = (a in field_keys) if a.startswith("field:") else (a[5:] in name_keys if a.startswith("name:") else False)
        if not known:
            review.append({"kind": "stale-decision", "key": a, "detail": f"{act},{a},{b}"})
            continue
        if act == "merge":
            if not (b.startswith("name:") and b[5:] in name_keys):
                review.append({"kind": "stale-decision", "key": b, "detail": f"{act},{a},{b}"})
                continue
            merges.append((a[5:], b[5:]))
        elif act == "distinct":
            # Two clusters judged different presses (the review page's
            # near-duplicate pairs): changes no agent, only stops the page
            # asking again (authority.csv's distinctFrom).
            if not (a.startswith("name:") and b.startswith("name:") and b[5:] in name_keys):
                review.append({"kind": "stale-decision", "key": b, "detail": f"{act},{a},{b}"})
                continue
            distincts.append((a[5:], b[5:]))
        elif act == "move" and a.startswith("field:"):
            targets = b.split()
            bad = [t for t in targets if not (t.startswith("name:") and t[5:] in name_keys)]
            if bad:
                review.append({"kind": "stale-decision", "key": " ".join(bad), "detail": f"{act},{a},{b}"})
                continue
            moves[a] = [t[5:] for t in targets]
        elif act == "agent":
            if b and b not in agents:
                review.append({"kind": "unknown-agent", "key": a, "detail": f"no creator agent {b}"})
                continue
            if a.startswith("name:"):
                name_agent_dec[a[5:]] = b
            else:
                agent_dec[a] = b
        elif act == "wikidata" and a.startswith("name:"):
            wd_dec[a[5:]] = b
        elif act == "label" and a.startswith("name:"):
            label_dec[a[5:]] = b
        else:
            review.append({"kind": "bad-decision", "key": a, "detail": f"{act},{a},{b}"})

    # --- Clusters: credits sharing a match key, joined by merge decisions. A
    # self-publishing credit ("The Author") and one whose key is only a kind
    # of institution are kept out of the pooling.
    uf = UnionFind()
    for a, b in merges:
        uf.union(a, b)
    # After a merge any of a cluster's keys names it, but a cluster is filed
    # under its root key, so a label, QID or agent decision is filed there
    # too. Two differing decisions on one cluster are a conflict, left for
    # review.
    for dec, act in ((label_dec, "label"), (wd_dec, "wikidata"), (name_agent_dec, "agent")):
        rooted = {}
        for k, v in dec.items():
            r = uf.find(k)
            if r in rooted and rooted[r] != v:
                review.append({"kind": "conflicting-decision", "key": f"name:{r}",
                               "detail": f"{act}: {rooted[r]!r} / {v!r}"})
                continue
            rooted[r] = v
        dec.clear()
        dec.update(rooted)
    distinct_from = collections.defaultdict(set)
    for a, b in distincts:
        ra, rb = uf.find(a), uf.find(b)
        if ra == rb:
            review.append({"kind": "conflicting-decision", "key": f"name:{ra}",
                           "detail": f"distinct name:{a} name:{b}, but they are merged"})
            continue
        distinct_from[ra].add(rb)
        distinct_from[rb].add(ra)
    out = []           # (credit, agentKey or None, basis)
    clusters = collections.defaultdict(list)
    for o in occ:
        fk = field_key(o)
        if fk in agent_dec:
            out.append((o, agent_dec[fk] or None, "decision"))
            continue
        if fk in moves:
            if not moves[fk]:
                out.append((o, None, "decision"))
            for t in moves[fk]:
                clusters[uf.find(t)].append(o)
            continue
        if is_self(o["name"]):
            w = by_work.get((o["source"], o["canonicalKey"]), {})
            primary = sorted(k for k, p in w.items() if p) or (sorted(w) if len(w) == 1 else [])
            if not primary:
                review.append({"kind": "self-unresolved", "key": fk, "detail": o["name"]})
                out.append((o, None, "self"))
            for ak in primary:
                out.append((o, ak, "self"))
            continue
        k = match_key(o["name"])
        if not k:
            # Nothing to name a publisher by ("?").
            review.append({"kind": "no-name", "key": fk, "detail": o["name"]})
            out.append((o, None, "none"))
            continue
        if k in TOO_GENERIC and uf.find(k) == k:
            m = creator_match(o)
            if len(m) == 1:
                out.append((o, m.pop(), "creator"))
            else:
                review.append({"kind": "too-generic", "key": fk, "detail": o["name"]})
                out.append((o, None, "generic"))
            continue
        clusters[uf.find(k)].append(o)

    # --- Each cluster's agent.
    wd_by_search = collections.defaultdict(list)
    for r in wd_rows:
        if r["qid"]:
            wd_by_search[r["search"]].append(r)
    minted_keys = set()
    authority = []
    for ck, members in sorted(clusters.items()):
        variants = collections.Counter(o["name"] for o in members)

        def rank(v):
            # The commonest form, preferring one that isn't a guess ("?"),
            # isn't shouting, and doesn't say what the press did.
            return (-variants[v], "?" in v, v.isupper(), bool(LEAD.match(v)), v)
        label = label_dec.get(ck) or sorted(variants, key=rank)[0]
        key_dec = name_agent_dec.get(ck)

        agent, basis, qid = None, None, ""
        if key_dec is not None:
            agent, basis = (key_dec or None), "decision"
        if basis is None:
            matched = {id(o): creator_match(o) for o in members}
            votes = collections.Counter(ak for m in matched.values() for ak in m)
            people = {person_key(agents[ak]["label"]) for ak in votes if "," in agents[ak]["label"]}
            if len(people) > 1:
                # Different people under one name form ("K. Smith": Keith A.
                # and Kiki): each credit its own work's person, and only the
                # credits matching no one are pooled.
                review.append({"kind": "several-people", "key": f"name:{ck}",
                               "detail": "; ".join(f"{ak} ({agents[ak]['label']}, {votes[ak]})" for ak in sorted(votes))})
                for o in [o for o in members if len(matched[id(o)]) == 1]:
                    out.append((o, next(iter(matched[id(o)])), "creator"))
                members = [o for o in members if len(matched[id(o)]) != 1]
                variants = collections.Counter(o["name"] for o in members)
                if not members:
                    continue
                votes = collections.Counter()
            if votes:
                best = sorted(votes, key=lambda ak: (-votes[ak], -agent_works[ak], ak))
                agent, basis = best[0], "creator"
                if len(best) > 1:
                    review.append({"kind": "several-creator-agents", "key": f"name:{ck}",
                                   "detail": "; ".join(f"{ak} ({agents[ak]['label']}, {votes[ak]})" for ak in best)})
        if basis is None:
            cands = set().union(*(corporate.get(match_key(v), set()) for v in variants))
            if cands:
                best = sorted(cands, key=lambda ak: (-agent_works[ak], ak))
                agent, basis = best[0], "creator-name"
                if len(best) > 1:
                    review.append({"kind": "several-creator-agents", "key": f"name:{ck}",
                                   "detail": "; ".join(f"{ak} ({agents[ak]['label']})" for ak in best)})
        if basis is None:
            if ck in wd_dec:
                # An empty QID only says "not on Wikidata": the cluster is
                # minted, not left without an agent.
                qid = wd_dec[ck]
                basis = "decision" if qid else None
            else:
                found = {}
                for r in wd_by_search.get(label, []):
                    if set(r["classes"].split(";")) & PUBLISHER_CLASSES and r["human"] != "y":
                        found[r["qid"]] = r
                if len(found) == 1 and len(words(label)) == 1 and "publisher" not in found[next(iter(found))]["classes"].split(";"):
                    # A bare word ("Brown", "Oxford", "Colby") found as a
                    # university or college: a surname or a place as often.
                    review.append({"kind": "wikidata-one-word", "key": f"name:{ck}",
                                   "detail": "; ".join(f"{q} {r['label']} [{r['classes']}]" for q, r in found.items())})
                elif len(found) == 1 and len(ck) < 5:
                    # "ADD", "MOMA", "Ink": too short a name to take one hit
                    # on trust.
                    review.append({"kind": "wikidata-short", "key": f"name:{ck}",
                                   "detail": "; ".join(f"{q} {r['label']}" for q, r in found.items())})
                elif len(found) == 1:
                    qid, basis = next(iter(found)), "wikidata"
                elif len(found) > 1:
                    review.append({"kind": "wikidata-several", "key": f"name:{ck}",
                                   "detail": "; ".join(f"{q} {r['label']}" for q, r in sorted(found.items()))})
                else:
                    # A publisher of the name who is a person: left for a
                    # decision, since a person publishing is usually a
                    # book's own artist, matched above if credited.
                    other = [r for r in wd_by_search.get(label, []) if r["human"] == "y"]
                    if other:
                        review.append({"kind": "wikidata-other", "key": f"name:{ck}",
                                       "detail": "; ".join(f"{r['qid']} {r['label']} [{'human' if r['human'] else r['classes']}]" for r in other)})
            if qid and len(creator_qid.get(qid, ())) == 1:
                agent, basis = next(iter(creator_qid[qid])), "wikidata-creator"
                qid = ""
            if basis is None:
                basis = "minted"

        if agent:
            a = agents[agent]
            row = {"agentKey": agent, "agentUri": a["agentUri"], "label": a["label"], "wikidata": a["wikidata"]}
        elif basis == "decision" and not qid:
            row = None  # decided: no agent
        elif qid:
            row = {"agentKey": qid, "agentUri": WD + qid, "label": label, "wikidata": qid}
        else:
            s = slug(label) or ck
            if s in agents or s in minted_keys:
                s = f"{s}-publisher"
            n, base = 2, s
            while s in agents or s in minted_keys:
                s, n = f"{base}-{n}", n + 1
            minted_keys.add(s)
            row = {"agentKey": s, "agentUri": f"{AB}publisher/{s}", "label": label, "wikidata": ""}
        for o in members:
            out.append((o, row, basis, ck))
        authority.append({"clusterKey": ck, "basis": basis, "search": label,
                          **(row or {"agentKey": "", "agentUri": "", "label": label, "wikidata": ""}),
                          "works": len({(o["source"], o["canonicalKey"]) for o in members}),
                          "credits": len(members),
                          "variants": "; ".join(f"{v} ({n})" for v, n in variants.most_common()),
                          "distinctFrom": " ".join(sorted(distinct_from.get(ck, ())))})

    # --- One label per agent: clusters reconciled to one QID are one agent,
    # labelled as its largest cluster is.
    by_uri = collections.defaultdict(list)
    for r in authority:
        if r["agentUri"].startswith(WD):
            by_uri[r["agentUri"]].append(r)
    for uri, rs in by_uri.items():
        if len(rs) > 1:
            best = max(rs, key=lambda r: r["credits"])
            review.append({"kind": "wikidata-shared", "key": uri.rsplit("/", 1)[-1],
                           "detail": "; ".join(f"name:{r['clusterKey']} ({r['label']})" for r in rs)})
            for o, row, basis, *_ in out:
                if isinstance(row, dict) and row.get("agentUri") == uri:
                    row["label"] = best["label"]
            for r in rs:
                r["label"] = best["label"]

    # --- The join table.
    rows = []
    for o, agent, basis, *cluster in out:
        if isinstance(agent, str):
            a = agents[agent]
            agent = {"agentKey": agent, "agentUri": a["agentUri"], "label": a["label"], "wikidata": a["wikidata"]}
        rows.append({**o, **(agent or {}), "basis": basis, "cluster": cluster[0] if cluster else ""})
    # A group whose every name resolved to exactly one agent, each a
    # different one, so that its agents can stand in for its names on a page
    # (layouts/publisher-links.html). Counting names and agents is not
    # enough: a self credit ("The artists") can take two agents while another
    # name takes none.
    by_group = collections.defaultdict(lambda: collections.defaultdict(set))
    for r in rows:
        by_group[(r["source"], r["canonicalKey"], r["group"])][r["position"]].add(r.get("agentKey", ""))
    for r in rows:
        pos = by_group[(r["source"], r["canonicalKey"], r["group"])]
        keys = [next(iter(v)) for v in pos.values() if len(v) == 1]
        r["perName"] = "y" if len(keys) == len(pos) and all(keys) and len(set(keys)) == len(keys) else ""
    rows.sort(key=lambda r: (r["source"], r["canonicalKey"], r["group"].startswith("d"),
                             int(r["group"].lstrip("d")), int(r["position"]), r.get("agentKey", "")))
    write(f"{D}/publishers.csv", ["source", "canonicalKey", "group", "position", "name",
                                   "agentKey", "agentUri", "label", "wikidata", "basis", "perName", "cluster"], rows)
    write(f"{D}/authority.csv", ["agentKey", "agentUri", "label", "wikidata", "basis", "clusterKey",
                                  "search", "works", "credits", "variants", "distinctFrom"],
          sorted(authority, key=lambda r: (-r["credits"], r["clusterKey"])))
    write(f"{D}/review.csv", ["kind", "key", "detail"], sorted(review, key=lambda r: (r["kind"], r["key"])))

    by_basis = collections.Counter(r["basis"] for r in rows if r.get("agentUri"))
    print(f"{len(rows)} credit rows ({sum(by_basis.values())} with an agent: "
          + ", ".join(f"{b} {n}" for b, n in by_basis.most_common())
          + f"), {len({r['agentUri'] for r in rows if r.get('agentUri')})} agents, "
          f"{len(review)} review rows", file=sys.stderr)


if __name__ == "__main__":
    main()
