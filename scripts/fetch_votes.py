#!/usr/bin/env python3
"""Fetch Rep. Andrea Salinas's (D-OR-6, bioguide S001226) full House roll-call
history from the Clerk of the House EVS XML feed and write it to CSV + JSON.

Source: https://clerk.house.gov/evs/{year}/roll{NNN}.xml

The script is incremental: previously fetched votes are cached in
data/salinas_votes.json and only new roll numbers are requested on re-runs.
Pass --full to refetch everything (e.g. to pick up vote corrections).

The votes of the progressive benchmark members listed in
config/benchmarks.json (the liberal benchmark member plus a small bloc) are
recorded on every roll call
under "benchmark_votes". Records that predate a benchmark change are refetched
automatically, so editing that file needs no --full run.

Only Python stdlib is used.
"""

import argparse
import concurrent.futures
import csv
import datetime
import json
import re
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

BIOGUIDE_ID = "S001226"
MEMBER_NAME = "Andrea Salinas"
FIRST_YEAR = 2023  # sworn in Jan 3, 2023 (118th Congress)
BASE_URL = "https://clerk.house.gov/evs/{year}/roll{num:03d}.xml"
ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
BENCHMARKS_PATH = ROOT / "config" / "benchmarks.json"
JSON_PATH = DATA_DIR / "salinas_votes.json"
CSV_PATH = DATA_DIR / "salinas_votes.csv"
MAX_WORKERS = 12
# Stop sweeping a year after this many consecutive missing roll numbers.
MISS_LIMIT = 5
# Since 2026-10 the Clerk answers HTTP 200 with a stub body like
# <xml>Error sanitizing file "roll315.xml". Please try again.</xml> instead of a
# 404 for roll numbers that don't exist yet. Retry it a few times in case it is
# transient on a real roll, then treat it as missing.
NOT_AVAILABLE_RETRIES = 3
NOT_AVAILABLE_DELAY = 2  # seconds


class RollNotAvailable(Exception):
    """The Clerk returned a non-roll-call document for this roll number."""


def load_benchmark_ids():
    """Bioguide IDs whose votes are captured alongside Salinas's (primary first)."""
    if not BENCHMARKS_PATH.exists():
        return []
    with open(BENCHMARKS_PATH) as f:
        cfg = json.load(f)
    ids = [cfg["primary"]["id"]] if cfg.get("primary") else []
    ids += [m["id"] for m in cfg.get("bloc", []) if m["id"] not in ids]
    return ids


# Bump when parse_vote_xml starts capturing a new field; older cached records
# are then refetched automatically on the next incremental run.
RECORD_SCHEMA = 2

BENCHMARK_IDS = load_benchmark_ids()
PRIMARY_ID = BENCHMARK_IDS[0] if BENCHMARK_IDS else ""

CSV_COLUMNS = [
    "year",
    "roll",
    "date",
    "time",
    "congress",
    "session",
    "bill",
    "question",
    "subject",
    "amendment_author",
    "vote_type",
    "salinas_vote",
    "benchmark_vote",
    "bloc_yea",
    "bloc_nay",
    "dem_yea",
    "dem_nay",
    "dem_present",
    "dem_nv",
    "rep_yea",
    "rep_nay",
    "rep_present",
    "rep_nv",
    "ind_yea",
    "ind_nay",
    "ind_present",
    "ind_nv",
    "total_yea",
    "total_nay",
    "total_present",
    "total_nv",
    "party_breakdown",
    "result",
    "passed",
]

MONTHS = {
    "Jan": 1, "Feb": 2, "Mar": 3, "Apr": 4, "May": 5, "Jun": 6,
    "Jul": 7, "Aug": 8, "Sep": 9, "Oct": 10, "Nov": 11, "Dec": 12,
}


def parse_action_date(raw):
    """Clerk dates look like '3-Jan-2023' -> ISO 'YYYY-MM-DD'."""
    m = re.match(r"(\d{1,2})-([A-Za-z]{3})-(\d{4})", raw or "")
    if not m:
        return raw or ""
    day, mon, year = int(m.group(1)), MONTHS.get(m.group(2), 0), int(m.group(3))
    if not mon:
        return raw
    return f"{year:04d}-{mon:02d}-{day:02d}"


def normalize_bill(legis_num):
    """'H R 1234' -> 'H.R. 1234', 'S 5' -> 'S. 5', 'QUORUM' left as-is."""
    if not legis_num:
        return ""
    s = legis_num.strip()
    m = re.match(r"^([A-Z][A-Z .]*?)\s+(\d+)$", s)
    if not m:
        return s
    prefix = m.group(1).replace(" ", "").replace("..", ".")
    pretty = {
        "HR": "H.R.", "S": "S.", "HRES": "H.Res.", "SRES": "S.Res.",
        "HJRES": "H.J.Res.", "SJRES": "S.J.Res.",
        "HCONRES": "H.Con.Res.", "SCONRES": "S.Con.Res.",
    }.get(prefix.replace(".", ""), prefix)
    return f"{pretty} {m.group(2)}"


