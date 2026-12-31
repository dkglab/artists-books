# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

See `README.md` for the project overview and `docs/PIPELINE.md` for diagrams. This file captures the operational details and non-obvious architecture that aren't there. Read `rules/README.md` before changing a rule, and `docs/PROVENANCE.md` to find out why the graphs say something.

## Common commands

```
make all          # full pipeline: a graph/<name>.ttl for each rule set in rules/, then web/site/index.html
make serve        # build if needed, then snowman server on port 8080
make validate     # run Jena riot --validate on docs/vocab.ttl + docs/description.ttl, and check rules/ against rules/shape.ttl
make test-rules   # run each rule set's fixture (tests/rules/) in our runner and in PurRDF
make why-credited KEY=225WX3DB  # which rule and MARC field credited each person on a work
make graph-baseline  # build main's graphs into graph/baseline/ (~3 min) ...
make graph-diff      # ... and compare all the graphs with them, constructed and frozen, as one dataset
make clean        # remove generated files (graph/, web/site/, web/.snowman/)
make superclean   # also remove downloaded tool binaries under tools/
```

The Makefile auto-fetches all tools (Jena, Fuseki, SPARQL-Anything, Snowman) into `tools/<tool>/` on first use — no system installs beyond a JDK, Python 3.9 or later and `sqlite3`.

