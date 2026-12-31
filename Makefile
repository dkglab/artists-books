START_FUSEKI ?= true

include tools/jena/version.mk

.PHONY: all clean superclean validate serve source-graph why-credited graph-baseline \
  graph-diff test-rules fixture FORCE

# A failed recipe must not leave its target behind looking up to date: a
# java error half-way through `> $@` would otherwise leave a truncated
# graph/*.ttl that the next `make` happily serves (#178).
.DELETE_ON_ERROR:
.DEFAULT_GOAL := all

all: web/site/index.html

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

# ---- The graphs (rules/README.md) ------------------------------------------
#
# 1. Copy the sources to RDF, in graph/source/.
# 2. Run the rule sets in rules/ over the copies. Each rules/<name>.ttl builds
#    graph/<name>.ttl, which Fuseki then loads, and graph/provenance.trig says which
#    rule and which field gave each triple.
# 3. Run the rule sets in ENRICHMENT over the graphs from step 2, in the same way. Their
#    provenance is in graph/enrich-provenance.trig.

MARC_DIRS := sources/marc/artists-books-marc sources/marc/reference-works-marc
# The tables that each run of the rules reads. queries/tables.rq says how to add one.
TABLES := $(shell tail -n +2 queries/tables.csv | cut -d, -f3)
ENRICH_TABLES := $(shell tail -n +2 queries/enrich-tables.csv | cut -d, -f3)
SOURCE_GRAPH := graph/source/marc.nt graph/source/tables.nt

source-graph: $(SOURCE_GRAPH) graph/source/enrich-tables.nt

# -Dlog4j2.statusLoggerLevel=OFF: SPARQL-Anything's Log4j StatusLogger can print onto
# stdout (first seen with the per-record MARC read, #81), which would corrupt the copy.
# -Xmx3g: the JVM's default heap is a quarter of RAM, which is 2 GB on an 8 GB machine. A
# query that read most of each MARC record ran out.
SPARQL_ANYTHING := java -Xmx3g -Dlog4j2.statusLoggerLevel=OFF \
  -jar tools/sparql-anything/sparql-anything.jar -f NT

