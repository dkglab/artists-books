#!/usr/bin/env python3
"""Harvest full MARC records for the items in a Zotero CSV from Z39.50 servers.

Servers are tried in order (see SERVERS); the first that yields a verified
record for an item wins, so a book UNC does not hold can still be found at a
fallback catalogue.

Strategy (see sources/marc/README.md):
  * Servers     : UNC Innopac first (tcp:afton.lib.unc.edu/INNOPAC), then public
                  fallbacks for what UNC lacks -- the Library of Congress, the
                  K10plus (German) academic union catalogue, LIBRIS (Sweden's
                  national catalogue), Penn State, and the Getty Research
                  Institute, Clark Art Institute, and NYARC art libraries, then
                  the two sources whose records we synthesize rather than fetch --
                  UW-Madison's catalogue JSON and eHive. Most are Z39.50; the Alma
                  art libraries are queried over SRU/CQL (see `protocol`). See
                  SERVERS for connection strings; all yield MARC21 in UTF-8.
  * Search keys : per item, tried in order, first hit wins. Identifier keys are
                  trusted; title keys are verified against the CSV before use.
                    - bib          UNC only,  @attr 1=12 b<digits>   (unique)
                    - oclc         uwmad only, identifiers=<oclc number>
                    - isbn         UNC + LC,   @attr 1=7 <isbn>
                    - title-author @and 1=4 "<title>" 1=1003 "<author>"; on SRU,
                                   alma.title="<title>" and alma.creator="<author>"
                    - title        @attr 1=4 "<title>"; on SRU, also the fallback
                                   for an item with an author, checked by author_ok
                  (OCLC is usable only at uwmad, whose per-record JSON lets a
                  relevance-ranked hit be confirmed against the record's own
                  oclc_ids; no Z39.50/SRU target in the chain indexes it -- #99.)
  * Verify      : a title / title-author hit is kept only when the retrieved
                  record's 245 (and 100/260) agree with the CSV title plus the
                  author surname or the year; otherwise it is rejected (logged to
                  review.tsv). This guards the synthetic-999 join against a
                  coincidental title match being stamped onto the wrong itemKey.
  * Join key    : the CSV's canonical key (row["canonicalKey"], falling back to
                  the legacy row["itemKey"]; see row_key). Each retrieved record is
                  stamped with a synthetic 999 $a <key> $b <value> $c <keytype>
                  $d <server> field -- no content-based join. Since #82/#84 the
                  canonical harvest runs off the deduped lists
                  (sources/artists-books.csv / reference-works.csv) and stamps the
                  *canonical* key in 999 $a, so the queries (queries/) and the
                  rules (rules/) find the work of a record by it.
  * Premerged   : legacy MARC already carrying its 999 $a (e.g. the re-keyed lib-1
                  held records in marc/artists-books-held-marc.xml -- see
                  marc/rekey_held.py) can be supplied with --premerged: those keys
                  are skipped during harvest and the records merged in combine(),
                  so the ~1,340 held books need no re-harvest.
  * Transport   : Z39.50 fetches go through the `zoomfetch` C driver (issue #85),
                  which talks the protocol over YAZ's ZOOM API and frames each
                  record with its job id -- so records can't be misaligned to the
                  wrong query (the old yaz-client scripting reconstructed that by
                  position, the root of the "unalignable" failures). SRU targets
                  still go over HTTP/CQL via sru_search().
  * Politeness  : one serial connection per server per batch, with a `sleep`
                  between queries and a pause between batches (more conservative
                  for LC, a shared national service).
  * Encoding    : both targets return UTF-8 bytes. UNC mislabels leader/09 as
                  MARC-8, so we rewrite leader/09 to 'a' (LC is already honest);
                  we do NOT transcode (that would double-encode).
  * Output      : a per-record directory (#81) -- one <key>.xml MARCXML document
                  per record, committed as plain files so collaborators can read
                  and diff them, and read by queries/marc.rq via nested
                  Folder -> XML triplifiers. A re-harvest that changes one record
                  touches one file. (An --out ending in .zip writes a reproducible
                  zip instead, the form scratch runs under harvest/ use.)
                  Per-CSV harvest state lives under harvest/<csv-stem>/
                  (combined.marc is append-only and resumable).

Run (from sources/, or let `make -C sources marc/<stem>-marc` drive it):
    python3 marc/marc_harvest.py --csv reference-works.csv --out marc/reference-works-marc
    python3 marc/marc_harvest.py --csv reference-works.csv --out marc/reference-works-marc --limit 15
    python3 marc/marc_harvest.py --csv reference-works.csv --out marc/reference-works-marc --combine
"""
import argparse
import csv
import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import unicodedata
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile

HERE        = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, os.pardir, "creators"))
from build import split_roles  # noqa: E402  -- one list of role words for both (#245)

MARC_DIR    = os.path.join(HERE, "harvest")  # gitignored harvest state, per-CSV subdir
# The committed reject lists (#261), one per track. Both are read for every
# run: canonical keys are unique across the tracks, so a row can only ever
# match its own book. A missing file is no rejects.
REJECT_LISTS = [os.path.join(HERE, f"{t}-rejected.csv")
                for t in ("artists-books", "reference-works")]

# YAZ is built under tools/yaz-client/ (see tools/yaz-client/Makefile), not
# installed system-wide. Resolve the binaries from there so the harvest uses our
# self-contained build rather than whatever happens to be on $PATH.
# HERE is sources/marc/; the toolkit lives at the repo root under tools/, so two
# levels up (sources/marc -> sources -> repo root), matching the Makefile's
# ../tools/yaz-client when run from sources/.
YAZ_BIN     = os.path.normpath(os.path.join(HERE, os.pardir, os.pardir, "tools", "yaz-client", "bin"))
YAZ_MARCDUMP = os.path.join(YAZ_BIN, "yaz-marcdump")
# The Z39.50 fetch driver (issue #85): our own tiny C program over YAZ's ZOOM API,
# built alongside yaz-marcdump under tools/yaz-client/bin. It fetches records with
# id-per-record framing, so alignment can't break (no more "unalignable").
ZOOMFETCH   = os.path.join(YAZ_BIN, "zoomfetch")

MARC_NS     = "http://www.loc.gov/MARC21/slim"

# Z39.50 servers, tried in order. keytypes lists the search keys to try at that
# server, in precedence order (first hit wins). The throttle overrides keep LC --
# a shared national service -- gentler than UNC. Both targets serve UTF-8.
# show_n is how many candidate records to retrieve per identifier query, and the
# *trusted window* of a title query: the ranks verify_title judges as it always
# has. Title queries fetch deeper, to title_show_n (default TITLE_SHOW_N), and a
# candidate below the window must clear the stricter verify_deep -- see
# probe_depth and select_record (issue #98). `protocol` defaults
# to "z3950" (Bib-1 prefix queries via yaz-client); "sru" servers are queried
# over HTTP/CQL and return MARCXML, which is converted to binary on ingest so
# the rest of the pipeline is identical.
#
# Precedence is by *relevance to artist's books*, not catalogue size or measured
# hit rate (the harvest is a waterfall -- each server only sees the residual its
# predecessors missed, so per-server rates are not comparable; see issue #88):
#   1. UNC first          -- home institution; prefer its own holdings/call numbers.
#   2. the art libraries  -- NYARC/Getty/Clark/Emory hold the artist's-book
#                            exhibition and dealer ephemera the general catalogues
#                            lack, and catalogue it best, so prefer their records
#                            when they have the work (a full-corpus experiment over
#                            the non-held residual bore this out: NYARC ~15%, Getty
#                            ~8% even on the hardest leftovers -- issue #88). Emory's
#                            Rose Library holds the Nexus Press archive + a deep
#                            artist's-book collection (issue #84).
#   3. the big US libraries -- LC, Harvard (English-language cataloguing).
#   4. the big EU library   -- K10plus (the ~80M-record German union catalogue).
#   5. the rest             -- PSU and LIBRIS, both near-dead weight (~0.7% and
#                            ~0.6% yield); kept as a last reach but demoted so
#                            they never pre-empt a better-catalogued record.
SERVERS = [
    # 1. UNC (home institution) -- Innopac v1.1 over Z39.50.
    {"name": "unc", "conn": "tcp:afton.lib.unc.edu:210/INNOPAC",
     # bib/isbn are exact-identifier lookups (trusted); title/title-author are
     # verified against the CSV like the fallbacks, reaching UNC-held reference
     # works that carry no ISBN or III bib number in the Zotero export.
     # batch amortises the Init handshake over one connection; since #85 the
     # zoomfetch driver tags every record with its job id, so a session UNC's
     # Innopac v1.1 server drops or truncates no longer corrupts alignment -- the
     # unanswered tail simply defers and retries -- and the old batch:10 workaround
     # for the "unalignable" bug is gone.
     "keytypes": ("bib", "isbn", "title-author", "title"),
     "batch": 50, "qsleep": 0.4, "bsleep": 2, "show_n": 3},
    # 2. Art libraries (Ex Libris Alma, SRU/CQL) -- hold and best catalogue the
    #    artist's-book ephemera the general catalogues lack. Return MARCXML/UTF-8.
    # NYARC -- New York Art Resources Consortium (MoMA, Frick, Brooklyn Museum).
    {"name": "nyarc", "conn": "https://na01.alma.exlibrisgroup.com/view/sru/01NYA_INST",
     "protocol": "sru", "keytypes": ("isbn", "title-author", "title"),
     "batch": 10, "qsleep": 0.5, "bsleep": 3, "show_n": 3},
    # Getty Research Institute, a premier art library.
    {"name": "getty", "conn": "https://na01.alma.exlibrisgroup.com/view/sru/01GRI_INST",
     "protocol": "sru", "keytypes": ("isbn", "title-author", "title"),
     "batch": 10, "qsleep": 0.5, "bsleep": 3, "show_n": 3},
    # Clark Art Institute, another art library.
    {"name": "clark", "conn": "https://na05.alma.exlibrisgroup.com/view/sru/01CLARKART_INST",
     "protocol": "sru", "keytypes": ("isbn", "title-author", "title"),
     "batch": 10, "qsleep": 0.5, "bsleep": 3, "show_n": 3},
    # Emory (Ex Libris Alma, GALILEO consortium inst 01GALI_EMORY, na03 pod) --
    # grouped with the art libraries, not the general ones, because its Stuart A.
    # Rose Library holds the Nexus Press archive and a deep artist's-book
    # collection: it catalogues the small-press / Atlanta artist's-book tail that
    # the general catalogues miss (issue #84 -- e.g. the ~22 Nexus Press works with
    # no UNC/ISBN key). alma.oclc_control_number is a dead index here as on the
    # other Alma tenants (returns nothing for real and fake numbers alike), so we
    # rely on isbn/title-author/title like the rest.
    {"name": "emory", "conn": "https://na03.alma.exlibrisgroup.com/view/sru/01GALI_EMORY",
     "protocol": "sru", "keytypes": ("isbn", "title-author", "title"),
     "batch": 10, "qsleep": 0.5, "bsleep": 3, "show_n": 3},
    # SCAD (Savannah College of Art and Design) -- absorbed the Atlanta College of
    # Art and holds the Nexus Press / ACA imprint books directly, so it catalogues
    # the Atlanta artist's-book tail (issue #84) that even Emory's Rose Library can
    # miss. Innovative Interfaces III Z39.50 SERVER v1.1 on library.scad.edu:210
    # (db INNOPAC). An earlier note held this catalogue unreachable (iii.com host
    # firewalling datacenter clients on :210/:443); re-probed 2026-07, both the
    # :210 Z39.50 server and the :443 WebPAC accept connections and return MARC21.
    # No OCLC/bib index we can key on, and these small-press books rarely carry an
    # ISBN, so it leans on title-author/title -- and several tail titles are single
    # common words ("Alice", "Distance", "Climax"), so the title-verify (245 vs CSV
    # title + author surname / year) is doing real work here.
    # Encoding: like UNC, SCAD mislabels leader/09 as blank/MARC-8 but the bytes are
    # real UTF-8 (verified 2026-07: Cäcilia/Benoît/Dalí/São Paulo/raisonné all valid
    # UTF-8), so the combine() leader/09->'a' rewrite handles it with no transcode.
    {"name": "scad", "conn": "tcp:library.scad.edu:210/INNOPAC",
     "protocol": "z3950", "keytypes": ("isbn", "title-author", "title"),
     "batch": 10, "qsleep": 1.0, "bsleep": 4, "show_n": 3},
    # 3. Big US libraries -- English-language cataloguing.
    # LC (Z39.50): a shared national service, throttled gentler than UNC. UTF-8.
    {"name": "lc",  "conn": "tcp:lx2.loc.gov:210/LCDB",
     "keytypes": ("isbn", "title-author", "title"),
     "batch": 10, "qsleep": 1.0, "bsleep": 4, "show_n": 3},
    # Harvard (Ex Libris Alma), a very large research library on the na03 pod.
    {"name": "harvard", "conn": "https://na03.alma.exlibrisgroup.com/view/sru/01HVD_INST",
     "protocol": "sru", "keytypes": ("isbn", "title-author", "title"),
     "batch": 10, "qsleep": 0.5, "bsleep": 3, "show_n": 3},
    # 4. Big EU library -- K10plus, the GBV/SWB union catalogue (~200 German/
    #    Austrian libraries), strong on art/humanities and international holdings:
    #    a good reach for the European livre d'artiste / Kunstlerbuch. Honest UTF-8.
    {"name": "k10plus", "conn": "tcp:sru.k10plus.de:210/opac-de-627",
     "keytypes": ("isbn", "title-author", "title"),
     "batch": 10, "qsleep": 1.0, "bsleep": 4, "show_n": 3},
    # 5. The rest -- near-dead weight, kept only as a last reach (see #88).
    # Penn State (Sirsi Unicorn), a large US research library. Honest UTF-8.
    {"name": "psu", "conn": "tcp:zcat.libraries.psu.edu:2200/Unicorn",
     "keytypes": ("isbn", "title-author", "title"),
     "batch": 10, "qsleep": 1.0, "bsleep": 4, "show_n": 3},
    # LIBRIS, Sweden's national union catalogue. MARC21 in UTF-8.
    {"name": "libris", "conn": "tcp:z3950.libris.kb.se:210/libris",
     "keytypes": ("isbn", "title-author", "title"),
     "batch": 10, "qsleep": 1.0, "bsleep": 4, "show_n": 3},
    # 6. UW-Madison / UW System -- the Kohler Art Library's named "Artists' Book
    # Collection" plus Memorial Special Collections, over the catalogue's own
    # JSON front end (issue #99 lever 2). Placed after every real-MARC catalogue
    # and before eHive for the same reason eHive is last: its records are
    # *synthesized* (uw_to_marcxml) from a discovery-layer JSON document, which
    # is thinner than the MARC a real catalogue serves, so it must only ever see
    # what those catalogues could not resolve. eHive stays behind it because its
    # scope is narrower still -- one institution's account.
    # Alma SRU is not published for this tenant: the institution code is
    # 01UWI_MAD (read off a record's own location_data) and the Ex Libris SRU
    # endpoint rejects it, the same off-by-default wall CARLI/SAIC presents. The
    # JSON front end is the only route in.
    # It is the *UW System* union catalogue, not just Madison: confirmed hits
    # come back held at UW Milwaukee, Stevens Point and La Crosse too.
    # This is the only server with an `oclc` keytype -- see item_keys and
    # uw_confirms for why that is sound here and nowhere else.
    {"name": "uwmad", "conn": "https://search.library.wisc.edu",
     "protocol": "uwmad", "keytypes": ("oclc", "isbn", "title-author", "title"),
     "batch": 10, "qsleep": 0.5, "bsleep": 3, "show_n": 3},
    # 7. eHive -- the Visual Studies Workshop collection (issue #99 lever 1).
    # Last in the waterfall on purpose: it is a museum CMS whose records we
    # synthesize into MARC (ehive_to_marcxml), so it must only ever see what the
    # eleven real catalogues could not resolve, and can never displace genuine
    # cataloguing for a book one of them holds.
    # VSW is #99's dominant single cluster -- ~200 works, more than the next
    # seven clusters combined -- and is catalogued here rather than in any
    # Z39.50/SRU target, which is why no amount of adding library servers reaches
    # it. conn is an API path, not a host: the account is the search scope, so
    # this is the one server whose "catalogue" is a single institution's holdings.
    # Needs EHIVE_CLIENT_ID / EHIVE_CLIENT_SECRET / EHIVE_TRACKING_ID in the
    # environment or ~/.config/ehive.env (see ehive_client.py); with none set
    # the server is skipped.
    # No isbn keytype: eHive's isbn_issn is on ~12% of records and its search is
    # relevance-ranked full text, so an ISBN probe is not the exact-identifier
    # lookup the trusted IDENTIFIER_KEYS path assumes.
    # fetch_n over show_n: copies of one work are separate object records, so we
    # over-fetch and let ehive_candidates() dedupe down to show_n distinct works.
    {"name": "ehive", "conn": "/api/v2/accounts/3931/objectrecords",
     "protocol": "ehive", "keytypes": ("title-author", "title"),
     # title_show_n = show_n: no deep window here. Each eHive candidate costs a
     # full-record re-fetch, and fetch_n=25 copies rarely dedupe to more than
     # five distinct works anyway.
     "batch": 25, "qsleep": 0.15, "bsleep": 1, "show_n": 5, "fetch_n": 25,
     "title_show_n": 5},
    # NOTE: SUDOC (carmin.sudoc.abes.fr/ABES-Z39-PUBLIC) is reachable and would
    # reach the French references, but its public endpoint emits records in a
    # non-standard encoding that mislabels itself UTF-8 and that yaz cannot
    # cleanly transcode (accented text is mangled or dropped), so it is omitted.
]