Those four tools are pinned by a `*_VERSION :=` line, and `renovate.json` watches the pins (#175). SPARQL-Anything and Snowman are pinned in their own `tools/<tool>/Makefile` and looked up on GitHub releases. Jena and Fuseki share a single pin, `JENA_VERSION` in `tools/jena/version.mk`, which both of their Makefiles include and which is looked up on the `apache/jena` GitHub tags (`jena-<version>`; the pattern skips module and RC tags). Maven Central was dropped as its source because it rate-limits the hosted Renovate's shared IPs with 429s, which left the Jena lookup failing on every run (#177). They are separate Apache downloads, kept in separate directories, but they come from one release, so one pin keeps them from drifting apart. Renovate runs weekly and never automerges, because a bump can change the build output without any error (#174). If you rename a pin variable, update its `matchStrings` too. Otherwise Renovate silently stops seeing it. yaz-client has no feed Renovate can read, so nothing watches it. Renovate also watches the actions in `.github/workflows/`, which are pinned by commit with the version in a comment.

**CI** (`.github/workflows/ci.yml`) runs on every pull request and every push to main, in two required jobs: `Tests` (`make validate`, `make test-rules` and the runner's W3C suite) and `Build` (`make all`, with every check below). On a pull request, `Graph diff` then compares the graphs, the frozen ones in `sources/` too, with main's and posts the result as a comment, which each push updates. Differences don't fail the run, so read the comment. Main's graphs are made with main's tools, so it also shows what a tool bump changes, which `make graph-diff` can't. If a build needs a new tool in `tools/`, add it to the paths and the key of the workflow's cache.

`sources/Makefile` is the one exception: it uses grouped targets and so needs **GNU Make ≥ 4.3**. macOS's `/usr/bin/make` is GNU Make 3.81, where grouped targets silently degrade and generators run twice, so on macOS regenerate sources with `gmake -C sources <target>` (`brew install make`). The guard at the top of that file errors out rather than letting it misbuild (#124). The top-level build is unaffected.

### How the graphs are built

Everything the graphs say about a work, except its citations, is made by small SHACL 1.2 rules in `rules/`, one file for each concern. **Read `rules/README.md` before you write or change one.** It lists the fourteen rule sets, and says what a rule can read, how to test a change and what goes wrong. `docs/PROVENANCE.md` says how to ask which rule and which field gave a statement. `PLAN.md` is the finished plan that moved the build from a few large construct queries to these rules: read it for why, not for how things are.

1. **Copy the sources.** `queries/marc.rq` and `queries/tables.rq` copy the MARC, and the CSVs that `queries/tables.csv` lists, to `graph/source/` as they are.
2. **Check them** (below).
3. **Run the rules.** `tools/shacl-rules` runs twelve rule sets over the copies, all together, to build a `graph/<name>.ttl` for each `rules/<name>.ttl`. `graph/provenance.trig` says which rule and which field gave each triple.
4. **Run the other two.** `publishers` and `sort-keys` (`ENRICHMENT` in the Makefile) read the graphs that the first run made, with the frozen ones. Their provenance is in `graph/enrich-provenance.trig`.

The Makefile and `tools/fuseki/Makefile` find the rule sets by wildcard, so adding a rules file is enough to build and load its graph. `queries/why-credited.rq` is not part of the build.

Three things to know before you change a rule:

- **Annotations are read by other rules, not only by people.** A rule says which field or row its main triple came from, and rules in later layers use that to find the field (`rule:role-marc` finds the one whose `$e` to read). Removing an annotation can lose data. `docs/PROVENANCE.md` lists which statements have one.
- **All the rule sets of a run share one graph**, so a rule sees what every set gave in earlier layers. A fixture runs one set alone and can't show a mistake of this kind. `make graph-diff` can.
- **A row of `artists-books.csv` with no title from any source is not a book.** Seven aren't. `rule:book` (layer 3) decides that from what `rules/titles.ttl` gave. Any other rule that starts from a row asks in layer 4 or later whether the work has its type, and doesn't test for a title itself.

#### Checks that stop the build

A wrong or stale input usually gives missing or wrong triples with no error, so the build looks for it first. The scripts are in `tools/staged-build/` unless the table says otherwise. A name that starts with a dot is the check's stamp in `graph/`.

| Check | It fails if | What to do |
|---|---|---|
| `check_copy.py` | a copy differs from its XML or CSV in any triple | look at the query |
| `.rules-valid` | a rule doesn't meet `rules/shape.ttl`, or a file's rule set isn't `rule:<name>` | correct the rule |
| `.works-checked` | a work in both lists has a record in both directories (#113), or a record, or a row of `agents.csv`, `display-titles.csv`, `construction/additions.csv`, either `occurrences.csv` or `artstor-ssid.csv`, is for a work in neither list, as when the dedup merges a work away but its record file stays | see `artists-books-split-decisions.csv` in `sources/README.md` |
| `.held-checked` (`check_held.py`) | a book that Sloane holds doesn't have the UNC record of its copy, as when a dedup decision splits it from its twin or merges two (#212) | "Moving a held record" in `sources/marc/README.md` |
| `.titles-checked` | a book's record doesn't have exactly one 245, one of its 245s or 246s doesn't have exactly one usable `$a` before any `$b`/`$n`/`$p`, or a row of `display-titles.csv` has no `mainTitle` | correct the record or the row |
| `.delimiters-checked` | a subfield of a record has a literal delimiter in its text (`: ǂb Tiny Splendor`, #276) | `make -C sources marc-prune`, which splits it |
| `.concepts-checked` | an `include=y` row of either `decisions.csv` has a `conceptId` that isn't a slug (`accordion-fold`), or a row of `construction/additions.csv` has a cluster with no decision | correct the id, or add the decision |
| `.agents-checked` (`sources/creators/check_positions.py`) | `agents.csv` doesn't match the creator fields in the records | `make -C sources -B creators/occurrences.csv creators/agents.csv` |
| `.headings-checked` | either `occurrences.csv` isn't exactly what its `mine-occurrences.rq` gives for the records now | `make -C sources headings-rebuild` |
| `check_provenance.py` | a triple has no rule, or an annotation names a field or row that doesn't exist | correct the rule |
| `.publishers-checked` (`sources/publishers/mine.py --check`) | `publishers.csv` doesn't have exactly the credits in `graph/publications.ttl`, or names a creator agent as `agents.csv` no longer does | `make -C sources publishers-rebuild` |
| `.oclc-checked` | `tools/fuzzy-match/marc_oclc.py`, which the review sheets use, gives a different OCLC number from `rules/identifiers.ttl` for any record | change the two together |

**After a re-harvest, rebuild the tables of creators and headings.** Both find a field by its position in the record, and a stale position can match another field with the same tag and credit the wrong agent.

The top-level Makefile runs the two `mine-occurrences.rq` in `arq`, over `graph/source/headings.nt`: the heading fields, picked out of the MARC copy by `extract_fields.py`. A tag that a query starts to read must be added to that recipe too.

PurRDF (`tools/purrdf`, a pinned PyPI wheel that needs Python 3.13 or later) is used only by `make test-rules`. Nothing watches its pin.

### Iterating on queries and templates

`web/site/index.html`'s Make recipe depends on every yaml, every `web/queries/*.rq`, every `web/templates/*.html` and `*.json`, every `web/templates/layouts/*.html`, every `web/templates/includes/*.html`, and every file in `web/static/` (copied verbatim into `web/site/` by Snowman — the site stylesheet `style.css` lives there). Editing any of these triggers a rebuild on the next `make`. The recipe starts Fuseki, `cd`s into `web/` and runs `snowman build` there (Snowman locates its config/queries/templates in the current directory), then stops Fuseki — driven by `START_FUSEKI=true` (set `START_FUSEKI=false` if Fuseki is already running externally).

The `snowman server` process is *not* a watcher — it only serves what's in `web/site/`. On the Sprite it runs as the `http` service (from `web/`, port 8080), which serves the Sprite's URL: after editing, run `make all`, then `sprite-env services restart http` to pick up the rebuilt files. Elsewhere, kill the running server and re-run `make serve` (which rebuilds).

The build log is captured at `web/.snowman/build_log.txt`.

### What the graphs are made from

**The lists of works.** The books are the rows of `sources/artists-books.csv` that have a title, and the reference works those of `sources/reference-works.csv`: the canonical lists, libraries 1 ∪ 2 ∪ 3 deduplicated (#82). Their other columns are Zotero's values, which fill in what a record lacks. `ab:heldBySloane true` marks the ~1,300 books that Sloane holds.

**The MARC records.** `sources/marc/artists-books-marc/` and `reference-works-marc/` have one committed `<key>.xml` for each record (#81), with the work's canonical key in `999 $a` (#84). About 2,200 books have none, and take everything from Zotero. The held books' records are frozen in `sources/marc/artists-books-held-marc.xml`, and the others come from a slow, resumable harvest of a chain of catalogues (`marc_harvest.py`). `sources/marc/README.md` covers all of it. What matters most elsewhere:

- **Some records are synthesized from JSON**, not fetched: UW-Madison's (`999 $d uwmad`) and the Visual Studies Workshop's, from eHive (`999 $d ehive`, which needs credentials in the environment or `~/.config/ehive.env`). The harvest tries them after every real catalogue.
- **A discovery layer's result list is a shortlist, never a record.** Both of those return hits with fields missing, and UW's search for an OCLC number returns a plausible hit for one that doesn't exist. So each candidate is fetched again in full, and its own identifiers are checked.
- **A record may have no `001`.** eHive's have none. A required pattern for the `001` drops everything else that a query or rule takes from such a record.
- **An `001` is usually not an OCLC number.** Most catalogues put their own id there, and a short one read as an OCLC number links to an unrelated WorldCat record (#222). `rules/identifiers.ttl` says when it is one. A work in both lists (#113) takes its number from the book's record only.
- **Wrong records are listed by hand** in `sources/marc/artists-books-rejected.csv` (`canonicalKey,server,controlNumber,reason`). `select_record` and `combine()` skip those, and also an ISBN hit whose record doesn't have that ISBN (#261), and NYARC's photographs of artworks (`is_artwork_reproduction()`, #145). Apply a new row with `make -C sources marc-prune`, which also mines the headings and creators again. Never use a `--combine` rebuild for it, because stale local state loses records.
- `artists-books-oclc-review.csv` groups the books that share an OCLC number, and also those whose MARC is one catalogue's own record (same server and `001`), as `rec.<server>.<001>`.

**The creator authority** (#170, `sources/creators/`). Who a 1xx or 7xx field names is decided once for the whole corpus, not field by field. `build.py` clusters the fields of both tracks, with a frozen id.loc.gov lookup and a hand-kept `decisions.csv`, and writes `agents.csv`: an agent IRI, key and single label for each field, and how it was chosen (`matchedBy`, `decisions`). So a creator of a book and of a reference work is one node. Nothing downstream reads a creator's `$0`/`$1`. A field with a `$5` is about one library's copy (#145), has no row, and gives no credit. Books with no creator field are credited from Zotero, by the `tag = zotero` rows. `sources/relators.csv` (#183) maps `$e` terms to LC relators, and `build.py` also strips its terms from personal headings before it clusters, so a new term there can change `agents.csv`.

**The headings** (`sources/construction/` #86, `sources/subjects/` #105). Each has an `occurrences.csv`, mined from the MARC copy, and a hand-made `decisions.csv` that says which concept a heading stands for. The rules join the two to give `ab:constructedUsing`, `bf:genreForm` and `ab:hasSubject`, whose concepts are in the SKOS schemes that `build-scheme.rq` makes from the same files. `construction/additions.csv` (#234) is kept by hand, and has the terms of books with no MARC record.

**The images** (#9). `sources/artstor-ssid.csv` and `sources/ssid-media.csv` lead from a book to its JSTOR record (SSID) and then to the IIIF path.

**The publisher authority** (#197, `sources/publishers/`). `mine.py` takes the publisher credits out of `graph/publications.ttl`, so that its names are exactly the ones the rules give, and `build.py` resolves each to a creator agent, a Wikidata item, or an `ab:publisher/<slug>` of its own. Self-publishing credits ("The Author") take the work's primary creators, or no agent. The result, `publishers.csv`, is made from a graph of the first run. That is why its rule set is in the second run, and its table in `queries/enrich-tables.csv` and not `queries/tables.csv`, where it would be a cycle.

**Hand-made corrections.** `sources/titles/display-titles.csv` (#263) and `740-variant-titles.csv`, `sources/dates/decisions.csv` (#22) and `sources/zotero/corrections.csv` (#264). The rules read the first three, and the dedup the last.

**The frozen graphs.** No rule makes these, and Fuseki loads them as they are. `sources/citations.ttl` (#82) has 5,016 `ab:Citation`s, which link 3,879 books to 55 reference works, with the pages (`ab:onPageNumber`, `ab:imagesOnPageNumber`) or, in the one catalogue that has none, the entry (`ab:atCatalogueEntry`, `ab:imagesAtCatalogueEntry`, #257). `tools/fuzzy-match/freeze_citations.py` made it once. To make it again after a source changes, run `make -C sources -B citations.ttl`. The others are the SKOS schemes `sources/construction-methods.ttl`, `sources/subject-terms.ttl` and the hand-written `sources/image-view-types.ttl`.

## Architecture notes beyond the README

### Two SPARQL stages, two query directories

**`queries/`** reads the raw CSVs and MARC records with SPARQL-Anything. Only `marc.rq` and `tables.rq` are in the build. Read `docs/QUERY-PERFORMANCE.md` before changing how a query walks the MARC: a variable predicate (`?s ?var ?o`) instead of `fx:anySlot` can turn 6 seconds into 5 minutes. Other traps:

- A variable `fxe:location` is resolved only when an *enclosing* SERVICE binds it. Bound from a `VALUES` or `BIND`, the read silently returns nothing. So the list of directories or tables is itself read as a CSV, with the other reads nested inside it.
- SPARQL-Anything 1.3.0 reads text exactly, with any spaces at either end, so each cleanup in the rules and the `mine-*.rq` strips `^\s+` itself. Earlier versions trimmed, and lost spaces around entities too (`Peter &amp; Donna` → `Peter&Donna`).
- Write options as `fxe:properties fxe:location …`, with `PREFIX fxe: <http://sparql.xyz/facade-x/engine/>`. 1.3.0 deprecates the `fx:` spelling. `fx:anySlot` and `fx:entity` stay `fx:`.
- Pass `-Dlog4j2.statusLoggerLevel=OFF`, or Log4j can print onto stdout and corrupt the output.

The copies and the rules do **not** touch Fuseki. The Makefile lists the record directories and their files as prerequisites, so editing or deleting one record rebuilds the copy and the graphs.

**`web/queries/`** runs against Fuseki, with one query per Snowman view, or one for an index and its detail pages. Fuseki merges **eighteen** files into one default graph, so a query can join any of them: the fourteen graphs of the rules, `sources/citations.ttl` and the three SKOS schemes. The provenance and the build record are in named graphs, which these queries don't see.

- **Order an index by `?x ab:sortKey ?sortKey`** (#182), as plain text. `rules/sort-keys.ttl` gives a key to everything with a label (lower case, no leading punctuation, accents folded, no ayn or hamza marks). It is the only copy of that folding, because SPARQL has no functions. `arq:collation` is no substitute, because it ignores spaces.
- Every reference work gets a page (#259), though only 55 of the 155 cite a book in the collection. So the citation join is `OPTIONAL` in `references.rq`, as it is in `artists-books.rq` for the "Cited by" list.

### What is in the graphs, and its IRIs

BIBFRAME, with an `ab:` namespace of our own (`https://dkglab.github.io/ns/artists-books/`), defined in `docs/vocab.ttl`. Each rule's `dct:description` says how its values are chosen and cleaned, and which issue decided it. In this table, `…` is the work's IRI.

| What | IRI | Rule set |
|---|---|---|
| A work: `ab:ArtistsBook`, `ab:ReferenceWork` or both | `work/<canonicalKey>` | `works` |
| Its title, a `bf:Title`. The composed string is also the book's `rdfs:label`, which the site shows | `…/title` | `titles` |
| Variant titles: the 246s, a 245 that lost to `display-titles.csv`, a few 740s | `…/variant-title/<sha256(label\|type)>` | `titles`, `related-works` |
| Credits, with `bf:agent` and `bf:role` | `…/contribution/<agentKey>` | `contributions` |
| Agents, with one label and an `ab:agentKey` | the VIAF or else ISNI IRI, or `creator/<LC id or slug>` if there is neither | `agents` |
| Publications, one for each place and its publishers (#196) | `…/publication`, `…/publication/2` | `publications` |
| Distributors, each a `bf:Distribution` (#199) | `…/distribution`, `…/distribution/2` | `publications` |
| Publishers and distributors, as the `bf:agent` of either (#197) | a creator agent, a Wikidata item or `publisher/<slug>` | `publishers` |
| OCLC number, ISBN | `…/oclc`, `…/identifier` | `identifiers` |
| Languages, original languages, language notes (#26, #144) | LC's IRI, `…/original-language`, `…/language-note`, `…/language-note/2` | `languages` |
| Extents, summaries, accompanying material (#297) | `…/extent`, `…/extent/2`, `…/summary`, `…/accompanying-material` | `descriptions` |
| Related works (#32) and how they are related | `…/related-work/<sha256>`, and `/relation/<slug>` under that | `related-works` |
| Images, a thumbnail (#9) | `…/image/<ssid>`, `…/thumbnail` | `images` |
| Concepts | `construction/<conceptId>`, `subject/<conceptId>`, `image-view/<name>` | the SKOS schemes |
| Citations | `work/<refKey>/citation/<bookKey>` | frozen |

- **Books and reference works share `work/`** (#113), because one work can be both (Keith Smith's *Two hundred books*). Tell them apart by type, never by IRI. `dedup.py` gives such a work one key, the book's, in both lists, as `sources/cross-track-decisions.csv` says. Its one MARC record is among the books', and its label, languages and ISBN are the book's. The site's paths (`/item/<key>/`, `/reference/<key>/`) are set in `web/views.yaml`.
- **The canonical key** is mostly the library 3 Zotero `itemKey` (#82).
- **A title set by hand wins** (`display-titles.csv`, #263), then the 245, then Zotero's. It is for a book whose record is right but titled otherwise than by the artist, or whose Zotero title is bad. A 245 that differs from it only in punctuation or spaces is dropped, and any other becomes a variant title (#217).
- **A square bracket left open in a title may be the artist's** (Peter Downsbrough's `Frame[ D`, #217), so the rules close one only if the 245's `$c` does.
- **An initialism that ends a title keeps its last period** (#289): "S.M.S.", "Bible. N.T.". Other titles lose the one that ends the field. It takes two capitals to be an initialism, so "Journeys of J." loses it. `titles.ttl` and `related-works.ttl` each have the test.
- **`bflc:nonSortNum` is the 245's nonfiling count as catalogued** (#215), a string such as `"4"` for "The ", and absent if it is 0. A few are wrong ("I can't" has a 2). `ab:sortKey` doesn't use it, because Zotero's titles have none, so an index would file some articles and skip others.
- **There is no `bf:Person`.** An agent from a 110/710 is a `bf:Organization` and from a 111/711 a `bf:Meeting`, but catalogues sometimes enter a press in a 100/700. An agent has an `owl:sameAs` to its Wikidata item where there is one (#187).
- **`bf:provisionActivity` leads to distributions too** (#199), so a rule or query that wants the publications must also ask for `a bf:Publication`. A distributor is a 264 with ind2 2, or a `$b` or Zotero publisher that says so ("Distributed by X", "X [distributor]"), and the name is kept without those words. It has a date only from its own `$c`, and never a `bf:date`. If a record's distributor is what Zotero has as the publisher, the work has no publisher.
- **The publication is the record's or Zotero's.** If the record's year is more than one off Zotero's, it is probably for another edition, and all of the publication is Zotero's (#193). Otherwise Zotero fills in what is missing, but only if the work has one publication. The `bflc:simpleAgent` text stays as catalogued beside the `bf:agent`.
- **`bflc:simplePlace` has no street address** (#275). If the place had one in parentheses, `Paris (53, rue de Seine, 75006)`, the whole text is the `schema:location` of the publication or distribution, which few have. An address with no parentheses is still in the `bflc:simplePlace`.
- **`bflc:simpleDate` is the date as recorded**, and the site shows it. `bf:date` is one `xsd:gYear` made from it (#22), **only** for sorting and filtering. The homepage cards carry it as `data-year`.
- **A related work belongs to one book**, and isn't reconciled with the others. Its creator is credited on the book itself only if the field's ind2 is 2, which means that the book *contains* the work, and not if the book is based on it. The links from a related work to its own copies in the collection are worked out in `web/queries/artists-books.rq`: a book by the same agent with the same normalized title. That query starts from the related works in a sub-SELECT of their own (0.2 s), because Jena's own join order takes about 10 s.
- **`/extent/3` counts the record's 300s**, so there can be a gap where one was a misplaced note. A book with several extents has the `bf:dimensions` of each on it, besides its own.
- **A `bf:note` is about languages or accompanying material.** Only the second has the type `mnotetype/accmat`, so a query for language notes must leave that out.
- **An image's dimensions are the master's**, not those of the file at `schema:contentUrl`, because JSTOR rounds the sizes that it derives.
- **`ab:imagesAt`** (#17) links only to the sites on the list in `rule:images-elsewhere`. A new one also needs a site name in `web/queries/artists-books.rq`.
- **Construction categories have an `ab:categoryRank`**, their order in the BARD glossary, which the construction index and facet sort by (#120).
- **A role is a `bf:role`** on the credit, an LC relator where `relators.csv` has the term. There are no `ab:` properties for roles. `docs/description.ttl` is a hand-written example (Ed Ruscha's *Twentysix Gasoline Stations*) of the full intended shape.

### `web/views.yaml` and per-row output expansion

Each entry in `web/views.yaml` ties a SELECT query to a template + output path. When the output path templates a SPARQL variable (e.g. `item/{{itemKey}}/index.html`), Snowman writes one file per query result row, substituting that row's value. The template receives that row's bindings as its data context (accessible as `.itemKey`, `.title`, etc., matching the SELECT variable names exactly).

This means per-item SELECT queries should return **one row per output file**. For multi-valued fields (e.g. multiple creators per book), aggregate with `GROUP_CONCAT(DISTINCT ?x; separator="; ")` and `GROUP BY` so the rows collapse — otherwise you get duplicate output files.

The index view uses the same row set but iterates with `{{ range . }}` in the template.

A view may also emit **JSON** for the site's JS: `construction-facet.json` (#138) and `subject-facet.json` (#143) are the homepage facets' indexes (concept → item keys, grouped by category), filtered client-side by `web/static/facets.js` against the grid's `data-key`s. `facets.js` is the page controller (selection state, URL parameters, AND across facets, and each facet's counts narrowed by the *other* facets' selections); the elements share a base class in `facet.js`, with `hierarchical-facet.js` (Construction: categories as collapsible groups) and `flat-facet.js` (Subject and Place: one list by count, showing only terms used by ≥ `data-min` works until something is typed). Subject and Place read the same `subject-facet.json`, each taking one category via `data-category`; the **Language** facet (#144) is another flat one, over `language-facet.json` (LC languages only, keyed by code, `und` left out), and the **Creator** facet (#145) one more, over `creator-facet.json` (every agent credited on a book, keyed by the creator page's `agentKey`, less publishers' credits: those whose roles are all publisher/issuing body/distributor, and role-less `bf:Organization` credits whose name matches the book's own `bflc:simpleAgent`; those wait for a publisher facet, #150). A flat facet's search matches every typed word in any order, so "johanna drucker" finds "Drucker, Johanna". The **Reference works** facet (#161) is a short fixed one over `citation-facet.json`: a book is *discussed* (a citation gives `ab:onPageNumber`), *pictured* (`ab:imagesOnPageNumber` or `ab:imagesAtCatalogueEntry`) or *cited with no page given*, the three rows together being every cited book; it reuses `DecadeFacet`'s layout (no text box, rows in index order). A new facet is a JSON view plus one element in `index.html`. The **Images** facet (#160) is the exception: a boolean `boolean-facet.js` element with no index — its works are the grid cards matching its `data-cards` selector (`:has(img)`) — and it is on by default (`data-default="on"`), so the homepage shows only illustrated works until `?images=off`. It is applied before the indexes load, so the full grid doesn't linger. Such a view sets `unsafe: true` in `views.yaml`, which switches it to `text/template` — under the default `html/template` every quote comes out as `&#34;`. The template then escapes by hand: labels go through `printf "%q"` (valid JSON for printable text; **not** `js`, which emits `\'`), keys need none. The build runs `python3 -m json.tool` on each listed facet index (the loop in the `web/site/index.html` recipe — add new ones there) and fails if it isn't valid JSON. The **Decade** facet (#22, `decade-facet.js`), like Images, has no index: `facets.js` builds its decades from the cards' `data-year`. The grid's sort control (`sort.js`, `?sort=date|date-desc`) orders by the same `data-year`, undated works last.

Two non-obvious Snowman behaviours bite here (both learned building the reference views):

- **A *bound* binding is always truthy under `{{ with }}` — even `0` or `""` from an `IF`/aggregate.** Only a genuinely *unbound* variable is hidden. An empty `GROUP_CONCAT` comes back unbound (so `{{ with .isbns }}` correctly hides it), but `COUNT(...)` of zero comes back as a bound `0` and would render. To hide a zero count, leave it unbound — compute it in an inner aggregate subquery, then `BIND(IF(?n > 0, STR(?n), ?sentinel) AS ?count)` in an outer non-aggregate scope (a bare unbound var is illegal in an aggregate projection). The reference index avoids this: `references.rq` counts the cited books in an `OPTIONAL` subquery grouped by reference, which has no row for a work that cites none, so its count is unbound. The book index derives its "cited by N" with `len (split .citedBy "\n")` over a field that's absent when empty.
- **To render multi-valued fields as *links*, not just text, pack `key`+`label` into each `GROUP_CONCAT` token and split in the template.** SPARQL aggregation flattens a row, losing the pairing needed for per-item hrefs. The citation lists emit `GROUP_CONCAT(DISTINCT CONCAT(?key, "\t", ?label); separator="\n")`, then the template does `{{ range (split . "\n") }}{{ $p := split . "\t" }}<a href="/…/{{ index $p 0 }}">{{ index $p 1 }}</a>{{ end }}`. Snowman's `split` is `split(string, sep)` and `index` is the Go builtin.

### Templates

`web/templates/layouts/base.html` defines a `base` template with `title` and `content` blocks, plus an empty `scripts` block before `</body>` for page scripts (`index.html` loads `/facets.js` there); page templates start with `{{ template "base" . }}` and `{{ define "content" }}...{{ end }}`. Go `html/template` syntax. SPARQL bindings are accessed by lowercase variable name (`.title`, not `.Title`). There are twelve page templates, an index + detail pair for each of books (`index.html` + `artists-book.html`), reference works (`references.html` + `reference.html`), creators (`creators.html` + `creator.html`, #145), publishers (`publishers.html` + `publisher.html`, #197), construction methods and subjects; they cross-link via the citation, creator, publisher, construction and subject relationships. Every template in `layouts/` is parsed alongside each page, so shared partials go there too — `layouts/book-cards.html` defines the `book-cards` grid the concept and creator detail pages use (its optional ninth token field carries the creator's role on a creator page), and `layouts/creator-links.html` the linked credit lists on the book and reference pages. `layouts/publisher-links.html` links a publication group's publisher on those pages. The graph records a group's set of `bf:agent`s but not which `;`-separated name is which agent, so the catalogued string is linked whole only when it names one publisher with one agent, is replaced by the agents' own links when each name has one, and otherwise is shown with its agents' links after it. Publisher pages are keyed by `ab:agentKey` as creator pages are, so a press with both has `/creator/<key>/` and `/publisher/<key>/`, and the publisher page links the other. A distributor (#199) has a line of its own on those pages, through the same partial, and a publisher page, which lists what the agent distributed apart from what it published. Creator pages are keyed by the agent node's `ab:agentKey` (#179), which `rules/agents.ttl` emits from `agents.csv` next to its `rdfs:label`; `creators.rq` gives a page to every agent credited on a book or on a reference work, which is exactly the set the credit lists link to. One Jena trap met there: a `GROUP_CONCAT` (or `MAX`) over a group in which *any* row leaves its variable unbound comes back unbound altogether — `SAMPLE` and `COUNT` skip such rows — so aggregate each `UNION` branch on its own, and `COALESCE` an `OPTIONAL` value before concatenating it. The layout follows the Penpot wireframes in the *ArtistsBooks_Design_Exploration* file (Desktop Prototype page).

### `sources/` directory

`sources/` holds the raw inputs. At its root are the two canonical lists, the frozen graphs, the image CSVs, and the hand-kept lookup tables `languages.csv` and `relators.csv`. Each subdirectory has a README that says how its files are made: `zotero/` (the export of the Zotero libraries), `marc/` (the harvest), `creators/` and `publishers/` (the authorities), and `construction/` and `subjects/` (the headings). `titles/` and `dates/` have only the hand-made corrections. `sources/Makefile` regenerates what is generated. Run it as `make -C sources <target>`, with the subdirectory in the target: `make -C sources artists-books.csv`, `make -C sources marc/reference-works-marc`.

**Files named `*decisions.csv`, `additions.csv`, `corrections.csv` and `artists-books-rejected.csv` are kept by hand.** `make` reads them and never writes them.

`sources/zotero/zotero.sqlite` is the authoritative source, and is frozen as a historical record: never edit it. Correct a wrong Zotero value (an ISBN that is another book's) in the hand-kept overlay `sources/zotero/corrections.csv` (`sourceKey,field,was,value,note`, #264), which `dedup.py` applies as it reads each record, so every output of the dedup sees the corrected value. The `*_export.sh` scripts beside it run `*_export.sql` against it to make the CSVs and `notes.xml` (the "Cited:" notes). `tools/fuzzy-match/dedup.py` makes the canonical lists from it, and `sources/marc/marc_harvest.py` harvests the records for them (its resumable state is under `sources/marc/harvest/`, gitignored).
