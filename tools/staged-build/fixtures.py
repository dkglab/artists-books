#!/usr/bin/env python3
"""Test each rule set on a few records, and compare with a committed result.

    make test-rules                      # every fixture in tests/rules/
    make test-rules UPDATE=1             # accept what the rules give now
    make fixture NAME=titles OF="225WX3DB 23XXDBF4 relators"

A fixture is a directory, tests/rules/<name>/:

  input.ttl     what the rules read: records and rows from graph/source/
  made-up.ttl   more of it, written by hand, for a case that no record has yet;
                only if there is one, and `make fixture` leaves it alone
  expected.ttl  every triple they should give, each annotated with the rule and
                the field or row it came from
  rules.ttl     the rules, only if they are not rules/<name>.ttl

The rules run in our runner and again in PurRDF, an independent engine, which
must infer the same. `make fixture` writes input.ttl: OF lists works by key, each
of which brings its MARC records and the table rows with its key in a cell, single
fields by key and position (225WX3DB/9), whole tables by name, and single rows as
they are in their IRIs (agents/5). Of what a work brings, it keeps only the fields
and the tables that the rules name in a dct:source. A rule that reads another, and
doesn't say so, finds nothing here. If the rules name another rule set's graph, such as
graph:works, it takes what that says of the works from graph/works.ttl.
"""
import argparse
import difflib
import os
import re
import subprocess
import sys
import tempfile
from collections import defaultdict

from ntriples import AB, RDF, SH, XSD, triples

HOME = "tests/rules"
PREFIXES = {
    "ab": AB,
    "bf": "http://id.loc.gov/ontologies/bibframe/",
    "bflc": "http://id.loc.gov/ontologies/bflc/",
    "foaf": "http://xmlns.com/foaf/0.1/",
    "m": AB + "marc#",
    "madsrdf": "http://www.loc.gov/mads/rdf/v1#",
    "owl": "http://www.w3.org/2002/07/owl#",
    "prov": "http://www.w3.org/ns/prov#",
    "rdf": RDF,
    "rdfs": "http://www.w3.org/2000/01/rdf-schema#",
    "rule": AB + "rule/",
    "schema": "https://schema.org/",
    "sh": SH,
    "t": AB + "table#",
    "wd": "http://www.wikidata.org/entity/",
    "xsd": XSD,
    "xyz": "http://sparql.xyz/facade-x/data/",
}
HEADER = f"@base <{AB}> .\n" + "".join(f"@prefix {p}: <{ns}> .\n" for p, ns in PREFIXES.items())


# ---- Turtle that is short enough to review ---------------------------------

def shorten(match):
    iri = match[1]
    for prefix, namespace in sorted(PREFIXES.items(), key=lambda item: -len(item[1])):
        if iri.startswith(namespace) and re.fullmatch(r"[A-Za-z_][\w-]*", iri[len(namespace):]):
            return f"{prefix}:{iri[len(namespace):]}"
    return f"<{iri.removeprefix(AB)}>"


def turtle(term):
    """An N-Triples term in Turtle, for a file that starts with HEADER."""
    if match := re.fullmatch(rf'"(-?[0-9]+)"\^\^<{XSD}integer>', term):
        return match[1]
    if term.startswith('"'):
        end = term.rindex('"') + 1
        return term[:end] + re.sub(r"<([^>]*)>", shorten, term[end:])
    return re.sub(r"<([^<>\s]+)>", shorten, term)


def write_turtle(rows):
    """rows are (subject, predicate, object, notes), the last a list of the
    strings to put in annotations. One predicate and object a line."""
    out, last = [HEADER], None
    for s, p, o, notes in rows:
        if s != last:
            out.append((" .\n" if last else "") + f"\n{turtle(s)}")
        else:
            out.append(" ;")
        out.append(f"\n  {'a' if p == f'<{RDF}type>' else turtle(p)} {turtle(o)}")
        out.extend(f"\n    {{| {note} |}}" for note in notes)
        last = s
    return "".join(out) + " .\n"


def natural(term):
    """Sort key that puts field 9 before field 10."""
    return [int(part) if part.isdigit() else part for part in re.split(r"(\d+)", term)]