# Identifier keys are trusted on a hit; title keys must be verified. Accept a
# title hit when its normalized 245 is very close to the CSV title, or
# reasonably close AND corroborated by the author surname or publication year.
# Keys select_record trusts without a verify_title check. "oclc" is here only
# because the one server that uses it (uwmad) confirms every candidate against
# the retrieved record's own oclc_ids before handing it back -- see uw_confirms.
# A server that queried an OCLC index and trusted the ranking would not be sound:
# UW's identifiers index is relevance-ranked, and a nonexistent OCLC number still
# returns a plausible-looking single hit.
IDENTIFIER_KEYS = ("bib", "isbn", "oclc")
TITLE_KEYS      = ("title-author", "title")
TITLE_STRONG    = 0.85
TITLE_WEAK      = 0.60

# How deep a title query reaches (issue #98). A server's show_n=3 is a recall
# ceiling as well as a cost knob: on the short, common titles this collection is
# full of ("Climax", "Spine", "Six") relevance ranking is weak, and a record that
# verifies outright can rank 4th of 7 or 9th of 10. But the window is also what
# has kept the strong band honest -- it accepts on title alone, so the deeper a
# query reaches into 400 hits for "Sans titre", the more *other works with the
# same title* it finds. Measured over NYARC's 713 rejects at depth 10, 62 verify
# below rank 3, and 33 of those have a year contradicting the CSV's. Hence a
# candidate below the trusted window must clear verify_deep: a strong title
# match *and* a year within DEEP_YEAR_SLACK. The thresholds themselves are
# unchanged.
TITLE_SHOW_N    = 10
DEEP_YEAR_SLACK = 1

# A main title that names no work (#193): every "Untitled" in the collection
# title-matches every catalogue record called "Untitled" ("Untitled 2" clears
# TITLE_STRONG against "untitled"), and a title-only SRU probe returns them in
# any order. One Harvard record was accepted for 47 different books this way.
# Matched against a normalized title, trailing numbers (Arabic or Roman), volume
# words and "book" allowed ("Untitled 3", "Untitled, 9.03", "Untitled (v.2)",
# "Untitled II", "Untitled (Book)"), so a numbered untitled book can't take
# "Untitled 2" on the strong band either. For such a title the record's full
# title (245 $a $b) must be generic too, with the same numbers (title_numbers:
# "II" is 2), and the record
# must name the CSV creator in a personal-name 100/700 (surname, and forename
# initial where both sides give one) and agree on the year within
# DEEP_YEAR_SLACK. The same holds when it is the *record's* title that is
# generic, since "[Untitled poem]" clears the weak band against a bare
# "Untitled". A CSV title with a real subtitle ("Untitled: after, after ; after
# all") is judged on the full title alone, since its generic main title
# corroborates nothing, and a generic record title never matches a CSV title
# that names a work.
# A Roman numeral up to 99 as a whole token. Kept short of d/m, so a word such
# as "mix" or "dim" is not read as a number.
ROMAN = r"(?=[ivxlc])(?:xc|xl|l?x{0,3})(?:ix|iv|v?i{0,3})"
GENERIC_TITLE = re.compile(
    r"^(untitled|sans titre|ohne titel|senza titolo|sin titulo|sin título|"
    r"no title|without title|title)"
    r"( (\d+|" + ROMAN + r"|v|vol|no|nr|pt|part|bd|t|book|books))*$")
_ROMAN_TOKEN = re.compile(ROMAN + r"$")
_ROMAN_VALUES = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100}
VOLUME_WORDS = {"v", "vol", "no", "nr", "pt", "part", "bd", "t"}


def title_numbers(title):
    """The numbers in a normalized generic title, Roman numerals as integers,
    so "untitled ii" and "untitled 2" agree. A "v" before another number is the
    volume word ("v 2"), not five."""
    toks = title.split()
    out = []
    for i, tok in enumerate(toks):
        if tok.isdigit():
            out.append(int(tok))
        elif _ROMAN_TOKEN.match(tok):
            nxt = toks[i + 1] if i + 1 < len(toks) else ""
            if tok in VOLUME_WORDS and (nxt.isdigit() or _ROMAN_TOKEN.match(nxt)):
                continue
            vals = [_ROMAN_VALUES[c] for c in tok]
            out.append(sum(-v if j + 1 < len(vals) and v < vals[j + 1] else v
                           for j, v in enumerate(vals)))
    return out


def probe_depth(server, keytype, show_n=None):
    """Records to fetch for one probe. An explicit show_n (adjudicate_review's
    uniform re-query) wins; identifier keys take the server's show_n, since the
    first hit is trusted and a deeper list adds nothing; title keys reach to the
    server's title_show_n, never shallower than its trusted window."""
    if show_n:
        return show_n
    if keytype in IDENTIFIER_KEYS:
        return server["show_n"]
    return max(server["show_n"], server.get("title_show_n", TITLE_SHOW_N))


def make_cfg(csv_path, out_xml, premerged=None):
    """Resolve all paths for one CSV; harvest state lives in harvest/<csv-stem>/."""
    csv_path = os.path.abspath(csv_path)
    out_xml = os.path.abspath(out_xml)
    base = os.path.splitext(os.path.basename(csv_path))[0]
    state = os.path.join(MARC_DIR, base)
    return {
        "csv": csv_path,
        "out": out_xml,
        "state": state,
        "combined": os.path.join(state, "combined.marc"),  # binary MARC, append-only
        "manifest": os.path.join(state, "manifest.tsv"),   # itemKey server keytype value status
        "missing": os.path.join(state, "missing.tsv"),     # itemKey server value reason
        "review": os.path.join(state, "review.tsv"),       # itemKey server keytype value reason
        # Committed records supplied by hand for items no reachable catalogue
        # serves (each already carries its 999 $a itemKey); merged by combine().
        "manual": os.path.join(os.path.dirname(out_xml), base + "-manual.xml"),
        # Optional pre-keyed MARC (records already carrying their 999 $a) to skip
        # during harvest and merge in combine() -- e.g. the re-keyed held records.
        "premerged": os.path.abspath(premerged) if premerged else None,
        # Committed, hand-kept lists of records found to describe another work
        # (#261); select_record() and combine() both skip them. See load_rejects.
        # Always the committed lists, never ones named after --csv/--out: a
        # residual run reads harvest/residual-*.csv and writes a scratch zip, and
        # must still skip what a person has rejected.
        "rejected": REJECT_LISTS,
    }


def clean_isbns(raw):
    """Split an ISBN field into clean 10/13-digit tokens (hyphens/price noise removed)."""
    out = []
    for tok in (raw or "").split():
        t = re.sub(r"[^0-9Xx]", "", tok)
        if len(t) in (10, 13):
            out.append(t.upper())
    return out


def norm(s):
    """Lowercase, NFC, drop punctuation, collapse whitespace -- for matching/queries."""
    s = unicodedata.normalize("NFC", s or "")
    s = re.sub(r"[^\w\s]", " ", s.lower())
    return re.sub(r"\s+", " ", s).strip()


def main_title(title):
    """Main title (text before a ':' subtitle), normalized for a phrase query."""
    return norm((title or "").split(":")[0])


# Generational suffixes, which a "Forenames Surname" creator may end in.
NAME_SUFFIXES = {"jr", "sr", "ii", "iii", "iv"}


def creator_words(creators):
    """The primary creator's words from the CSV 'creators' column, less any
    trailing generational suffix ("Sam Francis, Jr." -> Sam, Francis,)."""
    toks = (creators or "").split(";")[0].split()
    while len(toks) > 1 and norm(toks[-1]) in NAME_SUFFIXES:
        toks.pop()
    return toks


def author_surname(creators):
    """Surname of the primary creator from the CSV 'creators' column (last token
    after any "Jr."-style suffix), for an author search key. Empty when there is
    no creator."""
    toks = creator_words(creators)
    return toks[-1] if toks else ""


def fold(s):
    """norm() with accents removed, for comparing names ("Müller" = "Muller")."""
    s = unicodedata.normalize("NFKD", norm(s))
    return "".join(c for c in s if not unicodedata.combining(c))


def year_of(date):
    """The first four-digit year in a CSV date, skipping Zotero's zero-padded
    stand-ins for a date it could not parse: "0000-00-00 c2012" is 2012, which
    the free text records, and "0199-00-00 199-?" is no year at all (a decade,
    which year_span reads)."""
    for m in re.finditer(r"\d{4}", date or ""):
        if not m.group(0).startswith("0"):
            return m.group(0)
    return None


# A decade with its last digit unknown: "199-?", "[199-]", 008 "199u".
DECADE = re.compile(r"(?<!\d)([12]\d\d)[-u?]")


