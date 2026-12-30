#!/usr/bin/env python3
"""Resolve creator identity across the corpus (issue #170, steps 2, 4-6).

Reads
  sources/creators/occurrences.csv     every MARC creator field (mine.py)
  sources/creators/zotero-creators.csv the structured Zotero creators (mine.py)
  sources/creators/lc-viaf.csv         frozen id.loc.gov lookups: LC id ->
                                       VIAF, ISNI, authorized label, successor
                                       (reconcile.py; optional)
  sources/creators/wikidata.csv        frozen Wikidata lookups: LC id / VIAF /
                                       ISNI / GND id -> QID (wikidata.py; optional)
  sources/creators/decisions.csv       hand overrides (optional)
and writes
  sources/creators/authority.csv       one row per resolved agent
  sources/creators/agents.csv          the join table that
                                       rules/contributions.ttl and
                                       rules/agents.ttl read: (source,
                                       canonicalKey, tag, position) -> agent
                                       URI, key, preferred label (#184),
                                       Wikidata QID (#187) and how the agent
                                       was chosen (see matched_by)
  sources/creators/review.csv          what the rules declined to decide

Clustering (union-find over field occurrences):
  1. Identifiers: occurrences sharing an LC id, VIAF, ISNI, GND id or WorldCat
     Entity are one agent; ids in the same field link each other; the frozen
     id.loc.gov table links an LC id to its VIAF/ISNI (and a deprecated id to
     its successor).
  2. Dated headings: personal-name occurrences with the same name *and* the same
     birth year ("Drucker, Johanna, 1952-") are one agent; corporate/meeting
     occurrences with the same full heading likewise. A group is merged only if
     the merge would not put two different LC ids into one agent; otherwise it
     goes to review.
  3. Name joins for agents still without an identifier: a dated one joins the
     single identified agent with that name whose birth year doesn't contradict
     it; then an undated one joins the single other agent with that name. None
     -> it stays a local agent of its own; several -> review, and it stays
     local.
     A local personal agent whose name may be another form of an anchored
     one's (same surname, one forename a prefix of the other, birth years not
     contradicting) is reported as possible-variant (#180); it changes nothing.
  4. decisions.csv: `merge` (a, b) unions the agents holding two keys;
     `separate` (a) exempts a heading: key from rule 2, or a name: key from
     rule 3; `label`
     (a, label) sets an agent's preferred label; `distinct` (a, b) records that
     two agents are different people (checked, and written to authority.csv's
     distinctFrom); `place` (field:book:<key>:zotero:<name key>, b) credits a
     Zotero-only book to the agent holding b, or to nobody when b is empty;
     `prefer` (lc:<id>) makes that id the LC id (so the URI and label) of an
     agent holding several; `reject` (lc:, viaf:, isni:, gnd: or field: key)
     says that id, or that field's ids and dates, are another person's: they
     are dropped before rule 1 (see the comment where they are applied);
     `wikidata` (a, Q…) sets the agent's Wikidata QID, or with an empty QID
     leaves it unlinked (see wikidata_links).
     Keys are typed: lc:<id>, viaf:<id>, isni:<id>,
     gnd:<id>, name:<name key>, heading:<heading key>, and
     field:<source>:<canonicalKey>:<tag>:<name key> for one MARC field of one
     work. A key held by several agents is refused (review.csv reports it as
     ambiguous-decision-key) rather than applied to an arbitrary one.

An agent with an LC id is labelled with LC's authorized heading; otherwise with
its commonest controlled, then dated, then any heading.

URI minting is unchanged from the queries' old per-field rule, applied to the
agent: VIAF, else ISNI, else ab:creator/<lcId>, else ab:creator/<slug of label>.

Books with no MARC creator field are credited from Zotero, joined by name key to
an agent only when exactly one agent carries that name.
"""
import collections
import csv
import os
import re
import sys
import unicodedata

D = "sources/creators"
AB = "https://dkglab.github.io/ns/artists-books/"
ID_FIELDS = ["lcId", "viaf", "isni", "gnd", "wcEntity"]

# A trailing date segment of a personal heading: "1952-", "1883-1964",
# "b. 1940", "active 1970-1980", "approximately 1500".
DATE_TAIL = re.compile(
    r"(?:,\s*|\s+)(?:\(?\s*(?:b\.|d\.|born|died|ca\.|approximately|active|fl\.|"
    r"\d{1,2}(?:st|nd|rd|th) cent)\s*)?\d{3,4}\??(?:-\S*)?\)?\s*$", re.I)
YEAR = re.compile(r"\d{3,4}")

# Relator terms a cataloguer sometimes leaves in a personal heading itself, not
# in $e: "Chen, Julie, artist", "Bytheriver, Marylee author", "Xu, Bing, 1955-
# author", "Trautwein, Paul, author, book artist, printer" (#180). They are the
# terms of the relator table sources/relators.csv (#183), less the ones with a
# comma in them, which the separators below would split, and less
# ROLE_EXCLUDED, plus ROLE_EXTRAS. ROLE_EXCLUDED are terms for a body or for
# someone a work is merely about or belongs to, not a role a person writes into
# their own heading; ROLE_EXTRAS are terms met in headings that no $e uses, so
# the table has no code for them. Every term added to the table becomes a role
# word here, changing the clustering keys, unless it is excluded.
# Only the comma or space form is stripped, and the space form only in lower
# case: a capitalized word after a space is more likely a name ("Fisher, Mary
# Binder"). Further terms may follow with a comma, "and", "&" or "/" ("author &
# illustrator", "author/illustrator"). A parenthesized qualifier, as in
# "Wagner, Mark (Artist)", can be LC's own authorized heading, where it tells
# namesakes apart, so it stays.
RELATORS_CSV = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "relators.csv")
with open(RELATORS_CSV, newline="", encoding="utf-8") as f:
    RELATORS = {r["term"]: r["code"] for r in csv.DictReader(f)}
