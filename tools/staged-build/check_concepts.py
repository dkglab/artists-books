#!/usr/bin/env python3
"""Fail if a concept that is chosen by hand has an id that isn't a slug, or an added term
has no decision.

    python3 tools/staged-build/check_concepts.py

rules/construction.ttl and rules/subjects.ttl make a concept's IRI from the conceptId in
a decisions.csv. From one with a space in it, say, they can't, so every book would lose
that concept, with no error. The queries that build the schemes (build-scheme.rq) don't
notice either: they write an IRI that isn't valid. A term in construction/additions.csv
(#234) finds its concept by its cluster, so one with a mistyped cluster would be lost in the
same way. Run from the repo root.
"""
import csv
import re
import sys

DECISIONS = ("sources/construction/decisions.csv", "sources/subjects/decisions.csv")
ADDITIONS = "sources/construction/additions.csv"
SLUG = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")


def main():
    used, bad = 0, []
    for path in DECISIONS:
        with open(path, newline="", encoding="utf-8-sig") as lines:
            for row in csv.DictReader(lines):
                # The rules use only the rows with a "y".
                if row["include"] != "y":
                    continue
                used += 1
                if not SLUG.fullmatch(row["conceptId"] or ""):
                    bad.append((path, row["cluster"], row["conceptId"]))
    if bad:
        print("The conceptId of these rows is not a slug, such as accordion-fold:", file=sys.stderr)
        for path, cluster, concept in bad:
            print(f"  {path}: {cluster}: {concept!r}", file=sys.stderr)
        print("Use only a-z, 0-9 and single hyphens. Then rebuild the scheme:\n"
              "make -C sources construction-methods.ttl subject-terms.ttl", file=sys.stderr)
        sys.exit(1)
    with open(DECISIONS[0], newline="", encoding="utf-8-sig") as lines:
        decided = {row["cluster"] for row in csv.DictReader(lines)}
    with open(ADDITIONS, newline="", encoding="utf-8-sig") as lines:
        lost = [row for row in csv.DictReader(lines) if row["cluster"] not in decided]
    if lost:
        print(f"These rows of {ADDITIONS} have a cluster that is not in {DECISIONS[0]}:", file=sys.stderr)
        for row in lost:
            print(f"  {row['canonicalKey']}: {row['cluster']}", file=sys.stderr)
        print("Correct the cluster, or add a decision for it (include=n if it isn't decided yet).",
              file=sys.stderr)
        sys.exit(1)
    print(f"The concept ids of all {used:,} rows used in {' and '.join(DECISIONS)} are slugs")


if __name__ == "__main__":
    main()
