"""Smoke test the package through a real Relate CLI with isolated config."""

import argparse
import json
import os
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures"
V02 = FIXTURES / "v02"
RELEASE = "JayYun98/relate-trace-lineage@v0.2.0"


def run_smoke(binary, github):
    with tempfile.TemporaryDirectory(prefix="relate-trace-smoke.") as tmp:
        scratch = Path(tmp)
        cfg = scratch / "config"
        cfg.mkdir()
        env = {**os.environ, "XDG_CONFIG_HOME": str(cfg), "DO_NOT_TRACK": "1"}
        for key in ("GITHUB_TOKEN", "GH_TOKEN", "RELATE_GITHUB_API_URL"):
            env.pop(key, None)

        def cli(*args):
            proc = subprocess.run([binary, *map(str, args)], cwd=ROOT, env=env,
                                  capture_output=True, text=True, timeout=45)
            if proc.returncode != 0:
                raise RuntimeError(f"Relate exited {proc.returncode}: {proc.stderr.strip()}")
            return proc.stdout

        print(cli("--version").splitlines()[0])
        if github:
            print(cli("extension", "install", "trace-lineage", "--github", RELEASE).strip())
        else:
            cli("extension", "check", ROOT / "package")
            print(cli("extension", "install", "trace-lineage", "--from", ROOT / "package").strip())
        assert "trace-lineage 0.2.0" in cli("extension", "list")

        def trace(*flags, store=":memory:"):
            out = cli("run", "trace-lineage", "--database", store, *flags)
            return json.loads(out)

        legacy = trace("--base", FIXTURES / "synthetic-base.jsonl",
                       "--head", FIXTURES / "synthetic-head.jsonl", "--report-version", 1)
        assert legacy == json.loads((FIXTURES / "expected.json").read_text())
        print("legacy JSONL report matches v0.1.0")

        store = scratch / "store"
        cli("query", "--database", store, "CREATE (:Sentinel {value: 42})")
        base, head = V02 / "otel-base.json", V02 / "otel-head.json"
        report = trace("--input-format", "otlp-json", "--base", base, "--head", head,
                       "--profile-pair", V02 / "profile-pair.json", store=store)
        assert report["schema_version"] == 2
        group, = report["groups"]
        assert (group["case_id"], group["tool_call"], group["query_shape"]) == (
            "case-a", "lookup", "item.lookup")
        assert group["deltas"]["attempts"] == 1 and group["deltas"]["failed_attempts"] == 1
        assert group["deltas"]["plan_cache_misses"] == 1
        assert group["deltas"]["duration_ns"] == 14_000_000
        assert group["deltas"]["db_reads"] is None
        assert set(group["signals"]) == {
            "attempts_up", "failures_up", "duration_up", "plan_cache_misses_up",
        }
        profile = json.dumps(report["profile"])
        assert "NodeByLabelScan" in profile and "NodeIndexSeek" in profile
        report_text = json.dumps(report)
        assert "SYNTHETIC_QUERY_TEXT_IGNORE_ME" not in report_text
        assert "SYNTHETIC_STATUS_DETAIL_IGNORE_ME" not in report_text
        assert "string-representation" not in report_text
        rows = cli("query", "--database", store, "--mode", "jsonl", "MATCH (n) RETURN n.value AS value")
        assert [json.loads(line) for line in rows.splitlines()] == [{"value": 42}]
        print("OTLP compare and real PROFILE evidence match; existing store unchanged")

        extracted = []
        for arm, path in (("base", base), ("head", head)):
            output = trace("--normalize", "--input-format", "otlp-json", "--base", path)
            assert "SYNTHETIC_" not in json.dumps(output)
            target = scratch / f"{arm}.jsonl"
            assert all("arm" not in row for row in output["rows"])
            target.write_text("".join(json.dumps(row) + "\n" for row in output["rows"]))
            extracted.append(target)
        normalized_report = trace("--base", extracted[0], "--head", extracted[1])
        assert normalized_report["groups"] == report["groups"]
        print("sanitized export round-trips through the JSONL comparison")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--relate", default="relate", help="path to the Relate CLI")
    parser.add_argument("--github", action="store_true", help="use the public release instead of local source")
    options = parser.parse_args()
    run_smoke(options.relate, options.github)
