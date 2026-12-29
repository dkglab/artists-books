#!/usr/bin/env python3
"""Compare all the constructed graphs with a baseline build, as one dataset.

    python3 tools/staged-build/graph_diff.py BASELINE_DIR GRAPH.ttl...

Compares the union of BASELINE_DIR/*.ttl with the union of the given graphs, so
a triple that moves from one file to another is no difference, and one that is
lost between two is. Prints a summary by property, writes every difference to
graph/diff.txt ("-" only in the baseline, "+" only in the new build), and exits
with status 1 if there is any.
"""
import glob
import subprocess
import sys
from collections import Counter

RIOT = "tools/jena/bin/riot"
OUT = "graph/diff.txt"


def union(paths):
    """The graphs' triples as canonical N-Triples lines."""
    if not paths:
        sys.exit("no graphs to compare; has `make graph-baseline` been run?")
    lines = set(subprocess.run([RIOT, "-q", "--output=nt", *paths], check=True,
                               stdout=subprocess.PIPE, encoding="utf-8").stdout.splitlines())
    if any(line.startswith("_:") or " _:" in line.split('"')[0] for line in lines):
        sys.exit("a graph has blank nodes, so its lines can't be compared")
    return lines


def main():
    baseline, *graphs = sys.argv[1:]
    old, new = union(sorted(glob.glob(f"{baseline}/*.ttl"))), union(graphs)
    removed, added = old - new, new - old
    with open(OUT, "w", encoding="utf-8") as out:
        # Sorted by triple, so a changed value's two lines are together.
        for line, sign in sorted([(t, "-") for t in removed] + [(t, "+") for t in added]):
            print(sign, line, file=out)
    print(f"{len(old):,} triples in the baseline, {len(new):,} in this build: "
          f"{len(removed):,} removed, {len(added):,} added")
    if removed or added:
        counts = {sign: Counter(t.split(" ", 2)[1] for t in triples)
                  for sign, triples in (("-", removed), ("+", added))}
        for p in sorted(counts["-"] | counts["+"]):
            print(f"  -{counts['-'][p]:<7,} +{counts['+'][p]:<7,} {p}")
        sys.exit(f"every difference is in {OUT}")


if __name__ == "__main__":
    main()
