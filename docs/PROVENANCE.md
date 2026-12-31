# Asking where a statement came from

Why is this person on this book? Which books get this title from Zotero? What would change
if I deleted this row of `decisions.csv`? The build records the answers in RDF, and this
page says how to ask. [`rules/README.md`](../rules/README.md) says how a rule records them.

For the people credited on one work, there is a command:

```
make why-credited KEY=225WX3DB
```

It gives a row for each credit: the rule, what the MARC field says, the file that it is in,
the row of `agents.csv` that says who it names, and how `sources/creators/build.py` chose
that agent. The query is [`queries/why-credited.rq`](../queries/why-credited.rq). For
anything else, write a query like the ones below.

## What is recorded

| Question | Recorded as | Written by |
|---|---|---|
| Which rule gave this triple? | `sh:sourceRule`, on every triple | the runner |
| Which field or row did it come from? | `prov:wasDerivedFrom`, on the main triples ([below](#which-statements-name-their-source)) | the rule |
| What does the rule do, and why? | its `rdfs:label`, `dct:description` and `dct:references`, in `rules/` | the rule's author |
| Which build was this? | a `prov:Activity`, with the commit, the tool versions and the digest of every input and output | `build_record.py` |

The first two are about a triple, so each is on a node that reifies it. They are on
**different nodes**, one from the runner and one from the rule:

```turtle
<derivation/8f89…> rdf:reifies <<( work:225WX3DB bf:title <work/225WX3DB/title> )>> ;
  sh:sourceRule rule:title-marc .
<annotation/d923…> rdf:reifies <<( work:225WX3DB bf:title <work/225WX3DB/title> )>> ;
  prov:wasDerivedFrom <marc/book/225WX3DB/10> .
```

They are in two named graphs, `graph/provenance` and `graph/build`. A query sees them only
if it asks with `GRAPH`, so the site's queries don't. The first run of the rules writes them
to `graph/provenance.trig` and `graph/build.trig`, and the second run to
`graph/enrich-provenance.trig` and `graph/enrich-build.trig`.

## Running a query

After a build, start Fuseki, which loads the graphs and the provenance (about 20 s, 3 GB):

```
make -s -C tools/fuseki start
tools/jena/bin/rsparql --service http://localhost:3030/artists-books/sparql --query why.rq
make -s -C tools/fuseki stop
```

**Stop it when you are done.** The next `make all` would use a Fuseki that is still running,
and build the site from the graphs that it loaded.

For a single question, `arq` can read the files instead, in about 15 s. Name every graph
that the query needs. Those of the second run are in files of their own:

```
tools/jena/bin/arq --data graph/provenance.trig --data graph/titles.ttl --query why.rq
```

The queries below all start with these prefixes:

```sparql
PREFIX ab: <https://dkglab.github.io/ns/artists-books/>
PREFIX graph: <https://dkglab.github.io/ns/artists-books/graph/>
PREFIX rule: <https://dkglab.github.io/ns/artists-books/rule/>
PREFIX work: <https://dkglab.github.io/ns/artists-books/work/>
PREFIX bf: <http://id.loc.gov/ontologies/bibframe/>
PREFIX bflc: <http://id.loc.gov/ontologies/bflc/>
PREFIX prov: <http://www.w3.org/ns/prov#>
PREFIX rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#>
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX sh: <http://www.w3.org/ns/shacl#>
```

### Where does everything about a work come from?

```sparql
SELECT ?p ?o ?rule ?source {
  GRAPH graph:provenance {
    ?derivation rdf:reifies <<( work:225WX3DB ?p ?o )>> ; sh:sourceRule ?rule .
    OPTIONAL { ?note rdf:reifies <<( work:225WX3DB ?p ?o )>> ; prov:wasDerivedFrom ?source }
  }
}
ORDER BY ?p ?o ?source
```

A triple has a row for each source. If two rules gave it, such as a language in both the
008 and the 041, it has a row for each pair of rule and source, because the graph doesn't
say which rule named which source. The tag of the field usually does.

### Where does a value on another node come from?

The publisher, place and date are on the publication, not on the work. Go to that node first:

```sparql
SELECT ?publication ?name ?rule ?source {
  work:225WX3DB bf:provisionActivity ?publication .
  ?publication bflc:simpleAgent ?name .
  GRAPH graph:provenance {
    ?derivation rdf:reifies <<( ?publication bflc:simpleAgent ?name )>> ; sh:sourceRule ?rule .
    ?note rdf:reifies <<( ?publication bflc:simpleAgent ?name )>> ; prov:wasDerivedFrom ?source .
  }
}
```

If the value has no source of its own, ask about the triple that leads to its node. A
title's `bf:subtitle` comes from the field that the work's `bf:title` names.

### What did a rule give?

The books whose title was set by hand:

```sparql
SELECT ?book ?title {
  GRAPH graph:provenance {
    ?derivation sh:sourceRule rule:title-by-hand ; rdf:reifies <<( ?book bf:title ?node )>> .
  }
  ?node rdfs:label ?title .
}
ORDER BY ?title
```

And how much each rule gives, which is a quick way to see that a change did what you meant:

```sparql
SELECT ?rule (COUNT(*) AS ?triples) {
  GRAPH graph:provenance { ?derivation sh:sourceRule ?rule }
}
GROUP BY ?rule ORDER BY DESC(?triples)
```

### What depends on this row, or this field?

Ask before you change a hand-made decision. This is row 9 of
`sources/construction/decisions.csv`, "Clamshell boxes":

```sparql
SELECT ?triple {
  GRAPH graph:provenance {
    ?note prov:wasDerivedFrom <https://dkglab.github.io/ns/artists-books/table/construction-decisions/9> ;
      rdf:reifies ?triple .
  }
}
```

It finds only the triples that name the row. Others may follow from those.

### Which build is this?

```sparql
SELECT ?build ?ended ?used ?comment {
  GRAPH graph:build {
    ?build a prov:Activity ; prov:endedAtTime ?ended ; prov:used ?used .
    FILTER(CONTAINS(STR(?used), "/commit/"))
    OPTIONAL { ?build rdfs:comment ?comment }
  }
}
```

There are two, one for each run of the rules. A comment says if any input had changes that
weren't committed. Outside a git checkout there is no commit, and so no row.

## From a source to what it says

The records and the rows are not in Fuseki, because they are 3.4 million triples, about ten
times as many as the graphs. Their IRIs, under
`https://dkglab.github.io/ns/artists-books/`, say where to look:

| IRI | Where it is |
|---|---|
| `marc/book/225WX3DB` | the record in `sources/marc/artists-books-marc/225WX3DB.xml` |
| `marc/reference/…` | the same, in `sources/marc/reference-works-marc/` |
| `marc/book/225WX3DB/10` | its 10th field, counting the leader as the 1st |
| `marc/book/225WX3DB/11/2` | the 2nd subfield of its 11th field |
| `table/construction-decisions/9` | the 9th row, not counting the header, of the file that `queries/tables.csv` lists as `construction-decisions` |
| `table/publishers/…` | the same, for `queries/enrich-tables.csv` |

A row is not always a line: 81 rows of `artists-books.csv` have line breaks in them. To see
a row as the rules did, or to number the fields of a record, use the copies in
`graph/source/`. Loading all of one is slow, so pick out what you need:

```
grep -F '/table/artists-books/5779>' graph/source/tables.nt
grep -F '/marc/book/225WX3DB' graph/source/marc.nt > record.nt
tools/jena/bin/arq --data record.nt --query record.rq
```

where `record.rq` is

```sparql
PREFIX m: <https://dkglab.github.io/ns/artists-books/marc#>

SELECT ?position ?tag ?code ?value {
  ?record m:field ?field .
  ?field m:position ?position ; m:tag ?tag .
  { ?field m:value ?value }
  UNION
  { ?field m:subfield ?s . ?s m:code ?code ; m:position ?n ; m:value ?value }
}
ORDER BY ?position ?n
```

A table may itself have been made from something else. `agents.csv` says in its `matchedBy`
and `decisions` columns how each agent was chosen
([`sources/creators/README.md`](../sources/creators/README.md)). A row of `publishers.csv`
names the publication and the position of the name in it, and the publication has its own
provenance.

## Which statements name their source

Only the main statements do: usually the triple that leads to a node, and not each label
beneath it. Every other triple has its rule.

| Statement | Its source |
|---|---|
| `rdf:type` of a work, `ab:heldBySloane` | the work's row |
| `rdf:type` of an agent (`bf:Organization`, `bf:Meeting`) | a row of `agents.csv` |
| `rdfs:label` of a book | the same as its `bf:title` |
| `rdfs:label` of a reference work | the work's row |
| `bf:title` | the 245, 246 or 740, or a row of `display-titles.csv`, or the work's row. A 740 that is really a variant title names its row of `740-variant-titles.csv` too |
| `bf:contribution` | the 1xx or 7xx **and** the row of `agents.csv`, or for a Zotero creator, that row alone |
| `bf:identifiedBy`, `foaf:isPrimaryTopicOf` | the 001 and 003, or the 035. For an ISBN, the work's row |
| `bf:language`, and a `bf:note` about languages | the 008, 041 or 546, or the work's row, with that of `languages.csv` if it has one |
| `bf:extent`, a `bf:note` of accompanying material, `bf:illustrativeContent`, `bf:dimensions`, `bf:editionStatement`, `bf:summary`, `ab:imagesAt` | the 300, 250, 520 or 856 |
| `bf:relatedTo`, `bf:relation`, and a related work's `schema:sameAs` and `madsrdf:isIdentifiedByAuthority` | the 7xx |
| `ab:constructedUsing`, `bf:genreForm`, `ab:hasSubject` | the field of the heading, its row of an `occurrences.csv`, and the row of a `decisions.csv` that gave it a concept |
| `ab:sourceImage`, `ab:representativeImage` | the rows of `artstor-ssid.csv` and `ssid-media.csv` |
| `bf:provisionActivity` | the record, and the `$a` and `$b` of that publication, or the work's row if the publication is Zotero's |
| `bf:provisionActivity` to a distribution | the record, and the distributor's `$b` and its `$a`; the field instead of the `$b`, if a publisher shares it; or the work's row, if it is Zotero's |
| `bflc:simpleAgent`, `bflc:simplePlace`, `schema:location`, `bflc:simpleDate`, `bf:place` of a publication | each its own field or row, because one publication can have some from each. A `schema:location` has that of its `bflc:simplePlace`. A Zotero date set by hand names its row of `dates/decisions.csv` too |
| `bf:agent` and `ab:agentPerName` of a publication or distribution | the row of `publishers.csv` |

"The work's row" is its row of `artists-books.csv` or `reference-works.csv`, which have what
Zotero says.

Two things have no provenance at all, because no rule makes them: the citations
(`sources/citations.ttl`) and the SKOS schemes. The README files in `sources/` say how those
were made.