# A copy that differs from its sources in any way fails the build.
#
# The directories as well as the files: deleting a record (`make -C sources marc-prune`,
# #261) leaves every remaining file's mtime alone and only drops one from the wildcard.
# It does change the directory's. Without that, the deleted record's data would stay.
graph/source/marc.nt: queries/marc.rq \
$(MARC_DIRS) $(foreach d,$(MARC_DIRS),$(wildcard $(d)/*.xml)) \
tools/staged-build/check_copy.py | tools/sparql-anything/sparql-anything.jar
	@mkdir -p graph/source
	$(SPARQL_ANYTHING) -q $< > $@
	python3 tools/staged-build/check_copy.py marc $@

graph/source/tables.nt: $(TABLES)
graph/source/enrich-tables.nt: $(ENRICH_TABLES)
graph/source/tables.nt graph/source/enrich-tables.nt: graph/source/%.nt: queries/%.csv \
queries/tables.rq tools/staged-build/check_copy.py | tools/sparql-anything/sparql-anything.jar
	@mkdir -p graph/source
	$(SPARQL_ANYTHING) -q queries/tables.rq -v tables=$< > $@
	python3 tools/staged-build/check_copy.py tables $@ $<

# The headings that sources/construction/ and sources/subjects/ sort into concepts, mined
# from the copy of the records. Their fields are picked out of it first, because arq takes
# about 18 s to load it all. Keep the tags to those that the two queries ask for.
graph/source/headings.nt: graph/source/marc.nt tools/staged-build/extract_fields.py
	python3 tools/staged-build/extract_fields.py $< 340 650 651 655 > $@

HEADINGS := construction subjects
$(HEADINGS:%=graph/source/%-occurrences.csv): graph/source/%-occurrences.csv: \
sources/%/mine-occurrences.rq graph/source/headings.nt | tools/jena/bin/riot
	./tools/jena/bin/arq --data graph/source/headings.nt --query $< --results=CSV > $@

RULES := $(filter-out rules/shape.ttl,$(wildcard rules/*.ttl))
RULE_SETS := $(patsubst rules/%.ttl,%,$(filter-out rules/prefixes.ttl,$(RULES)))
# The rule sets that read the graphs of the others, and so run after them. Any other rule
# set is in the first run.
ENRICHMENT := $(filter publishers sort-keys,$(RULE_SETS))
TRANSFORM := $(filter-out $(ENRICHMENT),$(RULE_SETS))
RULE_GRAPHS := $(TRANSFORM:%=graph/%.ttl)
ENRICHED_GRAPHS := $(ENRICHMENT:%=graph/%.ttl)
# Everything that each run writes and Fuseki loads (see tools/fuseki/Makefile).
RULE_OUTPUTS := $(RULE_GRAPHS) graph/provenance.trig graph/build.trig
ENRICH_OUTPUTS := $(ENRICHED_GRAPHS) graph/enrich-provenance.trig graph/enrich-build.trig

# What the site is built from besides the graphs made here. No rule makes these.
FROZEN := sources/citations.ttl sources/construction-methods.ttl \
sources/subject-terms.ttl sources/image-view-types.ttl

# Checked before the rules run, not only by `make validate`: the runner would
# leave out a rule that is in no rule set, or in one that isn't named after its
# file, with no error.
#
# The directory as well as the files, here and for the run: see graph/source/marc.nt
# above.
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

# Most rules take their works from the records, agents.csv and the tables below, not from
# the lists of works, so a record left behind by a work that the dedup merged into another
# would give credits and subjects to a work that rules/works.ttl doesn't have.
# check_works.py (~2 s) fails the build instead.
graph/.works-checked: graph/source/marc.nt sources/creators/agents.csv \
sources/titles/display-titles.csv sources/construction/occurrences.csv \
sources/construction/additions.csv \
sources/subjects/occurrences.csv sources/artstor-ssid.csv \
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

# Some catalogues flatten a field's subfields into the text of one, and the rules would take
# it all for a place or an extent, with no error (#276). check_delimiters.py (~1 s) fails
# the build instead.
graph/.delimiters-checked: $(MARC_DIRS) $(foreach d,$(MARC_DIRS),$(wildcard $(d)/*.xml)) \
tools/staged-build/check_delimiters.py tools/staged-build/check_copy.py
	@mkdir -p graph
	python3 tools/staged-build/check_delimiters.py
	@touch $@

# A conceptId is typed by hand. From one that can't be in an IRI, the rules would give no
# book the concept, with no error. Nor would an added term whose cluster has no decision.
# check_concepts.py fails the build instead.
graph/.concepts-checked: sources/construction/decisions.csv sources/subjects/decisions.csv \
sources/construction/additions.csv \
tools/staged-build/check_concepts.py
	@mkdir -p graph
	python3 tools/staged-build/check_concepts.py
	@touch $@

# The rules read the committed tables of headings, and find the field of each row by its
# position, as for agents.csv below. After a re-harvest a stale table would keep the
# headings of a deleted record, miss those of a new one, and name the wrong fields, with no
# error. So this compares each table with the one just mined, and fails on any difference.
# `make -C sources headings-rebuild` replaces them.
graph/.headings-checked: $(HEADINGS:%=graph/source/%-occurrences.csv) \
$(HEADINGS:%=sources/%/occurrences.csv)
	@for t in $(HEADINGS); do \
	  cmp -s sources/$$t/occurrences.csv graph/source/$$t-occurrences.csv || { \
	    echo "sources/$$t/occurrences.csv does not match the MARC records (< the table, > the records):" >&2; \
	    diff sources/$$t/occurrences.csv graph/source/$$t-occurrences.csv | head -10 >&2; \
	    echo "Rebuild it: make -C sources headings-rebuild" >&2; \
	    exit 1; }; \
	done
	@echo "The tables of headings match the MARC records"
	@touch $@

# $(call run-rules,RULE SETS,RDF TO READ,COPIES OF THE SOURCES,PREFIX,INPUTS) runs the rule
# sets, and writes their graphs, graph/PREFIXprovenance.trig and graph/PREFIXbuild.trig.
# The provenance may cite only rows and fields in the copies. INPUTS are what the build
# record lists, along with the rules and the runner.
#
# The old stamp goes first: if this run failed, it would vouch for what was left. The
# provenance goes in a named graph, so that the web queries don't see it.
define run-rules
@rm -f $@
java -Xmx3g -cp '$(RUNNER):tools/jena/lib/*' Rules \
  $(patsubst %,--rules rules/%.ttl,prefixes $(1)) $(patsubst %,--data %,$(2)) \
  $(patsubst %,--rule-set https://dkglab.github.io/ns/artists-books/rule/%,$(1)) \
  --out-dir graph --provenance graph/$(4)provenance.nt
python3 tools/staged-build/check_provenance.py graph/$(4)provenance.nt \
  --graphs $(patsubst %,graph/%.ttl,$(1)) --sources $(3)
{ echo '<https://dkglab.github.io/ns/artists-books/graph/provenance> {'; \
  cat graph/$(4)provenance.nt; echo '}'; } > graph/$(4)provenance.trig
python3 tools/staged-build/build_record.py \
  --used $(5) $(patsubst %,rules/%.ttl,prefixes $(1)) \
    tools/shacl-rules/Rules.java tools/shacl-rules/Skolemizer.java \
  --generated $(patsubst %,graph/%.ttl,$(1)) graph/$(4)provenance.trig > graph/$(4)build.trig
@touch $@
endef

# What both runs depend on, besides their rules and data. The rules are checked first, but
# a change to one set doesn't run the others again.
RUN_TOOLS := rules rules/prefixes.ttl \
tools/shacl-rules/Rules.java tools/shacl-rules/Skolemizer.java \
tools/staged-build/check_provenance.py tools/staged-build/build_record.py \
| $(RUNNER)/.built graph/.rules-valid

# One run of the runner writes several graphs. A stamp stands for the
# run, because GNU Make 3.81, macOS's, has no grouped targets.
#
# FORCE, when an output has been deleted since the last run, runs the rules again.
graph/.rules-run: $(if $(filter-out $(wildcard $(RULE_OUTPUTS)),$(RULE_OUTPUTS)),FORCE) \
$(SOURCE_GRAPH) graph/.agents-checked $(TRANSFORM:%=rules/%.ttl) $(RUN_TOOLS) \
graph/.works-checked graph/.titles-checked graph/.concepts-checked graph/.headings-checked \
graph/.delimiters-checked
	$(call run-rules,$(TRANSFORM),$(SOURCE_GRAPH),$(SOURCE_GRAPH),,$(MARC_DIRS) $(TABLES) \
	  queries/marc.rq queries/tables.rq queries/tables.csv)

# The run writes these before its stamp, so make them newer than it.
$(RULE_OUTPUTS): graph/.rules-run
	@touch $@

# The second run. publishers.csv has a copy of its own, and isn't in queries/tables.csv,
# because it is made from graph/publications.ttl, which the first run writes.
graph/.enrich-run: $(if $(filter-out $(wildcard $(ENRICH_OUTPUTS)),$(ENRICH_OUTPUTS)),FORCE) \
$(RULE_GRAPHS) $(FROZEN) graph/source/enrich-tables.nt graph/.publishers-checked \
$(ENRICHMENT:%=rules/%.ttl) $(RUN_TOOLS)
	$(call run-rules,$(ENRICHMENT),$(RULE_GRAPHS) $(FROZEN) graph/source/enrich-tables.nt,\
	  graph/source/enrich-tables.nt,enrich-,$(RULE_GRAPHS) $(FROZEN) $(ENRICH_TABLES) \
	  queries/tables.rq queries/enrich-tables.csv)

$(ENRICH_OUTPUTS): graph/.enrich-run
	@touch $@

# The table of publishers (#197), which sources/publishers/build.py resolves from the
# credits mined out of graph/publications.ttl itself. It is committed and rebuilt by
# sources/Makefile (GNU Make >= 4.3), not here. So before rules/publishers.ttl runs,
# mine.py --check reads the publications again (~8 s), and fails if the table no longer has
# exactly their credits, or names a creator agent as agents.csv no longer does. A stale
# table would otherwise drop new publishers silently, or give a relabelled agent two
# labels.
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

# tools/fuzzy-match/marc_oclc.py is a copy of the OCLC rules for the review sheets,
# which read the records themselves. This fails the build if the two disagree on
# any record (~1 s), so that a change to one can't leave the other behind (#222).
graph/.oclc-checked: graph/identifiers.ttl tools/fuzzy-match/marc_oclc.py \
tools/staged-build/check_oclc.py tools/staged-build/check_copy.py
	python3 tools/staged-build/check_oclc.py $<
	@touch $@

# Sloane's records are in a frozen file, under the keys that their books had. When a dedup
# decision splits a book from its twin or merges two, the records don't follow, and the twin
# shows Sloane's record with no error (#212). check_held.py (~1 s) fails the build instead.
# The rules don't wait for it, because graph-baseline runs them without sources/zotero.
graph/.held-checked: sources/artists-books.csv sources/zotero/artists-books.csv \
sources/marc/artists-books-held-marc.xml sources/marc/artists-books-marc \
$(wildcard sources/marc/artists-books-marc/*.xml) \
tools/staged-build/check_held.py tools/staged-build/check_copy.py
	@mkdir -p graph
	python3 tools/staged-build/check_held.py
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

# ---- Comparing a build with main's (rules/README.md, "Changing a rule") -------

# What main builds, from its own queries and sources but with the tools
# installed here. Takes about 3 minutes. Rebuild it whenever main changes.
# sources/zotero is left out because it is large and no graph reads it. rules/
# is named only if $(BASELINE) has it, because git archive fails on a path that
# doesn't exist. The frozen graphs are copied beside the built ones, because the site is
# made from both. They are found by wildcard, as $(BASELINE)'s list may not be this one.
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
	mv graph/baseline/tree/graph/*.ttl graph/baseline/tree/sources/*.ttl graph/baseline/
	rm -r graph/baseline/tree graph/baseline/tree.tar
	git rev-parse $(BASELINE) > graph/baseline/commit

graph-diff: $(RULE_GRAPHS) $(ENRICHED_GRAPHS) $(FROZEN) | tools/jena/bin/riot
	@test "$$(cat graph/baseline/commit)" = "$$(git rev-parse $(BASELINE))" \
	  || { echo "graph/baseline is not from $(BASELINE); run make graph-baseline" >&2; exit 1; }
	python3 tools/staged-build/graph_diff.py graph/baseline $^

# Each rule set on a few records (tests/rules/), in our runner and in PurRDF.
# `make fixture NAME=titles OF="225WX3DB relators"` starts a new one.
test-rules: $(RUNNER)/.built tools/purrdf/venv/.installed | tools/jena/bin/riot
	tools/purrdf/venv/bin/python tools/staged-build/fixtures.py test \
	  --classpath '$(RUNNER):tools/jena/lib/*' $(if $(UPDATE),--update)

fixture: source-graph
	python3 tools/staged-build/fixtures.py extract $(NAME) $(OF)

# sources/citations.ttl is a committed frozen graph (issue #82, task 3) — no
# recipe; Fuseki loads it alongside the constructed graphs, so the site
# rebuilds when it changes.
web/site/index.html: \
$(FROZEN) \
$(RULE_OUTPUTS) \
$(ENRICH_OUTPUTS) \
$(wildcard web/*.yaml) \
$(wildcard web/queries/*.rq) \
$(wildcard web/templates/*.html) \
$(wildcard web/templates/*.json) \
$(wildcard web/templates/layouts/*.html) \
$(wildcard web/templates/includes/*.html) \
$(wildcard web/static/*) \
| graph/.oclc-checked graph/.held-checked tools/fuseki/fuseki-server tools/snowman/snowman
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