def fetch_url(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": "rep-tracker/1.0 (voting-record research)"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def fetch_roll(year, num):
    """Return parsed vote dict, or None if the roll number does not exist."""
    url = BASE_URL.format(year=year, num=num)
    for attempt in range(NOT_AVAILABLE_RETRIES):
        try:
            raw = fetch_url(url)
            return parse_vote_xml(raw, year, num)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if attempt == NOT_AVAILABLE_RETRIES - 1:
                raise
        except RollNotAvailable:
            if attempt == NOT_AVAILABLE_RETRIES - 1:
                return None
            time.sleep(NOT_AVAILABLE_DELAY)
        except (urllib.error.URLError, TimeoutError, ET.ParseError):
            if attempt == NOT_AVAILABLE_RETRIES - 1:
                raise
    return None


def parse_vote_xml(raw, year, num):
    root = ET.fromstring(raw)
    meta = root.find("vote-metadata")
    if root.tag != "rollcall-vote" or meta is None:
        raise RollNotAvailable((root.text or root.tag).strip()[:120])

    def get(tag):
        el = meta.find(tag)
        return (el.text or "").strip() if el is not None and el.text else ""

    record = {
        "year": year,
        "roll": num,
        "date": parse_action_date(get("action-date")),
        "time": (meta.findtext("action-time") or "").strip(),
        "congress": get("congress"),
        "session": get("session"),
        "bill": normalize_bill(get("legis-num")),
        "question": get("vote-question"),
        "subject": get("vote-desc"),
        # Amendment votes carry no vote-desc; the sponsor is the only clue.
        "amendment_num": get("amendment-num"),
        "amendment_author": get("amendment-author"),
        "vote_type": get("vote-type"),
        "result": get("vote-result"),
    }

    # Party totals
    parties = {"Democratic": "dem", "Republican": "rep", "Independent": "ind"}
    for key in parties.values():
        for f in ("yea", "nay", "present", "nv"):
            record[f"{key}_{f}"] = 0
    totals = meta.find("vote-totals")
    if totals is not None:
        for tp in totals.findall("totals-by-party"):
            pname = (tp.findtext("party") or "").strip()
            key = parties.get(pname)
            if not key:
                continue
            record[f"{key}_yea"] = int(tp.findtext("yea-total") or 0)
            record[f"{key}_nay"] = int(tp.findtext("nay-total") or 0)
            record[f"{key}_present"] = int(tp.findtext("present-total") or 0)
            record[f"{key}_nv"] = int(tp.findtext("not-voting-total") or 0)
        tv = totals.find("totals-by-vote")
        record["total_yea"] = int(tv.findtext("yea-total") or 0) if tv is not None else 0
        record["total_nay"] = int(tv.findtext("nay-total") or 0) if tv is not None else 0
        record["total_present"] = int(tv.findtext("present-total") or 0) if tv is not None else 0
        record["total_nv"] = int(tv.findtext("not-voting-total") or 0) if tv is not None else 0
    else:
        record["total_yea"] = record["total_nay"] = 0
        record["total_present"] = record["total_nv"] = 0

    record["party_breakdown"] = (
        f"D {record['dem_yea']}-{record['dem_nay']}; "
        f"R {record['rep_yea']}-{record['rep_nay']}; "
        f"I {record['ind_yea']}-{record['ind_nay']}"
    )
    record["passed"] = "Pass" if record["result"].lower().startswith(("passed", "agreed")) else "Fail"

    # Individual votes: Salinas + progressive benchmark members. A member who
    # was not seated for the roll is recorded as "" so the record is complete.
    wanted = {BIOGUIDE_ID, *BENCHMARK_IDS}
    found = {}
    vote_data = root.find("vote-data")
    if vote_data is not None:
        for rv in vote_data.findall("recorded-vote"):
            leg = rv.find("legislator")
            mid = leg.get("name-id") if leg is not None else None
            if mid in wanted:
                found[mid] = (rv.findtext("vote") or "").strip()
    record["salinas_vote"] = found.get(BIOGUIDE_ID, "")
    record["benchmark_votes"] = {mid: found.get(mid, "") for mid in BENCHMARK_IDS}
    add_benchmark_summary(record)
    record["schema"] = RECORD_SCHEMA
    return record


YEA_WORDS = ("Yea", "Aye")
NAY_WORDS = ("Nay", "No")


def add_benchmark_summary(record):
    """Flat CSV-friendly columns derived from benchmark_votes."""
    bv = record.get("benchmark_votes", {})
    record.pop("aoc_vote", None)  # pre-rename field
    record["benchmark_vote"] = bv.get(PRIMARY_ID, "")
    bloc = [v for mid, v in bv.items() if mid != PRIMARY_ID]
    record["bloc_yea"] = sum(v in YEA_WORDS for v in bloc)
    record["bloc_nay"] = sum(v in NAY_WORDS for v in bloc)


def needs_benchmark_refresh(record):
    if record.get("schema", 1) < RECORD_SCHEMA:
        return True
    return any(mid not in record.get("benchmark_votes", {}) for mid in BENCHMARK_IDS)


def sweep_year(year, start_roll, log=print):
    """Fetch rolls for a year starting at start_roll until MISS_LIMIT
    consecutive misses. Returns list of vote dicts."""
    votes = []
    num = start_roll
    misses = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        while misses < MISS_LIMIT:
            batch = list(range(num, num + MAX_WORKERS))
            results = list(pool.map(lambda n: (n, fetch_roll(year, n)), batch))
            for n, rec in results:
                if rec is None:
                    misses += 1
                else:
                    misses = 0
                    votes.append(rec)
            num += MAX_WORKERS
            fetched = len(votes)
            if fetched and fetched % 96 == 0:
                log(f"  {year}: {fetched} new rolls fetched (at roll {num})...")
    return votes


def load_existing():
    if JSON_PATH.exists():
        with open(JSON_PATH) as f:
            return json.load(f).get("votes", [])
    return []


def write_outputs(votes):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    votes.sort(key=lambda v: (v["year"], v["roll"]))
    payload = {
        "member": MEMBER_NAME,
        "bioguide_id": BIOGUIDE_ID,
        "district": "OR-6",
        "party": "D",
        "updated": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": "clerk.house.gov EVS XML",
        "count": len(votes),
        "votes": votes,
    }
    with open(JSON_PATH, "w") as f:
        json.dump(payload, f, separators=(",", ":"))
    with open(CSV_PATH, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
        w.writeheader()
        for v in votes:
            w.writerow({k: v.get(k, "") for k in CSV_COLUMNS})


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--full", action="store_true", help="refetch all years from scratch")
    args = ap.parse_args()

    existing = [] if args.full else load_existing()
    by_year_max = {}
    for v in existing:
        by_year_max[v["year"]] = max(by_year_max.get(v["year"], 0), v["roll"])

    current_year = datetime.date.today().year
    added = 0

    # Re-derive the flat benchmark columns (also migrates old field names).
    for v in existing:
        if "benchmark_votes" in v:
            add_benchmark_summary(v)

    # Refetch records captured before the current benchmark roster existed.
    stale = [v for v in existing if needs_benchmark_refresh(v)]
    if stale:
        print(f"Refreshing {len(stale)} roll(s) to capture benchmark votes / new fields...")
        with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
            fresh = list(pool.map(lambda v: fetch_roll(v["year"], v["roll"]), stale))
        refreshed = {(r["year"], r["roll"]): r for r in fresh if r}
        existing = [refreshed.get((v["year"], v["roll"]), v) for v in existing]
        print(f"  +{len(refreshed)} refreshed")
        added += len(refreshed)

    all_votes = list(existing)
    for year in range(FIRST_YEAR, current_year + 1):
        # Backfill holes below the year's high-water mark, so a roll that failed
        # transiently on an earlier run is not skipped forever.
        have = {v["roll"] for v in existing if v["year"] == year}
        gaps = [n for n in range(1, by_year_max.get(year, 0) + 1) if n not in have]
        if gaps:
            print(f"Backfilling {year}: {len(gaps)} missing roll(s)...")
            with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
                filled = [r for r in pool.map(lambda n: fetch_roll(year, n), gaps) if r]
            print(f"  {year}: +{len(filled)} backfilled")
            all_votes.extend(filled)
            added += len(filled)

        start = by_year_max.get(year, 0) + 1
        print(f"Sweeping {year} from roll {start:03d}...")
        new = sweep_year(year, start)
        print(f"  {year}: +{len(new)} votes")
        all_votes.extend(new)
        added += len(new)

    if not args.full and not added:
        # Leave the files untouched so the workflow doesn't commit a
        # timestamp-only change when the House hasn't voted.
        print(f"No new votes; data unchanged ({len(all_votes)} votes).")
        return
    write_outputs(all_votes)
    print(f"Wrote {len(all_votes)} votes -> {CSV_PATH.name}, {JSON_PATH.name}")


if __name__ == "__main__":
    main()