def year_span(text):
    """(first, last) year a date allows: a year as itself (year_of), else a
    decade such as "199-?" or 008's "199u" as 1990-1999. None for no date, or
    one vaguer than a decade ("19--", "19uu")."""
    year = year_of(text)
    if year:
        return int(year), int(year)
    m = DECADE.search(text or "")
    if m:
        return int(m.group(1)) * 10, int(m.group(1)) * 10 + 9
    return None


def spans_agree(a, b, slack):
    """True if two year spans (year_span) come within slack years of each other."""
    return a[0] - slack <= b[1] and b[0] - slack <= a[1]


# A real OCLC number in the Zotero url/extra columns, for the uwmad `oclc` key.
# Guarded because those columns also carry cataloguer prose -- "[No WorldCat
# Record Found 11/5/2020]" matches a bare /oclc/i search. Kept identical to
# residual_csv.py's OCLC_RE so the harvest and the residual count agree on which
# rows carry a usable OCLC number (#99 measures the lever at 713 rows).
OCLC_RE = re.compile(r"worldcat\.org/oclc/(\d+)|\boclc[:\s#]*(\d{5,})", re.I)


def oclc_of(row):
    """The OCLC number in a row's url/extra columns, or None."""
    m = OCLC_RE.search((row.get("url") or "") + " " + (row.get("extra") or ""))
    return (m.group(1) or m.group(2)) if m else None


def item_keys(row):
    """Available search keys for one CSV row: keytype -> [(value, querymap), ...].

    value is what gets stamped into 999 $b; querymap maps a server protocol
    ("z3950" Bib-1 prefix, "sru" CQL, "uwmad" query params) to the query
    expression for that key. A keytype with no entry for a server's protocol is
    simply skipped there (e.g. bib is UNC-only, oclc is uwmad-only).

    "title-author" means that the server itself was asked for the author (#229),
    so a server that can't be has no entry under it. SRU gets both probes, the
    title alone being the fallback for a record that doesn't index the CSV's
    creator, and eHive, whose search is not fielded, only the title. A hit on
    "title" is checked for the author here instead (author_ok).

    The uwmad entries are param dicts rather than query strings because that
    catalogue's advanced search is fielded on distinct HTTP parameters
    (title=/names=/identifiers=) rather than one query expression.
    """
    keys = {}
    m = re.search(r"/UNCb(\d+)", row.get("url") or "")
    if m:
        keys["bib"] = [("b" + m.group(1), {"z3950": f"@attr 1=12 b{m.group(1)}"})]
    # OCLC is uwmad-only: no Z39.50/SRU target in the chain indexes it usefully
    # (LC answers @attr 1=1007 with "[114] Unsupported Use attribute"; the Alma
    # tenants' alma.oclc_control_number silently matches everything -- #99).
    oclc = oclc_of(row)
    if oclc:
        keys["oclc"] = [(oclc, {"uwmad": {"identifiers": oclc}})]
    for i in clean_isbns(row.get("ISBN", "")):
        keys.setdefault("isbn", []).append(
            (i, {"z3950": f"@attr 1=7 {i}", "sru": f"alma.isbn={i}",
                 "uwmad": {"identifiers": i}}))
    # Prefer title+author (far more precise -- in testing it returns a single
    # exact hit on Z39.50 where title alone returns dozens). Z39.50 and uwmad ask
    # for the title alone only when the item has no author.
    title = main_title(row.get("title") or "")
    if title:
        surname = norm(author_surname(row.get("creators") or ""))
        if surname:
            keys["title-author"] = [(
                f"{surname} / {title}",
                {"z3950": f'@and @attr 1=4 @attr 4=1 "{title}" @attr 1=1003 "{surname}"',
                 "sru": f'alma.title="{title}" and alma.creator="{surname}"',
                 "uwmad": {"title": title, "names": surname}})]
            keys["title"] = [(title,
                {"sru": f'alma.title="{title}"',
                 "ehive": title})]
        else:
            keys["title"] = [(title,
                {"z3950": f'@attr 1=4 @attr 4=1 "{title}"',
                 "sru": f'alma.title="{title}"',
                 "ehive": title,
                 "uwmad": {"title": title}})]
    return keys


def read_rows(cfg):
    with open(cfg["csv"], newline="") as fh:
        return list(csv.DictReader(fh))


def row_key(row):
    """Join key stamped into 999 $a: the canonical key (#82/#84 deduped identity),
    falling back to the legacy per-library itemKey for older CSVs."""
    return row.get("canonicalKey") or row.get("itemKey")


def record_key(rec):
    """A MARC record Element's 999 $a join key, or None."""
    for df in rec.findall(f"{{{MARC_NS}}}datafield"):
        if df.get("tag") == "999":
            for sf in df.findall(f"{{{MARC_NS}}}subfield"):
                if sf.get("code") == "a":
                    return sf.text
    return None


def read_keyed_records(path):
    """[(key, record Element)] from a MARCXML file whose records carry their join
    key in 999 $a (records without one are skipped). Used for --premerged and the
    hand-supplied manual file."""
    if not path or not os.path.exists(path):
        return []
    root = ET.parse(path).getroot()
    # Accept both a <collection> of records and a bare <record> (per-record file).
    records = root.findall(f"{{{MARC_NS}}}record") or (
        [root] if root.tag == f"{{{MARC_NS}}}record" else [])
    return [(k, rec) for rec in records if (k := record_key(rec)) is not None]


# A subfield delimiter as some catalogues display it, with the subfield's code.
# Only this character: a "$" or a "‡" can be real text, or a heading that
# sources/subjects/decisions.csv already names as it is.
LITERAL_DELIMITER = re.compile(r"\s*ǂ([a-z0-9])\s*")


def split_literal_delimiters(rec):
    """Give a record's fields the subfields that its catalogue flattened into the
    text of another: $a "8 leaves : ǂb col. ill. ; ǂc 13 cm" becomes $a, $b and $c
    (#276). Changes rec, and returns the number of subfields it split."""
    n = 0
    for df in rec.findall(f"{{{MARC_NS}}}datafield"):
        for sf in df.findall(f"{{{MARC_NS}}}subfield"):
            # [text, code, text, code, text ...]
            parts = LITERAL_DELIMITER.split(sf.text or "")
            if len(parts) == 1:
                continue
            n += 1
            at = list(df).index(sf)
            after, between = sf.tail, df.text
            new = [(sf.get("code"), parts[0])] if parts[0] else []
            new += zip(parts[1::2], parts[2::2])
            df.remove(sf)
            for i, (code, text) in enumerate(new):
                el = ET.Element(f"{{{MARC_NS}}}subfield", code=code)
                el.text = text
                el.tail = between if i < len(new) - 1 else after
                df.insert(at + i, el)
    return n


def record_document(rec):
    """One <record> serialized as a standalone <collection>-wrapped MARCXML doc,
    mirroring the collection structure so the queries' `?record a marc:record`
    traversal is unchanged -- only the container holds a single record. Every
    record file is written from this, so the repair of literal delimiters is here."""
    split_literal_delimiters(rec)
    coll = ET.Element(f"{{{MARC_NS}}}collection")
    coll.append(rec)
    return ET.tostring(coll, encoding="unicode", xml_declaration=True)


def iter_record_files(path):
    """Yield (filename, bytes) for each <key>.xml in a per-record store, sorted by
    name. The store is either a directory -- the committed form, browsable on
    GitHub -- or a zip archive, the form the scratch outputs under harvest/ take."""
    if os.path.isdir(path):
        for name in sorted(os.listdir(path)):
            if name.endswith(".xml"):
                with open(os.path.join(path, name), "rb") as fh:
                    yield name, fh.read()
    else:
        with zipfile.ZipFile(path) as zf:
            for name in sorted(zf.namelist()):
                if name.endswith(".xml"):
                    yield name, zf.read(name)


