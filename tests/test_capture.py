"""Behavior at the capture API and the extension's OTLP input boundary."""

import json
import os
import stat
import tempfile
import unittest
from pathlib import Path

from test_trace_lineage import ROOT, WALK
from scripts.trace_capture import MAX_ATTEMPTS, capture


LOOKUP = {"tool_call": "lookup", "query_shape": "item.by_id"}


class CaptureTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name) / "base.json"
        self.head = self.base.with_name("head.json")

    def read(self, **options):
        return WALK({"input-format": "otlp-json", "base": str(self.base), **options})

    def test_comparison_after_recovery(self):
        for path in (self.base, self.head):
            with capture(path) as run:
                with run.case("checkout") as case:
                    with case.attempt(**LOOKUP, call_slot="first", attempt=1) as span:
                        span.measure(db_reads=0, parse_ns=11, plan_ns=12,
                                     execute_ns=13, plan_cache="miss")
                    if path == self.head:
                        with self.assertRaises(TimeoutError):
                            with case.attempt(**LOOKUP, call_slot="second", attempt=1):
                                raise TimeoutError("private result")
                    with case.attempt(**LOOKUP, call_slot="second",
                                      attempt=2 if path == self.head else 1):
                        pass
                with run.case("other") as other:
                    with other.attempt(**LOOKUP, attempt=1):
                        pass
        pair = {"head": str(self.head)}
        self.assertEqual(self.read(doctor=True, **pair)["status"], "ready")
        rows = self.read(normalize=True)["rows"]
        self.assertEqual(rows[0]["db_reads"], 0)
        self.assertEqual([rows[0][k] for k in ("parse_ns", "plan_ns", "execute_ns", "plan_cache")],
                         [11, 12, 13, "miss"])
        self.assertNotIn("db_reads", rows[1])
        groups = self.read(**pair)["groups"]
        retry, = [g for g in groups if g.get("call_slot") == "second"]
        self.assertTrue({"attempts_up", "failures_up"}.issubset(retry["signals"]))
        self.assertIsNone(retry["deltas"]["db_reads"])
        cases = self.read(timeline=True, **pair)["cases"]
        self.assertEqual(len({c["trace_id"] for c in cases}), 4)
        self.assertTrue(all(c["coverage"] == "complete" for c in cases))
        head, = [c for c in cases if c["arm"] == "head" and c["case_id"] == "checkout"]
        attempts = head["attempts"]
        self.assertEqual([(a["attempt"], a["status"]) for a in attempts],
                         [(1, "ok"), (1, "error"), (2, "ok")])
        self.assertTrue(all(a["duration_ns"] >= 0 for a in attempts))

    def test_uncaught_error_is_preserved_without_payload(self):
        error = RuntimeError("SELECT secret FROM private_rows")
        with self.assertRaises(RuntimeError) as caught:
            with capture(self.base) as run, run.case("cart") as case:
                with case.attempt(**LOOKUP, attempt=1):
                    raise error
        self.assertIs(caught.exception, error)
        data = self.base.read_text()
        self.assertNotIn("secret", data)
        span, = json.loads(data)["resourceSpans"][0]["scopeSpans"][0]["spans"]
        self.assertEqual(span["status"], {"code": 2})
        self.assertEqual(span["traceId"], case.trace_id)
        self.assertEqual(self.read(normalize=True)["rows"][0]["status"], "error")

    def test_exclusive_private_file(self):
        with capture(self.base):
            if os.name == "posix":
                self.assertEqual(stat.S_IMODE(self.base.stat().st_mode), 0o600)
        data = self.base.read_bytes()
        with self.assertRaises(FileExistsError), capture(self.base):
            pass
        if os.name == "posix":
            self.head.symlink_to(self.base)
            with self.assertRaises(FileExistsError), capture(self.head):
                pass
        self.assertEqual(self.base.read_bytes(), data)

    def test_capture_refuses_open_descriptors(self):
        with self.base.open("wb") as existing:
            with self.assertRaises(TypeError), capture(existing.fileno()):
                pass
            existing.write(b"untouched")
        self.assertEqual(self.base.read_bytes(), b"untouched")

    def test_only_explicit_safe_metadata_is_written(self):
        with capture(self.base) as run:
            with self.assertRaises(ValueError), run.case("private user"):
                pass
            with run.case("cart") as case:
                for invalid in ({"attempt": True}, {"attempt": 0}, {"attempt": 10**12 + 1},
                                {"query_shape": "Upper"}, {"tool_call": "x" * 65},
                                {"query_shape": "SELECT private"}, {"call_slot": "private\n"}):
                    args = {**LOOKUP, "attempt": 1, **invalid}
                    with self.subTest(fields=invalid), self.assertRaises(ValueError), case.attempt(**args):
                        pass
                with case.attempt(**LOOKUP, attempt=1) as span:
                    with self.assertRaises(TypeError):
                        span.measure(rows=["private"])
                    for invalid in ({"db_reads": False}, {"db_reads": 10**12 + 1},
                                    {"parse_ns": -1}, {"plan_ns": 2**63}, {"execute_ns": 0.5},
                                    {"plan_cache": "private"}):
                        with self.subTest(fields=invalid), self.assertRaises(ValueError):
                            span.measure(**invalid)
                with self.assertRaises(ValueError), case.attempt(
                        tool_call="lookup", query_shape="other", attempt=1):
                    pass
                with self.assertRaises(ValueError), case.attempt(**LOOKUP, call_slot="x", attempt=2):
                    pass
            with self.assertRaises(ValueError), run.case("cart"):
                pass
            with self.assertRaises(RuntimeError), case.attempt(**LOOKUP, attempt=2):
                pass
        self.assertNotIn("private", self.base.read_text())
        row, = self.read(normalize=True)["rows"]
        self.assertNotIn("db_reads", row)

    def test_maximal_run_stays_within_reader_limits(self):
        with capture(self.base) as run, run.case("c" * 64) as case:
            labels = dict(tool_call="t" * 64, query_shape="q" * 64, call_slot="s" * 64)
            for index in range(MAX_ATTEMPTS):
                with case.attempt(**labels, attempt=10**12 - index) as span:
                    span.measure(db_reads=10**12, plan_cache="hit-raw-fastpath",
                                 parse_ns=2**63 - 1, plan_ns=2**63 - 1, execute_ns=2**63 - 1)
            with self.assertRaises(ValueError), case.attempt(**labels, attempt=1):
                pass
        self.assertEqual(self.read(doctor=True)["status"], "single_input")
