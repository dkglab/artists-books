#!/usr/bin/env python3
"""Dedup the three Zotero libraries into canonical lists (issue #82).

Run this again (`make -C sources artists-books.csv`) after changing one of the
hand-owned overlays described below. The three libraries themselves are frozen (see
`sources/zotero/README.md`), so the result is committed as authoritative data:

    sources/artists-books.csv   -- one row per canonical artists' book
    sources/reference-works.csv -- one row per canonical reference work

Each row carries the **canonical key** (chosen by precedence lib 3 > lib 2 > lib 1,
see `sources/README.md` "Canonical key scheme"), the **source keys** of every
library record that deduplicated into it (as `libN:KEY` tokens), and a **held**
flag (true when a member is one of Sloane's physical holdings -- lib 1's
`Artists' Books Collection`).

Two reconciliation signals, in order of authority:

  1. owl:sameAs  -- the DB already records 10,677 explicit same-work links
     (mostly lib 3 -> lib 2, plus a few lib 1 -> lib 3). Authoritative: union
     these directly. This alone clusters lib 2 <-> lib 3.
  2. fuzzy       -- lib 1 records carry almost no sameAs (only 7 of the 1,341
     ABC books), so the residual lib-1 singletons are attached to their lib-2/
     lib-3 twin bibliographically, reusing match.py's ISBN / exact-title /
     author+year signals. Every fuzzy attach is written to the review CSV, and
     the hand-owned decisions overlay (artists-books-dedup-decisions.csv) gates
     it: a lib-1 key marked 'no' or 'unsure' is left as its own canonical node.

Between them run the exact ISBN / OCLC / title+author signals. An identifier
joins two clusters only if their titles agree (#262), since Zotero sometimes
gives a book a sibling title's ISBN. A second hand-owned overlay
(artists-books-split-decisions.csv) overrides that check with 'same', or keeps
two records apart against every signal, sameAs included, with 'no'/'unsure'.

`zotero.sqlite` itself is a frozen historical record and is never edited. Where
a Zotero value is wrong (most often an ISBN that belongs to another book, #264),
the hand-owned overlay `sources/zotero/corrections.csv` replaces it as the record
is read, so the dedup signals, the canonical lists and everything built from them
see the corrected value. Each row names a source record and field, the value
Zotero has (`was`, checked, so a row can't silently apply to a changed record)
and the value to use instead (empty to drop it).

Reads `zotero.sqlite` directly, with no intermediate export CSVs.
"""
import argparse
import csv
import os
import sqlite3
import sys
from collections import defaultdict

from rapidfuzz import fuzz, process

from match import (
    CORROB_AUTHOR,
    CORROB_TITLE_FLOOR,
    FUZZY_FLOOR,
    REVIEW_BELOW,
    TOPN,
    agreement_score,
    isbn_set,
    norm_author,
    norm_title,
    oclc_set_from_extra,
    year_of,
)

# Zotero group library ids -> our libraryID (users/* targets are an unrelated
# external account, not our lib 1 owner, so they don't resolve to an in-DB node).
GROUP_TO_LIB = {"262987": 2, "2352415": 3}

# AB / RW collection scope, keyed by libraryID (see sources/zotero/README.md
# "Main book collections"). lib-3 ABCI is only ~88% inside "Artists' books", so
# both lib-3 collections are unioned; lib-2 ABCI is a subset of Master list.
AB_COLLECTIONS = {
    1: ["Artists' Books Collection"],
    2: ["Master list of artists' books with or without citations", "ABCI"],
    3: ["Artists' books", "ABCI"],
}
HELD_COLLECTION = ("Artists' Books Collection", 1)  # membership => a Sloane holding
REF_COLLECTION = ("Reference resources", 3)          # the reference-work scope (lib 3)

# ~63 lib-3 books carry a "Cited:" note but sit in no collection, so the
# collection scope alone misses them -- yet they are cited artists' books, and
# under #82 every cited book must be a first-class node (or its citation has
# nothing to attach to). Union note-bearing lib-3 records into the AB scope.
CITED_NOTE_INCLUDE = (
    "i.libraryID = 3 AND EXISTS (SELECT 1 FROM itemNotes n "
    "WHERE n.parentItemID = i.itemID AND n.note LIKE '%Cited%')"
)

# Output field set: canonical record's bibliographic fields, after the provenance
# columns. Matches the Zotero field names that the rules (rules/*.ttl) read.
FIELD_COLS = [
    "title", "date", "publisher", "place", "ISBN", "ISSN", "language",
    "numPages", "edition", "series", "seriesNumber", "callNumber", "url",
    "extra", "shortTitle", "creators",
]
OUT_COLS = ["canonicalKey", "canonicalLib", "held", "sourceKeys"] + FIELD_COLS
# Fields the corrections overlay may change. The creator authority reads creators from
# zotero.sqlite on its own, so sources/creators/mine.py applies those rows too.
CORRECTABLE = FIELD_COLS


# --------------------------------------------------------------------------- #
# Union-Find over (libraryID, itemKey) nodes
# --------------------------------------------------------------------------- #
class UnionFind:
    """Union-find with cannot-link constraints (#262).

    `cannot` holds node pairs a person said must never share a cluster (a 'no' or
    'unsure' in the split decisions overlay). union() refuses (returns False) any
    merge that would join such a pair, whatever signal asks for it -- sameAs, a
    shared identifier, title+author or fuzzy.

    `refused` holds the pairs an identifier union was refused on their titles. That
    is the machine's judgement, not a person's, so it only stops a later identifier
    union joining the same two clusters through a third record; a hand 'same' and
    every other signal still pass it (union(..., identifier=True) checks it)."""

    def __init__(self):
        self.parent = {}
        self.members = {}
        self.cannot = []
        self.refused = []
        self.logged = set()  # identifier refusals already written to the review
        self.same_merged = 0  # identifier unions a hand 'same' made
        self.same_blocked = set()  # cluster pairs whose 'same' a 'no'/'unsure' held apart
        self.warnings = []  # rows of the warnings sheet (#269)

    def warn(self, kind, nodes, message):
        """Print a warning, and keep it for the warnings sheet."""
        print(f"  {message}", file=sys.stderr)
        self.warnings.append({"kind": kind, "records": "; ".join(map(node_token, nodes)),
                              "message": message})

    def find(self, x):
        if x not in self.parent:
            self.parent[x] = x
            self.members[x] = {x}
        root = x
        while self.parent[root] != root:
            root = self.parent[root]
        while self.parent[x] != root:  # path compression
            self.parent[x], x = root, self.parent[x]
        return root

    def component(self, x):
        return self.members[self.find(x)]

    def spans(self, pairs, a, b):
        """True if some (x, y) in pairs has one end in a's cluster, one in b's."""
        ra, rb = self.find(a), self.find(b)
        for x, y in pairs:
            if {self.find(x), self.find(y)} == {ra, rb}:
                return True
        return False

    def union(self, a, b, identifier=False):
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return True
        if self.spans(self.cannot, a, b):
            return False
        if identifier and self.spans(self.refused, a, b):
            return False
        self.parent[ra] = rb
        self.members[rb] |= self.members.pop(ra)
        return True


