# Regenerates the committed source artifacts under sources/. Run from sources/
# (e.g. `make -C sources <target>`). Two tracks live in subdirs — zotero/ (the
# Zotero DB exports) and marc/ (the Z39.50 MARC harvest) — while the crosswalks
# that bridge them stay at this level.

# This file uses grouped targets (`a b &:`), which need GNU Make >= 4.3. macOS
# ships GNU Make 3.81 as /usr/bin/make, where `&:` silently degrades into
# independent rules sharing one recipe: the recipe then runs once per requested
# output instead of once for all of them (dedup.py twice, freeze_citations.py
# twice), losing exactly the atomicity the grouped target exists to provide, and
# a literal file named `&` becomes a target. Fail loudly rather than misbuild.
# Testing .FEATURES checks for the capability itself rather than parsing a
# version string. The top-level Makefile has no such requirement — the graph and
# site build fine with stock macOS make; only regenerating sources/ needs this.
# See issue #124.
ifeq ($(filter grouped-target,$(.FEATURES)),)
$(error GNU Make >= 4.3 required to regenerate sources/ (grouped targets); \
  this is GNU Make $(MAKE_VERSION). On macOS: `brew install make`, then use \
  `gmake -C sources <target>`)
endif

zotero/all-items.csv: zotero/items_export.sh zotero/items_export.sql
	./zotero/items_export.sh > $@

zotero/artists-books.csv: zotero/items_export.sh zotero/items_export.sql
	./zotero/items_export.sh "Artists' Books Collection" > $@

# (No reference-works export target: the canonical reference-works.csv is built by
# dedup.py straight from zotero.sqlite, so the "Reference resources" collection
# needs no intermediate CSV export.)

# Zotero "Cited:" notes normalized to well-formed XHTML for SPARQL-Anything
# (issue #53). freeze_citations.py reads these to build the frozen citations.ttl.
zotero/notes.xml: zotero/notes_export.sh zotero/notes_export.sql zotero/notes_export.py
	./zotero/notes_export.sh > $@

FUZZY := ../tools/fuzzy-match

# Cross-library dedup (issue #82). Collapses the same work
# catalogued across lib 1/2/3 into one canonical node (canonical key by
# precedence lib 3 > lib 2 > lib 1; see README.md "Canonical key scheme") and
# emits the authoritative artists'-book and reference-work lists plus two review
# CSVs, of the lib-1 fuzzy attaches and of the identifier check. Reads zotero/zotero.sqlite directly
# (no intermediate export CSVs) and runs in the shared fuzzy-match venv. Grouped
# target (&:) -- one recipe run produces all five files.
#
# artists-books-dedup-review.csv is GENERATED (overwritten on every run). The
# human review of those fuzzy attaches lives in a separate hand-owned overlay,
# artists-books-dedup-decisions.csv (same discipline as construction/decisions.csv
# and subjects/decisions.csv): keyed by lib1Key, edited by a person, NOT generated
# by make, so a re-run of the dedup never clobbers the decisions. It is a
# prerequisite because dedup.py reads it back to gate the fuzzy merge -- a lib-1
# key marked 'no' or 'unsure' is kept as its own canonical node instead of
# collapsing into its twin.
#
# A shared ISBN or OCLC number merges two records only when their titles agree
# too (#262): a wrong ISBN in Zotero is usually a sibling title from the same
# artist or press. artists-books-split-review.csv is GENERATED, one row per pair
# of clusters an identifier would have joined but the titles (or a decision)
# kept apart. The hand-owned overlay artists-books-split-decisions.csv, keyed by
# (keyA, keyB) source keys, says 'same' (merge after all) or 'no'/'unsure'
# (distinct). A 'no' also holds against sameAs and every other signal, so it is
# how to split any wrong merge, not only an identifier one.
# artists-books-dedup-warnings.csv is GENERATED too (#269): the decisions and sameAs
# links that the run didn't apply as they stand. It has only a header if there are none.
# artists-books-oclc-decisions.csv (hand-owned, #214) merges the books of a group
# marked 'same' into the one marked 'yes' in `keep`.
# cross-track-decisions.csv (hand-owned, #113) joins the two lists: a work that is
# both an artists' book and a reference work gets one key in both, and a reference
# work filed among the artists' books leaves that list.
# zotero/corrections.csv (hand-owned, #264) replaces wrong Zotero values (an
# ISBN that is another book's) as each record is read, since zotero.sqlite stays
# frozen as the historical record: sourceKey,field,was,value,note.
artists-books.csv reference-works.csv artists-books-dedup-review.csv \
		artists-books-split-review.csv artists-books-dedup-warnings.csv &: \
		$(FUZZY)/dedup.py $(FUZZY)/match.py artists-books-dedup-decisions.csv \
		artists-books-split-decisions.csv artists-books-oclc-decisions.csv \
		cross-track-decisions.csv \
		zotero/corrections.csv | $(FUZZY)/venv/bin/python
	$(FUZZY)/venv/bin/python $(FUZZY)/dedup.py \
		--db zotero/zotero.sqlite \
		--out-books artists-books.csv \
		--out-refs reference-works.csv \
		--review artists-books-dedup-review.csv \
		--decisions artists-books-dedup-decisions.csv \
		--split-review artists-books-split-review.csv \
		--warnings artists-books-dedup-warnings.csv \
		--books-marc marc/artists-books-marc \
		--refs-marc marc/reference-works-marc \
		--split-decisions artists-books-split-decisions.csv \
		--same-decisions artists-books-oclc-decisions.csv \
		--cross-decisions cross-track-decisions.csv \
		--corrections zotero/corrections.csv

