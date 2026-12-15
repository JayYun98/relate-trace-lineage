import json
from pathlib import Path
from tempfile import mkdtemp


def make_runs(scratch, count=3):
    folder = Path(mkdtemp(prefix="tl07-", dir=scratch))
    runs = []
    for i in range(1, count + 1):
        run = {"id": f"r{i}", "base": f"b{i}.jsonl", "head": f"h{i}.jsonl"}
        runs.append(run)
        for arm, ms in (("base", 10), ("head", {1: 24, 3: 8}.get(i, 10))):
            uid = 2 * i + (arm == "head")
            row = {"case": "case-a", "tool_call": "lookup", "query_shape": "item.lookup",
                   "call_slot": "main", "trace_id": f"{uid:032x}", "span_id": f"{uid:016x}",
                   "attempt": 1, "duration_ns": ms * 1_000_000}
            row["db_reads"] = None if (i, arm) == (3, "head") else int(arm == "head")
            rows = [row]
            if (i, arm) in ((1, "base"), (2, "head")):
                rows.append(dict(row, call_slot="extra", span_id=f"{uid + 100:016x}"))
            (folder / run[arm]).write_text("".join(json.dumps(r) + "\n" for r in rows))
    path = folder / "runs.json"
    path.write_text(json.dumps({"runs": runs}))
    return path


def smoke_runs(trace, scratch):
    path = make_runs(scratch)
    report = trace("--runs", path)
    ids = ["r1", "r2", "r3"]
    assert report["mode"] == "runs" and report["run_ids"] == ids
    groups = {g["call_slot"]: g for g in report["groups"]}
    assert len(report["groups"]) == 2 and set(groups) == {"main", "extra"}
    for g in groups.values():
        assert (g["case_id"], g["tool_call"], g["query_shape"]) == ("case-a", "lookup", "item.lookup")
        assert [s["run_id"] for s in g["samples"]] == ids
    main, extra = groups["main"], groups["extra"]["samples"]
    assert [s["status"] for s in main["samples"]] == ["paired"] * 3
    assert [s["deltas"]["duration_ns"] for s in main["samples"]] == [14_000_000, 0, -2_000_000]
    assert [s["status"] for s in extra] == ["base_only", "head_only", "absent"]
    assert all(s["deltas"] is None for s in extra)
    stats = main["metrics"]["duration_ns"]
    assert (stats["measured"], stats["increased"], stats["increase_fraction"]) == (3, 1, 1 / 3)
    assert main["metrics"]["db_reads"]["measured"] == 2

    assert groups["extra"]["metrics"]["duration_ns"]["increase_fraction"] is None
    print("repetitions preserve missing samples and measure 1/3 increases")

    a, b, _ = json.loads(path.read_text())["runs"]
    bad = path.with_name("invalid.json")
    reused = json.loads((path.parent / b["base"]).read_text())
    reused["trace_id"] = json.loads((path.parent / a["head"]).read_text())["trace_id"]
    (path.parent / "reuse.jsonl").write_text(json.dumps(reused) + "\n")
    for runs in ([a], [a, dict(b, id="r1")], [a, dict(b, base="reuse.jsonl")],
                 [a, {"id": "r2", "base": b["base"]}]):
        bad.write_text(json.dumps({"runs": runs}))
        try:
            trace("--runs", bad)
        except RuntimeError as error:
            assert "invalid trace metadata:" in str(error)
            continue
        raise AssertionError(f"accepted invalid runs: {runs}")