ROLE_EXCLUDED = {"collector", "distributor", "honouree", "host institution",
                 "issuing body", "sponsor"}
ROLE_EXTRAS = {"bookbinder", "calligrapher", "engraver"}
ROLE_TERMS = sorted({t for t in RELATORS if "," not in t} - ROLE_EXCLUDED | ROLE_EXTRAS,
                    key=len, reverse=True)
_ROLE = "(?:" + "|".join(re.escape(t) for t in ROLE_TERMS) + ")"
ROLE_TAIL = re.compile(
    rf"(?:,\s*(?i:{_ROLE})|\s+{_ROLE})"
    rf"(?:(?:,\s*|\s+(?i:and)\s+|\s*[&/]\s*|\s+)(?i:{_ROLE}))*\s*[.,]?\s*$")

# Zotero creator type -> relator term. The term's LC relator code comes from
# sources/relators.csv (#183), the one table rules/contributions.ttl also maps
# MARC $e roles with, so a role reads the same whichever source credited it.
ZOTERO_ROLES = {
    "artist": "artist", "author": "author", "bookAuthor": "author",
    "creator": "creator", "editor": "editor", "seriesEditor": "editor",
    "contributor": "contributor", "translator": "translator",
    "organizer": "organizer", "sponsor": "sponsor", "cosponsor": "sponsor",
    "interviewee": "interviewee", "interviewer": "interviewer",
    "composer": "composer", "commenter": "writer of added commentary",
}
# Creator types that make a Zotero creator a principal one -- the equivalent of
# a MARC 1xx, emitted as bflc:PrimaryContribution so the book's cards credit it.
ZOTERO_PRIMARY = {"artist", "author", "bookAuthor", "creator"}


def fold(s):
    """Match key for a name: accents, case, punctuation and spacing dropped, so
    "Di Palma, Ray" = "DiPalma, Ray" and "Van Abbe-Museum" = "Van Abbemuseum"
    (the letters must still agree exactly)."""
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"[\W_]+", "", s.casefold())


def split_dates(heading):
    """('Drucker, Johanna', '1952-') from 'Drucker, Johanna, 1952-'."""
    m = DATE_TAIL.search(heading)
    if not m:
        return heading, ""
    return heading[:m.start()].rstrip(" ,"), heading[m.start():].strip(" ,")


def split_roles(heading):
    """('Chen, Julie', ['artist']) from 'Chen, Julie, artist': a personal
    heading without the relator terms stuck on its end, and those terms. Only an
    inverted name (one with a comma left) is split, so the forename is never
    mistaken for a role. marc_harvest.py uses it for UW-Madison's names (#245)."""
    m = ROLE_TAIL.search(heading)
    if not m or "," not in heading[:m.start()]:
        return heading, []
    return heading[:m.start()].rstrip(" ,"), \
        [t.lower() for t in re.findall(_ROLE, m.group(0), re.I)]


def strip_roles(heading):
    """A personal heading without relator terms stuck on its end."""
    return split_roles(heading)[0]


def personal_heading(tag, heading):
    """The heading build.py clusters a field on: role words stripped from a
    personal (x00) heading, a corporate or meeting heading as it is."""
    return strip_roles(heading) if tag.endswith("00") else heading


def name_key(tag, heading):
    """The name key of one MARC field: a personal heading's name without its
    dates or stuck-on role words, a corporate or meeting heading whole.
    review_cases.py uses it too, so the field: keys it offers are the ones
    built here."""
    return fold(split_dates(strip_roles(heading))[0] if tag.endswith("00") else heading)


def slug(s):
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    return re.sub(r"(^-)|(-$)", "", re.sub(r"[^a-z0-9]+", "-", s))


def read(path):
    if not os.path.exists(path):
        return []
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def write(path, fields, rows):
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fields, lineterminator="\n", extrasaction="ignore", restval="")
        w.writeheader()
        w.writerows(rows)


class UF:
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


def name_parts(heading):
    """(surname key, forename key) of an inverted personal heading, else None:
    ('king', 'ronald') from 'King, Ronald, 1932-'."""
    name = split_dates(heading)[0]
    if "," not in name:
        return None
    sn, fn = (fold(p) for p in name.split(",", 1))
    return (sn, fn) if sn and fn else None