# Frozen citations (issue #82, Phase 0, task 3). Reads the Zotero "Cited:" notes
# and emits one ab:Citation per (reference work, artist's book) against the
# canonical URIs from the two dedup lists above, capturing page numbers (#43/#44)
# from the note markup. Generated once, committed, and loaded into Fuseki as-is
# (no citations.rq); the review CSV surfaces the uncertain/unmatched paragraphs.
# The paragraph -> reference-work match reuses cite_match.py's matcher. artists-books.csv
# and reference-works.csv are committed inputs with their own target above, so they
# are read but not listed as prerequisites (a rebuild here doesn't re-run the dedup).
#
# citations-review.csv is GENERATED (overwritten on every run). The human review of
# those fuzzy matches lives in a separate hand-owned overlay, citations-decisions.csv
# (same discipline as artists-books-dedup-decisions.csv): keyed by (refKey, bookKey),
# edited by a person, NOT generated by make, so a re-run never clobbers the decisions.
# It is a prerequisite because freeze_citations.py reads it back to gate emission -- a
# citation marked 'no'/'unsure' is suppressed, one marked 'yes' blesses an uncertain match.
# Its imagePages column names pages that show the book where the note doesn't say so (#232).
citations.ttl citations-review.csv &: zotero/notes.xml citations-decisions.csv \
		$(FUZZY)/freeze_citations.py $(FUZZY)/cite_match.py | $(FUZZY)/venv/bin/python
	$(FUZZY)/venv/bin/python $(FUZZY)/freeze_citations.py \
		--notes zotero/notes.xml \
		--refs reference-works.csv \
		--books artists-books.csv \
		--out citations.ttl \
		--review citations-review.csv \
		--decisions citations-decisions.csv


# Shared-OCLC review sheet (issue #70). The dedup above doesn't merge on the
# OCLC number, which only arrives with the MARC harvest, so some works still
# mint several book nodes matching one catalogue record. oclc-groups.rq lists
# those sharing an OCLC number from the built graph; oclc_review.py adds those
# whose MARC is one catalogue's own record (same server and 001, #222), and
# each node's Zotero and MARC context.
#
# artists-books-oclc-review.csv is GENERATED (overwritten on every run). The
# decisions live in the hand-owned overlay artists-books-oclc-decisions.csv,
# keyed by (groupId, canonicalKey), NOT generated by make, and joined into the
# sheet read-only. Decision values and their meaning are in oclc_review.py.
#
# ../graph/works.ttl and ../graph/identifiers.ttl (built by the top-level make) and
# the MARC directory are read but deliberately NOT prerequisites, as for the mining
# targets below, so this never triggers a graph build or a re-harvest.
# After any of them changes, rerun with -B. Nothing reads the decisions back yet.
ARQ := ../tools/jena/bin/arq

