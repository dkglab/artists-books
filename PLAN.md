# Plan: a staged build

Today's construct queries go straight from the MARC XML and the CSVs to
BIBFRAME. This plan splits that into stages: copy the sources to RDF, transform
that copy with small rules, then enrich the result. The work moves one concern
at a time, and each step is checked against the graph the current queries
build.

The model is the advice in Matdata's ISWC 2026 talk, [Building the Norwegian
Railway Knowledge Graph](https://iswc2026.matdata.eu/#/22) (slides 18–23):
triplify, transform, enrich, and test each step on its own.

## Why

- **One query does too much.** `artists-books.rq` is over 1,400 lines: MARC
  traversal, cleanup, joins to a dozen CSVs and BIBFRAME modelling, with every
  field type sharing one `GROUP BY`.
- **That causes bugs.** In #283, rows for 740, 246 and 856 fields leaked into
  the creator join and gave 25 books 30 wrong credits. A query that reads only
  creator fields can't do that.
- **Logic is copied.** The creator and OCLC logic is written out in both
  `artists-books.rq` and `reference-works.rq`, and the OCLC rule a third time
  in `tools/fuzzy-match/marc_oclc.py`.
- **It is hard to test.** Checking a change to one field means rebuilding
  everything.

Speed is not the reason. The staged build may turn out somewhat faster, but
that is unproven (see [Costs](#costs)).

## Target

```
sources/marc/*-marc/*.xml ── marc.rq ───┐
                                        ├─► source store ── rules ──► graph/<concern>.ttl
sources/**/*.csv ─────────── tables.rq ─┘     (TDB2)        (one .rq     │
                                                            per concern) ▼
                                                                    enrichment
                                                            (publishers, sort keys)
```

1. **Replicate.** `marc.rq` and `tables.rq` run in SPARQL Anything and copy the
   sources to RDF. They do no cleanup and no selection of fields.
2. **Transform.** One plain SPARQL `CONSTRUCT` per concern, run by Jena over
   the source store. Each writes its own file and covers both books and
   reference works.
3. **Enrich.** Queries that read built graphs rather than sources.
   `publishers.rq` and `sort-keys.rq` already work this way.

Fuseki still loads every file into one default graph, so the web queries and
templates don't change.

### Decisions

- **Plain `CONSTRUCT` files, not SHACL rules.** Matdata uses `sh:SPARQLRule` to
  attach provenance to each rule. Here, a file per concern with a header comment
  and git history does that job without another engine. The query bodies would
  carry over if that changes.
- **A TDB2 store, not `arq --data`.** `arq` spends about 16 s loading the MARC
  on every run. The store loads once.
- **No updates or deletes.** A stage only reads its declared inputs and writes
  its own file, so Make can rerun just what changed.
- **Keep the filename `graph/publications.ttl`.** `sources/publishers/mine.py`
  and `review_cases.py` read it.

## Where things stand

The prototype on this branch covers step 1's two source queries and most of
step 2. It isn't wired into the Makefile.

| Query | Result |
|---|---|
| `marc.rq` | All 5,842 records. Every field and subfield matches the XML, except 74 completely blank `008`s, which are absent. |
| `tables.rq` | `agents.csv` and `relators.csv` only |
| `contributions.rq`, `agents.rq` | Match the current graphs' 62,275 contribution, role and agent triples exactly, after #283 |

## How each step is checked

None of the constructed graphs contains blank nodes, so a sorted N-Triples diff is an exact
comparison.

1. **Baseline.** Build the current graphs from `main`, using the same sources
   and tool versions, and keep them in `graph/baseline/` (gitignored). Rebuild
   the baseline whenever `main` changes.
2. **Whole-dataset diff.** Compare the union of all constructed graphs before
   and after the step. This catches a triple lost between two concerns, which a
   diff of one concern would miss.
3. **Explain every difference.** A step merges with an empty diff, or with each
   difference listed in the PR as an old bug or a deliberate change. Bugs in the
   current queries are fixed on `main` first, as #283 was.
4. **Site diff.** Build the site before and after, and compare the pages.
5. **Fixture test.** Run the new query over a handful of records chosen for that
   concern's awkward cases, and compare with a committed expected result.

**Each step moves a concern; it never copies it.** The PR that adds the new
query also removes that logic from the old one, so `main` never has two versions
and can be released, or the migration paused, after any step.

## Steps

One PR each. The order puts shared pieces first and leaves the hardest, most
self-contained query until the pattern is settled.

### 1. Foundation (no change to the output)

- [ ] Add Make targets for the MARC copy, the table copy and the TDB2 store.
- [ ] Give `marc.rq` the record directories as prerequisites as well as the
      files, so that deleting a record triggers a rebuild (#261).
- [ ] Add a `make graph-diff` target that does the whole-dataset diff, and a
      runner for fixture tests.
- [ ] Settle the `marc#` and `table#` namespaces, and say in the docs that they
      are internal: the source store is never loaded into Fuseki.
- [ ] Extend the exact XML comparison used for the prototype into a committed
      check.

### 2. Contributions and agents

- [ ] Bring in `contributions.rq` and `agents.rq`, for both tracks, including
      the Zotero fallback.
- [ ] Remove the creator logic from both old queries. `artists-books.rq` must
      keep its name/title branch, and its `agents.csv` join, until step 3.
- [ ] Keep the `check_positions.py` gate. The new query still finds a field by
      its position in `agents.csv`.

### 3. Related works

- [ ] Port 740, 730 and 7xx name/title entries: `bf:relatedTo`, `bf:Relation`,
      work identifiers, and the related work's own contribution.
- [ ] Include 740s that are really variant titles
      (`740-variant-titles.csv`). The same field becomes one or the other, so
      the decision belongs in one query.
- [ ] Keep the hash inputs for the related-work URIs byte for byte, or every
      URI changes.

### 4. Identifiers

- [ ] Port the OCLC number, WorldCat link and ISBN for both tracks. This merges
      the two SPARQL copies of the OCLC rule.
- [ ] Decide whether `marc_oclc.py` should read the result instead of repeating
      the rule.

### 5. Titles

- [ ] Port 245, 246, `display-titles.csv` and the Zotero fallback, plus the
      book's `rdfs:label`.
- [ ] Preserve two rules that cross concerns: a hand-set title turns the 245
      into a variant title, and a 246 equal to the hand-set title is dropped.
- [ ] Preserve the rule that a book with no title from any source is not
      emitted. Later steps need the same test.

### 6. Languages

- [ ] Port 008, 041 `$a` and `$h`, 546, and the Zotero fallback, which applies
      only when the 008 has no language code.
- [ ] Port the reference works' language, which comes from Zotero alone.

### 7. Physical description and the rest of the record

- [ ] Port 300 `$a`/`$b`/`$c`, 250, 520 and the 856 image links.

### 8. Tables with no MARC

- [ ] Port construction methods, genre/form, subjects and the JSTOR images.
      These are joins between CSVs, so they need only `tables.rq`.

### 9. Works, and retiring the old queries

- [ ] Move what is left (type, `ab:itemKey`, `ab:heldBySloane`, the reference
      works' label) into `works.rq`.
- [ ] Delete `artists-books.rq` and `reference-works.rq`, and update the file
      lists in the Makefile and `tools/fuseki/Makefile`, and the reader of
      `graph/artists-books.ttl` in `sources/Makefile` (`oclc-groups.rq`).

### 10. Publications

- [ ] Port `publications.rq`, which already serves both tracks. The grouping of
      places and publishers (#196) can use `m:position` directly.
- [ ] Split it if that helps: MARC statement, Zotero cleanup, then the choice
      between them, including the year guard (#193).
- [ ] Confirm that `sources/publishers/mine.py --check` still passes unchanged.

### 11. The other MARC readers (optional)

- [ ] Point the construction and subject miners at the source store. Each now
      walks the XML itself.
- [ ] Consider the same for `sources/creators/mine.py`. It takes about 2 s in
      Python, so the only gain is one fewer MARC reader.

### 12. Documentation

- [ ] Rewrite the affected parts of `CLAUDE.md`, `README.md`,
      `docs/PIPELINE.md` and `docs/QUERY-PERFORMANCE.md`. Update them within
      each step too, where that step makes them wrong.

## Known traps

- **Repeated fields.** The current query takes an arbitrary value (`SAMPLE`)
  when a record has several. That affects 44 book records for 300 `$a`, 39 for
  300 `$c`, 21 for 520 `$a`, and 2 each for 250 and 546. The new queries should
  take the first by position, or keep them all. Either way, expect differences
  at step 7 (and for 546 at step 6), and list them in the PR.
- **Repeated `$0` and `$1`** are common in 7xx fields. Check how step 3 picks a
  related work's identifiers.
- **Unbound join variables match everything.** This caused #283. Don't join on a
  variable that may be unbound.
- **`BIND` sees only its own group.** Variables bound outside a `UNION` branch
  are invisible inside it. The first version of `contributions.rq` got this
  wrong and ran for ten minutes without finishing.
- **Empty cells differ.** Read directly, an empty CSV cell usually arrives as
  `""`. `tables.rq` drops it, so the variable is unbound instead.
- **Heap.** SPARQL Anything needs more than 2 GB for `artists-books.rq`.
  `marc.rq` runs in 3 GB, the Makefile's setting.
- **TDB2 allows one process at a time.** Rules can't run in parallel over the
  same store under `make -j` unless one process runs them all.

## Costs

Measured on the 8 GB sprite. These are single runs, some with other work going
on, so treat them as approximate.

| Now | Time | Staged | Time |
|---|---|---|---|
| `artists-books.rq` | 84 s | `marc.rq` | 41–47 s |
| `publications.rq` | 59 s | `tables.rq` (two tables) | 4 s |
| `reference-works.rq` | 4 s | Load the TDB2 store | 14 s |
| | | `contributions.rq` on the store | 3.5 s |

- **The end state is probably no slower**, but only the contributions rule has
  been timed.
- **Builds are slower partway through.** Until steps 9 and 10, a full build runs
  the old queries and the new stages.
- **Editing one record rebuilds the whole MARC copy and store**, about a minute
  before any rule runs. If that hurts, copy records in batches.
- **Disk:** about 430 MB for the MARC copy and 460 MB for the store, both
  gitignored under `graph/`.

## When to stop and reconsider

Steps 1–3 are the real test, since they replace the most tangled part of
`artists-books.rq`. Review after step 3, and stop there if:

- the new queries aren't clearly easier to read and change than what they
  replaced;
- the extra build time during the migration gets in the way of other work; or
- the differences keep turning out to be quirks that need copying, not bugs
  worth fixing.