def write_records(records, out):
    """Write records as a per-record store (#81): one <key>.xml MARCXML document
    per record (key from 999 $a). `out` ending in .zip writes a zip archive
    (entries sorted, fixed 1980 mtimes, so the bytes are reproducible); anything
    else writes a directory, the committed form, which collaborators can browse
    and diff record by record. The directory is replaced as a whole -- built
    beside the target and swapped in -- so a record dropped from the input does
    not linger as a stale file, and a failed write leaves the old one intact.
    The queries read the key from 999, not the filename, so the <key>.xml naming
    is just for a stable, debuggable layout. Returns (n_written, n_no_key)."""
    ET.register_namespace("", MARC_NS)
    docs, no_key = {}, 0
    for rec in records:
        key = record_key(rec)
        if key is None:
            no_key += 1
            continue
        docs[key] = record_document(rec)  # last wins on a duplicate key
    out = out.rstrip("/")
    if out.endswith(".zip"):
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
            for key in sorted(docs):
                info = zipfile.ZipInfo(f"{key}.xml", date_time=(1980, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                zf.writestr(info, docs[key])
        return len(docs), no_key
    tmp, old = out + ".tmp", out + ".old"
    for d in (tmp, old):
        shutil.rmtree(d, ignore_errors=True)
    os.makedirs(tmp)
    for key in sorted(docs):
        with open(os.path.join(tmp, f"{key}.xml"), "w", encoding="utf-8") as fh:
            fh.write(docs[key])
    if os.path.exists(out):
        os.rename(out, old)
    os.rename(tmp, out)
    shutil.rmtree(old, ignore_errors=True)
    return len(docs), no_key


def server_targets(rows, server):
    """[(itemKey, [(keytype, value, query), ...])] for rows with >=1 key this
    server can use, in the server's keytype precedence order. Queries are
    selected for the server's protocol; keys with no query for it are skipped."""
    proto = server.get("protocol", "z3950")
    targets = []
    for row in rows:
        keys = item_keys(row)
        probes = []
        for kt in server["keytypes"]:
            for value, querymap in keys.get(kt, []):
                query = querymap.get(proto)
                if query:
                    probes.append((kt, value, query))
        if probes:
            targets.append((row_key(row), probes))
    return targets


def load_state(cfg):
    """(ok_keys, attempted) from the manifest. ok_keys: itemKeys with a kept
    record (resolved, skip on every server). attempted: (itemKey, server) pairs
    already tried at that server (any status), so a re-run does not re-query
    them -- a UNC miss still leaves (key, "lc") open for the fallback."""
    ok, attempted = set(), set()
    if os.path.exists(cfg["manifest"]):
        with open(cfg["manifest"]) as fh:
            for line in fh:
                c = line.rstrip("\n").split("\t")
                if len(c) >= 5:
                    key, server, _kt, _v, status = c[:5]
                    attempted.add((key, server))
                    if status == "ok":
                        ok.add(key)
    return ok, attempted


def count_records(marc_bytes):
    """Count records in a binary MARC blob (records end with the 0x1D terminator)."""
    return marc_bytes.count(b"\x1d")


def parse_zoom(out):
    """Parse zoomfetch's framed stdout (issue #85) into per-job results.

    Returns (hits, recs) where hits maps a job id -> server hit count for every
    job that was *answered* (emitted a HITS or ERROR line), and recs maps a job
    id -> [record_bytes, ...] in index order. A job id absent from `hits` was not
    answered -- the connection died (FATAL) before reaching it, or the driver was
    cut short -- and the caller defers it rather than recording a false miss.

    Framing (see zoomfetch.c): an ASCII tab-separated header line, then for a
    RECORD exactly <bytelen> raw ISO 2709 bytes and a trailing newline. Records
    are binary (they contain newlines), so the stream is parsed with a byte
    cursor, not line-by-line."""
    hits, recs = {}, {}
    i, n = 0, len(out)
    while i < n:
        j = out.find(b"\n", i)
        if j < 0:
            break
        parts = out[i:j].split(b"\t")
        i = j + 1
        tag = parts[0]
        if tag == b"HITS" and len(parts) >= 3:
            hits[parts[1].decode()] = int(parts[2])
        elif tag == b"RECORD" and len(parts) >= 4:
            jid = parts[1].decode()
            blen = int(parts[3])
            recs.setdefault(jid, []).append(out[i:i + blen])
            i += blen
            if i < n and out[i:i + 1] == b"\n":  # trailing newline after the bytes
                i += 1
        elif tag in (b"ERROR", b"FATAL") and len(parts) >= 2:
            # A server search diagnostic (ERROR) is a real, non-retryable miss:
            # record it as an answered job with 0 hits. A connection-level FATAL
            # means the job wasn't really tested -- leave it unanswered so the
            # caller defers it (the driver stops emitting after a FATAL).
            if tag == b"ERROR":
                hits.setdefault(parts[1].decode(), 0)
    return hits, recs


def run_zoom(cfg, server, batch, show_n=None):
    """Fetch a batch over one persistent connection via the zoomfetch driver.
    batch is [(itemKey, [(keytype, value, query), ...]), ...]. Returns results as
        [(itemKey, [(keytype, value, count, [record_bytes, ...]), ...]), ...]
    one probe per query in precedence order (count is the server hit count; the
    list holds min(depth, count) records, depth per probe_depth) -- the same
    shape run_sru returns and
    select_record consumes.

    Every probe is fed to the driver with a unique job id, and every record comes
    back tagged with that id, so there is no positional reconstruction and hence
    no "unalignable" failure mode. A probe the driver did not answer (connection
    died before reaching it) is deferred: it is emitted with count = None so the
    caller leaves the item unattempted to retry next run.

    Returns None only if the driver hangs (subprocess timeout) -- the caller
    defers the whole batch, never crashing a resumable harvest."""
    conn = server["conn"]
    qsleep = server["qsleep"]

    # Flatten probes to lines `<jobid>\t<query>\t<depth>`; jobid is the flat
    # probe index. per_item keeps the (jobid, keytype, value) grouping to reassemble.
    lines, per_item, pid = [], [], 0
    for key, plist in batch:
        ids = []
        for keytype, value, query in plist:
            jid = str(pid); pid += 1
            lines.append(f"{jid}\t{query}\t{probe_depth(server, keytype, show_n)}")
            ids.append((jid, keytype, value))
        per_item.append((key, ids))

    try:
        proc = subprocess.run(
            [ZOOMFETCH, "--syntax", "usmarc", "--sleep", str(qsleep),
             "--maxrecords", str(server["show_n"]), conn],
            input=("\n".join(lines) + "\n").encode(),
            capture_output=True, timeout=60 + len(lines) * 10,
        )
    except subprocess.TimeoutExpired:
        # A hung/dropped server (zoomfetch never returned). Defer the whole batch:
        # the caller retries it on the next run -- never crash a resumable harvest.
        return None

    hits, recs = parse_zoom(proc.stdout)
    results = []
    for key, ids in per_item:
        probelist = []
        for jid, keytype, value in ids:
            # count None == not answered (deferred); an answered job has an int.
            count = hits.get(jid)
            probelist.append((keytype, value, count, recs.get(jid, [])))
        results.append((key, probelist))
    return results


def select_record(cfg, key, probelist, rowmap, window=None, server=None):
    """Choose a record for one item from its probe results, in precedence order.
    Identifier-key hits are trusted; title-key hits are verified against the CSV.
    window is the server's trusted show_n: a title candidate ranked within it is
    judged by verify_title, one ranked below it by the stricter verify_deep
    (issue #98). None judges every rank by verify_title.
    server is the server's name, matched against the reject list's server
    column (#261); a candidate the list names is passed over, whatever the key.
    Returns (status, keytype, value, record_or_None, ncands, review_or_None).

    status is "ok" (a record was chosen), "miss" (every probe was tested and none
    matched), or "defer" (some probe was left unanswered -- count is None because
    the connection died before the driver reached it -- and nothing else resolved
    the item, so it is left unattempted to retry rather than recorded as a false
    miss)."""
    unconfirmed = False
    for keytype, value, count, recs in probelist:
        if not count or not recs:  # 0 hits, unanswered (None), or no record bytes
            continue
        # A photograph of an artwork is never the book, whatever key found it.
        # Each record is parsed once here and the Element reused by verify_*,
        # and each keeps the rank the server gave it: dropping a reproduction
        # must not promote a candidate from below the trusted window into it.
        # A record on the reject list (#261) is dropped the same way.
        if "_rejects" not in cfg:
            cfg["_rejects"] = load_rejects(cfg.get("rejected"))
        cands = []
        for rank, rec in enumerate(recs, 1):
            el = parse_record(cfg, rec)
            if el is not None and is_rejected(cfg["_rejects"], key, server or "", el):
                continue
            if not is_artwork_reproduction(el):
                cands.append((rank, rec, el))
        if not cands:
            continue
        # The server's hit count, less the candidates dropped above.
        count = max(count - (len(recs) - len(cands)), len(cands))
        if keytype in IDENTIFIER_KEYS:
            # Trusted without verify_title, but only if the record really carries
            # the identifier: LC has answered an ISBN with an unrelated record.
            confirmed = [c for c in cands if identifier_confirmed(c[2], keytype, value)]
            if not confirmed:
                unconfirmed = True
                continue
            review = f"{count} holdings; show picked first" if count > 1 else None
            return "ok", keytype, value, confirmed[0][1], count, review
        # title key: accept the first candidate that verifies, in rank order
        for rank, rec, el in cands:
            # The server wasn't asked for the author, so check it here (#229).
            if keytype == "title" and not author_ok(cfg, el, rowmap[key]):
                continue
            # Nor for the year, which verify_title doesn't ask of a strong match (#272).
            if not year_ok(cfg, el, rowmap[key]):
                continue
            deep = window is not None and rank > window
            if deep:
                if verify_deep(cfg, el, rowmap[key]):
                    review = (f"{count} candidates; verified rank {rank} "
                              f"below show_n {window}")
                    return "ok", keytype, value, rec, count, review
            elif verify_title(cfg, el, rowmap[key]):
                review = f"{count} candidates; verified one" if count > 1 else None
                return "ok", keytype, value, rec, count, review
    if any(count is None for _kt, _v, count, _r in probelist):
        return "defer", "", "", None, 0, None
    failed = any(kt in TITLE_KEYS and c > 0 for kt, _v, c, _r in probelist)
    reasons = [r for r, hit in (("title hits failed verification", failed),
                                ("identifier hits lacked the identifier", unconfirmed))
               if hit]
    return "miss", "", "", None, 0, "; ".join(reasons) or None


SLIM = "{http://www.loc.gov/MARC21/slim}"


def sru_search(base, cql, maxrec):
    """SRU searchRetrieve -> (numberOfRecords, [slim record Elements])."""
    params = urllib.parse.urlencode({
        "version": "1.2", "operation": "searchRetrieve",
        "recordSchema": "marcxml", "maximumRecords": str(maxrec), "query": cql,
    })
    try:
        raw = urllib.request.urlopen(f"{base}?{params}", timeout=30).read()
        root = ET.fromstring(raw)
    except Exception:
        return 0, []
    n = 0
    for el in root.iter():  # SRW namespace varies across tenants; match by tag
        if el.tag.endswith("numberOfRecords") and (el.text or "").strip().isdigit():
            n = int(el.text)
            break
    return n, root.findall(f".//{SLIM}record")


def marc_element_to_binary(rec):
    """Encode one MARCXML <record> Element as a binary MARC (ISO 2709) record.

    Done in pure Python because the bundled yaz-marcdump is built without
    libxml2 and so cannot read MARCXML. Producing binary lets SRU hits flow
    through the same combined.marc / verify / combine path as Z39.50 hits.
    Lengths and offsets are byte counts (UTF-8); leader/09 is set to 'a'."""
    FT, SUB, RT = b"\x1e", b"\x1f", b"\x1d"
    fields = []  # (tag, data-bytes incl. trailing field terminator)
    for cf in rec.findall(f"{SLIM}controlfield"):
        fields.append((cf.get("tag") or "001", (cf.text or "").encode("utf-8") + FT))
    for df in rec.findall(f"{SLIM}datafield"):
        ind = ((df.get("ind1") or " ")[:1] + (df.get("ind2") or " ")[:1])
        data = ind.encode("utf-8")
        for sf in df.findall(f"{SLIM}subfield"):
            data += SUB + (sf.get("code") or " ")[:1].encode("utf-8") + (sf.text or "").encode("utf-8")
        fields.append((df.get("tag") or "999", data + FT))

    directory, pos = b"", 0
    for tag, data in fields:
        directory += f"{tag:0>3.3}{len(data):04d}{pos:05d}".encode("ascii")
        pos += len(data)
    directory += FT
    fielddata = b"".join(d for _t, d in fields)
    base = 24 + len(directory)
    total = base + len(fielddata) + 1

    lead = list(((rec.findtext(f"{SLIM}leader") or "") + " " * 24)[:24])
    lead[0:5] = f"{total:05d}"
    lead[9] = "a"            # UTF-8
    lead[10], lead[11] = "2", "2"   # indicator count, subfield code length
    lead[12:17] = f"{base:05d}"
    lead[20:24] = "4500"
    return "".join(lead).encode("utf-8") + directory + fielddata + RT


def marcxml_to_binary(elements):
    """Convert SRU MARCXML <record> Elements to binary MARC records."""
    return [marc_element_to_binary(el) for el in elements]


def run_sru(cfg, server, batch, show_n=None):
    """SRU equivalent of run_zoom: one HTTP request per probe (CQL), returning
    the same (itemKey, [(keytype, value, count, [record_bytes...]), ...]) shape.
    SRU has no persistent-connection drop to defer, so count is always an int."""
    results = []
    for key, plist in batch:
        probelist = []
        for keytype, value, cql in plist:
            depth = probe_depth(server, keytype, show_n)
            n, els = sru_search(server["conn"], cql, depth)
            probelist.append((keytype, value, n, marcxml_to_binary(els[:depth])))
            time.sleep(server["qsleep"])
        results.append((key, probelist))
    return results


# --- eHive (issue #99) -------------------------------------------------------
#
# eHive is a museum-collection CMS, not a library catalogue: it answers JSON
# object records, so there is nothing to fetch as MARC and the records below are
# *synthesized* from its fields. That is sound only because the synthesis is
# narrow -- title, maker, physical description, summary -- and because every
# candidate still has to clear verify_title against the CSV before it is kept.
# combine() stamps 999 $d "ehive", so a synthesized record is always
# distinguishable from real cataloguing in the committed archive.

EHIVE_LIBRARY_TYPE = "LIBRARY"


def ehive_fields(obj):
    """Flatten an eHive object record's fieldSets into {identifier: [values]}.

    eHive nests every value as fieldSets -> fieldRows -> fields -> attributes,
    where the attribute list is key/value pairs and the one we want is "value".
    Identifiers repeat (a record may carry several primary_creator_maker), so
    each maps to a list in catalogue order."""
    out = {}
    for fs in obj.get("fieldSets", []):
        for row in fs.get("fieldRows", []):
            for f in row.get("fields", []):
                for a in f.get("attributes", []):
                    if a.get("key") == "value" and (a.get("value") or "").strip():
                        out.setdefault(f.get("identifier"), []).append(a["value"].strip())
    return out


def ehive_to_marcxml(obj):
    """One eHive object record -> a MARCXML <record> Element.

    Emits what the rules (rules/*.ttl) read: 100/700 contributions, the 245
    title, 264 publication, 300 physical description and 520 summary. It adds
    the ISBN (020). verify_title reads the 245 too, so it is what gates the
    record being kept at all.

    Deliberately **no 001**: an eHive objectRecordId is not a control number, and
    there is no OCLC number in eHive to put there instead. The rules would not take
    a bare number for an OCLC one (rules/identifiers.ttl, #222), but they once did,
    and that linked books to unrelated worldcat.org records.

    verify_title needs the publication data (264) as well: decode_record
    reads the year off 260/264 $c, and that year is what lets a weak-band title
    match be corroborated instead of dropped.

    **Requires a full record.** The search endpoint returns a truncated field
    set -- no publication_date, publisher, publication_place or edition -- so a
    candidate must be re-fetched from /api/v2/objectrecords/{id} before it is
    mapped. Mapping a search hit directly loses the date on ~95% of records and
    silently strands their weak-band matches in review.tsv.

    eHive's `edition` field is deliberately **not** mapped to MARC 250. Its
    values are edition sizes and copy numbers ("30", "500", "1/31", "/3"), not
    the edition statement 250 means; routing them there would assert
    bf:editionStatement "1/31" on the book. An honest home for them would be a
    new ab: term for edition size, which is out of scope here (#99)."""
    f = ehive_fields(obj)
    rec = ET.Element(f"{{{MARC_NS}}}record")

    def datafield(tag, ind1=" ", ind2=" ", **subs):
        """Append tag with the given subfields, skipping empty ones."""
        pairs = [(c, v) for c, v in subs.items() if v]
        if not pairs:
            return
        df = ET.SubElement(rec, f"{{{MARC_NS}}}datafield")
        df.set("tag", tag); df.set("ind1", ind1); df.set("ind2", ind2)
        for code, val in pairs:
            sf = ET.SubElement(df, f"{{{MARC_NS}}}subfield")
            sf.set("code", code); sf.text = val

    makers = f.get("primary_creator_maker", [])
    roles = f.get("primary_creator_maker_role", [])
    # eHive names are already inverted ("Sesto, Carl"), matching MARC 100 $a.
    if makers:
        datafield("100", ind1="1", a=makers[0], e=(roles[0] if roles else ""))
    for i, extra in enumerate(makers[1:], start=1):
        datafield("700", ind1="1", a=extra, e=(roles[i] if i < len(roles) else ""))

    datafield("245", ind1=("1" if makers else "0"), ind2="0",
              a=" ".join(f.get("name", [])))
    # date_made is the fallback: a handful of records use it where the rest use
    # publication_date. "1975 circa" is fine -- decode_record pulls the \d{4}.
    pubdate = (f.get("publication_date") or f.get("date_made") or [""])[0]
    datafield("264", ind2="1",
              a=(f.get("publication_place") or [""])[0],
              b=(f.get("publisher") or [""])[0],
              c=pubdate)
    # 300 $b is illustrative content in the rules' reading; eHive's
    # medium_description ("offset lithography, screenless duotones") is a
    # statement of exactly that. $c is dimensions. There is no extent ($a) in
    # eHive -- object_type is only ever a form word like "Book".
    datafield("300",
              b="; ".join(f.get("medium_description", [])),
              c="; ".join(f.get("measurement_description", [])))
    datafield("520", a=" ".join(f.get("web_public_description", [])))
    for isbn in clean_isbns(" ".join(f.get("isbn_issn", []))):
        datafield("020", a=isbn)
    return rec


def ehive_candidates(payload, show_n):
    """LIBRARY object records from one eHive response, de-duplicated, best first.

    VSW catalogues each physical copy as its own object record ("copy 1" ...
    "copy 13"), so an undeduplicated top-3 can be three copies of one work and
    push the actually-matching book out of the window -- the show-depth ceiling
    #98 describes, arrived at by a different route. Collapsing on the normalized
    title first means show_n counts distinct works, not copies; the lowest
    objectRecordId wins a tie, which is stable across runs."""
    seen = {}
    for obj in payload.get("objectRecords", []):
        if obj.get("catalogueType") != EHIVE_LIBRARY_TYPE:
            continue
        title = norm(" ".join(ehive_fields(obj).get("name", [])))
        if not title:
            continue
        prev = seen.get(title)
        if prev is None or (obj.get("objectRecordId") or 0) < (prev.get("objectRecordId") or 0):
            seen[title] = obj
    return list(seen.values())[:show_n]


_EHIVE_FULL = {}


def ehive_full_record(sess, obj):
    """Re-fetch a candidate in full, because search results are truncated.

    /api/v2/accounts/{id}/objectrecords omits publication_date, publisher,
    publication_place and edition from the fieldSets it returns; only
    /api/v2/objectrecords/{id} carries them. Cached per run because the same
    object can surface as a candidate for more than one probe. Returns the
    search hit unchanged if the fetch fails, so a transient error costs the date
    rather than the record."""
    oid = obj.get("objectRecordId")
    if oid not in _EHIVE_FULL:
        try:
            _EHIVE_FULL[oid] = sess.get_json(f"/api/v2/objectrecords/{oid}")
        except Exception as e:
            print(f"  !! [ehive] full record {oid}: {e}", file=sys.stderr)
            _EHIVE_FULL[oid] = obj
    return _EHIVE_FULL[oid]


_EHIVE_SESSION = {}


def ehive_session(server):
    """One authorized eHive session per process, created on first use so a
    harvest that never reaches the eHive server needs no credentials."""
    if "s" not in _EHIVE_SESSION:
        from ehive_client import Session
        _EHIVE_SESSION["s"] = Session(qsleep=server.get("qsleep", 0.2))
    return _EHIVE_SESSION["s"]


def run_ehive(cfg, server, batch, show_n=None):
    """eHive equivalent of run_zoom/run_sru: one account-scoped search per probe.

    The reported count is the number of distinct candidates handed back, not
    eHive's totalObjects -- a relevance search over the account reports every
    ranked record (often thousands), which would make review.tsv read
    "7671 candidates" for what is really a shortlist of eight."""
    sess = ehive_session(server)
    results = []
    for key, plist in batch:
        probelist = []
        for keytype, value, query in plist:
            try:
                payload = sess.get_json(server["conn"],
                                        {"query": query, "limit": server["fetch_n"]})
            except Exception as e:
                print(f"  !! [{server['name']}] {key}: {e}", file=sys.stderr)
                probelist.append((keytype, value, 0, []))
                continue
            recs = []
            for c in ehive_candidates(payload,
                                      probe_depth(server, keytype, show_n)):
                full = ehive_full_record(sess, c)
                if full is not None:
                    recs.append(marc_element_to_binary(ehive_to_marcxml(full)))
            probelist.append((keytype, value, len(recs), recs))
        results.append((key, probelist))
    return results


# --- UW-Madison / UW System (issue #99) --------------------------------------
#
# search.library.wisc.edu is a discovery layer over the UW System Alma tenant,
# not a MARC service: its Alma SRU is unpublished (institution code 01UWI_MAD,
# read off a record's own location_data, is rejected by the Ex Libris endpoint),
# so the only route in is the catalogue's own HTML search plus its per-record
# JSON document. Records are therefore *synthesized* here, as they are for
# eHive -- see uw_to_marcxml for what that does and does not carry.
#
# Three properties of this source shape the adapter:
#
#   * The `identifiers` index is relevance-ranked, not an exact key. A
#     nonexistent OCLC number (9999999999) returns one plausible-looking record
#     -- an unrelated Thai children's book -- with no diagnostic. This is the
#     Alma alma.oclc_control_number match-all trap in milder, more dangerous
#     form: milder because it returns one hit rather than the whole catalogue,
#     more dangerous because one hit looks like a successful lookup. uw_confirms
#     therefore re-checks every identifier-key candidate against the retrieved
#     record's own oclc_ids/isbns, which is what earns `oclc` its place in
#     IDENTIFIER_KEYS.
#
#   * Search results are truncated. The results page carries only title, author
#     and date; publication data, extent, notes, ISBNs and OCLC numbers live in
#     the per-record JSON. This is exactly eHive's re-fetch lesson (#131) at a
#     second source, which is why it is now stated as a rule rather than a
#     footnote: a discovery layer's result list is a shortlist, never a record.
#
#   * It is a union catalogue. Confirmed hits come back held at UW Milwaukee,
#     Stevens Point and La Crosse as well as Madison, so the reach is wider than
#     the Kohler Art Library alone -- though Kohler's named "Artists' Book
#     Collection" is where most of them land.
#
# robots.txt allows /search/catalog and /catalog for User-agent *; the requests
# below are per-title lookups from a residual list, not a crawl, and carry a
# descriptive User-Agent so the operator can identify and throttle them.

UW_UA = ("artists-books-harvest/1.0 "
         "(+https://github.com/dkglab/artists-books; MARC enrichment, issue #99)")

# One search result item: the /catalog/<mms> link in its heading. Only the
# heading link is matched -- a result block also links the cover image to the
# same record, and the facet rail links elsewhere.
UW_RESULT_RE = re.compile(r'<h2><a[^>]*href="/catalog/(\d+)"')


def uw_get(url, tries=3, timeout=30):
    """GET a UW catalogue URL as text, with a descriptive UA and a short retry.
    Returns None when every attempt fails, so a probe degrades to 0 hits rather
    than aborting a resumable harvest."""
    req = urllib.request.Request(url, headers={"User-Agent": UW_UA})
    for attempt in range(tries):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read().decode("utf-8", "replace")
        except Exception:
            if attempt == tries - 1:
                return None
            time.sleep(2 * (attempt + 1))


def uw_search(base, params, show_n):
    """Fielded advanced search -> [mms id], best first, at most show_n.

    params are the advanced form's own field names (title, names, identifiers);
    match=all ANDs them, which is what makes title+author a real conjunction
    here rather than the title-only fallback the Alma tenants force.
    """
    qs = urllib.parse.urlencode(dict(params, match="all"))
    body = uw_get(f"{base}/search/catalog?{qs}")
    if body is None:
        return []
    return UW_RESULT_RE.findall(body)[:show_n]


_UW_RECORDS = {}


def uw_record(base, mms):
    """One record's JSON `data` dict, cached per run (the same record can surface
    for more than one probe). Returns None if the fetch or parse fails."""
    if mms not in _UW_RECORDS:
        body = uw_get(f"{base}/catalog/{mms}.json")
        try:
            _UW_RECORDS[mms] = json.loads(body)["document"]["data"]
        except Exception:
            print(f"  !! [uwmad] record {mms}: unreadable JSON", file=sys.stderr)
            _UW_RECORDS[mms] = None
    return _UW_RECORDS[mms]


def uw_confirms(data, keytype, value):
    """True if a record really carries the identifier we searched for.

    The search index is relevance-ranked, so a hit is a suggestion, not a lookup:
    a nonexistent OCLC number still returns a record. Confirming against the
    retrieved record's own oclc_ids / isbns turns the suggestion back into an
    exact-identifier match, which is the whole basis for select_record trusting
    an oclc or isbn hit without verify_title. Title keys are not confirmed here
    -- they go through verify_title like every other server's."""
    if keytype == "oclc":
        return value in {str(x) for x in (data.get("oclc_ids") or [])}
    if keytype == "isbn":
        return value in {re.sub(r"[^0-9Xx]", "", str(x)).upper()
                         for x in (data.get("isbns") or [])}
    return True


def uw_oclc_control_number(data):
    """The record's OCLC control number in prefixed form (ocm/ocn/on...), for 001.

    rules/identifiers.ttl reads a 001 as an OCLC number, and makes a worldcat.org
    link from it, only if it has an OCLC prefix (or an OCoLC 003) and at most 10
    digits (#222). UW's `identifiers` array carries the prefixed cataloguing form
    alongside the bare digits, so take that. The fallback, bare digits, gives no
    link, because the rules can't tell them from a library's own number. No record
    we have needed it. One of more than 10 digits gives no 001 at all (#130).
    """
    oclcs = {str(x) for x in (data.get("oclc_ids") or [])}
    if not oclcs:
        return None
    for ident in (str(x) for x in (data.get("identifiers") or [])):
        m = re.match(r"^(?:ocm|ocn|on)0*(\d+)$", ident, re.I)
        if m and m.group(1).lstrip("0") in {o.lstrip("0") for o in oclcs}:
            return ident
    bare = sorted(oclcs, key=len)[0]
    return bare if len(bare.lstrip("0")) <= 10 else None


def uw_authority_ids(data):
    """{normalized heading: LC name-authority id} from the record's infocard_data.

    infocard_data pairs a heading with its authority id ("Drucker, Johanna,
    1952-" -> "n81067311"), which is what MARC 100/700 $0 carries and what
    creators/build.py uses to mint a creator URI when no VIAF/ISNI is present.
    Matching is by normalized heading because the JSON gives no other link back
    to the name it describes."""
    out = {}
    try:
        cards = json.loads(data.get("infocard_data") or "[]")
    except Exception:
        return out
    for card in cards:
        name, ident = card.get("name"), card.get("id")
        if name and ident:
            out[norm(name)] = ident
    return out


# ISBD punctuation is the subfield boundary in a flattened 300: "extent : other
# details ; dimensions". The discovery layer serves the field as one string, so
# splitting on that punctuation is a faithful reconstruction of $a/$b/$c rather
# than a guess -- and the query reads those three subfields separately.
UW_EXTENT_RE = re.compile(r"^(?P<a>[^:;]*?)(?:\s*:\s*(?P<b>[^;]*?))?(?:\s*;\s*(?P<c>.*))?$")


def uw_physical_subfields(desc):
    """A flattened 300 string -> (extent, other physical details, dimensions)."""
    m = UW_EXTENT_RE.match((desc or "").strip())
    if not m:
        return "", "", ""
    return (m.group("a") or "").strip(), (m.group("b") or "").strip(), \
           (m.group("c") or "").strip()


def uw_to_marcxml(data):
    """One UW catalogue JSON record -> a MARCXML <record> Element.

    Like ehive_to_marcxml this is a *synthesis*, sound only because it is narrow
    and because every record still has to clear either uw_confirms (identifier
    keys) or verify_title (title keys) before it is kept. combine() stamps
    999 $d "uwmad", so a synthesized record stays distinguishable in the archive.

    What is mapped, and why:
      001  the OCLC control number (see uw_oclc_control_number) -- unlike eHive,
           this source does carry a real one, so the WorldCat link the query
           mints from 001 is correct rather than fabricated.
      020  isbns.
      100/700  display_author and the remaining names, already inverted as MARC
           expects, with $0 from infocard_data where the heading matches.
           display_author can end in the author's roles ("Chen, Julie, artist"),
           which go in $e; the names never do, so without that the same person
           would be repeated in a 700 (#245).
      245  title, split on ISBD " : " into $a/$b, with responsibility in $c.
           The graph does not read 245 (the title is a plain rdfs:label off the
           CSV, #11) but verify_title does, so this is what gates a title hit.
      250/260/264  replayed verbatim from display_publication_data, which is not
           a rendering but the actual MARC field, indicators and subfields.
           decode_record reads the year off 260/264 $c, and that year is what
           corroborates a weak-band title match.
      300  reconstructed $a/$b/$c from the flattened physical description.
      500  display_notes.

    Deliberately **no 520**: this catalogue's JSON exposes no summary or abstract
    field. display_notes are 500-type notes ("Quotations from: ..."), not a
    summary of the work, and routing them to 520 would put cataloguer's notes
    where the site renders a description. Books resolved here therefore carry no
    summary -- an honest gap, not a bug.
    """
    rec = ET.Element(f"{{{MARC_NS}}}record")

    def datafield(tag, ind1=" ", ind2=" ", **subs):
        """Append tag with the given subfields, skipping empty ones. A list of
        values repeats the subfield."""
        pairs = [(c, v) for c, vs in subs.items()
                 for v in (vs if isinstance(vs, list) else [vs]) if v]
        if not pairs:
            return
        df = ET.SubElement(rec, f"{{{MARC_NS}}}datafield")
        df.set("tag", tag); df.set("ind1", ind1); df.set("ind2", ind2)
        for code, val in pairs:
            sf = ET.SubElement(df, f"{{{MARC_NS}}}subfield")
            sf.set("code", code); sf.text = val

    control = uw_oclc_control_number(data)
    if control:
        cf = ET.SubElement(rec, f"{{{MARC_NS}}}controlfield")
        cf.set("tag", "001"); cf.text = control

    for isbn in clean_isbns(" ".join(str(i) for i in (data.get("isbns") or []))):
        datafield("020", a=isbn)

    authorities = uw_authority_ids(data)
    primary, roles = split_roles((data.get("display_author") or "").strip())
    if primary:
        datafield("100", ind1="1", a=primary, e=roles,
                  **{"0": authorities.get(norm(primary), "")})
    for name in (data.get("names") or []):
        name = (name or "").strip()
        if name and norm(name) != norm(primary):
            datafield("700", ind1="1", a=name, **{"0": authorities.get(norm(name), "")})

    title = (data.get("title") or "").strip()
    main, _sep, sub = title.partition(" : ")
    datafield("245", ind1=("1" if primary else "0"), ind2="0",
              a=(main + " :" if sub else main), b=sub,
              c=(data.get("responsibility") or "").strip())

    # display_publication_data is a JSON string holding real MARC fields
    # (250/260/264) with their indicators and subfields; replay them as-is.
    try:
        pubfields = json.loads(data.get("display_publication_data") or "[]")
    except Exception:
        pubfields = []
    for pf in pubfields:
        subs = {}
        for entry in pf.get("data", []):
            for code, val in entry.items():
                subs.setdefault(code, []).append(val)
        datafield(str(pf.get("field") or "260"),
                  ind1=(pf.get("i1") or " "), ind2=(pf.get("i2") or " "),
                  **{c: " ".join(v) for c, v in subs.items()})

    extent, details, dimensions = uw_physical_subfields(
        (data.get("physical_descriptions") or [""])[0])
    datafield("300", a=extent, b=details, c=dimensions)

    for note in (data.get("display_notes") or []):
        datafield("500", a=note)
    return rec


def run_uwmad(cfg, server, batch, show_n=None):
    """UW equivalent of run_zoom/run_sru/run_ehive: one fielded search per probe,
    then a per-record JSON fetch for each candidate.

    The count reported is the number of candidates actually handed back -- after
    uw_confirms has dropped identifier hits the record does not bear out -- so a
    review.tsv line counts real candidates rather than the relevance ranking's
    suggestions."""
    results = []
    for key, plist in batch:
        probelist = []
        for keytype, value, params in plist:
            recs = []
            for mms in uw_search(server["conn"], params,
                                 probe_depth(server, keytype, show_n)):
                time.sleep(server["qsleep"])
                data = uw_record(server["conn"], mms)
                if data is None or not uw_confirms(data, keytype, value):
                    continue
                recs.append(marc_element_to_binary(uw_to_marcxml(data)))
                # An identifier key is a lookup: one confirmed record settles it.
                if keytype in IDENTIFIER_KEYS:
                    break
            probelist.append((keytype, value, len(recs), recs))
            time.sleep(server["qsleep"])
        results.append((key, probelist))
    return results


def _subfields(rec, tag, codes):
    out = []
    for df in rec.findall(f"{{{MARC_NS}}}datafield"):
        if df.get("tag") == tag:
            for sf in df.findall(f"{{{MARC_NS}}}subfield"):
                if sf.get("code") in codes:
                    out.append(sf.text or "")
    return out


def parse_record(cfg, record_bytes):
    """Parse one binary MARC record -> its MARCXML <record> Element, or None.

    yaz-marcdump reads a file (not stdin), so the record is written to a temp
    file in the harvest state dir first.
    """
    tmp = os.path.join(cfg["state"], "_verify.marc")
    with open(tmp, "wb") as fh:
        fh.write(record_bytes)
    xml = subprocess.run(
        [YAZ_MARCDUMP, "-l", "9=97", "-i", "marc", "-o", "marcxml", tmp],
        capture_output=True,
    ).stdout
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return None
    return root if root.tag.endswith("record") else root.find(f"{{{MARC_NS}}}record")


def is_artwork_reproduction(rec):
    """True if a MARCXML <record> describes a reproduction of an artwork, not a
    book: graphic material (leader/06 'k') with a 655 genre "Reproductions".

    NYARC's catalogue includes the Frick Art Reference Library Photoarchive, a
    record per photograph of a painting or drawing, titled with the artwork's
    title. Short titles shared with an artists' book ("The Swimmer", "Jacob's
    Ladder") pass the title check outright, and their 100 is the painter, so 34
    books came to be credited to Degas, Courbet or Blake (#145). Both tests are
    needed: other graphic-material records in the collection (trading cards, a
    Fluxus box) are artists' books."""
    if rec is None:
        return False
    leader = rec.find(f"{{{MARC_NS}}}leader")
    if leader is None or (leader.text or "")[6:7] != "k":
        return False
    return any(v.strip().lower().startswith("reproductions")
               for v in _subfields(rec, "655", ("a",)))


def isbn13(raw):
    """An ISBN-10 or ISBN-13 as its ISBN-13, check digit recomputed, or None.
    Comparing in one form lets a record's ISBN-10 confirm a CSV's ISBN-13."""
    d = re.sub(r"[^0-9X]", "", (raw or "").upper())
    # An X is only ever an ISBN-10's check digit: anywhere else the value is
    # malformed (a Zotero typo), and must not reach int() and stop the run.
    if re.fullmatch(r"\d{9}[\dX]", d):
        body = "978" + d[:9]
    elif re.fullmatch(r"\d{13}", d):
        body = d[:12]
    else:
        return None
    s = sum(int(c) * (1 if i % 2 == 0 else 3) for i, c in enumerate(body))
    return body + str((10 - s % 10) % 10)


def record_isbns(rec):
    """Every ISBN a MARCXML <record> carries in 020 ($a, the cancelled $z, and
    K10plus's hyphenated $9), as ISBN-13s. Every ISBN-shaped run in a subfield
    counts, wherever it sits: catalogues put a label before it ("ISBN
    1893125564"), space its groups ("0 87130 339 3") or attach a qualifier
    ("0871303393(v.2)"), and reading only the first token would fail a correct
    record and let --prune delete it."""
    out = set()
    for v in _subfields(rec, "020", ("a", "z", "9")):
        for m in _ISBN_RUN.finditer((v or "").upper()):
            # The whole run, for spaced groups; each spaced piece, for two
            # ISBNs side by side ("0871303393 9780871303397").
            run = m.group()
            for cand in [run] + (run.split() if " " in run else []):
                if i := isbn13(cand):
                    out.add(i)
    return out


# A digit, then digits, hyphens or single spaces before a digit, then a digit
# or X: an ISBN-10 or -13 with its separators. isbn13() keeps only candidates
# of exactly 10 or 13 characters once the separators are gone.
_ISBN_RUN = re.compile(r"[0-9](?:[0-9-]| (?=[0-9]))*[0-9X]")


def identifier_confirmed(rec, keytype, value):
    """False if an identifier hit is a record that doesn't carry the identifier.

    An identifier hit skips verify_title, which is only safe if the server
    really matched the identifier. LC doesn't always: it answered ISBN
    1893125564 (*Deus ex machina*) with a 2026 novel whose record has neither
    that ISBN nor its ISBN-13 (#261). Only ISBNs are checked. A UNC bib number
    is the record's own id, and uwmad already confirms an OCLC number against
    the record it fetches (uw_confirms)."""
    if keytype != "isbn":
        return True
    if rec is None:  # a record yaz couldn't parse can't show its ISBN
        return False
    want = isbn13(value)
    return want is None or want in record_isbns(rec)


def control_number(rec):
    """A MARCXML <record>'s 001, stripped, or "" (eHive records have none)."""
    cf = rec.find(f"{{{MARC_NS}}}controlfield[@tag='001']")
    return (cf.text or "").strip() if cf is not None else ""


def record_999(rec, code):
    """One subfield of a record's 999 (our stamp), or ""."""
    v = _subfields(rec, "999", (code,))
    return (v[0] or "").strip() if v else ""


def load_rejects(paths):
    """The hand-kept reject lists (#261): {canonicalKey: [(server, controlNumber)]}.

    A row names a record a person has found to describe another work. `server`
    is the record's 999 $d (the server it came from), `controlNumber` its 001;
    either may be left empty to match any value, so an empty pair rejects every
    record for that key. `paths` is one path or a list; a missing file is no
    rejects."""
    rejects = {}
    for path in [paths] if isinstance(paths, str) else (paths or ()):
        if not os.path.exists(path):
            continue
        with open(path, newline="", encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                key = (r.get("canonicalKey") or "").strip()
                if key:
                    rejects.setdefault(key, []).append(
                        ((r.get("server") or "").strip(),
                         (r.get("controlNumber") or "").strip()))
    return rejects


def is_rejected(rejects, key, server, rec):
    """True if the reject list names this record for this key."""
    cn = control_number(rec)
    return any((not s or s == server) and (not c or c == cn)
               for s, c in rejects.get(key, ()))


def load_fallbacks(rejects, premerged, manual):
    """{key: record} of the pre-keyed records that stand in for a key whose
    harvested record is dropped: its --premerged record, else its manual one,
    leaving out any the reject lists name. combine() merges them in the same
    order; prune() and merge_archives.py put one in a dropped record's place."""
    fallbacks = {}
    for path in (premerged, manual):
        for key, rec in read_keyed_records(path):
            if not is_rejected(rejects, key, record_999(rec, "d"), rec):
                fallbacks.setdefault(key, rec)  # premerged before manual
    return fallbacks


def prune(cfg):
    """Delete from the committed record directory every record the reject list
    names, whose identifier hit doesn't carry the identifier, or whose title hit
    on a generic title fails the #193 guard (generic_title_refused), putting in
    its place the key's --premerged or manual record where it has one.

    combine() applies the same three rules when it rebuilds the directory, but a
    rebuild needs the gitignored harvest state, and rebuilding from stale state
    loses records. prune() only touches the files it must, so it is the safe way
    to apply a new reject-list row to the committed directory. It falls back as
    combine() does: a key whose harvested record is dropped gets its premerged
    record, else its manual one, unless that is rejected too. A fallback that is
    the very record on disk is kept, since combine() doesn't check identifiers
    on pre-keyed records.

    It also splits any subfield with literal delimiters in a record it keeps
    (split_literal_delimiters, #276), as writing the record anew would."""
    out = cfg["out"].rstrip("/")
    if not os.path.isdir(out):
        sys.exit(f"--prune needs a record directory, not {out}")
    rejects = load_rejects(cfg["rejected"])
    ET.register_namespace("", MARC_NS)
    fallbacks = load_fallbacks(rejects, cfg.get("premerged"), cfg["manual"])
    rowmap = {row_key(r): r for r in read_rows(cfg)}
    removed, replaced, repaired = [], [], []
    for name, data in iter_record_files(out):
        rec = ET.fromstring(data).find(f"{{{MARC_NS}}}record")
        if rec is None:
            continue
        key = record_key(rec)
        if is_rejected(rejects, key, record_999(rec, "d"), rec):
            why = "on the reject list"
        elif not identifier_confirmed(rec, record_999(rec, "c"), record_999(rec, "b")):
            why = f"{record_999(rec, 'c')} {record_999(rec, 'b')} not in the record"
        elif generic_title_refused(cfg, rec, rowmap.get(key), record_999(rec, "c")):
            why = "generic title fails the #193 guard"
        else:
            if split_literal_delimiters(rec):
                with open(os.path.join(out, name), "w", encoding="utf-8") as fh:
                    fh.write(record_document(rec))
                repaired.append(key)
            continue
        path = os.path.join(out, name)
        fallback = fallbacks.get(key)
        if fallback is None:
            os.remove(path)
            removed.append((key, why))
            continue
        doc = record_document(fallback)
        if doc == data.decode("utf-8"):
            continue
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(doc)
        replaced.append((key, why))
    for key, why in removed:
        print(f"  removed {key}: {why}")
    for key, why in replaced:
        print(f"  replaced {key} with its premerged/manual record: {why}")
    for key in repaired:
        print(f"  repaired {key}: split subfields at literal delimiters")
    print(f"pruned {len(removed)} records from {out}, "
          f"replaced {len(replaced)} with a fallback, repaired {len(repaired)}")


def decode_record(cfg, record):
    """Parse one MARC record -> (full title, main title, authors, year), titles
    and authors normalized. record is binary MARC bytes or an Element that
    parse_record already returned (None included), so a caller holding the
    parse need not run yaz-marcdump again."""
    rec = parse_record(cfg, record) if isinstance(record, bytes) else record
    if rec is None:
        return "", "", "", None
    title = norm(" ".join(_subfields(rec, "245", ("a", "b"))))
    # Main title only (245 $a before any ':' subtitle), so a CSV title that omits
    # a long catalogue subtitle can still match -- common for exhibition catalogs.
    main = main_title(" ".join(_subfields(rec, "245", ("a",))))
    authors = norm(" ".join(
        _subfields(rec, "100", ("a",)) + _subfields(rec, "110", ("a",)) +
        _subfields(rec, "700", ("a",)) + _subfields(rec, "710", ("a",))))
    year = None
    for tag in ("260", "264"):
        for c in _subfields(rec, tag, ("c",)):
            m = re.search(r"\d{4}", c)
            if m:
                year = m.group(0)
                break
        if year:
            break
    return title, main, authors, year


def generic_main_title(row):
    """True if the CSV row's main title names no work (GENERIC_TITLE, #193)."""
    return bool(GENERIC_TITLE.match(main_title(row.get("title") or "")))


def creator_names(creators):
    """(surname, initial) for each creator in the CSV 'creators' column, folded
    (fold). A name with a comma is "Surname, Forenames" ("Chen, Julie",
    "Van der Zee, James"); one without is "Forenames Surname", its surname the
    last word. A trailing "Jr."-style suffix is dropped first, so "Sam
    Francis, Jr." is not read as surname "Sam Francis". The initial is empty
    when the name gives no forename. Names with no surname are skipped."""
    out = []
    for name in (creators or "").split(";"):
        toks = name.split()
        while len(toks) > 1 and norm(toks[-1]) in NAME_SUFFIXES:
            toks.pop()
        name = " ".join(toks).strip(" ,")
        if "," in name:
            sur, _, fore = name.partition(",")
        else:
            *fore, sur = name.split() or [""]
            fore = " ".join(fore)
        sur, fore = fold(sur), fold(fore)
        if sur:
            out.append((sur, fore[:1]))
    return out


def names_creator(rec, creators):
    """True if a personal-name 100/700 $a names any of the CSV's creators
    (creator_names), not just the first: the artist is not always listed
    first. The heading's surname part ("Surname, Forenames", or the whole
    heading when there is no comma) must end in the CSV surname as words --
    norm() splits "O'Keeffe" and "Smith-Jones", and "Van der Zee, James" ends
    in "zee" -- and, where both sides give a forename, the initials agree. The
    initial is what keeps Sam Francis off Michelle Francis's book, and Norman
    Lewis off Perry Lewis's. Accents are folded on both sides (fold)."""
    names = creator_names(creators)
    for heading in _subfields(rec, "100", ("a",)) + _subfields(rec, "700", ("a",)):
        sur, _, fore = heading.partition(",")
        sur, fore = fold(sur), fold(fore)
        for surname, initial in names:
            if not re.search(rf"(^| ){re.escape(surname)}$", sur):
                continue
            if initial and fore and fore[0] != initial:
                continue
            return True
    return False


def generic_full_title(rec):
    """A record's 245 $a $b $n $p, normalized, in field order. The generic
    guard reads the part number and name too, which decode_record's title
    leaves out: "Untitled. $n v. 2" is volume 2, not the plain "Untitled"."""
    return norm(" ".join(_subfields(rec, "245", ("a", "b", "n", "p"))))


def record_year_span(rec):
    """The record's year span (year_span): the first 260/264 $c that gives
    one, else the 008 date1 (bytes 7-10), which a record dated only there, or
    with a $c such as "[19--?]", still carries."""
    for tag in ("260", "264"):
        for c in _subfields(rec, tag, ("c",)):
            span = year_span(c)
            if span:
                return span
    for cf in rec.findall(f"{{{MARC_NS}}}controlfield"):
        if cf.get("tag") == "008":
            return year_span((cf.text or "")[7:11])
    return None


def generic_title_ok(cfg, record, row):
    """For a CSV title or record title GENERIC_TITLE matches as a whole: True
    if the CSV's full title and the record's full title (245 $a $b $n $p,
    generic_full_title) are both generic, with the same numbers
    (title_numbers), the record names a CSV creator in a 100/700
    (names_creator), and its year span (record_year_span) comes within
    DEEP_YEAR_SLACK of the CSV's (year_span, so a "199-?" date is the 1990s). A
    generic record never matches a CSV title that names a work, subtitle
    included: "Untitled" by Ruscha, 1963, is not *Twentysix gasoline stations*,
    nor "Untitled: after, after ; after all". Only personal names count: a
    corporate "surname" such as "Press" matches unrelated records (see
    verify_title). A side with no title, creator or year cannot corroborate, so
    it fails."""
    rec = parse_record(cfg, record) if isinstance(record, bytes) else record
    if rec is None:
        return False
    rtitle = generic_full_title(rec)
    ctitle = norm(row.get("title") or "")
    if not (GENERIC_TITLE.match(ctitle) and GENERIC_TITLE.match(rtitle)):
        return False
    if title_numbers(rtitle) != title_numbers(ctitle):
        return False
    rspan = record_year_span(rec)
    cspan = year_span(row.get("date") or "")
    if not (rspan and cspan):
        return False
    if not names_creator(rec, row.get("creators") or ""):
        return False
    return spans_agree(rspan, cspan, DEEP_YEAR_SLACK)


def generic_record_title(cfg, record):
    """True if a record's full title names no work (GENERIC_TITLE, #193)."""
    rec = parse_record(cfg, record) if isinstance(record, bytes) else record
    return rec is not None and bool(GENERIC_TITLE.match(decode_record(cfg, rec)[0]))


def generic_title_refused(cfg, rec, row, keytype):
    """True if a title-keyed record fails verify_title where the CSV row's main
    title or the record's title is generic. combine() and prune() drop such a
    record, so one accepted before the #193 guard doesn't survive a rebuild.
    Identifier hits and pre-keyed records are not judged by title, so they are
    left alone."""
    return (keytype in TITLE_KEYS and row is not None
            and (generic_main_title(row) or generic_record_title(cfg, rec))
            and not verify_title(cfg, rec, row))


# How alike two surnames must be to be one name spelled two ways
# ("Raetz"/"Rätz", "Nuzzoleze"/"Nuzzolese").
SURNAME_ALIKE = 0.8
# Last words of a corporate creator, which creator_names() reads as a surname.
# "Press" is in half the publishers there are, so it names nobody.
CORPORATE_WORDS = {"press", "group", "firm", "gallery", "workshop", "studio",
                   "museum", "center", "centre", "collection", "books", "editions"}


def names_creator_loosely(rec, creators):
    """True if a record names any of the CSV's creators: the surname as words in
    a 1xx/7xx $a, the 245 $c or the publisher (260/264 $b), or a personal
    heading whose surname is nearly the same (SURNAME_ALIKE) with the same
    forename initial, where both sides give one, or whose surname and first
    forename are both words of the CSV's creators, in any order ("Natalia
    Zapella artist", "photographer, Hilary, author Powell")."""
    names = [(s, i) for s, i in creator_names(creators) if s not in CORPORATE_WORDS]
    words = set(fold(creators).split())
    text = [fold(v) for tag, codes in (
                ("100", "a"), ("110", "ab"), ("111", "a"), ("700", "a"),
                ("710", "ab"), ("711", "a"), ("245", "c"), ("260", "b"),
                ("264", "b"))
            for v in _subfields(rec, tag, tuple(codes))]
    if any(re.search(rf"(^| ){re.escape(sur)}( |$)", t)
           for sur, _i in names for t in text):
        return True
    for heading in _subfields(rec, "100", ("a",)) + _subfields(rec, "700", ("a",)):
        sur, _, fore = heading.partition(",")
        sur, fore = fold(sur), fold(fore)
        if sur and fore and {*sur.split(), fore.split()[0]} <= words:
            return True
        for surname, initial in names:
            if initial and fore and fore[0] != initial:
                continue
            if difflib.SequenceMatcher(None, sur, surname).ratio() >= SURNAME_ALIKE:
                return True
    return False


def author_ok(cfg, record, row):
    """The author check for a hit on the title alone (#229), which the server
    did not make. True if the CSV has no creator, or the record names one
    (names_creator_loosely). A record that names only other people is another
    work with the same title: Roger Ballen's *Outland* is not Dupuis-Bourret's.
    One that names no person must agree on the year within DEEP_YEAR_SLACK, and
    a side with no year cannot. "Various" is no person (eHive).

    It is asked only when a record is selected, never by prune() or combine():
    it also refuses a few right records, such as one that credits only the
    author of a book the CSV credits to its designer, and those a person has
    kept must stay."""
    rec = parse_record(cfg, record) if isinstance(record, bytes) else record
    if rec is None:
        return False
    creators = row.get("creators") or ""
    if not creator_names(creators) or names_creator_loosely(rec, creators):
        return True
    people = _subfields(rec, "100", ("a",)) + _subfields(rec, "700", ("a",))
    if any(not fold(p).startswith("various") for p in people):
        return False
    rspan, cspan = record_year_span(rec), year_span(row.get("date") or "")
    return bool(rspan and cspan and spans_agree(rspan, cspan, DEEP_YEAR_SLACK))


# How far a title hit's year may be from the CSV's before the record is another
# edition or another work, whoever published it (#272). Nearer than that, a
# catalogue and Zotero often just date one book differently.
YEAR_FAR = 10
# Words that don't tell one publisher from another, with the stand-ins for none
# ("s.n.", "Publisher not identified", "The artist").
PUBLISHER_WORDS = CORPORATE_WORDS | set(
    "publisher publishers publishing publications published pub not identified "
    "sn artist artists author authors self edition editions editore editeur "
    "ed eds verlag verl galerie galleria galeria book studios inc ltd co "
    "company distributed distributor printed by the and of for in at with "
    "der die das und de la le les du des et il di del el".split())


def publisher_words(text):
    """The words of a publisher statement that tell it from another, folded,
    with the initials of each name ("Visual Studies Workshop" is also "vsw")."""
    words = set()
    for name in re.split(r"[;:]", text or ""):
        toks = fold(name).split()
        new = {t for t in toks if len(t) > 1 and t not in PUBLISHER_WORDS}
        words |= new
        if len(toks) > 2 and new:
            words.add("".join(t[0] for t in toks))
    return words


def record_years(rec):
    """Every year span the record gives for the book: record_year_span, each
    year in a 260/264 $c, and the 008's date1 and date2. Date2 is the original's
    date in a reprint (008/06 "r") and the copyright date in a "t". In an "e" it
    is a month and day, so it is left out. A set or a doubtful date ("m", "q")
    covers all the years between the two."""
    spans = [record_year_span(rec)]
    for tag in ("260", "264"):
        for c in _subfields(rec, tag, ("c",)):
            spans += [year_span(y) for y in re.findall(r"\d{4}", c)]
    for cf in rec.findall(f"{{{MARC_NS}}}controlfield"):
        if cf.get("tag") == "008":
            f = cf.text or ""
            first = year_span(f[7:11])
            second = year_span(f[11:15]) if f[6:7] != "e" else None
            spans += [first, second]
            if f[6:7] in ("m", "q") and first and second and second[1] < 9999:
                spans.append((first[0], second[1]))
    return [s for s in spans if s]


def year_ok(cfg, record, row):
    """The year check for a title-keyed hit (#272), so that a later edition, a
    digital copy or another work with the same title and author isn't taken for
    the book. True if either side has no year, or any of the record's years
    (record_years) is within DEEP_YEAR_SLACK of the CSV's. A record further off
    is refused if it is more than YEAR_FAR years away, or if both sides name a
    publisher and the names share no word (publisher_words).

    Like author_ok, it is asked only when a record is selected, never by prune()
    or combine(): it refuses some records of the right book, and those a person
    has kept must stay."""
    rec = parse_record(cfg, record) if isinstance(record, bytes) else record
    if rec is None:
        return False
    cspan = year_span(row.get("date") or "")
    rspans = record_years(rec)
    if not (cspan and rspans):
        return True
    if any(spans_agree(r, cspan, DEEP_YEAR_SLACK) for r in rspans):
        return True
    if not any(spans_agree(r, cspan, YEAR_FAR) for r in rspans):
        return False
    theirs = publisher_words("; ".join(
        _subfields(rec, "260", ("b",)) + _subfields(rec, "264", ("b",))))
    ours = publisher_words(row.get("publisher") or "")
    return not (theirs and ours) or bool(theirs & ours)


def verify_title(cfg, record, row):
    """True if a title-keyed record plausibly describes the CSV item.

    A strong title match is taken on its own (select_record asks year_ok and
    author_ok besides); in the weak band the publication year must corroborate.
    (Author surname is deliberately not used as a corroborator: corporate
    "surnames" like "Press" match unrelated records -- e.g. "The artist
    publisher" wrongly matching "The artist in Edo".)"""
    rtitle, rmain, _rauthors, ryear = decode_record(cfg, record)
    ctitle = norm(row.get("title") or "")
    cmain = main_title(row.get("title") or "")
    if not rtitle or not ctitle:
        return False
    if GENERIC_TITLE.match(ctitle) or GENERIC_TITLE.match(rtitle):
        return generic_title_ok(cfg, record, row)
    full = difflib.SequenceMatcher(None, rtitle, ctitle).ratio()
    if full >= TITLE_STRONG:
        return True
    # A generic main title with a real subtitle: only the full title can tell
    # two "Untitled: ..." works apart, so the main-title weak band is off.
    if GENERIC_TITLE.match(cmain):
        return False
    # Weak band: the publication year must corroborate. Main-title agreement
    # (CSV title vs record 245 $a sans subtitle) may satisfy the weak band -- this
    # reaches exhibition catalogs whose 245 carries a long subtitle the CSV omits
    # -- but never grants acceptance on its own, so a generic series title
    # ("Book as art") cannot be stamped onto the wrong installment by year.
    main = (difflib.SequenceMatcher(None, rmain, cmain).ratio()
            if rmain and cmain else 0.0)
    if max(full, main) < TITLE_WEAK:
        return False
    cyear = year_of(row.get("date") or "")
    return bool(cyear and ryear == cyear)


def verify_deep(cfg, record, row):
    """verify_title for a candidate ranked below the server's trusted window.

    Stricter on both sides of the band, without touching either threshold:
    the full title must clear TITLE_STRONG (no weak band -- deep in a long list
    it accepts the wrong installment of a series, "Perspectives II" for
    "Perspectives IV"), and the record's year must be within DEEP_YEAR_SLACK of
    the CSV's (a strong title match alone accepts a 2010 "Sans titre" for every
    untitled book). A side with no year cannot corroborate, so it fails."""
    rtitle, _rmain, _rauthors, ryear = decode_record(cfg, record)
    ctitle = norm(row.get("title") or "")
    cyear = year_of(row.get("date") or "")
    if rtitle and ctitle and (GENERIC_TITLE.match(ctitle)
                              or GENERIC_TITLE.match(rtitle)):
        # The guard reads the year itself, from 008 and decades too.
        return generic_title_ok(cfg, record, row)
    if not (rtitle and ctitle and ryear and cyear):
        return False
    if difflib.SequenceMatcher(None, rtitle, ctitle).ratio() < TITLE_STRONG:
        return False
    return abs(int(ryear) - int(cyear)) <= DEEP_YEAR_SLACK


def harvest(cfg, limit=None, servers=None):
    os.makedirs(cfg["state"], exist_ok=True)
    rows = read_rows(cfg)
    rowmap = {row_key(r): r for r in rows}
    ok_keys, attempted = load_state(cfg)
    # Pre-keyed records (e.g. re-keyed held MARC) are already resolved: skip them
    # on every server; combine() merges them back in.
    for key, _rec in read_keyed_records(cfg.get("premerged")):
        ok_keys.add(key)

    for server in (servers or SERVERS):
        name = server["name"]
        targets = server_targets(rows, server)
        pending = [(k, p) for (k, p) in targets
                   if k not in ok_keys and (k, name) not in attempted]
        if limit:
            pending = pending[:limit]
        print(f"[{name}] candidates={len(targets)} already_ok={len(ok_keys)} "
              f"this_run={len(pending)}")

        proto = server.get("protocol", "z3950")
        bsize = server["batch"]
        for start in range(0, len(pending), bsize):
            batch = pending[start:start + bsize]

            if proto == "sru":
                results = run_sru(cfg, server, batch)
            elif proto == "uwmad":
                results = run_uwmad(cfg, server, batch)
            elif proto == "ehive":
                results = run_ehive(cfg, server, batch)
            else:
                # zoomfetch tags every record with its job id, so there is no
                # positional alignment to break (issue #85): the only failure mode
                # left is a hung driver, which returns None -> defer the whole
                # batch to the next run rather than crash the resumable harvest.
                results = run_zoom(cfg, server, batch)
                if results is None:
                    print(f"  !! [{name}] batch at {start}: zoomfetch timed out; "
                          f"deferring to next run", file=sys.stderr)
                    continue

            # Select/verify a record per item (identifier hits trusted, title
            # hits verified against the CSV). A "defer" item had a probe the driver
            # never answered (connection dropped mid-batch); leave it unrecorded so
            # it stays pending and retries next run, rather than logging a false miss.
            accepted, rows_out, reviews = [], [], []
            for key, probelist in results:
                status, kt, value, rec, _n, review = select_record(
                    cfg, key, probelist, rowmap, window=server["show_n"],
                    server=name)
                if status == "defer":
                    continue
                rows_out.append((key, kt, value, status))
                if status == "ok":
                    accepted.append((key, rec))
                if review:
                    rows_out_kt = kt if status == "ok" else ""
                    reviews.append((key, rows_out_kt, value if status == "ok" else "",
                                    review))

            data = b"".join(rec for _k, rec in accepted)
            if count_records(data) != len(accepted):
                print(f"  !! [{name}] batch at {start}: {count_records(data)} "
                      f"records but {len(accepted)} accepted -- ABORT to avoid "
                      f"misaligned itemKeys", file=sys.stderr)
                sys.exit(2)

            with open(cfg["combined"], "ab") as fh:
                fh.write(data)
            with open(cfg["manifest"], "a") as mf, \
                    open(cfg["missing"], "a") as miss, \
                    open(cfg["review"], "a") as rev:
                for key, kt, value, status in rows_out:
                    mf.write(f"{key}\t{name}\t{kt}\t{value}\t{status}\n")
                    if status != "ok":
                        miss.write(f"{key}\t{name}\t{value}\tnot found / not verified\n")
                for key, kt, value, reason in reviews:
                    rev.write(f"{key}\t{name}\t{kt}\t{value}\t{reason}\n")

            for key, _rec in accepted:
                ok_keys.add(key)  # later servers skip items resolved here

            print(f"  [{name}] batch {start // bsize}: {len(batch)} queried, "
                  f"{len(accepted)} kept, {len(batch) - len(accepted)} missing")
            if start + bsize < len(pending):
                time.sleep(server["bsleep"])

    combine(cfg)


def combine(cfg):
    """Build the output MARCXML <collection>: stamp the canonical key into 999 $a
    on each harvested record, then merge the pre-keyed --premerged and manual
    records. Runs even with no harvested records yet (premerged/manual only) -- so
    the held baseline can be produced before the non-held harvest has run."""
    ET.register_namespace("", MARC_NS)

    have_harvest = os.path.exists(cfg["combined"]) and os.path.getsize(cfg["combined"]) > 0
    if not have_harvest and not os.path.exists(cfg.get("premerged") or "") \
            and not os.path.exists(cfg["manual"]):
        print("no combined.marc, premerged or manual records -- nothing to combine",
              file=sys.stderr)
        return

    if have_harvest:
        raw = subprocess.run(
            # Both servers send UTF-8 bytes; just mark leader/09 'a' (97). No transcode.
            [YAZ_MARCDUMP, "-l", "9=97", "-i", "marc", "-o", "marcxml", cfg["combined"]],
            capture_output=True, text=True,
        ).stdout
        root = ET.fromstring(raw)
        records = root.findall(f"{{{MARC_NS}}}record")
    else:
        root = ET.Element(f"{{{MARC_NS}}}collection")
        records = []

    harvested_keys = set()
    n_reproductions = 0
    rejects = load_rejects(cfg["rejected"])
    n_rejected = n_harvest_rejected = n_unconfirmed = n_generic = 0
    rowmap = {row_key(r): r for r in read_rows(cfg)}
    if records:
        # Manifest ok rows, in retrieval order, as (itemKey, server, keytype, value).
        # Current format is 5 cols (itemKey, server, keytype, value, status); tolerate
        # the older 4-col (itemKey, keytype, value, status) and 3-col bib-only
        # (itemKey, value, status) formats, attributing both to the UNC server.
        ok_rows = []
        for line in open(cfg["manifest"]):
            c = line.rstrip("\n").split("\t")
            if c[-1] != "ok":
                continue
            if len(c) >= 5:
                ok_rows.append((c[0], c[1], c[2], c[3]))
            elif len(c) == 4:
                ok_rows.append((c[0], "unc", c[1], c[2]))
            else:
                ok_rows.append((c[0], "unc", "bib", c[1]))
        if len(ok_rows) != len(records):
            print(f"FATAL: {len(records)} records vs {len(ok_rows)} ok manifest rows; "
                  f"refusing to stamp itemKeys", file=sys.stderr)
            sys.exit(3)

        for rec, (key, server, keytype, value) in zip(records, ok_rows):
            # Accepted before select_record learned to refuse photographs of
            # artworks: drop it here, so a rebuild from older state doesn't
            # bring the record back. The item then has no harvested record.
            if is_artwork_reproduction(rec):
                root.remove(rec)
                n_reproductions += 1
                continue
            # Likewise a record a person has rejected (#261), and an identifier
            # hit accepted before select_record checked the record carries it.
            if is_rejected(rejects, key, server, rec):
                root.remove(rec)
                n_rejected += 1
                n_harvest_rejected += 1
                continue
            if not identifier_confirmed(rec, keytype, value):
                root.remove(rec)
                n_unconfirmed += 1
                continue
            # And a title hit on a generic title accepted before the #193 guard.
            if generic_title_refused(cfg, rec, rowmap.get(key), keytype):
                root.remove(rec)
                n_generic += 1
                continue
            harvested_keys.add(key)
            # Strip any pre-existing 999 the source catalogue stamped (999 is a
            # locally-defined field; NYARC populates it with staff data -- #95)
            # so each record carries exactly one 999 = our canonical join key.
            for old in rec.findall(f"{{{MARC_NS}}}datafield[@tag='999']"):
                rec.remove(old)
            df = ET.SubElement(rec, f"{{{MARC_NS}}}datafield")
            df.set("tag", "999"); df.set("ind1", " "); df.set("ind2", " ")
            # $a join key (canonical), $b resolving value, $c key type, $d server.
            for code, val in (("a", key), ("b", value), ("c", keytype), ("d", server)):
                sf = ET.SubElement(df, f"{{{MARC_NS}}}subfield")
                sf.set("code", code); sf.text = val

    # Merge pre-keyed records (each already carrying its 999 $a): first the
    # --premerged file (e.g. the re-keyed lib-1 held MARC), then the hand-supplied
    # manual records for items no reachable catalogue serves. A harvested record
    # for the same key wins (freshly verified), so skip keys already present.
    n_premerged = 0
    for key, rec in read_keyed_records(cfg.get("premerged")):
        if is_rejected(rejects, key, record_999(rec, "d"), rec):
            n_rejected += 1
            continue
        if key not in harvested_keys:
            root.append(rec)
            harvested_keys.add(key)
            n_premerged += 1
    n_manual = 0
    for key, mrec in read_keyed_records(cfg["manual"]):
        if is_rejected(rejects, key, record_999(mrec, "d"), mrec):
            n_rejected += 1
            continue
        if key not in harvested_keys:
            root.append(mrec)
            harvested_keys.add(key)
            n_manual += 1

    # Emit a per-record store (#81), not one big <collection> file: one <key>.xml
    # per record, read by queries/marc.rq via nested Folder -> XML
    # triplifiers. Diffable (a re-harvest that changes one record touches one file).
    n_archive, n_nokey = write_records(root.findall(f"{{{MARC_NS}}}record"), cfg["out"])
    n_harvested = (len(records) - n_reproductions - n_harvest_rejected
                   - n_unconfirmed - n_generic)
    total = n_harvested + n_premerged + n_manual
    if n_reproductions:
        print(f"  dropped {n_reproductions} harvested records of artwork "
              f"reproductions (is_artwork_reproduction)", file=sys.stderr)
    if n_rejected:
        print(f"  dropped {n_rejected} records on the reject list "
              f"({', '.join(os.path.basename(p) for p in cfg['rejected'])})", file=sys.stderr)
    if n_generic:
        print(f"  dropped {n_generic} title hits on a generic title that fail "
              f"the #193 guard (generic_title_ok)", file=sys.stderr)
    if n_unconfirmed:
        print(f"  dropped {n_unconfirmed} identifier hits that don't carry "
              f"the identifier (identifier_confirmed)", file=sys.stderr)
    print(f"wrote {cfg['out']}: {n_harvested} harvested "
          f"+ {n_premerged} premerged "
          f"+ {n_manual} manual = {total} records -> {n_archive} archive entries "
          f"(canonical key in 999 $a)")
    if n_nokey:
        print(f"  WARNING: {n_nokey} records had no 999 $a and were dropped",
              file=sys.stderr)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--csv", required=True, help="input Zotero CSV")
    ap.add_argument("--out", required=True, help="output per-record directory (#81), or a .zip")
    ap.add_argument("--limit", type=int, help="only process first N pending per server")
    ap.add_argument("--combine", action="store_true",
                    help="just (re)build the output XML from existing harvest state")
    ap.add_argument("--prune", action="store_true",
                    help="only delete from the committed --out directory the records "
                    "the reject list names or whose identifier hit doesn't carry the "
                    "identifier, and split subfields with literal delimiters; needs no harvest state (#261)")
    ap.add_argument("--premerged", help="MARCXML of pre-keyed records (999 $a) to "
                    "skip during harvest and merge on combine (e.g. re-keyed held MARC)")
    ap.add_argument("--servers", help="comma-separated server names to query, in the "
                    "given order (default: all of SERVERS in their listed order). "
                    "Resumable state is per (item, server), so this only restricts "
                    "which servers run this pass -- e.g. --servers harvard,libris")
    args = ap.parse_args()
    cfg = make_cfg(args.csv, args.out, premerged=args.premerged)
    servers = None
    if args.servers:
        by_name = {s["name"]: s for s in SERVERS}
        names = [n.strip() for n in args.servers.split(",") if n.strip()]
        unknown = [n for n in names if n not in by_name]
        if unknown:
            ap.error(f"unknown server(s): {', '.join(unknown)}; "
                     f"known: {', '.join(by_name)}")
        servers = [by_name[n] for n in names]
    if args.prune:
        prune(cfg)
    elif args.combine:
        combine(cfg)
    else:
        harvest(cfg, limit=args.limit, servers=servers)