# --------------------------------------------------------------------------- #
# Loading from zotero.sqlite
# --------------------------------------------------------------------------- #
def _scope_predicate(collections_by_lib):
    """SQL EXISTS clause selecting book items in the given per-library collections."""
    clauses = []
    for lib, names in collections_by_lib.items():
        quoted = ", ".join("'" + n.replace("'", "''") + "'" for n in names)
        clauses.append(f"(c.libraryID = {lib} AND c.collectionName IN ({quoted}))")
    return " OR ".join(clauses)


def load_scope(conn, collections_by_lib, exclude=None, extra_include=None,
               corrections=None):
    """Return {(lib, key): record dict} for book items in scope.

    `corrections` is the overlay from load_corrections(); each row for a record
    in scope replaces its field before any signal is computed from it, and is
    marked used (or stale, if Zotero's value is no longer the row's `was`).

    `exclude` is an optional (collectionName, libraryID) whose members are dropped
    (used to keep the reference works out of the artists'-book set).
    `extra_include` is an optional raw-SQL boolean OR'd with the collection scope
    (used to fold in note-bearing lib-3 records that sit in no collection).
    """
    include = _scope_predicate(collections_by_lib)
    extra_sql = f"OR ({extra_include})" if extra_include else ""
    exclude_sql = ""
    if exclude:
        name, lib = exclude
        exclude_sql = f"""
          AND NOT EXISTS (SELECT 1 FROM collectionItems ci JOIN collections c USING(collectionID)
                          WHERE ci.itemID = i.itemID
                            AND c.libraryID = {lib}
                            AND c.collectionName = '{name.replace("'", "''")}')"""
    pivots = ",\n            ".join(
        f"MAX(CASE WHEN f.fieldName = '{fn}' THEN idv.value END) AS \"{fn}\""
        for fn in FIELD_COLS if fn != "creators"
    )
    sql = f"""
        SELECT
            i.libraryID AS libraryID,
            i.key AS itemKey,
            {pivots},
            (
                SELECT GROUP_CONCAT(name, '; ') FROM (
                    SELECT TRIM(REPLACE(REPLACE(REPLACE(
                             CASE
                               WHEN cr.fieldMode = 1  THEN cr.lastName
                               WHEN cr.firstName = '' THEN cr.lastName
                               WHEN cr.lastName = ''  THEN cr.firstName
                               ELSE cr.firstName || ' ' || cr.lastName
                             END, '|', ''), '  ', ' '), '  ', ' ')) AS name
                    FROM itemCreators ic
                    JOIN creators cr ON cr.creatorID = ic.creatorID
                    WHERE ic.itemID = i.itemID
                    ORDER BY ic.orderIndex
                )
            ) AS creators
        FROM items i
        JOIN itemTypes it ON it.itemTypeID = i.itemTypeID
        LEFT JOIN itemData id ON id.itemID = i.itemID
        LEFT JOIN fieldsCombined f ON f.fieldID = id.fieldID
        LEFT JOIN itemDataValues idv ON idv.valueID = id.valueID
        WHERE it.typeName NOT IN ('attachment', 'note', 'annotation')
          AND (EXISTS (SELECT 1 FROM collectionItems ci JOIN collections c USING(collectionID)
                       WHERE ci.itemID = i.itemID AND ({include}))
               {extra_sql}){exclude_sql}
        GROUP BY i.itemID
    """
    records = {}
    for row in conn.execute(sql):
        r = dict(row)
        node = (r["libraryID"], r["itemKey"])
        for c in (corrections or {}).get(node, ()):
            have = r.get(c["field"]) or ""
            if have != c["was"]:
                c["status"] = "stale"
                print(f"  correction {c['sourceKey']} {c['field']} not applied: Zotero has "
                      f"{have!r}, the row expects {c['was']!r}", file=sys.stderr)
            else:
                r[c["field"]] = c["value"]
                c["status"] = "applied"
        r["ntitle"] = norm_title(r.get("title") or "")
        r["isbns"] = isbn_set(r.get("ISBN") or "")
        r["oclcs"] = oclc_set_from_extra(r.get("extra") or "")
        r["author"] = norm_author((r.get("creators") or "").split(";")[0])
        r["year"] = year_of(r.get("date") or "")
        records[node] = r
    return records


def load_sameas(conn):
    """Yield (from_node, to_node) for every owl:sameAs edge resolvable to two nodes."""
    item_node = {
        iid: (lib, key)
        for iid, lib, key in conn.execute("SELECT itemID, libraryID, key FROM items")
    }
    edges = []
    for iid, obj in conn.execute(
        "SELECT itemID, object FROM itemRelations r "
        "JOIN relationPredicates p USING(predicateID) WHERE p.predicate = 'owl:sameAs'"
    ):
        src = item_node.get(iid)
        if not src or "/items/" not in obj:
            continue
        head, key = obj.rsplit("/items/", 1)
        gid = head.rsplit("/groups/", 1)[-1] if "/groups/" in head else None
        lib = GROUP_TO_LIB.get(gid)
        if lib is None:  # users/* target (external), unresolvable to our libraries
            continue
        edges.append((src, (lib, key)))
    return edges


