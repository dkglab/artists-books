# Artists' Books

A linked data publication pipeline that transforms a curated
[Zotero](https://www.zotero.org/) library into a knowledge graph and
static website. It documents about 7,800 artists' books, among them the
collection of the Joseph C. Sloane Art Library (UNC Chapel Hill), along
with citation data tracking how those books appear in reference
literature.

## Pipeline

The pipeline has **two parallel tracks** that meet in the graphs: the
**artists' books**, and the **reference works** about them. The same
rules describe both. On the website, a book lists the reference works
that cite it, and a reference work lists the books that it cites. All
155 reference works have a page, though only 55 of them cite a book in
the collection.

[`docs/PIPELINE.md`](docs/PIPELINE.md) has diagrams of each stage, and
[`docs/README.md`](docs/README.md) is an index of the documentation.

1. **Zotero → lists and citations.** `dedup.py` collapses three Zotero
   libraries into one list of artists' books and one of reference works.
   `freeze_citations.py` matches the "Cited:" notes in Zotero to the
   reference works, and freezes the 5,012 citations that it finds into
   `sources/citations.ttl`. → [`sources/README.md`](sources/README.md) (the lists and the
   citations), [`sources/zotero/README.md`](sources/zotero/README.md) (the
   database and its notes).
2. **Library catalogues → MARC.** `marc_harvest.py` looks for each work in
   a chain of thirteen catalogues, over Z39.50, SRU and the web. Each
   record is committed as a file of its own, stamped with the key of its
   work in `999 $a`. → [`sources/marc/README.md`](sources/marc/README.md) (the
   harvest), [`docs/MARC-RECORDS.md`](docs/MARC-RECORDS.md) (an analysis of
   the fields).
3. **MARC and CSV → RDF.** Two
   [SPARQL-Anything](https://sparql-anything.cc/) queries (`queries/`) copy
   the records and the tables to RDF as they are. Small
   [SHACL rules](https://www.w3.org/TR/shacl12-inference-rules/) (`rules/`), one
   file for each concern, turn the copies into
   [BIBFRAME](https://www.loc.gov/bibframe/) with a custom `ab:` namespace, in
   `graph/*.ttl`. The build also records which rule gave each statement, and
   which MARC field or table row it came from. → [`rules/README.md`](rules/README.md)
   (writing a rule), [`docs/PROVENANCE.md`](docs/PROVENANCE.md) (asking where a
   statement came from).
4. **RDF → website.** [Apache
   Fuseki](https://jena.apache.org/documentation/fuseki2/) loads the graphs,
   the citations and the vocabularies, and
   [Snowman](https://github.com/glaciers-in-archives/snowman) runs the
   queries in `web/queries/` against it and renders the templates in
   `web/templates/` into `web/site/`. → [`CLAUDE.md`](CLAUDE.md) (views,
   templates, Snowman gotchas).

Between the sources and the rules, some questions are settled once for the
whole corpus, by a script and by hand:

| Question | Where |
|---|---|
| Who does a creator's name refer to? | [`sources/creators/`](sources/creators/README.md) |
| Who does a publisher's name refer to? | [`sources/publishers/`](sources/publishers/README.md) |
| How is a book made: techniques, materials, formats, genres? | [`sources/construction/`](sources/construction/README.md) |
| What is a book about: topics and places? | [`sources/subjects/`](sources/subjects/README.md) |
| Are two Zotero records one work? Which work does a note cite? | [`sources/README.md`](sources/README.md) |

Each has a `decisions.csv` or `*-decisions.csv` of a person's calls, which
`make` reads and never overwrites. Most also generate a review file of the
uncertain cases.

## Building

```sh
make all       # build graph/*.ttl, then web/site/index.html
make serve     # build if needed, then serve at http://127.0.0.1:8080

make test-rules                # try the rules on a few records each
make why-credited KEY=225WX3DB # why is this person on this book?
```

GitHub Actions runs the tests and the whole build on every pull request
(`.github/workflows/ci.yml`).

All tools are fetched (and, for YAZ, built from source) on first use —
no third-party binaries need a system-wide install. The only system
prerequisites are a JDK (a JRE can't compile the rules runner), Python 3.9
or later (3.13 for `make test-rules`), `sqlite3`, `make`, and a C
toolchain (to compile the vendored
[YAZ](https://www.indexdata.com/resources/software/yaz/)); GitHub
Codespaces gets these via `.devcontainer/devcontainer.json`. See
[`CLAUDE.md`](CLAUDE.md) for the full target list and build details.

Regenerating the inputs under `sources/` additionally needs **GNU Make
≥ 4.3**, for grouped targets. macOS ships GNU Make 3.81, so there use
`gmake` (`brew install make`) — `make -C sources …` stops with an
explanatory error rather than misbuilding. The `make all` / `make
serve` build above has no such requirement.

Each tool's version is pinned in its `tools/<tool>/Makefile`, and Renovate opens a PR when a new release comes out (`renovate.json`). The versions aren't repeated here, so they can't go stale.

| Tool | Purpose |
|---|---|
| [Apache Jena](https://jena.apache.org/) | RDF validation and queries (`riot`, `arq`, `shacl`), and the library that `tools/shacl-rules`, our runner for the rules, is written on |
| [Apache Fuseki](https://jena.apache.org/documentation/fuseki2/) | In-process SPARQL endpoint server |
| [SPARQL-Anything](https://sparql-anything.cc/) | Copies the MARCXML and CSV sources to RDF |
| [Snowman](https://github.com/glaciers-in-archives/snowman) | SPARQL-driven static site generator |
| [PurRDF](https://github.com/Blackcat-Informatics/purrdf) | A second engine, to check the rules' tests against |
| [YAZ](https://www.indexdata.com/resources/software/yaz/) | `yaz-client`/`yaz-marcdump` — Z39.50/SRU MARC harvest; built from source |

## Vocabulary & data model

The graphs use BIBFRAME, with a custom `ab:` namespace for what it lacks:
`ab:ArtistsBook` and `ab:ReferenceWork`, `ab:Citation` with
`ab:cites`/`ab:citedBy`, `ab:constructedUsing`, `ab:hasSubject`, and the
terms for images. `ab:constructedUsing` and `ab:hasSubject` point at
concepts in two SKOS schemes, `sources/construction-methods.ttl` and
`sources/subject-terms.ttl`, made from the headings in the books' MARC
and curated by hand.

`docs/vocab.ttl` defines the vocabulary, and `docs/description.ttl` is a
hand-written worked example (Ed Ruscha's *Twentysix Gasoline Stations*).
`make validate` runs Jena's validator over both.
[`CLAUDE.md`](CLAUDE.md) has a table of what is in the graphs, with its IRIs.

The Zotero library encodes the citation data three ways — tags,
"Cited:" notes (~7,649), and `dc:relation` links (~2,366); the
**notes** are the form the pipeline extracts. See
[`sources/zotero/README.md` → Citation
data](sources/zotero/README.md#citation-data) for the full model.

## Relevant resources

- [Opening Artists' Books vocabulary](https://oab.lib.utah.edu)
- [Book Arts Research Database](https://researchbookart.uicb.uiowa.edu)
- [Artists' books with authors in Wikidata](https://query.wikidata.org/#SELECT%20DISTINCT%20%3Fauthor%20%3FauthorLabel%20%3Fitem%20%3FitemLabel%20WHERE%20%7B%0A%20%20%3Fitem%20wdt%3AP31%20wd%3AQ1062404%20%3B%20wdt%3AP50%20%3Fauthor%20.%0A%20%20SERVICE%20wikibase%3Alabel%20%7B%20bd%3AserviceParam%20wikibase%3Alanguage%20%22%5BAUTO_LANGUAGE%5D%2Cmul%2Cen%22.%20%7D%0A%7D%0AORDER%20BY%20%3FauthorLabel)
- [Joseph C. Sloane Art Library Collection of Artists' Books and Zines](https://www-jstor-org.libproxy.lib.unc.edu/site/unc-chapel-hill/artists-books/?so=item_title_str_asc)
- [Artists' Books in the Center for Book Arts collection](https://collections.centerforbookarts.org/browse/objects/facet/term_facet/id/18074)
