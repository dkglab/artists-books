# Documentation

Supplementary documentation for the artists' books project. For the project
overview and pipeline diagram see the top-level [`README.md`](../README.md);
for operational and architecture detail see [`CLAUDE.md`](../CLAUDE.md).

## Guides & analyses

- [`PIPELINE.md`](PIPELINE.md) — the build pipeline, with a diagram of each
  stage: the two parallel tracks (artists' books and reference works), the rules
  that build the graphs, and the website.
- [`../rules/README.md`](../rules/README.md) — the rules that build the graphs: what
  each set covers, and how to write, change and test one.
- [`PROVENANCE.md`](PROVENANCE.md) — how to ask which rule, and which MARC field or
  table row, a statement in the graphs came from, with queries to copy.
- [`MARC-RECORDS.md`](MARC-RECORDS.md) — a full analysis of the harvested MARC
  records (of the first 1,340, from UNC's catalogue): fields carried, creator names and
  roles, real-world-object and name-authority URIs, and data-quality notes.
- [`LOCAL_GENRE_TECHNIQUE_TERMS.md`](LOCAL_GENRE_TECHNIQUE_TERMS.md) — the local
  and un-reconciled genre/form (`655`) and topical (`650`) heading terms found
  in the MARC records.
- [`QUERY-PERFORMANCE.md`](QUERY-PERFORMANCE.md) — notes on keeping the
  `queries/` SPARQL-Anything step fast (avoiding the variable-predicate
  blowup when walking Facade-X containers).
- [`../PLAN.md`](../PLAN.md) — the finished plan that replaced a few large construct
  queries with the rules, and why.

## Vocabulary & modeling examples

These are documentation-by-example, not build inputs (the pipeline emits its own
graphs under `graph/`). `make validate` runs Jena's validator over the two `.ttl`
files.

- [`vocab.ttl`](vocab.ttl) — the custom `ab:` vocabulary layered on BIBFRAME and
  schema.org (the citation class and properties, the image terms, etc.), and the
  terms for the copies of the sources that the rules read.
- [`description.ttl`](description.ttl) — a hand-written worked example (Ed Ruscha's
  *Twentysix Gasoline Stations*) demonstrating the full intended graph shape.
- [`website_sources_of_info.xlsx`](website_sources_of_info.xlsx) — spreadsheet of
  the source-of-information notes gathered while designing the website.

## Design mockups

Design-phase artifacts for the website, kept for reference.

- [`website-mockup-jpegs/`](website-mockup-jpegs/) — four-page JPEG mockup of the
  intended website layout, plus [`where_info_comes_from.md`](website-mockup-jpegs/where_info_comes_from.md),
  a Mermaid diagram tracing each page field back to its source (MARC field,
  Zotero CSV, JSTOR, etc.).