def load_decisions(path):
    """Load the hand-owned review-decisions overlay, keyed by lib1Key.

    Returns {lib1Key: (decision, twin, twinCluster)} for rows carrying a recorded
    decision ('same' / 'no' / 'unsure'), where twin is the `twin` column, the record
    the decision was made against as `twinLib:twinKey`, and twinCluster the records
    that were one work with it then (twin_cluster). Blank/unreviewed rows -- and
    a missing or unspecified file -- yield no override, so every fuzzy attach
    auto-merges as before. A decision is about one pairing, and the pairing can
    change (a record edited in Zotero, a split decision moving the lib-1 book out
    of an identifier cluster, #262), so fuzzy_residual applies it only while the
    matcher still picks that twin.
    """
    decisions = {}
    if not path:
        return decisions
    try:
        fh = open(path, newline="")
    except FileNotFoundError:
        print(f"  no decisions overlay at {path}; every fuzzy attach auto-merges",
              file=sys.stderr)
        return decisions
    with fh:
        for r in csv.DictReader(fh):
            d = (r.get("decision") or "").strip().lower()
            if d:
                decisions[r["lib1Key"]] = (d, (r.get("twin") or "").strip(),
                                           (r.get("twinCluster") or "").strip())
    return decisions


def load_corrections(path):
    """Load the hand-owned Zotero corrections overlay (sources/zotero/corrections.csv).

    Each row is `sourceKey` (`libN:KEY`), `field` (a FIELD_COLS name),
    `was` (Zotero's value, exactly; creators as `First Last; First Last`), `value`
    (the value to use; empty drops it) and `note`. Returns {node: [row dict]}; a missing file is no
    corrections. Two rows for one record's field are refused."""
    corrections = defaultdict(list)
    if not path:
        return corrections
    try:
        fh = open(path, newline="", encoding="utf-8")
    except FileNotFoundError:
        return corrections
    seen = set()
    with fh:
        for r in csv.DictReader(fh):
            field = (r.get("field") or "").strip()
            if field not in CORRECTABLE:
                sys.exit(f"{path}: {r.get('sourceKey')}: field {field!r} can't be corrected "
                         f"here (one of {', '.join(CORRECTABLE)})")
            node = parse_node(r["sourceKey"])
            if (node, field) in seen:
                sys.exit(f"{path}: two rows correct {r['sourceKey']} {field}")
            seen.add((node, field))
            corrections[node].append({"sourceKey": r["sourceKey"].strip(), "field": field,
                                      "was": r.get("was") or "", "value": r.get("value") or "",
                                      "status": None})
    return corrections


def report_corrections(corrections):
    rows = [c for cs in corrections.values() for c in cs]
    if not rows:
        return
    applied = sum(c["status"] == "applied" for c in rows)
    stale = sum(c["status"] == "stale" for c in rows)
    for c in rows:
        if c["status"] is None:
            print(f"  correction {c['sourceKey']} {c['field']} not applied: the record is "
                  f"in neither scope", file=sys.stderr)
    print(f"  Zotero corrections: {applied} applied, {stale} stale, "
          f"{len(rows) - applied - stale} unused", file=sys.stderr)


def parse_node(token):
    """'3:WUACA34S' (a sourceKeys token) -> (3, 'WUACA34S')."""
    lib, key = token.strip().split(":", 1)
    return int(lib), key.strip()


def load_split_decisions(path):
    """Load the hand-owned shared-identifier overlay (#262), keyed by node pair.

    Each row names two source keys (`keyA`, `keyB`, as `libN:KEY`) and a
    `decision`: 'same' merges their clusters even though their titles differ;
    'no' (distinct works) or 'unsure' keeps them apart, against every signal.
    Returns {frozenset({nodeA, nodeB}): decision}; blank rows and a missing file
    yield nothing, so every identifier union falls back to the title check."""
    decisions = {}
    if not path:
        return decisions
    try:
        fh = open(path, newline="")
    except FileNotFoundError:
        print(f"  no split decisions at {path}; identifier unions use the title check alone",
              file=sys.stderr)
        return decisions
    with fh:
        for r in csv.DictReader(fh):
            d = (r.get("decision") or "").strip().lower()
            if d:
                decisions[frozenset((parse_node(r["keyA"]), parse_node(r["keyB"])))] = d
    return decisions


# --------------------------------------------------------------------------- #
# Clustering
# --------------------------------------------------------------------------- #
TITLE_MIN = 6        # min normalized-title length to trust a title+author merge
ISBN_MAX_BUCKET = 25  # an identifier shared by more nodes than this is junk, skip


def union_by_signal(uf, records, keys_of, max_bucket=None):
    """Union every node that shares a key produced by keys_of(record).

    Applied globally across all three libraries after the sameAs pass, this is
    the high-precision dedup that sameAs misses -- e.g. two lib-2 records of one
    work where only one carries the lib-3 sameAs, but both share the ISBN. A
    bucket larger than max_bucket is skipped (a junk identifier, not a work) and
    reported. Returns the list of skipped (key, size) pairs.
    """
    buckets = defaultdict(list)
    for n, rec in records.items():
        for k in keys_of(rec):
            buckets[k].append(n)
    skipped = []
    for k, nodes in buckets.items():
        if max_bucket is not None and len(nodes) > max_bucket:
            skipped.append((k, len(nodes)))
            continue
        for m in nodes[1:]:
            uf.union(nodes[0], m)
    return skipped


# Two clusters that share an ISBN or OCLC number but whose titles score below this
# (rapidfuzz token_set_ratio, best pair across the two clusters) are not merged
# (#262). A wrong ISBN in Zotero is usually a sibling title from the same artist
# or press, and nothing else stops it collapsing two works into one. When this was
# set, every refused pair scored under 57 and every merged one over 85; a subtitle,
# a "Name : title" form or a title inside a longer one scores 100.
ID_TITLE_FLOOR = 60


def precedence(n):
    """Canonical precedence: lib 3 > lib 2 > lib 1, then lowest key."""
    return (-n[0], n[1])


def node_token(n):
    return f"{n[0]}:{n[1]}"


