# Rules

The rules of the staged build ([`PLAN.md`](../PLAN.md)). Each `<name>.ttl` holds
one `sh:RuleSet`, `rule:<name>`, and builds `graph/<name>.ttl`.
[`tests/rules/example/rules.ttl`](../tests/rules/example/rules.ttl) is a complete
small example.

- `works.ttl` says which books and reference works there are.
- `titles.ttl` gives a book its title, its variant titles and its label.
- `contributions.ttl` says who is credited on a work, and in what role.
- `agents.ttl` describes the people and bodies credited.
- `related-works.ttl` relates a book to the works that it contains, derives from or
  belongs to.
- `identifiers.ttl` gives a work its OCLC number, WorldCat page and ISBN.
- `languages.ttl` gives a work its languages, and a book its original languages and
  language notes.
- `descriptions.ttl` gives a book its extent, illustrations, dimensions, edition and
  summary, and links to images of it on other sites.
- `construction.ttl` says how a book is made, and what its genre is.
- `subjects.ttl` says what a book is about.
- `images.ttl` gives a book its images from JSTOR, and a thumbnail.
- `publications.ttl` says who published a work, where and when.

The rules run twice. The first run reads copies of the sources. The second reads the
graphs that the first one made, with `sources/citations.ttl` and the SKOS schemes, and has
two rule sets:

- `publishers.ttl` says who the publishers named in `graph/publications.ttl` are.
- `sort-keys.ttl` gives everything with a label a key to order it by.

The other files here are not rule sets:

- `prefixes.ttl` has the prefixes that every rule can use, and names the version
  of the SHACL draft that the rules follow.
- `shape.ttl` is the SHACL shape that every rule must meet.

```
make source-graph      # copy the MARC and the tables to graph/source/
make graph/agents.ttl  # run the rules (every rule set of a run runs together)
make validate          # check the rules against shape.ttl
make test-rules        # run each fixture, in our runner and in PurRDF
make graph-baseline    # build main's graphs, for comparison
make graph-diff        # compare all the constructed graphs with them
```

## Adding a rule set

1. Write `rules/<name>.ttl`. The Makefiles find it by themselves, and Fuseki
   loads its graph. The build fails if its rule set isn't `rule:<name>`, or if it
   has a second one. If it reads what other rule sets give, a later layer is usually
   enough. It needs the second run only if something outside the rules has to come between,
   as `mine.py` does for `publishers.ttl`, or if it reads the citations or the schemes. Then
   add it to `ENRICHMENT` in the Makefile.
2. If it needs a table, add a line to `queries/tables.csv` (or `queries/enrich-tables.csv`,
   for the second run), and its class to `docs/vocab.ttl`.
3. Pick the awkward records and run
   `make fixture NAME=<name> OF="225WX3DB 23XXDBF4 relators"`.
   This writes `tests/rules/<name>/input.ttl`, with the MARC records of those two
   works, the table rows that mention their keys, and the whole of `relators`. Of what
   the works bring, it keeps only the MARC fields and the tables that the rules name in
   their `dct:source`, so write the rules first. If they name another rule set's graph, as
   in `graph:works`, it adds what `graph/works.ttl` says of those works. From a long record, take single fields
   by position, such as `225WX3DB/9`. For rules that read only tables, list the rows: `agents/1 agents/5`.
   Do the same for a table without the works' keys, such as `construction-decisions`.
   For a case that no record has yet, write the fields by hand in `made-up.ttl` beside
   it, as [`related-works`](../tests/rules/related-works/made-up.ttl) does.
   [`sort-keys`](../tests/rules/sort-keys/made-up.ttl) has nothing else, because it reads
   only labels.
4. Run `make test-rules UPDATE=1`, and read `expected.ttl` before committing it.
   It gives each triple with its rule and its source.

`make test-rules` fails for a rule set with no fixture.

## Writing a rule

- **Give each rule one source and one kind of statement.** The provenance is only
  as precise as the rules.
- **Double every backslash.** `\s` is `\\s` in a SPARQL string and `\\\\s` inside
  `sh:construct`. Cover each cleanup pattern in the fixture.
- **Say which field or row the main triple came from**, by annotating it. The
  runner records the rule by itself. Give the annotation an IRI under
  `annotation/`, made from the source and the value, because one field can give
  several values:

  ```sparql
  CONSTRUCT { ?work rdfs:label ?label ~ ?note {| prov:wasDerivedFrom ?field |} }
  ...
  BIND(IRI(CONCAT(STR(ab:), "annotation/", SHA256(CONCAT("label ", STR(?field), " ", ?label)))) AS ?note)
  ```
- **Put a fallback in a later `sh:layer`**, where it can see what the earlier
  rules gave. It can see their annotations too: `rule:role-marc` asks which field
  gave each credit, rather than choosing the fields again. So do the layer 1 rules of
  `related-works.ttl`. In `titles.ttl`, each source of the title is one layer later than
  the source that it gives way to. In `languages.ttl`, only the 008 is in layer 0, so that
  Zotero's language, in layer 4, gives way to it and not to a 041.
