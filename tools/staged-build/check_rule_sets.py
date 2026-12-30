#!/usr/bin/env python3
"""Fail unless the rule sets are the ones that the build runs.

    python3 tools/staged-build/check_rule_sets.py graph/rules.nt NAME...

The build runs rule:<name> for each file rules/<name>.ttl, and the NAMEs are
those of the files. It would leave out any other rule set, with no error.
"""
import sys

from ntriples import AB, RDF, SH, triples


def main():
    path, *names = sys.argv[1:]
    expected = {f"{AB}rule/{name}" for name in names}
    found = {s.strip("<>") for s, p, o in triples(path)
             if p == f"<{RDF}type>" and o == f"<{SH}RuleSet>"}
    for iri in sorted(found - expected):
        name = iri.rpartition("/")[2]
        print(f"rule:{name} would never run, because there is no rules/{name}.ttl", file=sys.stderr)
    for iri in sorted(expected - found):
        name = iri.rpartition("/")[2]
        print(f"rules/{name}.ttl must have a rule set named rule:{name}", file=sys.stderr)
    if found != expected:
        sys.exit(1)


if __name__ == "__main__":
    main()
