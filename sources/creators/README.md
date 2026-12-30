# Creator authority (issue #170)

One `bf:Agent` per real person or body, shared by the books and the reference
works. `rules/contributions.ttl` and `rules/agents.ttl` turn the result into RDF.

## Why

The construct queries used to decide a creator's identity **one MARC field at a
time**: the field's VIAF/ISNI (`$1`), else `ab:creator/<LC id>` (`$0`), else a
slug of `$a`. How well a heading is controlled depends on *which catalogue the
record came from*, not on who the person is, so the same heading
(`100 $a Drucker, Johanna, $d 1952-`) arrived three ways: UNC's record carried
`$0` and `$1` (VIAF agent), Clark's only `$0` (LC-id agent), Harvard's and LC's
neither (slug agent). The synthesized eHive/UW records never carry `$0`/`$1`, so
every creator there landed on the slug path. Across both graphs, 762 names were
spread over 1,774 agent URIs.

## Pipeline

Same *mine → curate → build* shape as `construction/` and `subjects/`.
Regenerate with `make -C sources <target>` (GNU Make ≥ 4.3).

| File | Made by | What |
|---|---|---|
| `occurrences.csv` | `mine.py` | Every 100/110/111/700/710/711 field of both MARC directories, except those with a `$5` (one institution's copy: signer, inscriber, former owner, donor, its named collection; #145): source (`book`/`reference`), canonical key, tag, the field's `position` in its record (#184, see *Join mechanics*), the `$a` with trailing punctuation stripped (`name`), full heading, dates, and its LC id / VIAF / ISNI / GND / WorldCat Entity ids. `work` marks a name/title field (`$t`, #32): `contained` for ind2 2 (the record contains the work, and its creator is credited on the record), `related` otherwise (the creator made only the related work, and is credited on it, not on the record). |
| `zotero-creators.csv` | `mine.py` | The structured Zotero creators (last, first, single-field mode, creator type) of every canonical artists' book, or those of its `creators` row in `../zotero/corrections.csv` (#217). |
| `lc-viaf.csv` | `reconcile.py` | **Frozen** id.loc.gov lookup per LC id: VIAF, ISNI, authorized label, and the successor of a deprecated id. External and resumable, like the MARC harvest; committed. |
| `wikidata.csv` | `wikidata.py` | **Frozen** Wikidata Query Service lookup (#187): every LC id (`wdt:P244`), VIAF (`P214`), ISNI (`P213`) and GND id (`P227`) above, as `property,id,qid`. Keyed by id, not by agent, so it holds when the clustering changes. External; committed. |
| `decisions.csv` | a person | Hand overrides (below). Not generated. |
| `authority.csv` | `build.py` | One row per resolved agent: key, URI, label, ids, work/occurrence counts, every heading seen. For reading and review. |
| `agents.csv` | `build.py` | **The join table that the rules read**: `(source, canonicalKey, tag, position) → agentKey, agentUri, label` (with `name` for reading), plus `tag = zotero` rows for the fallback. `matchedBy` and `decisions` say [how the agent was chosen](#how-each-agent-was-chosen). |
| `review.csv` | `build.py` | What the rules declined to decide. |
| `wikidata-candidates.csv` | `wikidata_crosscheck.py` | QIDs from the #2 reconciliation that the id lookup misses or contradicts, for review (see *Wikidata*). |

`mine.py` reads the MARC directories, `zotero.sqlite` and `artists-books.csv`,
none of which is a make prerequisite (as for the other mining targets), so after
a re-harvest or re-dedup rerun with `make -C sources -B creators/occurrences.csv`.

## Clustering rules (`build.py`)

Union-find over field occurrences:

1. **Identifiers.** Occurrences sharing an LC id, VIAF, ISNI, GND id or WorldCat
   Entity are one agent, and ids in one field link each other. `lc-viaf.csv`
   adds each LC id's VIAF/ISNI and maps a deprecated LC id to its successor.
   A **name/title field** (one with `$t`) contributes no ids: its `$0`/`$1`
   identify the *work*, and reading them as the person's split Cendrars, Paz
   and Perrault across several LC ids.
2. **Same dated heading.** Personal names with the same name *and* the same
   birth year (`Drucker, Johanna, 1952-` / `…, 1952-2030`) are one agent;
   corporate and meeting names with the same full heading likewise. A merge that
   would put two different LC ids in one agent is refused and reported
   (`conflicting-ids`); the group's id-less part is still pooled.
3. **Name joins**, for agents still without an LC/VIAF/ISNI anchor (a GND id
   alone can't contradict an LC one, so GND-only agents count as unanchored):
   - a *dated* one joins the single anchored agent of that name whose birth
     year doesn't contradict it;
   - then every *undated* one of that name is pooled and joins the single other
     agent carrying the name.
   Several candidates → `review.csv`, and it stays a local agent of its own.
   None → it stays local too, and if its name may be another form of an
   anchored agent's, `review.csv` says so (`possible-variant`, below).

Name keys drop accents, case, punctuation and spacing, so `Di Palma`/`DiPalma`
and `Van Abbe-Museum`/`Van Abbemuseum` meet; the letters must still agree.
A personal heading first loses any relator terms a cataloguer left at its end
instead of in `$e` (#180). The 33 such headings all came from the UW-Madison
records that we synthesize, and `marc_harvest.py` now puts their roles in `$e`
itself, with the same `split_roles` (#245), so this is for later harvests: `Chen, Julie, artist`, `Bytheriver, Marylee author`,
`Xu, Bing, 1955- author` cluster as `Chen, Julie`, `Bytheriver, Marylee` and
`Xu, Bing, 1955-`. The dates are read only after that, and the label too comes
from the stripped heading. The terms are a closed list, built in `build.py`
from the relator table `sources/relators.csv`, less its terms with a comma in
them and the few that are no person's own role (`ROLE_EXCLUDED`: collector,
distributor, honouree, host institution, issuing body, sponsor), plus a few
that no `$e` uses (`ROLE_EXTRAS`). A term added to the table is a role word
too unless it is excluded. Only the comma or space form is stripped, the space
form only in lower case, since a capitalized word after a space is more likely part of the name
(`Fisher, Mary Binder`). Further terms may follow after a comma, `and`, `&` or
`/`. A parenthesized qualifier such as `Wagner, Mark (Artist)` can be LC's own
authorized heading, where it tells namesakes apart, so it stays. Only an
inverted name is stripped (one with a comma before the role words), so `Peter
Koch, Printer`, an imprint's name entered direct, keeps its last word; a press
entered inverted in a 100 (`Koch, Peter, printer`) would lose it, and needs a
`distinct` decision if that joins it to the person. Corporate and meeting
headings are never stripped. The stripping touches only the keys
and the label, never `name`.

**URI**: VIAF (LC's current one when the agent has an LC id — VIAF renumbers
merged clusters, so a MARC `$1` can be stale), else ISNI, else
`ab:creator/<lcId>`, else `ab:creator/<slug of label>`. **Label**: LC's
authorized heading when the agent has an LC id, else its commonest controlled,
then dated, then any heading — exactly one `rdfs:label` per agent.

**Wikidata** (#187). An agent's QID is the one its ids find in
`wikidata.csv`: all its LC ids, VIAFs, ISNIs and GND ids, and the VIAF and
ISNI LC links each LC id to, less rejected ones. GND matters most for agents
from German (K10plus) records, which often carry nothing else: it gave 496
agents their only QID (Nan Goldin, Tacita Dean, Piero Manzoni). `authority.csv` names the ids that found it
(`wikidataMatchedOn`, e.g. `lc+viaf`), and every QID the agent's ids find,
each with the ids that found it (`wikidataFound`, `Q1 lc:n… viaf:…; Q2
isni:…`), which the review page shows. Two cases are left unlinked and go to
`review.csv`, because a wrong link would claim two people are one:
`wikidata-conflict`, an agent whose ids find several QIDs (an ISNI that is
another person's, Wikidata duplicates, the ISNI Gilbert & George share), and
`wikidata-shared`, a QID found for several agents (often one person split
between an LC agent and a local name variant: settle it with a `merge`).
Both name each agent by its `agentKey`, since two agents can share an LC id. GND
makes this a merge-candidate list, since a GND id anchors no name join (rule 3)
but Wikidata may hold it on the same item as an LC id: `Lisickij, Lazarʹ
Markovič` / `Lissitzky, El`, `General Idea` / `General Idea (Firm)`.
`rules/agents.ttl` gives the QID as `owl:sameAs` on the agent node, since both
name the person. An agent with none of these ids gets a QID only by decision.

`wikidata_crosscheck.py` compares the result with the QIDs reconciled for the
Zotero creators in #2 (`sources/zotero/all-creators-reconciled.csv`), tracing
each creator to an agent through the works it is credited on and the words of
its name. It writes `wikidata-candidates.csv`: `candidate` rows (the agent has
no QID) and `differs` rows (the agent has another). At #187, of 2,376
reconciled creators, 859 agreed, 585 were candidates, 8 differed and 832 found
no single agent. Copy a row worth keeping into `decisions.csv` as
`wikidata,<decisionKey>,<reconciledQid>`. An agent whose creators were
reconciled to several QIDs has one row per QID: keep one at most.

**Zotero fallback.** A book with no MARC creator field is credited from its
Zotero creators, matched by name key to an agent only when exactly one agent
carries the name. Unmatched Zotero names are not minted as new agents. Artist,
author and creator types become `bflc:PrimaryContribution` (the equivalent of a
1xx) so the site's cards credit them.

### How each agent was chosen

Each row of `agents.csv` says why its field has that agent, so that a doubtful
credit can be traced. `make why-credited KEY=…` shows it for one work.

`matchedBy` is the weakest link that was needed to join the field to what the
agent is named from. That is its LC, VIAF or ISNI id. For an agent with none, it
is the other fields with the heading that gives its label.

| `matchedBy` | what joined the field to its agent | MARC rows | Zotero rows |
|---|---|---|---|
| `identifier` | the field's own identifiers (rule 1) | 4,372 | |
| `heading` | also a shared dated, corporate or meeting heading (rule 2) | 1,788 | |
| `name` | also a name alone (rule 3, or the Zotero fallback) | 1,853 | 1,073 |
| `decision` | also a `merge` or `place` in `decisions.csv` | 17 | 12 |
| `new` | nothing: only this field has the heading that names the agent, which has no LC, VIAF or ISNI id | 3,132 | |

A field can have an identifier of its own and still say `name`. *Miller, John* in
CQXD8NXU has only a GND id, which doesn't lead to the LC id of its agent.

`decisions` gives the rows of `decisions.csv` that were used for this field, as
`action a b`, separated by `; `: the `merge` or `place` that joined it, and any
`reject` that took an identifier or dates from it. The actions that place no
field (`separate`, `label`, `prefer`, `wikidata`, `distinct`) aren't given. They
can still affect a row: a `prefer` changes which id the agent is named from.

## `decisions.csv`

```
action,a,b,note
merge,lc:n86821635,lc:nb2006019729,same person: LC duplicate
separate,name:phillipstom,,the undated "Phillips, Tom" is not resolvable
label,lc:n81067311,"Drucker, Johanna, 1952-",
distinct,lc:n2004085296,lc:n81017964,homonyms: Margaret Randall 1919- and 1936-
place,field:book:X27XZCGK:zotero:douglashelen,lc:nb2006019729,
wikidata,lc:n79007035,Q909,
```

- `merge a b` — union the agents holding keys `a` and `b`.
- `separate a` — exempt a `heading:` key from rule 2 (that dated or corporate
  heading is not merged by heading), or a `name:` key from rule 3 (that name
  is not joined by name; its dated headings still merge under rule 2). Any
  other kind of key is refused as `bad-decision-key`.
- `label a b` — set the preferred label of the agent holding `a` to `b`.
- `prefer lc:<id>` — make that id the LC id of the agent holding it, and so
  its URI (via LC's VIAF link) and label. This is for an agent holding several LC ids,
  such as a merged LC duplicate. Without it, the agent takes the id cited most,
  then a current record over a deprecated one, then one with a dated heading,
  then the alphabetically first id. Several `prefer` rows on one agent are
  reported as `conflicting-prefer`, and the same ranking picks among the
  preferred ids only.
- `reject lc:<id>` (or `viaf:`, `isni:`, `gnd:`) — that authority is another
  person's, though the MARC fields citing it credit an agent here: a
  cataloguer linked the wrong record (or an undifferentiated one). The id is
  taken out of every field that carries it before clustering, one id at a time,
  so a field's other ids are kept. It links no fields (rule 1), anchors no
  name join (rule 3), and is never the agent's LC id, URI or label. A rejected
  LC id takes the VIAF and ISNI that LC links it to with it. A field left with
  no authority of its own also loses the `$1` VIAF/ISNI that came with the
  wrong `$0`, and its dates, which the heading copied from that record. It is
  then an undated, uncontrolled name, so a later record that carries the other
  person's id or dated heading stays a separate agent. When every id an agent
  holds is rejected, it becomes a local `ab:creator/` agent with an undated
  label (Kirby, Michael: both LC records are actors). The rejected id still
  names its fields in other decisions, so a `merge` written against it keeps
  working. A `prefer` of a rejected id is reported as `conflicting-prefer`.
- `reject field:<source>:<canonicalKey>:<tag>:<name key>` — the same for one
  field's identifiers and dates, whatever they are. Use it for a field merged
  into an agent whose heading carries another person's dates but cites no id
  to reject ("Phillips, Tom, 1927-2005").
- `wikidata a Q…` — set the Wikidata QID of the agent holding `a`, overriding
  what its ids find, or settling a `wikidata-conflict`. An empty QID leaves the
  agent unlinked on purpose. In a `wikidata-shared` group, an agent with a
  decision keeps its QID and the others lose theirs, which settles the group
  and drops its review row. Decisions giving one QID to several agents are
  all kept but reported as `wikidata-decided-shared`, since `owl:sameAs` from
  each then says they are one person. Two `wikidata` rows that
  disagree on one agent are reported as `conflicting-wikidata`, and it is left
  unlinked.
- `distinct a b` — record that the agents holding `a` and `b` are different
  people. It changes no clustering, because the rules have already left them
  apart. It is written to `authority.csv`'s `distinctFrom` column, so that a
  settled name drops off the review page, and it is checked: if a merge ever
  puts the two keys in one agent, `review.csv` reports `distinct-conflict`.
- `place a b` — credit a Zotero-only book that the name join couldn't place
  (an `ambiguous-zotero` row) to the agent holding `b`. `a` is
  `field:book:<canonicalKey>:zotero:<name key>`, the key of that book's
  `zotero` row in `agents.csv`. An empty `b` leaves the book uncredited under
  that name on purpose. A `place` matching no Zotero-only credit is reported as
  `stale-decision`. Two `place` rows for one credit that disagree are reported
  as `conflicting-place`, and the credit stays unplaced.

Keys are typed: `lc:`, `viaf:`, `isni:`, `gnd:`, `name:<name key>`,
`heading:<heading key>` — copy them from `review.csv` — and
`field:<source>:<canonicalKey>:<tag>:<name key>`, which names one MARC field of
one work (`field:book:6IVGTYV7:700:kirbymichael`). A decision whose key no
longer exists is reported as `stale-decision`. An `lc:` key
can be a deprecated id that a field still cites: it names the same agent as its
successor (`replacedBy` in `lc-viaf.csv`).

A key held by several agents is refused and reported as
`ambiguous-decision-key`. This matters most for a `name:` key, because a name
that is split is exactly what review.csv flags. A `merge` on it would otherwise
union whichever occurrence happened to come last. To place one credit of a
split name, use its `field:` key.

### Possible variants

Rule 3 compares only agents with the *same* name key, so one person catalogued
under two forms of a name (`Ruscha, Ed, 1937-` / `Ruscha, Edward`) used to stay
split without any report (#180). `build.py` now writes a `possible-variant`
row for each local personal agent and anchored agent that share a surname,
where one forename is a prefix of the other (`Ed`/`Edward`, `F.`/`François`,
`Mark`/`Mark (Artist)`) and the birth years don't contradict each other. The
row's key names the local agent, by its `name:` key when no other agent holds
it, else by a `field:` key. The detail gives the anchored agent's `lc:` (or
`viaf:`/`isni:`) key. Settle a pair with `merge,<key>,lc:<id>` when they are
one person, or `distinct,<key>,lc:<id>` when they are not. Either way, the pair
stops being reported. Corporate names aren't compared, and nor are two anchored
agents. The pairs are on the review page too (below).

### The review page

The names still split over several agents are reviewed on a shared page. Its
case list, `cases.json`, is generated by `review_cases.py` from this directory's
CSVs, the canonical lists and the MARC records. A reviewer's verdict on the page
becomes rows here: a `merge` for each "same person", a `distinct` for each pair
judged different, and a `place` for each Zotero-only book. A name leaves the
page once it is settled. A merge settles it by leaving one agent, and so do
`distinct` rows covering every remaining pair of its agents, as long as no
Zotero credit of the name is still unplaced. "Can't tell" writes no row, so
that name stays on the page.

The page also carries the `possible-variant` pairs from `review.csv` (#243),
labelled "possible name variant", since their names differ on purpose. Each
pair is one case, `variant-<agentKey>`, the anchored record first and the
local one last. A local agent with several anchored candidates gets one case
per candidate, `variant-<agentKey>--<anchoredKey>`, so a verdict never compares
two authority records with each other. They are answered like a name's, so
"same person" writes a `merge` and "different" a `distinct`, and either makes
`build.py` stop reporting the pair, which takes it off the page. A local agent
that is already in a name case is left out until that case is settled, so it
isn't asked about twice. A row whose key is empty (no `name:` or `field:` key
names the agent alone) is matched to the agent by its label; rows that still
can't be matched are counted as skipped in the script's summary line.

The page also carries the Wikidata cases from `review.csv` (#187), with the
ids that found each QID:

- **One Wikidata item, several records** (`wikidata-shared`). The records are
  answered like a name's. If they are one person, the verdict is a `merge`
  and the merged agent finds the QID by itself. If they are several, the
  reviewer also picks the record that keeps the QID, which becomes a
  `wikidata` row (or "none of them", an empty-QID `wikidata` row for each
  person and for each record left at "Can't tell"),
  next to the `distinct` rows.
- **One record, several Wikidata items** (`wikidata-conflict`). The reviewer
  picks the item that is this person, or none, as one `wikidata` row.

Either case leaves the page when `build.py` stops reporting it.

```sh
python3 sources/creators/review_cases.py --out cases.json   # after make creators/agents.csv
```

Each record in `cases.json` carries its `decisionKey`: its `lc:`, `viaf:` or
`isni:` key, else the `field:` key of one of its MARC fields. Each Zotero-only
book carries its `placeKey`. The page saves both with the verdict, so
`pull_verdicts.py` reads a verdict against the records it was made on, even
after later merges have changed the case:

```sh
python3 sources/creators/pull_verdicts.py <saved verdicts folder>
make -C sources -B creators/agents.csv
```

The rows it writes carry the note prefix `[review-page <case>]`. A pull
replaces the rows of each case it has a verdict file for and keeps the rest,
so a partial folder loses nothing; an empty one is refused. To withdraw a
case's rows, delete them by hand. Rows without the prefix are never touched. An unsure verdict
writes nothing and has its note printed. A merge of two LC records keeps the
id described under `prefer` above. Check the merged agent's URI, and add a
`prefer` row if it kept the record you would report to NACO as the duplicate.
When the reviewer's note says a record is a different person ("Record 2 LC is
the wrong person"), the verdict is still "same person", because the credits
are one person's. Add a `reject` row for that LC id instead, so its VIAF
doesn't become the agent's URI either. Likewise, when a merged field carries
another person's GND id or dates (the 1936- Jan Voss), reject that id, or the
field. These hand rows carry no
`[review-page …]` prefix, so a later pull leaves them alone.

## Join mechanics

`rules/contributions.ttl` finds the MARC field of a row of `agents.csv` by its
`position`: the field's IRI in the copy of the MARC is
`marc/<source>/<canonicalKey>/<position>`. `rules/related-works.ttl` does the
same for the creator of a related work. `position` is the field's place among its
record's child elements, counted from 1 with the leader and control fields
included and whitespace ignored: `mine.py` counts it with `enumerate(record, 1)`,
and `queries/marc.rq` takes it from the field's `rdf:_N` slot under the record. The
two were checked equal on every creator field of both directories (#184).
Joining on position rather than on the cleaned `$a` means no name cleanup has to
be copied between Python and SPARQL, and two same-tag fields that share `$a` but differ in
`$b` (`Scripps College` / `Scripps College. Press`) each get their own agent;
the old name join gave both fields both agents, and so crossed their roles.
The positions change whenever a record is re-harvested, so `occurrences.csv`
and `agents.csv` must be rebuilt with it. Skipping that is now worse than it
was: a stale name used to fail to join and drop the credit, but a stale
position can land on another field with the same tag and credit the wrong
agent, with no error. Two things guard against it. In `sources/Makefile`,
`occurrences.csv` depends on every record file, so `make -C sources
creators/agents.csv` reruns the mine after a re-harvest. And the top-level
build runs `check_positions.py` before it runs the rules: it re-mines
the records (~2 s) and fails if the `(source, canonicalKey, tag, position,
name)` rows in `agents.csv` differ from what the records give now.

## Results (at #170)

| | before | after |
|---|---|---|
| agents (both graphs) | 7,251 | 6,274 |
| names split over several agents | 762 over 1,774 URIs | 18 over 40 |
| works with any creator | 5,818 | 6,737 |
| works with a primary creator | 5,234 | 6,137 |
| Johanna Drucker | 3 agents (41 books, 6 refs) | 1 agent, 67 books, 6 refs |

The residue is mostly pairs of *distinct* LC records with one name (homonyms
such as Margaret Randall 1919-/1936-, or LC duplicates such as Helen Douglas
`n86821635`/`nb2006019729`) — for `decisions.csv`, not for a rule.

### One person, several names (at #180)

The figures above count one name key spread over several agents. They miss a
person whose headings give *different* name keys, which #180 measured:

| | before | after |
|---|---|---|
| agents | 6,214 | 6,183 |
| headings with a role word stuck on (`, artist`, ` author`) split from their agent | 30 (29 names) | 0 (stripped, joined) |
| name-variant pairs (local vs anchored) reported | 0 | 26 `possible-variant` rows |

Ruscha (`Ruscha, Ed, 1937-`, 7 works) was merged by hand into `n50022260`.
