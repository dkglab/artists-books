# MARC harvest track

`marc/` holds the Z39.50 MARC-harvest track: `marc_harvest.py`, the harvested
`*-marc/` record directories, the hand-supplied `reference-works-manual.xml`,
and `reference-works-unresolved.csv`. Resumable harvest state lives under
`marc/harvest/` (gitignored; only the committed `*-marc/` is a build product).

The harvest product is a **per-record directory** (#81), not one big
`<collection>` file: one pretty-printed `<key>.xml` MARCXML document per record,
named by the record's canonical key. It is committed as plain files so that
anyone can open a book's record on GitHub — `artists-books-marc/<key>.xml`,
where `<key>` is the last path segment of the book's URI — and a re-harvest that
changes one record shows up as a diff of that one file. `queries/marc.rq` reads
it with SPARQL-Anything's nested Folder→XML triplifiers, and copies it for the rules. (Until it was unpacked,
the same files were committed inside `*-marc.zip` archives, which GitHub can't
show; the scripts still accept a `.zip` wherever they take a record store, which
is the form the scratch runs under `harvest/` produce. `marc_to_archive.py`
converts a legacy monolithic `*-marc.xml` to either form without a re-harvest.)

Each record is stamped with a synthetic `999 $a <key>` join key: for the
artists' books this is the **canonical** key (the deduped lib 1∪2∪3 identity,
#82/#84); for the reference works it is the canonical key from the deduped
`reference-works.csv` (a lib-3 `itemKey`, which for the reference set is already
canonical).
The rules join MARC to the CSV rows on this key (read from the record's
999, not the entry filename). See
[`../zotero/README.md`](../zotero/README.md) for the database and
[`../README.md`](../README.md) for the canonical dedup + citation pipeline. For a field-level
analysis of the harvested artists'-book records see
[`../../docs/MARC-RECORDS.md`](../../docs/MARC-RECORDS.md).

## Fetch transport: the `zoomfetch` ZOOM driver (#85)

Z39.50 records are fetched by **`zoomfetch`**, a ~200-line C driver
(`zoomfetch.c`) built against the libyaz we already compile under
`tools/yaz-client/` — it talks the protocol over YAZ's **ZOOM** C API rather than
scripting the interactive `yaz-client`. It needs no new external dependency (just
a C compiler, already required to build YAZ); the Makefile compiles it with
`yaz-config --cflags/--libs` and installs it as `tools/yaz-client/bin/zoomfetch`
alongside `yaz-marcdump`.

`marc_harvest.py` opens one `zoomfetch` process per server batch (one persistent
`ZOOM_connection`, so the Init handshake is amortised across the batch) and pipes
it one job per line — `id⇥pqf-query⇥maxrecords`. For each job the driver emits
framed, length-prefixed blocks on stdout: `HITS⇥id⇥n`, then a `RECORD⇥id⇥index⇥bytelen`
header followed by exactly `bytelen` **raw ISO 2709 bytes** per record; a
server-side search diagnostic is `ERROR⇥id⇥code⇥msg` (a real miss) and a
connection-level failure is `FATAL⇥id⇥code⇥msg`, after which the driver stops so
the caller **defers** every unanswered job to the next run.

Because every record is tagged with its job `id`, there is no positional
reconstruction — which kills the old **"unalignable"** failure class at the root.
The former positional machinery (the `Number of hits:`/record-count consistency
checks, the batch back-off/retry, the per-item fallback, and UNC's `batch: 10`
workaround) is gone; the only remaining Z39.50 resilience is a subprocess timeout
that defers a hung driver rather than crashing the resumable harvest. The SRU art
libraries (Getty, Clark, NYARC, Harvard) are untouched — they already fetch over
clean HTTP/CQL via `sru_search()`. Encoding is unchanged: `zoomfetch` returns the
server's raw bytes and the UTF-8 / UNC leader-09 handling stays downstream
(`yaz-marcdump -l 9=97`).

## Artists'-book MARC harvest (canonical, #84)

The books harvest is keyed to the **canonical** artists'-book list at the
`sources/` root (`sources/artists-books.csv`, `canonicalKey` column), not the
per-library `zotero/` export, so it has its own explicit Makefile target (not the
`marc/%-marc` pattern rule). The ~1,286 books UNC already holds were
harvested under the old lib-1 keys; rather than re-harvest them, `rekey_held.py`
rewrites their `999 $a` from the lib-1 itemKey to the canonical key (via the CSV
`sourceKeys` map) into the frozen `artists-books-held-marc.xml` (kept as a single
`<collection>` file — it is a `--premerged` input, not a query-facing product).
`marc_harvest.py` then merges that file with `--premerged` (its keys skipped
during harvest, its records merged on `--combine`) and harvests only the ~6,619
**non-held** works. Because the non-held tail mostly lacks a UNC bib number and
ISBN, it falls to verified title / title-author matching — a large, slow,
resumable external run with a real miss rate; until it completes the committed
`artists-books-marc/` is the held baseline only.