artists-books-oclc-review.csv: $(FUZZY)/oclc-groups.rq $(FUZZY)/oclc_review.py $(FUZZY)/marc_oclc.py \
		artists-books-oclc-decisions.csv artists-books.csv | $(ARQ)
	$(ARQ) --data ../graph/works.ttl --data ../graph/identifiers.ttl \
		--query $(FUZZY)/oclc-groups.rq --results=TSV > $@.groups.tsv
	python3 $(FUZZY)/oclc_review.py --groups $@.groups.tsv \
		--books artists-books.csv --marc marc/artists-books-marc \
		--decisions artists-books-oclc-decisions.csv --out $@
	rm -f $@.groups.tsv

# Cross-track review sheet (issue #113): pairs of an artists' book and a
# reference work that may be one work, since dedup.py runs each list on its
# own. cross-track-review.csv is GENERATED; the decisions live in the
# hand-owned overlay cross-track-decisions.csv (both / reference / no /
# unsure, see cross_track_review.py), keyed by (abKey, rwKey). As above, the
# MARC directories are read but not prerequisites. dedup.py applies the
# decisions, so a pair decided both or reference is no longer on the sheet.
cross-track-review.csv: $(FUZZY)/cross_track_review.py $(FUZZY)/marc_oclc.py artists-books.csv \
		reference-works.csv citations-review.csv cross-track-decisions.csv
	python3 $(FUZZY)/cross_track_review.py --books artists-books.csv \
		--refs reference-works.csv --marc-books marc/artists-books-marc \
		--marc-refs marc/reference-works-marc --citations citations-review.csv \
		--decisions cross-track-decisions.csv --out $@

$(ARQ):
	$(MAKE) -s -C ../tools/jena

# Build the fuzzy-match venv on demand (order-only prerequisite above).
$(FUZZY)/venv/bin/python:
	$(MAKE) -C $(FUZZY)

# Harvest full MARC records from UNC's Z39.50 server for the items in a CSV.
# Resumable harvest state lives under marc/harvest/<csv-stem>/ (gitignored);
# only the committed marc/<stem>-marc/ directory is the build product. Requires the
# YAZ toolkit (yaz-client, yaz-marcdump), built on demand under tools/yaz-client/.
# Both the harvester script and the YAZ toolkit are order-only prerequisites
# (| ...) so editing marc_harvest.py or rebuilding the toolkit does not by
# itself trigger a re-harvest -- that hits an external server, so it only
# reruns when the source CSV changes.
YAZ := ../tools/yaz-client