def raw(path):
    """Like triples(), but with the literals' escapes left in, for writing."""
    with open(path, encoding="utf-8", newline="\n") as lines:
        return [line.rstrip("\n").removesuffix(" .").split(" ", 2) for line in lines]


def annotated(graph, provenance):
    """The rules' output as Turtle, each triple with its provenance."""
    # A rule can use one annotation, and so one reifier, for several triples.
    reified, said = defaultdict(list), defaultdict(list)
    for s, p, o in raw(provenance):
        if p == f"<{RDF}reifies>":
            reified[s].append(tuple(o.removeprefix("<<( ").removesuffix(" )>>").split(" ", 2)))
        else:
            said[s].append(f"{turtle(p)} {turtle(o)}")
    notes = defaultdict(list)
    for reifier, annotates in reified.items():
        note = " ; ".join(sorted(said.pop(reifier, [])))
        for triple in annotates:
            notes[triple].append(note)
    rows = [(s, p, o, sorted(notes.pop((s, p, o), []))) for s, p, o in raw(graph)]
    if said or notes:
        raise SystemExit(f"provenance about no triple in the graph: {[*said, *notes][:3]}")
    return write_turtle(sorted(rows, key=lambda row: [natural(term) for term in row[:3]]))


# ---- The commands ----------------------------------------------------------

def rules_file(name):
    own = f"{HOME}/{name}/rules.ttl"
    return own if os.path.exists(own) else f"rules/{name}.ttl"


def run_ours(name, rules, data, classpath, tmp):
    graph, provenance = f"{tmp}/graph.nt", f"{tmp}/provenance.nt"
    done = subprocess.run(
        ["java", "-cp", classpath, "Rules", "--rules", "rules/prefixes.ttl", "--rules", rules,
         "--rule-set", f"{AB}rule/{name}", *(arg for path in data for arg in ("--data", path)),
         "--out", graph, "--provenance", provenance],
        capture_output=True, text=True)
    if done.returncode:
        raise SystemExit(done.stderr)
    return graph, provenance


def run_purrdf(rules, data):
    try:
        import purrdf
    except ImportError:
        raise SystemExit("PurRDF is not installed; run this through `make test-rules`")
    text = "".join(open(path, encoding="utf-8").read() for path in ("rules/prefixes.ttl", rules))
    nt = subprocess.run(["tools/jena/bin/riot", "-q", "--output=nt", *data], check=True,
                        capture_output=True, encoding="utf-8").stdout
    return purrdf.shacl.apply_rules(nt, text, shapes_base=AB)["inferred"]


def test(name, classpath, update):
    """Whether the fixture passes."""
    folder, rules = f"{HOME}/{name}", rules_file(name)
    expected_file, problems = f"{folder}/expected.ttl", []
    data = [path for path in (f"{folder}/input.ttl", f"{folder}/made-up.ttl") if os.path.exists(path)]
    with tempfile.TemporaryDirectory() as tmp:
        graph, provenance = run_ours(name, rules, data, classpath, tmp)
        actual = annotated(graph, provenance)
        if update:
            with open(expected_file, "w", encoding="utf-8") as out:
                out.write(actual)
        expected = open(expected_file, encoding="utf-8").read() if os.path.exists(expected_file) else ""
        if actual != expected:
            problems += difflib.unified_diff(expected.splitlines(), actual.splitlines(),
                                             expected_file, "actual", lineterm="")
        # PurRDF gives one list, with the rules' own annotations among the data
        # and no sh:sourceRule, which it can't record from Python.
        ours = set(triples(graph)) | {t for t in triples(provenance) if not t[0].startswith(f"<{AB}derivation/")}
        with open(f"{tmp}/purrdf.nt", "w", encoding="utf-8") as out:
            out.write(run_purrdf(rules, data))
        theirs = set(triples(f"{tmp}/purrdf.nt"))
        problems += [f"only our runner infers: {' '.join(t)}" for t in sorted(ours - theirs)[:10]]
        problems += [f"only PurRDF infers: {' '.join(t)}" for t in sorted(theirs - ours)[:10]]
    print(f"{'FAIL' if problems else 'ok'}  {name}: {len(ours):,} triples")
    for line in problems:
        print("  " + line)
    return not problems