def union_by_identifier(uf, records, keys_of, label, splits, review, max_bucket):
    """union_by_signal for an identifier, with a title check on each merge (#262).

    Within a bucket, each node joins the first earlier cluster it is compatible
    with (see _id_verdict), trying first the clusters a hand 'same' pairs it
    with, and then every other earlier cluster a hand 'same' pairs it with. If
    it joins none, every earlier cluster it is not compatible with
    is recorded in uf.refused, so no later identifier joins the two through a third
    record. Each refused (or 'same'-forced) pair of clusters goes to the review."""
    buckets = defaultdict(list)
    for n, rec in records.items():
        for k in keys_of(rec):
            buckets[k].append(n)
    skipped = []
    for k in sorted(buckets):
        nodes = sorted(buckets[k], key=precedence)
        if len(nodes) > max_bucket:
            skipped.append((k, len(nodes)))
            continue
        for i, n in enumerate(nodes):
            earlier = []  # one node per distinct earlier cluster, in precedence order
            for m in nodes[:i]:
                if uf.find(m) not in {uf.find(x) for x in earlier}:
                    earlier.append(m)
            if any(uf.find(m) == uf.find(n) for m in earlier):
                continue
            verdicts = [(m, _id_verdict(uf, records, m, n, splits)) for m in earlier]
            # A hand 'same' goes first, so a title-compatible earlier cluster
            # can't take n before the cluster a person paired it with.
            verdicts.sort(key=lambda v: v[1][2] != "same")
            joined = False
            for m, (ok, sim, decision) in verdicts:
                if joined:
                    # n has joined a cluster; a further hand 'same' still applies,
                    # weighed again against the cluster n is now in.
                    if decision == "same":
                        _apply_same(uf, records, m, n, label, k, splits, review)
                    continue
                if ok:
                    if decision == "same" or (sim is not None and sim < ID_TITLE_FLOOR):
                        _log_pair(uf, records, m, n, label, k, sim, decision, review)
                    _union_on_id(uf, m, n, decision)
                    joined = True
            if not joined:
                for m, (ok, sim, decision) in verdicts:
                    _log_pair(uf, records, m, n, label, k, sim, decision, review)
                    if decision == "same":
                        _warn_unapplied(uf, m, n, label, k)
                    if not uf.spans(uf.cannot, m, n) and not uf.spans(uf.refused, m, n):
                        uf.refused.append((m, n))
    return skipped


def _apply_same(uf, records, m, n, label, ident, splits, review):
    """Apply a hand 'same' between m and n after n has already joined a cluster."""
    if uf.find(m) == uf.find(n):
        return
    ok, sim, decision = _id_verdict(uf, records, m, n, splits)
    _log_pair(uf, records, m, n, label, ident, sim, decision, review)
    if ok:
        _union_on_id(uf, m, n, decision)
    else:
        _warn_unapplied(uf, m, n, label, ident)


def _union_on_id(uf, m, n, decision):
    merged = uf.find(m) != uf.find(n) and uf.union(m, n)  # _id_verdict weighed both constraint lists
    if merged and decision == "same":
        uf.same_merged += 1


def _warn_unapplied(uf, m, n, label, ident):
    pair = frozenset((min(uf.component(m), key=precedence),
                      min(uf.component(n), key=precedence)))
    if pair in uf.same_blocked:  # the same pair again, on another identifier
        return
    uf.same_blocked.add(pair)
    uf.warn("same-not-applied", (m, n),
            f"'same' decision not applied ({label} {ident}): {node_token(m)} / "
            f"{node_token(n)} are held apart by a 'no' or 'unsure' decision")


def _cluster_titles(uf, records, n):
    return {records[x]["ntitle"] for x in uf.component(n) if x in records and records[x]["ntitle"]}


def _id_verdict(uf, records, m, n, splits):
    """May m's and n's clusters merge on a shared identifier? -> (ok, sim, decision)

    A hand 'no'/'unsure' (already in uf.cannot) wins over everything; a hand 'same'
    wins over the title check and over an earlier title refusal (uf.refused);
    failing both, the clusters must not have been refused already, and the best
    title similarity across them must reach ID_TITLE_FLOOR. An untitled cluster carries no evidence
    against the identifier (sim None)."""
    decision = next((d for p, d in splits.items() if uf.spans([tuple(p)], m, n)), "")
    ta, tb = _cluster_titles(uf, records, m), _cluster_titles(uf, records, n)
    sim = max(fuzz.token_set_ratio(x, y) for x in ta for y in tb) if ta and tb else None
    if uf.spans(uf.cannot, m, n):
        return False, sim, decision
    if decision == "same":
        return True, sim, decision
    if uf.spans(uf.refused, m, n):
        return False, sim, decision
    return sim is None or sim >= ID_TITLE_FLOOR, sim, decision


def _log_pair(uf, records, m, n, label, ident, sim, decision, review):
    ra = min(uf.component(m), key=precedence)
    rb = min(uf.component(n), key=precedence)
    pair = frozenset((ra, rb))
    if pair in uf.logged:
        return
    uf.logged.add(pair)
    review.append({
        "keyA": node_token(ra), "titleA": records[ra].get("title") or "",
        "keyB": node_token(rb), "titleB": records[rb].get("title") or "",
        "identifier": f"{label} {ident}",
        "similarity": "" if sim is None else f"{sim:.0f}",
        "decision": decision,
    })


def title_author_key(rec):
    """Merge key for the no-ISBN case: exact normalized title + author + year.

    Author keeps identical generic titles by different authors apart; **year**
    keeps distinct editions of one work apart (e.g. the 1980..2016 editions of
    Tom Phillips' *A Humument*, or Moeglin-Delcroix 1985 vs 2012). Editions still
    collapse when an authoritative ISBN or sameAs links them; this pass just
    won't collapse them on bibliographic near-identity alone -- the safe default
    for a frozen canonical set, where a wrong merge is harder to undo than a
    missed one. All three parts must be present."""
    if rec["author"] and rec["year"] and len(rec["ntitle"]) >= TITLE_MIN:
        return [(rec["ntitle"], rec["author"], rec["year"])]
    return []


BLOCK_DECISIONS = {"no", "unsure"}  # human says distinct / unconfirmed -> don't merge
SPLIT_BLOCKED = "split"  # fuzzy attach refused by a split-decisions 'no'/'unsure'
STALE = "stale"  # a decision recorded against another twin: held apart until re-reviewed


