#!/usr/bin/env python3
"""Describe a build in RDF: the commit, the tools, and every input and output.

    python3 tools/staged-build/build_record.py --used PATH... --generated PATH... > graph/build.trig

Writes one prov:Activity, in a named graph of its own. It is kept apart from
the provenance of the triples because it differs in every build, and that
doesn't. A directory's digest is that of its `sha256sum *` listing. Outside a
git checkout, the record leaves out the commit. Run from the repo root.
"""
import argparse
import datetime
import glob
import hashlib
import os
import re
import subprocess
import sys

from ntriples import AB

REPO = "https://github.com/dkglab/artists-books"


def digest(path):
    if os.path.isdir(path):
        listing = "".join(f"{digest(os.path.join(path, name))}  {name}\n"
                          for name in sorted(os.listdir(path)))
        return hashlib.sha256(listing.encode()).hexdigest()
    # Not hashlib.file_digest: it needs Python 3.11, and macOS's python3 is 3.9.
    sha256 = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            sha256.update(chunk)
    return sha256.hexdigest()


def git(*args):
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout


def checkout(used):
    """(commit, the paths in used that differ from it), or (None, []) if there is
    no telling: in a downloaded copy of the repo, say, or without git."""
    try:
        # A copy inside another repository would give that one's commit.
        if git("rev-parse", "--show-prefix").strip():
            raise OSError("not the top of a git checkout")
        commit = git("rev-parse", "HEAD").strip()
        return commit, [line[3:] for line in git("status", "--porcelain", "--", *used).splitlines()]
    except (OSError, subprocess.CalledProcessError) as e:
        why = getattr(e, "stderr", None) or str(e)
        print(f"The build record leaves out the commit: {why.strip()}", file=sys.stderr)
        return None, []


def tools():
    """(name, version) of each, as installed rather than as pinned."""
    for name in ("jena", "sparql-anything"):
        stamp, = glob.glob(f"tools/{name}/version-*")
        yield name, stamp.partition("version-")[2].removeprefix("v")
    java = subprocess.run(["java", "-version"], check=True, capture_output=True, text=True).stderr
    yield "java", re.search(r'version "([^"]+)"', java)[1]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--used", nargs="+", required=True)
    parser.add_argument("--generated", nargs="+", required=True)
    args = parser.parse_args()

    now = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
    commit, changed = checkout(args.used)
    agents = [(f"tool/{name}-{version}", f"{name} {version}") for name, version in tools()]
    files = sorted(set(args.used + args.generated))
    used = [f"{REPO}/commit/{commit}"] if commit else []
    used += [f"file/{path}" for path in sorted(set(args.used))]

    def iris(refs):
        return " ,\n    ".join(f"<{ref}>" for ref in refs)

    print(f"""@base <{AB}> .
@prefix prov: <http://www.w3.org/ns/prov#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix schema: <https://schema.org/> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .

<graph/build> {{
<build/{now:%Y%m%dT%H%M%SZ}> a prov:Activity ;
  rdfs:label "Build of {now:%Y-%m-%d %H:%M} UTC" ;""")
    if not commit:
        print('  rdfs:comment "Not built from a git checkout, so the commit is not known." ;')
    if changed:
        print(f'  rdfs:comment "With uncommitted changes to {len(changed)} input path(s)." ;')
    print(f"""  prov:endedAtTime "{now.isoformat()}"^^xsd:dateTime ;
  prov:wasAssociatedWith {iris(ref for ref, _ in agents)} ;
  prov:used {iris(used)} ;
  prov:generated <graph/provenance> ,
    {iris("file/" + path for path in sorted(set(args.generated)))} .
""")
    for ref, label in agents:
        print(f'<{ref}> a prov:SoftwareAgent ; rdfs:label "{label}" .')
    for path in files:
        print(f'<file/{path}> a prov:Entity ; schema:sha256 "{digest(path)}" .')
    print("}")


if __name__ == "__main__":
    main()