# The MARC harvest emits a per-record directory (#81) -- one <key>.xml per
# record -- not one big <collection> file. It is committed as plain files so
# collaborators can read and diff individual records; ../queries/marc.rq reads
# it via nested Folder -> XML triplifiers. The target is the directory itself:
# the harvester builds it beside the old one and swaps it in, so its mtime moves
# on every successful write.
#
# Both canonical harvests read a deduped list at the sources/ root (canonicalKey
# column), not a per-library zotero/ export, so they get explicit rules that
# override the marc/%-marc pattern below.
#
# The canonical artists'-book harvest (issue #84). The ~1,340 already-harvested
# held books are NOT re-harvested: they are merged from the frozen, re-keyed
# marc/artists-books-held-marc.xml (a one-time artifact of marc/rekey_held.py, so
# an order-only prerequisite) via --premerged, and only the ~6,619 non-held books
# hit the Z39.50/SRU servers here.
# Apply the hand-kept reject lists (marc/*-rejected.csv, #261) to the committed
# record directories: delete the records they name, and any ISBN hit whose record
# doesn't carry the ISBN. It also splits subfields that a catalogue flattened into
# one (#276). It needs no harvest state, unlike a
# --combine rebuild. The reject lists are deliberately not prerequisites of the
# harvest targets, so editing one never triggers a re-harvest. Then re-mine
# everything read from the records, because the build fails on a stale row of
# agents.csv or of either occurrences.csv. A deleted record changes no other
# file's mtime, so the creators' miner is touched to force its re-mine. Not
# `$(MAKE) -B`: that also remakes order-only prerequisites, which re-downloads
# SPARQL-Anything ($(SA)) and reruns the id.loc.gov reconciliation
# (creators/lc-viaf.csv).
.PHONY: marc-prune
marc-prune: | marc/marc_harvest.py
	python3 marc/marc_harvest.py --csv artists-books.csv --out marc/artists-books-marc \
		--premerged marc/artists-books-held-marc.xml --prune
	python3 marc/marc_harvest.py --csv reference-works.csv --out marc/reference-works-marc --prune
	touch creators/mine.py
	$(MAKE) headings-rebuild creators/agents.csv

marc/artists-books-marc: artists-books.csv \
		| marc/artists-books-held-marc.xml marc/marc_harvest.py \
		  $(YAZ)/bin/yaz-client $(YAZ)/bin/zoomfetch
	python3 marc/marc_harvest.py --csv $< --out $@ \
		--premerged marc/artists-books-held-marc.xml

# The canonical reference-work harvest. Reads the deduped reference-works.csv (not
# the pre-dedup "Reference resources" collection), so each record is stamped with
# the canonical key -- keeping the directory to exactly the canonical works, with no
# losing-key duplicates. row_key() prefers canonicalKey, and the hand-supplied
# marc/reference-works-manual.xml (derived from the CSV stem) is
# merged for the items no reachable catalogue serves.
marc/reference-works-marc: reference-works.csv | marc/marc_harvest.py \
		$(YAZ)/bin/yaz-client $(YAZ)/bin/zoomfetch
	python3 marc/marc_harvest.py --csv $< --out $@

marc/%-marc: zotero/%.csv | marc/marc_harvest.py \
		$(YAZ)/bin/yaz-client $(YAZ)/bin/zoomfetch
	python3 marc/marc_harvest.py --csv $< --out $@

# Artstor asset ID -> JSTOR Forum SSID crosswalk (issue #9). Resolves the MARC
# 856 $u links, whose retired patron-side asset IDs still 301-redirect to
# jstor.org/stable/community.<SSID> -- the key that joins our catalogue records
# to Jstor_Artists__book_records.csv, and so to the cover images.
#
# Like the harvest, this hits an external server: the script is an order-only
# prerequisite, and the committed MARC directory is read but deliberately NOT a
# prerequisite, so a rebuild here never triggers a re-harvest. The run is
# resumable (already-resolved asset IDs are read back from the CSV and skipped),
# so it can be chunked with --limit.
artstor-ssid.csv: | marc/resolve_artstor.py
	python3 marc/resolve_artstor.py --archive marc/artists-books-marc --out $@

# SSID -> IIIF image identifiers (issue #9), the second half of the cover-image
# lookup. artstor-ssid.csv is read for its SSIDs but is deliberately NOT a
# prerequisite (same reasoning as above: a rebuild must never trigger a re-run
# of an external harvest), and neither file is a prerequisite of anything the
# pipeline builds -- ssid-media.csv is a frozen source, committed like
# citations.ttl. It resolves each SSID through the forum.jstor.org ->
# stor.artstor.org redirect chain, which is not bot-gated: ~3 requests per SSID
# at 2s => ~1h. Checkpointed after every record; rerun to resume, chunk with
# --limit. See sources/README.md "SSID -> IIIF images".
# NOTE (#168): forum.jstor.org has 403'd every SSID since 2026-11-20; this route
# appears to be gone. Use ssid-media-import below for new SSIDs.
ssid-media.csv: | marc/harvest_media.py
	python3 marc/harvest_media.py --ssids artstor-ssid.csv \
	  --export Jstor_Artists__book_records.csv --out $@