def twin_cluster(uf, twin):
    """The group-library records that are one work with a twin, as `libN:KEY; ...`.
    Lib-1 records are left out, since the fuzzy pass itself adds those."""
    return "; ".join(node_token(n) for n in sorted(uf.component(twin), key=precedence)
                     if n[0] != 1)


def fuzzy_residual(uf, records, review, decisions):
    """Attach lib-1 nodes still in a lib-1-only cluster to a group twin by fuzzy
    title (author+year re-ranked). The exact signals (sameAs/ISBN/OCLC/title+
    author) already ran globally, so only near-miss titles reach here -- exactly
    the uncertain candidates worth a human's review.

    The decisions overlay gates the merge: a lib-1 key marked 'no' (distinct
    work) or 'unsure' (unconfirmed) is recorded as a candidate but NOT unioned,
    so it stays its own canonical node -- consistent with the frozen set's safe
    default that a wrong merge is harder to undo than a missed one. 'same' and
    unreviewed keys attach as before. A decision whose recorded twin is not the
    candidate the matcher picks now is stale: it is not applied, and the book is
    held apart (as 'unsure' would) until a person reviews the new pairing.

    A split or merge can also change which work the same twin belongs to (#269). A
    'no' made while the twin was wrongly merged into another work may be wrong once
    it is split off. So a 'no' or 'unsure' whose twin's cluster has changed is
    reported. It still holds the book apart. A 'same' isn't checked, since the book
    is still the twin's, whatever else the twin is merged with."""
    group_nodes = [n for n in records if n[0] in (2, 3)]
    group_recs = [records[n] for n in group_nodes]
    title_choices = [rec["ntitle"] for rec in group_recs]  # index-aligned
    cluster_has_group = {uf.find(n) for n in records if n[0] in (2, 3)}

    for n in [x for x in records if x[0] == 1]:
        if uf.find(n) in cluster_has_group:
            continue
        abc = records[n]
        cand, conf = _fuzzy(abc, group_nodes, group_recs, title_choices)
        if cand is None:
            continue
        decision, twin, recorded = decisions.get(n[1], ("", "", ""))
        cluster = twin_cluster(uf, cand)
        if decision and twin != node_token(cand):
            uf.warn("twin-changed", (n, cand),
                    f"decision {decision!r} for lib-1 {n[1]} was made against twin "
                    f"{twin or '(none recorded)'}, but the matcher now picks "
                    f"{node_token(cand)}; held apart until re-reviewed")
            decision = STALE
        elif decision in BLOCK_DECISIONS and recorded != cluster:
            uf.warn("twin-cluster-changed", (n, cand),
                    f"decision {decision!r} for lib-1 {n[1]} was made when its twin's work was "
                    f"{recorded or '(none recorded)'}, but it is now {cluster}; still held "
                    f"apart: review it again, and set its twinCluster to the new value")
        if decision not in BLOCK_DECISIONS | {STALE} and not uf.union(n, cand):
            decision = SPLIT_BLOCKED  # a hand split decision keeps the two apart
        review.append({
            "lib1Key": n[1], "twinKey": cand[1], "twinLib": cand[0], "twinCluster": cluster,
            "method": "fuzzy", "confidence": f"{conf:.3f}",
            "review": "yes" if conf < REVIEW_BELOW else "",
            "lib1Title": abc.get("title") or "", "twinTitle": records[cand].get("title") or "",
            "decision": decision,  # dropped by write_csv (not a review column); read by summarize
        })


def _fuzzy(abc, group_nodes, group_recs, title_choices):
    """Best title candidate re-ranked by author/year (mirrors match.py.fuzzy_match)."""
    if not abc["ntitle"]:
        return None, 0.0
    hits = process.extract(abc["ntitle"], title_choices, scorer=fuzz.token_sort_ratio, limit=TOPN)
    best, best_conf = None, 0.0
    for _choice, score, idx in hits:
        cand = group_recs[idx]
        title_sim = score / 100.0
        author, year = agreement_score(abc, cand)
        corroborated = author is not None and author >= CORROB_AUTHOR and year == 1.0
        if not (title_sim >= FUZZY_FLOOR or (corroborated and title_sim >= CORROB_TITLE_FLOOR)):
            continue
        conf = title_sim
        if author is not None and author >= 0.80:
            conf = min(0.99, conf + 0.04)
        if year == 1.0:
            conf = min(0.99, conf + 0.03)
        elif year == 0.0:
            conf -= 0.10
        if conf > best_conf:
            best, best_conf = group_nodes[idx], conf
    if best is None:
        return None, 0.0
    return best, round(best_conf, 3)


def build_clusters(uf, records, provenance):
    """root -> {'members': [nodes with records], 'sourceKeys': [libN:KEY, ...]}"""
    clusters = defaultdict(lambda: {"members": [], "allnodes": set()})
    for n in records:
        clusters[uf.find(n)]["members"].append(n)
        clusters[uf.find(n)]["allnodes"].add(n)
    # Fold in sameAs neighbours (even out-of-scope) as provenance-only source keys.
    # An in-scope neighbour is a record and already sits in its own cluster: when a
    # split decision kept the two apart, it must not be listed in both (#262).
    # sourceKeys maps each token to one canonical row (freeze_citations.py,
    # rekey_held.py), so an out-of-scope neighbour linked to records in several
    # clusters goes only where a person placed it: a 'no' row pairing it with a
    # record rules out that record's cluster. Left with more than one, it is kept
    # out of every row, since nothing says which work it is.
    claims = defaultdict(set)
    for n in records:
        for nb in provenance.get(n, ()):
            if nb not in records:
                claims[nb].add(n)
    for nb in sorted(claims, key=precedence):
        roots = {uf.find(n) for n in claims[nb]}
        linked = len(roots)
        if linked > 1:
            ruled_out = {uf.find(y) for x, y in uf.cannot if x == nb and y in records}
            ruled_out |= {uf.find(x) for x, y in uf.cannot if y == nb and x in records}
            roots -= ruled_out
        if len(roots) != 1:
            linking = sorted(claims[nb], key=precedence)
            uf.warn("sameas-neighbour-left-out", (nb, *linking),
                    f"sameAs neighbour {node_token(nb)} links records in {linked} "
                    f"clusters and is left out of all of them: add a 'no' split decision "
                    f"pairing it with {', '.join(map(node_token, linking))} "
                    f"for each work it is not")
            continue
        clusters[roots.pop()]["allnodes"].add(nb)
    return clusters


