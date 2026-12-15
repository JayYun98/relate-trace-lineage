"""Smoke test the package through a real Relate CLI with isolated config."""

import argparse
import json
import os
import subprocess
import tempfile
from pathlib import Path

from smoke_call_slots import smoke_call_slots
from smoke_otlp_map import smoke_otlp_map
from smoke_ranking import smoke_ranking
from smoke_timeline import smoke_timeline
from smoke_history import smoke_history
from smoke_profiles import smoke_profiles
from smoke_policy import smoke_policy
from smoke_runs import smoke_runs
from smoke_shards import smoke_shards

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures"
V02 = FIXTURES / "v02"
VERSION = json.loads((ROOT / "package" / "extension.json").read_text())["version"]
PUBLIC_VERSION = "0.2.1"
RELEASE = f"JayYun98/relate-trace-lineage@v{PUBLIC_VERSION}"


def smoke_doctor(trace, scratch, base, head):
    """Exercise doctor through the installed extension with synthetic OTLP only."""
    private_value = "DOCTOR_PRIVATE_SPAN_VALUE_IGNORE_ME"
    invalid = scratch / "DOCTOR_PRIVATE_INPUT_NAME_IGNORE_ME.json"

    def doctor(base_path, head_path, status, input_statuses, counts=None):
        flags = ["--doctor", "--input-format", "otlp-json", "--base", base_path]
        paths = [base_path]
        if head_path is not None:
            flags += ["--head", head_path]
            paths.append(head_path)
        report = trace(*flags)
        encoded = json.dumps(report, ensure_ascii=False)
        for forbidden in ("SYNTHETIC_QUERY_TEXT_IGNORE_ME",
                          "SYNTHETIC_STATUS_DETAIL_IGNORE_ME",
                          private_value, invalid.name, *map(str, paths)):
            assert forbidden not in encoded, "doctor exposed source data in JSON"
        assert type(report["schema_version"]) is int and report["schema_version"] == 1
        assert report["mode"] == "doctor"
        assert report["status"] == status, (status, report["status"])
        inputs = report["inputs"]
        assert {arm: info["status"] for arm, info in inputs.items()} == input_statuses
        pairing = report["pairing"]
        if counts is None:
            assert pairing is None
        else:
            actual = tuple(pairing[key] for key in ("matched", "base_only", "head_only"))
            assert all(type(count) is int for count in actual) and actual == counts
        issues = report["issues"]
        if status in ("invalid", "unpairable", "partial"):
            assert issues and all(issue["next"] for issue in issues)
            expected_arms = {arm for arm, state in input_statuses.items() if state != "valid"}
            assert {issue["arm"] for issue in issues} == (expected_arms or {"pair"})
        else:
            assert not issues
        return inputs

    valid = {"base": "valid", "head": "valid"}
    inputs = doctor(base, head, "ready", valid, (1, 0, 0))
    assert inputs["base"]["attempts"] == 1
    assert inputs["head"]["attempts"] == 2
    assert inputs["head"]["measured"]["db_reads"] == 0
    # The first head attempt has OTLP ERROR status; both statuses are evidence.
    assert inputs["head"]["measured"]["status"] == 2
    assert inputs["head"]["measured"]["duration_ns"] == 2

    single = doctor(base, None, "single_input", {"base": "valid"})
    assert single["base"]["attempts"] == 1

    # Keep the real, unmarked parent span so this is valid OTLP with no attempts.
    otlp = json.loads(head.read_text())
    spans = otlp["resourceSpans"][0]["scopeSpans"][0]["spans"]
    first, second = spans[1:]

    def write_variant(path):
        path.write_text(json.dumps(otlp), encoding="utf-8")
        return path

    spans[:] = spans[:1]
    unlabeled = write_variant(scratch / "doctor-unlabeled.json")
    doctor(base, unlabeled, "unpairable", {"base": "valid", "head": "empty"})

    def change_shape(span):
        for attr in span["attributes"]:
            if attr["key"] == "trace_lineage.query_shape":
                attr["value"]["stringValue"] = "item.other"
                return
        raise AssertionError("OTLP fixture lacks a query shape")

    spans.extend((first, second))
    change_shape(second)
    second["attributes"].append({"key": "trace_lineage.db_reads", "value": {"intValue": "0"}})
    partial = write_variant(scratch / "doctor-partial.json")
    inputs = doctor(base, partial, "partial", valid, (1, 0, 1))
    assert inputs["head"]["measured"]["db_reads"] == 1

    change_shape(first)
    disjoint = write_variant(scratch / "doctor-disjoint.json")
    doctor(base, disjoint, "unpairable", valid, (0, 1, 1))

    first["spanId"] = private_value
    doctor(base, write_variant(invalid), "invalid", {"base": "valid", "head": "invalid"})

    invalid.write_text('{"source":"DOCTOR_PRIVATE_SPAN_VALUE_IGNORE_ME"', encoding="utf-8")
    doctor(base, invalid, "invalid", {"base": "valid", "head": "invalid"})
    doctor(base, base, "invalid", valid)
    print("doctor distinguishes ready, partial, unpairable, and invalid trace inputs")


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
        assert f"trace-lineage {PUBLIC_VERSION if github else VERSION}" in cli("extension", "list")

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

        if not github:
            enriched = trace("--input-format", "otlp-json", "--base", base, "--head", head,
                             "--diagnose", "--outcomes", FIXTURES / "outcomes.json",
                             "--profile-pair", V02 / "profile-pair.json")
            item, = enriched["diagnosis"]["items"]
            assert item["group_index"] == 0 and "attempts_and_failures" in item["checks"]
            assert item["largest_phase_increase"] == "execute_ns"
            assert [a["status"] for a in item["attempts"]["head"]] == ["error", "ok"]
            assert enriched["outcomes"]["summary"]["cost_usd_micros"]["delta"] == 450
            assert enriched["outcomes"]["summary"]["quality_bps"]["delta"] == -500
            assert enriched["groups"] == report["groups"]
            print("diagnosis connects failed attempts, phase increases and per-case outcomes")
            smoke_doctor(trace, scratch, base, head)
            smoke_call_slots(cli, trace, scratch)
            smoke_otlp_map(trace, scratch)
            smoke_ranking(trace, FIXTURES)
            smoke_timeline(trace, scratch, base, head)
            smoke_history(trace, scratch)
            smoke_profiles(cli, trace, scratch, FIXTURES)
            smoke_policy(trace, scratch, FIXTURES)
            smoke_runs(trace, scratch)
            smoke_shards(trace, scratch, FIXTURES)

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

        cypher = cli("run", "trace-lineage", "--database", store, "--graph",
                     "--input-format", "otlp-json", "--base", base, "--head", head,
                     "--profile-pair", V02 / "profile-pair.json")
        assert cypher.strip() == (ROOT / "examples" / "playground" / "lineage.cypher").read_text().strip()
        assert all(s not in cypher for s in (
            "SYNTHETIC_", group["base"]["trace_id"], group["head"]["trace_id"],
            group["head"]["spans"][0]["span_id"],
        ))
        untouched = cli("query", "--database", store, "--mode", "jsonl",
                        "MATCH (n) RETURN labels(n) AS labels")
        assert [json.loads(line) for line in untouched.splitlines()] == [
            {"labels": ["Sentinel"]},
        ], untouched
        graph_rows = [json.loads(line) for line in cli(
            "query", "--database", ":memory:", "--mode", "jsonl", cypher,
        ).splitlines()]
        assert len(graph_rows) == 2
        comparisons = {r["comparison"]["id"] for r in graph_rows}
        assert len(comparisons) == 1
        for r in graph_rows:
            props = r["comparison"]["properties"]
            assert set(props["signals"]) == set(group["signals"])
            assert props["attempts_delta"] == 1
            assert props["duration_ns_delta"] == "14000000"
            assert props["profile_tree_changed"] is True
            assert "db_reads_delta" not in props
            assert r["arm_link"]["type"] == "HAS_ARM"
            assert r["arm_link"]["start_node"] == r["comparison"]["id"]
            assert r["arm_link"]["end_node"] == r["arm"]["id"]
        arms = {r["arm"]["properties"]["name"]: r["arm"]["properties"] for r in graph_rows}
        assert set(arms) == {"base", "head"}
        assert arms["base"]["attempts"] == 1 and arms["head"]["attempts"] == 2
        assert "db_reads" not in arms["base"] and "db_reads" not in arms["head"]
        subset = cli("run", "trace-lineage", "--database", ":memory:", "--graph",
                     "--graph-case", "case-base-only",
                     "--base", FIXTURES / "synthetic-base.jsonl",
                     "--head", FIXTURES / "synthetic-head.jsonl")
        only, = [json.loads(line) for line in cli(
            "query", "--database", ":memory:", "--mode", "jsonl", subset,
        ).splitlines()]
        assert only["comparison"]["properties"]["case_id"] == "case-base-only"
        assert only["comparison"]["properties"]["status"] == "base_only"
        assert "attempts_delta" not in only["comparison"]["properties"]
        assert only["arm"]["properties"]["name"] == "base"
        print("Cypher export renders the comparison and both arms; export leaves the store unchanged")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--relate", default="relate", help="path to the Relate CLI")
    parser.add_argument("--github", action="store_true", help="use the public release instead of local source")
    options = parser.parse_args()
    run_smoke(options.relate, options.github)
