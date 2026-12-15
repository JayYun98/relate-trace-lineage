"""Batch PROFILE evidence through the installed Trace Lineage extension."""

import json
from shutil import copyfile


def smoke_profiles(cli, trace, scratch, fixtures):
    folder = scratch / "tl09-profiles"
    folder.mkdir(exist_ok=True)
    for name, source in (("scan", "base"), ("seek", "head"), ("same", "base")):
        copyfile(fixtures / "v02" / f"profile-{source}.json", folder / f"{name}.json")
    manifest = folder / "pairs.json"
    a = {"case": "case-a", "tool_call": "lookup", "query_shape": "entity.lookup",
         "base": "scan.json", "head": "seek.json"}
    b = dict(a, case="case-b", head="same.json")
    flags = ("--base", fixtures / "synthetic-base.jsonl",
             "--head", fixtures / "synthetic-head.jsonl", "--profile-pair", manifest)
    manifest.write_text(json.dumps({"pairs": [a, b]}))
    report = trace(*flags)
    assert "profile" not in report
    assert report["groups"] == trace(*flags[:4])["groups"]
    profiles = report["profiles"]
    assert isinstance(profiles, list) and len(profiles) == 2
    trees = {(p["case_id"], p["tool_call"], p["query_shape"]): p["tree_diff"] for p in profiles}
    for pair, same, target in ((a, False, "NodeIndexSeek"), (b, True, "NodeByLabelScan")):
        tree = trees[pair["case"], pair["tool_call"], pair["query_shape"]]
        assert tree["same_tree"] is same
        child, = [op for op in tree["operators"] if op["path"] == [0]]
        assert child["base"]["operator_type"] == "NodeByLabelScan"
        assert child["head"]["operator_type"] == target

    cypher = cli("run", "trace-lineage", "--database", ":memory:", "--graph",
                 "--graph-case", "case-b", *flags)
    rendered = cli("query", "--database", ":memory:", "--mode", "jsonl", cypher)
    rows = [json.loads(line) for line in rendered.splitlines()]
    assert len(rows) == 2
    assert {row["arm"]["properties"]["name"] for row in rows} == {"base", "head"}
    for row in rows:
        props = row["comparison"]["properties"]
        assert props["case_id"] == "case-b"
        assert props["profile_tree_changed"] is False

    for case in ("case-a", "case-unknown"):
        manifest.write_text(json.dumps({"pairs": [a, dict(b, case=case)]}))
        try:
            trace(*flags)
        except RuntimeError as error:
            assert "pairs[1]:" in str(error), str(error)
        else:
            raise AssertionError(f"accepted invalid PROFILE selector: {case}")
    print("batch PROFILE trees stay paired with their cases in JSON and rendered Cypher")
