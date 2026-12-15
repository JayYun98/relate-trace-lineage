import json
import os
import runpy
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "package"
SCRIPT = PACKAGE / "trace-lineage.py"
FIXTURES = Path(__file__).with_name("fixtures")
BASE = FIXTURES / "synthetic-base.jsonl"
HEAD = FIXTURES / "synthetic-head.jsonl"
EXPECTED = json.loads((FIXTURES / "expected.json").read_text())
MANIFEST = json.loads((PACKAGE / "extension.json").read_text())
WALK = runpy.run_path(str(SCRIPT))["walk"]
PRIVATE = "do-not-echo"


def run_child(envelope, *, protocol="2025-06-18", refused=False):
    def response(request_id, **fields):
        return {"jsonrpc": "2.0", "id": request_id, **fields}

    messages = [
        envelope,
        {"jsonrpc": "2.0", "method": "notifications/message"},
        response(1, result={"protocolVersion": protocol}),
    ]
    if refused:
        messages.append(response(2, error={"code": -32602, "message": PRIVATE}))
    else:
        messages.append(response(2, result={
            "content": [{"type": "text", "text": "{}"}], "isError": False,
        }))
    child = subprocess.run([str(SCRIPT)], input="\n".join(map(json.dumps, messages)) + "\n",
                           capture_output=True, encoding="utf-8", timeout=5, cwd=FIXTURES)
    return child, [json.loads(line) for line in child.stdout.splitlines()]


class TraceLineageTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=ROOT, prefix=".test-")
        self.addCleanup(directory.cleanup)
        self.input = Path(directory.name) / PRIVATE
        self.row = json.loads(BASE.read_text().splitlines()[0])

    def test_mcp_parity_with_legacy_cypher(self):
        child, messages = run_child({"base": BASE.name, "head": HEAD.name, "report-version": 1})
        self.assertEqual((child.returncode, child.stderr), (0, ""))
        self.assertEqual(messages[:2], [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                "protocolVersion": MANIFEST["protocol"], "capabilities": {},
                "clientInfo": {"name": MANIFEST["name"], "version": MANIFEST["version"]},
            }},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
        ])
        self.assertEqual(len(messages), 3)
        report = messages[2]
        self.assertEqual((report["id"], report["method"], report["params"]["name"]),
                         (2, "tools/call", "report_output"))
        arguments = report["params"]["arguments"]
        self.assertEqual(set(arguments), {"text"})
        self.assertEqual(len(arguments["text"].splitlines()), 1)
        self.assertEqual(arguments["text"], json.dumps(EXPECTED, separators=(",", ":")))

    def test_ranking_keeps_equal_increases_and_excludes_decreases(self):
        base, head = [], []
        for index, (slot, reads) in enumerate((("z", 9), ("a", 9), ("down", 0), ("top", 12)), 1):
            row = {**self.row, "call_slot": slot, "span_id": f"{index:016x}", "db_reads": 4}
            base.append(row)
            head.append({**row, "trace_id": "b" * 32, "db_reads": reads})
        second = self.input.with_suffix(".head")
        self.input.write_text("\n".join(map(json.dumps, base)))
        second.write_text("\n".join(map(json.dumps, reversed(head))))
        report = WALK({"base": str(self.input), "head": str(second), "rank-by": "db_reads"})
        groups, ranking = report["groups"], report["ranking"]
        self.assertEqual([(groups[item["group_index"]]["call_slot"], item["delta"])
                          for item in ranking["items"]], [("top", 8), ("a", 5), ("z", 5)])
        excluded, = ranking["excluded"]["non_increasing"]
        self.assertEqual(groups[excluded]["call_slot"], "down")

    def test_report_is_deterministic_when_rows_are_reordered(self):
        lines = HEAD.read_text().splitlines()
        lines[0] = json.dumps({**json.loads(lines[0]), "arm": "head", "statement": PRIVATE})
        self.input.write_text("\n".join(reversed(lines)))
        one, messages = run_child({"base": str(BASE), "head": str(HEAD)})
        two, reversed_messages = run_child({"base": str(BASE), "head": str(self.input)})
        self.assertEqual((one.returncode, two.returncode), (0, 0))
        self.assertEqual(messages, reversed_messages)
        self.assertNotIn(PRIVATE, two.stdout)

    def test_empty_inputs_are_valid(self):
        self.input.touch()
        self.assertEqual(WALK({"base": str(self.input), "head": str(self.input), "report-version": 1}),
                         {"missing_cases": {"base": [], "head": []}, "groups": []})

    def assert_rejected(self, envelope, error_prefix="invalid trace metadata:"):
        child, messages = run_child(envelope)
        self.assertEqual(child.returncode, 2, child.stderr)
        self.assertEqual([m["method"] for m in messages],
                         ["initialize", "notifications/initialized"])
        self.assertTrue(child.stderr.startswith(error_prefix), child.stderr)
        self.assertNotIn(PRIVATE, child.stderr)
        self.assertNotIn(PRIVATE, child.stdout)

    def test_missing_paths_do_not_open_a_fixture(self):
        defaults = {flag["name"]: flag["default"] for flag in MANIFEST["flags"]}
        for envelope in (defaults, {**defaults, "base": str(BASE)}):
            with self.subTest(envelope=envelope):
                self.assert_rejected(envelope, "invalid trace metadata: supply both")

    def test_invalid_metadata_is_rejected_without_echo(self):
        row = self.row
        invalid = {
            "malformed": f'{{"statement":"{PRIVATE}"',
            "non_utf8": b"\xff",
            "blank_line": "\n",
            "non_object": "[]",
            "invalid_constant": json.dumps(row)[:-1] + ', "ignored":NaN}',
            "duplicate_key": json.dumps(row)[:-1] + ', "case":"other"}',
            "conflicting_arm": json.dumps({**row, "arm": "head"}),
            "zero_id": json.dumps({**row, "span_id": "0" * 16}),
            "bad_identifier": json.dumps({**row, "query_shape": "SELECT private query"}),
            "bool_counter": json.dumps({**row, "attempt": True}),
            "large_counter": json.dumps({**row, "db_reads": 10**12 + 1}),
            "duplicate_span": "\n".join(map(json.dumps, [row, {**row, "attempt": 2}])),
            "duplicate_ordinal_across_shapes": "\n".join(map(json.dumps, [
                row, {**row, "span_id": "1" * 16, "query_shape": "other"},
            ])),
            "second_trace_for_same_case": "\n".join(map(json.dumps, [
                row, {**row, "trace_id": "1" * 32},
            ])),
            "same_trace_for_two_cases": "\n".join(map(json.dumps, [
                row, {**row, "case": "other", "span_id": "1" * 16, "attempt": 2},
            ])),
            "reused_trace_across_arms": json.dumps({
                **row, "trace_id": "b" * 32, "span_id": "1" * 16,
            }),
        }
        for name, data in invalid.items():
            with self.subTest(name=name):
                self.input.write_bytes(data if isinstance(data, bytes) else data.encode())
                self.assert_rejected({"base": str(self.input), "head": str(HEAD)})

    def test_missing_and_nonregular_paths(self):
        for path in (self.input, self.input.parent):
            with self.subTest(path=path):
                self.assert_rejected({"base": str(path), "head": str(HEAD)})
        os.mkfifo(self.input)
        self.assert_rejected({"base": str(self.input), "head": str(HEAD)})

    def test_byte_and_total_row_limits(self):
        self.input.write_bytes(b" " * (4 * 1024**2 + 1))
        self.assert_rejected({"base": str(BASE), "head": str(self.input)},
                             "invalid trace metadata: file size limit")
        rows = [
            {**self.row, "span_id": f"{i:016x}", "attempt": i, "db_reads": 10**12}
            for i in range(1, 4994)
        ]
        self.input.write_text("\n".join(map(json.dumps, rows[:-1])))
        report = WALK({"base": str(self.input), "head": str(HEAD)})
        paired = next(group for group in report["groups"] if group["status"] == "paired")
        self.assertEqual(paired["base"]["attempts"], 4992)
        self.assertEqual(paired["base"]["db_reads"], 4992 * 10**12)
        with self.input.open("a") as out:
            out.write("\n" + json.dumps(rows[-1]))
        self.assert_rejected({"base": str(self.input), "head": str(HEAD)},
                             "invalid trace metadata: row limit")

    def test_host_failure_is_sanitized(self):
        envelope = {"base": str(BASE), "head": str(HEAD)}
        for failure in ({"protocol": PRIVATE}, {"refused": True}):
            with self.subTest(failure=failure):
                child, _ = run_child(envelope, **failure)
                self.assertEqual((child.returncode, child.stderr),
                                 (1, "trace lineage: Relate MCP session failed\n"))


if __name__ == "__main__":
    unittest.main()