```sh
# from sources/:
make -C sources -B marc/artists-books-marc   # -B: force the (slow) harvest
# regenerate the frozen held re-key (one-time, from the pre-#84 lib-1 MARC):
python3 marc/rekey_held.py --in-marc <pre-#84 lib-1 marc.xml> \
    --csv artists-books.csv --out marc/artists-books-held-marc.xml
```

#### Moving a held record

The held file is frozen, so when a dedup decision splits a Sloane book from its twin,
Sloane's record stays under the twin's key, and when it merges two books, the record stays
under the key that is gone (#212). `tools/staged-build/check_held.py` compares each
record's UNC bib (`999 $b`) with the catalogue link of the Zotero item, and fails the
build. It names each record that is in the wrong place, and each book that has none. To
put them right:

1. In `artists-books-held-marc.xml`, change the record's `999 $a` to the right key. If the
   record isn't there, the re-key left it out because another was already under that key.
   Copy it from the pre-#84 file, which has every record under its lib-1 key, and change
   its `999 $a`: `git show eed727cf^:sources/marc/artists-books-marc.xml`.
2. Do the same in `artists-books-marc/`, where each file is named after its key, and
   delete the file left under the old key.
3. If the right book had a harvested record, list that one in `artists-books-rejected.csv`.
   A harvested record wins over a held one, so a rebuild would otherwise bring it back.
4. Run `python3 marc/resolve_artstor.py --archive marc/artists-books-marc --out
   artstor-ssid.csv` and `make marc-prune`, from `sources/`, and rebuild the publishers and
   `citations.ttl`.
5. The twin has no record now. It was never harvested, because it seemed to have one.

`rekey_held.py`, run on the pre-#84 file, gives the same keys, so it can confirm the result.

### UW-Madison: a discovery layer as a harvest source (#99)

**UW-Madison's Kohler Art Library keeps a named "Artists' Book Collection"**, and
the UW System catalogue that describes it is reachable — but not as MARC. Its
Alma SRU is unpublished: the institution code is `01UWI_MAD` (readable off any
record's own `location_data`) and the Ex Libris endpoint rejects it, the same
off-by-default wall CARLI/SAIC presents. What *is* open is the catalogue's own
discovery layer at `search.library.wisc.edu`: a fielded advanced search
(`/search/catalog?title=…&names=…&identifiers=…&match=all`) plus a per-record
JSON document at `/catalog/<mms>.json`. Records are therefore **synthesized**
from that JSON, as eHive's are, and stamped `999 $d uwmad`.

It sits second-to-last in the waterfall, ahead of eHive only: a synthesized
record is thinner than real cataloguing, so it must never pre-empt a catalogue
that actually holds the work. It is also a *union* catalogue — confirmed hits
come back held at UW Milwaukee, Stevens Point and La Crosse as well as Madison.

Three things about this source are worth carrying to the next one:

**It makes the OCLC key work — the first target in the chain that does.** #99
measured OCLC retrieval as unreachable through every configured free target: LC
answers `@attr 1=1007` with `[114] Unsupported Use attribute`, and the Alma
tenants' `alma.oclc_control_number` silently matches everything. UW's
`identifiers` index does filter on an OCLC number, which is why `oclc` exists as
a keytype at all — and why it exists **only** here. Of the 713 OCLC-bearing
misses, 50 resolved.

**But its identifier index is relevance-ranked, not an exact key.** Searching
`identifiers=9999999999` — an OCLC number that does not exist — returns one
plausible-looking record (an unrelated Thai children's book) with no diagnostic.
This is the `alma.oclc_control_number` match-all trap in milder and more
dangerous form: milder because it returns one hit rather than the whole
catalogue, more dangerous because one hit *looks like* a successful lookup. So
`uw_confirms()` re-checks every identifier-key candidate against the retrieved
record's own `oclc_ids`/`isbns`, and that confirmation — not the search — is what
earns `oclc` its place in `IDENTIFIER_KEYS`. **A discovery layer's identifier
search is a suggestion; only the record confirms.**

**Search results are truncated; candidates must be re-fetched.** The results page
carries title, author and date and nothing else — publication data, extent,
notes, ISBNs and OCLC numbers all live in the per-record JSON. This is exactly
the lesson eHive taught (its search endpoint drops `publication_date`), now
arriving at a second, unrelated source, which is why it belongs here as a rule
rather than a per-source footnote: **a discovery layer's result list is a
shortlist, never a record.**

What the synthesis maps, and what it does not: `001` (the OCLC control number in
its prefixed `ocm`/`ocn`/`on` form, so the WorldCat link `identifiers.ttl` makes
from `001` is correct — unlike eHive, this source has a real one; where it does
not, no `001` is emitted rather than a fabricated one, per #130), `020`,
`100`/`700` with `$0` from `infocard_data`'s LC name-authority ids (role words at
the end of the author's name, as in `Chen, Julie, artist`, go in `$e`, #245), `245` split
on ISBD punctuation, `250`/`260`/`264` replayed verbatim from
`display_publication_data` (which is not a rendering but the actual MARC field,
indicators and subfields), `300` reconstructed into `$a`/`$b`/`$c` from the
flattened physical description, and `500` notes. Deliberately **no `520`**: this
catalogue's JSON exposes no summary or abstract field, and `display_notes` are
500-type cataloguer's notes, not a summary of the work. Books resolved here carry
no summary — an honest gap, not a bug.

`robots.txt` allows `/search/catalog` and `/catalog` for `User-agent: *`; the
harvest sends per-title lookups from a residual list, not a crawl, under a
descriptive `User-Agent` (`UW_UA`) so the operator can identify and throttle it.
Note that the same file carries a `User-agent: ClaudeBot / Disallow: /` rule.

```sh
# from sources/: residual -> uwmad run -> additive merge
python3 marc/residual_csv.py --csv artists-books.csv \
    --archive marc/artists-books-marc --out marc/harvest/residual-all.csv
python3 marc/marc_harvest.py --csv marc/harvest/residual-all.csv \
    --out marc/harvest/uwmad-residual.zip --servers uwmad
python3 marc/merge_archives.py --base marc/artists-books-marc \
    --add marc/harvest/uwmad-residual.zip --out marc/artists-books-marc \
    --premerged marc/artists-books-held-marc.xml
```

That pass took the committed records from **5,623 to 5,716** records (71.0% →
72.2% of the 7,920 canonical works): **93 of the 2,289 residual books with a
usable search key** — 50 by OCLC, 41 by verified title-author, 2 by ISBN. At
~1.7 s per book the full residual run is about an hour.

### eHive: the Visual Studies Workshop collection (#99)

The largest single hole in the MARC coverage is **Visual Studies Workshop** —
#99 measures it as more works than the next seven press clusters combined. No
amount of adding library catalogues reaches it, because VSW catalogues its
collection in **eHive**, a museum-collection CMS, not in a Z39.50/SRU library
catalogue. eHive is therefore the last entry in the `SERVERS` waterfall, with its
own `protocol: "ehive"`.

It differs from every other server in the chain in three ways worth knowing:

- **Credentials.** eHive's API needs a clientId/clientSecret/trackingId triple
  (Edit My Profile > API Keys in the eHive account), read from
  `EHIVE_CLIENT_ID`, `EHIVE_CLIENT_SECRET` and `EHIVE_TRACKING_ID` in the
  environment, or else from `~/.config/ehive.env` (`NAME=value` lines). They are
  secrets and must stay out of the repo. `ehive_client.py` holds the
  authorization dance — a POST that answers **303 with the access grant in a
  response header** (following the redirect loses it), then a GET to the token
  endpoint — and re-authorizes on the 401 that a token expiring mid-harvest
  produces. With no credentials set the server is simply skipped.
- **The account is the search scope.** `conn` is an API path rather than a host:
  every query is scoped to VSW's own account (3931), so a "catalogue" here is one
  institution's holdings. Search is relevance-ranked full text — there is no
  fielded author index to AND against, so the probe is the bare title and
  `verify_title` does the discriminating, exactly as it does for the
  single-common-word titles at SCAD.
- **The records are synthesized, not fetched.** eHive answers JSON objects, so
  `ehive_to_marcxml()` maps its fields onto the tags the rules read
  (100/700, 245, 264, 300, 520). `verify_title` judges by the 245 and the year in the 264. `combine()` stamps
  `999 $d ehive`, so a synthesized record stays distinguishable from real
  cataloguing in the committed records.

Two properties of eHive's data shape the result:

**Search results are truncated; candidates must be re-fetched.** The account
search endpoint returns only a subset of each record's fields — notably *without*
`publication_date`, `publisher`, `publication_place` or `edition`. Only
`/api/v2/objectrecords/{id}` returns the full record. This is easy to get wrong
in a way that quietly costs recall: a field census run over search results
concludes eHive has no dates (one `date_made` in 977 records), when in fact ~95%
of full records carry a `publication_date`. Since `verify_title`'s weak band
needs the year to corroborate, mapping search hits directly would strand every
weak-band match in `review.tsv`. `ehive_full_record()` does the re-fetch, cached
per run.

`edition` is deliberately **not** mapped to MARC 250. Its values are edition
sizes and copy numbers ("30", "500", "1/31", "/3"), not the edition statement
250 means — routing them there would assert `bf:editionStatement "1/31"` on the
book. An honest home would be a new `ab:` term for edition size (out of scope
for #99).

**Copies are separate records.** VSW catalogues each physical copy as its own
object record ("copy 1" … "copy 13"), so an undeduplicated top-3 can be three
copies of one work with the actually-matching book pushed outside the window —
the same show-depth ceiling #98 describes, reached by a different route.
`ehive_candidates()` collapses on the normalized title (lowest objectRecordId
wins, stable across runs) so `show_n` counts distinct works; `fetch_n` over-fetches
to give it something to collapse.

`residual_csv.py` builds the input — the canonical rows still missing a record,
optionally filtered to a cluster:

```sh
# from sources/:
python3 marc/residual_csv.py --csv artists-books.csv \
    --archive marc/artists-books-marc --publisher 'visual studies' \
    --out marc/harvest/vsw-residual.csv
python3 marc/marc_harvest.py --csv marc/harvest/vsw-residual.csv \
    --out marc/harvest/vsw-ehive.zip --servers ehive
python3 marc/merge_archives.py --base marc/artists-books-marc \
    --add marc/harvest/vsw-ehive.zip --out marc/artists-books-marc \
    --premerged marc/artists-books-held-marc.xml
```

Probe the API directly (discovering paging, or reading a record's fields) with:

```sh
python3 marc/ehive_client.py --path /api/v2/accounts/3931/objectrecords \
    --param 'query=year of the cow' --param limit=5
```

Paging is `offset`/`limit`; `page`/`pageSize` are silently ignored, as is
`catalogueType` (the book slice is filtered client-side on `LIBRARY`).

### Adding a server's reach to the committed records

`combine()` rebuilds a record store wholly from the harvest state under
`harvest/<csv-stem>/`, which is **gitignored** — so running a newly added server
against the residual and pointing `--out` at the committed directory would
*replace* it with only that run's hits, dropping everything harvested before.
Adding a server's reach is therefore an **additive merge**, via
`merge_archives.py`: run the new server against a residual CSV (the books still
missing a record) into its own `.zip` under `harvest/`, then merge that into the
committed directory. Every record carries its join key in `999 $a` and every file
is `<key>.xml`, so the merge is a union keyed by filename; for a residual run the
expected collision count is zero, and the tool reports any it finds.

That is how the SCAD pass landed: 2,920 non-held books still missing MARC →
**463 verified records** (15.9%), plus **12** hand-adjudicated recoveries merged
from `harvest/scad-residual-manual.xml`, taking the committed records from 4,985
to **5,460** records. The 12 are title-verify false negatives — the right book
under a cataloguer's variant title (`Iconomics : Money` catalogued as `245 $a
Money` with `246 Iconomics`; `Bob : book number 100` as `Bobby : book nr. 100`) —
recovered by re-querying the `review.tsv` rejects with a wider `show_n` and
reading the candidates by hand, **without** loosening `TITLE_STRONG`/`TITLE_WEAK`.
One of the 12 was ranked 4th of 7 hits, i.e. outside the harvest's `show_n=3`
window: on common-word artist's-book titles the show depth, not just the
threshold, is a real ceiling on recall.

### Show depth: a deeper title window, guarded (#98)

Title probes now fetch `TITLE_SHOW_N = 10` candidates, not the server's
`show_n` of 3. Identifier probes still fetch `show_n`, because their first hit is
trusted and a longer list adds nothing. `show_n` is now the *trusted window*.
Within it, a candidate is judged by `verify_title` exactly as before. Below it, a
candidate must clear the stricter `verify_deep`, which takes **only** a strong
title match (`TITLE_STRONG`, no weak band) whose year is within one of the CSV's.
The thresholds themselves are unchanged. A deep acceptance is logged in
`review.tsv` as `N candidates; verified rank R below show_n 3`, so it can be
audited. eHive opts out (`title_show_n: 5` = its `show_n`), because each of its
candidates costs a full-record re-fetch.

A title that names no work ("Untitled", "Sans titre", "Ohne Titel", …, with
any trailing numbers, Arabic or Roman, volume words or "book", as in "Untitled
3", "Untitled (v.2)", "Untitled II" or "Untitled (Book)": the `GENERIC_TITLE`
pattern) is judged by neither band (#193), and neither is a record whose title
is generic, since "[Untitled poem]" clears the weak band against a bare
"Untitled". The record's full title (245 `$a $b $n $p`) must be generic too, with the
same numbers ("II" is 2, and a number in `$b` or the part number `$n`, "Untitled : 2" or
"Untitled. $n v. 2", counts), and the
record must name the CSV creator in a personal name (100/700; a corporate
"Press" proves nothing): the surname, and the forename initial where both sides
give one, so Sam Francis is not Michelle Francis. A "Jr."-style suffix on the
CSV name is dropped and accents are folded, so "Hans Müller" is "Muller, Hans". It
must **also** give a year within one of the CSV's, at any rank. The record's year is the
first 260/264 `$c` that gives one, else its 008 date1, and a decade on either side
("199-?", 008 "199u") counts as its ten years; a Zotero "0199-00-00" is no year. A title with a real subtitle ("Untitled: after,
after ; after all") is judged on the full title only: agreeing on "Untitled"
does not open the weak band. A generic record title never matches a CSV title
that names a work, subtitle included, however well the creator and year agree:
Ruscha's "Untitled" of 1963 is not *Twentysix gasoline stations*. Without that guard one Harvard record,
BlackMass Publishing's "Untitled 2" (2022), was accepted for 47 different
untitled books, and those records are now in the reject list. `combine()` and
`marc-prune` re-apply the guard to every title-keyed record, so a record
accepted before it (Sam Francis's [Untitled] of 1963 on Michelle Francis's 2004
book) is dropped on the next prune or rebuild without a reject row.

The guard is there because a wider window fed to plain `verify_title` mostly
*hurts*. Its strong band accepts on title alone. The deeper a query reaches into
the 400 hits a title like "Sans titre" returns, the more **other works with the
same title** it finds. The weak band then accepts the wrong installment of a
series ("Perspectives II" for "Perspectives IV"). Measured offline with
`measure_show_n.py` over `adjudicate_review.py` dumps of each server's own
rejects, fetched at depth 10:

| rejects re-queried | verify at rank 4–10 | year conflicts | guarded harvest accepts |
|---|---|---|---|
| SCAD, 76 | 4 | 0 | 3 |
| UW/VSW, 35 | 5 | 0 | 3 |
| NYARC (books still missing MARC), 713 | 62 | 33 | 17 |

For VSW the guard reproduces the earlier hand adjudication in `emit_manual.py`.
It takes *Letters*, *Spine* and *Six*, and rejects both of the cases deliberately
left unconfirmed there. Every NYARC acceptance has an exact title and a year
within one.

```sh
# from sources/marc/: re-query one server's rejects for books still missing MARC
STEM=artists-books SERVER=nyarc CSV=../artists-books.csv HAVE=artists-books-marc \
    OUT=harvest/artists-books-nyarc-candidates.jsonl python3 adjudicate_review.py
python3 measure_show_n.py harvest/artists-books-nyarc-candidates.jsonl
```

```sh
# from sources/, after harvesting a residual into its own .zip:
python3 marc/merge_archives.py --base marc/artists-books-marc \
    --add marc/harvest/scad-residual.zip --out marc/artists-books-marc \
    --premerged marc/artists-books-held-marc.xml
```

### Photographs of artworks are never the book (#145)

NYARC's catalogue includes the Frick Art Reference Library **Photoarchive**:
one record per photograph of a painting or drawing, titled with the artwork's
own title ("The Swimmer", "Jacob's Ladder", "At the Theater"). A short artist's
book title matches such a record outright, in the strong title band, and the
record's 100 is the painter. 34 books were harvested that way and came to be
credited to Degas, Courbet, Blake and Hogarth, with Iconclass subjects for
the painting and the Frick library as an added entry.

`is_artwork_reproduction()` recognises them: graphic material (leader/06 `k`)
*and* a 655 genre "Reproductions". Each test alone is too broad, since a few
real artists' books in the collection are graphic material (trading cards, a
Fluxus box). `select_record` drops such a candidate from every probe, whatever
key found it, and `combine()` drops any that older local state still holds,
so a rebuild of the record directory doesn't bring them back.

The 34 books still count as resolved in the main run's local manifest (by
NYARC, the second server), so a resumed main harvest won't try the servers
after it for them. They were retried instead as a residual run
(`harvest/frick-residual.csv`, every server but UW-Madison, which wasn't
answering, and eHive, which needs credentials). It accepted 14 records, and
reading them against Zotero kept **5**: Harvey's *As is*, Bodman's *How do I
love thee?*, Christmastree's *The ballerina*, Graham and Pepper's *In the
pasture*, and Lisle and Moore's *Aeroplane*. The other 9 were the same
failure in a new form: a short title accepted on title alone for another
author's work (Perry's *The swimmer* screenplay; one 1830s German toy, "[Jacob's
ladder]", for all three *Jacob's Ladder* books) or another edition (Langland's
*A dream of love*). The title-author probe didn't check the author then (#229,
below).

### A title hit must name the creator (#229)

The Alma SRU servers (Harvard, NYARC, Getty, Clark, Emory) and eHive used to be
asked for the title alone, but their hits were stamped `999 $c title-author`. So
a strong title match was enough to take another author's book: Roger Ballen's
*Outland* for Dupuis-Bourret's, a zoology paper of 1903 for Maddy
Rosenberg's *Reptiles*.

Now `999 $c title-author` means that the server was asked for the author too.
SRU sends `alma.title="…" and alma.creator="<surname>"` first, which all five
tenants answer correctly, and then the title alone, for a record that doesn't
index the CSV's creator. eHive's search has no fields, so it gets only the title.
A hit on the title alone is stamped `title`, and `author_ok()` checks it: the
record must name one of the CSV's creators, give or take a spelling
("Raetz"/"Rätz"). One that names only other people is refused, and one that names
nobody must agree on the year within one.

Of 253 records whose creators, responsibility and publisher never mention the
CSV's first creator, a reading of each found 202 that were another work or
edition, and those are on the reject list. `author_ok()` refuses 199 of the 202. The
other three credit the older author whose text the artist used, such as Marie Curie on
Susan Kae Grant's *Radio-active substances*. It also refuses 7 of the 36 that are
right, such as *Sista tongue*, whose record credits the writer and Zotero
the designer. So it is asked only when a record is selected. `--prune` and
`--combine` don't apply it, and what a person has kept stays.

The stamps of the records already committed were corrected from `title-author`
to `title`. The local manifest under `harvest/` still has the old ones.

### The year of a title match (#272)

A strong title match used to be taken whatever its date, so a later edition, a
digital copy or another work with the same title could stand for the book.
`year_ok()` now checks every title hit, with or without the author. A record is
fine if any of its years is within one of the CSV's: a 260/264 `$c`, the 008's
date1, or its date2, which in a reprint is the original's date. Otherwise:

- more than ten years off (`YEAR_FAR`), it is refused, whoever published it;
- two to ten years off, it is refused only if both sides name a publisher and
  the names share no distinctive word. At that distance the catalogue and Zotero
  are often dating one book differently.

A side with no year passes, as before. Identifier hits aren't checked. Below the
trusted window, `verify_deep` still wants a year within one as well.

Run over the 3,366 title-matched records of books that Sloane doesn't hold, it
refuses 105: 79 for the distance and 26 for the publisher. A limit of one year
would have refused nearly twice as many, and many of those were the right book. It does refuse
some right ones, such as *Stells*, which Zotero dates 2006 and K10plus 1978. So,
like `author_ok()`, it is asked only when a record is selected, and `--prune`
and `--combine` don't apply it. The 105 stay where they are, as cases on the
match review page (below) under #193 or #272. It would also refuse three of the
reference works' records (`7R3A9H3R`, `FQZJCLQ9`, `UPDTSD36`), which have no
review page.

### Rejecting a wrong record (#261)

Two rules keep a record from being harvested, or from coming back once it has
been dropped.

**An identifier hit must carry the identifier.** `select_record` trusts an ISBN
hit without checking the title, which is only safe if the server actually
matched the ISBN. LC sometimes doesn't. It answered ISBN `1893125564` (*Deus ex
machina*, `IHA96SJC`) with Melissa Albert's 2026 novel *The children*, and the
reference work *Australian artists books* (`96JND7YD`) with a photograph,
"New street cleaner, Vienna". Neither record carries the ISBN.
`identifier_confirmed()` now requires the searched ISBN in the record's 020
(`$a`, `$z` or K10plus's `$9`, compared as ISBN-13). Before this check, 2 of the
791 ISBN-matched records in the two directories failed it, and they were the
two above. A failing hit is passed over like any miss, so the next candidate,
probe or server gets its turn.

**The reject list.** `artists-books-rejected.csv` (and `reference-works-rejected.csv`,
if one is needed; a missing file means no rejects) is kept by hand. Each row
names a record a person has found to describe another work:

| column | meaning |
|---|---|
| `canonicalKey` | the book |
| `server` | the record's `999 $d`; empty matches any server (the held records have no `$d`) |
| `controlNumber` | the record's `001`; empty matches any (eHive records have none) |
| `reason` | why, for the next person, e.g. "Zotero ISBN is *Refex*'s, not *Raum*'s" |

`select_record` passes over a listed candidate, and `combine()` drops a listed
record from harvested, premerged and manual records alike.

Both lists are read on every run, whatever `--csv` and `--out` name, so a
residual run skips the rejects too, and `merge_archives.py` drops a listed
record (or an unconfirmed identifier hit, or a generic-title hit that fails the
#193 guard against the `--csv` row, by default the `<stem>.csv` beside `marc/`)
from every store it merges. A key
left with no record gets its `--premerged` record, else its manual one (by
default the `<stem>-manual.xml` beside `--out`), as `--combine` and `--prune`
give it, so pass `--premerged` to a merge of the artists' books.

To apply a new row to the committed directory, run
`make -C sources marc-prune`. It deletes files (`marc_harvest.py --prune`):
the records the list names, plus any identifier hit that fails the check above.
Where the key has a `--premerged` or manual record that isn't rejected too, that
record takes the removed one's place, as it would in `--combine`.
It needs no harvest state. Don't rebuild the directory with `--combine` for this,
because a rebuild from stale local state loses records (see *Adding a server's
reach* above). It then re-mines everything read from the records: the
construction and subject `occurrences.csv`, the `candidates.csv` and SKOS schemes
built from them, and the creators' `occurrences.csv`/`agents.csv`. The build fails
if any of these tables doesn't match the records.

A pruned book is still "ok" in the local manifest, so a resumed harvest won't
look for a better record. Retry it as a residual run, as for the Frick
photographs above. Where the record was found by a wrong Zotero ISBN, first
correct the ISBN in `sources/zotero/corrections.csv` (Zotero itself stays
frozen) and re-run the dedup. Otherwise the reject list just leaves the book
with no record.

A shared ISBN is often the publisher's doing, not a mistake (#268). The Carré des
arts put 2-9504678-0-6 on at least ten catalogues of 1993-96, and Bea Nettles, Nexus Press,
Visual Studies Workshop and Lapp Princess Press each gave one to two books. An ISBN hit is trusted, so for such
a book it can be the other one. Harvest it from a CSV with the ISBN blanked, so that
only its title and creator are searched. *Détour de chant* (`U3F38GW8`) has no record
yet, and a residual run that searches its ISBN will find another catalogue.

### Subfields flattened into one (#276)

A few records, mostly SCAD's, come with a field's subfields flattened into the
text of one, as a catalogue displays them: 260 `$a`
`[Berkeley, Calif.] : ǂb Tiny Splendor, ǂc [2014?]`. `split_literal_delimiters()`
splits such a subfield at each `ǂ` and its code. It runs whenever a record file is
written, so a re-harvest or `--combine` can't bring one back, and `marc-prune` runs
it on the committed records. The build fails if a `ǂ` is left in any record. It
leaves `‡` and `$` alone: K10plus's record for `BSL77PGF` has a whole heading in
`‡`s, which `sources/subjects/decisions.csv` excludes as it is, and a `$` can be
real text.

### The match review page (#264)

Records a person has to judge (a possibly wrong match, a title call, a dedup
merge to check) are reviewed on a shared page, the way the creators are (see
`sources/creators/README.md`). The cases are listed by hand in
`match-review.csv` (`canonicalKey,kind,issue,question,matchedBy`, plus
`verdict,note`, which the pull fills in). `kind` is `wrong`,
`uncertain`, `title` or `merge`. `review_cases.py` turns the unsettled rows
into the page's `cases.json`. Each case carries the book's Zotero fields and
the record now in `artists-books-marc/`, with its `999 $d` and `001`:

```sh
python3 sources/marc/review_cases.py --out cases.json
```

The page saves one verdict per book in its `verdicts` collection, with the
record the reviewer saw. Save the collection as one `<key>.json` per document,
then:

```sh
python3 sources/marc/pull_verdicts.py <saved verdicts folder>
```

A decided verdict becomes rows in the hand-kept CSVs:

| verdict | row |
|---|---|
| wrong record | `artists-books-rejected.csv`: the saved record's server and `001` |
| right record, keep its title | none |
| right record, show the book's own title | `titles/display-titles.csv`, with the title the reviewer typed |
| one book / two works (`merge`) | the pair's `artists-books-split-decisions.csv` row becomes `same` / `no` |
| any verdict, with corrections | `../zotero/corrections.csv`: one row per source record and corrected field |

A wrong Zotero value (an ISBN that is another book's) is corrected on the page,
not in Zotero, which stays frozen: each case carries its source records' own
Zotero values, read from `zotero.sqlite`, and the page saves them with the
correction as each row's `was`. An empty value drops the field. The verdict and
the note go back into `match-review.csv`, which takes the case off the page the
next time `cases.json` is generated. The script prints the follow-ups to run:
the dedup for a correction or a split, `make -C sources marc-prune` for
rejects, then `make all`. A book whose ISBN was corrected can then be retried
as a residual harvest. A reject changed to another verdict removes its row, but
the record an earlier prune deleted stays deleted, so for such a book the
script also prints the `git restore` that puts the committed record back
(`marc-prune` then re-mines its headings). Each row it writes starts its
note with `[review-page <key>]`. A pull replaces those rows for every case in
the folder, so it can be rerun, and a verdict changed on the page changes its
rows. Hand rows are never touched, except the split-decision row of a `merge`
case, which the verdict owns. A display-title verdict or a correction that a
hand row already covers is skipped with a warning, and a hand row also drops an
earlier page row for the same record and field. A verdict that doesn't fit its
case, or that would write no row, is skipped with a warning: its corrections
are not pulled, and the case keeps its earlier rows and verdict, so it stays on
the page if it had none. A verdict writes no row when it is a reject with no
saved record or with a record that has neither a server nor an `001` (an empty
pair would reject every record for the book), a display-title verdict with no
main title or for a book with a hand display-title row, or a `merge` verdict
without its pair or whose pair has no split-decision row. A reject whose record
has only one of server and `001` writes a row and warns that the empty half
matches anything. An unsure verdict writes nothing and
has its note printed. A verdict saved again as unsure clears the case's
`verdict` and `note` in `match-review.csv` and removes its reject,
display-title and correction rows, but leaves a `merge` case's split row as it was.

## Reference-work MARC harvest

`marc_harvest.py` also harvests the reference works — the deduped canonical
`reference-works.csv` (at the `sources/` root, `canonicalKey` column) →
**`reference-works-marc/`** — via its own explicit Makefile target, like the
books track (not the `marc/%-marc` pattern rule, which is keyed to the
per-library `zotero/` exports). Each record is stamped with a synthetic
`999 $a <canonicalKey>`, which is the key that the rules find
its work by, and harvest state (resumable) lives under `harvest/<csv-stem>/`
(gitignored; only the `<stem>-marc/` product is committed). Harvesting the
deduped canonical list (rather than the pre-dedup 157-row "Reference resources"
collection) keeps the directory to exactly the 155 canonical works — an earlier
pre-dedup harvest also fetched a couple of losing-key records that then failed to
join any canonical row.

The reference works need a **different keying strategy** than the books: they are
mostly catalogued as *Open WorldCat*, not UNC bibs, so a UNC-bib lookup finds
almost none. The harvester instead tries, per item:

1. **ISBN** (`@attr 1=7` / `alma.isbn`),
2. **title + author** (author surname from the CSV `creators` column, with a
   `verify_title` guard so a coincidental title hit isn't stamped onto the wrong
   key),

across the same server chain the books use — UNC, Library of Congress, K10plus, Penn
State, LIBRIS (Z39.50), then Getty, Clark, NYARC, Emory, Harvard (Alma SRU/CQL),
and SCAD (Z39.50) — falling through to the next server until a record verifies.
(Emory's Rose Library holds the Nexus Press archive and a deep artist's-book
collection, so it is grouped with the art libraries; SCAD absorbed the Atlanta
College of Art and holds the Nexus Press / ACA imprints directly. An earlier note
here held SCAD unreachable — its iii.com-hosted catalogue firewalling datacenter
clients on :210 and :443 — but a 2026-07 re-probe found both the Z39.50 server and
the WebPAC answering, and it is now in the chain.) A handful of
hand-supplied records are merged from `reference-works-manual.xml`. Result:
**153 of the 155** canonical reference works get a record; the residual (two
webpages with no catalogue record) is listed in `reference-works-unresolved.csv`.

```sh
# from sources/:
make -C sources marc/reference-works-marc
# or directly (also run from sources/):
python3 marc/marc_harvest.py --csv reference-works.csv --out marc/reference-works-marc
```

> **Partly in the graph.** `rules/works.ttl` builds the `ab:ReferenceWork` nodes
> from `reference-works.csv` alone. The records give the creators and their roles
> (`rules/contributions.ttl`), the OCLC number and WorldCat page
> (`rules/identifiers.ttl`) and the publication statement (`rules/publications.ttl`). The
> rest, such as the titles and the extent, isn't in the graph.
