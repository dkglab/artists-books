#!/usr/bin/env python3
"""Cases for the MARC match review page: books whose harvested record may be
the wrong one (#191, #264).

The cases are listed by hand in match-review.csv, one row per book:

  canonicalKey  the book
  kind          wrong     a record #264 judged wrong, to confirm
                uncertain a record that may or may not be the book
                title     a right record whose display title was a judgement
                          call (#270)
                merge     a dedup merge kept as `same` that a person should
                          check (#267); the pair is read from
                          artists-books-split-decisions.csv
  issue         where the case came from
  question      what the reviewer is asked
  matchedBy     how the harvest found the record (ISBN, title, …), if known
  verdict, note  filled in by pull_verdicts.py from the page; a row with a
                verdict is settled and is left out of cases.json

Each case carries the book's Zotero fields (from artists-books.csv) and the
record now in artists-books-marc/, with its server (999 $d) and 001, which the
page saves with the verdict, so a reject row names the record the reviewer
actually saw. It also carries each of the book's source records' values of the
fields a reviewer may correct, read straight from zotero.sqlite (read-only), and
any rows of sources/zotero/corrections.csv already applied to them: Zotero is
never edited, a correction is a row in that overlay (written by the pull).

    python3 sources/marc/review_cases.py --out cases.json
"""
import argparse
import csv
import datetime
import json
import os
import re
import sqlite3
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
SOURCES = os.path.dirname(HERE)
NS = {"m": "http://www.loc.gov/MARC21/slim"}
CASES = os.path.join(HERE, "match-review.csv")
ZOTERO = os.path.join(SOURCES, "zotero", "zotero.sqlite")
# The fields the page offers to correct (a subset of dedup.py's CORRECTABLE).
CORRECTABLE = ["ISBN", "title", "date", "publisher", "place", "numPages", "edition", "series"]


def zotero_values(conn, token):
    """{field: value} of one source record ('3:KEY'), Zotero's own values."""
    lib, key = token.split(":", 1)
    marks = ",".join("?" * len(CORRECTABLE))
    rows = conn.execute(f"""
        SELECT f.fieldName, v.value FROM items i
        JOIN itemData d ON d.itemID = i.itemID
        JOIN fieldsCombined f ON f.fieldID = d.fieldID
        JOIN itemDataValues v ON v.valueID = d.valueID
        WHERE i.libraryID = ? AND i.key = ? AND f.fieldName IN ({marks})""",
        (int(lib), key, *CORRECTABLE))
    have = dict(rows.fetchall())
    return {f: have.get(f, "") for f in CORRECTABLE}


def read(path):
    if not os.path.exists(path):
        return []
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def clean(s):
    s = re.sub(r"\s+", " ", s or "").strip()
    return re.sub(r"\s*[/:;,=]\s*$", "", s).strip()


def subs(df, codes=None):
    return [(sf.get("code"), sf.text or "") for sf in df.findall("m:subfield", NS)
            if codes is None or sf.get("code") in codes]


def text(df, codes):
    return clean(" ".join(re.sub(r"\s+", " ", t).strip() for _, t in subs(df, codes)))


def oclc_of(c001, c003, dfs):
    """The OCLC number by the construct queries' rule (#222)."""
    m = re.fullmatch(r"(on|ocn|ocm)?(\d{1,10})", c001)
    if m and (m.group(1) or c003 == "OCoLC"):
        return m.group(2)
    for d in dfs:
        if d.get("tag") == "035":
            for _, x in subs(d, "a"):
                mm = re.match(r"\(OCoLC\)\D*(\d{1,10})\b", x.strip())
                if mm:
                    return mm.group(1)
    return ""


