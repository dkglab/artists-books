# Overview

The `sources/` tree holds every raw input the pipeline transforms, split by
provenance:

- [`zotero/`](zotero/README.md) — the Zotero export track: `zotero.sqlite` (55MB
  SQLite database, Zotero's main metadata store) and its `storage/` attachments,
  the `*_export.{sh,sql}` scripts, and the CSVs / `notes.xml` they produce. Its
  README documents the database itself — the three-library structure, contents,
  tags, collections, fields, and the note export.
- [`marc/`](marc/README.md) — the Z39.50 MARC-harvest track: `marc_harvest.py`,
  the harvested `*-marc/` record directories, the hand-supplied
  `reference-works-manual.xml`, and `reference-works-unresolved.csv`.
  Resumable harvest state lives under `marc/harvest/` (gitignored). Also
  `resolve_artstor.py`, which mines the harvested 856 links for the JSTOR
  crosswalk below, and `harvest_media.py`, which takes that crosswalk's SSIDs the
  rest of the way to IIIF image identifiers. (`harvest_iiif.py` attempted the
  same over a JSTOR endpoint that turns out to be closed to automation; it is
  kept only because interior images have no other known route.)
- root (this file) — the committed graph inputs the rules and queries read: the
  canonical `artists-books.csv` and `reference-works.csv` (the deduplicated
  lib 1 ∪ 2 ∪ 3 lists), the frozen `citations.ttl`, and the hand-kept
  `languages.csv` (LC language code → label, the labels of the MARC 008/041
  languages and the Zotero language strings normalized onto them, #144) and
  `relators.csv` (MARC `$e` relator term → LC relator code, read by
  `rules/contributions.ttl` and by `creators/build.py`, #183), plus loose external
  reference data (the JSTOR collection dumps and `google_books_ids.csv`) and the
  regeneration `Makefile`.

## Canonical key scheme (issue #82, Phase 0)

> [!IMPORTANT]
> The three Zotero libraries are **frozen** (see
> [Three libraries in one database](zotero/README.md#three-libraries-in-one-database)).
> Under #82 the authoritative artists'-book set is **lib 1 ∪ lib 2 ∪ lib 3,
> deduplicated** — the same work catalogued once per library collapses to **one
> canonical node**. This section fixes the identity of that node. It is the
> first Phase-0 decision because everything downstream (the frozen
> `sources/citations.ttl`, the MARC harvest, every minted URI) hangs off it, and
> the frozen citations must point at keys that never move again.

**The canonical key is an existing Zotero item key — never a freshly minted
one — chosen per work by this precedence:**

| # | Prefer the key from… | Because | Applies to |
|---|---|---|---|
| 1 | **lib 3** (group 2352415, *ABCI*) | The newest, richest citation index, maintained latest, and the library the **`Cited:` notes live in**. Choosing it means citation edges anchor on lib-3 keys with **zero bridging** — this is what dissolves the crosswalk. | Any work present in lib 3 |
| 2 | **lib 2** (group 262987) | The older frozen index; use its key only for works that never migrated to lib 3 (no lib-3 successor). | Works in lib 2 but not lib 3 |
| 3 | **lib 1** (personal, user 5818691) | The Sloane physical holdings; use its key only for held works that were never indexed in either group library. | Works in lib 1 only (335 of the 1,295 held works) |

The precedence is essentially **forced by the data**, not a free choice: lib 3
supersedes lib 2 (10,677 `owl:sameAs` links point lib-3 records back to lib-2
predecessors), and only 335 held works have no record in a group library, or were
held apart from it by a person's decision.

**The non-canonical keys are kept as provenance, not discarded.** Each canonical
work's row lists every record it was deduplicated from, the losing keys
included, in the `sourceKeys` column of `artists-books.csv` or
`reference-works.csv`. The graphs don't have them.

**Held flag, not a separate graph.** UNC's physical holdings stay special only
because we have *images* of them. Membership in lib 1's `Artists' Books
Collection` (1,341 records, 1,295 works) is recorded as a **property on the
canonical node** (`ab:heldBySloane`), *not* as a distinct held-books graph.

### URI consequences

Minted URIs use the canonical key: `…/work/<canonicalKey>` for artists' books and
reference works alike, since a work can be both (#113; see CLAUDE.md, "What is in the graphs, and its IRIs").

- **Reference works** all have lib-3 keys, because the `Reference resources`
  collection (157 records, 154 works, and one added by hand) is in **lib 3**.
- **Artists' books** have a lib-3 key (7,506 rows of `artists-books.csv`), or else
  a lib-2 (4) or lib-1 key (336). Before #82 the site was built from lib 1, so the IRIs of most
  held books changed then, once.

A new canonical key would leave the citations in the frozen `citations.ttl`
pointing at the old one, so make that file again after a dedup run that changes any.

### The dedup generator

`tools/fuzzy-match/dedup.py` mints that canonical identity. Run it again after
changing one of the hand-kept files below, then review and commit what it writes.
It reads `zotero/zotero.sqlite` **directly**, with no intermediate export CSVs. It
clusters records into one node per work using signals in **descending order of
authority**, so a weaker signal never overrides a stronger one:

| # | Signal | Scope | Why it's trusted at this rank |
|---|---|---|---|
| 1 | `owl:sameAs` | all libs | Editorially asserted in Zotero; the dense lib 3 → lib 2 bridge (10,677 links) that supersession is built on. |
| 2 | ISBN (10/13 cross-checked), **if the titles agree** | all libs | A work-level identifier. Catches duplicates `sameAs` missed — e.g. two lib-2 records of one work where only one carries the lib-3 link. But Zotero sometimes gives a book a sibling title's ISBN (same artist or press), so two clusters merge on it only when their best title pair scores ≥ 60 (rapidfuzz `token_set_ratio`), or a person has said `same` (#262). |
| 3 | OCLC | all libs | Same, from the `extra` field, with the same title check. |
| 4 | title + author + **year** | all libs | The no-ISBN fallback. Year keeps distinct **editions** apart (the 1980–2016 editions of *A Humument*; Moeglin-Delcroix 1985 vs 2012) — they collapse only if #1–#3 link them. High-precision default for a frozen set, where a wrong merge is harder to undo than a missed one. |
| 5 | fuzzy title (rapidfuzz), author+year re-ranked | lib 1 → lib 2/3 only | Reused from `match.py`. Only lib-1 books with no exact twin reach here; every attach is written to the review CSV, low-confidence ones flagged `review=yes`, and the hand-owned decisions overlay can veto the merge (`no`/`unsure`). |

A hand `no` or `unsure` in `artists-books-split-decisions.csv` (below) holds
against **every** signal, `sameAs` included: no union may put the two records in
one cluster, however it is reached. It is how to split any wrong merge. A
refusal on titles alone is weaker: it only stops a later ISBN or OCLC number
joining the same two clusters through a third record, so a person's `same`, an
exact title+author+year match and the fuzzy lib-1 attach still go through.

Signals 1–4 run globally over all three libraries (the fix that makes it a true
three-way dedup, not the old pairwise lib-1 → lib-3 bridge). Signal 5 exists only
because lib 1 carries almost no `sameAs` (just 7 of its 1,341 books).

**Outputs** (committed; the librarian reviews them before they seed the build):

- `artists-books.csv` — the authoritative artists'-book list (~7.9k canonical
  works), scoped to lib 1's *Artists' Books Collection* ∪ lib 2's *Master list* ∪
  lib 3's *Artists' books*/*ABCI*, **plus any lib-3 record carrying a `Cited:`
  note** (≈63 cited books sit in no collection, but every cited book must be a
  first-class node or its citation has nothing to attach to).
- `reference-works.csv` — the authoritative reference-work list (155 works),
  scoped to lib 3's *Reference resources* (157 records; 2 duplicate pairs
  collapse).
- `artists-books-dedup-review.csv` — the **generated** review surface: one row per
  **fuzzy** lib-1 attach (`lib1Key, twinKey, twinLib, method, confidence, review,
  lib1Title, twinTitle, twinCluster`), `review=yes` on the uncertain (< 0.93) ones. Rewritten
  on every dedup run, so it holds no human input.
- `artists-books-dedup-decisions.csv` — the **hand-owned** overlay recording the
  outcome of reviewing those attaches (`lib1Key, twin, twinCluster, lib1Title,
  twinTitle, decision, notes`; `decision` ∈ `same` / `no` / `unsure`, blank = not yet
  reviewed). Keyed by `lib1Key`; the titles carry the match context, and `twin`
  (`twinLib:twinKey`, from the review sheet) names the record the decision was
  made against. A decision is applied only while the matcher still picks that
  twin: when it picks another (a Zotero edit, or a split decision moving the
  book, #262), `dedup.py` warns and holds the book apart until it is reviewed
  again, rather than carry a `same` or `no` over to a different pairing. A split or merge can also
  leave the twin the same but change which work it belongs to, and then a `no` may no
  longer be right (#269). So a `no` or `unsure` has a `twinCluster`: the lib-2 and lib-3
  records that were one work with the twin, from the same column of the review sheet.
  If they have changed, `dedup.py` warns, but still holds the book apart. Review it
  again, and if the decision stands, copy the new `twinCluster` from the review sheet
  by hand. The merges of `artists-books-oclc-decisions.csv` come later and don't
  count. A `same` has none, since the book is still its twin's. Edited by a person and **not**
  regenerated by make — same split as `construction/decisions.csv` and
  `subjects/decisions.csv` — so a dedup re-run never clobbers the decisions.
  `dedup.py` reads it back to **gate the fuzzy merge**: a lib-1 key marked `no`
  (distinct work) or `unsure` (unconfirmed) is left as its own canonical node
  rather than collapsing into its twin; `same` and unreviewed keys attach as
  before. This is the conservative default for a frozen set — a wrong merge is
  harder to undo than a missed one.
- `artists-books-split-review.csv` — the **generated** review surface for the
  identifier check (#262): one row per pair of clusters a shared ISBN or OCLC
  number would have joined but the titles kept apart, or a decision forced
  (`keyA, titleA, keyB, titleB, identifier, similarity, decision, track`). Each
  key is the cluster's would-be canonical record as a `libN:KEY` token. `track`
  is `artists-books` or `reference-works`: the reference list gets the same check,
  and the same decisions file overrides it. When the check
  was added, every pair it refused scored under 57 and every pair it let through
  over 85.
- `artists-books-dedup-warnings.csv` — **generated** (#269): each decision or `sameAs`
  link that the last run didn't apply as it stands (`kind, records, message, track`).
  `kind` is `twin-changed` or `twin-cluster-changed` (a lib-1 decision to review again),
  `sameas-refused` or `sameas-neighbour-left-out` (a split cut a chain of links), or
  `same-not-applied` (a `no` or `unsure` overrode it). It has only a header if there are
  none, so a new one shows in the diff. The run prints them too.
- `artists-books-split-decisions.csv` — its **hand-owned** overlay (`keyA, keyB,
  titleA, titleB, decision, notes`, keys as `libN:KEY` tokens, in either order;
  `decision` ∈ `same` / `no` / `unsure`, blank = not reviewed). `same` merges two
  clusters that share an identifier despite their titles (*Truisms and essays* is
  catalogued as *Abuse of power comes as no surprise* too). `no` and `unsure`
  keep them apart against every signal. A pair needn't come from the review: any
  two source keys a person finds wrongly merged can be listed `no`. When a `no`
  cuts a chain of sameAs links, the dedup refuses the edges in a fixed order and
  names each refused edge in the warnings sheet; a record in the middle of the chain goes to
  whichever side the order gives it, so add a `no` between it and the other side
  to place it. A sameAs neighbour outside the scope that links records the split
  left in different clusters is kept out of every row's `sourceKeys` (and named
  in the warnings sheet) until `no` rows pair it with the records of every work it is not.
  A split
  doesn't move the MARC. If a Sloane record is now under the wrong half, the build
  fails (`tools/staged-build/check_held.py`, #212): see "Moving a held record" in
  `marc/README.md`. A
  harvested one may be under a key that is still in the list, so no check can fail. The
  run that makes the split names each such record on stderr (`check marc/...`), once,
  because it compares the new list with the one it replaces (#269). If the record is
  wrong for that key, it needs a row in `marc/artists-books-rejected.csv` for its old key.
  If the record belongs to the other half, also copy it into
  `marc/artists-books-manual.xml` under the new key (`999 $b manual $c manual`).
  Its hit is still filed under the old key in the harvest state, so a rebuild
  would otherwise drop it.
  A merge doesn't move the MARC either. One key leaves the list, but its record
  stays in `marc/artists-books-marc/`, and the build fails
  (`tools/staged-build/check_works.py`) until it is dealt with. Delete the file. Or, if
  the work it is now part of has no record, rename the file to that work's key, change
  its `999 $a`, and copy it into `marc/artists-books-manual.xml` as above. Then run
  `make -C sources marc-prune`, which rebuilds `creators/agents.csv` and the other
  tables made from the records. The build fails in the same way for a row of
  `titles/display-titles.csv` or `artstor-ssid.csv`. Give the row the key of the work that
  the book is now part of, or delete it.
- `zotero/corrections.csv` — the **hand-owned** overlay for wrong Zotero values
  (#264). `zotero.sqlite` is frozen as the historical record and is never
  edited, so a value found to be wrong (most often an ISBN that belongs to
  another book, which makes the harvest fetch that book's MARC and can merge two
  works) is corrected here instead: `sourceKey, field, was, value, note`, one row
  per source record (`libN:KEY`) and field. `dedup.py` replaces the field as it
  reads the record, before any signal is computed, so the ISBN/OCLC/title
  merges, the canonical lists and everything built from them (the MARC
  harvest's ISBN search, the rules' Zotero fallbacks) see the
  corrected value. An empty `value` drops the field. `was` must be Zotero's
  value exactly: a row whose `was` no longer matches is reported as stale and
  not applied, and a row for a record in neither scope is reported as unused.
  A `creators` row gives all the creators, as `First Last; First Last`.
  `creators/mine.py` applies those rows too, because it reads the creators from
  the database on its own. It makes each one an author, and takes the last word
  as the last name. After adding one, run `make -C sources marc-prune`, which
  rebuilds `creators/agents.csv`. Correct every source record of a book that carries
  the wrong value, or the dedup can still merge on the other one. Dates have
  their own, earlier overlay, `dates/decisions.csv`, applied by
  `rules/publications.ttl`.
- `artists-books-oclc-review.csv` — the **generated** review surface for the
  duplicates the dedup misses because it doesn't merge on the OCLC number (#70):
  one row per book node whose MARC `001` OCLC number is shared with another node,
  grouped by OCLC, with the Zotero and MARC context side by side (including the
  harvest's `999` match method and server, since some shared numbers are the
  title-author search matching a book to the wrong record). `hint` is
  `same-title` when the group's Zotero titles agree once punctuation and case are
  ignored. Read from the built `graph/works.ttl` and
  `graph/identifiers.ttl`, so rebuild with
  `make -C sources -B artists-books-oclc-review.csv` after the graph changes.
- `artists-books-oclc-decisions.csv` — its **hand-owned** overlay (`oclc,
  canonicalKey, zoteroTitle, decision, notes, keep`), joined into the sheet read-only.
  `decision` ∈ `same` (duplicate: merge) / `no` (a distinct work that
  legitimately shares the record) / `wrong-marc` (a distinct work with a bad
  harvest match: fix or drop the record) / `unsure`; blank = not yet reviewed.
  `dedup.py` merges the books of a group marked `same` into the one with `yes` in
  `keep`, whose key and Zotero details stay. The review page doesn't ask which one
  that is, so fill it in by hand: Sloane's copy, or else the one whose date and
  publisher are those of the MARC record. A group with no `yes` isn't merged. Then
  see "A merge" above. The `wrong-marc` records are on the
  reject list (#214), which leaves some rows here whose group is gone from the
  sheet: keep them, since they still say which books to merge. A group can also be
  added by hand for one book catalogued under two OCLC numbers (#233), when a `same` in
  the split decisions would keep the wrong key. Its `groupId` is the kept book's number.
- `cross-track-review.csv` — the **generated** review surface for works that may
  be in **both** lists (#113). The dedup runs each list on its own, so a work
  that is both an artist's book and a reference work (Keith Smith's *Two hundred
  books*) keeps two keys. One row per candidate (artists' book, reference work)
  pair, found by a shared Zotero source key, ISBN, MARC `001` or title + creator
  surname (`signals`), with each side's citation counts. A pair already merged is
  not on it. Rebuild with
  `make -C sources -B cross-track-review.csv`.
- `cross-track-decisions.csv` — its **hand-owned** overlay (`abKey, rwKey,
  abTitle, rwTitle, decision, notes`). `decision` ∈ `both` (one work, typed as
  both) / `reference` (one work, not an artist's book: drop it from the
  artists'-books list) / `no` (different works) / `unsure`; blank = not yet
  reviewed. `dedup.py` applies it. Two kinds of row are added by hand, not on the
  review page. `both` with the same key twice is for a book that isn't in the Reference
  resources collection but is a reference work too. `edition` is for another edition
  of a reference work that stays an artists' book of its own: Feldmann's *Bilder =
  pictures* is two books but one reference work (#214). For `both`, the reference work takes the book's
  key, so the book's IRI doesn't change. The MARC doesn't move by itself: delete the
  reference work's record if the book has one, and the record of a book that left
  the list, then run `make -C sources marc-prune`. The citations must be frozen again
  too (`make -C sources -B citations.ttl`). A citation of a book that left the list
  becomes an `orphan` in `citations-review.csv`.

Both authoritative lists share the schema `canonicalKey, canonicalLib, held,
sourceKeys, <bibliographic fields…>`. `canonicalLib` is the library the chosen
key came from; `held` is `true` when any source record is a Sloane physical
holding (lib-1 *Artists' Books Collection* membership); `sourceKeys` lists every
deduplicated record as `libN:KEY` tokens (canonical first), preserving the lib-2/
lib-1 keys that the canonical key replaced.

**Regenerate:**

```sh
make -C tools/fuzzy-match                 # build the rapidfuzz venv (one time)
make -C sources -B artists-books.csv      # -> artists-books.csv, reference-works.csv, review CSV
```

### Frozen citations (`citations.ttl`)

With canonical identity minted, the citation edges are frozen **once** into
`sources/citations.ttl` instead of recomputed every build — the corpus is dead,
so there is no living source to re-export, and emitting Turtle deletes a whole
construct stage (there is no `citations.rq`). `tools/fuzzy-match/freeze_citations.py`
reads the Zotero `Cited:` notes (`zotero/notes.xml`) and, for each citation
paragraph, resolves **both ends to their canonical URI**:

- the **citing reference work** — matched from the paragraph text by the verified
  substring / `<em>` / fuzzy matcher (`cite_match.py`, ported from #79) against
  `reference-works.csv`;
- the **cited artist's book** — the note's lib-3 itemKey mapped through
  `artists-books.csv`'s `sourceKeys` to the canonical node.

Page numbers come straight from the note markup (#43/#44): a page inside
`<strong>` is an image of the book (`ab:imagesOnPageNumber`), the rest are
passing mentions (`ab:onPageNumber`). Where a note doesn't have the bold, the
`imagePages` column of `citations-decisions.csv` names the image pages (#232).
Not every "page" is a number: `XVII`, `Cover` and the plate `5A` are kept as written. A note
is given as the page it is on (`84 n3` is page 84), and a paragraph with several citations run
together is split into one for each (#257). The NRA catalogue (`MWX5EQ95`) has no page numbers,
so its citations have the entry instead: `ab:imagesAtCatalogueEntry "Murua Mario"`, or
`ab:atCatalogueEntry` if it isn't in bold. Each citation is
`work/<refKey>/citation/<bookKey>` with `ab:citedBy`, `ab:cites`, an
`rdfs:label` (the verbatim reference string), and its page triples.

Only confident, fully-resolved paragraphs are emitted; the uncertain (generic
short titles like *Artists books*), unmatched, and orphaned ones go to
`citations-review.csv` for a human to bless in the hand-owned
`citations-decisions.csv`. Current: **5,016 citation edges** linking **3,879
artists' books** to **55 reference works**; none waiting for review, 113
paragraphs blocked by a `no`, and 4 orphans (a cited record that isn't in
`artists-books.csv`, so there is no book to link to). `citations.ttl` is committed and loaded
into Fuseki alongside the constructed graphs; `graph/` is build output only, so
the frozen graph lives here under `sources/`.

**Regenerate:**

```sh
make -C sources -B citations.ttl          # -> citations.ttl, citations-review.csv
```

## Creator authority (`creators/`, issue #170)

Who each MARC creator field names is resolved once, across both MARC
directories, into `creators/agents.csv`, which the rules that credit creators
(`rules/contributions.ttl`) read.
The inputs are mined from the MARC (`creators/occurrences.csv`), reconciled once
against id.loc.gov (`creators/lc-viaf.csv`, frozen) and curated by hand
(`creators/decisions.csv`). See [`creators/README.md`](creators/README.md).

## Artstor → JSTOR SSID crosswalk (`artstor-ssid.csv`, issue #9)

Cover images live in JSTOR Forum, whose "Export Records" spreadsheet
(`Jstor_Artists__book_records.csv`) is keyed by **SSID**. Our catalogue records
have no SSID: their MARC 856 `$u` links carry a *patron-side Artstor asset ID*
(`SS33469_33469_<n>`), a numbering JSTOR retired in 2024 and no longer exports.
That missing key is what blocked #9 — title matching is fuzzy and the export's
call number covers only ~60% of our records.

The old URLs still redirect, and the redirect target *is* the key:

```
https://library.artstor.org/public/SS33469_33469_42526770
  -> 301 https://www.jstor.org/stable/community.14183099
```

The number after `community.` is exactly the Forum SSID. `marc/resolve_artstor.py`
walks the MARC records, fetches each asset ID's redirect (headers only — the
captcha is on the rendered JSTOR page, which is never requested), and writes one
row per 856 link: `canonicalKey, assetId, ssid, status`.

Some links skip the asset ID and carry the **SSID itself** as a bare number
(`library.artstor.org/#/asset/24509442`, `…/public/24509442`). Those need no
lookup and are written with `assetId` = `ssid`. The parser once matched only the
`SS…` shape and dropped them silently, leaving 67 books imageless even though
JSTOR has their pictures (e.g. *Eternal friendship*, `FCVVSAWF`).

Current: **1,237 of 1,238 links resolved**, covering **1,216 books** and 1,199
distinct SSIDs (68 of them direct). Of the 1,131 SSIDs that came through
redirects, 1,122 are in the Forum export; the other 9 are presumably assets
added to Forum after that export was taken. The single
failure is a cataloguing typo — `URPYB2MG`'s third 856 has a nine-digit asset ID
(`SS33469_33469_425301913`) that resolves to *artstor-page-not-found*; the same
record's other three links resolve, so no book loses coverage.

Two shapes to be aware of when consuming this file:

- **A book may have several assets** (cover, interior, multi-volume): 1,237 links
  over 1,216 books, so do not assume one row per book. (An earlier note here said
  to pick the asset whose Forum `Filename` ends in `1`/`001`; that rule does not
  hold — see `ssid-media.csv` below for what actually identifies the cover.)
- **33 SSIDs are shared by more than one canonical key.** Most are dedup misses
  from #82 — *Boundless* under three keys, *Money* under two — so this file
  doubles as a signal for that review. One (SSID 23249420) is shared by four
  records with genuinely different titles and needs a human look.

**Regenerate:**

```sh
make -C sources artstor-ssid.csv                                  # resumable; skips resolved
python3 marc/resolve_artstor.py --limit 250 --delay 1             # or chunk it, from sources/
```

## SSID → IIIF images (`ssid-media.csv`, issue #9)

The second half of the cover-image lookup: SSID → the IIIF identifier of that
record's image. It is a real lookup, not string manipulation — the identifier is
a date-partitioned S3 path with a varying codec suffix, so nothing in it can be
derived from the SSID:

```
/iiif/2016/04/29/16/e31d56f8-4cf7-4053-a74b-033fcb088b79_deflate.tif
      └ upload time ┘ └────── media UUID ──────┘        └ codec ┘
```

`marc/harvest_media.py` recovers both unguessable components from the redirect
chain that Sloane's own Forum export publishes in its `Media URL` column:

```
forum.jstor.org/assets/<SSID>/representation-view
  ──302──▶ stor.artstor.org/stor/<uuid>                       ← the media UUID
  ──302──▶ …s3.amazonaws.com/prod.cirrostratus.org/YYYY/MM/DD/HH/<uuid>?…
                                           └ the date partition ┘
```

Only the two `Location` headers are read. **The S3 URL is never fetched and never
stored** — it is presigned, expiring, and carries live AWS credentials. The codec
suffix is settled by confirming each candidate against `{iiifPath}/info.json`,
which also yields `width`/`height` for the templates.

Neither redirect host is bot-gated, so this is an ordinary polite harvest: three
requests per SSID at `--delay 2` (~1 h for 1,127), checkpointed after every
record and resumable.

> [!WARNING]
> **Do not route this through `www.jstor.org/content-service/`.** That endpoint —
> the one `marc/harvest_iiif.py` uses — is gated against *automation*, not merely
> throttled: it refuses scripted clients at request #1 regardless of pacing, and
> escalates to a CAPTCHA. Pacing, backoff and fresh sessions were all tried and
> all failed. `harvest_media.py` avoids it entirely. See `scratch/README.md`.

Output is one row per SSID, keyed on `ssid` alone — it joins back to books
through `artstor-ssid.csv`, so the canonical key is not duplicated into it:

```
ssid,uuid,datePath,iiifPath,width,height,filename,fileCount,imageViewType,status
13604309,4098b9d0-…,2016/04/04/20,/iiif/2016/04/04/20/4098b9d0-…_deflate.tif,2400,1800,Far_horizons1.tif,2,(Cover & interior images),ok
```

> [!WARNING]
> **The redirect route is gone (#168).** Since 2026-11-20 `forum.jstor.org`
> answers *every* `representation-view` request with **403**, including SSIDs that
> had already resolved, from this host and from a laptop, with or without VPN.
> It looks retired or put behind a login, not an IP block, so re-running
> `harvest_media.py` is not expected to work again. The 1,118 rows it produced
> are frozen.
>
> The 68 bare-SSID records added to `artstor-ssid.csv` in #167 were instead read
> **by hand** off their `www.jstor.org/stable/community.<ssid>` item pages
> (Claude in Chrome, ~30 s between pages, stopping at any pushback) into the
> frozen `ssid-iiif-links.csv` — `ssid,status,iiifLinks`, every image of the
> record in viewer order, `|`-joined. `marc/import_media.py` merges the first
> link of each into `ssid-media.csv`: it splits out `uuid`/`datePath`, confirms
> the path and reads `width`/`height` from the open `info.json`, and carries
> `filename`/`fileCount`/`imageViewType` through from the Forum export (all 68
> are in it, and every record's link count equals its `File Count`). Existing
> rows are never touched. For any future SSIDs, the same by-hand route (see the
> prompt in #168) plus `make -C sources ssid-media-import` is the way in. Four more
> came in that way for #262, so `ssid-media.csv` now has 1,190 images: all of the
> SSIDs but the 9 below and two still to collect (#315).

**Of the 1,127 SSIDs harvested by redirect, all resolve and 1,118 have a IIIF path.** The remaining 9 are
`restricted`: the redirect chain gives their UUID and date partition, but every
candidate identifier returns **403** from the IIIF tier (not 404 — the asset is
access-restricted, not mis-guessed; a known-good path returns 200 in the same
breath). All 9 are also absent from the local Forum export, so they are almost
certainly assets added to Forum after that export was taken and not publicly
released. Their item pages, checked by hand for #168, show **no image** either
(`noimage` in `ssid-iiif-links.csv`); a fresh Forum export would likely settle them. `no-iiif` is the
distinct status for "resolved, but no candidate identifier worked" — currently
none.

### One image per book, and it is not always the cover

`representation-view` resolves to the record's **first** image. `imageViewType` —
carried through from the local Forum export, not fetched — is what says whether
that first image is the cover:

| `imageViewType`                                | image 1 is                             |
| ---------------------------------------------- | -------------------------------------- |
| `(Cover & interior images)`, `(Cover)`         | the cover                              |
| `(Images of the enclosure, cover, & interior)` | the **slipcase**; the cover is image 2 |
| `(Interior image[s])`, `(Open)`                | an interior — the record has no cover   |

The file name is not a reliable signal: `strip_tease_cover2.tif` and
`presente_cover3.tif` are both covers despite the trailing digit.

Reaching **image 2 or later requires the gated endpoint**, so the slipcase
records cannot currently be corrected automatically. (The exception is the 72
records with links in `ssid-iiif-links.csv`, whose later images were read by hand and are
kept there, unused for now.) `imageViewType` is recorded
verbatim here. `rules/images.ttl` turns it into an `ab:imageViewType` (cover,
interior or enclosure), and uses the image whichever it is, so a book with no
cover image still has a thumbnail.

### The image tier is open, so the site transcludes rather than rehosts

`https://www.jstor.org{iiifPath}/info.json` and `…/full/,400/0/default.jpg` are
open Cantaloupe **IIIF Image API 2.1 level 2** endpoints: no headers at all, no
rate limiting, and permissive CORS (`Access-Control-Allow-Origin` echoes any
origin, and `cors` is in the declared `supports`). Masters are 2400px on the long
edge, with 256px tiles at scale factors 1/2/4/8, `jpg`/`webp`, `maxArea` 10M.

A browser can therefore render *and* deep-zoom these images straight from JSTOR,
so there is no reason to copy them. Of three stages, the site has the first:

1. **Plain `<img>`** (done) — the grids use `…/full/,300/0/default.jpg` and the
   book pages `…/full/,1200/0/default.jpg`. No JavaScript, no manifest, no CORS needed.
2. **OpenSeadragon** — deep zoom on the book page, pointed straight at
   `info.json`. Still needs no manifest.
3. **Mirador** *(maybe)* — worth adding only once a record has more than one
   canvas, which needs the image list behind the gated endpoint.

Stages 2–3 want IIIF **Presentation** manifests, a different API from the Image
API above; JSTOR does not publish them (its own manifests are the gated part), so
we would emit our own. A `views.yaml` entry would render `manifest.json` per book
from the graph, each canvas pointing its image service at `https://www.jstor.org/iiif/…` —
cross-domain image services are precisely what the Presentation API is for. Two
side benefits: v3's `requiredStatement` is the right home for the Sloane rights
line, and the manifest isolates the JSTOR dependency, so moving to self-hosted
images later becomes a base-URL change rather than a template rewrite.

**Regenerate:**

```sh
make -C sources ssid-media-import   # merge ssid-iiif-links.csv; adds only missing SSIDs
# make -C sources ssid-media.csv    # the original redirect harvest: 403s since 2026-11-20
```
