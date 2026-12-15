"""Check v2 ranking through the installed Trace Lineage CLI."""


def smoke_ranking(trace, fixtures):
    def check(flags, plain, metric, rows, unmatched=(), unmeasured=(), non_increasing=()):
        report = trace(*flags, "--rank-by", metric)
        assert plain["schema_version"] == 2 and "ranking" not in plain
        ranking = report.pop("ranking")
        assert report == plain, f"{metric} ranking changed the comparison"
        assert ranking == {
            "metric": metric, "unit": "ns" if metric == "duration_ns" else "count",
            "items": [{"group_index": i, "base": b, "head": h, "delta": h - b}
                      for i, b, h in rows],
            "excluded": {"unmatched": list(unmatched), "unmeasured": list(unmeasured),
                         "non_increasing": list(non_increasing)},
        }, ranking
        for item in ranking["items"]:
            group = report["groups"][item["group_index"]]
            for arm in ("base", "head"):
                assert group[arm][metric] == item[arm]
                assert len(group[arm]["spans"]) == group[arm]["attempts"]
                assert all(span["span_id"] for span in group[arm]["spans"])

    base, head = fixtures / "synthetic-base.jsonl", fixtures / "synthetic-head.jsonl"
    pair = ("--base", base, "--head", head)
    plain = trace(*pair)
    groups = plain["groups"]
    assert [groups[i]["case_id"] for i in (0, 2, 5)] == ["case-a", "case-b", "case-incomplete"]
    assert groups[2]["regression"] is False
    unmatched = [1, 3, 4, 6, 7]
    check(pair, plain, "db_reads", [(0, 10, 20), (2, 12, 21)], unmatched, unmeasured=[5])
    check(pair, plain, "attempts", [(0, 1, 2), (5, 1, 2)], unmatched, non_increasing=[2])
    reverse = ("--base", head, "--head", base)
    check(reverse, trace(*reverse), "db_reads", [], unmatched, unmeasured=[5], non_increasing=[0, 2])

    v02 = fixtures / "v02"
    single = ("--input-format", "otlp-json", "--base", v02 / "otel-base.json")
    otlp = (*single, "--head", v02 / "otel-head.json", "--min-latency-ms", 15)
    plain = trace(*otlp)
    assert "duration_up" not in plain["groups"][0]["signals"]
    check(otlp, plain, "duration_ns", [(0, 8_000_000, 22_000_000)])
    for metric in ("failed_attempts", "plan_cache_misses"):
        check(otlp, plain, metric, [(0, 0, 1)])
    check(otlp, plain, "db_reads", [], unmeasured=[0])

    for flags, metric in (
        ((*pair, "--report-version", 1), "db_reads"),
        ((*pair, "--graph"), "db_reads"),
        ((*pair, "--doctor"), "db_reads"),
        ((*single, "--normalize"), "duration_ns"),
        (pair, "execute_ns"),
    ):
        try:
            trace(*flags, "--rank-by", metric)
        except RuntimeError as error:
            assert "--rank-by" in str(error), str(error)
        else:
            raise AssertionError(f"accepted {flags} with --rank-by {metric}")
    print("v2 ranking preserves span evidence, exclusions, tie order and signal thresholds")
