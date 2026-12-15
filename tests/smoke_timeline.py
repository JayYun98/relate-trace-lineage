"""Timeline contract through the installed Relate extension."""

import json
from copy import deepcopy


def smoke_timeline(trace, scratch, base, head):
    flags = ("--timeline", "--input-format", "otlp-json")
    variant = scratch / "TIMELINE_PRIVATE_INPUT.json"
    missing = scratch / "TIMELINE_PRIVATE_MISSING.json"

    def sanitized(text):
        for token in ("SYNTHETIC_", "synthetic omitted span detail", "db.query.text",
                      "TIMELINE_PRIVATE", "_start_ns", "1770000000000000000", base.name, head.name):
            assert token not in text, "timeline leaked source data"

    def cases(*args):
        report = trace(*flags, *args)
        sanitized(json.dumps(report))
        assert report["mode"] == "timeline" and report["schema_version"] == 1
        return report["cases"]

    def check(case, coverage, expected):
        assert case["coverage"] == coverage
        assert case["total_attempts"] == len(case["attempts"])
        assert case["timed_attempts"] == sum(r["offset_ns"] is not None for r in case["attempts"])
        keys = ("summed_ns", "covered_ns", "window_ns", "gap_ns", "overlap_ns", "peak_concurrency")
        observed = case["observed"]
        actual = None if observed is None else tuple(observed[k] for k in keys)
        assert actual == expected, (actual, expected)
        return case["attempts"]

    pair = cases("--base", base, "--head", head)
    before, after = sorted(pair, key=lambda c: c["arm"])
    assert [(c["arm"], c["case_id"], c["trace_id"]) for c in (before, after)] == [
        ("base", "case-a", "a" * 32), ("head", "case-a", "b" * 32)]
    ms = 1_000_000
    check(before, "complete", (8 * ms, 8 * ms, 8 * ms, 0, 0, 1))
    rows = check(after, "complete", (22 * ms, 22 * ms, 48 * ms, 26 * ms, 0, 1))
    fields = ("span_id", "tool_call", "query_shape", "attempt", "status", "plan_cache",
              "offset_ns", "duration_ns")
    assert [tuple(r[k] for k in fields) for r in rows] == [
        ("000000000000000a", "lookup", "item.lookup", 1, "error", "miss", 0, 4 * ms),
        ("000000000000000b", "lookup", "item.lookup", 2, "ok", "hit-template", 30 * ms, 18 * ms)]

    data = json.loads(head.read_text())
    spans = data["resourceSpans"][0]["scopeSpans"][0]["spans"]
    parent, template, _ = spans

    def write(*intervals):
        spans[:] = [parent]
        for i, interval in enumerate(intervals, 1):
            span = deepcopy(template)
            span["spanId"] = f"{i:016x}"
            for attr in span["attributes"]:
                if attr["key"] == "trace_lineage.attempt":
                    attr["value"]["intValue"] = str(i)
            for key, value in zip(("startTimeUnixNano", "endTimeUnixNano"), interval):
                span.pop(key)
                if value is not None:
                    span[key] = str(1_770_000_000_000_000_000 + value)
            spans.append(span)
        variant.write_text(json.dumps(data), encoding="utf-8")
        return variant

    # Triple overlap counts once; [5,5) contributes nothing even at the peak.
    nested, = cases("--base", write((2, 12), (0, 20), (4, 7), (5, 5), (12, 16), (12, 14)))
    check(nested, "complete", (39, 20, 20, 0, 14, 3))
    overlap, = cases("--base", write((5, 15), (0, 10)))
    check(overlap, "complete", (20, 15, 15, 0, 5, 2))
    partial, = cases("--base", write((0, None), (10, 14), (3, 8)))
    rows = check(partial, "partial", (9, 9, 11, 2, 0, 1))
    assert [(r["attempt"], r["offset_ns"], r["duration_ns"]) for r in rows] == [
        (3, 0, 5), (2, 7, 4), (1, None, None)]
    untimed, = cases("--base", write((None, 9), (None, None)))
    rows = check(untimed, "unavailable", None)
    assert len(rows) == 2 and all(r["offset_ns"] is r["duration_ns"] is None for r in rows)

    def rejected(reason, *args):
        try:
            trace(*flags, *args)
        except RuntimeError as error:
            sanitized(str(error))
            assert "invalid trace metadata:" in str(error), str(error)
            assert reason in str(error), f"expected rejection for {reason}"
        else:
            raise AssertionError("timeline accepted invalid input")

    rejected("precedes", "--base", write((9, 8)))
    rejected("--base")
    rejected("--base", "--head", head)
    rejected("could not read input file", "--base", missing)
    rejected("could not read input file", "--base", base, "--head", missing)

    for mode in (("--doctor",), ("--normalize",), ("--graph",), ("--rank-by", "attempts")):
        rejected("--timeline requires", "--base", base, "--head", head, *mode)
    print("OTLP timeline reports overlap, gaps, and partial timing coverage per case")