def possible_variants(agents, key_occ, lc_rec, find):
    """`possible-variant` review rows (#180): a local personal agent (no LC,
    VIAF or ISNI) whose name may be another form of an anchored agent's -- same
    surname, one forename a prefix of the other ("Ed"/"Edward", "F."/"François",
    "Mark"/"Mark (Artist)") -- and whose birth years don't contradict it. The
    name keys differ, so rule 3 never compares them. Each pair is one row; a
    `merge` settles it by joining them, a `distinct` by recording that they are
    different people. Corporate names aren't compared."""
    def names_years(a):
        names, years = set(), set()
        heads = [o["clean"] for o in a["occ"] if o["personal"]]
        if a["lcId"]:
            heads.append(lc_rec.get(a["lcId"], {}).get("label", ""))
        for h in heads:
            p = name_parts(h)
            if p:
                names.add(p)
        for o in a["occ"]:
            if o["personal"] and o["headingKey"]:
                years.add(o["headingKey"].rsplit(":", 1)[1])
        y = YEAR.search(split_dates(lc_rec.get(a["lcId"], {}).get("label", ""))[1])
        if y:
            years.add(y.group(0))
        return names, years

    anchored = collections.defaultdict(list)
    local = []
    for a in agents.values():
        if not a["personal"]:
            continue
        names, years = names_years(a)
        if a["lcId"] or a["viaf"] or a["isni"]:
            for sn, fn in names:
                anchored[sn].append((fn, a, years))
        else:
            local.append((a, names, years))

    def decision_key(a):
        """A key a decision can name this agent by: its name key if no other
        agent holds it, else the field: key of one of its occurrences."""
        for nk in sorted(a["nameKeys"]):
            if {find(r) for r in key_occ[f"name:{nk}"]} == {a["root"]}:
                return f"name:{nk}"
        for o in a["occ"]:
            if {find(r) for r in key_occ[o["field"]]} == {a["root"]}:
                return o["field"]
        return ""

    def works(a):
        return f"{a['works']} work" + ("" if a["works"] == 1 else "s")

    rows = []
    for a, names, years in local:
        seen = set()
        for sn, fn in sorted(names):
            for afn, b, byears in anchored.get(sn, []):
                if b["agentKey"] in seen or b["agentKey"] in a["distinct"] or fn == afn:
                    continue
                if not (fn.startswith(afn) or afn.startswith(fn)):
                    continue
                if years and byears and not years & byears:
                    continue
                seen.add(b["agentKey"])
                bkey = f"lc:{b['lcId']}" if b["lcId"] else (
                    f"viaf:{b['viaf']}" if b["viaf"] else f"isni:{b['isni']}")
                rows.append({"issue": "possible-variant", "key": decision_key(a),
                             "detail": f"{a['label']} ({works(a)}) may be {bkey} "
                                       f"{b['label']} ({works(b)})"})
    return rows


def wikidata_links(agents, decisions, decision_root, find, review):
    """Give each agent at most one Wikidata QID (#187), as a["wikidata"], with
    a["wikidataMatchedOn"] naming the ids that found it ("lc+viaf") or
    "decision".

    The QIDs come from the frozen wikidata.csv (wikidata.py), keyed by LC id,
    VIAF, ISNI and GND id. An agent whose ids find several QIDs, and a QID that
    several agents' ids find, go to review.csv unlinked: either may be a
    cataloguing error on our side or a duplicate item on Wikidata's, and a
    wrong link would claim two people are one. `wikidata` (a, Q…) decisions
    settle both, and also carry over a QID the ids don't find; an empty QID
    leaves the agent unlinked on purpose."""
    by_id = collections.defaultdict(set)
    for r in read(f"{D}/wikidata.csv"):
        by_id[(r["property"], r["id"])].add(r["qid"])

    decided, conflicted = {}, set()
    for d in decisions:
        if d["action"] != "wikidata":
            continue
        if d["b"] and not re.fullmatch(r"Q[1-9]\d*", d["b"]):
            review.append({"issue": "bad-decision-key", "key": d["a"],
                           "detail": f"wikidata {d['b']}: not a QID"})
            continue
        r = decision_root(d["a"], d)
        if r is None:
            continue
        root = find(r)
        if root in decided and decided[root] != d["b"]:
            conflicted.add(root)
            review.append({"issue": "conflicting-wikidata", "key": d["a"],
                           "detail": f"wikidata {decided[root] or '(none)'} vs {d['b'] or '(none)'}"})
        decided[root] = d["b"]

    # The review rows name an agent by its agentKey, the one key that names
    # exactly one agent (two can share an LC id, as n123 and n123-2).
    for root, a in agents.items():
        a["wikidata"] = a["wikidataMatchedOn"] = ""
        found = collections.defaultdict(set)
        via = collections.defaultdict(list)
        for kind, v in sorted(a["authIds"]):
            for q in by_id.get((kind, v), ()):
                found[q].add(kind)
                via[q].append(f"{kind}:{v}")
        # Every QID the agent's ids find, with those ids, decided or not:
        # authority.csv's wikidataFound, which the review page shows.
        a["wikidataFound"] = "; ".join(f"{q} {' '.join(via[q])}" for q in sorted(via))
        if root in conflicted:
            continue
        if root in decided:
            a["wikidata"] = decided[root]
            a["wikidataMatchedOn"] = "decision" if decided[root] else ""
            continue
        if len(found) == 1:
            (q, kinds), = found.items()
            a["wikidata"] = q
            a["wikidataMatchedOn"] = "+".join(k for k in ("lc", "viaf", "isni", "gnd") if k in kinds)
        elif found:
            review.append({"issue": "wikidata-conflict", "key": a["agentKey"],
                           "detail": "; ".join(f"{q} ({'+'.join(sorted(k))})"
                                               for q, k in sorted(found.items()))})

    claims = collections.defaultdict(list)
    for root, a in agents.items():
        if a["wikidata"]:
            claims[a["wikidata"]].append(root)
    for q, roots in claims.items():
        if len(roots) < 2:
            continue
        # A decision for one of the agents settles the group: it keeps the
        # QID and the others lose it, with no review row. Decisions giving
        # the same QID to several agents are kept, since a person made them,
        # but reported, as owl:sameAs from both says the two are one person.
        kept = [r for r in roots if r in decided]
        if len(kept) != 1:
            review.append({"issue": "wikidata-decided-shared" if kept else "wikidata-shared",
                           "key": q,
                           "detail": " | ".join(f"{agents[r]['agentKey']} {agents[r]['label']}"
                                                for r in sorted(roots, key=lambda r: agents[r]["agentKey"]))})
        for r in roots:
            if r not in decided:
                agents[r]["wikidata"] = agents[r]["wikidataMatchedOn"] = ""


def decision_text(d):
    """A decision as agents.csv names it: "merge lc:n1 lc:n2"."""
    return f"{d['action']} {d['a']} {d['b']}".strip()


