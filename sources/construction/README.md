# Construction & production methods concept scheme

This folder builds `sources/construction-methods.ttl` — a local
[SKOS](https://www.w3.org/TR/skos-primer/) concept scheme of the materials,
processes, structures, enclosures and genre/form types named in the
artists'-book MARC records, categorized following the [Book Arts Research
Database glossary](https://researchbookart.uicb.uiowa.edu/glossary). `rules/construction.ttl` attaches an `ab:constructedUsing` link from each book to the concepts
its headings map to; the per-book site page renders them (see "Using the scheme
in the site" at the bottom).

## Why a concept scheme, instead of matching text

The construction-relevant headings in the MARC come from many vocabularies —
Getty AAT, the RBMS controlled vocabularies, RDA materials, LC genre/form
(LCGFT), FAST — plus a handful of purely local (`local.`/`abo.org.`) headings.
Most of the reconciled ones already carry an authority URI in subfield `$0`, but
**inconsistently**: the same concept (e.g. *Corrugated board bindings*) appears
in some records with a `$0` and in others as a bare heading, and the local
headings never have one.

So we can't key construction terms on the `$0` URI alone (we'd drop every
bare-heading occurrence), and we don't want to guess by fuzzily matching label
text. Instead we build one concept per idea that records **all** of it:

- every **variant label** seen in the MARC (`skos:altLabel`), plus a normalized
  `ab:matchKey` for each — this is how a record with no `$0` still matches;
- every **authority URI** seen (`skos:exactMatch`) — this matches records that
  *do* carry a `$0`, and future records whose label we haven't seen before —
  plus any pinned by hand in the `exactMatch` decision column;
- one **preferred label** and a **category** (`skos:broader`).

Variant headings that mean the same thing — across vocabularies — collapse into
a single concept. That reconciliation is exactly the point.

## The files

| file | what it is | who maintains it |
|------|------------|------------------|
| `occurrences.csv` | every candidate heading mined from the MARC, one row for each field that has it, with the field's tag and position — the machine-side extract everything else joins against | generated (`make`) |
| `candidates.csv` | the same headings summed up, one row per concept cluster — the raw list to review | generated (`make`) |
| `decisions.csv` | the curation: which headings are construction/production methods, their label, and how variants group | **edited by hand** |
| `additions.csv` | construction terms for books with no MARC record, with the source of each (#234) | **edited by hand** |
| `../construction-methods.ttl` | the finished SKOS scheme | generated (`make`) |

`mine-occurrences.rq`, `mine-candidates.rq` and `build-scheme.rq` are the SPARQL
queries that do the mining and the building. Only `mine-occurrences.rq` reads the
MARC: the heading fields of the build's own copy of it, `graph/source/marc.nt`.
`mine-candidates.rq` and `build-scheme.rq` read `occurrences.csv`.

The build fails if `occurrences.csv` doesn't match the records. `rules/construction.ttl`
finds the MARC field of each row by its `position`, so that the provenance of a book's
construction method leads to the field that names it.

## The pipeline

```
   MARC records
      │  ① make -C sources headings-rebuild
      ▼
   candidates.csv ──②  reviewed/edited by hand  ──▶  decisions.csv
   occurrences.csv ─────────────────────────────────────┐  │
                                                         │  │ ③ make -C sources construction-methods.ttl
                                                         ▼  ▼
                                                  ../construction-methods.ttl
```

### ① Mine the occurrences (and candidates)

```
make -C sources headings-rebuild
```

`occurrences.csv` lists every heading in the candidate pool — `655` (genre/form),
`340` material headings, and `650` (topical) minus the plain FAST/LCSH subject
headings — one row for each field that has it. `candidates.csv` sums it up, one row per
concept "cluster," sorted by how many books use it. You'll run this after a MARC
re-harvest, to pick up new headings. It makes both files here and in `../subjects/`, and
then does step ③ for both. It takes about half a minute, or a minute and a half if the
records have changed since the last build.

### ② Curate — edit `decisions.csv` by hand

Each row is one candidate cluster. The **`labels`** column (right after
`cluster`) is a read-only review aid — the raw `$a` heading text mined for that
cluster, copied over from `candidates.csv` so a reviewer can tell what a bare
cluster URI/slug actually is without leaving the file. Don't edit it; it's
ignored by the build (`build-scheme.rq` reads columns by name and only touches
`include=y` rows). It mirrors `candidates.csv`; after a re-mine, re-copy the
`labels` column across for any new/changed clusters. Fill in the rest by hand:

- **include** — `y` if this heading is a construction/production method, `n`
  otherwise (subject matter, literary genre, document type, etc.).
- **conceptId** — a short slug naming the concept (e.g. `accordion-fold`).
  **Give two rows the *same* conceptId to merge them into one concept** — this
  is how you fold a local heading into its authority twin, or unify the same
  idea across AAT/RBMS/LCGFT. It is pasted straight into the concept URI, so it
  must be a plain ASCII slug: lower-case, no spaces or accents.
- **category** — one of `material`, `process-technique`,
  `hand-papermaking-traditions`, `structure-physical-format`, `enclosure`,
  `genre-form`, following the [Book Arts Research Database
  glossary](https://researchbookart.uicb.uiowa.edu/glossary). Anything else is
  **dropped silently** by `build-scheme.rq` — it joins the category against a
  fixed list, so a typo costs you the whole row (labels and URIs included).
- **prefLabel** — the preferred display label for the concept.
- **exactMatch** — an authority URI to pin on the concept, so it doesn't depend
  on which records happen to carry it as a `$0`. It holds as long as any of the
  concept's clusters occurs. (Drawing's and Sculpture's AAT links came only from
  Frick Photoarchive records until those were dropped, #145.) Usually blank.
- **note** — free text; used to flag borderline calls for review.

A row may also claim a cluster from the **subjects** track
(`../subjects/occurrences.csv`, same cluster keys): both `build-scheme.rq` and
the `ab:constructedUsing` join read both occurrence files. Use
this for a plain 650 heading that names what a work *is* rather than what it is
about (e.g. LCSH *Songs*, *Aleatory music* → the `music` genre, #148), and mark
the same cluster `include=n` with note `→ construction` in
`../subjects/decisions.csv`.

Rows left `include=n` need no other columns. You don't need to touch the label
variants or URIs — those are gathered automatically from the MARC in step ③.

### ③ Build the scheme

```
make -C sources construction-methods.ttl
```

Joins your `decisions.csv` to `occurrences.csv` and writes
`../construction-methods.ttl`: one `skos:Concept` per `conceptId`, carrying its
`skos:prefLabel`, every `skos:altLabel` variant, an `ab:matchKey` for each
variant (a lower-cased, punctuation-stripped form used for matching), and a
`skos:exactMatch` to every authority URI that heading was seen with. The
category concepts sit above them as `skos:topConceptOf` the scheme (only
categories actually used by a curated row get one).

## Books with no MARC record

A book that is known only from Zotero has no headings to mine. If its materials and
techniques are known from somewhere else (an interview with the artist, a dealer's
description, a museum's catalogue), add them to `additions.csv` (#234), one term to a row:

- **canonicalKey**: the book.
- **cluster**: `added|` and the `normLabel`.
- **rawLabel**: the term, as the source has it. It becomes a variant label of the concept.
- **normLabel**: the term in lower case, with a hyphen for each run of anything else.
- **source**: where it is from.

Then give each new cluster a row in `decisions.csv`, as for a mined heading, and re-run ③.
A term that has no concept yet gets `include=n` and a note, and is not used. The build
fails if a cluster has no row there. A term used here can start a new concept.

## After a MARC re-harvest

The build fails until you re-run ①. Then `git diff`
`candidates.csv`: new headings show up as new rows. Add a decision for each new
row in `decisions.csv` (existing decisions carry forward untouched), then re-run
③. Label variants and URIs for concepts you've already included refresh
automatically — you only ever decide *new* headings.

## Using the scheme in the site

`rules/construction.ttl` joins each book's heading occurrences
(`occurrences.csv`, keyed by canonical key) to `decisions.csv` on the cluster
key and emits `ab:constructedUsing <concept>` for every included cluster —
minting the same `ab:construction/<conceptId>` URIs this scheme defines. Fuseki
loads `../construction-methods.ttl` alongside the constructed graph, so the web
query (`web/queries/artists-books.rq`) resolves each linked concept's
`rdfs:label` and the per-book template renders a "Construction Techniques,
Materials, and Production Methods" section.
