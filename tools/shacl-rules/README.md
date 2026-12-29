# SHACL rules runner

Runs [SHACL 1.2 Inference Rules](https://www.w3.org/TR/2026/WD-shacl12-inference-rules-20261218/)
over RDF files, and records which rule produced each triple. It is two Java files,
`Rules.java` and `Skolemizer.java`, on the Jena that `tools/jena` pins. The build doesn't use it yet.

```
make -C tools/shacl-rules         # compile (needs a JDK, not just a JRE)
make -C tools/shacl-rules test    # the W3C suite, then our own cases

java -Xmx3g -cp 'tools/shacl-rules/classes-<jena version>:tools/jena/lib/*' Rules \
  --rules rules.ttl --data marc.nt --data tables.nt \
  --out graph.ttl --provenance provenance.nt
```

- `--rule-set IRI` runs only that `sh:RuleSet`, and can be repeated. The default
  is every rule in the graph.
- `--out-dir DIR`, instead of `--out`, writes one `<name>.ttl` per `--rule-set`.
  All the sets still run together.
- `--base IRI` is what relative IRIs in the rules files, their queries and the data
  files are resolved against, unless the file or query sets its own base. The
  default is `https://dkglab.github.io/ns/artists-books/`, never the working
  directory.
- `--skolem-prefix IRI` starts the IRIs that replace blank nodes (see below). The
  default is `https://dkglab.github.io/.well-known/genid/`.
- `--max-iterations N` stops a layer that keeps inferring (default 1000).

Output is one triple per line, sorted, so two builds can be compared with `diff`.
If a run fails, no output file is changed. Two outputs may not be the same file. The exit status is 1 for an error, 2
for bad usage and 3 for a feature outside the subset.

## What it supports

Global `sh:SPARQLRule`s (not attached to a shape), with `sh:construct`,
`sh:prefixes`, `sh:layer`, `sh:order`, `sh:runOnce` and `sh:deactivated`; rule sets
(`sh:hasRule`, `sh:includesRuleSet`); and `urn:graph:base`. Queries must be standard
SPARQL 1.2, without Jena's extensions, so that the rules can move to another engine.
Properties that Jena normally treats specially, such as `rdfs:member`, match only the
triples that have them.

**Everything else is refused, not skipped**: shape rules (`sh:rule`), triple
rules, rule templates, `sh:condition`, `sh:expectedPredicate`, `sh:tempTriple`,
`sh:ruleProcessor`, `FROM`, and any `sh:` property it doesn't know on a rule or rule
set. Properties from other vocabularies, such as `rdfs:label`, are fine.

`owl:imports` is followed only to find prefixes. Imported files are not fetched, so
pass each one with `--rules`.

## Blank nodes

Blank nodes in the inferred triples are replaced by IRIs, `<prefix><sha256>`, in the
data and the provenance alike. This is done after all the rules have run, so rules
see ordinary blank nodes, and a rule that creates them usually needs `sh:runOnce`.

The hash covers what the inferred triples say about the node, the blank nodes it is
connected to, and the rules that inferred them. It doesn't depend on the blank node's
label or on the order of the data, so it is the same in every run. It does change when
those triples change. For an identifier that has to last, build an IRI in the rule.

- Two runs that infer the same thing about a blank node give it the same IRI. If
  their outputs are to be merged and the nodes are different things, give each run
  its own `--skolem-prefix`.
- Rules can read the blank nodes of the data files, but can't infer a triple that
  mentions one. It would have an IRI in the output and none in the data files, so
  the two would no longer be connected. Give such nodes IRIs.
- A rule that infers blank nodes needs an IRI.
- Large groups of blank nodes that are all linked alike can't be named in reasonable
  time, and are an error.

## Provenance

`--provenance` writes two triples for each inferred triple and rule:

```
<…/derivation/<sha256>> rdf:reifies <<( s p o )>> .
<…/derivation/<sha256>> sh:sourceRule <the rule> .
```

The IRI is a hash of the triple and the rule, so it is the same in every build.
A triple that several rules infer has one for each. Rules can't see any of this.

A rule can also annotate its own triples, for example with the MARC field they
came from. Give the reifier an IRI of its own, used for nothing else. With
`--provenance`, these annotations go to that file and not to the data, and so do
the blank nodes that only they lead to, as in `{| :from [ :field 7 ] |}`.

It is then an error for the reifier to be in the input data, in the triple it
reifies, or in the object of an inferred triple that isn't itself an annotation. A
rule that says something about a reifier must also infer its `rdf:reifies`.
Otherwise the reifier could be a node of the data, whose own triples would go
missing from there.

Rules need IRIs for their provenance to be recorded.

## Tests

`RulesTest.java` runs the W3C `inference-rules` tests, pinned to a commit in the
`Makefile`. The 11 in the subset must pass. The other rules tests may be refused,
but a wrong result is a failure. The suite's validation tests are not run. Our own
cases follow.
