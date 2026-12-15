"""Exercise custom OTLP attribute maps through the installed Relate extension."""

import json
from pathlib import Path


def smoke_otlp_map(trace, scratch):
    selector, marker = "custom.event.kind", "db-attempt"
    private = "SYNTHETIC_OTLP_MAP_PRIVATE_IGNORE_ME"
    required = ("case", "tool_call", "query_shape", "attempt")
    fields = dict(zip((*required, "call_slot", "db_reads"),
                      ("custom.case", "custom.call", "custom.shape", "custom.attempt",
                       "custom.slot", "custom.reads")))
    mapping = {"select": {"attribute": selector, "equals": marker}, "attributes": fields}
    labels = {"case": "map-case", "tool_call": "lookup", "query_shape": "item.lookup",
              "call_slot": "alpha"}
    paired = {"matched": 1, "base_only": 0, "head_only": 0}

    def write(name, data):
        path = Path(scratch) / f"otlp-map-{name}.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def attr(key, value):
        typed = {"intValue": str(value)} if type(value) is int else {"stringValue": value}
        return {"key": key, "value": typed}

    def span(arm, number, attrs):
        return {"traceId": arm * 32, "spanId": f"{number:016x}", "name": private,
                "attributes": attrs}

    def mapped(arm, number, attempt, reads, *, kind=marker, omit=(), **override):
        values = {**labels, "attempt": attempt, "db_reads": reads, **override}
        attrs = [attr(fields[key], value) for key, value in values.items() if key not in omit]
        return span(arm, number, [attr(selector, kind), *attrs])

    def standard(arm):
        values = {"role": "db.attempt", **labels, "attempt": 1}
        return span(arm, 99, [attr(f"trace_lineage.{key}", value) for key, value in values.items()])

    def otlp(name, *spans):
        return write(name, {"resourceSpans": [{"scopeSpans": [{"spans": spans}]}]})

    def safe(message):
        assert private not in message and str(Path(scratch).resolve()) not in message, "source data leaked"

    def rejected(context, *args):
        try:
            trace(*args)
        except RuntimeError as error:
            safe(str(error))
            assert "invalid trace metadata:" in str(error), context
        else:
            raise AssertionError(f"Trace Lineage accepted {context}")

    def doctor(status, *args, counts=None):
        report = trace("--doctor", *args)
        safe(json.dumps(report))
        assert (report["schema_version"], report["mode"], report["status"]) == (1, "doctor", status)
        assert report["pairing"] == counts
        return report

    base_good, head_good = mapped("a", 1, 1, 2), mapped("b", 2, 1, 3)
    base = otlp("base", base_good, standard("a"))
    head = otlp("head", standard("b"), head_good, mapped("b", 3, 2, 5))
    otlp_flags = ("--input-format", "otlp-json")
    flags = (*otlp_flags, "--otlp-map", write("config", mapping))
    pair = ("--base", base, "--head", head)
    report = trace(*flags, *pair)
    safe(json.dumps(report))
    group, = report["groups"]
    assert report["schema_version"] == 2 and group["status"] == "paired"
    keys = ("case_id", "tool_call", "query_shape", "call_slot")
    assert tuple(group[key] for key in keys) == tuple(labels.values())
    assert (group["deltas"]["attempts"], group["deltas"]["db_reads"]) == (1, 6)
    inputs = doctor("ready", *flags, *pair, counts=paired)["inputs"]
    timeline = trace("--timeline", *flags, *pair)
    assert [(case["arm"], case["total_attempts"], case["observed"])
            for case in timeline["cases"]] == [("base", 1, None), ("head", 2, None)]
    assert all(event["call_slot"] == "alpha" for case in timeline["cases"]
               for event in case["attempts"])
    assert [(inputs[arm]["attempts"], inputs[arm]["measured"]["db_reads"])
            for arm in ("base", "head")] == [(1, 1), (2, 2)]
    normalized = []
    for path, attempts in ((base, [(1, 2)]), (head, [(1, 3), (2, 5)])):
        output = trace("--normalize", *flags, "--base", path)
        safe(json.dumps(output))
        rows = output["rows"]
        assert sorted((row["attempt"], row["db_reads"]) for row in rows) == attempts
        assert all("arm" not in row and all(row[k] == v for k, v in labels.items()) for row in rows)
        target = path.with_suffix(".jsonl")
        target.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
        normalized.append(target)
    jsonl_pair = ("--base", normalized[0], "--head", normalized[1])
    assert trace(*jsonl_pair)["groups"] == report["groups"]
    rejected("map with JSONL", "--otlp-map", flags[-1], *jsonl_pair)

    no_match = otlp("no-selection", standard("b"), mapped("b", 4, 1, 3, kind=marker.upper()),
                    mapped("b", 5, 1, 3, kind=marker + " "))
    no_selection = ("--base", base, "--head", no_match)
    doctor("ready", *otlp_flags, *no_selection, counts=paired)
    empty = doctor("unpairable", *flags, *no_selection)
    assert empty["inputs"]["head"]["status"] == "empty" and empty["issues"]
    rejected("no selected spans", *flags, *no_selection)

    for field in required:
        incomplete = {key: value for key, value in fields.items() if key != field}
        bad_map = write(f"map-without-{field}", {**mapping, "attributes": incomplete})
        rejected(f"map missing {field}", *otlp_flags, "--otlp-map", bad_map, *pair)
    for name, config in (
        ("duplicate-source", {**mapping, "attributes": {**fields, "call_slot": fields["tool_call"]}}),
        ("query-text", {**mapping, "attributes": {**fields, "query_shape": "db.query.text"}}),
        ("raw-selector", {**mapping, "select": {**mapping["select"], "attribute": "gen_ai.tool.call.arguments"}}),
    ):
        rejected(name, *otlp_flags, "--otlp-map", write(name, config), *pair)

    other_slot = {"call_slot": "beta"}
    two_base = otlp("two-base", base_good, mapped("a", 10, 1, 2, **other_slot))
    two_head = otlp("two-head", mapped("b", 10, 1, 0, omit=("db_reads",), **other_slot), head_good)
    two_pairs = (*flags, "--base", two_base, "--head", two_head)
    first_group, second_group = trace(*two_pairs)["groups"]
    assert (first_group["call_slot"], second_group["call_slot"]) == ("alpha", "beta")
    assert first_group["deltas"]["db_reads"] == 1 and second_group["deltas"]["db_reads"] is None
    doctor("ready", *two_pairs, counts={**paired, "matched": 2})

    bad_selector = mapped("b", 6, 2, 5)
    bad_selector["attributes"].append(attr(selector, "conflicting"))
    dup = mapped("b", 6, 2, 5)
    dup["attributes"].append(attr(fields["case"], labels["case"]))
    for name, bad, extra in (
        ("missing-alone", mapped("b", 6, 1, 5, omit=required), ()),
        ("missing-after-good", mapped("b", 6, 2, 5, omit=("attempt",)), (head_good,)),
        ("string-attempt", mapped("b", 6, "2", 5), (head_good,)),
        ("wrong-measure-type", mapped("b", 6, 2, private), (head_good,)),
        ("duplicate-attribute", dup, (head_good,)),
        ("duplicate-selector", bad_selector, (head_good,)),
    ):
        invalid = otlp(name, standard("b"), *extra, bad)
        args = (*flags, "--base", base, "--head", invalid)
        rejected(name, *args)
        rejected(name, "--normalize", *flags, "--base", invalid)
        diagnosis = doctor("invalid", *args)
        assert diagnosis["inputs"]["head"]["status"] == "invalid" and diagnosis["issues"]
    print("explicit OTLP maps select and normalize existing attributes without guessing")
