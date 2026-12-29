.PHONY: all clean

# PurRDF, a second SHACL rules engine, which `make test-rules` uses to check
# that our rules don't depend on Jena (PLAN.md). It needs Python 3.13 or later.
all: venv/.installed

clean:
	rm -rf venv

# A stamp, because venv/bin/python is a link to the system's own Python.
venv/.installed: requirements.txt
	python3 -m venv venv
	./venv/bin/pip install --quiet --require-hashes -r requirements.txt
	touch $@
