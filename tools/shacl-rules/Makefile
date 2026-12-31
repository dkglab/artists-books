SHELL := /usr/bin/env bash
.SHELLFLAGS := -o pipefail -c

# The runner is compiled against the Jena that tools/jena pins and installs,
# so a Jena bump rebuilds it.
include ../jena/version.mk
JENA := ../jena/lib
CLASSES := classes-$(JENA_VERSION)

# The W3C test suite, pinned to a commit of github.com/w3c/data-shapes. Nothing
# watches this pin. To move it, change the commit and run `make test`.
W3C_COMMIT := 1dcbcbdf7bb5c8c887cca63bded4ef6666f8e439
W3C_TESTS := shacl12-test-suite/tests/inference-rules
SUITE := w3c-$(W3C_COMMIT)

.DELETE_ON_ERROR:

.PHONY: all test clean FORCE

all: $(CLASSES)/.built

$(CLASSES)/.built: Rules.java Skolemizer.java RulesTest.java | ../jena/bin/riot
	rm -rf classes-*
	javac -cp '$(JENA)/*' -d $(CLASSES) $^
	touch $@

# Always ask tools/jena, which knows whether the installed version is the pinned
# one. Without FORCE, a bump would compile against the old jars.
../jena/bin/riot: FORCE
	$(MAKE) -s -C ../jena

FORCE:

# One test parses a query of 4,000 triples. Jena's parser is recursive, and with the
# default stack it sometimes overflows ("bad sh:construct ...: null").
test: $(CLASSES)/.built $(SUITE)/.fetched
	java -Xss16m -cp '$(CLASSES):$(JENA)/*' RulesTest $(SUITE)/$(W3C_TESTS)

$(SUITE)/.fetched:
	rm -rf w3c-*
	mkdir $(SUITE)
	curl --fail -sSL https://codeload.github.com/w3c/data-shapes/tar.gz/$(W3C_COMMIT) \
	| tar xz -C $(SUITE) --strip-components 1 data-shapes-$(W3C_COMMIT)/$(W3C_TESTS)
	touch $@

clean:
	rm -rf classes-* w3c-*
