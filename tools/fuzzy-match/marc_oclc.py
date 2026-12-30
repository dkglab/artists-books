"""Which number in a MARC record is its OCLC number, and whose record it is (#222).

The rule is a copy of rule:oclc-number-001 and rule:oclc-number-035
(rules/identifiers.ttl), so the review sheets group on the same value the graph
carries. The build fails if the two disagree on any record
(tools/staged-build/check_oclc.py), so change them together:

- The 001 is an OCLC number only when it has an on/ocn/ocm prefix or the 003
  is "OCoLC". Most servers in the harvest waterfall put their own record id in
  001 (a K10plus PPN, an LC, LIBRIS or SIRSI id, an Alma MMS id), and reading
  the first digit run of a short one makes up an OCLC number. Of several 001s,
  one with the prefix comes before one without, and then the first.
- Otherwise the record's first 035 $a "(OCoLC)..." is used.
- Either way the number is the first digit run, leading zeros dropped, and at
  most 10 digits: a longer one is a local id.

A record whose 001 is not an OCLC number is still some catalogue's record, and
two books matched to the same one are as much a duplicate candidate as two
that share an OCLC number. record_id() names it by (server, 001).
"""
import re

NS = {"m": "http://www.loc.gov/MARC21/slim"}
OCLC_PREFIX = re.compile(r"\s*(on|ocn|ocm)", re.I)
OCLC_035 = re.compile(r"\s*\(OCoLC\)\D*(\d+)")


def _controls(rec, tag):
    """The values of the record's `tag` control fields, in order."""
    return [el.text for el in rec.iterfind(f"m:controlfield[@tag='{tag}']", NS) if el.text]


def _control(rec, tag):
    return next(iter(_controls(rec, tag)), "")


def _number(digits):
    n = digits.lstrip("0")
    return n if re.fullmatch(r"\d{1,10}", n) else ""


def oclc_001(rec):
    """The record's 001 that is an OCLC number (prefix, or 003 OCoLC), or ""."""
    c001s = _controls(rec, "001")
    if prefixed := [c001 for c001 in c001s if OCLC_PREFIX.match(c001)]:
        return prefixed[0]
    ours = any(re.sub(r"\s", "", c003) == "OCoLC" for c003 in _controls(rec, "003"))
    return c001s[0] if c001s and ours else ""


def oclc_number(rec):
    """The record's OCLC number, or "" when it has none."""
    m = re.search(r"\d+", oclc_001(rec))
    n = _number(m.group(0)) if m else ""
    if n:
        return n
    for sf in rec.iterfind("m:datafield[@tag='035']/m:subfield[@code='a']", NS):
        m = OCLC_035.match(sf.text or "")
        if m:
            return _number(m.group(1))  # the first (OCoLC) 035 only
    return ""


def server(rec):
    """The harvest server the record came from (999 $d), else its 003."""
    for sf in rec.iterfind("m:datafield[@tag='999']/m:subfield[@code='d']", NS):
        if (sf.text or "").strip():
            return sf.text.strip()
    return _control(rec, "003").strip()


def record_id(rec):
    """(server, 001) for a record with no OCLC 001, only a local record id, else None.

    Keyed by server rather than 003, because a server's 003 is not consistent
    (LC's records carry DLC or nothing)."""
    c001 = _control(rec, "001").strip()
    if not c001 or oclc_001(rec):
        return None
    src = server(rec)
    return (src, c001) if src else None


def record_url(rec):
    """A link to the record in its own catalogue, where there is a stable one."""
    rid = record_id(rec)
    if not rid:
        return ""
    src, c001 = rid
    if src == "k10plus":
        return f"https://kxp.k10plus.de/DB=2.1/PPNSET?PPN={c001}"
    if src == "libris":
        return f"https://libris.kb.se/bib/{c001}"
    if src == "lc":  # LC's 001 has no public permalink; its 010 LCCN does
        for sf in rec.iterfind("m:datafield[@tag='010']/m:subfield[@code='a']", NS):
            lccn = normalize_lccn(sf.text or "")
            if lccn:
                return f"https://lccn.loc.gov/{lccn}"
    return ""


def normalize_lccn(raw):
    """An LCCN in LC's normalized form, or "" when it isn't one.

    LC's rules (https://www.loc.gov/marc/lccn-namespace.html): drop blanks and
    anything from a "/" on (a "//r86" revision suffix), and zero-pad the serial
    after a hyphen to six digits."""
    s = re.sub(r"\s", "", raw).split("/")[0].lower()
    if "-" in s:
        prefix, _, serial = s.partition("-")
        s = prefix + serial.zfill(6) if serial.isdigit() else ""
    return s if re.fullmatch(r"[a-z]{0,3}\d{8,10}", s) else ""
