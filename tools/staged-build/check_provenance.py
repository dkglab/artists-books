#!/usr/bin/env python3
"""Fail unless the provenance accounts for everything the rules built.

    python3 tools/staged-build/check_provenance.py PROVENANCE.nt --graphs GRAPH.ttl... \\
      --sources COPY.nt...

Checks that every triple of the graphs has a sh:sourceRule, that nothing else
does, and that every prov:wasDerivedFrom names a field or row that the source
copies have. The files are those the rules runner and SPARQL Anything write,
one triple a line.
"""
import argparse
import sys

from ntriples import PROV, RDF, SH, triples


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("provenance")
    parser.add_argument("--graphs", nargs="+", required=True)
    parser.add_argument("--sources", nargs="+", required=True)
    args = parser.parse_args()

    reified, with_rule, cited = {}, set(), {}
    for s, p, o in triples(args.provenance):
        if p == f"<{RDF}reifies>":
            reified[s] = o.removeprefix("<<( ").removesuffix(" )>>")
        elif p == f"<{SH}sourceRule>":
            with_rule.add(s)
        elif p == f"<{PROV}wasDerivedFrom>":
            cited.setdefault(o, s)

    built = set()
    for path in args.graphs:
        with open(path, encoding="utf-8", newline="\n") as lines:
            built.update(line.rstrip("\n").removesuffix(" .") for line in lines)
    explained = {reified[d] for d in with_rule}

    missing = dict(cited)
    for path in args.sources:
        with open(path, encoding="utf-8", newline="\n") as lines:
            for line in lines:
                missing.pop(line[:line.index(" ")], None)

    failed = False
    for label, wrong in (("triples have no sh:sourceRule", built - explained),
                         ("sh:sourceRules are for a triple in no graph", explained - built),
                         ("sources cited do not exist", missing.keys())):
        if wrong:
            failed = True
            print(f"{len(wrong)} {label}, for example:", file=sys.stderr)
            for example in sorted(wrong)[:5]:
                print(f"  {example}", file=sys.stderr)
    if failed:
        sys.exit(1)
    print(f"{args.provenance}: {len(built):,} triples each have a source rule, "
          f"and all {len(cited):,} sources cited exist")


if __name__ == "__main__":
    main()
