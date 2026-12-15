"""Rank the largest measured increases in two normalized JSONL files.

The report covers a selection, not a policy evaluation. Counts in large.omitted
cover all groups absent from groups; ranking indices refer to returned groups.
"""

import argparse
from contextlib import closing
import heapq
from itertools import groupby
import json
import os
from pathlib import Path
import runpy
import sqlite3
import stat
import sys
import tempfile


EXT = runpy.run_path(str(Path(__file__).resolve().parents[1] / "package" / "trace-lineage.py"))
InvalidInput = EXT["InvalidInput"]
MAX_ROW_BYTES = 64 * 1024
MAX_INPUT_BYTES = 512 * 1024**2
MAX_LIMIT = 1000
MAX_OUTPUT_BYTES = 2 * 1024**2


def _ingest(db, base, head):
    db.execute("""CREATE TABLE attempts (
        case_id TEXT, seq INTEGER, arm TEXT, body TEXT,
        PRIMARY KEY (case_id, seq)
    ) WITHOUT ROWID""")
    total_bytes = count = 0
    for arm, path in zip(EXT["ARMS"], (base, head)):
        with open(path, "rb", opener=EXT["open_nonblocking"]) as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise InvalidInput("expected a regular input file")
            if total_bytes + info.st_size > MAX_INPUT_BYTES:
                raise InvalidInput(f"combined input limit is {MAX_INPUT_BYTES} bytes")
            while line := source.readline(MAX_ROW_BYTES + 1):
                if len(line) > MAX_ROW_BYTES:
                    raise InvalidInput(f"row size limit is {MAX_ROW_BYTES} bytes")
                total_bytes += len(line)
                if total_bytes > MAX_INPUT_BYTES:
                    raise InvalidInput(f"combined input limit is {MAX_INPUT_BYTES} bytes")
                event = EXT["load_json"](line)
                _, row = next(EXT["validate_rows"]([(arm, [event])], 2))
                count += 1
                db.execute("INSERT INTO attempts VALUES (?, ?, ?, ?)",
                           (row["case"], count, arm, json.dumps(row, separators=(",", ":"))))
    db.commit()
    return count


def _cases(db):
    db.execute("CREATE TABLE traces (trace_id TEXT PRIMARY KEY) WITHOUT ROWID")
    cursor = db.execute("SELECT case_id, arm, body FROM attempts ORDER BY case_id, seq")
    for _, partition in groupby(cursor, key=lambda record: record[0]):
        sources = ((arm, [json.loads(body)]) for _, arm, body in partition)
        try:
            rows = list(EXT["validate_rows"](sources, 2))
        except InvalidInput as error:
            raise InvalidInput(f"within one case across both inputs: {error}") from None
        try:
            db.executemany("INSERT INTO traces VALUES (?)",
                           {(row["trace_id"],) for _, row in rows})
        except sqlite3.IntegrityError:
            raise InvalidInput("expected one distinct trace per arm and case") from None
        yield EXT["compare"](rows, 2, 5_000_000)


def _rank(db, rank_by, limit, total_rows):
    omitted = {"unmatched": 0, "unmeasured": 0, "non_increasing": 0, "over_limit": 0}
    missing = dict.fromkeys(EXT["ARMS"], 0)
    total_groups = increases = 0

    def candidates():
        nonlocal total_groups, increases
        for case in _cases(db):
            groups = case["groups"]
            total_groups += len(groups)
            for arm, cases in case["missing_cases"].items():
                missing[arm] += len(cases)
            ranking = EXT["rank_increases"](groups, rank_by)
            for reason, indices in ranking["excluded"].items():
                omitted[reason] += len(indices)
            increases += len(ranking["items"])
            for item in ranking["items"]:
                group = groups[item["group_index"]]
                for arm in EXT["ARMS"]:
                    del group[arm]["trace_id"], group[arm]["spans"]
                yield group

    groups = heapq.nlargest(limit, candidates(), key=lambda g: g["deltas"][rank_by])
    omitted["over_limit"] = increases - len(groups)
    return {
        "schema_version": 2, "mode": "large", "groups": groups,
        "ranking": EXT["rank_increases"](groups, rank_by),
        "large": {
            "scope": "top_measured_increases", "rank_by": rank_by, "limit": limit,
            "total_rows": total_rows, "total_groups": total_groups,
            "returned_groups": len(groups), "omitted_groups": total_groups - len(groups),
            "omitted": omitted, "missing_case_counts": missing,
        },
    }


def _encode(report):
    return json.dumps(report, separators=(",", ":")) + "\n"


def compare_large(base, head, rank_by="duration_ns", limit=50, *, diagnose=False):
    """Return a compact v2 report or raise InvalidInput before returning any results."""
    if rank_by not in EXT["RANK_METRICS"]:
        raise InvalidInput("--rank-by must be one of " + ", ".join(EXT["RANK_METRICS"]))
    if type(limit) is not int or not 1 <= limit <= MAX_LIMIT:
        raise InvalidInput(f"--limit must be between 1 and {MAX_LIMIT}")
    try:
        with tempfile.TemporaryDirectory(prefix="trace-lineage-") as directory:
            with closing(sqlite3.connect(Path(directory) / "attempts.db")) as db:
                total_rows = _ingest(db, base, head)
                report = _rank(db, rank_by, limit, total_rows)
    except (OSError, ValueError, OverflowError, sqlite3.Error):
        raise InvalidInput("could not read input or process temporary storage") from None
    if diagnose:
        report["diagnosis"] = EXT["diagnose"](report)
    if len(_encode(report)) > MAX_OUTPUT_BYTES:
        raise InvalidInput("report too large; reduce --limit")
    return report


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, allow_abbrev=False,
        epilog=(f"Limits: {MAX_ROW_BYTES} bytes per line, {MAX_INPUT_BYTES} bytes combined, "
                f"{EXT['MAX_ROWS']} attempts per case across both inputs, "
                f"{MAX_OUTPUT_BYTES} output bytes."),
    )
    parser.add_argument("--base", required=True)
    parser.add_argument("--head", required=True)
    parser.add_argument("--rank-by", default="duration_ns", choices=EXT["RANK_METRICS"])
    parser.add_argument("--limit", type=int, default=50, help=f"1 to {MAX_LIMIT} (default: 50)")
    parser.add_argument("--diagnose", action="store_true", help="suggest checks for returned groups")
    args = parser.parse_args()
    try:
        report = compare_large(args.base, args.head, args.rank_by, args.limit, diagnose=args.diagnose)
    except InvalidInput as error:
        print(f"invalid trace metadata: {error}", file=sys.stderr)
        return 2
    sys.stdout.write(_encode(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