- **All the rule sets run together**, so a rule also sees what the other files' rules
  gave in earlier layers. `rule:role-marc` reads every annotated `bf:contribution`,
  so `rule:related-work-creator`, whose credits are on another work, is in the same
  layer, where neither sees the other. A fixture runs one rule set by itself, so only
  `make graph-diff` can catch this kind of mistake.
- **To use what another rule set gives, run in a later layer** and name its graph in the
  `dct:source`. `rule:book` is in layer 3 because the last titles are in layer 2.
- **A row of `artists-books.csv` or `reference-works.csv` is a work only if it has a title.**
  A rule that starts from one asks `works.ttl`, from layer 4 on:
  `FILTER EXISTS { ?work a ab:ArtistsBook }`. If it covers both kinds, `?work ab:itemKey ?key`
  finds the work, because only a work has a key.
- **Decide once, and let the annotation say what was decided.** The first rules of
  `publications.ttl` choose between a work's MARC record and Zotero, and group the places
  and publishers. They annotate each `bf:provisionActivity` with the record and the
  subfields, or with the row. The later rules start from those, and repeat neither test.
- **Keep to regular expressions that every engine has.** `\b`, `(?=…)` and `(?!…)` work in
  Jena, but are not in the SPARQL standard. Write `(^|[^\p{L}\p{N}])` for the start of a
  word, and put it back with `$1`. Give `"i"` as an argument, not as `(?i)`.
- **Check an IRI made from a source's text**, with `FILTER(ISIRI(IRI(?id)))`. If the
  text can't be an IRI, the main triple is dropped, but its annotation is not.
- **Every record is for a work in its track's list.** So is every row of `agents.csv`,
  `display-titles.csv`, `artstor-ssid.csv` and both `occurrences.csv`. The build checks that first
  ([`check_works.py`](../tools/staged-build/check_works.py)), so a rule can start from
  them without reading `artists-books.csv` or `reference-works.csv`.
- **Every book's record has one 245**, and each of its 245s and 246s has one `$a`, with
  text in it, before any `$b`, `$n` or `$p`. Every row of `display-titles.csv` has a
  `mainTitle`. The build checks that first too
  ([`check_titles.py`](../tools/staged-build/check_titles.py)).
- **Every row of both `occurrences.csv` is for a field that is there**, and so is every row
  of `agents.csv` with a position. The build checks first that these tables match the
  records (`graph/.headings-checked` and `graph/.agents-checked` in the Makefile), so a rule
  can find the field by `xyz:position`.
- **Every `conceptId` in use is a slug**, such as `accordion-fold`, in both
  `decisions.csv`. The build checks that first too
  ([`check_concepts.py`](../tools/staged-build/check_concepts.py)).
- **Match the triple itself before asking for its annotation.** Jena can look up an
  annotation of `<<( ?work ?p ?o )>>` only if it knows all three. If not, it goes through
  every annotation, and may do that for each row. `rule:worldcat-page` took 19 s without
  its first line, and 0.1 s with it.
- **Don't join on a variable that may be unbound.** It matches everything.
- **`BIND` sees only its own group**, not the variables bound outside a `UNION`
  branch.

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

## Asking where a triple came from

`graph/provenance.trig` holds the annotations and derivations, and `graph/build.trig`
the commit (if built from a git checkout), the tool versions and the digest of every
input and output of the last run. Those of the second run are in
`graph/enrich-provenance.trig` and `graph/enrich-build.trig`, in the same two named graphs.
Fuseki loads them all, so a query sees them only with `GRAPH`:

```sparql
PREFIX ab: <https://dkglab.github.io/ns/artists-books/>
PREFIX rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#>
PREFIX sh: <http://www.w3.org/ns/shacl#>
PREFIX prov: <http://www.w3.org/ns/prov#>

SELECT ?p ?o ?rule ?source {
  GRAPH <https://dkglab.github.io/ns/artists-books/graph/provenance> {
    ?note rdf:reifies <<( <https://dkglab.github.io/ns/artists-books/work/225WX3DB> ?p ?o )>> .
    OPTIONAL { ?note sh:sourceRule ?rule }
    OPTIONAL { ?note prov:wasDerivedFrom ?source }
  }
}
```

[`queries/why-credited.rq`](../queries/why-credited.rq) goes on to the source. For
each person credited on a work, it gives the rule, what the MARC field says, the file
it is in, the row of `agents.csv` that says who it names, and how
`sources/creators/build.py` chose that agent:

```
make why-credited KEY=225WX3DB
```

The records and rows themselves are not in Fuseki: they are 3.2 million triples,
against fewer than 400,000 in all the graphs that it loads. Query them with `arq`
in `graph/source/`.
