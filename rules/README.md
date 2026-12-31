# Rules

The graphs are built by small SPARQL rules, one file for each concern. Each `<name>.ttl`
here holds one `sh:RuleSet`, `rule:<name>`, and builds `graph/<name>.ttl`. The format is
[SHACL 1.2 Inference Rules](https://www.w3.org/TR/2026/WD-shacl12-inference-rules-20261218/),
and our runner for it is [`tools/shacl-rules`](../tools/shacl-rules/README.md).

This page says how to write and change a rule. [`docs/PROVENANCE.md`](../docs/PROVENANCE.md)
says how to ask which rule and which field a statement came from.

- [The rule sets](#the-rule-sets)
- [How a rule is written](#how-a-rule-is-written)
- [What a rule can read](#what-a-rule-can-read)
- [Changing a rule](#changing-a-rule)
- [Adding a rule set](#adding-a-rule-set)
- [Advice](#advice)
- [What a rule can count on](#what-a-rule-can-count-on)
- [Names](#names)

## The rule sets

The rules run twice. The first run reads copies of the MARC and the tables. The second reads
the graphs that the first one made, with `sources/citations.ttl` and the SKOS schemes. All
the sets of a run share one graph and run in layers, lowest first.

| Rule set | What it says | Works | Layers |
|---|---|---|---|
| **First run** | | | |
| `works` | which books and reference works there are | both | 0, 3–4 |
| `titles` | a book's title, its variant titles and its label | books | 0–3 |
| `contributions` | who is credited on a work, and in what role | both | 0–1 |
| `agents` | the people and bodies credited | both | 0 |
| `related-works` | the works that a book contains, derives from or belongs to | books | 0–1 |
| `identifiers` | OCLC number, WorldCat page and ISBN | both | 0–2, 4 |
| `languages` | a work's languages, and a book's original languages and language notes | both | 0, 4–5 |
| `descriptions` | extent, illustrations, dimensions, accompanying material, edition, summary, and images on other sites | books. Accompanying material: both | 0–1 |
| `construction` | how a book is made, and what its genre is | books | 0–1 |
| `subjects` | what a book is about | books | 0 |
| `images` | the images from JSTOR, and a thumbnail | books | 0–2 |
| `publications` | who published and distributed a work, where and when | both | 4–11 |
| **Second run** | | | |
| `publishers` | who the publishers and distributors named in `graph/publications.ttl` are | both | 0 |
| `sort-keys` | a key to order everything with a label by | everything | 1 |

The other files here are not rule sets. `prefixes.ttl` has the prefixes that every rule can
use, and names the version of the SHACL draft that the rules follow. `shape.ttl` is the SHACL
shape that every rule must meet.

## How a rule is written

This is `rule:title-by-hand`, from [`titles.ttl`](titles.ttl), a little shortened:

```turtle
rule:title-by-hand a sh:SPARQLRule ;
  rdfs:label "Title set by hand" ;
  dct:description """Gives a book the title in its row of display-titles.csv. …""" ;
  dct:source table:display-titles ;
  dct:references issue:263 ;
  sh:runOnce true ;
  sh:prefixes rule:prefixes ;
  sh:construct """
    CONSTRUCT {
      ?work bf:title ?title ~ ?note {| prov:wasDerivedFrom ?row |} .
      ?title a bf:Title ; rdfs:label ?main ; bf:mainTitle ?main .
    }
    WHERE {
      ?row a t:DisplayTitle ; xyz:canonicalKey ?key ; xyz:mainTitle ?main .
      BIND(IRI(CONCAT(STR(ab:), "work/", ?key)) AS ?work)
      BIND(IRI(CONCAT(STR(?work), "/title")) AS ?title)
      BIND(IRI(CONCAT(STR(ab:), "annotation/", SHA256(CONCAT("title ", STR(?row))))) AS ?note)
    }
  """ .
```

| Property | What to give |
|---|---|
| `rdfs:label` | A few words. `make why-credited` shows it. |
| `dct:description` | What the rule does, and why: which records are odd, and what was decided about them. |
| `dct:source` | One for each thing that the rule reads: `marctag:245`, `table:agents`, `graph:works`, or `file:citations.ttl`. `make fixture` goes by these. |
| `dct:references` | The issues where it was decided, if any. |
| `sh:layer` | A number, if it must run after other rules. The default is 0. |
| `sh:runOnce`, `sh:prefixes` | Always `true` and `rule:prefixes`. |
| `sh:construct` | The query. |

It must also be listed in its set, with `sh:hasRule`. The build checks all of this before it
runs the rules, because the runner would leave out an unlisted rule with no error.

**The query annotates its main triple** with the field or row that it came from. In
`?work bf:title ?title ~ ?note {| prov:wasDerivedFrom ?row |}`, the part after the `~` names
the annotation, and the part in `{| |}` is what it says. The runner puts these in the
provenance and not in the graph, and records by itself which rule gave each triple.
Annotate the triple that leads to a node, not each label beneath it. `?note` needs an IRI
under `annotation/`, made from the source, and from the value too if one field can give
several.

## What a rule can read

**The MARC records**, as `queries/marc.rq` copies them. `m:track` is `"book"` or
`"reference"`, and `m:key` ends the work's IRI. This finds each 250 `$a` of a book:

```sparql
?record m:track "book" ; m:key ?key ; m:field ?field .
?field m:tag "250" ; m:subfield ?s .
?s m:code "a" ; m:value ?value .
BIND(IRI(CONCAT(STR(ab:), "work/", ?key)) AS ?work)
```

A field also has `m:ind1`, `m:ind2` (a blank is a space) and `m:position`, and so has each
subfield a position. A control field, such as the 008, has its `m:value` directly. Values are
exactly as recorded, with the punctuation, and with any spaces at either end.

**The tables**, as `queries/tables.rq` copies them. A row has a class, a `t:position`, and
one property for each column that isn't empty, so match a column that can be empty in an
`OPTIONAL`:

```sparql
?row a t:Language ; xyz:code ?code ; xyz:label ?label .
```

[`docs/vocab.ttl`](../docs/vocab.ttl) defines all these terms.
[`queries/tables.csv`](../queries/tables.csv) lists the tables and their classes. To add one,
add a line there, and its class to `docs/vocab.ttl`.

**What earlier layers gave**, from any rule set, with the annotations. `rule:role-marc`, in
layer 1, asks which field gave each credit in layer 0, and doesn't choose the fields again:

```sparql
?note rdf:reifies <<( ?work bf:contribution ?contribution )>> ; prov:wasDerivedFrom ?field .
?field m:subfield ?e .
?e m:code "e" ; m:value ?raw .
```

So an annotation is not only a record for people to read. Removing that one would lose every
role from MARC. `contributions`, `related-works`, `titles`, `descriptions`, `construction`,
`images`, `identifiers` and `publications` all have rules that read annotations.

A rule can't see `sh:sourceRule`, which the runner adds at the end.

## Changing a rule

```
make validate          # are the rules well formed? (a few seconds)
make test-rules        # run each fixture, in our runner and in PurRDF (30 s)
make graph/titles.ttl  # run the rules, all the sets of a run together (1 min)
make graph-diff        # what changed in the graphs, all of them together
make all               # build the site
```

1. **Add the case to the fixture first**, if it isn't there. A fixture is a few works that
   show a rule set's odd cases, in `tests/rules/<name>/`. `make fixture` adds real records
   (see [below](#adding-a-rule-set)), and `made-up.ttl` is for what no record has yet.
2. **Change the rule**, and run `make test-rules`. It prints what differs from
   `expected.ttl`. When that is what you meant, run `make test-rules UPDATE=1`, and read the
   diff of `expected.ttl` before you commit it. It gives each triple with its rule and its
   source.
3. **Run the rules on everything.** The runner prints how many triples each rule gave, and
   how long it took. Few take more than a second. One that takes ten has a
   [problem](#queries).
4. **Compare the graphs with main's.** `make graph-baseline` builds main's, in about 3
   minutes, and then `make graph-diff` compares them all as one dataset, with the frozen
   graphs in `sources/`. Do it again whenever main changes. It counts the differences for
   each property, and lists them all in `graph/diff.txt`. Explain every one. A fixture can't
   show what a change does to the other rule sets, and this can. CI posts the same comparison
   on every pull request.

The provenance is not part of `graph-diff`. `expected.ttl` shows it for the fixtures, and the
build fails if a triple has no rule, or an annotation names a field or row that isn't there.

## Adding a rule set

1. Write `rules/<name>.ttl`. The Makefiles find it by themselves, and Fuseki
   loads its graph. The build fails if its rule set isn't `rule:<name>`, or if it
   has a second one. [`tests/rules/example/rules.ttl`](../tests/rules/example/rules.ttl) is a
   complete small example.
2. If it reads what other rule sets give, a later layer is usually enough. It needs the
   second run only if something outside the rules has to come between, as `mine.py` does for
   `publishers.ttl`, or if it reads the citations or the schemes. Then add it to `ENRICHMENT`
   in the Makefile, and any table of its own to `queries/enrich-tables.csv`.
3. Pick the awkward records and run
   `make fixture NAME=<name> OF="225WX3DB 23XXDBF4 relators"`.
   This writes `tests/rules/<name>/input.ttl`, with the MARC records of those two
   works, the table rows that mention their keys, and the whole of `relators`. Of what
   the works bring, it keeps only the MARC fields and the tables that the rules name in
   their `dct:source`, so write the rules first. If they name another rule set's graph, as
   in `graph:works`, it adds what `graph/works.ttl` says of those works.
   - From a long record, take single fields by position, such as `225WX3DB/9`.
   - For rules that read only tables, list the rows: `agents/1 agents/5`. Do the same for a
     table without the works' keys, such as `construction-decisions`.
   - For a case that no record has yet, write the fields by hand in `made-up.ttl` beside
     it, as [`related-works`](../tests/rules/related-works/made-up.ttl) does.
     [`sort-keys`](../tests/rules/sort-keys/made-up.ttl) has nothing else, because it reads
     only labels.
4. Run `make test-rules UPDATE=1`, and read `expected.ttl` before committing it.
   `make test-rules` fails for a rule set with no fixture.
5. Break each condition in the rules once, and see that the fixture fails. One can look
   complete and not be: the first one for `publications` had 18 works, and missed 38 of 100
   deliberate mistakes.
6. Add the set to the table above.

## Advice

### Rules

- **Give each rule one source and one kind of statement.** The provenance is only
  as precise as the rules.
- **Keep every value of a repeated field**, unless there is a reason to choose. To choose,
  say how. `SAMPLE` takes any.
- **Decide once, and let the annotation say what was decided.** The first rules of
  `publications.ttl` choose between a work's MARC record and Zotero, and group the places
  and publishers. They annotate each `bf:provisionActivity` with the record and the
  subfields, or with the row. The later rules start from those, and repeat neither test.
- **Check an IRI made from a source's text**, with `FILTER(ISIRI(IRI(?id)))`. If the
  text can't be an IRI, the main triple is dropped, but its annotation is not.
- **Don't change what goes into a hash that makes an IRI** without meaning to. The IRIs of
  variant titles and related works have a hash of their text, so a small change in how that
  is cleaned changes them all.

### Layers

- **Put a fallback in a later `sh:layer`**, where it can see what the earlier rules gave. In
  `titles.ttl`, each source of the title is one layer later than the source that it gives way
  to. In `languages.ttl`, only the 008 is in layer 0, so that Zotero's language, in layer 4,
  gives way to it and not to a 041. Any other rule that gives a language belongs in layer 4 or
  later too.
- **A rule sees what every set gave in earlier layers**, not only its own.
  `rule:role-marc` reads every annotated `bf:contribution`, so `rule:related-work-creator`,
  whose credits are on another work, is in the same layer, where neither sees the other. A
  fixture runs one rule set by itself, so only `make graph-diff` can catch this kind of
  mistake.
- **To use what another rule set gives, run in a later layer** and name its graph in the
  `dct:source`. `rule:book` is in layer 3 because the last titles are in layer 2.
- **A row of `artists-books.csv` or `reference-works.csv` is a work only if it has a title.**
  A rule that starts from one asks `works.ttl`, from layer 4 on:
  `FILTER EXISTS { ?work a ab:ArtistsBook }`. If it covers both kinds, `?work ab:itemKey ?key`
  finds the work, because only a work has a key.

### Queries

- **Double every backslash.** `\s` is `\\s` in a SPARQL string and `\\\\s` inside
  `sh:construct`. Getting it wrong can fail with no error, so cover each cleanup pattern in
  the fixture.
- **Keep to regular expressions that every engine has.** `\b`, `(?=…)` and `(?!…)` work in
  Jena, but are not in the SPARQL standard. Write `(^|[^\p{L}\p{N}])` for the start of a
  word, and put it back with `$1`. Give `"i"` as an argument, not as `(?i)`.
- **Match the triple itself before asking for its annotation.** Jena can look up an
  annotation of `<<( ?work ?p ?o )>>` only if it knows all three. If not, it goes through
  every annotation, and may do that for each row. `rule:worldcat-page` took 19 s without
  its first line, and 0.1 s with it.
- **Don't join on a variable that may be unbound.** It matches everything. This gave 25
  books 30 wrong credits once (#283).
- **`BIND` sees only its own group**, not the variables bound outside a `UNION`
  branch.

## What a rule can count on

The build checks these before it runs the rules, and fails if one is not so. A rule needn't
check again.

| Always so | Checked by |
|---|---|
| Every MARC record is for a work in its track's list. So is every row of `agents.csv`, `display-titles.csv`, `artstor-ssid.csv`, `construction/additions.csv` and both `occurrences.csv`. A rule can start from them without reading `artists-books.csv` or `reference-works.csv`. | [`check_works.py`](../tools/staged-build/check_works.py) |
| Every book's record has one 245. Each of its 245s and 246s has one `$a`, with text in it, before any `$b`, `$n` or `$p`. Every row of `display-titles.csv` has a `mainTitle`. | [`check_titles.py`](../tools/staged-build/check_titles.py) |
| Every row of both `occurrences.csv`, and every row of `agents.csv` with a position, is for a field that is there. A rule can find the field by `xyz:position`. | `graph/.headings-checked` in the Makefile, and [`check_positions.py`](../sources/creators/check_positions.py) |
| Every `conceptId` in use in either `decisions.csv` is a slug, such as `accordion-fold`. | [`check_concepts.py`](../tools/staged-build/check_concepts.py) |
| The copies say exactly what the XML and the CSVs do. | [`check_copy.py`](../tools/staged-build/check_copy.py) |
| `publishers.csv` has exactly the names in `graph/publications.ttl`. | `mine.py --check` in [`sources/publishers`](../sources/publishers/README.md) |

## Names

Everything is under `https://dkglab.github.io/ns/artists-books/`.

| IRI | What it is | Written by |
|---|---|---|
| `marc/book/KEY`, `…/9`, `…/9/1` | A MARC record, its 9th field, and that field's 1st subfield | `queries/marc.rq` |
| `table/agents/5` | The 5th row of `agents.csv`, not counting the header | `queries/tables.rq` |
| `file/sources/relators.csv` | A file of this repository | both, and the build record |
| `marc#`, `table#` | The terms that describe records and rows ([`vocab.ttl`](../docs/vocab.ttl)) | |
| `rule/<name>` | A rule or a rule set | this directory |
| `marc/tag/245`, `table/agents`, `graph/works`, `file/sources/citations.ttl` | What a rule reads, in its `dct:source`: a MARC field, a table, another rule set's graph, or another file of RDF | this directory |
| `annotation/<sha256>` | A rule's own statement about a triple | the rules |
| `derivation/<sha256>` | The runner's statement of which rule gave a triple | the runner |
| `graph/provenance`, `graph/build` | The named graphs of the provenance and the build record | the Makefile |
| `build/<time>`, `tool/<name>-<version>` | A build, and a tool that it used | `build_record.py` |