def extract(name, wanted):
    works = {w for w in wanted if re.fullmatch("[A-Z0-9]{8}", w)}
    fields = {w for w in wanted if re.fullmatch("[A-Z0-9]{8}/[0-9]+", w)}
    tables = set(wanted) - works - fields  # and single rows
    records = works | {w.split("/")[0] for w in fields}
    rows, found = defaultdict(list), set()
    for s, p, o in raw("graph/source/marc.nt"):
        track, key, *field = s.removeprefix(f"<{AB}marc/").rstrip(">").split("/")
        if key in works or key in records and (not field or f"{key}/{field[0]}" in fields):
            rows[s].append((p, o))
            found |= {key, "/".join([key, *field[:1]])}
    # Leave out the fields with a tag that the rules don't name, then every link to
    # a field that is not here.
    with open(rules_file(name), encoding="utf-8") as file:
        rules = file.read()
    tags, named_tables, graphs = (
        set(re.findall(rf"\b{prefix}:([\w-]+)", rules)) for prefix in ("marctag", "table", "graph"))
    unread = {s for s, cells in rows.items() for p, o in cells
              if p == f"<{AB}marc#tag>" and o.strip('"') not in tags}
    rows = {s: cells for s, cells in rows.items()
            if s not in unread and s.rpartition("/")[0] + ">" not in unread}
    rows = {s: [(p, o) for p, o in cells if p != f"<{AB}marc#field>" or o in rows]
            for s, cells in rows.items()}
    table_rows = defaultdict(list)
    for path in ("graph/source/tables.nt", "graph/source/enrich-tables.nt"):
        for s, p, o in raw(path):
            table_rows[s].append((p, o))
    for s, cells in table_rows.items():
        row = s.removeprefix(f"<{AB}table/").rstrip(">")
        table = row.split("/")[0]
        named = {row, table} & tables
        # The keys of the works wanted, in a table that the rules read, or the key of a
        # field wanted and its position. Any other number, such as a book's numPages, is
        # not a position.
        values = {o.strip('"') for _, o in cells} if table in named_tables else set()
        positions = {o.strip('"') for p, o in cells if p == f"<{PREFIXES['xyz']}position>"}
        if named or values & works or any(
                key in values and position in positions for key, position in (f.split("/") for f in fields)):
            rows[s] = cells
            found |= named | values & works
    # What other rule sets say of the works in those rows. The rules make their own
    # graph themselves.
    listed = {o.strip('"') for cells in rows.values() for p, o in cells
              if p == f"<{PREFIXES['xyz']}canonicalKey>"}
    for graph in sorted(graphs - {name}):
        path = f"graph/{graph}.ttl"
        if not os.path.exists(path):
            raise SystemExit(f"the rules read {path}, which isn't built: run make {path}")
        for s, p, o in raw(path):
            if s.startswith(f"<{AB}work/") and s.removeprefix(f"<{AB}work/").rstrip(">") in listed:
                rows.setdefault(s, []).append((p, o))
    if missing := set(wanted) - found:
        raise SystemExit(f"not in graph/source/: {', '.join(sorted(missing))}")
    os.makedirs(f"{HOME}/{name}", exist_ok=True)
    with open(f"{HOME}/{name}/input.ttl", "w", encoding="utf-8") as out:
        out.write(write_turtle((s, p, o, []) for s in sorted(rows, key=natural) for p, o in sorted(rows[s])))
    print(f"wrote {HOME}/{name}/input.ttl")


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    p = commands.add_parser("test")
    p.add_argument("--classpath", required=True)
    p.add_argument("--update", action="store_true")
    p = commands.add_parser("extract")
    p.add_argument("name")
    p.add_argument("wanted", nargs="+")
    args = parser.parse_args()
    if args.command == "extract":
        return extract(args.name, args.wanted)
    names = sorted(entry.name for entry in os.scandir(HOME) if entry.is_dir())
    # Every rule set needs a fixture.
    untested = {f.removesuffix(".ttl") for f in os.listdir("rules") if f.endswith(".ttl")} - {"prefixes", "shape", *names}
    for name in sorted(untested):
        print(f"FAIL  {name}: rules/{name}.ttl has no fixture in {HOME}/{name}/")
    results = [test(name, args.classpath, args.update) for name in names]
    if untested or not all(results):
        sys.exit(1)


if __name__ == "__main__":
    main()