def matched_by(o, anchors, phases, merges):
    """How the MARC field o came to have its agent: (matchedBy, the merge
    decisions that it took).

    matchedBy is the weakest link that was needed to join the field to what the
    agent is named from (anchors): its LC, VIAF or ISNI id, or for an agent with
    none, the other fields with the heading it is labelled with.
      identifier  the field's own identifiers were enough
      heading     it also took a shared dated, corporate or meeting heading
      name        it also took a name alone
      decision    it also took a merge from decisions.csv
      new         nothing: only this field has the heading that names the agent
    phases gives, for each of the first three in turn, the cluster of every
    occurrence and id once that rule had run. merges has the decisions that
    joined the clusters of the last of them, by cluster."""
    me = ("o", o["i"])
    others = [n for n in anchors if n != me]
    if not others:
        return "new", []
    for kind, cluster in phases:
        if any(cluster[n] == cluster[me] for n in others):
            return kind, []
    # The shortest chain of merges to an anchor.
    goals, start = {cluster[n] for n in others}, cluster[me]
    paths, todo = {start: []}, collections.deque([start])
    while todo:
        here = todo.popleft()
        if here in goals:
            return "decision", paths[here]
        for there, d in merges[here]:
            if there not in paths:
                paths[there] = paths[here] + [d]
                todo.append(there)
    raise AssertionError(f"{o['field']}: nothing joins it to its agent")