def canonical_row(members, allnodes, records):
    """Pick the canonical member (lib 3 > lib 2 > lib 1; lowest key breaks ties)
    and build its output row."""
    canon = min(members, key=lambda n: (-n[0], n[1]))  # highest lib, then lowest key
    lib, key = canon
    held = "true" if any(m[0] == 1 for m in members) else ""
    source_keys = "; ".join(f"{l}:{k}" for l, k in sorted(allnodes, key=lambda n: (-n[0], n[1])))
    rec = records[canon]
    row = {"canonicalKey": key, "canonicalLib": lib, "held": held, "sourceKeys": source_keys}
    for fn in FIELD_COLS:
        row[fn] = rec.get(fn) or ""
    return row


# --------------------------------------------------------------------------- #
def dedup(conn, scope_collections, exclude, do_fuzzy, extra_include=None, decisions=None,
          splits=None, corrections=None):
    records = load_scope(conn, scope_collections, exclude=exclude, extra_include=extra_include,
                         corrections=corrections)
    provenance = defaultdict(set)
    uf = UnionFind()
    splits = splits or {}
    # 0. a hand 'no'/'unsure' on a pair of records holds against every signal below.
    uf.cannot = [tuple(sorted(p)) for p, d in splits.items() if d in BLOCK_DECISIONS]
    split_review = []
    # 1. sameAs -- authoritative, DB-recorded same-work links (mostly lib3<->lib2).
    # Edges go in a fixed order (by precedence, not the database's row order), so
    # when a 'no' cuts a chain of sameAs links the same edge is refused every run;
    # each refused edge is reported, and a further 'no' row says which side a
    # record in the middle of the chain belongs to.
    edges = {tuple(sorted(e, key=precedence)) for e in load_sameas(conn)}
    for a, b in sorted(edges, key=lambda e: (precedence(e[0]), precedence(e[1]))):
        provenance[a].add(b)
        provenance[b].add(a)
        if a in records and b in records and not uf.union(a, b):  # in-scope <-> in-scope
            uf.warn("sameas-refused", (a, b),
                    f"sameAs {node_token(a)} = {node_token(b)} not followed: a 'no' or "
                    f"'unsure' split decision keeps their clusters apart")
    # 2-4. high-precision bibliographic dedup across all libraries (catches the
    # duplicates sameAs misses, e.g. two lib-2 records of one work).
    skipped = union_by_identifier(uf, records, lambda r: r["isbns"], "ISBN",
                                  splits, split_review, ISBN_MAX_BUCKET)
    skipped += union_by_identifier(uf, records, lambda r: r["oclcs"], "OCLC",
                                   splits, split_review, ISBN_MAX_BUCKET)
    union_by_signal(uf, records, title_author_key)
    union_by_hand(uf, records, splits, split_review)
    for k, size in skipped:
        print(f"  skipped junk identifier {k!r} shared by {size} records", file=sys.stderr)
    for n in records:  # ensure singletons have a root
        uf.find(n)

    # 5. fuzzy residual -- only lib-1 books with no exact twin (uncertain; reviewed).
    review = []
    if do_fuzzy:
        fuzzy_residual(uf, records, review, decisions or {})

    clusters = build_clusters(uf, records, provenance)
    rows = [canonical_row(c["members"], c["allnodes"], records)
            for c in clusters.values() if c["members"]]
    rows.sort(key=lambda r: (r["title"] or "").casefold())
    stats = {"merged": uf.same_merged, "blocked": len(uf.same_blocked),
             "warnings": uf.warnings}
    return rows, review, split_review, stats


def load_same_groups(path):
    """The groups of the shared-OCLC overlay (artists-books-oclc-decisions.csv) that a
    person marked 'same' (#214), as {groupId: [(canonicalKey, keep)]}; see oclc_review.py.

    `keep` is 'yes' on the one book of the group whose key and Zotero details stay. The
    review doesn't say which, so it is filled in by hand."""
    groups = defaultdict(list)
    if path:
        with open(path, newline="") as fh:
            for r in csv.DictReader(fh):
                if (r.get("decision") or "").strip().lower() == "same":
                    groups[r["groupId"]].append(
                        (r["canonicalKey"], (r.get("keep") or "").strip().lower() == "yes"))
    return {g: books for g, books in groups.items() if len(books) > 1}


def merge_same(books, groups, splits):
    """Merge the books that a person marked 'same' in the shared-OCLC review (#214).

    The kept book's row stays as it is, and gets the source keys of the others, and
    `held` if Sloane holds any of them. A group with no kept book is left alone."""
    by_key = row_index(books)
    cannot = [p for p, d in splits.items() if d in BLOCK_DECISIONS]
    gone, waiting, merged = set(), [], 0
    for group, members in groups.items():
        keeps = {key for key, keep in members if keep}
        if not keeps:
            waiting.append(group)
            continue
        missing = [key for key, _ in members if key not in by_key]
        if missing or len(keeps) > 1:
            sys.exit(f"shared-OCLC group {group}: " + (f"{', '.join(missing)} is in no row"
                     if missing else "more than one book is marked keep"))
        kept = by_key[keeps.pop()]
        rows = {id(by_key[key]): by_key[key] for key, _ in members}
        nodes = [{parse_node(t) for t in r["sourceKeys"].split("; ")} for r in rows.values()]
        for pair in cannot:
            if len({i for i, ns in enumerate(nodes) if ns & pair}) > 1:
                sys.exit(f"shared-OCLC group {group} is 'same', but a split decision keeps "
                         f"{' and '.join(sorted(map(node_token, pair)))} apart")
        others = [r for r in rows.values() if r is not kept]
        if not others:
            continue  # an earlier signal already merged them
        kept["sourceKeys"] = join_tokens(kept["canonicalKey"], kept, *others)
        if any(r["held"] for r in others):
            kept["held"] = "true"
        gone |= {id(r) for r in others}
        merged += 1
    print(f"\nshared-OCLC review: {merged} groups merged, {len(gone)} books fewer"
          + (f"; no book marked keep yet in {', '.join(waiting)}" if waiting else ""),
          file=sys.stderr)
    return [b for b in books if id(b) not in gone]