# Merge the hand-collected IIIF paths in ssid-iiif-links.csv (read off the
# www.jstor.org item pages, #168) into ssid-media.csv. Only SSIDs missing from
# ssid-media.csv are added; width/height come from the open info.json.
.PHONY: ssid-media-import
ssid-media-import: | marc/import_media.py
	python3 marc/import_media.py --links ssid-iiif-links.csv --ssids artstor-ssid.csv \
	  --export Jstor_Artists__book_records.csv --out ssid-media.csv

# SUPERSEDED by ssid-media.csv above; kept only because content-service is the
# sole known route to a record's second and later images. The endpoint is closed
# to automation and refuses scripted clients at the first lookup -- this target
# is not expected to produce anything. Do not wire it into a build.
ssid-iiif.csv: | marc/harvest_iiif.py
	python3 marc/harvest_iiif.py --ssids artstor-ssid.csv --out $@

# Build the YAZ toolkit on demand (order-only prerequisite above). The same
# make invocation produces yaz-marcdump and the zoomfetch driver (issue #85)
# alongside yaz-client.
$(YAZ)/bin/yaz-client $(YAZ)/bin/zoomfetch:
	$(MAKE) -C $(YAZ)

# --- Construction & production methods concept scheme (SKOS) ---------------
# construction-methods.ttl is a local SKOS vocabulary of the materials,
# processes, structures, enclosures and genre/form types named in the MARC
# records, categorized following the Book Arts Research Database glossary
# (https://researchbookart.uicb.uiowa.edu/glossary). It is built in three
# mined/curated steps:
#
#   1. construction/occurrences.csv -- every genre/technique/material heading in
#      the MARC (655 + 340 materials + 650, minus plain subjects), one row for
#      each field, with the concept cluster that it is in. The top-level Makefile
#      mines them, from its copy of the records, and its build fails if this table
#      doesn't match. So there is no rule for it here: after a MARC re-harvest, run
#      `make -C sources headings-rebuild`, which replaces it and remakes
#      everything below.
#   1b. construction/candidates.csv -- the same summed up, one row per cluster,
#      for human review.
#   2. construction/decisions.csv -- the hand-maintained curation: which of
#      those headings are construction/production methods, their preferred
#      label, and how variants group into one concept. Edited by a person; NOT
#      generated by make.
#   3. construction-methods.ttl -- the SKOS scheme, built from decisions.csv
#      joined to occurrences.csv (so every label variant + authority URI is
#      captured). Rebuild after editing decisions.csv with
#      `make -C sources construction-methods.ttl`.
#
# The queries read root-relative paths (sources/...), so their recipes run the
# tool from the repo root. They read only the committed CSVs, not the MARC.
SA := ../tools/sparql-anything/sparql-anything.jar
SA_RUN := java -Dlog4j2.statusLoggerLevel=OFF -jar tools/sparql-anything/sparql-anything.jar
# Run the target's first prerequisite, a query, with its result as $(1) (CSV or TTL).
# The target is replaced only if the query succeeds. A partial file would be newer than
# its inputs, so the next run would keep it. Not .DELETE_ON_ERROR, as in the top-level
# Makefile: here it would also delete what a harvest that failed has to resume from.
run_query = cd .. && { $(SA_RUN) -q sources/$< -f $(1) > sources/$@.tmp \
	&& mv sources/$@.tmp sources/$@ || { rm -f sources/$@.tmp; exit 1; }; }

# A table that hasn't changed is left alone, so that the graphs aren't rebuilt for it.
.PHONY: headings-rebuild
headings-rebuild:
	$(MAKE) -C .. graph/source/construction-occurrences.csv graph/source/subjects-occurrences.csv
	for t in construction subjects; do \
	  cmp -s ../graph/source/$$t-occurrences.csv $$t/occurrences.csv \
	    || cp ../graph/source/$$t-occurrences.csv $$t/occurrences.csv || exit 1; \
	done
	$(MAKE) construction/candidates.csv subjects/candidates.csv construction-methods.ttl subject-terms.ttl