def marc(key):
    path = os.path.join(HERE, "artists-books-marc", f"{key}.xml")
    if not os.path.exists(path):
        return None
    rec = ET.parse(path).getroot().find("m:record", NS)
    cf = {c.get("tag"): (c.text or "") for c in rec.findall("m:controlfield", NS)}
    dfs = rec.findall("m:datafield", NS)
    tag = lambda t: [d for d in dfs if d.get("tag") == t]
    t245 = tag("245")
    names = []
    for t in ("100", "110", "111", "700", "710", "711"):
        for d in tag(t):
            if any(c == "5" for c, _ in subs(d)):
                continue  # copy-specific (#145)
            n, title = text(d, "abcdq"), text(d, "t")
            names.append(n + (f" — {title}" if title else ""))
    pub = [text(d, "abc") for d in tag("264") + tag("260")
           if d.get("tag") == "260" or d.get("ind2") == "1"]
    s999 = {}
    for d in tag("999"):
        for c, x in subs(d):
            s999.setdefault(c, x.strip())
    c008 = cf.get("008", "")
    c001 = cf.get("001", "").strip()
    return {
        "file": f"sources/marc/artists-books-marc/{key}.xml",
        "server": s999.get("d", ""),
        "controlNumber": c001,
        "oclc": oclc_of(c001, cf.get("003", "").strip(), dfs),
        "title": text(t245[0], "abnp") if t245 else "",
        "responsibility": text(t245[0], "c") if t245 else "",
        "names": names,
        "publication": "; ".join(pub),
        "date008": c008[7:11] if len(c008) > 11 else "",
        "extent": "; ".join(text(d, "abc") for d in tag("300")),
        "isbn": [clean(x) for d in tag("020") for _, x in subs(d, "a")],
        "series": [text(d, "av") for d in tag("490") + tag("830")][:3],
        "variants": [text(d, "abnp") for d in tag("246") + tag("740")][:4],
        "notes": [clean(x) for d in tag("500") + tag("520") for _, x in subs(d, "a")][:4],
    }


def zotero(b):
    m = re.search(r"\b(\d{4})\b", b.get("date", ""))
    return {
        "title": b.get("title", ""), "creators": b.get("creators", ""),
        "date": m.group(1) if m else "", "publisher": b.get("publisher", ""),
        "place": b.get("place", ""), "isbn": b.get("ISBN", ""),
        "pages": b.get("numPages", ""), "url": b.get("url", ""),
        "held": b.get("held", "") == "true", "sourceKeys": b.get("sourceKeys", ""),
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    books = {r["canonicalKey"]: r for r in read(os.path.join(SOURCES, "artists-books.csv"))}
    display = {r["canonicalKey"]: r for r in read(os.path.join(SOURCES, "titles", "display-titles.csv"))}
    rejected = {}
    for r in read(os.path.join(HERE, "artists-books-rejected.csv")):
        if not r["reason"].startswith("[review-page "):  # the page's own rows are the verdict
            rejected.setdefault(r["canonicalKey"], []).append(r)
    splits = read(os.path.join(SOURCES, "artists-books-split-decisions.csv"))
    corrections = {}
    for r in read(os.path.join(SOURCES, "zotero", "corrections.csv")):
        corrections.setdefault(r["sourceKey"], []).append(
            {k: r[k] for k in ("field", "was", "value", "note")})
    conn = sqlite3.connect(f"file:{ZOTERO}?mode=ro", uri=True)

    cases, skipped = [], 0
    for row in read(CASES):
        if row["verdict"]:
            skipped += 1
            continue
        key = row["canonicalKey"]
        b = books.get(key)
        if b is None:
            print(f"warning: {key} is not in artists-books.csv, left out")
            continue
        c = {"id": key, "kind": row["kind"], "issue": row["issue"],
             "question": row["question"], "matchedBy": row["matchedBy"],
             "zotero": zotero(b), "marc": marc(key)}
        tokens = [t for t in b["sourceKeys"].split("; ") if t]
        c["sources"] = [{"key": t, "values": zotero_values(conn, t),
                         "corrections": corrections.get(t, [])} for t in tokens]
        d = display.get(key)
        if d:
            c["display"] = {"mainTitle": d["mainTitle"], "subtitle": d["subtitle"], "note": d["note"]}
        if key in rejected:
            c["rejected"] = [{"server": r["server"], "controlNumber": r["controlNumber"],
                              "reason": r["reason"]} for r in rejected[key]]
        if row["kind"] == "merge":
            mine = {k for k in b["sourceKeys"].split("; ") if k}
            pair = next((s for s in splits if s["keyA"] in mine and s["keyB"] in mine), None)
            if pair is None:
                print(f"warning: no split decision pairs two of {key}'s source keys, left out")
                continue
            c["pair"] = {k: pair[k] for k in ("keyA", "keyB", "titleA", "titleB", "decision", "notes")}
        cases.append(c)

    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump({"generated": datetime.date.today().isoformat(),
                   "correctable": CORRECTABLE, "cases": cases},
                  fh, ensure_ascii=False, indent=1)
    print(f"{len(cases)} cases -> {args.out} ({skipped} settled)")


if __name__ == "__main__":
    main()
