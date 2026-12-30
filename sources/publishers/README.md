# Publisher authority (issue #197)

One `bf:Agent` per press, behind the publication statements' publisher
literals, so that a reader can go from a book to its publisher and see
everything that publisher issued.

## What it adds

`rules/publications.ttl` gives every publication group (#196) its publisher
as catalogued, a `bflc:simpleAgent` literal. That stays as it is, the display
form. This track **adds** a `bf:agent` to each publication whose publisher it
can resolve:

```turtle
work:KEY/publication a bf:Publication ;
    bflc:simpleAgent "Visual Studies Workshop Press" ;      # as catalogued
    bf:agent <http://viaf.org/viaf/147691095> .             # the press
<http://viaf.org/viaf/147691095> a bf:Agent ;
    rdfs:label "Visual Studies Workshop" ;
    ab:agentKey "n83192881" ;
    owl:sameAs wd:Q18159081 .
```

The agent is one of three kinds:

- a **creator agent** from `sources/creators/agents.csv`, when the press is
  also credited in a 710 (or a 110, or by Zotero) or the publisher is the
  book's own artist. It keeps exactly the URI, label, key and QID the creator
  authority gives it, so the press is one node whether it is credited as a
  contributor or as the publisher;
- a **Wikidata entity** (`http://www.wikidata.org/entity/Q…`), for a press
  reconciled there;
- a minted **`ab:publisher/<slug>`** for the rest. Most small presses have no
  Wikidata item.

The agents feed the publisher pages (`web/queries/publishers.rq`,
`/publisher/<agentKey>/`) and the publisher links on the book and reference
pages.

## Pipeline

The same *mine → reconcile → decide → build* shape as `../creators/`.
Regenerate with `make -C sources <target>` (GNU Make ≥ 4.3).

| File | Made by | What |
|---|---|---|
| `occurrences.csv` | `mine.py` | Every publisher credit: `source` (`book`/`reference`), `canonicalKey`, publication `group` (1 for `/publication`, n for `/publication/n`, and d1, dn for `/distribution`, `/distribution/n`), the name's `position` in its literal, and the `name`. |
| `wikidata.csv` | `wikidata.py` | **Frozen** Wikidata candidates for the cluster labels: `search,qid,label,classes,human`. External; committed. |
| `decisions.csv` | a person | Hand merges, moves, agents, QIDs and labels (below). Not generated. |
| `publishers.csv` | `build.py` | **The join table `rules/publishers.ttl` reads**: one row per credit and agent, `(source, canonicalKey, group, position, name) → agentKey, agentUri, label, wikidata, basis`, plus `perName` (every name of the group has an agent of its own, read as `ab:agentPerName`) and `cluster` (the cluster the credit was pooled in, for review). A credit with no agent has the agent columns empty. |
| `authority.csv` | `build.py` | One row per cluster, with its agent, basis, work and credit counts, and every variant seen. For reading and review. |
| `review.csv` | `build.py` | What the rules declined to decide. |

### Distributors

A distributor (`bf:Distribution`, #199) is resolved exactly as a publisher is, so a press that
publishes some books and distributes others is one agent. Its credits have a `group` that
starts with `d`, in the `field:` keys too (`field:book:ALZLVYLR:d1:1`). Its publisher
page lists what it published and what it distributed apart.

### Mining from the graph

`mine.py` reads the credits back out of `graph/publications.ttl` with `arq`,
rather than from the MARC. The names are then exactly the strings
`rules/publications.ttl` gives, after its cleanup (#194) and its choice between MARC
and Zotero (#193's year guard included), and no cleanup is copied between
SPARQL and Python. A literal naming several publishers (`"; "`-joined by
`rule:publisher-name-marc` for a group with several `$b`, or a Zotero
`"Brooklyn Museum of Art ; Pratt Institute"`) is split on `;`.

That is also why `rules/publishers.ttl` is in the second run of the rules, and
`publishers.csv` in `queries/enrich-tables.csv`: the table is made from a graph that the
first run writes, so that run can't read it.

Build `graph/publications.ttl` first (top-level `make graph/publications.ttl`).
After it changes, rebuild with
`make -C sources publishers-rebuild`.
The top-level build runs `mine.py --check` before that second run. It
fails if `publishers.csv` no longer has exactly the graph's credits, or names
a creator agent with a URI, key or label `agents.csv` no longer gives it.
A stale table would otherwise drop new credits silently, or give a relabelled
agent two labels.

## Rules (`build.py`)

Each credit is resolved in this order.

1. **Decisions** naming the credit itself (`field:` keys, below).
2. **Self-publishing.** A credit that names the work's maker rather than a
   press ("The Author", "the artist", "L'auteur", "Selbstverlag",
   "Privately printed", "Eigen uitgave") takes the work's **primary**
   creators: its 1xx agent, or its Zotero artists and authors, or its only
   creator. With none, it gets no agent and a `self-unresolved` row. These are
   mostly books whose MARC has only 7xx credits, or whose Zotero artist the
   creator authority couldn't place.
3. **No name.** A credit with nothing to match on (`?`) gets no agent.
4. **Too generic.** A name that is only a kind of institution ("The Museum",
   "Das Museum", "The Gallery", "Kunstverein", "Städtisches Museum") names a
   different museum on every work. It is not pooled. On a work whose own
   creator it matches it takes that creator; otherwise it gets no agent and a
   `too-generic` row.
5. Everything else is **clustered** by match key, joined by `merge`
   decisions.

The **match key** drops case, accents, punctuation, a leading article, the
words that say what a press did (`printed at`, `published by`, `press of
the`, `in association with`), a role tail (`, publisher`, `printer &
publisher`), and generic imprint words (`press`, `editions`, `ediciones`,
`verlag`, `publishing`, `books`, `inc`, `ltd` … and `and`/`of`/`the`). The rest
is run together: `Coracle` / `Coracle Press`, `Printed Matter, Inc.` /
`Printed Matter`, `Edition Hansjörg Mayer` / `Hansjörg Mayer`, `onestar press`
/ `Onestar Press`, `Visual Studies Workshop Press` / `Press of the Visual
Studies Workshop`. A name made only of generic words keeps them all.

A cluster's agent is then, in order:

1. a cluster-level `agent` decision;
2. a **creator of its own works**: the agents credited on the cluster's works
   whose name is the credit's, compared by match key (a corporate name, its
   parenthesized qualifier dropped: `SusanHensel (Firm)` = `SusanHensel`) or
   as a person (`S. McCarney` = `McCarney, Scott`, `Robin Price, publisher` =
   `Price, Robin, 1962-`: every word of the credit is one of the person's, or
   an initial of one, and the surname is there in full). The agent matched on
   the most works wins. Several candidates are reported as
   `several-creator-agents`: often one press split in the creator authority
   (LC's `Visual Studies Workshop` and `Visual Studies Workshop. Press`, a local
   `Museum of Modern Art` beside LC's), worth a creator `merge`. If the
   candidates are **different people** (`K. Smith`: Keith A. Smith on one
   work, Kiki Smith on another), each credit takes its own work's person, and
   only the unmatched credits go on (`several-people`);
3. a **corporate creator agent of the same match key** anywhere in the corpus
   (a press credited in a 710 on other books);
4. a `wikidata` decision, else a **Wikidata** match (below);
5. a minted `ab:publisher/<slug of the label>`. The slug gets a `-publisher`
   suffix if a creator agent already has that key.

A QID that is also a creator agent's (its `owl:sameAs`) gives that creator
agent instead of a second node (`wikidata-creator`). Clusters reconciled to one
QID are one agent, labelled as the largest is (`wikidata-shared`).

**Label**: a creator agent keeps its own. Otherwise it is the cluster's
commonest variant, preferring one without a `?`, not all capitals, and not
starting with "printed at" or the like. A `label` decision overrides it.

### Wikidata (`wikidata.py`)

Every minted cluster's label is searched with CirrusSearch's `inlabel:`, which
covers the labels and aliases of every language. A candidate is kept when one
of its labels or aliases has the cluster's match key, and when it is an
instance (`wdt:P31/wdt:P279*`) of a kind of publisher:

- `publisher`: publishing house, book publisher, small press, private press,
  imprint, university press, printery, periodical;
- `institution`: museum, art gallery, artist-run space, art institution,
  artist cooperative, art academy, educational institution, library, cultural
  institution.

"Organization" alone is not enough, since Wikidata's subclass tree makes nearly
anything one (bands, albums, even templates).

`build.py` accepts a cluster's candidate when it is the only one and not a
person. Otherwise it reports one of these:

- `wikidata-several`: more than one candidate (`Argo`, `Biblioteca Nacional`,
  or a Wikidata duplicate);
- `wikidata-short`: a key under five letters (`ADD`);
- `wikidata-one-word`: a single word found only as an institution, not as a
  publisher. `Brown`, `Oxford` and `Colby` are as often a surname or a place
  as a university;
- `wikidata-other`: the only candidates are people.

Settle a row with a `wikidata` decision.

The search runs inside the Wikidata Query Service through its `wikibase:mwapi`
service, 20 labels a query. Calling the search API directly was throttled to
about one request a minute. Two things keep the responses small:
`wikibase:limit "once"` stops mwapi from following the API's continuation, and
a constant regex keeps only names containing one of the batch's words. A
filter that depends on the search variable made Blazegraph run the search
before it was bound. The file is keyed by search label, so it holds when the
clustering changes. The lookup is resumable: a label already in the file is
not searched again, so `make -C sources publishers-wikidata` (build, look up
the new labels, build) is the routine after a decision relabels or adds
clusters. `python3 sources/publishers/wikidata.py --refresh` redoes it all
(about 8 minutes).

## `decisions.csv`

```
action,a,b,note
merge,name:visualstudiesworshop,name:visualstudiesworkshop,typo
move,field:book:65Z6PHNR:1:1,name:islandcinemaresources name:visualstudiesworkshop,two co-publishers in one $b
label,name:islandcinemaresources,Island Cinema Resources,
agent,name:somepress,n12345678,
wikidata,name:appel,Q1179733,"De Appel, Amsterdam"
```

Keys are `name:<match key>`, naming a cluster (copy it from `authority.csv`'s
`clusterKey` or from `review.csv`; after a merge, any of its keys names it),
and `field:<source>:<canonicalKey>:<group>:<position>`, naming one credit.

- `merge a b`: one cluster.
- `move field:… name:x [name:y …]`: take the credit out of its cluster and put
  it in each cluster named, for a credit naming several publishers in one
  string ("Granary Books, in association with Visual Studies Workshop"), a
  typo or a press's distribution arm. A target needn't exist yet: a new key
  makes a cluster of its own, which a `label` decision can name. An empty `b`
  leaves the credit with no agent.
- `agent a <creator agentKey>`: resolve a cluster or a credit to that creator
  agent; an empty `b` resolves it to none.
- `wikidata name:… Q…`: set the cluster's QID, overriding the lookup. An empty
  QID says it has none, and the cluster is minted.
- `label name:… text`: the cluster's label (not for a creator agent's).
- `distinct name:… name:…`: two clusters judged different presses. It changes
  no agent; it only stops the review page offering the pair as a merge again
  (`authority.csv`'s `distinctFrom`). Naming two clusters already merged is a
  `conflicting-decision`.

A decision whose key no longer exists is reported as `stale-decision`.

### The review page

Decisions are made on a shared review page, *Publisher review*
(https://claude.ai/artifact/8YmsxAro1BPVCfBRJHMQNd, files `index.html` and
`cases.json`, verdicts in its `verdicts` collection). Its cases come in three
sections:

- **Review sheet**: every `review.csv` row a decision can settle. A cluster's
  Wikidata candidates, two clusters on one QID, a cluster matching several
  creator agents, and the single credits left without an agent (too generic,
  self-published with no primary creator, no name, a `several-people`
  credit matching nobody). A credit can also be given another publisher's
  name by typing it.
- **Wikidata checks**: every cluster `build.py` reconciled on a single search
  hit (basis `wikidata`), busiest first, to confirm, reject or correct.
- **Possible merges**: each minted cluster whose name is close to another
  cluster's: the same distinctive words, one set of words inside the other
  with a rare word among them, or a key one typo away. The reviewer says
  *Same press*, *Different* or *Can't tell* for each candidate.

`review_cases.py` writes `cases.json` from this directory's CSVs, the
canonical lists, the creator authority and `graph/publications.ttl` (for the
imprints). Each option carries the `decisions.csv` rows it stands for, and the
page saves them with the verdict, so a verdict is read as it was made, even
after later decisions have changed the case. A case leaves the page once
`build.py`'s output settles it: its review row is gone, its QID is a decision,
or its pairs are merged or `distinct`.

```sh
python3 sources/publishers/review_cases.py --out cases.json   # after build.py; republish with index.html
python3 sources/publishers/pull_verdicts.py <saved verdicts folder>
make -C sources publishers-rebuild
```

`pull_verdicts.py` takes a folder of `<case id>.json` files, one per verdict
document. It writes the picked option's rows. A typed publisher name becomes a
`move` of the credit to that name's match key, plus a `label` when no cluster
has the key yet. A typed QID becomes a `wikidata` row. A merge case becomes a
`merge` per *Same press* and a `distinct` per *Different*. The rows carry the
note prefix `[review-page <case>]`. A pull replaces the rows of each case it
has a verdict for and keeps every other row, hand-written ones included. An
unsure verdict writes nothing and has its note printed.

No answer is final. Each verdict keeps a copy of its case, so a case that has
left `cases.json` because its rows were applied (a merged pair is one
cluster) is still on the page, under *Only cases still to review* unticked.
Change its answer there, or withdraw it. The next pull rewrites or removes
the case's rows, and a withdrawn case comes back into `cases.json` at the
next `review_cases.py` run once the rebuild has unmerged it. When a reviewer says a
`several-creator-agents` case's creator records are one body, the pull prints
that as a follow-up: it is a merge in `sources/creators/decisions.csv`, which
the pull doesn't write.

## Results (at #197)

| | |
|---|---|
| publisher credits | 7,004 (6,833 on books, 171 on reference works) |
| with an agent | 6,936 |
| without one | 68: 38 too generic, 28 self-publishing with no creator, 2 with no name |
| agents | 3,382: 1,148 creator agents, 280 Wikidata entities, 1,954 minted |
| agents with a Wikidata QID | 600, carrying 2,329 credits (21 of them from creator `wikidata` decisions for LC-identified presses whose Wikidata item has no LC id) |
| Visual Studies Workshop | all 16 strings the graph has for it (the issue counted 17), one agent (LC `n83192881`, Q18159081), 343 works |
| Edition Hansjörg Mayer | 16 strings, one agent (LC `no95003755`), 57 works |
| publisher pages | 3,327 (the other 55 agents publish only reference works without a page of their own) |