construction/candidates.csv: construction/mine-candidates.rq construction/occurrences.csv | $(SA)
	$(call run_query,CSV)

construction-methods.ttl: construction/build-scheme.rq construction/decisions.csv construction/additions.csv construction/occurrences.csv subjects/occurrences.csv | $(SA)
	$(call run_query,TTL)

# subject-terms.ttl -- the subject-headings SKOS scheme (650/651), built exactly
# like construction-methods.ttl but from the subjects/ pipeline (issue #105). The
# two schemes partition the heading space; see subjects/README.md. headings-rebuild
# remakes both.
subjects/candidates.csv: subjects/mine-candidates.rq subjects/occurrences.csv | $(SA)
	$(call run_query,CSV)

subject-terms.ttl: subjects/build-scheme.rq subjects/decisions.csv subjects/occurrences.csv | $(SA)
	$(call run_query,TTL)

# --- Creator authority (issue #170) ----------------------------------------
# One agent per real person/body across books and reference works, instead of one
# per MARC field's own $0/$1 (which split e.g. Johanna Drucker into a VIAF, an
# LC-id and a name-slug agent depending on which catalogue each record came
# from). The same mine -> curate -> build shape as the two SKOS schemes:
#
#   1. creators/occurrences.csv + creators/zotero-creators.csv -- every
#      1xx/7xx field of both MARC directories with its identifiers, and the
#      structured Zotero creators of every book. Pure local read. The record
#      files of both MARC directories are prerequisites, because agents.csv
#      is joined on each field's position in its record (#184): a stale
#      position silently credits the wrong agent, not just drops a credit.
#      They are listed file by file, so no harvest rule is triggered. The
#      directories themselves, zotero.sqlite and artists-books.csv are
#      deliberately NOT prerequisites (as for the mining targets above), so a
#      rebuild here never triggers a re-harvest or a re-dedup. Rerun with -B
#      after a Zotero change.
#   2. creators/lc-viaf.csv -- a frozen id.loc.gov lookup per LC id (VIAF,
#      ISNI, authorized label, successor of a deprecated id). An external,
#      resumable job like the MARC harvest: the script is order-only, so this
#      never reruns by itself; refresh with `make -C sources -B creators/lc-viaf.csv`.
#   2b. creators/wikidata.csv -- a frozen Wikidata Query Service lookup of
#      every LC id, VIAF, ISNI and GND id above (#187): id -> QID. Like
#      lc-viaf.csv the script is order-only, but wikidata.py is not resumable:
#      it redoes every query. So once the file exists, the recipe runs it only
#      when wikidata.csv is itself named on the command line, and the routine
#      `-B ... creators/agents.csv` rebuild after a re-harvest keeps the frozen
#      file instead of needing the network and changing QIDs unasked. Refresh
#      with `make -C sources -B creators/wikidata.csv` after lc-viaf.csv or the
#      mined ids change.
#   3. creators/decisions.csv -- hand merges/separations/labels/distinct
#      pairs/Zotero placements/Wikidata QIDs. Edited by a
#      person; NOT generated by make.
#   4. creators/agents.csv (+ authority.csv, review.csv) -- the clustering;
#      agents.csv is the join table rules/contributions.ttl reads. The Zotero
#      fallback's role codes come from relators.csv (#183), the relator table
#      rules/contributions.ttl reads too.
creators/occurrences.csv creators/zotero-creators.csv &: creators/mine.py \
		$(wildcard marc/artists-books-marc/*.xml marc/reference-works-marc/*.xml)
	cd .. && python3 sources/creators/mine.py

creators/lc-viaf.csv: | creators/reconcile.py
	cd .. && python3 sources/creators/reconcile.py

creators/wikidata.csv: | creators/wikidata.py
	$(if $(and $(wildcard $@),$(if $(filter $@,$(MAKECMDGOALS)),,x)), \
		@echo "keeping frozen $@ (name it as a goal to refresh)", \
		cd .. && python3 sources/creators/wikidata.py)

# For review, not read by the build: the #2 reconciliation's QIDs that the id
# lookup doesn't find or contradicts (#187), as rows to copy into decisions.csv.
creators/wikidata-candidates.csv: creators/wikidata_crosscheck.py creators/build.py \
		creators/agents.csv creators/authority.csv creators/occurrences.csv \
		zotero/all-creators-reconciled.csv zotero/all-item_creators.csv \
		artists-books.csv reference-works.csv
	cd .. && python3 sources/creators/wikidata_crosscheck.py

creators/agents.csv creators/authority.csv creators/review.csv &: creators/build.py \
		creators/occurrences.csv creators/zotero-creators.csv creators/lc-viaf.csv \
		creators/wikidata.csv creators/decisions.csv relators.csv
	cd .. && python3 sources/creators/build.py

# --- Publisher authority (issue #197) --------------------------------------
# One agent per press behind the publication statements' bflc:simpleAgent
# literals, in the creator authority's mine -> reconcile -> decide -> build
# shape (see publishers/README.md):
#
#   1. publishers/occurrences.csv -- every publisher and distributor credit, read back from
#      ../graph/publications.ttl (so the names are exactly what
#      rules/publications.ttl gives). Build the graph first, with a top-level `make
#      graph/publications.ttl`.
#   2. publishers/wikidata.csv -- a frozen Wikidata lookup of the cluster
#      labels in authority.csv. External, and order-only like
#      creators/wikidata.csv, but resumable: it searches only labels not yet in
#      the file. Since the labels come from build.py, `make -C sources
#      publishers-wikidata` runs build, lookup, build, so a new or relabelled
#      cluster is looked up and then resolved.
#   3. publishers/decisions.csv -- hand merges, moves, agents, QIDs, labels.
#      Edited by a person; NOT generated by make.
#   4. publishers/publishers.csv (+ authority.csv, review.csv) -- the join
#      table rules/publishers.ttl reads. It reuses creator agents
#      (creators/agents.csv), so a creator rebuild rebuilds it too.
#
# mine.py also reads artists-books.csv (to tell a book from a reference work),
# but as for the creator rules it is deliberately NOT a prerequisite: the
# graph already changes with it, and a rebuild here must never trigger a
# re-dedup. Nor is `-B` the way to force a rebuild, since it remakes every
# prerequisite too (the dedup, the creator mine and reconcile.py's
# id.loc.gov lookup). When mine.py --check reports a stale table, run
# `make -C sources publishers-rebuild`, which reruns just the two publisher
# steps.
publishers/occurrences.csv: publishers/mine.py ../graph/publications.ttl
	cd .. && python3 sources/publishers/mine.py

publishers/wikidata.csv: | publishers/wikidata.py
	$(if $(and $(wildcard $@),$(if $(filter $@,$(MAKECMDGOALS)),,x)), \
		@echo "keeping frozen $@ (name it as a goal to look up new labels)", \
		cd .. && python3 sources/publishers/wikidata.py)

publishers/publishers.csv publishers/authority.csv publishers/review.csv &: publishers/build.py \
		publishers/occurrences.csv publishers/wikidata.csv publishers/decisions.csv \
		creators/build.py creators/agents.csv creators/occurrences.csv
	cd .. && python3 sources/publishers/build.py

.PHONY: publishers-rebuild
publishers-rebuild:
	cd .. && python3 sources/publishers/mine.py
	cd .. && python3 sources/publishers/build.py

.PHONY: publishers-wikidata
publishers-wikidata: publishers/occurrences.csv
	cd .. && python3 sources/publishers/build.py
	cd .. && python3 sources/publishers/wikidata.py
	cd .. && python3 sources/publishers/build.py

$(SA):
	$(MAKE) -s -C ../tools/sparql-anything
