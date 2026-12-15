"""Call-slot smoke coverage for the installed Trace Lineage extension."""

import json
from pathlib import Path


def smoke_call_slots(cli, trace, scratch):
    scratch = Path(scratch)
    labels = {"case": "case-slots", "tool_call": "lookup", "query_shape": "item.lookup"}
    store = ":memory:"

    def row(arm, span, slot, attempt, reads):
        return {**labels, "call_slot": slot, "trace_id": ("a" if arm == "base" else "b") * 32,
                "span_id": f"{span:016x}", "attempt": attempt, "db_reads": reads}

    def jsonl(name, *rows):
        path = scratch / ("call-slot-" + name + ".jsonl")
        path.write_text("".join(json.dumps(item) + "\n" for item in rows), encoding="utf-8")
        return path

    def json_file(name, data):
        path = scratch / ("call-slot-" + name + ".json")
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def flags(base, head):
        return ("--base", base, "--head", head)

    def rejected(context, *args):
        try:
            trace(*args)
        except RuntimeError as error:
            assert "invalid trace metadata:" in str(error), (context, str(error))
        else:
            raise AssertionError(f"Trace Lineage accepted {context}")

    def doctor(args, status, counts):
        report = trace("--doctor", *args)
        assert report["status"] == status, report
        assert report["pairing"] == dict(zip(("matched", "base_only", "head_only"), counts))
        return report["inputs"]

    ba, bb = row("base", 1, "alpha", 1, 2), row("base", 2, "beta", 1, 9)
    ha, hb = row("head", 3, "alpha", 1, 2), row("head", 4, "beta", 1, 9)
    retry = row("head", 5, "beta", 2, 5)
    base = jsonl("base", ba, bb)
    # Reverse branch order and put the retry before its first attempt.
    head = jsonl("head", retry, hb, ha)
    args = flags(base, head)
    report = trace(*args)
    assert report["schema_version"] == 2
    assert sorted(g["call_slot"] for g in report["groups"]) == ["alpha", "beta"]
    groups = {g["call_slot"]: g for g in report["groups"]}
    for slot, baseline, candidate in (("alpha", ba, [ha]), ("beta", bb, [hb, retry])):
        group = groups[slot]
        assert (group["case_id"], group["tool_call"], group["query_shape"], group["status"]) == (
            labels["case"], labels["tool_call"], labels["query_shape"], "paired",
        )
        expected = ((baseline,), candidate)
        for arm, attempts in zip(("base", "head"), expected):
            assert group[arm]["attempts"] == len(attempts)
            assert [(s["attempt"], s["span_id"]) for s in group[arm]["spans"]] == [
                (r["attempt"], r["span_id"]) for r in attempts
            ]
        assert group["deltas"]["attempts"] == len(candidate) - 1
        assert group["deltas"]["db_reads"] == (5 if slot == "beta" else 0)
        assert ("attempts_up" in group["signals"]) == (slot == "beta")
    inputs = doctor(args, "ready", (2, 0, 0))
    assert [(inputs[a]["attempts"], inputs[a]["groups"]) for a in ("base", "head")] == [
        (2, 2), (3, 2),
    ]

    partial = flags(base, jsonl("changed-slot", ha, {**hb, "call_slot": "gamma"}))
    assert {(g["call_slot"], g["status"]) for g in trace(*partial)["groups"]} == {
        ("alpha", "paired"), ("beta", "base_only"), ("gamma", "head_only"),
    }
    doctor(partial, "partial", (1, 1, 1))

    shape = flags(base, jsonl("changed-shape", ha, {**hb, "query_shape": "item.other"}))
    changed = trace(*shape)["groups"]
    assert [(g["call_slot"], g["status"], g["shape_changed"]) for g in changed] == [
        ("alpha", "paired", False), ("beta", "base_only", True), ("beta", "head_only", True),
    ]
    assert all(g["deltas"] is None for g in changed if g["call_slot"] == "beta")

    def without_slot(record):
        return {key: value for key, value in record.items() if key != "call_slot"}

    single_base = jsonl("single-base", ba)
    cross = flags(single_base, jsonl("unslotted-head", without_slot(ha)))
    assert {(g.get("call_slot"), g["status"]) for g in trace(*cross)["groups"]} == {
        ("alpha", "base_only"), (None, "head_only"),
    }
    doctor(cross, "unpairable", (0, 1, 1))
    # This pair would be valid in v1 if the slots were silently discarded.
    rejected("explicit slots in a v1 report", *flags(single_base, jsonl("single-head", ha)),
             "--report-version", 1)

    mixed = flags(base, jsonl("mixed-head", ha, {
        **without_slot(retry), "query_shape": "item.other",
    }))
    rejected("slotted and unslotted attempts under one call", *mixed)
    diagnosis = trace("--doctor", *mixed)
    assert diagnosis["status"] == diagnosis["inputs"]["head"]["status"] == "invalid"
    assert diagnosis["inputs"]["base"]["status"] == "valid"

    duplicate = jsonl("duplicate-head", hb, {**retry, "attempt": 1, "query_shape": "item.other"})
    rejected("a duplicate ordinal in one slot across query shapes", *flags(base, duplicate))

    def otlp(name, *records):
        spans = []
        for item in records:
            attrs = [{"key": "trace_lineage." + key, "value": {"stringValue": value}}
                     for key, value in {"role": "db.attempt", **labels,
                                        "call_slot": item["call_slot"]}.items()]
            attrs.extend({"key": "trace_lineage." + key, "value": {"intValue": str(item[key])}}
                         for key in ("attempt", "db_reads"))
            spans.append({"traceId": item["trace_id"], "spanId": item["span_id"], "attributes": attrs})
        return json_file(name, {"resourceSpans": [{"scopeSpans": [{"spans": spans}]}]})

    otlp_base, otlp_head = otlp("otlp-base", ba, bb), otlp("otlp-head", retry, hb, ha)
    otlp_flags = ("--input-format", "otlp-json")
    normalized = trace("--normalize", *otlp_flags, "--base", otlp_head)["rows"]
    assert {(r["call_slot"], r["attempt"], r["span_id"]) for r in normalized} == {
        (r["call_slot"], r["attempt"], r["span_id"]) for r in (ha, hb, retry)
    }
    assert trace(*otlp_flags, *flags(otlp_base, otlp_head))["groups"] == report["groups"]

    base_plan, head_plan = (
        json_file(name, {"plan": {"operatorType": operator, "args": {"Rows": 1, "DbHits": 1}}})
        for name, operator in (("profile-base", "NodeByLabelScan"), ("profile-head", "NodeIndexSeek"))
    )
    pair = {**labels, "base": base_plan.name, "head": head_plan.name}
    rejected("a PROFILE selector shared by two slots", *args,
             "--profile-pair", json_file("ambiguous-profile", pair))
    profile_flags = ("--profile-pair", json_file("beta-profile", {**pair, "call_slot": "beta"}))
    tree = trace(*args, *profile_flags)["profile"]["tree_diff"]
    assert tree["same_tree"] is False
    operator, = tree["operators"]
    assert (operator["base"]["operator_type"], operator["head"]["operator_type"]) == (
        "NodeByLabelScan", "NodeIndexSeek",
    )

    cypher = cli("run", "trace-lineage", "--database", store, "--graph", *args, *profile_flags)
    rendered = cli("query", "--database", store, "--mode", "jsonl", cypher)
    rows = [json.loads(line) for line in rendered.splitlines()]
    assert len(rows) == 4
    seen = set()
    for result in rows:
        props = result["comparison"]["properties"]
        slot = props["call_slot"]
        arm = result["arm"]["properties"]
        seen.add((slot, arm["name"]))
        assert props["tool_call"] == "lookup"
        assert props["name"] == f"item.lookup [{slot}]"
        assert props["attempts_delta"] == int(slot == "beta")
        if slot == "beta":
            assert props["profile_tree_changed"] is True
        else:
            assert "profile_tree_changed" not in props
        assert arm["attempts"] == (2 if (slot, arm["name"]) == ("beta", "head") else 1)
    assert seen == {(slot, arm) for slot in ("alpha", "beta") for arm in ("base", "head")}
    multi = json_file("slot-plans", {"pairs": [
        {**pair, "call_slot": "beta"},
        {**pair, "call_slot": "alpha", "head": base_plan.name},
    ]})
    cypher = cli("run", "trace-lineage", "--database", store, "--graph",
                 *args, "--profile-pair", multi)
    output = cli("query", "--database", store, "--mode", "jsonl", cypher)
    props = [json.loads(line)["comparison"]["properties"] for line in output.splitlines()]
    assert {(p["call_slot"], p["profile_tree_changed"]) for p in props} == {
        ("alpha", False), ("beta", True),
    }
    print("call slots isolate repeated lookups, retries, and the selected PROFILE branch")
