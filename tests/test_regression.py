import json
import runpy
import sqlite3
import tempfile
import unittest
from pathlib import Path

from test_trace_lineage import FIXTURES, SCRIPT

EXT = runpy.run_path(str(SCRIPT))
V02 = FIXTURES / "v02"
FLAGS = {"base": str(V02 / "otel-base.json"), "head": str(V02 / "otel-head.json"),
         "input-format": "otlp-json"}


class RegressionTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def save(self, name, value):
        path = self.root / name
        path.write_text(json.dumps(value))
        return str(path)

    def plan(self, engine, base, head):
        pair = json.loads((V02 / "profile-pair.json").read_text())
        self.save(pair["base"], base)
        self.save(pair["head"], head)
        path = self.save("pair.json", dict(pair, engine=engine))
        return EXT["walk"]({**FLAGS, "profile-pair": path})["profile"]

    def test_sqlite_plan_changes_without_inventing_work(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE private_records (secret TEXT)")
        query = "EXPLAIN QUERY PLAN SELECT * FROM private_records WHERE secret = ?"
        before = db.execute(query, ("x",)).fetchall()
        db.execute("CREATE INDEX hidden ON private_records(secret)")
        after = db.execute(query, ("x",)).fetchall()
        plan = self.plan("sqlite", before, after)
        self.assertNotIn("private", json.dumps(plan))
        self.assertNotIn("hidden", json.dumps(plan))
        self.assertFalse(plan["tree_diff"]["same_tree"])
        node, = plan["tree_diff"]["operators"]
        self.assertEqual(node["base"], {"operator_type": "Scan"})
        self.assertEqual(node["head"], {"operator_type": "SearchCoveringIndex"})
        for invalid in ([[1, 1, 0, "SCAN t"]], [[1, 0, 0, "secret"]],
                        [[1, 0, 0, "SCAN t"], [1, 0, 0, "SEARCH t"]]):
            with self.assertRaises(EXT["InvalidInput"]):
                self.plan("sqlite", invalid, after)

    def test_postgres_actuals_keep_units_and_ignore_query_text(self):
        node = {"Node Type": "Index Scan", "Actual Rows": 2, "Actual Loops": 8,
                "Actual Total Time": 0.032, "Shared Read Blocks": 7,
                "Index Cond": "private", "Plan Rows": 128}
        plan = self.plan("postgresql", [{"Plan": node}],
                         [{"Plan": {**node, "Node Type": "Seq Scan"}}])
        self.assertNotIn("private", json.dumps(plan))
        self.assertFalse(plan["tree_diff"]["same_tree"])
        row = plan["tree_diff"]["operators"][0]["base"]
        self.assertEqual(row, {"operator_type": "Index Scan", "rows_per_loop": 2,
                               "loops": 8, "time_ns_per_loop": 32000, "shared_read_blocks": 7})
        for bad in ({"Node Type": "Index Scan", "Plan Rows": 1}, {**node, "Actual Loops": True},
                    {**node, "Node Type": "private"}, {**node, "Plans": "oops"}):
            with self.assertRaises(EXT["InvalidInput"]):
                self.plan("postgresql", [{"Plan": node}], [{"Plan": bad}])

    def test_case_outcomes_pair_by_trace_once_and_count_missing(self):
        before = {"case": "case-a", "trace_id": "a"*32, "input_tokens": 100,
                  "output_tokens": 50, "quality_bps": 10000}
        after = {"case": "case-a", "trace_id": "b"*32, "input_tokens": 80,
                 "output_tokens": 55, "cost_usd_micros": 5, "quality_bps": 5000}
        spec = {"quality_metric": "exact_match", "base": [before], "head": [after]}
        path = self.save("usage", spec)
        flags = {**FLAGS, "outcomes": path, "diagnose": True}
        report = EXT["walk"](flags)
        case, = report["outcomes"]["cases"]
        self.assertEqual(case["deltas"], {"input_tokens": -20, "output_tokens": 5,
                                         "quality_bps": -5000, "cost_usd_micros": None})
        self.assertEqual(case["worse"], ["output_tokens", "quality_bps"])
        self.assertEqual(report["outcomes"]["summary"]["input_tokens"]["head"], 80)
        self.assertEqual(report["outcomes"]["summary"]["cost_usd_micros"]["measured_pairs"], 0)
        self.save("usage", {**spec, "head": []})
        case, = EXT["walk"](flags)["outcomes"]["cases"]
        self.assertIsNone(case["head"])
        self.assertFalse(case["worse"])
        for change in ({"trace_id": "a"*32}, {"quality_bps": 10001}, {"input_tokens": True},
                       {"cost_usd_micros": -1}, {"prompt": "private"}, {"case":"case-b"}):
            self.save("usage", {**spec, "head": [{**after, **change}]})
            with self.assertRaises(EXT["InvalidInput"]):
                EXT["walk"](flags)
        self.save("usage", {**spec, "base": [before, before]})
        with self.assertRaises(EXT["InvalidInput"]):
            EXT["walk"](flags)

    def test_diagnosis_separates_observations_replay_and_unknowns(self):
        pair = {"profile-pair": str(V02 / "profile-pair.json")}
        old = EXT["walk"]({**FLAGS, **pair})
        report = EXT["walk"]({**FLAGS, **pair, "diagnose": True})
        diagnosis = report.pop("diagnosis")
        self.assertEqual(report, old)
        item, = diagnosis["items"]
        self.assertEqual(item["group_index"], 0)
        self.assertIn("db_reads", item["unmeasured"])
        self.assertIn("attempts_and_failures", item["checks"])
        self.assertIn("cache_miss", item["checks"])
        self.assertEqual([(a["attempt"], a["status"], a["duration_ns"]) for a in item["attempts"]["head"]],
                         [(1, "error", 4_000_000), (2, "ok", 18_000_000)])
        self.assertNotIn("SYNTHETIC_", json.dumps(diagnosis))
        self.assertIn("plan_change", item["checks"])
        self.assertNotIn("more_reads", item["checks"])
        self.assertEqual(item["largest_phase_increase"], "execute_ns")
        self.assertTrue(all(diagnosis["guidance"][key] for key in item["checks"]))
        for mode in ({"graph": True}, {"doctor": True}, {"timeline": True},
                     {"report-version": 1}, {"diagnose": 1}):
            with self.assertRaises(EXT["InvalidInput"]):
                EXT["walk"]({**FLAGS, "diagnose": True, **mode})
        report = EXT["walk"]({"base": str(FIXTURES / "synthetic-base.jsonl"),
                              "head": str(FIXTURES / "synthetic-head.jsonl"), "diagnose": True})
        diagnosis = report["diagnosis"]
        self.assertEqual(diagnosis["unmatched"], 5)
        for item in diagnosis["items"]:
            group = report["groups"][item["group_index"]]
            self.assertEqual(group["status"], "paired")
            if group["case_id"] == "case-b":
                self.assertEqual(item["checks"], ["more_reads"])

    def test_replay_checks_do_not_turn_a_moved_scan_into_a_new_scan(self):
        query = [[1, 0, 0, "SCAN hidden"]]
        wrapped = [[1, 0, 0, "MATERIALIZE hidden"], [2, 1, 0, "SCAN hidden"]]
        moved = self.plan("sqlite", query, wrapped)
        self.assertEqual(EXT["replay_check"](moved), "plan_change")
        self.assertEqual(EXT["replay_check"](self.plan(
            "sqlite", [[1, 0, 0, "SEARCH hidden USING INDEX idx (x=?)"]], query)), "scan_change")

    def test_divergent_model_tool_choices_are_not_comparable(self):
        from examples.repo_agent import run
        choices = iter(("tests", "scripts", "scripts", "scripts"))

        def ask(question):
            if question.startswith("Choose"):
                return next(choices), 10, 1
            count = question.split("returned ")[1].split(".")[0]
            return count, 20, 1

        result = run(ask, self.root)
        self.assertEqual(result["exact_answers"], {"base": 2, "head": 1})
        inputs = {key: str(self.root / (key + ".json")) for key in
                  ("base", "head", "outcomes", "profile-pair")}
        report = EXT["walk"]({**inputs, "input-format": "otlp-json", "diagnose": True})
        self.assertEqual(report["diagnosis"]["unmatched"], 2)
        self.assertEqual(report["profile"]["case_id"], "scripts")
        self.assertEqual(report["outcomes"]["summary"]["quality_bps"]["delta"], -5000)
        self.assertEqual(report["outcomes"]["summary"]["input_tokens"]["base"], 60)
