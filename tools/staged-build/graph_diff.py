#!/usr/bin/env python3
"""Compare all the graphs, constructed and frozen, with a baseline build, as one dataset.

    python3 tools/staged-build/graph_diff.py [--markdown FILE] BASELINE_DIR GRAPH.ttl...

Compares the union of BASELINE_DIR/*.ttl with the union of the given graphs, so
a triple that moves from one file to another is no difference, and one that is
lost between two is. Prints a summary by property, writes every difference to
graph/diff.txt ("-" only in the baseline, "+" only in the new build), and exits
with status 1 if there is any.

With --markdown, also writes the summary and the first differences to FILE, for CI to
post on a pull request, and exits with status 0 whether or not there are differences.
"""
import argparse
import glob
import re
import subprocess
import sys
from collections import Counter

RIOT = "tools/jena/bin/riot"
OUT = "graph/diff.txt"
PREFIXES = "rules/prefixes.ttl"
# GitHub refuses a comment of more than 65,536 characters.
SAMPLE_LINES, LINE_CHARS = 100, 400


def union(paths):
    """The graphs' triples as canonical N-Triples lines."""
    if not paths:
        sys.exit("no graphs to compare; has `make graph-baseline` been run?")
    lines = set(subprocess.run([RIOT, "-q", "--output=nt", *paths], check=True,
                               stdout=subprocess.PIPE, encoding="utf-8").stdout.splitlines())
    if any(line.startswith("_:") or " _:" in line.split('"')[0] for line in lines):
        sys.exit("a graph has blank nodes, so its lines can't be compared")
    return lines


def shortener():
    """A function that abbreviates the IRIs in some text, only to make it easier to read."""
    with open(PREFIXES, encoding="utf-8") as f:
        found = re.findall(r'sh:prefix "(\w+)"\s*;\s*sh:namespace "([^"]+)"', f.read())
    # The longest first: one namespace can start with another.
    found.sort(key=lambda pair: -len(pair[1]))

    def shorten(text):
        for prefix, namespace in found:
            text = re.sub(f"<{re.escape(namespace)}([^<> ]*)>", rf"{prefix}:\1", text)
        return text
    return shorten


def markdown(total, counts, differences):
    """The summary as Markdown. `differences` are the lines of OUT."""
    if not differences:
        return f"**The graphs are unchanged** ({total:,} triples).\n"
    shorten = shortener()
    removed, added = (sum(counts[sign].values()) for sign in "-+")
    lines = [f"**Triples: {removed:,} removed, {added:,} added.** This build has {total:,}.", "",
             "| Property | Removed | Added |", "|---|--:|--:|"]
    lines += [f"| `{shorten(p)}` | {counts['-'][p]:,} | {counts['+'][p]:,} |"
              for p in sorted(counts["-"] | counts["+"])]
    sample = [shorten(line) for line in differences[:SAMPLE_LINES]]
    sample = [s if len(s) <= LINE_CHARS else s[:LINE_CHARS] + "…" for s in sample]
    which = ("Every difference" if len(differences) <= SAMPLE_LINES
             else f"The first {SAMPLE_LINES} of {len(differences):,} differences")
    lines += ["", f"<details><summary>{which}</summary>", "",
              "```diff", *sample, "```", "", "</details>"]
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--markdown", metavar="FILE")
    parser.add_argument("baseline")
    parser.add_argument("graphs", nargs="+")
    args = parser.parse_args()
    old, new = union(sorted(glob.glob(f"{args.baseline}/*.ttl"))), union(args.graphs)
    removed, added = old - new, new - old
    # Sorted by triple, so a changed value's two lines are together.
    differences = [f"{sign} {line}" for line, sign in
                   sorted([(t, "-") for t in removed] + [(t, "+") for t in added])]
    with open(OUT, "w", encoding="utf-8") as out:
        for line in differences:
            print(line, file=out)
    print(f"{len(old):,} triples in the baseline, {len(new):,} in this build: "
          f"{len(removed):,} removed, {len(added):,} added")
    counts = {sign: Counter(t.split(" ", 2)[1] for t in triples)
              for sign, triples in (("-", removed), ("+", added))}
    if args.markdown:
        with open(args.markdown, "w", encoding="utf-8") as f:
            f.write(markdown(len(new), counts, differences))
    if differences:
        for p in sorted(counts["-"] | counts["+"]):
            print(f"  -{counts['-'][p]:<7,} +{counts['+'][p]:<7,} {p}")
        print(f"every difference is in {OUT}", file=sys.stderr)
        if not args.markdown:
            sys.exit(1)


if __name__ == "__main__":
    main()
