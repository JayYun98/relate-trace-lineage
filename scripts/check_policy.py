"""Check a fresh Relate JSON report on stdin against the expected policy file."""

import runpy
import sys
from pathlib import Path

EXT = runpy.run_path(str(Path(__file__).resolve().parents[1] / "package" / "trace-lineage.py"))


def check():
    if len(sys.argv) != 2:
        raise ValueError
    spec = EXT["load_json"](EXT["read_file"](sys.argv[1]))
    limits = EXT["policy_limits"](spec)
    raw = sys.stdin.buffer.read(EXT["MAX_REPORT_BYTES"] + 1)
    if len(raw) > EXT["MAX_REPORT_BYTES"]:
        raise ValueError
    report = EXT["load_json"](raw)
    repeated = report.get("mode") == "runs"
    if (report.get("mode") not in (None, "runs")
            or report["schema_version"] != (1 if repeated else 2)
            or not isinstance(report["groups"], list)):
        raise ValueError
    if repeated:
        ids = report["run_ids"]
        if not isinstance(ids, list) or not 2 <= len(ids) <= 32 or len(set(ids)) != len(ids):
            raise ValueError
    for group in report["groups"]:
        for field in EXT["GROUP_FIELDS"]:
            if not isinstance(group[field], str) or not group[field]:
                raise ValueError
        samples = group["samples"] if repeated else [group]
        if repeated and [s["run_id"] for s in samples] != ids:
            raise ValueError
        for sample in samples:
            if sample["status"] == "paired":
                for metric in limits:
                    delta = sample["deltas"][metric]
                    if delta is not None and type(delta) is not int:
                        raise ValueError
                    if not repeated:
                        before, after = sample["base"][metric], sample["head"][metric]
                        for value in (before, after):
                            if value is not None and (type(value) is not int or value < 0):
                                raise ValueError
                        if delta != EXT["total_delta"](sample["base"], sample["head"], metric):
                            raise ValueError
            elif sample["status"] not in ("base_only", "head_only", "absent"):
                raise ValueError
    expected = EXT["evaluate_policy"](report, limits)
    if expected != report["policy"]:
        raise ValueError
    verdict = expected["verdict"]
    print(verdict)
    return {"pass": 0, "fail": 1, "inconclusive": 2}[verdict]


if __name__ == "__main__":
    try:
        sys.exit(check())
    except (KeyError, AttributeError, TypeError, ValueError, OSError, EXT["InvalidInput"]):
        print("invalid policy or trace report", file=sys.stderr)
        sys.exit(3)
