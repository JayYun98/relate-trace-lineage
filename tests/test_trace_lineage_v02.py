import json
import tempfile
import unittest
from pathlib import Path

from test_trace_lineage import BASE, HEAD, PRIVATE, run_child


def attr(field, value, kind="stringValue"):
    return {"key": "trace_lineage." + field, "value": {kind: value}}


def export(*spans):
    return {"resourceSpans": [{"scopeSpans": [{"spans": list(spans)}]}]}


def span(arm, attempt=1, *, shape="entity.lookup"):
    return {
        "traceId": ("A" if arm == "base" else "B") * 32,
        "spanId": f"{attempt:016X}",
        "name": PRIVATE,
        "attributes": [
            attr("role", "db.attempt"), attr("case", "case-a"), attr("tool_call", "lookup"),
            attr("query_shape", shape), attr("attempt", str(attempt), "intValue"),
            {"key": "db.query.text", "value": {"stringValue": PRIVATE}},
        ],
    }


class TraceLineageV02Test(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.base = self.directory / f"{PRIVATE}-base"
        self.head = self.directory / f"{PRIVATE}-head"

    def envelope(self, **options):
        return {"base": str(self.base), "head": str(self.head), **options}

    def output(self, envelope):
        child, messages = run_child(envelope)
        self.assertEqual((child.returncode, child.stderr), (0, ""))
        self.assertEqual([m["method"] for m in messages],
                         ["initialize", "notifications/initialized", "tools/call"])
        self.assertEqual(messages[-1]["params"]["name"], "report_output")
        self.assertNotIn(PRIVATE, child.stdout)
        return json.loads(messages[-1]["params"]["arguments"]["text"])

    def reject(self, envelope, message):
        child, messages = run_child(envelope)
        self.assertEqual(child.returncode, 2, child.stderr)
        self.assertIn(message, child.stderr)
        self.assertNotIn(PRIVATE, child.stderr)
        self.assertNotIn(PRIVATE, child.stdout)
        self.assertEqual([m["method"] for m in messages],
                         ["initialize", "notifications/initialized"])

    def test_otlp_retry_signals_do_not_require_db_reads(self):
        base = span("base")
        retry = span("head", 15)
        first = span("head")
        for record, end, cache, code in (
            (base, 8_000_000, "hit-template", 1),
            (retry, 4_000_000, "miss", 1),
            (first, 18_000_000, "hit-raw-fastpath", 2),
        ):
            record.update(startTimeUnixNano="0", endTimeUnixNano=end,
                          status={"code": code, "message": PRIVATE})
            record["attributes"] += [
                attr("plan_cache", cache), attr("parse_ns", 0, "intValue"),
                attr("plan_ns", "0", "intValue"),
            ]
        retry["parentSpanId"] = "AB" * 8
        retry["attributes"].append(attr("db_reads", "0", "intValue"))
        unrelated = {"traceId": PRIVATE, "status": PRIVATE,
                     "attributes": [attr("role", "agent.tool"), attr("attempt", PRIVATE)]}
        self.base.write_text(json.dumps(export(base, unrelated), indent=2))
        self.head.write_text("\n".join(map(json.dumps, [export(retry), export(first)])) + "\n")
        flags = self.envelope(**{"input-format": "otlp-json"})
        report = self.output(flags)
        self.assertEqual(report["schema_version"], 2)
        self.assertEqual(len(report["groups"]), 1)
        group = report["groups"][0]
        self.assertEqual(group["deltas"], {
            "attempts": 1, "db_reads": None, "failed_attempts": 1, "duration_ns": 14_000_000,
            "parse_ns": 0, "plan_ns": 0, "execute_ns": None, "plan_cache_misses": 1,
        })
        self.assertEqual(group["signals"],
                         ["attempts_up", "failures_up", "duration_up", "plan_cache_misses_up"])
        self.assertFalse(group["regression"])
        self.assertEqual(group["head"]["trace_id"], "b" * 32)
        self.assertEqual(group["head"]["spans"], [
            {"attempt": 1, "span_id": "0000000000000001", "parent_span_id": None},
            {"attempt": 15, "span_id": "000000000000000f", "parent_span_id": "ab" * 8},
        ])
        at_threshold = self.output({**flags, "min-latency-ms": 14})
        above_threshold = self.output({**flags, "min-latency-ms": 15})
        self.assertIn("duration_up", at_threshold["groups"][0]["signals"])
        self.assertNotIn("duration_up", above_threshold["groups"][0]["signals"])

    def test_jsonl_partial_metrics_unmatched_and_legacy_behavior(self):
        base = {
            "trace_id": "a" * 32, "span_id": "1" * 16, "case": "case-a", "tool_call": "lookup",
            "query_shape": "entity.lookup", "attempt": 1, "db_reads": 0, "status": "ok",
            "plan_cache": "hit-template", "parse_ns": 0, "plan_ns": 0, "execute_ns": 0,
            "duration_ns": 0, "parameters": PRIVATE,
        }
        first = {**base, "trace_id": "b" * 32, "db_reads": 3, "status": "error",
                 "plan_cache": "miss", "parse_ns": 6}
        partial = {
            **first, "span_id": "2" * 16, "attempt": 2, "status": None, "plan_cache": None,
            "parse_ns": None,
        }
        changed = {**first, "query_shape": "other", "span_id": "3" * 16, "attempt": 3}
        self.base.write_text(json.dumps(base))
        self.head.write_text("\n".join(map(json.dumps, [first, partial, changed])))
        report = self.output(self.envelope(**{"min-latency-ms": 0}))
        paired, unmatched = report["groups"]
        self.assertTrue(paired["regression"])
        self.assertEqual(paired["signals"], ["attempts_up", "db_reads_up"])
        self.assertEqual(paired["base"]["failed_attempts"], 0)
        self.assertEqual(paired["base"]["plan_cache_misses"], 0)
        for metric in ("failed_attempts", "plan_cache_misses", "parse_ns"):
            self.assertIsNone(paired["head"][metric])
            self.assertIsNone(paired["deltas"][metric])
        self.assertEqual(paired["deltas"]["duration_ns"], 0)
        self.assertEqual(paired["deltas"]["execute_ns"], 0)
        self.assertEqual(unmatched["status"], "head_only")
        self.assertTrue(unmatched["shape_changed"])
        self.assertIsNone(unmatched["deltas"])
        self.assertEqual(unmatched["signals"], [])

    def test_normalize_yields_reusable_rows_and_omits_unknown(self):
        record = span("base")
        record.update(parentSpanId="", startTimeUnixNano="18446744073709551615",
                      endTimeUnixNano=18446744073709551615, status={"code": 0, "message": PRIVATE})
        record["attributes"] += [
            attr("db_reads", "0", "intValue"), attr("execute_ns", 0, "intValue"),
            attr("plan_cache", "bypassed"),
        ]
        self.base.write_text(json.dumps(export(record)))
        flags = {"base": str(self.base), "input-format": "otlp-json", "normalize": True}
        report = self.output(flags)
        self.assertEqual(report, {"schema_version": 2, "rows": [{
            "trace_id": "a" * 32, "span_id": "0000000000000001", "case": "case-a",
            "tool_call": "lookup", "query_shape": "entity.lookup", "attempt": 1,
            "db_reads": 0, "duration_ns": 0, "execute_ns": 0, "plan_cache": "bypassed",
        }]})
        self.head.write_text("\n".join(map(json.dumps, report["rows"])))
        self.base.write_text("")
        extracted = self.output(self.envelope())["groups"][0]["head"]
        self.assertEqual((extracted["duration_ns"], extracted["db_reads"]), (0, 0))
        for bad_flags in (
            {"input-format": "jsonl"}, {"report-version": 1}, {"base": ""},
            {"head": str(self.head)}, {"profile-pair": str(self.head)},
        ):
            with self.subTest(keys=tuple(bad_flags)):
                self.reject({**flags, **bad_flags}, "--normalize requires")

    def test_otlp_call_slot_rejects_invalid_labels(self):
        record = span("base")
        record["attributes"].append(attr("call_slot", "invalid label"))
        self.base.write_text(json.dumps(export(record)))
        flags = {"base": str(self.base), "input-format": "otlp-json", "normalize": True}
        self.reject(flags, "invalid call_slot identifier")

    def test_invalid_otlp_and_combinations_are_sanitized(self):
        self.head.write_text(json.dumps(export(span("head"))))
        clean = span("base")
        invalid = [
            ({"resourceSpans": PRIVATE}, "OTLP resourceSpans"),
            ({"resourceSpans": [{"scopeSpans": [PRIVATE]}]}, "OTLP scopeSpans"),
            (export({"name": PRIVATE, "attributes": [attr("role", "agent.tool")]}), "no OTLP spans"),
            (export(), "no OTLP spans"),
            (export({**clean, "traceId": PRIVATE}), "trace_id"),
            (export({**clean, "parentSpanId": "0" * 16}), "parent span"),
            (export({**clean, "status": {"code": True, "message": PRIVATE}}), "status code"),
            (export({**clean, "startTimeUnixNano": "01"}), "startTimeUnixNano"),
            (export({**clean, "endTimeUnixNano": 2**64}), "endTimeUnixNano"),
            (export({**clean, "startTimeUnixNano": 1, "endTimeUnixNano": "0"}), "precedes"),
            (export({**clean, "attributes": [*clean["attributes"], attr("role", PRIVATE)]}), "role"),
            (export({**clean, "attributes": [*clean["attributes"], attr("db_reads", "01", "intValue")]}),
             "db_reads"),
            (export({**clean, "attributes": [*clean["attributes"], attr("plan_cache", PRIVATE)]}),
             "plan_cache"),
            (export(clean, {**span("base", shape="changed"), "spanId": "2" * 16}), "duplicate span or attempt"),
        ]
        flags = self.envelope(**{"input-format": "otlp-json"})
        for data, message in invalid:
            with self.subTest(message=message):
                self.base.write_text(json.dumps(data))
                self.reject(flags, message)
        self.base.write_text(json.dumps(export(clean)) + "\n" + json.dumps({"invalid": PRIVATE}))
        self.reject(flags, "OTLP resourceSpans")
        self.reject({**flags, "report-version": 1}, "--report-version 1 requires")
        self.reject(self.envelope(**{"report-version": 1, "profile-pair": PRIVATE}),
                    "--report-version 1 requires")
        self.reject({**flags, "min-latency-ms": -1}, "--min-latency-ms")
        self.reject({**flags, "input-format": PRIVATE}, "--input-format")
        self.reject({**flags, "report-version": True}, "--report-version")

    def profile_pair(self, base_plan, head_plan):
        self.base.write_text(json.dumps(base_plan))
        self.head.write_text(json.dumps(head_plan))
        pair = self.directory / f"{PRIVATE}-pair.json"
        mapping = {
            "case": "case-a", "tool_call": "lookup", "query_shape": "entity.lookup",
            "base": self.base.name, "head": self.head.name,
        }
        pair.write_text(json.dumps(mapping))
        return pair, mapping

    def test_profile_joins_selected_group_and_diffs_child_order(self):
        cli = {"plan": {"operatorType": "ProduceResults", "args": {
            "Rows": 3, "DbHits": 0, "TimeNs": 8, "Details": PRIVATE,
        }, "children": [
            {"operatorType": "Filter", "args": {"DbHits": 5}},
            {"operatorType": "NodeByLabelScan", "args": {"Rows": 10, "DbHits": 14}},
        ]}, "rows": [[PRIVATE]]}
        http = {"profiledQueryPlan": {"operatorType": "ProduceResults@relate", "arguments": {},
                                     "records": 3, "dbHits": 0, "time": 0.000009,
                                     "children": [
            {"operatorType": "NodeByLabelScan@relate", "arguments": {"Rows": 3, "TimeNs": 0}},
            {"operatorType": "Filter@relate", "arguments": {"Details": PRIVATE}},
            {"operatorType": "Argument@relate", "arguments": {}},
        ]}, "data": {"values": [[PRIVATE]]}}
        pair, mapping = self.profile_pair(cli, http)
        flags = {"base": str(BASE), "head": str(HEAD), "profile-pair": str(pair)}
        report = self.output(flags)
        profile = report["profile"]
        self.assertEqual((profile["case_id"], profile["tool_call"], profile["query_shape"]),
                         ("case-a", "lookup", "entity.lookup"))
        tree = profile["tree_diff"]
        self.assertFalse(tree["same_tree"])
        root, first, second, added = tree["operators"]
        self.assertEqual([entry["path"] for entry in tree["operators"]], [[], [0], [1], [2]])
        self.assertEqual(root["head"], {
            "operator_type": "ProduceResults", "db_hits": 0, "rows": 3, "time_ns": 9,
        })
        self.assertEqual((root["base"]["db_hits"], first["base"]["db_hits"], second["base"]["db_hits"]),
                         (0, 5, 14))
        self.assertEqual(first["head"]["time_ns"], 0)
        self.assertIsNone(second["head"]["rows"])
        self.assertIsNone(added["base"])
        http["profiledQueryPlan"]["children"] = list(reversed(http["profiledQueryPlan"]["children"][:2]))
        self.head.write_text(json.dumps(http))
        self.assertTrue(self.output(flags)["profile"]["tree_diff"]["same_tree"])
        pair.write_text(json.dumps({**mapping, "tool_call": "other-lookup"}))
        self.reject(flags, "select a paired group")

    def test_profile_rejects_explain_outside_files_and_over_deep_plans(self):
        node = {"operatorType": "NodeByLabelScan", "args": {"Rows": 0}}
        cli = {"plan": node}
        pair, mapping = self.profile_pair(cli, cli)
        flags = {"base": str(BASE), "head": str(HEAD), "profile-pair": str(pair)}
        nested = self.directory / "subdirectory"
        nested.mkdir()
        inner_pair = nested / pair.name
        inner_plan = nested / self.head.name
        inner_plan.write_text(json.dumps(cli))
        inner_flags = {**flags, "profile-pair": str(inner_pair)}
        escape = nested / "outside-link"
        escape.symlink_to(self.base)
        for path in (str(self.base), "../" + self.base.name, escape.name):
            with self.subTest(path=path):
                inner_pair.write_text(json.dumps({**mapping, "base": path}))
                self.reject(inner_flags, "stay inside the pair directory")

        linked = nested / "inside-link"
        linked.symlink_to(inner_plan.name)
        inner_pair.write_text(json.dumps({**mapping, "base": linked.name}))
        self.assertTrue(self.output(inner_flags)["profile"]["tree_diff"]["same_tree"])
        self.head.write_text(json.dumps({"plan": {**node, "args": {"Details": PRIVATE}}}))
        self.reject(flags, "no measured PROFILE metrics")
        self.head.write_text(json.dumps({"queryPlan": node}))
        self.reject(flags, "expected a PROFILE JSON envelope")
        self.head.write_text(json.dumps({"plan": {**node, "operatorType": "RETURN " + PRIVATE}}))
        self.reject(flags, "invalid PROFILE operator type")
        deep = node
        for _ in range(65):
            deep = {**node, "children": [deep]}
        self.head.write_text(json.dumps({"plan": deep}))
        self.reject(flags, "plan size or depth limit")

    def test_5000_max_width_groups_fit_mcp_limit(self):
        for path, offset in ((self.base, 0), (self.head, 2500)):
            with path.open("w") as stream:
                for i in range(offset + 1, offset + 2501):
                    row = {
                        "case": f"a{i:063d}", "tool_call": "b" * 64, "query_shape": "c" * 64,
                        "trace_id": f"{i:032x}", "span_id": "d" * 16, "parent_span_id": "e" * 16,
                        "attempt": 10**12, "db_reads": 10**12, "status": "error", "plan_cache": "miss",
                        **dict.fromkeys(("duration_ns", "parse_ns", "plan_ns", "execute_ns"), 2**64 - 1),
                    }
                    stream.write(json.dumps(row) + "\n")
        child, messages = run_child(self.envelope())
        self.assertEqual((child.returncode, child.stderr), (0, ""))
        self.assertLess(len(child.stdout.encode()), 8 * 1024**2)
        report = json.loads(messages[-1]["params"]["arguments"]["text"])
        self.assertEqual(len(report["groups"]), 5000)
