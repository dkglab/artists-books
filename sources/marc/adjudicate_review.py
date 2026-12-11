#!/usr/bin/env python3
"""Re-query one server for the review.tsv rows that failed title verification and dump
each candidate's decoded 245/author/year next to the CSV row, so the genuine
false-negatives can be picked out by hand (issue #84, step 3).

Resumable: appends to candidates.jsonl and skips keys already present. Fetches
more candidates per probe than the harvest trusts (show_n=10 at every rank), since the whole
point is to see the ones verify_title never got to look at.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import marc_harvest as mh

# Harvest state for the run being adjudicated: harvest/<stem>.csv plus the
# gitignored harvest/<stem>/ state dir the run wrote.
HERE = os.path.dirname(os.path.abspath(__file__))
STEM = os.environ.get("STEM", "scad-residual")
SERVER = os.environ.get("SERVER", "scad")
STATE = os.path.join(HERE, "harvest")
OUT = os.environ.get("OUT") or os.path.join(STATE, f"{STEM}-candidates.jsonl")
REVIEW = os.path.join(STATE, STEM, "review.tsv")
# The run's CSV: harvest/<stem>.csv for a residual run, or set CSV= for a run
# keyed straight off a committed list (the main run reads ../artists-books.csv).
CSV = os.environ.get("CSV") or os.path.join(STATE, f"{STEM}.csv")
# Optional committed record directory: skip rejects that a later server in the
# waterfall has since resolved, so only books still missing MARC are re-queried.
HAVE = os.environ.get("HAVE")
# Deliberately wider than the harvest's show_n=3: the whole point is to see the
# candidates verify_title never got to look at (one of the 12 SCAD recoveries was
# ranked 4th of 7 hits).
SHOW_N = 10
BATCH = 10


def reject_keys():
    """Keys with a failed title verification among their review reasons at
    SERVER -- the true rejects. select_record joins several reasons with "; ". Rows reading "N candidates; verified one" were accepted. A
    multi-server run's review.tsv mixes every server's rows, hence the filter."""
    have = ({f[:-4] for f in os.listdir(HAVE) if f.endswith(".xml")}
            if HAVE else set())
    keys = []
    with open(REVIEW) as fh:
        for line in fh:
            parts = line.rstrip("\n").split("\t")
            if (len(parts) >= 5 and parts[1] == SERVER
                    and "title hits failed verification" in parts[4].split("; ")
                    and parts[0] not in have):
                keys.append(parts[0])
    return keys


def main():
    limit = int(sys.argv[1]) if len(sys.argv) > 1 else None

    cfg = mh.make_cfg(CSV, os.path.join(STATE, f"{STEM}.zip"))
    rows = mh.read_rows(cfg)
    rowmap = {mh.row_key(r): r for r in rows}
    server = next(s for s in mh.SERVERS if s["name"] == SERVER)

    done = set()
    if os.path.exists(OUT):
        with open(OUT) as fh:
            for line in fh:
                done.add(json.loads(line)["key"])

    wanted = [k for k in reject_keys() if k not in done]
    if limit:
        wanted = wanted[:limit]
    print(f"rejects={len(reject_keys())} done={len(done)} this_run={len(wanted)}",
          flush=True)

    targets = dict(mh.server_targets(rows, server))
    batch = [(k, targets[k]) for k in wanted if k in targets]

    for i in range(0, len(batch), BATCH):
        chunk = batch[i:i + BATCH]
        # Dispatch on the server's protocol, as harvest() does -- the rejects
        # being adjudicated may come from any of the three transports.
        proto = server.get("protocol", "z3950")
        if proto == "sru":
            results = mh.run_sru(cfg, server, chunk, SHOW_N)
        elif proto == "ehive":
            results = mh.run_ehive(cfg, server, chunk, SHOW_N)
        else:
            results = mh.run_zoom(cfg, server, chunk, SHOW_N)
        if results is None:
            print(f"batch {i // BATCH}: driver timeout, stopping", flush=True)
            break
        with open(OUT, "a") as fh:
            for key, probelist in results:
                row = rowmap[key]
                cands = []
                for keytype, value, count, recs in probelist:
                    for rec in recs:
                        title, main, authors, year = mh.decode_record(cfg, rec)
                        cands.append({
                            "keytype": keytype, "probe": value, "hits": count,
                            "title": title, "main": main,
                            "authors": authors, "year": year,
                            "marc": rec.decode("utf-8", "replace"),
                        })
                fh.write(json.dumps({
                    "key": key,
                    "csv_title": row.get("title", ""),
                    "csv_creators": row.get("creators", ""),
                    "csv_date": row.get("date", ""),
                    "csv_publisher": row.get("publisher", ""),
                    "candidates": cands,
                }) + "\n")
        print(f"batch {i // BATCH + 1}/{(len(batch) + BATCH - 1) // BATCH} done",
              flush=True)


if __name__ == "__main__":
    main()
