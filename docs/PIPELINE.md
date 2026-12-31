# Build pipeline

The pipeline turns two lists of works, the **artists' books** and the **reference works**
that cite them, into a set of RDF graphs and then a static website. See
[`README.md`](../README.md) for a summary and [`CLAUDE.md`](../CLAUDE.md) for operational
detail.

- [Overview](#overview)
- [① Gathering the sources](#-gathering-the-sources)
- [② Building the graphs with rules](#-building-the-graphs-with-rules)
- [③ Resolving the publishers](#-resolving-the-publishers)
- [④ Building the citation links](#-building-the-citation-links)
- [⑤ Generating the website](#-generating-the-website)
- [What is decided by hand](#what-is-decided-by-hand)

In the diagrams, blue is an outside source, green is a result, and amber is a file that a
person keeps by hand. `make` reads those files and never writes them, so running it again
can't lose a decision. Grey is a generated list of uncertain cases for a person to review,
and a dashed line leads from it to the file where they record the answer.

## Overview

```mermaid
flowchart TD
    zotero[("Zotero<br/>(zotero.sqlite, 3 libraries)")]
    catalogs[("Library catalogues<br/>(Z39.50 / SRU / web, 13 of them)")]

    zotero --> lists["Lists of works<br/>(dedup.py)"]
    lists --> marc["MARC records<br/>(marc_harvest.py)"]
    catalogs --> marc
    marc --> tables["Who and what the records name<br/>(creators, headings, images)"]

    lists --> copy["graph/source/<br/>(plain RDF copies)"]
    marc --> copy
    tables --> copy
    copy --> rules{{"② Rules, first run<br/>(rules/*.ttl)"}}
    rules --> graphs["graph/*.ttl<br/>(twelve graphs)"]
    graphs --> pub{{"③ Resolve publishers<br/>(publishers/build.py)"}}
    graphs --> enrich{{"② Rules, second run<br/>(publishers, sort keys)"}}
    pub --> enrich
    enrich --> graphs2["graph/publishers.ttl<br/>graph/sort-keys.ttl"]
    rules --> prov["Provenance:<br/>which rule, which field"]
    enrich --> prov

    zotero --> cit{{"④ Build citation links<br/>(once, then frozen)"}}
    lists --> cit
    cit --> citttl["sources/citations.ttl"]
    citttl --> enrich

    graphs --> web{{"⑤ Generate website"}}
    graphs2 --> web
    citttl --> web
    web --> site["Static HTML website (web/site/)"]

    classDef input fill:#e8f0fe,stroke:#4285f4,stroke-width:2px;
    classDef output fill:#e6f4ea,stroke:#34a853,stroke-width:2px;
    class zotero,catalogs input;
    class site,prov output;
```

`make all` does ② and ⑤. ①, ③ and ④ make files that are committed, and are run by hand
when something changes (`make -C sources <target>`). The build fails if one that it depends
on is out of date.

## ① Gathering the sources

Both tracks start in Zotero. `dedup.py` collapses its three libraries into two canonical
lists (#82), and `marc_harvest.py` looks for a MARC record for each work in them. Then some
questions about the records are settled once for the whole corpus, and not by the rules one
field at a time.

```mermaid
flowchart TD
    zotero[("Zotero")]
    catalogs[("Library catalogues")]

    zcor["zotero/corrections.csv"] --> dedup
    zotero --> dedup{{"dedup.py<br/>(lib 1 ∪ 2 ∪ 3)"}}
    abddec["artists-books-dedup-decisions.csv<br/>artists-books-split-decisions.csv"] --> dedup
    dedup --> lists["artists-books.csv<br/>reference-works.csv<br/>(canonical lists)"]
    dedup -.-> abdrev["artists-books-dedup-review.csv<br/>artists-books-split-review.csv<br/>artists-books-dedup-warnings.csv"]
    abdrev -.-> abddec

    lists --> harvest{{"marc_harvest.py"}}
    catalogs --> harvest
    rejected["marc/artists-books-rejected.csv"] --> harvest
    harvest --> marc["marc/artists-books-marc/<br/>marc/reference-works-marc/<br/>(one file per record)"]

    %% ---- creators ----
    marc -->|"mine.py"| crocc["creators/occurrences.csv<br/>(one row per creator field)"]
    zotero -->|"mine.py"| crocc
    lcid[("id.loc.gov")] -->|"reconcile.py"| crlc["creators/lc-viaf.csv<br/>(frozen)"]
    crwd[("Wikidata")] -->|"wikidata.py"| crwdc["creators/wikidata.csv<br/>(frozen)"]
    crocc --> crbuild{{"creators/build.py<br/>(corpus-wide clustering)"}}
    crlc --> crbuild
    crwdc --> crbuild
    crdec["creators/decisions.csv"] --> crbuild
    crbuild --> cragents["creators/agents.csv<br/>(field → agent)"]
    crbuild -.-> crrev["creators/review.csv"]
    crrev -.-> crdec

    %% ---- headings ----
    marc -->|"marc.rq, then<br/>mine-occurrences.rq"| occ["construction/occurrences.csv<br/>subjects/occurrences.csv<br/>(one row per heading field)"]
    occ --> build{{"build-scheme.rq"}}
    dec["construction/decisions.csv<br/>subjects/decisions.csv"] --> build
    build --> skos["construction-methods.ttl<br/>subject-terms.ttl<br/>(SKOS concept schemes)"]

    %% ---- images ----
    marc -->|"resolve_artstor.py"| assid["artstor-ssid.csv<br/>(book → JSTOR record)"]
    jstor[("JSTOR")] --> smedia
    assid --> smedia["ssid-media.csv<br/>(JSTOR record → IIIF image)"]

    classDef input fill:#e8f0fe,stroke:#4285f4,stroke-width:2px;
    classDef output fill:#e6f4ea,stroke:#34a853,stroke-width:2px;
    classDef curation fill:#fef7e0,stroke:#f9ab00,stroke-width:2px;
    classDef review fill:#f1f3f4,stroke:#9aa0a6,stroke-width:1px,stroke-dasharray:4 3;
    class zotero,catalogs,jstor,lcid,crwd input;
    class abddec,zcor,rejected,crdec,dec curation;
    class abdrev,crrev review;
    class lists,marc,cragents,occ,skos,assid,smedia output;
```

**Creators** (#170). `creators/mine.py` lists every 1xx and 7xx field of both tracks.
`build.py` clusters them (shared ids, the same dated heading, a name that only one agent
has, a hand decision) and gives each cluster one agent IRI and one label. It also credits
the books that have no creator field from their Zotero creators. See
[`sources/creators/README.md`](../sources/creators/README.md).

**Headings.** Two parallel sets of files, for how a book is *made* (#86) and what it is
*about* (#105), which divide the headings between them: construction mines genre and form
(`655`), material (`340`) and topical headings that aren't plain (`650`), and subjects mines
plain topical `650`s and geographic `651`s. `occurrences.csv` has a row for each field,
`decisions.csv` says which concept each cluster of headings stands for, if any, and
`build-scheme.rq` makes the SKOS scheme from the two. The construction terms of a few books
with no MARC record are added by hand, in `construction/additions.csv` (#234). See
[`sources/construction/README.md`](../sources/construction/README.md) and
[`sources/subjects/README.md`](../sources/subjects/README.md).

**Images** (#9). A record's Artstor link leads to a JSTOR record, and that to an IIIF image
and its size. This is a slow job against outside sites, so both files are frozen. Only 1,216
of the 7,845 books have an image. See [`sources/README.md`](../sources/README.md), § *Artstor
→ JSTOR SSID crosswalk* and § *SSID → IIIF images*.

## ② Building the graphs with rules

Everything that the graphs say about a work, except its citations, is made by the rules in
[`rules/`](../rules/README.md): fourteen sets of small SHACL rules, one for each concern.
They cover both tracks.

```mermaid
flowchart TD
    marc["MARC records<br/>(both tracks)"]
    tables["Tables<br/>(queries/tables.csv lists them)"]

    marc -->|"marc.rq"| copy["graph/source/<br/>(plain RDF copies)"]
    tables -->|"tables.rq"| copy
    copy --> check{{"Checks<br/>(exact copies? tables up to date?<br/>titles and concepts usable?)"}}
    check --> run1{{"First run<br/>works · titles · contributions · agents<br/>related-works · identifiers · languages<br/>descriptions · construction · subjects<br/>images · publications"}}
    run1 --> g1["graph/&lt;name&gt;.ttl<br/>(one for each rule set)"]
    run1 --> p1["graph/provenance.trig<br/>graph/build.trig"]

    g1 --> run2{{"Second run<br/>publishers · sort-keys"}}
    ptab["publishers/publishers.csv<br/>(see ③)"] -->|"tables.rq"| run2
    frozen["sources/citations.ttl<br/>and the SKOS schemes"] --> run2
    run2 --> g2["graph/publishers.ttl<br/>graph/sort-keys.ttl"]
    run2 --> p2["graph/enrich-provenance.trig<br/>graph/enrich-build.trig"]

    classDef input fill:#e8f0fe,stroke:#4285f4,stroke-width:2px;
    classDef output fill:#e6f4ea,stroke:#34a853,stroke-width:2px;
    class marc,tables,frozen,ptab input;
    class g1,p1,g2,p2 output;
```

1. **Copy.** Two queries copy the records and the tables to RDF as they are, with an IRI for
   each record, field, subfield and row. They choose and clean nothing, and the build
   compares each copy with its source.
2. **Check.** A stale table or an odd record would give missing or wrong statements with no
   error, so the build looks for them first. [`CLAUDE.md`](../CLAUDE.md#checks-that-stop-the-build)
   lists the checks, and what to do when one fails.
3. **Run the rules over the copies.** This makes twelve graphs.
4. **Run the last two sets over those graphs.** The publishers need `publishers.csv`, which is
   made from the first run's publications (③), and the sort keys need every label.

What each set reads:

| Rule set | MARC fields | Tables | What it says |
|---|---|---|---|
| `works` | | `artists-books`, `reference-works` | which works there are. A book needs a title from `titles` |
| `titles` | 245, 246 | `titles/display-titles`, `artists-books` | a book's title: the one set by hand, else the 245, else Zotero's (#11, #263) |
| `contributions` | 1xx, 7xx | `creators/agents`, `relators` | who is credited, and as what (#40, #46) |
| `agents` | | `creators/agents` | the label, key and kind of each agent |
| `related-works` | 700–711, 730, 740 | `creators/agents`, `titles/740-variant-titles` | what a book contains, is based on or was issued in (#32) |
| `identifiers` | 001, 003, 035 | `artists-books`, `reference-works` | OCLC number and WorldCat page (#222), and the ISBN that Zotero has |
| `languages` | 008, 041, 546 | `languages`, `artists-books`, `reference-works` | languages, original languages and language notes (#26, #144) |
| `descriptions` | 250, 300, 520, 856 | | edition, extent, dimensions, accompanying material (#297), summary, and images on other sites (#17) |
| `construction` | 340, 650–655 | `construction/` and `subjects/occurrences`, `construction/decisions`, `construction/additions` | how a book is made, and its genre (#86, #25) |
| `subjects` | 650, 651 | `subjects/occurrences`, `subjects/decisions` | its topics and places (#105) |
| `images` | | `artstor-ssid`, `ssid-media` | its images from JSTOR, what each shows, and a thumbnail (#9) |
| `publications` | 008, 260, 264 | `artists-books`, `reference-works`, `dates/decisions` | publisher, place and date (#21), one publication for each place (#196), and a distribution for each distributor (#199) |
| `publishers` | | `publishers/publishers` | who those publishers and distributors are (#197) |
| `sort-keys` | | | what the indexes are ordered by, made from every label (#182) |

The build records which rule gave each statement, and which field or row it came from.
`make why-credited KEY=225WX3DB` shows that for the people credited on one work, and
[`PROVENANCE.md`](PROVENANCE.md) says how to ask about anything else.

## ③ Resolving the publishers

A publication keeps its publisher's name as it was catalogued (`bflc:simpleAgent`). This
gives each name an agent too (`bf:agent`, #197). `mine.py` reads the names out of
`graph/publications.ttl`, so they are exactly what the rules give, and `build.py` works out
who they are. It uses the creators' agent where a press is also credited in a 710, or where
a book's artist is its own publisher. See
[`sources/publishers/README.md`](../sources/publishers/README.md).

```mermaid
flowchart TD
    pubttl["graph/publications.ttl<br/>(first run)"]
    agents["creators/agents.csv<br/>(see ①)"]
    wd[("Wikidata")]

    pubttl -->|"mine.py"| pocc["publishers/occurrences.csv<br/>(one row per publisher credit)"]
    pocc --> pbuild{{"publishers/build.py<br/>(cluster · reuse creator agents · Wikidata)"}}
    agents --> pbuild
    wd -->|"wikidata.py"| pwd["publishers/wikidata.csv<br/>(frozen)"]
    pwd --> pbuild
    pdec["publishers/decisions.csv"] --> pbuild
    pbuild --> ptab["publishers/publishers.csv<br/>(name → agent)"]
    pbuild -.-> prev["publishers/review.csv"]
    prev -.-> pdec
    ptab --> prq{{"rules/publishers.ttl<br/>(second run)"}}
    prq --> publttl["graph/publishers.ttl"]

    classDef input fill:#e8f0fe,stroke:#4285f4,stroke-width:2px;
    classDef output fill:#e6f4ea,stroke:#34a853,stroke-width:2px;
    classDef curation fill:#fef7e0,stroke:#f9ab00,stroke-width:2px;
    classDef review fill:#f1f3f4,stroke:#9aa0a6,stroke-width:1px,stroke-dasharray:4 3;
    class wd input;
    class pdec curation;
    class prev review;
    class publttl output;
```

## ④ Building the citation links

The citations are **frozen**, not built each time (#82). `freeze_citations.py` matched the
"Cited:" notes in Zotero to the reference works once, and made one `ab:Citation` for each
reference work and book. The file is committed, and Fuseki loads it as it is. No rule makes
it, so it has no provenance.

```mermaid
flowchart TD
    zotero[("Zotero")]
    lists["artists-books.csv<br/>reference-works.csv<br/>(see ①)"]

    zotero -->|"notes_export.sh"| notes["notes.xml<br/>('Cited:' note paragraphs)"]
    notes --> freeze{{"freeze_citations.py<br/>(once)"}}
    lists --> freeze
    citdec["citations-decisions.csv"] --> freeze
    freeze --> citttl["sources/citations.ttl"]
    freeze -.-> citrev["citations-review.csv"]
    citrev -.-> citdec

    classDef input fill:#e8f0fe,stroke:#4285f4,stroke-width:2px;
    classDef output fill:#e6f4ea,stroke:#34a853,stroke-width:2px;
    classDef curation fill:#fef7e0,stroke:#f9ab00,stroke-width:2px;
    classDef review fill:#f1f3f4,stroke:#9aa0a6,stroke-width:1px,stroke-dasharray:4 3;
    class zotero input;
    class citdec curation;
    class citrev review;
    class citttl output;
```

## ⑤ Generating the website

```mermaid
flowchart TD
    graphs["graph/*.ttl<br/>(fourteen graphs from the rules)"]
    citttl["sources/citations.ttl"]
    skos["SKOS schemes<br/>(construction-methods, subject-terms,<br/>image-view-types)"]
    prov["Provenance and build record<br/>(named graphs)"]

    graphs --> fuseki[["Apache Fuseki<br/>(SPARQL endpoint)"]]
    citttl --> fuseki
    skos --> fuseki
    prov -.->|"not seen by<br/>the site's queries"| fuseki

    fuseki --> snowman{{"Snowman<br/>(SELECT queries + Go templates)"}}
    selects["web/queries/*.rq"] --> snowman
    templates["web/templates/"] --> snowman
    snowman --> site["Static HTML website (web/site/)<br/>books · reference works · creators<br/>publishers · construction · subjects"]

    classDef output fill:#e6f4ea,stroke:#34a853,stroke-width:2px;
    class site output;
```

Fuseki merges the graphs, the citations and the schemes into one dataset, so a query can
join any of them: a book page finds the reference works that cite it, the concepts that its
headings stand for, and the label of what its image shows, all in one place.

## What is decided by hand

Each of these files is edited by a person, or with a review page, and never written by
`make`. Each row is keyed by something that lasts, such as a work's key.

| File, in `sources/` | Read by | What a row does |
|---|---|---|
| `zotero/corrections.csv` | `dedup.py` | replaces a wrong value in Zotero, which is itself never edited (#264) |
| `artists-books-dedup-decisions.csv` | `dedup.py` | `same` merges a library 1 record into its twin. `no` and `unsure` keep it as a work of its own |
| `artists-books-split-decisions.csv` | `dedup.py` | `same` merges two records in spite of their titles. `no` and `unsure` keep them apart |
| `marc/artists-books-rejected.csv` | `marc_harvest.py` | drops a record that describes another work (#261) |
| `creators/decisions.csv` | `creators/build.py` | merges or separates agents, or gives one its label |
| `construction/decisions.csv`, `subjects/decisions.csv` | `build-scheme.rq` and the rules | `include=y` makes a cluster of headings a concept, and links its books to it |
| `titles/display-titles.csv` | `rules/titles.ttl` | sets a book's title (#263) |
| `titles/740-variant-titles.csv` | `rules/related-works.ttl` | makes a 740 a variant title, not a related work |
| `dates/decisions.csv` | `rules/publications.ttl` | replaces or removes a date from Zotero (#22) |
| `publishers/decisions.csv` | `publishers/build.py` | merges or moves a publisher, or gives it its agent, Wikidata item or label |
| `citations-decisions.csv` | `freeze_citations.py` | `yes` accepts an uncertain citation. `no` and `unsure` drop it. `imagePages` names pages (separated by `;`) that show the book, where the note doesn't mark them |

Before changing one, you can
[ask which statements depend on it](PROVENANCE.md#what-depends-on-this-row-or-this-field).
