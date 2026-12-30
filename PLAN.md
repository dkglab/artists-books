# Plan: a staged build

**This plan is finished.** It is kept to say why the build is as it is, what was measured
and what was decided on the way. For how things are now, read
[`rules/README.md`](rules/README.md) (the rules), [`docs/PROVENANCE.md`](docs/PROVENANCE.md)
(asking where a statement came from) and [`docs/PIPELINE.md`](docs/PIPELINE.md) (the whole
build). "Today" and "the current queries" below mean the build before the plan.

The construct queries went straight from the MARC XML and the CSVs to
BIBFRAME. This plan split that into stages: copy the sources to RDF, transform
that copy with small rules, then enrich the result. The rules are written in
[SHACL 1.2 Inference Rules](https://www.w3.org/TR/shacl12-inference-rules/), and
the build records in RDF which rule and which source each statement came from.
The work moves one concern at a time, and each step is checked against the
graph the current queries build.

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
- **Provenance is lost.** Nothing in the graph says why a statement is there.
  Tracing the 30 wrong credits in #283 meant working back through the query and
  the MARC by hand. Which rule made a triple, and from which field, should be
  something you can query.
- **It is hard to test.** Checking a change to one field means rebuilding
  everything.

Speed is not the reason. The staged build may turn out somewhat faster, but
that is unproven (see [Costs](#costs)).

## Target

```
sources/marc/*-marc/*.xml ── marc.rq ───┐
                                        ├─► source graph ── SHACL rules ──► graph/<concern>.ttl
sources/**/*.csv ─────────── tables.rq ─┘                   (one rule set        │
                                                             per concern) ──► provenance
                                                                                 │
                                                                  enrichment rules (publishers,
                                                                  sort keys) ◄───┘
```

1. **Replicate.** `marc.rq` and `tables.rq` run in SPARQL Anything and copy the
   sources to RDF. They do no cleanup and no selection of fields. They stay
   plain queries, since they read files rather than a graph. Every record,
   field, subfield and table row gets an IRI, so provenance can point at it.
2. **Transform.** Each concern is one Turtle file, `rules/<concern>.ttl`, holding
   a `sh:RuleSet` of small, named `sh:SPARQLRule`s. It covers both books and
   reference works.
3. **Enrich.** Rule sets that read built graphs rather than sources: the publishers and
   the sort keys. They are in a second run of the rules.

Fuseki still loads the constructed graphs into one default graph, so the web
queries and templates don't change. Provenance goes in a separate named graph.

## The rules

```turtle
rule:contribution-marc a sh:SPARQLRule ;
  rdfs:label "Credit from a MARC creator field" ;
  dct:description "Credits the agent that agents.csv gives for a 100, 110, … field." ;
  dct:source marctag:100, marctag:700, table:agents ;       # and 110, 111, 710, 711
  dct:references issue:145, issue:170 ;
  sh:runOnce true ;
  sh:prefixes rule:prefixes ;
  sh:construct """CONSTRUCT { … } WHERE { … }""" .

rule:contributions a sh:RuleSet ;
  sh:hasRule rule:contribution-marc, rule:contribution-zotero, rule:role-marc, rule:role-zotero .
```

- **Many small rules.** Provenance is only as precise as the rules, so a rule
  covers one source for one kind of statement. Today's MARC and Zotero branches
  become separate rules.
- **Global rules, not shape rules.** A shape rule runs its query once for each
  focus node, which means thousands of runs per rule here, and pre-binding
  `$this` restricts the SPARQL it can use. A global rule runs once over the
  whole graph.
- **Run-once rules, in layers.** No rule here needs to repeat until nothing
  changes. Where one depends on another's output, such as a Zotero fallback that
  applies only when MARC gave nothing, it goes in a later `sh:layer`.
- **The rules graph is validated.** A SHACL shape requires every rule to be an
  IRI with a label, a description and a source. `make validate` checks it.

## Provenance

Four levels, all in RDF:

| Question | How it is recorded | Written by |
|---|---|---|
| What does this rule do, and why? | Properties of the rule itself, as above | Rule author |
| Which rule produced this triple? | `sh:sourceRule` on a reifier of the triple, as in the spec's section 9 | Runner |
| Which record and field did it come from? | `prov:wasDerivedFrom` on a reifier, pointing to the MARC field or table row | The rule's `CONSTRUCT` |
| Which build was this? | A `prov:Activity` with the commit, tool versions and input digests | `build_record.py`, after the runner |

For example, the credit in "why is this person on this book?" would be:

```turtle
<…/work/225WX3DB> bf:contribution <…/contribution/no2002057895>
  {| sh:sourceRule rule:contribution-marc |}
  {| prov:wasDerivedFrom <…/marc/book/225WX3DB/9> , <…/table/agents/2> |} .
```

The first source is the field, and the second is the row of `agents.csv` that says
who it names. `make why-credited KEY=225WX3DB` shows both.

- **Follow the chain back to the source.** The MARC field leads to its record,
  and the record to its file. The harvest server is already there as `999 $d`,
  except on the 1,290 held records, which came from the Sloane catalogue and have
  none. A table row leads to its CSV.
- **Who a creator is.** `agents.csv` says whether an identifier, a heading, a name
  or a hand decision gave a field its agent, and which decision (see
  [step 2](#2-contributions-and-agents)). The publishers table doesn't say so yet.
- **Field-level links go on the main statement only**: the edge from the work to
  a contribution, title or related work, not every label beneath it. Annotating
  everything would swamp the rules. Rule-level provenance covers every triple.
- **Reifiers are IRIs**, hashed from the triple and the rule, so the provenance is
  the same from one build to the next and can be diffed.
- **Build details are kept in a file of their own**, because they change every
  time.
- **Not covered:** the frozen `citations.ttl`, which no rule produces.

## The engine

**Decision: write a small runner on the Jena version we already pin**, and check
it against the W3C tests and a second engine. It is in [#284](https://github.com/dkglab/artists-books/pull/284): one
Java file with no new dependency, though compiling it needs a JDK.

The W3C [test suite](https://github.com/w3c/data-shapes/tree/gh-pages/shacl12-test-suite)
has an `inference-rules` section, and its implementation reports list engines
that pass it. Checked on 29 December 2026:

| Engine | Finding |
|---|---|
| [PurRDF](https://github.com/Blackcat-Informatics/purrdf) (Rust, Apache-2.0) | The closest fit. Reports no failures, supports `sh:sourceRule` in its Rust library, and refuses what it can't run. But version 5.1.5 couldn't run our full data (see below). |
| [sparq](https://github.com/sparq-org/sparq) (Rust, MIT) | Passes the rules tests it reports. Calls itself experimental. A code search found no `sh:sourceRule`. Not tried. |
| [eyemind](https://github.com/eyereasoner/eyemind) (JavaScript, MIT) | Passes the rules tests. A logic reasoner that produces proofs. A code search found no `sh:sourceRule`. Not tried. |
| [Shacler](https://github.com/abaronbo/shacler) (Rust) | Passes the rules tests. GitHub shows no licence. |
| TopQuadrant | Passes the rules tests. The report doesn't say which product, and a code search of its open-source SHACL API found neither `sh:runOnce` nor `sh:sourceRule`. |
| maplib | Rules only in the paid Enterprise Edition, without `sh:sourceRule`. |
| Jena, pySHACL | Jena has no SHACL rules engine. pySHACL runs the older SHACL-AF rules. |

**PurRDF on our data.** Through its Python package it gave exactly the same
26,020 triples as Jena on a small fixture, but was killed for lack of memory on
the full source graph (it was sharing the 8 GB sprite with another run). Its
command-line tool stopped with a stack-limit error on every rule we gave it,
even the simplest. The Python function has no option for `sh:sourceRule`. It is a
young project, begun in July 2026 and written mostly by one person, but it
releases often, so try it again at the review after step 3.

**Our runner on our data.** Run over the full source graph, the prototype's contributions and agents queries produced exactly
the same 62,275 triples, with a source rule for each, in 12.5 s including
loading. It passes the 11 W3C `inference-rules` tests in its subset and refuses
the other 31 rules tests. Six more test validation and are not run.

- **It implements a subset:** global SPARQL rules, `sh:layer`, `sh:order`,
  `sh:runOnce`, `sh:deactivated`, rule sets, prefixes, `urn:graph:base` and
  `sh:sourceRule`. Add temporary triples (`sh:tempTriple`) if shared
  intermediate values turn out to need them.
- **It must refuse anything else.** The spec requires a failure for an
  unsupported rule type. A skipped rule would mean missing data with no error.
- **The rules stay portable.** They use only standard vocabulary, so a complete
  engine such as PurRDF can replace the runner later.

**The spec is a moving target.** It is a W3C Working Draft that has changed
through December 2026. We target the
[18 December 2026 version](https://www.w3.org/TR/2026/WD-shacl12-inference-rules-20261218/)
and record that in the rules graph. Moving to a newer draft is a deliberate
change, checked against the W3C tests. The rule bodies are ordinary SPARQL
`CONSTRUCT`s, so little is lost if the vocabulary shifts.

### Other decisions

- **One process, in memory.** The runner loads the source graph once and runs
  every rule set, so no on-disk store is needed. It can also run a single rule
  set, for working on one concern.
- **No updates or deletes.** A rule only adds triples, and each rule set writes
  its own file.
- **Keep the filename `graph/publications.ttl`.** `sources/publishers/mine.py`
  and `review_cases.py` read it. The publishers rule set runs separately, after
  the `mine.py --check` gate that depends on that file. The sort keys are in that second
  run too, because they need the publishers' labels.

## Where things stand

All twelve steps are done. They are stacked PRs awaiting review:
[#284](https://github.com/dkglab/artists-books/pull/284) has the runner,
[#285](https://github.com/dkglab/artists-books/pull/285) the foundation,
[#286](https://github.com/dkglab/artists-books/pull/286) the first two rule sets,
`rules/contributions.ttl` and `rules/agents.ttl`,
[#287](https://github.com/dkglab/artists-books/pull/287) records in `agents.csv` how
each agent was chosen, [#288](https://github.com/dkglab/artists-books/pull/288) has
`rules/related-works.ttl`, [#290](https://github.com/dkglab/artists-books/pull/290)
checks that every record is for a listed work,
[#291](https://github.com/dkglab/artists-books/pull/291) has `rules/identifiers.ttl`,
[#294](https://github.com/dkglab/artists-books/pull/294) has `rules/titles.ttl`,
[#295](https://github.com/dkglab/artists-books/pull/295) has `rules/languages.ttl`,
[#296](https://github.com/dkglab/artists-books/pull/296) has `rules/descriptions.ttl`,
[#298](https://github.com/dkglab/artists-books/pull/298) has `rules/construction.ttl`, `rules/subjects.ttl` and `rules/images.ttl`,
[#299](https://github.com/dkglab/artists-books/pull/299) has `rules/works.ttl`,
[#300](https://github.com/dkglab/artists-books/pull/300) has `rules/publications.ttl`, `rules/publishers.ttl` and `rules/sort-keys.ttl`,
[#301](https://github.com/dkglab/artists-books/pull/301) mines the construction and subject headings from the copy of the MARC,
[#302](https://github.com/dkglab/artists-books/pull/302) drafts decisions for the headings that had none,
and [#303](https://github.com/dkglab/artists-books/pull/303) has the documentation.
[`rules/README.md`](rules/README.md) says how to add another rule set.

The rules give the same triples as the queries they replace: 62,275 for contributions,
roles and agents, 3,405 for related works, 29,090 for identifiers, 48,305 for titles,
7,997 for languages, 28,511 for descriptions, 3,290 for construction, 3,485 for subjects,
21,996 for images, 17,607 for works, 51,027 for publications, 24,195 for publishers
(3,764 of them from `rules/agents.ttl`) and 40,214 for sort keys, except that one book's
title now has its parts in the right order (step 5), two books have a second language note
(step 6), 67 books have more of their physical description or summary, and 169 books'
dimensions no longer end in "+" (both step 7). `artists-books.rq`, 1,435 lines on `main`,
and `reference-works.rq`, 329, are gone, and so are the other construct queries. What is
left in `queries/` copies the sources, or says why a person is credited.

## How each step is checked

None of the constructed graphs contains blank nodes, so a sorted N-Triples diff
is an exact comparison.

Provenance is left out of these comparisons, because today's build has none.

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
5. **Fixture test.** Run the new rule set over a handful of records chosen for
   that concern's awkward cases, and compare with a committed expected result,
   including its provenance.
6. **Provenance check.** Every triple the rules produce has at least one
   `sh:sourceRule`, and every annotated statement links to a source that exists.

**Each step moves a concern; it never copies it.** The PR that adds the new
rules also removes that logic from the old one, so `main` never has two versions
and can be released, or the migration paused, after any step.

## Steps

One PR each. The order puts shared pieces first and leaves the hardest, most
self-contained query until the pattern is settled.

### 1. Foundation (no change to the output)

- [x] Write the runner, and run the whole W3C `inference-rules` suite against
      it, pinned to a commit. Tests within its subset must pass, and it must
      refuse the rest. Done in [#284](https://github.com/dkglab/artists-books/pull/284), awaiting review.
- [x] Record each build as a `prov:Activity`, in `graph/build.trig`. A script does
      this rather than the runner, which knows nothing of the sources, SPARQL
      Anything or the commit.
- [x] Run each fixture through PurRDF as well, as an independent check that the
      rules don't depend on Jena. Part of `make test-rules`.
- [x] Add Make targets for the MARC copy, the table copy and the rules. A new
      `rules/<concern>.ttl` is picked up by the Makefiles without further changes.
- [x] Give `marc.rq` the record directories as prerequisites as well as the
      files, so that deleting a record triggers a rebuild (#261), and add each
      record's file to its output.
- [x] Give table rows IRIs in `tables.rq`, such as `table/agents/5`.
- [x] Add `make graph-diff`, which does the whole-dataset diff, with `make
      graph-baseline` for the other side of it, and `make test-rules` for the
      fixtures.
- [x] Settle the namespaces for the source graph, the rules and the provenance
      (listed in `rules/README.md`), and define the new terms in `docs/vocab.ttl`.
- [x] Write the shape that validates the rules graph (`rules/shape.ttl`), and add
      it to `make validate`. The build checks it too, because the runner would
      leave out a rule that is in no rule set.
- [x] Load provenance into Fuseki as a named graph. The web queries don't see it.
      Startup is acceptable (see [Costs](#costs)).
- [x] Extend the exact XML comparison used for the prototype into a committed
      check, `check_copy.py`. It covers the tables as well, and runs whenever a
      copy is made.

### 2. Contributions and agents

- [x] Turn `contributions.rq` and `agents.rq` into rules, for both tracks,
      including the Zotero fallback. That fallback needs no later layer, because
      `build.py` has already chosen the books it applies to.
- [x] Add the first field-level provenance, and write the query that answers
      "why is this person credited on this book?"
      ([`queries/why-credited.rq`](queries/why-credited.rq), run by `make
      why-credited`).
- [x] Remove the creator logic from both old queries. `artists-books.rq` keeps its
      name/title branch, and its `agents.csv` join, until step 3.
- [x] Decide whether `agents.csv` should record how each agent was resolved. Yes,
      in a PR of its own (below). About half of the MARC creator fields, 5,296 of
      11,162, have no identifier. Their agent rests on a heading, a name or a hand
      decision, and neither the field nor its row says which.
- [x] Add that to `agents.csv`. `matchedBy` says whether an identifier, a heading,
      a name or a decision placed the field, and `decisions` which decision. No
      triple in the graphs changes.
- [x] Keep the `check_positions.py` gate. The rules still find a field by its
      position in `agents.csv`, so the build now makes the check before it runs them.

### 3. Related works

- [x] Port 740, 730 and 7xx name/title entries: `bf:relatedTo`, `bf:Relation`,
      work identifiers, and the related work's own contribution. Books only, as
      before: 41 such fields of reference works are still not used.
- [x] Include 740s that are really variant titles
      (`740-variant-titles.csv`). The same field becomes one or the other, so
      the decision is in one rule, `rule:related-title-740`.
- [x] Keep the hash inputs for the related-work URIs byte for byte, or every
      URI changes.
- [x] Remove the name/title branch and the `agents.csv` join from
      `artists-books.rq`.
- [x] Let `make fixture` take single fields, and leave out those that no rule in the
      set names in its `dct:source`. Whole records made this fixture 11,000 lines.
- [x] Fail the build if a record or a row of `agents.csv` is for a work that isn't
      listed (`check_works.py`). The old queries started from the lists of works. The
      rules start from the records, so they would describe a work that the dedup had
      merged into another.

### 4. Identifiers

- [x] Port the OCLC number, WorldCat link and ISBN for both tracks. This merges
      the two SPARQL copies of the OCLC rule.
- [x] Decide whether `marc_oclc.py` should read the result instead of repeating
      the rule. No. Its `record_id()` asks whether a 001 is an OCLC number at all, which
      the graph says only in its provenance, so part of the rule would stay in Python
      anyway, and the review sheets would need a built graph. Instead, the build fails
      if the two disagree on any record (`check_oclc.py`, 1 s).
- [x] Copy `artists-books.csv` and `reference-works.csv` to the source graph, for the
      ISBNs. Steps 5, 6, 9 and 10 need them too.
- [x] Let `make fixture` leave out the tables that no rule in the set names, as it does
      fields. Otherwise every fixture would get rows from those two lists.

### 5. Titles

- [x] Port 245, 246, `display-titles.csv` and the Zotero fallback, plus the
      book's `rdfs:label`. One rule reads the 245 and the 246, because the old query
      had the code that cleans a title and joins its parts twice.
- [x] Preserve two rules that cross concerns: a hand-set title turns the 245
      into a variant title, and a 246 equal to the hand-set title is dropped. A 245
      equal to it is now dropped too. No book has one.
- [x] Preserve the rule that a book with no title from any source is not
      emitted. `artists-books.rq` still makes the test, for the seven such books.
      `publications.rq` and `rule:isbn-zotero` each have a copy, but don't count a title
      set by hand, so a book with no other title would get no imprint or ISBN. No book is
      like that yet. Steps 9 and 10 replace all three.
- [x] Take the parts of a title in the record's order. The old query couldn't, and put a
      `$n` before a `$p`. This changes one title: `8FRBLQQU` is "To place.
      Haraldsdóttir. Part two", not "To place. Part two, Haraldsdóttir".
- [x] Fail the build if a row of `display-titles.csv` is for a book that isn't listed
      (`check_works.py`). The old query ignored such a row.
- [x] Fail the build if a book's record doesn't have exactly one 245, or if one of its
      245s and 246s doesn't have exactly one `$a`, before its other parts
      (`check_titles.py`, 1 s). All of them do now. The old query took one value of each,
      and always put the `$a` first. The rule would make two titles, or a garbled one.

### 6. Languages

- [x] Port 008, 041 `$a` and `$h`, 546, and the Zotero fallback, which applies
      only when the 008 has no language code. The 008's rule is in a layer of its own, so
      that the Zotero rule only has to ask whether the book has a language yet.
- [x] Keep every 546. The old query took one, not always the first. Two books have two,
      and now show both: `8ABPWW6Z` and `VPHMSVHB`. The second is `/language-note/2`.
- [x] Port the reference works' language, which comes from Zotero alone. It stays text
      ("English"), and is not made an LC language as a book's is.
- [x] Copy `languages.csv` to the source graph.

### 7. Physical description and the rest of the record

- [x] Port 300 `$a`/`$b`/`$c`, 250, 520 and the 856 image links. Books only, as before.
      They are one rule set, `rules/descriptions.ttl`.
- [x] Keep every value of a repeated field. The old query took one, not always the first:
      `25QCQLJD` was "1 wooden box", without the 30 volumes in it. This changes 67 books.
      The second extent or summary is `/extent/2` or `/summary/2`.
- [x] If a book has several extents, give each the dimensions of its own 300, so that the
      book page can show "30 volumes, 16 cm" and "1 wooden box, 21 x 28 x 16 cm". The book
      has all the dimensions too, as before.
- [x] Leave out the notes that a few records have in 300s of their own, such as an
      artist's statement. There are 10, in 6 records, and two of those books had one as
      their extent. The rule goes by their form: an `$a` alone, ending in a period, in a
      record where another 300 gives dimensions.
- [x] Leave out the size of something that comes with a book, a `$c` after an `$e`. Only
      `WD7GKC3E` has one ("18 cm)", for a booklet). Drop the "+" that leads to an `$e`
      from the end of the dimensions, which 169 books had.
- [x] Read only the names of the record files in `artists-books.rq`, to see which books
      have a record. It takes 5 s now, and took 23 s before this step.

### 8. Tables with no MARC

- [x] Port construction methods, genre/form, subjects and the JSTOR images.
      These are joins between CSVs, so they need only `tables.rq`. They are three rule
      sets, `rules/construction.ttl`, `rules/subjects.ttl` and `rules/images.ttl`, and
      nothing in the output changes.
- [x] Record the rows that each came from: the heading and the decision that gave it a
      concept, or the link and the image file. `occurrences.csv` didn't say which MARC field
      a heading is from. Step 11 added that.
- [x] Make the thumbnail from the image that the first rule gave, instead of joining the
      tables and naming the view a second time.
- [x] Fail the build if a row of either `occurrences.csv` or of `artstor-ssid.csv` is for a
      book that isn't listed (`check_works.py`). The old query ignored such a row.
- [x] Fail the build if a `conceptId` in use in either `decisions.csv` isn't a slug
      (`check_concepts.py`). From an id with a space, the old query made an invalid IRI,
      the same one as in the scheme. The rules make none, so every book would lose the
      concept.

### 9. Works, and retiring the old queries

- [x] Move what is left (type, `ab:itemKey`, `ab:heldBySloane`, the reference
      works' label) into a `works` rule set, `rules/works.ttl`. Nothing in the output
      changes.
- [x] Ask the title rules' output whether a book has a title, instead of repeating the
      test (step 5). Only `rule:book` asks. `rule:isbn-zotero`, `rule:language-zotero` and
      `rule:language-reference` ask whether the work has its type. So a book whose only title
      is set by hand would now get its ISBN too. No book is like that yet.
- [x] Put those rules in the layers after the titles, which end in layer 2: `rule:book` is in
      layer 3, and the rules that ask for its type in layer 4. `rule:language-041` moved to
      layer 4 too, because `rule:language-zotero` must not see what it gives.
- [x] Let a rule name another rule set's graph in its `dct:source` (`graph:works`), and let
      `make fixture` copy what that graph says of the fixture's works. Steps 9 and 10 are the
      first whose rules need another set's output.
- [x] Delete `artists-books.rq` and `reference-works.rq`, and update the file
      lists in the Makefile and `tools/fuseki/Makefile`, and the reader of
      `graph/artists-books.ttl` in `sources/Makefile` (`oclc-groups.rq`).

### 10. Publications

- [x] Port `publications.rq`, which already serves both tracks. The grouping of
      places and publishers (#196) can use `m:position` directly. Nothing in the output
      changes.
- [x] Split it if that helps: MARC statement, Zotero cleanup, then the choice
      between them, including the year guard (#193). It is 13 rules, and the choice comes
      first: three rules give each work its publications, from its record or from Zotero, and
      annotate them with where they came from. The others read the annotations.
- [x] Give every publication that a record names, even one whose place and publisher are
      only said to be unknown. The old query left out such a one if it wasn't the first. No
      record has one, and the site skips an imprint with nothing in it.
- [x] Leave lookaheads and `\b` out of the regular expressions. They are not in the SPARQL
      standard, and PurRDF couldn't run them.
- [x] Ask `rules/works.ttl` whether a work is in the graph. `publications.rq` had the last
      copy of the title test, which didn't count a title set by hand (step 5).
- [x] Confirm that `sources/publishers/mine.py --check` still passes unchanged.
- [x] Turn `publishers.rq` and `sort-keys.rq` into rules, in a second run. The publishers of
      `agents.csv` are described only in `graph/agents.ttl` now, and not a second time in
      `graph/publishers.ttl`.
- [x] Give the publishers' table a copy of its own. It is made from `graph/publications.ttl`,
      so in the first run's copy it would be a cycle. `tables.rq` now takes the list of
      tables from a CSV, which the Makefile reads too, so a table is listed once.

### 11. The other MARC readers (optional)

- [x] Point the construction and subject miners at the source graph. Each walked the XML
      itself. They find the same headings as before, and nothing in the graphs changes.
- [x] Pick the heading fields out of the copy first (`extract_fields.py`, 3 s). `arq` takes
      18 s to load the whole copy, and each miner now takes 5 s, where it took about 20.
- [x] Give each row of `occurrences.csv` the tag and position of its field, and let
      `rules/construction.ttl` and `rules/subjects.ttl` cite the field too (step 8). A
      heading that a record has twice now has two rows.
- [x] Fail the build if either `occurrences.csv` doesn't match the records
      (`graph/.headings-checked`, 14 s when the MARC has changed). A stale one used to keep
      the headings of a deleted record and miss those of a new one, with no error, and now it
      would name the wrong fields as well. The build runs the miners themselves for this, so
      there is no second copy of their logic.
- [x] Sum up `candidates.csv` from `occurrences.csv`, instead of mining the MARC again with a
      second copy of the logic. Nothing remade it after a record was deleted, so it was out of
      date. `make -C sources headings-rebuild` now makes both, and the SKOS schemes.
- [x] Consider the same for `sources/creators/mine.py`. No. It takes 2 s in Python, and
      reading the copy would take longer. `check_positions.py` already runs it in each build,
      so its table can't be stale either.

### 12. Documentation

- [x] Document how to write a rule and how to query provenance. `rules/README.md` now
      starts from what a rule looks like and what it can read, and says how to change one
      and check the change. `docs/PROVENANCE.md` is new. Its queries were all run on the
      built graphs, and its table of which statements name a source was checked against the
      provenance itself.
- [x] Rewrite the affected parts of `CLAUDE.md`, `README.md`,
      `docs/PIPELINE.md` and `docs/QUERY-PERFORMANCE.md`. Update them within
      each step too, where that step makes them wrong. `CLAUDE.md` is 30 KB instead of 50,
      because the rules' own descriptions say most of what it repeated about them.
- [x] Copy the traps below that still matter to `rules/README.md` and
      `docs/QUERY-PERFORMANCE.md`, so that nobody has to look for them here.

## Known traps

- **Repeated fields.** The old query took an arbitrary value (`SAMPLE`)
  when a record had several. That affected 44 book records for 300 `$a`, 39 for
  300 `$c`, 21 for 520 `$a`, and 2 each for 250 and 546. Steps 6 and 7
  keep them all.
- **Repeated `$0` and `$1`** are common in 7xx fields, but not in those that name a
  related work: none has two of either.
- **Annotations are slow to look up from one end.** `<<( ?work ?p ?o )>>` with an unbound
  `?work` makes Jena go through every annotation. `rule:worldcat-page` took 19 s that way,
  and 0.1 s after its pattern named the work first. `rule:language-zotero` took 14 s when it
  looked up which field gave a book its language, though it named the work, and 0.6 s when
  it left that to the layers. The time grows with the provenance, so check the runner's
  time for each rule.
- **Rule sets see each other.** They all run in one graph, so a rule can pick up what
  another file's rules gave in an earlier layer. A fixture runs one set by itself and
  can't show this. The whole-dataset diff can.
- **Unbound join variables match everything.** This caused #283. Don't join on a
  variable that may be unbound.
- **`BIND` sees only its own group.** Variables bound outside a `UNION` branch
  are invisible inside it. The first version of `contributions.rq` got this
  wrong and ran for ten minutes without finishing.
- **Empty cells differ.** Read directly, an empty CSV cell usually arrives as
  `""`. `tables.rq` drops it, so the variable is unbound instead.
- **Removing a branch can break the rest of a query.** With its creator branch gone,
  `reference-works.rq` ended its per-record `SERVICE` with a `BIND`, and SPARQL
  Anything then failed to find the files. `docs/QUERY-PERFORMANCE.md` says how to
  avoid it.
- **Heap.** SPARQL Anything needed more than 2 GB for `artists-books.rq` when it read the
  MARC. `marc.rq` runs in 3 GB, the Makefile's setting.
- **The table of publishers is made from a graph.** `mine.py` reads the names from
  `graph/publications.ttl`, so nothing in the first run may read `publishers.csv`.
- **A fixture can look complete and not be.** With 14 real works, chosen for their
  oddities, and four made-up ones, the publications fixture missed 38 of 100 deliberate
  mistakes in the rules. It took 21 more made-up works to catch them all. Break each
  condition once, and see.
- **Backslashes double in Turtle.** A regex written `"^\\s+"` in a `.rq` file
  becomes `"^\\\\s+"` inside `sh:construct`. Getting it wrong can fail silently, so
  the fixture tests must cover each cleanup pattern.
- **Blank-node reifiers are new on every run.** Always give a reifier an IRI.

## Costs

Measured on the 8 GB sprite. These are single runs, some with other work going
on, so treat them as approximate.

| Now | Time | Staged | Time |
|---|---|---|---|
| `artists-books.rq` (until step 9) | 84 s | `marc.rq` | 41–50 s |
| `publications.rq` (until step 10) | 59 s | Check of the MARC copy | 10 s |
| `reference-works.rq` (until step 9) | 4 s | `tables.rq` (fourteen tables) | 8 s |
| | | Runner: load the source graph | 8–9 s |
| | | Runner: contributions and agents | 1.5 s |
| | | Runner: related works | 1.3 s |
| | | Runner: identifiers | 0.7 s |
| | | Runner: titles | 1.6 s |
| | | Runner: languages | 1.1 s |
| | | Runner: descriptions | 2.4 s |
| | | Runner: construction, subjects and images | 0.3 s |
| | | Runner: works | 0.2 s |
| | | Runner: publications | 5 s |
| | | Runner: write the graph and the provenance | 3 s |
| | | Check of the tables of headings (step 11) | 14 s |
| | | `mine.py --check` | 8 s |
| | | Runner: publishers and sort keys, with loading | 9 s |

- **The graphs take as long to build as before**, about two and a half minutes from
  nothing: 147 s for the three queries that read the MARC, and 154 s for the copies, both
  runs and all the checks. Step 11 adds 14 s, to check the headings. Changing a rule is quicker, because the MARC is then not read
  again, which saves about a minute.
- **Editing one record rebuilds the whole MARC copy**, about a minute with its
  check, before any rule runs. If that hurts, copy records in batches.
- **Provenance is bigger than the data.** Rule-level provenance adds two triples
  for each one produced, and the field-level links add more: 993,753 triples in all, for
  337,633 in the graphs.
- **Fuseki starts more slowly now that everything has provenance.** It takes 20 s and
  2.8 GB of memory, instead of 6 s and 0.9 GB. It starts once in each build.
- **Disk:** about 430 MB for the MARC copy, and about 560 MB for the provenance, which is
  written twice, as N-Triples and as the TriG that Fuseki loads. All of it is gitignored
  under `graph/`.

## When to stop and reconsider

Steps 1–3 are the real test, since they replace the most tangled part of
`artists-books.rq`. Review after step 3, and stop there if:

- the runner needs much more than its planned subset of the spec;
- the new rules aren't clearly easier to read and change than what they
  replaced;
- the extra build time during the migration gets in the way of other work; or
- the differences keep turning out to be quirks that need copying, not bugs
  worth fixing.

What step 3 showed:

- **The runner needed no change.** Temporary triples weren't needed either, because the
  rules in layer 1 find their field through layer 0's annotations.
- **There is no less code.** Without comments, `artists-books.rq` lost 186 lines, and
  `rules/related-works.ttl` has 245, of which 79 are labels, descriptions and sources.
  What improves is that each of the eight rules can be read, tested and traced alone.
- **The rules themselves add 1.3 s.** The extra build time is still in making the copies
  and loading them.
- **Three quirks were copied**, all minor, so that the output stayed the same:
  - Two 740s with a `$5` are about one library's copy, but still give related works
    ("Juvenile Historical Collection").
  - Four 730s with ind2 2 don't say that the book contains the work.
  - Four name/title fields lose their `$n` ("Sonnets from the Portuguese", not "Sonnet
    43"). For `EKZAZ8Q5`, a 740 then gives the same work again with its number.
- **PurRDF** had no newer version than 5.1.5 on 29 December 2026, so there is nothing
  new to try.