def main():
    occ = read(f"{D}/occurrences.csv")
    # The frozen id.loc.gov lookups (reconcile.py). A deprecated id is read as
    # the one LC says to use instead, so both name the same agent.
    lc_rec = {r["lcId"]: r for r in read(f"{D}/lc-viaf.csv")}
    for r in list(lc_rec.values()):
        if r["status"] == "deprecated" and r["replacedBy"] and r["replacedBy"] in lc_rec:
            lc_rec[r["lcId"]] = dict(lc_rec[r["replacedBy"]], lcId=r["replacedBy"])
    decisions = read(f"{D}/decisions.csv")
    review = []
    missing = sorted(set(ZOTERO_ROLES.values()) - RELATORS.keys())
    if missing:
        sys.exit(f"sources/relators.csv has no code for Zotero role term(s): {', '.join(missing)}")

    # `reject` says an identifier is another person's: the MARC fields carrying
    # it credit an agent here but link the wrong authority (or one
    # undifferentiated record). It is applied before any clustering, one id at a
    # time: a rejected id is taken out of the fields that carry it, so it links
    # nothing (rule 1), anchors nothing (rule 3) and never becomes the agent's
    # id, URI or label. A rejected LC id takes the VIAF and ISNI that LC links
    # it to along with it. A field whose identifiers are all rejected also
    # loses its $1 VIAF/ISNI (they came with the wrong $0) and its dates, which
    # a controlled heading copies from the authority record; it is then read as
    # an undated, uncontrolled name. A field: key does that to one field
    # whatever it carries -- for a heading whose dates are another person's but
    # which cites no id to reject. The rejected keys still name the fields in
    # decisions, so a merge written against them keeps working.
    reject_kinds = {"lc": "lcId", "viaf": "viaf", "isni": "isni", "gnd": "gnd"}

    def reject_key(a):
        """A reject row's key as the fields carry it ("lcId:n…", "field:…"),
        or None if it isn't a key reject takes."""
        kind, _, bare = a.partition(":")
        if not bare or (kind != "field" and kind not in reject_kinds):
            return None
        if kind == "lc":
            bare = lc_rec.get(bare, {}).get("lcId", bare)
        return f"{reject_kinds.get(kind, kind)}:{bare}"

    # Each rejected id or field, and the decision that rejects it.
    reject_ids, reject_fields, reject_used = {}, {}, set()
    for d in decisions:
        if d["action"] != "reject":
            continue
        k = reject_key(d["a"])
        if k is None:
            review.append({"issue": "bad-decision-key", "key": d["a"],
                           "detail": "reject takes an lc:, viaf:, isni:, gnd: or field: key"})
        elif k.startswith("field:"):
            reject_fields.setdefault(k, d)
        else:
            reject_ids.setdefault(k, d)
            rec = lc_rec.get(k[5:], {}) if k.startswith("lcId:") else {}
            for f in ("viaf", "isni"):
                if rec.get(f):
                    reject_ids.setdefault(f"{f}:{rec[f]}", d)

    uf = UF()
    for i, o in enumerate(occ):
        o["i"] = i
        o["personal"] = o["tag"].endswith("00")
        # The heading with stuck-on role words stripped: its dates, keys and
        # label are read from this, never from the raw heading (#180).
        clean = personal_heading(o["tag"], o["heading"])
        dates = split_dates(clean)[1] if o["personal"] else ""
        o["nameKey"] = name_key(o["tag"], o["heading"])
        year = YEAR.search(dates)
        o["headingKey"] = (f"{o['nameKey']}:{year.group(0)}" if year else "") if o["personal"] \
            else fold(o["heading"])
        cited = [v for v in o["lcId"].split(";") if v]
        o["lcId"] = ";".join(sorted({lc_rec[v]["lcId"] if v in lc_rec else v
                                     for v in cited}))
        o["ids"] = [f"{f}:{v}" for f in ID_FIELDS for v in o[f].split(";") if v]
        for v in o["lcId"].split(";"):
            rec = lc_rec.get(v, {})
            o["ids"] += [f"{f}:{rec[f]}" for f in ("viaf", "isni") if rec.get(f)]
        o["ids"] = sorted(set(o["ids"]))
        # Every key the field carried before `reject`, for decisions. A
        # deprecated id that the field cites stays a key beside its successor's,
        # so a decision written before LC replaced it still works.
        o["keys"] = [k.replace("lcId:", "lc:") for k in o["ids"]]
        o["keys"] += [k for k in (f"lc:{v}" for v in cited) if k not in o["keys"]]
        o["keys"] += [f"heading:{o['headingKey']}"] if o["headingKey"] else []
        o["field"] = f"field:{o['source']}:{o['canonicalKey']}:{o['tag']}:{o['nameKey']}"
        o["clean"] = clean
        o["label"] = clean
        whole = o["field"] in reject_fields
        kept = [] if whole else [k for k in o["ids"] if k not in reject_ids]
        reject_used.update(k for k in o["ids"] if k in reject_ids)
        reject_used.update({o["field"]} if whole else ())
        o["rejects"] = [reject_ids[k] for k in o["ids"] if k in reject_ids]
        o["rejects"] += [reject_fields[o["field"]]] if whole else []
        drop_dates = whole and o["personal"]
        if len(kept) < len(o["ids"]) and not any(
                k.startswith(("lcId:", "gnd:", "wcEntity:")) for k in kept):
            # No authority of the field's own is left: the VIAF/ISNI it still
            # holds came with the rejected one, and so did its dates.
            kept, drop_dates = [], o["personal"]
        o["ids"] = kept
        if drop_dates:
            o["headingKey"] = ""
            o["label"] = split_dates(clean)[0]
        uf.find(("o", i))
    for d in decisions:
        k = reject_key(d["a"]) if d["action"] == "reject" else None
        if k is not None and k not in reject_used:
            review.append({"issue": "stale-decision", "key": d["a"],
                           "detail": f"reject {d['a']}: key not found"})

    # 1. Identifiers.
    for o in occ:
        for k in o["ids"]:
            uf.union(("o", o["i"]), ("id", k))

    # The clusters after each of rules 1-3, for matched_by.
    phases = []
    def end_phase(kind):
        phases.append((kind, {n: uf.find(n) for n in list(uf.p)}))
    end_phase("identifier")

    def lc_ids(root):
        return {k for k in members_ids[root] if k.startswith("lcId:")}

    def recompute():
        m = collections.defaultdict(set)
        for o in occ:
            m[uf.find(("o", o["i"]))].update(o["ids"])
        return m

    members_ids = recompute()

    def try_merge(roots, why, key):
        roots = sorted(set(roots))
        lcs = set().union(*(lc_ids(r) for r in roots))
        if len(lcs) > 1:
            review.append({"issue": "conflicting-ids", "key": key,
                           "detail": f"{why} would merge {' + '.join(sorted(lcs))}"})
            # Still pool the group's id-less part into one local agent; rule 3
            # then sees it as one candidate set, and a decision can place it.
            roots = [r for r in roots if not lc_ids(r)]
            if not roots:
                return False
        for r in roots[1:]:
            uf.union(roots[0], r)
        merged = set().union(*(members_ids.pop(r, set()) for r in roots))
        members_ids[uf.find(roots[0])] = merged
        return True

    # Decisions. `separate` takes a typed key like every other decision: a
    # heading:<heading key> exempts that heading from rule 2, a name:<name key>
    # exempts that name from rule 3. The two are kept apart because a corporate
    # heading's name key and heading key are the same string. Any other key is
    # refused, and one no occurrence carries is reported as stale, rather than
    # silently ignored.
    separate = {"name": set(), "heading": set()}
    name_keys = {o["nameKey"] for o in occ}
    heading_keys = {o["headingKey"] for o in occ if o["headingKey"]}
    for d in decisions:
        if d["action"] != "separate":
            continue
        kind, _, bare = d["a"].partition(":")
        if kind not in ("name", "heading") or not bare:
            review.append({"issue": "bad-decision-key", "key": d["a"],
                           "detail": "separate takes a name: or heading: key"})
        elif bare not in (name_keys if kind == "name" else heading_keys):
            review.append({"issue": "stale-decision", "key": d["a"],
                           "detail": f"separate {d['a']}: key not found"})
        else:
            separate[kind].add(bare)

    # 2. Dated / corporate headings.
    by_heading = collections.defaultdict(list)
    for o in occ:
        if o["headingKey"] and o["headingKey"] not in separate["heading"]:
            by_heading[o["headingKey"]].append(o)
    for hk, group in sorted(by_heading.items()):
        try_merge([uf.find(("o", o["i"])) for o in group], "same heading", f"heading:{hk}")
    end_phase("heading")

    # 3. Name-level joins, for clusters that rule 1-2 left without an LC, VIAF
    #    or ISNI anchor ("local" clusters, GND-only ones included). A dated local cluster joins the one
    #    identified cluster with its name whose birth years don't contradict
    #    it; then an undated local cluster joins the one other cluster carrying
    #    its name. Anything with several candidates goes to review.
    def snapshot():
        info = collections.defaultdict(lambda: {"names": set(), "years": set(), "ids": False, "dated": False})
        for o in occ:
            c = info[uf.find(("o", o["i"]))]
            c["names"].add(o["nameKey"])
            # An "anchor" is an LC/VIAF/ISNI id. A GND or WorldCat Entity id
            # alone can't contradict an LC one, so it doesn't stop a name join.
            c["ids"] |= any(k.startswith(("lcId:", "viaf:", "isni:")) for k in o["ids"])
            if o["personal"] and o["headingKey"]:
                c["dated"] = True
                c["years"].add(o["headingKey"].rsplit(":", 1)[1])
        by_name = collections.defaultdict(set)
        for r, c in info.items():
            for nk in c["names"]:
                by_name[nk].add(r)
        return info, by_name

    def compatible(a, b):
        return not a["years"] or not b["years"] or bool(a["years"] & b["years"])

    # A local agent the rules can't place among several candidates is reported
    # after the hand merges below, unless they have since placed it.
    ambiguous = []

    # Dated phase: a local dated agent joins the one anchored agent with its
    # name whose birth years don't contradict it.
    info, by_name = snapshot()
    for nk in sorted(by_name):
        if nk in separate["name"]:
            continue
        roots = by_name[nk]
        anchored = [r for r in roots if info[r]["ids"]]
        for r in sorted(roots):
            c = info[r]
            if c["ids"] or not c["dated"]:
                continue
            cands = {uf.find(a) for a in anchored if compatible(c, info[a])}
            if len(cands) == 1:
                uf.union(uf.find(r), next(iter(cands)))
            elif len(cands) > 1:
                ambiguous.append(("ambiguous-dated-name", nk, r, cands))

    # Undated phase: every local undated agent of one name (id-less or GND-only)
    # is pooled -- what the old name slug did -- and the pool joins the one
    # anchored-or-dated agent carrying that name, if there is exactly one.
    info, by_name = snapshot()
    for nk in sorted(by_name):
        roots = by_name[nk]
        pool = sorted(r for r in roots if not info[r]["ids"] and not info[r]["dated"])
        if not pool:
            continue
        for r in pool[1:]:
            uf.union(uf.find(pool[0]), uf.find(r))
        if nk in separate["name"]:
            continue
        cands = {uf.find(r) for r in roots if r not in pool}
        if len(cands) == 1:
            uf.union(uf.find(pool[0]), next(iter(cands)))
        elif len(cands) > 1:
            ambiguous.append(("ambiguous-undated-name", nk, pool[0], cands))
    end_phase("name")

    # 4. Hand merges.
    # A key can be held by occurrences in several clusters -- a name: key always
    # is when the name is split, which is what review.csv reports. Collect them
    # all, so a decision on such a key is refused rather than applied to
    # whichever occurrence came last. field: names exactly one occurrence (one
    # MARC field of one work), for placing a single credit.
    key_occ = collections.defaultdict(list)
    for o in occ:
        r = ("o", o["i"])
        for k in o["keys"]:
            key_occ[k].append(r)
        key_occ[f"name:{o['nameKey']}"].append(r)
        key_occ[o["field"]].append(r)

    def decision_root(k, d):
        """The one cluster holding key k, or None (reported to review)."""
        if k not in key_occ:
            review.append({"issue": "stale-decision", "key": k,
                           "detail": f"{d['action']} {d['a']} {d['b']}: key not found"})
            return None
        roots = {uf.find(r) for r in key_occ[k]}
        if len(roots) > 1:
            review.append({"issue": "ambiguous-decision-key", "key": k,
                           "detail": f"{d['action']} {d['a']} {d['b']}: key spans "
                                     f"{len(roots)} agents; use a field: or id key"})
            return None
        return next(iter(roots))

    merges = collections.defaultdict(list)
    for d in decisions:
        if d["action"] == "merge":
            ra, rb = decision_root(d["a"], d), decision_root(d["b"], d)
            if ra is not None and rb is not None:
                uf.union(ra, rb)
                before = phases[-1][1]
                ca, cb = before[key_occ[d["a"]][0]], before[key_occ[d["b"]][0]]
                merges[ca].append((cb, d))
                merges[cb].append((ca, d))

    for issue, nk, local, cands in ambiguous:
        cands = {uf.find(c) for c in cands}
        n = len(cands)
        if n > 1 and uf.find(local) not in cands:
            review.append({"issue": issue, "key": f"name:{nk}",
                           "detail": f"{n} candidate agents"})

    # `distinct` (a, b) records a reviewer's verdict that the agents holding a
    # and b are different people. It changes no clustering -- the rules have
    # already left them apart -- but it is written to authority.csv so the
    # review page stops listing a settled name, and it is checked: if a merge
    # (or a later rule change) ever puts the two in one agent, it is reported.
    distinct_roots = []
    for d in decisions:
        if d["action"] == "distinct":
            ra, rb = decision_root(d["a"], d), decision_root(d["b"], d)
            if ra is not None and rb is not None:
                distinct_roots.append((ra, rb, d))

    # Build agents.
    clusters = collections.defaultdict(list)
    for o in occ:
        clusters[uf.find(("o", o["i"]))].append(o)
    label_override = {}
    for d in decisions:
        if d["action"] == "label":
            r = decision_root(d["a"], d)
            if r is not None:
                label_override[uf.find(r)] = d["b"]

    # `prefer` (lc:<id>) makes that id the LC id of the agent holding it.
    prefer_lc = set()
    for d in decisions:
        if d["action"] != "prefer":
            continue
        if not d["a"].startswith("lc:"):
            review.append({"issue": "bad-decision-key", "key": d["a"],
                           "detail": "prefer takes an lc: key"})
        elif decision_root(d["a"], d) is not None:
            prefer_lc.add(lc_rec.get(d["a"][3:], {}).get("lcId", d["a"][3:]))

    # A `prefer` of an id that a `reject` row names is a contradiction.
    for d in decisions:
        if d["action"] == "prefer" and d["a"].startswith("lc:") \
                and reject_key(d["a"]) in reject_ids:
            review.append({"issue": "conflicting-prefer", "key": d["a"],
                           "detail": "both prefer and reject name this id"})

    def held_ids(lc, viaf, isni, gnd):
        """Every LC id, VIAF, ISNI and GND id an agent holds, with the VIAF and
        ISNI that LC links each LC id to: the ids its Wikidata QID is looked up
        by. GND counts here though it anchors no name join (rule 3): it can't
        contradict an LC id in clustering, but Wikidata can say both are one
        item, and a wikidata-shared row then shows the split."""
        held = ({("lc", v) for v in lc} | {("viaf", v) for v in viaf}
                | {("isni", v) for v in isni} | {("gnd", v) for v in gnd})
        for v in lc:
            rec = lc_rec.get(v, {})
            held |= {(f, rec[f]) for f in ("viaf", "isni")
                     if rec.get(f) and f"{f}:{rec[f]}" not in reject_ids}
        return held

    agents = {}
    used_keys = collections.Counter()
    for root, os_ in sorted(clusters.items(), key=lambda kv: min(o["i"] for o in kv[1])):
        def ids(field):
            return collections.Counter(k.split(":", 1)[1] for o in os_ for k in o["ids"]
                                       if k.startswith(field + ":"))
        lc, viaf, isni = ids("lcId"), ids("viaf"), ids("isni")
        pick = lambda c: sorted(c.items(), key=lambda kv: (-kv[1], kv[0]))[0][0] if c else ""
        # The agent's LC id, when it holds several (a hand merge of an LC
        # duplicate, or a field citing two ids): a `prefer` decision first, else
        # the id cited most, then a current record over a deprecated one, then
        # one whose heading is dated (the fuller record) -- the id only breaks
        # what is left. The URI follows this id's VIAF, so the tie-break matters.
        preferred = [k for k in lc if k in prefer_lc]
        def lc_rank(kv):
            r = lc_rec.get(kv[0], {})
            return (-kv[1], r.get("status") == "deprecated",
                    not split_dates(r.get("label", ""))[1], kv[0])
        # Several `prefer` rows on one agent conflict (reported below); the
        # ranking then chooses among the preferred ids only, never one that no
        # `prefer` row named.
        ranked = [(k, lc[k]) for k in preferred] or list(lc.items())
        lc_id = sorted(ranked, key=lc_rank)[0][0] if ranked else ""
        if len(preferred) > 1:
            review.append({"issue": "conflicting-prefer", "key": f"lc:{lc_id}",
                           "detail": "prefer names " + " + ".join(sorted(preferred))})
        # VIAF renumbers clusters as it merges them, so a MARC $1 can carry an
        # older VIAF id than the one LC links today: prefer LC's.
        rec = lc_rec.get(lc_id, {})
        viaf_id = rec.get("viaf") or pick(viaf)
        isni_id = rec.get("isni") or pick(isni)
        if len(viaf) > 1 and not rec.get("viaf"):
            review.append({"issue": "multiple-viaf", "key": f"viaf:{viaf_id}",
                           "detail": "; ".join(sorted(viaf))})
        # Preferred label: the commonest heading among controlled occurrences,
        # else among dated ones, else overall; longer then alphabetical on ties.
        # A field whose dates were rejected offers its heading without them.
        pool = ([o for o in os_ if any(k.startswith("lcId:") for k in o["ids"])]
                or [o for o in os_ if o["headingKey"] and o["personal"]] or os_)
        heads = collections.Counter(o["label"] for o in pool)
        head = sorted(heads.items(), key=lambda kv: (-kv[1], -len(kv[0]), kv[0]))[0][0]
        label = label_override.get(root) or lc_rec.get(lc_id, {}).get("label") or head
        base = lc_id or slug(label) or "unnamed"
        used_keys[base] += 1
        key = base if used_keys[base] == 1 else f"{base}-{used_keys[base]}"
        if viaf_id:
            uri = f"http://viaf.org/viaf/{viaf_id}"
        elif isni_id:
            uri = f"http://isni.org/isni/{isni_id}"
        else:
            uri = f"{AB}creator/{key}"
        # What the agent is named from, for matched_by.
        if lc_id or viaf_id or isni_id:
            anchors = {("id", f"lcId:{lc_id}" if lc_id else f"viaf:{viaf_id}" if viaf_id else f"isni:{isni_id}")}
        else:
            anchors = {("o", o["i"]) for o in pool if o["label"] == head}
        agents[root] = {"agentKey": key, "agentUri": uri, "label": label,
                        "lcId": lc_id, "viaf": viaf_id, "isni": isni_id,
                        "personal": any(o["personal"] for o in os_),
                        "nameKeys": {o["nameKey"] for o in os_},
                        "authIds": held_ids(lc, viaf, isni, ids("gnd")),
                        "root": root, "occ": os_, "anchors": anchors,
                        "headings": " | ".join(sorted(collections.Counter(o["heading"] for o in os_))),
                        "occurrences": len(os_),
                        "works": len({(o["source"], o["canonicalKey"]) for o in os_})}

    for a in agents.values():
        a["distinct"] = set()
    for ra, rb, d in distinct_roots:
        aa, ab = agents[uf.find(ra)], agents[uf.find(rb)]
        if aa is ab:
            review.append({"issue": "distinct-conflict", "key": d["a"],
                           "detail": f"distinct {d['a']} {d['b']}: both are agent {aa['agentKey']}"})
            continue
        aa["distinct"].add(ab["agentKey"])
        ab["distinct"].add(aa["agentKey"])
    review += possible_variants(agents, key_occ, lc_rec, uf.find)
    wikidata_links(agents, decisions, decision_root, uf.find, review)
    for a in agents.values():
        a["distinctFrom"] = " ".join(sorted(a.pop("distinct")))
        del a["root"], a["occ"], a["authIds"]

    rows = {}
    for o in occ:
        a = agents[uf.find(("o", o["i"]))]
        how, merged = matched_by(o, a["anchors"], phases, merges)
        # In the order they are applied, each once.
        taken = dict.fromkeys(decision_text(d) for d in o["rejects"] + merged)
        k = (o["source"], o["canonicalKey"], o["tag"], o["position"], a["agentKey"])
        rows[k] = {"source": o["source"], "canonicalKey": o["canonicalKey"], "tag": o["tag"],
                   "position": o["position"], "name": o["name"], "agentKey": a["agentKey"],
                   "agentUri": a["agentUri"], "label": a["label"], "wikidata": a["wikidata"],
                   "matchedBy": how, "decisions": "; ".join(taken)}

    # 6. Zotero fallback for books with no MARC creator field. A "related"
    # name/title field (#32: $t, ind2 not 2) credits the related work, not the
    # book, so a book whose only 7xx fields are such fields still falls back.
    marc_books = {o["canonicalKey"] for o in occ
                  if o["source"] == "book" and o.get("work") != "related"}
    by_name = collections.defaultdict(set)
    for root, a in agents.items():
        for nk in a["nameKeys"]:
            by_name[nk].add(root)
    # `place` (field:book:<canonicalKey>:zotero:<name key>, b) settles a Zotero
    # credit that the name join can't (several agents carry the name): b is a
    # key of the agent to credit, or empty to leave the book deliberately
    # uncredited under that name.
    # Two `place` rows for one credit that name different agents conflict: the
    # credit is left unplaced (and so still ambiguous) and reported, rather
    # than given to whichever row came last.
    placed, place_conflicts = {}, set()
    def place(k, root, d):
        if k in placed and placed[k][0] != root:
            place_conflicts.add(k)
            review.append({"issue": "conflicting-place", "key": d["a"],
                           "detail": f"place {d['a']}: {placed[k][1]['b'] or '(nobody)'} "
                                     f"vs {d['b'] or '(nobody)'}"})
        else:
            placed[k] = (root, d)
    for d in decisions:
        if d["action"] != "place":
            continue
        parts = d["a"].split(":")
        if len(parts) != 5 or parts[0] != "field" or parts[1] != "book" or parts[3] != "zotero":
            review.append({"issue": "bad-decision-key", "key": d["a"],
                           "detail": "place takes a field:book:<canonicalKey>:zotero:<name key> key"})
            continue
        if not d["b"]:
            place((parts[2], parts[4]), None, d)
            continue
        r = decision_root(d["b"], d)
        if r is not None:
            place((parts[2], parts[4]), uf.find(r), d)
    for k in place_conflicts:
        placed.pop(k, None)
    used_places = set()

    zstats = collections.Counter()
    for z in read(f"{D}/zotero-creators.csv"):
        if z["canonicalKey"] in marc_books:
            continue
        if z["fieldMode"] == "1" or not z["firstName"]:
            nk = fold(z["lastName"])
        else:
            first, _ = split_dates(z["firstName"])
            nk = fold(f"{z['lastName']} {first}")
        cands = by_name.get(nk, set())
        how, taken = "name", ""
        if (z["canonicalKey"], nk) in placed:
            used_places.add((z["canonicalKey"], nk))
            root, d = placed[(z["canonicalKey"], nk)]
            if root is None:
                zstats["uncredited by decision"] += 1
                continue
            cands = {root}
            how, taken = "decision", decision_text(d)
            zstats["placed"] += 1
        elif len(cands) != 1:
            zstats["unmatched" if not cands else "ambiguous"] += 1
            if cands:
                review.append({"issue": "ambiguous-zotero", "key": f"name:{nk}",
                               "detail": f"{z['canonicalKey']}: {len(cands)} candidate agents"})
            continue
        else:
            zstats["matched"] += 1
        a = agents[next(iter(cands))]
        term = ZOTERO_ROLES.get(z["creatorType"], "")
        code = RELATORS.get(term, "")
        rows[("book", z["canonicalKey"], "zotero", nk, a["agentKey"])] = {
            "source": "book", "canonicalKey": z["canonicalKey"], "tag": "zotero",
            "name": nk, "agentKey": a["agentKey"], "agentUri": a["agentUri"], "label": a["label"],
            "wikidata": a["wikidata"],
            "primary": "y" if z["creatorType"] in ZOTERO_PRIMARY else "",
            "roleUri": f"http://id.loc.gov/vocabulary/relators/{code}" if code else "",
            "roleTerm": term, "matchedBy": how, "decisions": taken}

    for (key, nk), (_r, d) in placed.items():
        if (key, nk) not in used_places:
            review.append({"issue": "stale-decision", "key": d["a"],
                           "detail": f"place {d['a']} {d['b']}: no Zotero-only credit with that name"})

    write(f"{D}/agents.csv", ["source", "canonicalKey", "tag", "position", "name", "agentKey", "agentUri",
                              "label", "wikidata", "primary", "roleUri", "roleTerm",
                              "matchedBy", "decisions"],
          sorted(rows.values(), key=lambda r: (r["source"], r["canonicalKey"], r["tag"],
                                               int(r.get("position") or 0), r["name"], r["agentKey"])))
    write(f"{D}/authority.csv", ["agentKey", "agentUri", "label", "lcId", "viaf", "isni",
                                 "wikidata", "wikidataMatchedOn", "wikidataFound", "works", "occurrences",
                                 "headings", "distinctFrom"],
          sorted(agents.values(), key=lambda a: a["agentKey"]))
    seen = set()
    review = [r for r in review if not (tuple(r.values()) in seen or seen.add(tuple(r.values())))]
    write(f"{D}/review.csv", ["issue", "key", "detail"], sorted(review, key=lambda r: (r["issue"], r["key"])))
    print(f"{len(occ)} occurrences -> {len(agents)} agents; "
          f"{sum(1 for a in agents.values() if a['viaf'])} with VIAF, "
          f"{sum(1 for a in agents.values() if a['lcId'] and not a['viaf'])} LC-only, "
          f"{sum(1 for a in agents.values() if a['wikidata'])} with Wikidata; "
          f"Zotero fallback {dict(zstats)}; {len(review)} review rows", file=sys.stderr)


if __name__ == "__main__":
    main()
