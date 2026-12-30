"""Read N-Triples as Jena and SPARQL Anything write it: one triple a line."""
import re

AB = "https://dkglab.github.io/ns/artists-books/"
PROV = "http://www.w3.org/ns/prov#"
RDF = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"
SH = "http://www.w3.org/ns/shacl#"
XSD = "http://www.w3.org/2001/XMLSchema#"

ESCAPE = re.compile(r'\\(?:u([0-9A-Fa-f]{4})|U([0-9A-Fa-f]{8})|(.))')
CHARACTERS = {"t": "\t", "b": "\b", "n": "\n", "r": "\r", "f": "\f"}


def unescape(text):
    if "\\" not in text:
        return text
    return ESCAPE.sub(lambda m: chr(int(m[1] or m[2], 16)) if m[1] or m[2]
                      else CHARACTERS.get(m[3], m[3]), text)


def triples(path):
    """Yield (subject, predicate, object) for each line. IRIs keep their angle
    brackets, and a literal its quotes and datatype, with escapes undone."""
    with open(path, encoding="utf-8", newline="\n") as lines:
        for line in lines:
            s, p, o = line.rstrip("\n").removesuffix(" .").split(" ", 2)
            yield s, p, unescape(o) if o[0] == '"' else o
