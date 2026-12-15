"""Policy verdicts over synthetic OTLP and repeated JSONL comparisons."""

import json
import subprocess
import sys
from pathlib import Path

from smoke_runs import make_runs


def smoke_policy(trace, scratch, fixtures):
    runs = make_runs(scratch)
    path = runs.with_name("policy.json")
    otlp = fixtures / "v02"
    pair = ("--input-format", "otlp-json", "--base", otlp / "otel-base.json",
            "--head", otlp / "otel-head.json")

    def check_exit(report, code):
        script = Path(__file__).resolve().parents[1] / "scripts" / "check_policy.py"
        result = subprocess.run([sys.executable, str(script), str(path)], input=report,
                                capture_output=True, text=True, timeout=10)
        assert result.returncode == code, (result.returncode, result.stderr)

    def check(args, limits, verdict):
        path.write_text(json.dumps({"max_delta": limits}))
        report = trace(*args, "--policy", path)
        policy = report["policy"]
        assert policy["max_delta"] == limits and policy["verdict"] == verdict, policy
        check_exit(json.dumps(report), {"pass": 0, "fail": 1, "inconclusive": 2}[verdict])
        return report["groups"], policy["evaluations"]

    duration = "duration_ns"
    for metric, limit, delta, status in (
        (duration, 10_000_000, 14_000_000, "fail"),
        (duration, 14_000_000, 14_000_000, "pass"),
        ("db_reads", 0, None, "inconclusive"),
    ):
        _, evaluations = check(pair, {metric: limit}, status)
        assert evaluations == [{"run_id": None, "group_index": 0, "metric": metric,
                                "delta": delta, "limit": limit, "status": status}]

    check(pair, {duration: 10_000_000, "db_reads": 0}, "fail")
    check(pair, {duration: 14_000_000, "db_reads": 0}, "inconclusive")
    check_exit('{"status":"pass"}', 3)
    check_exit('{"policy":', 3)
    altered = trace(*pair, "--policy", path)
    altered["policy"]["verdict"] = "pass"
    check_exit(json.dumps(altered), 3)

    # A single regression must survive aggregation, even with unmatched slots.
    limit = 10_000_000
    groups, evaluations = check(("--runs", runs), {duration: limit}, "fail")
    main, = [i for i, group in enumerate(groups) if group["call_slot"] == "main"]
    rows = [row for row in evaluations if row["group_index"] == main]
    assert sorted(rows, key=lambda row: row["run_id"]) == [
        {"run_id": run_id, "group_index": main, "metric": duration,
         "delta": delta, "limit": limit, "status": status}
        for run_id, delta, status in (("r1", 14_000_000, "fail"), ("r2", 0, "pass"),
                                      ("r3", -2_000_000, "pass"))
    ]

    for spec in ({}, {"max_delta": {}}, {"max_delta": {"unknown": 1}},
                 {"max_delta": {duration: True}}, {"max_delta": {duration: -1}},
                 {"max_delta": {duration: "10000000"}}, {"max_delta": {duration: 1.5}}):
        path.write_text(json.dumps(spec))
        try:
            trace(*pair, "--policy", path)
        except RuntimeError as error:
            assert "invalid trace metadata:" in str(error), str(error)
        else:
            raise AssertionError(f"accepted invalid policy: {spec}")
    print("policy checks exact limits, missing metrics and individual run regressions")
