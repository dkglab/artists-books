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

.PHONY: all test clean

all: $(CLASSES)/.built

$(CLASSES)/.built: Rules.java RulesTest.java | ../jena/bin/riot
	rm -rf classes-*
	javac -cp '$(JENA)/*' -d $(CLASSES) $^
	touch $@

../jena/bin/riot:
	$(MAKE) -C ../jena

test: $(CLASSES)/.built $(SUITE)/.fetched
	java -cp '$(CLASSES):$(JENA)/*' RulesTest $(SUITE)/$(W3C_TESTS)

$(SUITE)/.fetched:
	rm -rf w3c-*
	mkdir $(SUITE)
	curl --fail -sSL https://codeload.github.com/w3c/data-shapes/tar.gz/$(W3C_COMMIT) \
	| tar xz -C $(SUITE) --strip-components 1 data-shapes-$(W3C_COMMIT)/$(W3C_TESTS)
	touch $@

clean:
	rm -rf classes-* w3c-*
