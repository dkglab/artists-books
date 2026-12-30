START_FUSEKI ?= true

include tools/jena/version.mk

.PHONY: all clean superclean validate serve source-graph why-credited graph-baseline \
  graph-diff test-rules fixture FORCE

# A failed recipe must not leave its target behind looking up to date: a
# java error half-way through `> $@` would otherwise leave a truncated
# graph/*.ttl that the next `make` happily serves (#178).
.DELETE_ON_ERROR:
.DEFAULT_GOAL := all

all: graph/artists-books.ttl graph/reference-works.ttl graph/publications.ttl graph/publishers.ttl graph/sort-keys.ttl web/site/index.html

clean:
	rm -rf graph site .snowman web/site web/.snowman

superclean: clean
	@$(MAKE) -s -C tools/jena clean
	@$(MAKE) -s -C tools/fuseki clean
	@$(MAKE) -s -C tools/snowman clean
	@$(MAKE) -s -C tools/yaz-client clean
	@$(MAKE) -s -C tools/shacl-rules clean
	@$(MAKE) -s -C tools/purrdf clean

# Each version-pinned tool gates its download on a version stamp (see the
# tools/*/Makefile), but Make would never ask: the binary already exists, so
# this rule looks up to date and the sub-make never runs. That is how the
# Snowman 0.4.0 -> 0.8.0 bump in 7f88b24 went unnoticed on machines that had
# already built. Force the delegation; the sub-make is a no-op when the stamp
# matches the pinned version.
tools/jena/bin/riot \
tools/sparql-anything/sparql-anything.jar \
tools/fuseki/fuseki-server \
tools/snowman/snowman: FORCE
	$(MAKE) -s -C $(shell echo $@ | cut -d/ -f1-2)

# The rules runner (compiled here) and PurRDF (a venv) work the same way.
RUNNER := tools/shacl-rules/classes-$(JENA_VERSION)
$(RUNNER)/.built \
tools/purrdf/venv/.installed: FORCE
	$(MAKE) -s -C $(shell echo $@ | cut -d/ -f1-2)

FORCE:

VOCABULARY := docs/vocab.ttl docs/description.ttl
validate: $(VOCABULARY) graph/.rules-valid | tools/jena/bin/riot
	./tools/jena/bin/riot --validate $(VOCABULARY)
	@echo "$(VOCABULARY) are valid."

serve: web/site/index.html | tools/snowman/snowman
	cd web && ../tools/snowman/snowman server --port 8080

graph/%.ttl: queries/%.rq | tools/sparql-anything/sparql-anything.jar
	@mkdir -p graph
	# -Dlog4j2.statusLoggerLevel=OFF: SPARQL-Anything's Log4j StatusLogger can
	# print onto stdout (first seen with the per-record MARC read, #81), which
	# would corrupt the Turtle. Silence it so only the RDF reaches $@.
	# -Xmx3g: the JVM's default heap is a quarter of RAM, which is 2 GB on an 8 GB
	# machine. publications.rq, which reads every MARC record, still runs in that, but
	# artists-books.rq ran out when it read most of each record.
	java -Xmx3g -Dlog4j2.statusLoggerLevel=OFF -jar tools/sparql-anything/sparql-anything.jar -q $< > $@

# ---- The staged build (PLAN.md) --------------------------------------------
#
# 1. Copy the sources to RDF, in graph/source/.
# 2. Run the rule sets in rules/ over the copies. Each rules/<name>.ttl builds
#    graph/<name>.ttl, which Fuseki then loads like any other graph, and
#    graph/provenance.trig says which rule and which field gave each triple.

MARC_DIRS := sources/marc/artists-books-marc sources/marc/reference-works-marc
TABLES := sources/creators/agents.csv sources/relators.csv sources/titles/740-variant-titles.csv \
sources/titles/display-titles.csv sources/artists-books.csv sources/reference-works.csv \
sources/languages.csv
SOURCE_GRAPH := graph/source/marc.nt graph/source/tables.nt

source-graph: $(SOURCE_GRAPH)

