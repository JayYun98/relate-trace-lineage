"""History distinguishes the latest run from the latest measured result."""

import json

from smoke_runs import make_runs


def smoke_history(trace, scratch):
    path = make_runs(scratch, count=7)
    runs = json.loads(path.read_text())["runs"]
    for run in runs:
        for arm in ("base", "head"):
            source = path.parent / run[arm]
            rows = [json.loads(line) for line in source.read_text().splitlines()]
            for row in rows:
                if row["call_slot"] != "main":
                    continue
                if run["id"] == "r7":
                    row["call_slot"] = "other"
                elif arm == "head":
                    if run["id"] == "r2":
                        del row["duration_ns"]
                    else:
                        failed = run["id"] in ("r3", "r4", "r6")
                        row["duration_ns"] = (24 if failed else 10) * 1_000_000
            source.write_text("".join(json.dumps(row) + "\n" for row in rows))

    limits = {"duration_ns": 10_000_000, "attempts": 0}
    policy = path.with_name("history-policy.json")
    policy.write_text(json.dumps({"max_delta": limits}))
    report = trace("--history", "--runs", path, "--policy", policy)
    slots = {g["call_slot"]: i for i, g in enumerate(report["groups"])}
    samples = report["groups"][slots["main"]]["samples"]
    assert samples[-1]["status"] == "absent" and samples[1]["deltas"]["duration_ns"] is None
    history = {(h["group_index"], h["metric"]): h for h in report["history"]}
    assert len(history) == len(report["history"]) == len(slots) * len(limits)
    assert set(history) == {(i, metric) for i in slots.values() for metric in limits}
    current = history[slots["main"], "duration_ns"]
    assert current == dict(group_index=slots["main"], metric="duration_ns",
                           last_pass_before_failure="r1", gap_run_ids=["r2"], first_failure="r3",
                           first_recovery="r5", current_run_id="r7", current_state="inconclusive",
                           last_measured_run_id="r6", last_measured_state="fail"), current

    passed = history[slots["main"], "attempts"]
    unknown = history[slots["extra"], "duration_ns"]
    for entry in (passed, unknown):
        assert entry["first_failure"] is None and entry["first_recovery"] is None
        assert entry["last_pass_before_failure"] is None and entry["gap_run_ids"] == []
    assert (passed["last_measured_run_id"], passed["last_measured_state"]) == ("r6", "pass")
    assert unknown["last_measured_run_id"] is None and unknown["last_measured_state"] is None

    # Order is supplied by the manifest. Start mid-regression with no later pass.
    path.write_text(json.dumps({"runs": [runs[3], runs[2]]}))
    early = trace("--history", "--runs", path, "--policy", policy)
    failure, = [h for h in early["history"] if h["metric"] == "duration_ns"]
    assert failure["first_failure"] == "r4"
    assert failure["last_pass_before_failure"] is None and failure["first_recovery"] is None

    pair = ("--base", path.parent / runs[0]["base"], "--head", path.parent / runs[0]["head"])
    for args in (("--runs", path), ("--policy", policy, *pair), ("--policy", policy)):
        try:
            trace("--history", *args)
        except RuntimeError as error:
            assert "--history requires --runs and --policy" in str(error), str(error)
        else:
            raise AssertionError(f"accepted --history with {args}")
    print("history tracks the first regression, recovery, gaps and last measured state")
