#!/usr/bin/env python3
"""Copy the MARC fields with the given tags, and their records, from the copy of the MARC.

    python3 tools/staged-build/extract_fields.py graph/source/marc.nt 340 650 > OUT.nt

For a query that needs only a few fields. arq takes about 18 s to load the whole copy, and
2 s for the headings. Every line is as it was, except that a record keeps no link to a
field that is left out.
"""
import sys

from ntriples import AB


def main():
    path, *tags = sys.argv[1:]
    tagged = tuple(f'<{AB}marc#tag> "{tag}" .\n' for tag in tags)
    link = f"<{AB}marc#field>"
    records = f"<{AB}marc/"
    with open(path, encoding="utf-8", newline="\n") as lines:
        fields = {line[:line.index(" ")] for line in lines if line.endswith(tagged)}
        if not fields:
            sys.exit(f"{path} has no field {' or '.join(tags)}")
        lines.seek(0)
        for line in lines:
            subject, predicate, rest = line.split(" ", 2)
            # marc/book/KEY is a record, marc/book/KEY/9 a field and marc/book/KEY/9/1 a subfield.
            depth = subject.count("/", len(records))
            if depth == 1:
                keep = predicate != link or rest.removesuffix(" .\n") in fields
            else:
                keep = (subject if depth == 2 else subject[:subject.rindex("/")] + ">") in fields
            if keep:
                sys.stdout.write(line)


if __name__ == "__main__":
    main()
