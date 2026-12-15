import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from scripts import large_compare as large


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "large_compare.py"
compare_large = large.compare_large
PRIVATE = "do-not-echo"


def row(case, trace, span=1, **extra):
    return {
        "case": case, "tool_call": "lookup", "query_shape": "lookup.by.id",
        "span_id": f"{span:016x}", "trace_id": f"{trace:032x}", "attempt": 1,
        **extra,
    }


def write(path, rows):
    with path.open("w", encoding="utf-8") as out:
        for event in rows:
            out.write(json.dumps(event) + "\n")


class LargeCompareTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name).resolve()
        self.base = self.directory / (PRIVATE + "-base")
        self.head = self.directory / (PRIVATE + "-head")
        self.scratch = self.directory / "scratch"
        self.scratch.mkdir()

    def cli(self, *args):
        result = subprocess.run(
            [sys.executable, "-B", str(SCRIPT), "--base", str(self.base),
             "--head", str(self.head), *args],
            env={**os.environ, "TMPDIR": str(self.scratch)}, cwd=self.directory,
            capture_output=True, text=True, timeout=90,
        )
        self.assertEqual(list(self.scratch.iterdir()), [])
        self.assertNotIn(PRIVATE, result.stdout + result.stderr)
        return result

    def test_v2_parity_for_retries_slots_and_unknown_totals(self):
        base = [
            row("z", 1, duration_ns=0, status="ok", db_reads=0, plan_cache="hit-template"),
            row("a", 2, call_slot="second", duration_ns=1, db_reads=5),
            row("a", 2, 2, call_slot="first", duration_ns=0, db_reads=0),
            row("only", 3),
            row("mismatch", 4, call_slot="step", duration_ns=0),
        ]
        head = [
            row("a", 5, 3, call_slot="first", attempt=9, duration_ns=4, db_reads=None),
            row("z", 6, 2, attempt=2, duration_ns=2**64 - 1, status="error",
                db_reads=12, plan_cache="miss", statement=PRIVATE),
            row("a", 5, 2, call_slot="second", duration_ns=None, db_reads=3),
            row("z", 6, duration_ns=10, status="ok", db_reads=1, plan_cache="miss"),
            row("a", 5, call_slot="first", duration_ns=0),
            row("mismatch", 7, duration_ns=50),
        ]
        write(self.base, base)
        write(self.head, head)
        for metric in ("duration_ns", "db_reads", "attempts", "failed_attempts",
                       "plan_cache_misses"):
            with self.subTest(metric=metric):
                standard = large.EXT["walk"]({
                    "base": str(self.base), "head": str(self.head), "rank-by": metric,
                })
                expected = []
                for item in standard["ranking"]["items"]:
                    group = standard["groups"][item["group_index"]]
                    for arm in ("base", "head"):
                        del group[arm]["trace_id"], group[arm]["spans"]
                    expected.append(group)
                report = compare_large(self.base, self.head, metric)
                self.assertEqual(report["groups"], expected)
                self.assertEqual(report["large"]["omitted"], {
                    **{key: len(value) for key, value in standard["ranking"]["excluded"].items()},
                    "over_limit": 0,
                })
                self.assertEqual(report["large"]["missing_case_counts"], {"base": 0, "head": 1})
                self.assertNotIn(PRIVATE, json.dumps(report))
        self.assertEqual(compare_large(self.base, self.head)["groups"][0]["head"]["duration_ns"],
                         2**64 + 9)

    def test_stable_top_k_and_omissions(self):
        base = [row("b", 2, duration_ns=1), row("a", 1, duration_ns=1),
                row("c", 3, duration_ns=1), row("d", 4, duration_ns=1)]
        head = [row("c", 7, duration_ns=8), row("a", 5, duration_ns=3),
                row("b", 6, duration_ns=3), row("d", 8, duration_ns=0)]
        write(self.base, base)
        write(self.head, head)
        report = compare_large(self.base, self.head, limit=2)
        self.assertEqual([g["case_id"] for g in report["groups"]], ["c", "a"])
        self.assertEqual(report["large"]["omitted"],
                         {"unmatched": 0, "unmeasured": 0, "non_increasing": 1, "over_limit": 1})
        write(self.base, reversed(base))
        write(self.head, reversed(head))
        self.assertEqual(compare_large(self.base, self.head, limit=2), report)
        self.assertEqual(compare_large(self.base, self.head, "db_reads")["groups"], [])
        write(self.head, [row("a", 5, duration_ns=10_000_000)])
        selected = json.loads(self.cli("--diagnose", "--limit", "1").stdout)
        item, = selected["diagnosis"]["items"]
        self.assertEqual((item["group_index"], item["checks"]), (0, ["duration"]))
        self.assertEqual(selected["large"]["omitted"]["unmatched"], 3)

    def test_rejects_identity_conflicts_even_after_top_k_is_full(self):
        first = row("z", 9, duration_ns=0)
        for conflict in (
            row("zz", 9, 2),
            row("zz", 2, 2),
            row("z", 1, 2, attempt=2),
            row("z", 9, 1, attempt=2),
            row("z", 9, 2, query_shape="other"),
            row("z", 9, 2, call_slot="slot"),
        ):
            with self.subTest(conflict=conflict):
                write(self.base, [first, row("a", 1, duration_ns=0), conflict])
                write(self.head, [row("a", 2, duration_ns=10)])
                result = self.cli("--limit", "1")
                self.assertEqual((result.returncode, result.stdout), (2, ""))
                self.assertRegex(result.stderr, "distinct trace|duplicate span|mixed slotted")

    def test_malformed_or_oversized_input_does_not_leak(self):
        write(self.head, [])
        valid = json.dumps(row("z", 1)).encode()
        for bad in (
            valid[:-1] + b',"case":"do-not-echo"}',
            b'\xff',
            valid[:-1] + b',"extra":NaN}',
            valid.ljust(large.MAX_ROW_BYTES, b' ') + b'\n',
            json.dumps(row("z", 1, arm="head")).encode(),
        ):
            with self.subTest(size=len(bad)):
                self.base.write_bytes(bad)
                result = self.cli()
                self.assertEqual((result.returncode, result.stdout), (2, ""))

    def test_combined_input_and_output_bounds(self):
        write(self.base, [row("x", 1, duration_ns=1)])
        write(self.head, [row("x", 2, duration_ns=2)])
        size = self.base.stat().st_size + self.head.stat().st_size
        for changes in ({"MAX_INPUT_BYTES": size - 1}, {"MAX_OUTPUT_BYTES": 1}):
            with patch.multiple(large, **changes):
                with self.assertRaises(large.InvalidInput):
                    compare_large(self.base, self.head)
        for limit in (0, -1, True, large.MAX_LIMIT + 1):
            with self.assertRaises(large.InvalidInput):
                compare_large(self.base, self.head, limit=limit)

    def test_case_limit_combines_arms(self):
        write(self.base, (row("same", 1, i, attempt=i) for i in range(1, 2501)))
        write(self.head, (row("same", 2, i, attempt=i) for i in range(1, 2501)))
        self.assertEqual(compare_large(self.base, self.head)["large"]["total_rows"], 5000)
        with self.head.open("a") as out:
            out.write(json.dumps(row("same", 2, 2501, attempt=2501)) + "\n")
        result = self.cli()
        self.assertEqual((result.returncode, result.stdout), (2, ""))
        self.assertRegex(result.stderr, "one case.*5000")

    def test_private_spool_contains_only_validated_fields(self):
        write(self.base, [row("sample", 1, statement=PRIVATE, _times=[PRIVATE])])
        write(self.head, [row("sample", 2, duration_ns=3, prompt=PRIVATE)])
        original = tempfile.TemporaryDirectory

        class InspectDirectory(original):
            def __exit__(directory, *args):
                try:
                    folder = Path(directory.name)
                    self.assertEqual(folder.stat().st_mode & 0o077, 0)
                    data = b"".join(path.read_bytes() for path in folder.iterdir())
                    self.assertIn(b"sample", data)
                    self.assertNotIn(PRIVATE.encode(), data)
                finally:
                    super().__exit__(*args)

        with patch.object(tempfile, "TemporaryDirectory", InspectDirectory):
            compare_large(self.base, self.head)

    def test_cli_100k_rows(self):
        cases = 50_000
        write(self.base, (row(f"c{i:05}", i, duration_ns=0) for i in range(cases, 0, -1)))
        write(self.head, (row(f"c{i:05}", cases + i, duration_ns=i) for i in range(1, cases + 1)))
        result = self.cli("--rank-by", "duration_ns", "--limit", "50")
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        report = json.loads(result.stdout)
        self.assertEqual((report["schema_version"], report["mode"]), (2, "large"))
        counts = report["large"]
        self.assertEqual((counts["total_rows"], counts["total_groups"]), (100_000, 50_000))
        self.assertEqual((counts["returned_groups"], counts["omitted_groups"]), (50, 49_950))
        self.assertEqual(counts["omitted"]["over_limit"], 49_950)
        self.assertEqual([g["case_id"] for g in report["groups"]],
                         [f"c{i:05}" for i in range(cases, cases - 50, -1)])
        self.assertEqual([(item["group_index"], item["delta"]) for item in report["ranking"]["items"]],
                         [(i, cases - i) for i in range(50)])
