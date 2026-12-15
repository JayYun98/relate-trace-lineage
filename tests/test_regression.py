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