def union_by_hand(uf, records, splits, review):
    """Apply each hand 'same' whose two records share no identifier, or only a refused
    one: two editions with ISBNs of their own that a person counts as one work (#214)."""
    for pair, decision in sorted(splits.items(), key=lambda s: sorted(map(node_token, s[0]))):
        if decision != "same" or not all(n in records for n in pair):
            continue
        m, n = sorted(pair, key=precedence)
        if uf.find(m) == uf.find(n):
            continue
        _log_pair(uf, records, m, n, "by", "hand", None, decision, review)
        if uf.spans(uf.cannot, m, n):
            _warn_unapplied(uf, m, n, "by", "hand")
        else:
            _union_on_id(uf, m, n, decision)


# The cross-track overlay (#113). A blank decision, 'no' and 'unsure' keep both works.
CROSS_DECISIONS = {"", "both", "edition", "reference", "no", "unsure"}


def load_cross_decisions(path):
    """The hand-owned cross-track overlay (cross-track-decisions.csv), as
    [(abKey, rwKey, 'both' | 'edition' | 'reference')]; see cross_track_review.py."""
    out = []
    if path:
        with open(path, newline="") as fh:
            for r in csv.DictReader(fh):
                d = (r.get("decision") or "").strip().lower()
                if d not in CROSS_DECISIONS:
                    sys.exit(f"{path}: unknown decision {d!r} for {r['abKey']}/{r['rwKey']}")
                if d in ("both", "edition", "reference"):
                    out.append((r["abKey"], r["rwKey"], d))
    return out


def row_index(rows):
    """Canonical or merged-away item key -> its row. A canonical key comes first."""
    index = {t.partition(":")[2]: r for r in rows for t in r["sourceKeys"].split("; ")}
    index.update({r["canonicalKey"]: r for r in rows})
    return index


def join_tokens(canonical, *rows):
    """The source keys of several rows, once each: the canonical one, then lib 3, 2, 1."""
    tokens = {t for r in rows for t in r["sourceKeys"].split("; ")}
    return "; ".join(sorted(tokens, key=lambda t: (t[2:] != canonical, -int(t[0]), t[2:])))


def merge_tracks(books, refs, decisions):
    """Apply the cross-track decisions (#113) to the two finished lists; return the books.

    both       the reference work takes the book's canonical key, so that no book's IRI
               or page changes, and each row lists the source keys of the two. If the
               two keys are the same, the work isn't in the Reference resources
               collection, and gets a row there, copied from the book's.
    edition    the book is another edition of the reference work, but stays a book of its
               own. The reference work's row lists its source keys too.
    reference  the book leaves its list, and the reference work gets its source keys.
               If the book was paired with several reference works (two editions), none
               gets them, because a source key belongs to one work.
    """
    by_book, by_ref = row_index(books), row_index(refs)
    for ab, rw, decision in decisions:
        if decision == "both" and ab == rw and ab in by_book and ab not in by_ref:
            by_ref[ab] = dict(by_book[ab], held="")
            refs.append(by_ref[ab])
    refs.sort(key=lambda r: (r["title"] or "").casefold())
    dual, dropped, editions = {}, defaultdict(list), []
    for ab, rw, decision in decisions:
        book, ref = by_book.get(ab), by_ref.get(rw)
        if not book or not ref:
            print(f"  cross-track decision {ab}/{rw} ({decision}) not applied: "
                  f"{ab if not book else rw} is in no row of its list", file=sys.stderr)
        elif decision == "both":
            if ref["canonicalKey"] in dual or any(b is book for b, _ in dual.values()):
                sys.exit(f"cross-track decision {ab}/{rw}: a work can be 'both' with only one other")
            dual[ref["canonicalKey"]] = (book, ref)
        elif decision == "edition":
            editions.append((book, ref))
        elif book["held"]:
            sys.exit(f"cross-track decision {ab}/{rw}: Sloane holds this book, so it can't "
                     f"leave the list of artists' books. Use 'both'.")
        else:
            if not any(ref is r for r in dropped[book["canonicalKey"]]):
                dropped[book["canonicalKey"]].append(ref)
    for book, ref in dual.values():
        if book["canonicalKey"] in dropped:
            sys.exit(f"cross-track decisions: {book['canonicalKey']} is 'both' and 'reference'")
    for key, works in dropped.items():
        if len(works) == 1:
            works[0]["sourceKeys"] = join_tokens(works[0]["canonicalKey"], works[0], by_book[key])
    for book, ref in dual.values():
        book["sourceKeys"] = ref["sourceKeys"] = join_tokens(book["canonicalKey"], book, ref)
        ref["canonicalKey"], ref["canonicalLib"] = book["canonicalKey"], book["canonicalLib"]
    for book, ref in editions:
        if book["canonicalKey"] in dropped or book["canonicalKey"] == ref["canonicalKey"]:
            sys.exit(f"cross-track decisions: {book['canonicalKey']} can't be an 'edition' "
                     f"and also be 'both' or 'reference'")
        ref["sourceKeys"] = join_tokens(ref["canonicalKey"], ref, book)
    print(f"\ncross-track: {len(dual)} works in both lists, {len(dropped)} left the "
          f"artists' books for the reference works", file=sys.stderr)
    return [b for b in books if b["canonicalKey"] not in dropped]