# The directories as well as the files: see graph/publications.ttl below.
graph/source/marc.nt: queries/marc.rq \
$(MARC_DIRS) $(foreach d,$(MARC_DIRS),$(wildcard $(d)/*.xml))

graph/source/tables.nt: queries/tables.rq $(TABLES)

# A copy that differs from its sources in any way fails the build.
$(SOURCE_GRAPH): graph/source/%.nt: \
tools/staged-build/check_copy.py | tools/sparql-anything/sparql-anything.jar
	@mkdir -p graph/source
	java -Xmx3g -Dlog4j2.statusLoggerLevel=OFF -jar tools/sparql-anything/sparql-anything.jar \
	  -f NT -q queries/$*.rq > $@
	python3 tools/staged-build/check_copy.py $* $@ $(if $(filter tables,$*),$(TABLES))

RULES := $(filter-out rules/shape.ttl,$(wildcard rules/*.ttl))
RULE_SETS := $(patsubst rules/%.ttl,%,$(filter-out rules/prefixes.ttl,$(RULES)))
RULE_GRAPHS := $(RULE_SETS:%=graph/%.ttl)
# Everything the run writes that Fuseki loads (see tools/fuseki/Makefile).
RULE_OUTPUTS := $(if $(RULE_SETS),$(RULE_GRAPHS) graph/provenance.trig graph/build.trig)

# Checked before the rules run, not only by `make validate`: the runner would
# leave out a rule that is in no rule set, or in one that isn't named after its
# file, with no error.
#
# The directory as well as the files, here and for the run: see
# graph/publications.ttl below.
graph/.rules-valid: rules $(RULES) rules/shape.ttl \
tools/staged-build/check_rule_sets.py | tools/jena/bin/riot
	@mkdir -p graph
	./tools/jena/bin/riot --validate $(RULES) rules/shape.ttl
	./tools/jena/bin/riot -q --output=nt $(RULES) > graph/rules.nt
	./tools/jena/bin/shacl validate --text --shapes rules/shape.ttl --data graph/rules.nt \
	  > graph/rules-report.txt
	@grep -qx Conforms graph/rules-report.txt || { cat graph/rules-report.txt >&2; exit 1; }
	@python3 tools/staged-build/check_rule_sets.py graph/rules.nt $(RULE_SETS)
	@echo "$(RULES) are valid."
	@touch $@

# Most rules take their works from the records, agents.csv and display-titles.csv, not
# from the lists of works, so a record left behind by a work that the dedup merged into
# another would give credits and titles to a work that no other graph has.
# check_works.py (~2 s) fails the build instead.
graph/.works-checked: graph/source/marc.nt sources/creators/agents.csv \
sources/titles/display-titles.csv \
sources/artists-books.csv sources/reference-works.csv \
tools/staged-build/check_works.py tools/staged-build/check_copy.py
	python3 tools/staged-build/check_works.py $<
	@touch $@

# From a record with two 245s, or a 245 with two $as or none, rules/titles.ttl would make
# two titles, a garbled one or none, with no error. check_titles.py (~1 s) fails the
# build instead. It reads the records themselves, so it lists them, as below.
graph/.titles-checked: sources/titles/display-titles.csv \
$(wildcard sources/marc/artists-books-marc/*.xml) \
tools/staged-build/check_titles.py tools/staged-build/check_copy.py
	@mkdir -p graph
	python3 tools/staged-build/check_titles.py
	@touch $@

# One run of the runner writes every rule set's graph. A stamp stands for the
# run, because GNU Make 3.81, macOS's, has no grouped targets.
#
# FORCE, when an output has been deleted since the last run, runs the rules again.
# The old stamp goes first: if that run failed, it would vouch for what was left.
graph/.rules-run: $(if $(filter-out $(wildcard $(RULE_OUTPUTS)),$(RULE_OUTPUTS)),FORCE) \
$(SOURCE_GRAPH) graph/.agents-checked rules $(RULES) graph/.rules-valid \
tools/shacl-rules/Rules.java tools/shacl-rules/Skolemizer.java \
tools/staged-build/check_provenance.py tools/staged-build/build_record.py \
| $(RUNNER)/.built graph/.works-checked graph/.titles-checked
	@rm -f $@
	java -Xmx3g -cp '$(RUNNER):tools/jena/lib/*' Rules \
	  $(RULES:%=--rules %) $(SOURCE_GRAPH:%=--data %) \
	  $(RULE_SETS:%=--rule-set https://dkglab.github.io/ns/artists-books/rule/%) \
	  --out-dir graph --provenance graph/provenance.nt
	python3 tools/staged-build/check_provenance.py graph/provenance.nt \
	  --graphs $(RULE_GRAPHS) --sources $(SOURCE_GRAPH)
	# In a named graph, so that the web queries don't see it.
	{ echo '<https://dkglab.github.io/ns/artists-books/graph/provenance> {'; \
	  cat graph/provenance.nt; echo '}'; } > graph/provenance.trig
	python3 tools/staged-build/build_record.py \
	  --used $(MARC_DIRS) $(TABLES) queries/marc.rq queries/tables.rq $(RULES) \
	    tools/shacl-rules/Rules.java tools/shacl-rules/Skolemizer.java \
	  --generated $(RULE_GRAPHS) graph/provenance.trig > graph/build.trig
	@touch $@

# The run writes these before its stamp, so make them newer than it.
$(RULE_OUTPUTS): graph/.rules-run
	@touch $@

# tools/fuzzy-match/marc_oclc.py is a copy of the OCLC rules for the review sheets,
# which read the records themselves. This fails the build if the two disagree on
# any record (~1 s), so that a change to one can't leave the other behind (#222).
graph/.oclc-checked: graph/identifiers.ttl tools/fuzzy-match/marc_oclc.py \
tools/staged-build/check_oclc.py tools/staged-build/check_copy.py
	python3 tools/staged-build/check_oclc.py $<
	@touch $@

# Which rule credited each person on a work, and what the field it read says:
# `make why-credited KEY=225WX3DB`. Only that work's MARC is loaded, because the
# whole copy takes 20 s.
why-credited: graph/.rules-run | tools/jena/bin/riot
	@test -n '$(KEY)' || { echo "usage: make why-credited KEY=225WX3DB" >&2; exit 1; }
	@grep -E '^<[^>]*/marc/(book|reference)/$(KEY)[/>]' graph/source/marc.nt > graph/why-credited.nt || true
	@sed 's/225WX3DB/$(KEY)/' queries/why-credited.rq > graph/why-credited.rq
	@./tools/jena/bin/arq --query graph/why-credited.rq $(addprefix --data ,graph/contributions.ttl \
	  graph/agents.ttl graph/provenance.trig rules/contributions.ttl graph/why-credited.nt \
	  graph/source/tables.nt)

# ---- The construct queries -------------------------------------------------

# The construct query reads these source files (its x-sparql-anything SERVICEs);
# rebuild the graph when any of them changes. Of the MARC it needs only the directory,
# because it reads the names of the files and not what is in them.
#
# artists-books.ttl also reads the construction occurrences + decisions CSVs to
# attach ab:constructedUsing (#86), and the subjects occurrences + decisions CSVs
# to attach ab:hasSubject (#105): each occurrences.csv maps a book's canonical key
# to its heading clusters, each decisions.csv maps included clusters to concepts.
# It also reads sources/artstor-ssid.csv + sources/ssid-media.csv to attach the
# JSTOR IIIF imagery (#9), joining canonical key -> SSID -> IIIF identifier.
# The concept URIs it emits resolve against sources/construction-methods.ttl,
# sources/subject-terms.ttl and sources/image-view-types.ttl, which Fuseki loads
# separately. A book's titles are rules/titles.ttl, who is credited on it is
# rules/contributions.ttl, the works it is related to are rules/related-works.ttl, its
# identifiers rules/identifiers.ttl, its languages rules/languages.ttl, and the rest of
# its MARC record rules/descriptions.ttl. display-titles.csv and the names of the MARC
# files are read only to see whether a book has a title.
graph/artists-books.ttl: \
sources/artists-books.csv \
sources/marc/artists-books-marc \
sources/construction/occurrences.csv \
sources/construction/decisions.csv \
sources/subjects/occurrences.csv \
sources/subjects/decisions.csv \
sources/titles/display-titles.csv \
sources/artstor-ssid.csv \
sources/ssid-media.csv

graph/reference-works.ttl: sources/reference-works.csv

# The publication statement of both tracks (#21): one query over both
# canonical lists and both MARC directories, so the MARC 264/260 + 008 reading
# and the Zotero fallback are written once.
#
# The MARC is a per-record directory (#81), one <key>.xml per record, read via nested
# Folder -> XML triplifiers. It is listed file by file, so that editing one record, which
# leaves the directory's own mtime alone, still rebuilds.
#
# A graph also lists its record directories themselves, not just the files
# in them: deleting a record (`make -C sources marc-prune`, #261) leaves every
# remaining file's mtime alone and only drops one from the wildcard, so without
# the directory, whose mtime a deletion does change, the graph wouldn't rebuild
# and the deleted record's data would stay in it.
graph/publications.ttl: \
sources/artists-books.csv \
sources/reference-works.csv \
sources/dates/decisions.csv \
sources/marc/artists-books-marc \
sources/marc/reference-works-marc \
$(wildcard sources/marc/artists-books-marc/*.xml) \
$(wildcard sources/marc/reference-works-marc/*.xml)

# The publishers (#197): a bf:agent on each publication, from the join table
# sources/publishers/publishers.csv, which sources/publishers/build.py resolves
# from the credits mined out of graph/publications.ttl itself. That table is
# committed and rebuilt by sources/Makefile (GNU Make >= 4.3), not here, so
# before this graph is built, mine.py --check re-reads the publication graph
# (~8 s) and fails if the table no longer has exactly its credits, or names a
# creator agent as agents.csv no longer does. A stale table would otherwise
# drop new publishers silently, or give a relabelled agent two labels.
graph/publishers.ttl: \
sources/publishers/publishers.csv \
graph/.publishers-checked

graph/.publishers-checked: \
sources/publishers/publishers.csv \
sources/publishers/mine.py \
sources/creators/agents.csv \
sources/artists-books.csv \
graph/publications.ttl \
| tools/jena/bin/riot
	@mkdir -p graph
	python3 sources/publishers/mine.py --check
	@touch $@

# agents.csv is joined on each creator field's position in its record (#184),
# and a re-harvest shifts positions. A stale agents.csv doesn't fail to join: a
# shifted position can match another field with the same tag and credit the
# wrong agent. This top-level build doesn't rebuild agents.csv itself (that
# needs GNU Make >= 4.3, via sources/Makefile), so before the rules run,
# check_positions.py re-mines the records (~2 s) and fails if the table no longer
# matches them. The stamp's mtime only saves
# rerunning the check; the check itself looks at the files' contents, not their
# mtimes.
graph/.agents-checked: \
sources/creators/agents.csv \
sources/creators/check_positions.py \
sources/creators/mine.py \
$(wildcard sources/marc/artists-books-marc/*.xml) \
$(wildcard sources/marc/reference-works-marc/*.xml)
	@mkdir -p graph
	python3 sources/creators/check_positions.py
	@touch $@

# The sort keys (#182) are computed from the graphs themselves, not from the
# sources: queries/sort-keys.rq runs with arq over the files Fuseki loads and
# gives every labelled node an ab:sortKey, the one copy of the folding the
# index pages order by. This explicit rule overrides the SPARQL-Anything
# pattern rule above.
SORT_KEY_INPUTS := \
graph/artists-books.ttl \
graph/reference-works.ttl \
graph/publications.ttl \
graph/publishers.ttl \
$(RULE_GRAPHS) \
sources/citations.ttl \
sources/construction-methods.ttl \
sources/subject-terms.ttl \
sources/image-view-types.ttl

# The directory rules/ is here for when the last rule set is deleted.
graph/sort-keys.ttl: queries/sort-keys.rq $(SORT_KEY_INPUTS) rules | tools/jena/bin/riot
	@mkdir -p graph
	./tools/jena/bin/arq --query $< --results=TTL $(addprefix --data ,$(SORT_KEY_INPUTS)) > $@

# ---- Comparing a build with main's (PLAN.md, "How each step is checked") ----

# The graphs `make` constructs, which `make graph-diff` compares.
CONSTRUCTED_GRAPHS := $(filter graph/%,$(SORT_KEY_INPUTS)) graph/sort-keys.ttl

# What main builds, from its own queries and sources but with the tools
# installed here. Takes about 3 minutes. Rebuild it whenever main changes.
# sources/zotero is left out because it is large and no graph reads it. rules/
# is named only if $(BASELINE) has it, because git archive fails on a path that
# doesn't exist.
BASELINE ?= main
graph-baseline: tools/jena/bin/riot tools/sparql-anything/sparql-anything.jar
	rm -rf graph/baseline
	mkdir -p graph/baseline/tree
	git archive $(BASELINE) -- Makefile queries sources tools ':!sources/zotero' \
	  $$(git ls-tree --name-only $(BASELINE) rules) > graph/baseline/tree.tar
	tar xf graph/baseline/tree.tar -C graph/baseline/tree
	for t in jena sparql-anything; do \
	  rm -r graph/baseline/tree/tools/$$t && \
	  ln -s "$(CURDIR)/tools/$$t" graph/baseline/tree/tools/$$t || exit 1; \
	done
	$(MAKE) -C graph/baseline/tree graph/sort-keys.ttl
	mv graph/baseline/tree/graph/*.ttl graph/baseline/
	rm -r graph/baseline/tree graph/baseline/tree.tar
	git rev-parse $(BASELINE) > graph/baseline/commit

graph-diff: $(CONSTRUCTED_GRAPHS) | tools/jena/bin/riot
	@test "$$(cat graph/baseline/commit)" = "$$(git rev-parse $(BASELINE))" \
	  || { echo "graph/baseline is not from $(BASELINE); run make graph-baseline" >&2; exit 1; }
	python3 tools/staged-build/graph_diff.py graph/baseline $^

# Each rule set on a few records (tests/rules/), in our runner and in PurRDF.
# `make fixture NAME=titles OF="225WX3DB relators"` starts a new one.
test-rules: $(RUNNER)/.built tools/purrdf/venv/.installed | tools/jena/bin/riot
	tools/purrdf/venv/bin/python tools/staged-build/fixtures.py test \
	  --classpath '$(RUNNER):tools/jena/lib/*' $(if $(UPDATE),--update)

fixture: $(SOURCE_GRAPH)
	python3 tools/staged-build/fixtures.py extract $(NAME) $(OF)

# sources/citations.ttl is a committed frozen graph (issue #82, task 3) — no
# recipe; Fuseki loads it alongside the two constructed graphs, so the site
# rebuilds when it changes.
web/site/index.html: \
$(SORT_KEY_INPUTS) \
$(RULE_OUTPUTS) \
graph/sort-keys.ttl \
$(wildcard web/*.yaml) \
$(wildcard web/queries/*.rq) \
$(wildcard web/templates/*.html) \
$(wildcard web/templates/*.json) \
$(wildcard web/templates/layouts/*.html) \
$(wildcard web/templates/includes/*.html) \
$(wildcard web/static/*) \
| graph/.oclc-checked tools/fuseki/fuseki-server tools/snowman/snowman
ifeq ($(START_FUSEKI),true)
	$(MAKE) -s -C tools/fuseki start
endif
	mkdir -p web/.snowman
	# --cache-sparql never: Make already gates this recipe on the graph/query/
	# template prerequisites, so always re-query Fuseki. Snowman's default cache
	# is keyed by query text only, so a changed graph (same query) would other-
	# wise serve stale results (e.g. the old lib-1-only book set).
	#
	# Make's /bin/sh has no pipefail, so the pipeline's status is tee's (always
	# 0) and a Snowman failure would pass silently over a partial web/site/
	# (#178). Record Snowman's own status instead, stop Fuseki either way, then
	# fail. The target is removed explicitly: .DELETE_ON_ERROR only deletes a
	# target the recipe has modified, and Snowman may abort before rewriting it.
	cd web && { ../tools/snowman/snowman build --cache-sparql never 2>&1; \
	  echo $$? > .snowman/exit-status; } | tee .snowman/build_log.txt
ifeq ($(START_FUSEKI),true)
	$(MAKE) -s -C tools/fuseki stop
endif
	@status=$$(cat web/.snowman/exit-status); \
	if [ "$$status" != 0 ]; then \
	  echo "snowman build failed (exit $$status); see web/.snowman/build_log.txt" >&2; \
	  rm -f $@; exit $$status; \
	fi
	# The facet indexes are rendered with text/template (views.yaml `unsafe: true`),
	# which leaves JSON escaping to the template: fail the build if it slipped,
	# removing the target so the next `make` rebuilds rather than looking done.
	for f in construction-facet subject-facet language-facet creator-facet citation-facet; do \
	  python3 -m json.tool web/site/$$f.json > /dev/null || { rm -f $@; exit 1; }; \
	done
