# Query performance

Two kinds of query here can go from seconds to minutes with one careless pattern:

- **SPARQL-Anything queries read the sources.** `queries/marc.rq` is the only one that reads
  the MARC records (#81). `queries/tables.rq` reads the CSVs, as do the `build-scheme.rq` and
  `mine-candidates.rq` in `sources/construction/` and `sources/subjects/`. Most of this page
  is about these.
- **The rules read the copies** that those two make, in Jena, and so do the
  `mine-occurrences.rq`. They have [one trap of their own](#in-the-rules-an-annotation-is-slow-to-find-from-one-end).

Many of the measurements below are from `artists-books.rq`, `reference-works.rq` and
`publications.rq`, large construct queries that read the records themselves until the rules
replaced them ([`PLAN.md`](../PLAN.md)). The queries are gone, but what they taught still
holds for anything that reads a record through SPARQL-Anything.

## The one rule that matters most: never traverse with a variable predicate

SPARQL-Anything represents XML/JSON as **Facade-X**: every element is a container
whose children hang off numbered membership properties `rdf:_1, rdf:_2, …`. It is
tempting to walk those children with a variable-predicate triple:

```sparql
# DON'T — matches rdf:_1..rdf:_N via a variable predicate
?record ?p   ?datafield .
?datafield ?q ?subfield .
```

The Facade-X in-memory graph evaluates `?s ?VAR ?o` as a **full scan of the
graph**. One scan is slow; **cross-joining two of them per record is quadratic**
and is what blows the query up. Use the `fx:anySlot` magic property instead:

```sparql
PREFIX fx: <http://sparql.xyz/facade-x/ns/>

# DO — fx:anySlot enumerates the members of a bound container natively
?record    fx:anySlot ?datafield .
?datafield fx:anySlot ?subfield .
```

`fx:anySlot` is a property function: given a bound subject it lists that
container's members directly, with no scan. Functionally it matches exactly the
same things as `?record ?p ?child` — it is a drop-in replacement.

### Measured impact (MARC creator extraction, 1340 records)

| query | time |
|-------|-----:|
| Triplify the XML + count records (parsing only) | 2 s |
| Creator extraction, **variable predicate**, one side | 84 s |
| Creator extraction, **variable predicate**, with the 999/itemKey join | > 150 s (timed out) |
| Creator extraction, **`fx:anySlot`**, one side | 4 s |
| **Full construct, `fx:anySlot`** | **6 s** |

The output was byte-for-byte identical before and after — only the access path
changed. Note that XML triplification itself is cheap (2 s); if a query is slow,
the scans are the cause, not the parsing.

### Since #81 the scan is per record, so an *anchored* variable predicate is fine

Those numbers were measured on the old **single-file** MARC collection, where
one graph held every record and a variable-predicate scan walked all of them.
Since the per-record directory (#81, [below](#reading-the-per-record-marc-directory-81)),
each inner `SERVICE` triplifies **one** record, a few hundred triples, so a
scan inside it is cheap. On SPARQL-Anything 1.3.0, reading every 260/264
subfield of the 5,716 book records (#21):

| query | time |
|-------|-----:|
| subfields via `fx:anySlot` | 19.3 s |
| subfields via `fx:anySlot`, **plus** `?df ?slot ?sf` to read each one's position | **16.5 s** |

So the rule still holds for *traversal* (walk with `fx:anySlot`), but
reading the slot predicate of a member you have already reached costs
nothing. That predicate is what you need for [subfield order](#reading-subfield-order).

## How to diagnose

Run the query with `-e` (ARQ explain). The plan prints to stderr before
execution, so you see it immediately even when the run itself is slow:

```sh
java -jar tools/sparql-anything/sparql-anything.jar -e -q queries/marc.rq > /dev/null 2> explain.txt
```

In `explain.txt`, look at the `ALGEBRA` block and the `Reorder/generic` lines:

- **Red flag:** a `(triple ?s ?var ?o)` inside a `(bgp …)` — a variable-predicate
  scan. Two of them in one BGP is the quadratic case.
- **Healthy:** `fx:anySlot` splits the BGP into small, separately-anchored pieces
  (each starting from a bound subject), so the optimizer never has to scan.

To attribute time between parsing and querying, time a trivial `COUNT(*)` over
the source first (that forces a full triplification but no join). If that is fast
and the real query is slow, the join is at fault.

`-e FINE` also logs one `BGP` block per *execution*, so counting them tells you
how often each pattern actually ran:

```sh
grep -A1 'exec - BGP$' explain.txt | grep -v 'exec - BGP$' | grep -v '^--$' \
  | sed 's/^ *//' | sort | uniq -c | sort -rn | head
```

A pattern that should run once per record but shows up tens of thousands of
times is a nested-loop `OPTIONAL` being fed far more rows than it should.

## The second rule: a FILTER is a *group* filter, so it runs after the OPTIONALs

SPARQL evaluates a bare `FILTER` against the whole group it sits in — **after**
every `OPTIONAL` in that group, not at the line where you wrote it. So this:

```sparql
# DON'T — the tag test runs last, after all four OPTIONALs
?record fx:anySlot ?df .
?df a marc:datafield ; xyz:tag ?ctag .
FILTER(?ctag IN ("100", "110", "111", "700", "710", "711"))

?df fx:anySlot ?sfa .  ?sfa xyz:code "a" ; rdf:_1 ?name_raw .
OPTIONAL { ?df fx:anySlot ?sfe . ?sfe xyz:code "e" ; rdf:_1 ?role_raw . }
OPTIONAL { ?df fx:anySlot ?sfv . ?sfv xyz:code "1" ; rdf:_1 ?rwo_v . }
OPTIONAL { ?df fx:anySlot ?sfi . ?sfi xyz:code "1" ; rdf:_1 ?rwo_i . }
OPTIONAL { ?df fx:anySlot ?sf0 . ?sf0 xyz:code "0" ; rdf:_1 ?lc_0 . }
```

pushes **every** datafield carrying a `$a` (143,271 of them) through four
nested-loop joins, to keep the 10,943 that are creator fields — 13× the work,
for identical answers. In the `ALGEBRA` block the filter shows up wrapped
*around* the outermost `leftjoin` rather than inside the left-hand `bgp`.

Wrap the test in its own group so it prunes where you wrote it:

```sparql
# DO — nested group; the filter is scoped to it and cannot float past
{
  ?record fx:anySlot ?df .
  ?df a marc:datafield ; xyz:tag ?ctag .
  FILTER(?ctag IN ("100", "110", "111", "700", "710", "711"))
}
```

### Measured impact (full construct, 5,460 MARC records)

| query | time | BGP executions |
|-------|-----:|---------------:|
| Triplify the records + `999 $a` join (parsing only) | 12 s | — |
| Construct, **group-scoped filter** (before the fix) | 60 s | 694,970 |
| Construct, **nested-group filter** | **31 s** | 168,850 |

Output was identical — 178,515 triples, byte-for-byte after sorting to
N-Triples. Only the number of rows reaching the `OPTIONAL`s changed.

## Other things that keep a query fast

- **Anchor every traversal from something bound.** Reach members from a known
  container (`?record fx:anySlot …`), not from an unbound `?member` upward. Each
  `fx:anySlot` whose subject is already bound is cheap.

- **Don't let several repeated fields multiply in one query.** A record with 5 creators, 4
  variant titles and 3 links gives 60 rows if one query joins all three. Fold each with a
  sub-`SELECT … GROUP BY` first, or better, give each a query of its own. The rules do the
  second.

- **Join lookup tables on a private key, not the shared variable.** `OPTIONAL {
  VALUES (?key ?v) {…} }` that binds the *same* variable you're matching will,
  when that variable is unbound on a row, match **every** row of the table (an
  unbound variable is compatible with anything) — a silent fan-out. Bind a
  separate key variable and join with `FILTER(?tableKey = ?key)` so an unbound
  key matches nothing. A required pattern on the table inside the `OPTIONAL` is
  safe too, if the variable is always bound before it, as in `rule:role-marc`.

- **…but join two *required* sources on the shared variable.** The rule above
  guards against an **unbound** variable fanning out, so it applies only where the
  binding can be missing — an `OPTIONAL` or a `VALUES` lookup. When both sides are
  required and always bind the key (two non-`OPTIONAL` `SERVICE`s over CSVs, say),
  a private key + `FILTER(?a = ?b)` is the *slow* shape: ARQ has no join variable
  to work with, so it builds the full cross product and filters it afterwards.
  Binding the **same** variable in both lets it hash-join instead. The two
  `build-scheme.rq` vocabularies join their curated `decisions.csv` to the mined
  `occurrences.csv` this way:

  ```sparql
  # DON'T — cross product, then filter
  SERVICE <…decisions.csv> { ?drow xyz:cluster ?cluster_d ; … }
  SERVICE <…occurrences.csv> { ?orow xyz:cluster ?cluster ; … }
  FILTER(?cluster = ?cluster_d)

  # DO — shared variable, hash join
  SERVICE <…decisions.csv> { ?drow xyz:cluster ?cluster ; … }
  SERVICE <…occurrences.csv> { ?orow xyz:cluster ?cluster ; … }
  ```

  | scheme | `include=y` decisions × occurrences | cross product | shared var |
  |---|---|---:|---:|
  | `sources/subjects` (#105) | 6,406 × 11,278 | ~9 min | **~3 s** |
  | `sources/construction` (#106) | 341 × 10,379 | 40.5 s | **1.6 s** |

  Output is identical either way — only the plan changes.

- **Keep `OPTIONAL` blocks small and self-contained.** Each should match a single
  subfield and bind one value; large optionals re-multiply intermediate results.

- **Guard minted URIs so empty nodes aren't emitted.** Build a per-row URI only
  when its inputs are bound, so CONSTRUCT drops the whole block instead of
  writing a typed node with nothing in it. In `marc.rq`, a control field has no
  subfields, so `?sfslot` and everything made from it are unbound.

## Reading subfield order

`fx:anySlot` hides a member's position, but some MARC fields mean something
only in order. A 260/264 like `$a Ostfildern : $b Hatje Cantz ; $a Edmonton :
$b Art Gallery of Alberta` pairs each `$b` publisher with the `$a` place
before it (#21, #196). The position is the number in the slot predicate
(`rdf:_3` → 3). `marc.rq` copies it as `m:position`, so a rule only has to compare two
numbers, as `rule:publication-marc` does. In a query over the XML, read it like this:

```sparql
SERVICE <x-sparql-anything:> {           # the per-record read
  fxe:properties fxe:location ?file ; fxe:media-type "application/xml" .
  ...
  ?df fx:anySlot ?sf .                    # 1. reach the subfield with fx:anySlot
  ?sf xyz:code ?code ; rdf:_1 ?v .
  ?df ?slot ?sf .                         # 2. then read its slot: both ends bound
}
BIND(fx:cardinal(?slot) AS ?pos)          # 3. OUTSIDE the SERVICE
```

Verified on three co-published records: positions 1-5 come out in field
order, and `fx:cardinal(?slot)` equals `xsd:integer(STRAFTER(STR(?slot),
"#_"))`. Three placements break it, and all fail the same way: SPARQL-Anything
resolves the inner `fxe:location` to `fx:Root` and the query dies with
`TriplifierHTTPException ... 404 Not Found http://sparql.xyz/facade-x/ns/Root`:

- **an unanchored `?df ?slot ?sf`**, with no `fx:anySlot` binding `?sf` first;
- **`BIND(fx:cardinal(?slot))` inside the `SERVICE`**. Move it out; the
  binding of `?slot` survives the `SERVICE` boundary;
- **a `BIND` as the last thing in the per-record `SERVICE`**, even a plain
  `REPLACE`. The same `BIND` works with an `OPTIONAL` after it, so removing that
  `OPTIONAL` is enough to break a query. Move the `BIND` out.

The order also matters when aggregating: `GROUP_CONCAT` does not guarantee its
input order, so two parallel concatenations (all places, all publishers) can't
be relied on to line up. Carry `?pos` and pair or order explicitly.

### Order-dependent logic belongs inside the per-record `SERVICE`

Anything that compares one subfield's position with another's (for example "is
there a `$b` between these two `$a`s?") is a self-join. Outside the `SERVICE`
it would mean reading the MARC twice, since Jena re-evaluates a `SERVICE`
everywhere it appears. **Inside** the per-record `SERVICE` it is a join over
one record's few hundred triples, and these all work there:

- the position as `xsd:integer(STRAFTER(STR(?slot), "#_"))`. Only the
  `fx:cardinal` *function* fails inside a `SERVICE`; plain string functions on
  `?slot` are fine;
- a sub-`SELECT` with `COUNT`/`SAMPLE` and `GROUP BY`, evaluated per record;
- nested `FILTER NOT EXISTS` / `EXISTS` over the same field's other subfields.

`publications.rq` (#196) used all three to number the place/publisher groups of every
260/264. The test ran twice (once per subfield, and once to count the record's groups), and
the whole query went from **30 s to 47 s**. `rule:publication-marc` does the same over the
copy, where each position is a plain number (`m:position`), in about 1 s. So prefer a rule
for this, and keep `marc.rq` to copying.

To concatenate in position order, project the position out of the `SERVICE`,
wrap the read in `{ SELECT * WHERE { SERVICE … } ORDER BY ?pos }`, and
aggregate over that. Jena's `GROUP_CONCAT` keeps its input order, though the
spec doesn't promise it.

## A variable `fxe:location` must come from an enclosing SERVICE

The per-record read works because the outer folder-listing `SERVICE` binds
`?file` and the inner `SERVICE` is evaluated per binding. A location bound
any other way is **silently ignored**: the read returns no rows and no error.

```sparql
# DON'T: returns nothing
VALUES ?csv_file { "sources/artists-books.csv" "sources/reference-works.csv" }
SERVICE <x-sparql-anything:> { fxe:properties fxe:location ?csv_file . ... }

# (a BIND("..." AS ?csv_file) before the SERVICE fails the same way)

# DO: bind it from an enclosing SERVICE, e.g. an inline CSV
SERVICE <x-sparql-anything:> {
  fxe:properties
    fxe:content "track,csv\nitem,sources/artists-books.csv\nreference,sources/reference-works.csv\n" ;
    fxe:media-type "text/csv" ;
    fxe:csv.headers "true" .
  ?t xyz:track ?track ; xyz:csv ?csv_file .
  SERVICE <x-sparql-anything:> { fxe:properties fxe:location ?csv_file . ... }
}
```

`queries/marc.rq` reads both tracks this way: an inline track table, with each track's
MARC folder listing nested inside it, and the per-record read nested one level further.
`queries/tables.rq` takes its table list from a file, which the Makefile names
(`-v tables=queries/tables.csv`), and nests the read of each table inside that.

## Reading the per-record MARC directory (#81)

The MARC is a per-record directory (`*-marc/`, one `<key>.xml` per record),
read with a **nested** pattern: an outer `SERVICE` pointed at the folder lists
its files (`fxe:archive.matches` + `?folder fx:anySlot ?file` — the option keeps
its archive-era name but filters folder listings too) and an inner
`SERVICE <x-sparql-anything:>` triplifies one file (`fxe:location ?file` +
`fxe:media-type "application/xml"`). The join key is read from each record's
`999 $a`, **not** the filename; `fx:anySlot` still governs the per-record
traversal.

The records used to be committed as a zip and read with the Archive triplifier
(`fx:from-archive`); switching to the folder gave byte-identical graphs and was
marginally faster (`artists-books.rq` 46 s → 40 s, `reference-works.rq` 3 s →
2 s on 5,716 records).

Each record is triplified **once** and joined afterward, so this was at worst a wash
versus the old single-file read — and for `reference-works.rq` it was a large win
(~35 s → ~2 s). Why: that query's MARC read was *not* wrapped in an aggregating
sub-SELECT, so ARQ pushed the CSV-bound `?canonical_key` into the SERVICE and
re-triplified the **whole** collection once per key. A `SERVICE` that shares a variable with
something bound outside it can be evaluated again for each value.

Three gotchas:

- **`fxe:archive.matches` must match the whole path**, not just the filename.
  `".*\\.xml"` works for every file, but to select a few records for a test,
  write `".*(Y2MQKHFR|WXYMV79K)\\.xml"`. Without the leading `.*` the regex
  matches nothing, and the query returns an empty result without complaint.
- **Silence Log4j.** SPARQL-Anything's Log4j StatusLogger can print onto
  stdout (first seen with the archive triplifier), corrupting the Turtle. The recipes pass
  `-Dlog4j2.statusLoggerLevel=OFF`.
- **A nested inner SERVICE that matches nothing still leaves the outer row.** So
  a record with (say) no `100 $a` yields a row with `?canonical_key` bound but the
  creator vars unbound — the old single-file read dropped it because the match was
  a required pattern in the same SERVICE. Guard any minted URI on `BOUND(...)` of
  the value it depends on, or a nameless/empty node leaks.

## In the rules, an annotation is slow to find from one end

The rules, and any query over the provenance, look up annotations with
`?note rdf:reifies <<( ?work ?p ?o )>>`. Jena finds one quickly only if it knows all three
terms. If not, it goes through every annotation, and may do that again for each row:

| Rule | Slow | Fast | What changed |
|---|---:|---:|---|
| `rule:worldcat-page` | 19 s | 0.1 s | matched `?work bf:identifiedBy ?identifier` first |
| `rule:language-zotero` | 14 s | 0.6 s | stopped asking which field gave a language, and left that to the layers |

So match the triple itself first, and then ask for its annotation:

```sparql
?work bf:identifiedBy ?identifier .
?from rdf:reifies <<( ?work bf:identifiedBy ?identifier )>> ; prov:wasDerivedFrom ?field .
```

The time grows with the provenance, and a fixture is too small to show it. The runner prints
the time that each rule took, so read that after a run on everything.

Loading is the other cost: `arq` takes about 18 s to load the whole MARC copy. If a query
needs a few fields, pick them out first, as `tools/staged-build/extract_fields.py` does for
the headings (3 s, and then 5 s for each query).

## Quick checklist before committing a change to one of these queries

1. Did I add any `?s ?var ?o` to walk Facade-X members? Replace with `fx:anySlot`.
   (Reading `?df ?slot ?sf` *after* `fx:anySlot` has bound both ends is fine.
   See [Reading subfield order](#reading-subfield-order), and keep
   `fx:cardinal` outside the `SERVICE`.)
2. Can any pattern multiply rows (repeated subfields, a `VALUES` join on a shared
   var)? Aggregate it away or join on a private key. Conversely, am I joining two
   *required* sources with `FILTER(?a = ?b)` on private keys? Share one variable
   instead, or ARQ cross-products them.
3. Does a `FILTER` share a group with an `OPTIONAL`? Then it runs *after* that
   optional. Wrap the required patterns it prunes in their own `{ … }`.
4. Does a `SERVICE` take its `fxe:location` from a variable? It must be bound
   by an enclosing `SERVICE`, not by `VALUES` or `BIND`, or the read silently
   returns nothing.
5. `time` the rebuild (`make graph/source/marc.nt`). It should take about a
   minute, with its check. If it takes longer, run with `-e` and look for variable-predicate triples
   in the BGP, and at the `BGP`-execution counts for an over-fed `OPTIONAL`.