def report_moved(path, rows, marc_dir):
    """Name each MARC record whose work lost source records to another work (#269).

    A split leaves the record with the key it had, though it may be the other half's.
    check_works.py finds a record whose key has left the list, and check_held.py
    Sloane's, but nothing finds a harvested one whose key is still there. It takes the
    list from before this run to see it, so it is reported only by the run that makes
    the split. `path` is that list: call this before it is overwritten."""
    if not marc_dir or not os.path.exists(path):
        return
    now = {r["canonicalKey"]: set(r["sourceKeys"].split("; ")) for r in rows}
    work_of = {token: key for key, tokens in now.items() for token in tokens}
    with open(path, newline="", encoding="utf-8-sig") as fh:
        before = list(csv.DictReader(fh))
    for r in before:
        key = r["canonicalKey"]
        record = os.path.join(marc_dir, f"{key}.xml")
        if key not in now or not os.path.exists(record):
            continue
        lost = [t for t in r["sourceKeys"].split("; ") if work_of.get(t, key) != key]
        if lost:
            print(f"  check {record}: its work no longer includes "
                  + ", ".join(f"{t} (now in {work_of[t]})" for t in lost)
                  + ". If the record is that work's, move it: see \"A split doesn't move "
                  "the MARC\" in sources/README.md", file=sys.stderr)


def write_csv(path, cols, rows):
    with open(path, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def summarize(label, rows, review):
    held = sum(1 for r in rows if r["held"])
    by_lib = defaultdict(int)
    for r in rows:
        by_lib[r["canonicalLib"]] += 1
    print(f"\n{label}: {len(rows)} canonical works "
          f"(canonical lib3={by_lib[3]} lib2={by_lib[2]} lib1={by_lib[1]}; held={held})",
          file=sys.stderr)
    if review:
        by_method = defaultdict(int)
        flagged = blocked = split = stale = 0
        for r in review:
            by_method[r["method"]] += 1
            flagged += r["review"] == "yes"
            blocked += r.get("decision") in BLOCK_DECISIONS
            split += r.get("decision") == SPLIT_BLOCKED
            stale += r.get("decision") == STALE
        methods = " ".join(f"{m}={n}" for m, n in sorted(by_method.items()))
        print(f"  lib-1 fuzzy candidates: {len(review)} ({methods}); "
              f"attached: {len(review) - blocked - split - stale}, blocked by review "
              f"decision: {blocked}, by split decision: {split}, by a stale decision: "
              f"{stale}; flagged for review: {flagged}", file=sys.stderr)


def main():
    ap = argparse.ArgumentParser(description="Dedup the three Zotero libraries (#82).")
    ap.add_argument("--db", required=True, help="sources/zotero/zotero.sqlite")
    ap.add_argument("--out-books", required=True, help="sources/artists-books.csv")
    ap.add_argument("--out-refs", required=True, help="sources/reference-works.csv")
    ap.add_argument("--review", required=True, help="lib-1 attach review CSV (generated)")
    ap.add_argument("--decisions", help="hand-owned review-decisions overlay "
                    "(artists-books-dedup-decisions.csv); optional")
    ap.add_argument("--split-review", required=True,
                    help="identifier unions refused on their titles (generated)")
    ap.add_argument("--warnings", required=True,
                    help="decisions and sameAs links not applied as they stand (generated)")
    ap.add_argument("--books-marc", help="the books' MARC record directory, to report the "
                    "records that a split may have left with the wrong work; optional")
    ap.add_argument("--refs-marc", help="the same for the reference works; optional")
    ap.add_argument("--split-decisions", help="hand-owned shared-identifier overlay "
                    "(artists-books-split-decisions.csv); optional")
    ap.add_argument("--same-decisions", help="hand-owned shared-OCLC overlay "
                    "(artists-books-oclc-decisions.csv); optional")
    ap.add_argument("--cross-decisions", help="hand-owned overlay of works in both lists "
                    "(cross-track-decisions.csv); optional")
    ap.add_argument("--corrections", help="hand-owned Zotero corrections overlay "
                    "(zotero/corrections.csv); optional")
    args = ap.parse_args()

    conn = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row

    decisions = load_decisions(args.decisions)
    splits = load_split_decisions(args.split_decisions)
    corrections = load_corrections(args.corrections)
    books, review, split_review, stats = dedup(
        conn, AB_COLLECTIONS, exclude=REF_COLLECTION, do_fuzzy=True,
        extra_include=CITED_NOTE_INCLUDE, decisions=decisions, splits=splits,
        corrections=corrections)
    refs, _, ref_split_review, ref_stats = dedup(conn, {3: [REF_COLLECTION[0]]}, exclude=None,
                                      do_fuzzy=False, splits=splits, corrections=corrections)

    books = merge_same(books, load_same_groups(args.same_decisions), splits)
    books = merge_tracks(books, refs, load_cross_decisions(args.cross_decisions))

    report_moved(args.out_books, books, args.books_marc)
    report_moved(args.out_refs, refs, args.refs_marc)
    write_csv(args.out_books, OUT_COLS, books)
    write_csv(args.out_refs, OUT_COLS, refs)
    write_csv(args.review,
              ["lib1Key", "twinKey", "twinLib", "method", "confidence", "review",
               "lib1Title", "twinTitle", "twinCluster"], review)
    # One review for both tracks: the decisions overlay is keyed by source keys,
    # so a row decided here applies to whichever track the pair is in.
    for r in split_review:
        r["track"] = "artists-books"
    for r in ref_split_review:
        r["track"] = "reference-works"
    write_csv(args.split_review,
              ["keyA", "titleA", "keyB", "titleB", "identifier", "similarity", "decision",
               "track"], split_review + ref_split_review)
    warnings = [w | {"track": track}
                for track, s in (("artists-books", stats), ("reference-works", ref_stats))
                for w in s["warnings"]]
    write_csv(args.warnings, ["kind", "records", "message", "track"],
              sorted(warnings, key=lambda w: (w["track"], w["kind"], w["records"])))

    summarize("artists-books", books, review)
    summarize_splits(split_review, stats)
    summarize("reference-works", refs, [])
    summarize_splits(ref_split_review, ref_stats)
    report_corrections(corrections)


def summarize_splits(split_review, stats):
    """Count from what the identifier pass did, not from the review rows: a row's
    decision column says what a person asked for, which a 'no' can override."""
    refused = sum(1 for r in split_review if r["decision"] != "same")
    print(f"  identifier unions refused on titles or by decision: {refused}; "
          f"merged by a 'same' decision: {stats['merged']}; "
          f"'same' decisions not applied: {stats['blocked']}", file=sys.stderr)


if __name__ == "__main__":
    main()
