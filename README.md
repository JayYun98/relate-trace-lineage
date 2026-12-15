# Relate Trace Lineage

**Performance regression analysis for database-backed AI agents.**

Which tool call changed, how much work did its database attempts do, and did
the agent still return the right answer? Compare two runs of the same workload
by case, tool, call slot and query shape. Follow a change to its attempts,
inspect a saved plan, and check the case's token use, cost and quality.

Trace Lineage is a third-party [Relate command extension](https://relatedb.ai/docs/reference/cli/extension/).
The extension reads local JSONL or OpenTelemetry (OTLP) JSON and returns JSON.
It needs Python 3 and the Relate CLI. Analysis opens no network connection
and does not query your database. The optional examples run real local queries.

**Try it now:** open [the offline viewer](viewer/index.html) from a local
checkout. Its synthetic example includes a failed attempt, a successful retry
and a plan change. No installation is needed to explore the example.

[Capture a run](#capture-and-compare-a-real-database-call) · [Install](#quickstart) · [Regression analysis](#regression-analysis) · [Agent setup](#agent-setup) · [Playground](#visualize-a-comparison-in-relate-playground)

## Why did the lookup spend 14 ms more in database attempts?

In the [sample traces](tests/fixtures/v02), the agent calls `lookup` for
`case-a`. The baseline succeeds on its first attempt. In the candidate,
the first attempt fails and the next one succeeds.

| Evidence for `item.lookup` | Baseline | Candidate | Change |
| --- | ---: | ---: | ---: |
| DB attempts | 1 | 2 | +1 |
| Failed attempts | 0 | 1 | +1 |
| Plan cache misses | 0 | 1 | +1 |
| Sum of attempt durations | 8 ms | 22 ms | +14 ms |
| Database reads | Unknown | Unknown | Unknown |

A separate `PROFILE` replay shows a change from `NodeByLabelScan` to
`NodeIndexSeek`. The trace still shows more time spent in DB attempts.
Start with the failed span and its retry. The replay alone cannot explain
the delay or fill in the missing read counts.

```mermaid
flowchart TD
    A["Baseline and candidate traces"] --> B["Match tool calls by case and query shape"]
    B --> C["Inspect database attempts"]
    C --> D["Retries and failures"]
    C --> E["Plan cache and engine timings"]
    C --> F["Measured database reads"]
    D --> G["Compare changes with span evidence"]
    E --> G
    F --> G
    P["Saved PROFILE replays"] -.->|Optional plan comparison| G
    G --> H["Choose a call to investigate"]
    G --> I["Check CI limits"]
```

## Capture and compare a real database call

Download the [v0.3.0 tools archive](https://github.com/JayYun98/relate-trace-lineage/releases/download/v0.3.0/trace-lineage-tools-0.3.0.tar.gz)
and extract it into a new directory, or use the [tagged checkout](#quickstart).

From that directory, with Python 3.9+ and an extension-capable `relate`
on your path, run:

```sh
python3 -B examples/tool_agent.py --out demo
```

The [shipping example](examples/tool_agent.py) creates a temporary Relate store,
captures two runs, checks three cart totals, and installs the local extension
in a temporary configuration. Choose a new output directory for each run.
Open [viewer/index.html](viewer/index.html) in a browser and select
**Open report → demo/report.json**.

- Select **standard / lookup / shipping**. The candidate omits a parameter,
  then retries with it. The total is still 35. Durations include CLI startup.
- Compare **Database**, **Plan replay** and **Spans**. A retry can add work
  even when the replay uses the same operators. Read counts stay unknown
  unless the caller measured them.
- Follow [the Python capture recipe](skills/relate-trace-lineage/references/tools.md#capture-without-a-collector)
  to wrap your own DB calls. No collector or OpenTelemetry SDK is required.

[![Offline viewer showing an 8 ms baseline and a 4 ms failure followed by an 18 ms retry](viewer/overview.png)](viewer/index.html)

The screenshot uses the fixed synthetic traces above. Timings in your local
example will vary.

## Quickstart

You need Python 3.9+ and a Relate CLI build with extension support (tested
with v1.6.0). Install the [v0.3.0 release](https://github.com/JayYun98/relate-trace-lineage/releases/tag/v0.3.0):

```sh
relate extension install trace-lineage --github JayYun98/relate-trace-lineage@v0.3.0
relate extension list
relate run trace-lineage --help
```

For the examples, use the extracted tools archive or clone the release:

```sh
git clone --branch v0.3.0 https://github.com/JayYun98/relate-trace-lineage.git
cd relate-trace-lineage
```

Run the following command from the checkout or tools directory.
The fixtures include both traces and the saved plans, so you can try it
without a live database.

```sh
relate run trace-lineage --database :memory: --input-format otlp-json \
  --base tests/fixtures/v02/otel-base.json \
  --head tests/fixtures/v02/otel-head.json \
  --profile-pair tests/fixtures/v02/profile-pair.json
```

Read `groups[0].deltas` for changes (candidate minus baseline) and
`profile.tree_diff` for replay evidence. Durations in JSON are nanoseconds:
`14000000` is 14 ms.

If Relate already pins an older release, [review the new pin](https://relatedb.ai/docs/reference/cli/extension/).
Use `--approve <full-commit-sha>` to require the commit you reviewed or
`--re-approve` to accept the new release.

### Use your own traces

Record one span per database attempt. Use stable labels for the case,
tool call, and query shape, and keep the attempt number separate.
For OTLP, mark the selected spans with `trace_lineage.role=db.attempt`.
See the [capture recipe and field types](skills/relate-trace-lineage/references/tools.md#capture-a-run).

- **Compare normalized JSONL:** pass `--base before.jsonl --head after.jsonl`.
  Add `--report-version 1` for the legacy JSONL report.
- **Extract marked attempts:** use `--normalize --input-format otlp-json --base run.json`.
  The output excludes raw query text, parameters, status messages, and result rows.
  Use non-sensitive labels. JSON reports retain trace and span IDs for investigation.
- **Inspect a plan:** [attach a saved PROFILE pair](skills/relate-trace-lineage/references/tools.md#attach-a-profile-pair)
  for a matched group. Keep the replay inputs and graph data comparable.

## Regression analysis

Use the [v0.3.0 extension](#quickstart) and run the examples from the
matching checkout or tools directory.

### Investigate a regression with agent outcomes

```sh
relate run trace-lineage --database :memory: --input-format otlp-json \
  --base tests/fixtures/v02/otel-base.json --head tests/fixtures/v02/otel-head.json \
  --profile-pair tests/fixtures/v02/profile-pair.json \
  --diagnose --outcomes tests/fixtures/outcomes.json > comparison.json
```

Open `comparison.json` in the viewer, or read `diagnosis.items[0]` and follow
`group_index` into `groups`. The first candidate attempt failed after 4 ms.
Execution time increased by 11 ms across attempts. Check the failed span
before attributing the delay to the plan change.

In this synthetic example, the case consumed 110 more input tokens and 50
more output tokens. Its reported cost rose by $0.000450 and its score fell
from 95% to 90%. `--outcomes` counts a case once even if it made several
database calls. It never estimates a price or grades an answer.

| Task | Input or command |
| --- | --- |
| [Capture without a collector](skills/relate-trace-lineage/references/tools.md#capture-without-a-collector) | `from scripts.trace_capture import capture` |
| [Check a local model's answers](skills/relate-trace-lineage/references/tools.md#run-a-local-model) | `examples/repo_agent.py` with a local MLX model and SQLite |
| [Compare plans from other engines](skills/relate-trace-lineage/references/tools.md#compare-postgresql-or-sqlite-plans) | `--profile-pair` with `engine: postgresql` or `sqlite` |
| [Prioritize calls](skills/relate-trace-lineage/references/tools.md#investigate-a-call) | `--diagnose` |
| [Compare case outcomes](skills/relate-trace-lineage/references/tools.md#compare-case-outcomes) | `--outcomes outcomes.json` |
| [Rank large files](skills/relate-trace-lineage/references/tools.md#rank-large-files) | `python3 scripts/large_compare.py --base base.jsonl --head head.jsonl --diagnose` |
| [Explore a report offline](skills/relate-trace-lineage/references/tools.md#open-a-report-offline) | Open `viewer/index.html` and select a comparison JSON file |

### Which call should I investigate first?

```sh
relate run trace-lineage --database :memory: --rank-by db_reads \
  --base tests/fixtures/synthetic-base.jsonl \
  --head tests/fixtures/synthetic-head.jsonl
```

The example ranks `case-a` (+10 reads) ahead of `case-b` (+9). The latter
used more reads without retrying. Five groups had no match and one had
incomplete measurements. Follow `ranking.items[].group_index` into `groups`
to find the spans. Check `ranking.excluded` to see what the ranking left out.

### How much time did parallel calls take?

Two 10 ms attempts that overlap for 5 ms contribute 20 ms of summed
duration but cover only 15 ms of elapsed time.

```text
Tool A  |██████████     |
Tool B  |     ██████████|
        0    5    10   15 ms
```

Use the original OTLP export for timing. Normalized JSONL omits timestamps.

```sh
relate run trace-lineage --database :memory: --timeline --input-format otlp-json \
  --base tests/fixtures/v02/otel-base.json --head tests/fixtures/v02/otel-head.json
```

In the retry example, the candidate has a 4 ms failed attempt, a 26 ms
gap, and an 18 ms successful attempt. The two spans cover **22 ms of a
48 ms window**. The gap tells you when no DB attempt was observed. Check
the parent trace to find out what the agent was doing then.

### Command guide

| Task | Flag or input |
| --- | --- |
| [Check pairing and missing measurements](skills/relate-trace-lineage/references/tools.md#diagnose-local-inputs) | `--doctor` |
| [Distinguish calls with the same name](skills/relate-trace-lineage/references/tools.md#distinguish-calls-that-share-a-name) | Stable `call_slot` per workload step |
| [Map custom OTLP attributes](skills/relate-trace-lineage/references/tools.md#map-existing-otlp-exports) | `--otlp-map map.json` |
| [Rank measured increases](skills/relate-trace-lineage/references/tools.md#rank-increases) | `--rank-by db_reads` or `--rank-by duration_ns` |
| [Inspect gaps and overlap](skills/relate-trace-lineage/references/tools.md#inspect-an-attempt-timeline) | `--timeline` |
| [Combine files from one run](skills/relate-trace-lineage/references/tools.md#combine-split-exports) | `--shards` |
| [Compare independent repetitions](skills/relate-trace-lineage/references/tools.md#compare-repeated-runs) | `--runs pairs.json` |
| [Enforce regression limits in CI](skills/relate-trace-lineage/references/tools.md#check-regression-limits) | `--policy limits.json` and [the CI script](scripts/check_policy.py) |
| [Attach multiple replay plans](skills/relate-trace-lineage/references/tools.md#attach-several-replay-plans) | `--profile-pair plans.json` |
| [Find the first observed failure and recovery](skills/relate-trace-lineage/references/tools.md#locate-a-regression) | `--history --runs pairs.json --policy limits.json` |

A missing value stays unknown. With CI limits, a measured violation fails
the check. If no limit was exceeded but required evidence is missing, the
verdict is `inconclusive`. See the [tool reference](skills/relate-trace-lineage/references/tools.md)
for input limits, report formats, and examples.

## Agent setup

The extension runs the analysis. The [agent skill](skills/relate-trace-lineage/SKILL.md)
helps a coding agent select commands and interpret the results. To use
the released skill with Codex, run this from your agent project's root:

```sh
gh skill install JayYun98/relate-trace-lineage relate-trace-lineage \
  --pin v0.3.0 --agent codex --scope project
```

Install the [extension](#quickstart) in the agent’s shell as well. The
[tools archive](https://github.com/JayYun98/relate-trace-lineage/releases/download/v0.3.0/trace-lineage-tools-0.3.0.tar.gz) includes the capture helper, viewer, and large-file ranker.

Try asking your agent:

> Compare `before.jsonl` and `after.jsonl`. Which lookup added the most DB
> reads? Show both totals, cite the spans, and tell me which calls you
> couldn't compare.

## Visualize a comparison in Relate Playground

Try the [ready-to-paste Cypher example](examples/playground/lineage.cypher)
in [Relate Playground](https://relatedb.ai/playground/), or see the
[screenshot](examples/playground/lineage.png). To generate the same Cypher,
run this from the checkout root after installation:

```sh
relate run trace-lineage --database :memory: \
  --input-format otlp-json --base tests/fixtures/v02/otel-base.json \
  --head tests/fixtures/v02/otel-head.json \
  --profile-pair tests/fixtures/v02/profile-pair.json --graph > lineage.cypher
```

Load the sample data if the welcome dialog appears. Paste `lineage.cypher` into the query
editor, click **Run**, and open **Graph**. Select the comparison node to
see the head-minus-base deltas and signals, or select an arm to see its
totals. Use a fresh Playground session for each import: the exported
query creates nodes in the browser's sandbox each time it runs.

The [graph reference](skills/relate-trace-lineage/references/tools.md#visualize-a-comparison)
describes case filtering, the graph properties, and what goes into the export.

## How to use this in an optimization cycle

Use your tracing backend to find an execution and your evaluation harness to
score it. Trace Lineage answers a narrower question: which **database attempts**
changed between these cases? It links measurements and replay evidence to a
specific tool call. Your application still owns the change and the rerun.

Local checks cover a scripted agent against Relate and a Qwen3-4B agent that
chooses SQLite tools over this repository's tracked files. Both examples test
answers independently of query plans. These checks do not establish production
latency, billing accuracy, or time saved by an engineer.

```mermaid
flowchart TD
    A["Capture a baseline and a candidate"] --> B["Compare calls and rank increases"]
    B --> C["Inspect spans and replay plans"]
    C --> D["Propose one change"]
    D --> E["Apply it and rerun the same workload"]
    E --> F{"Do performance and quality checks pass?"}
    F -->|Yes| G["Review the change for adoption"]
    F -->|No| C
```

## Develop the package

To try a local build, run these commands from a source checkout in a separate shell:

```sh
export XDG_CONFIG_HOME="$(mktemp -d)"
relate extension install trace-lineage --from "$PWD/package"
relate run trace-lineage --help
python3 -B -m unittest discover -s tests -v
python3 -B tests/smoke_relate.py --relate relate
gh skill publish --dry-run
./build-assets.sh
```

To check the published tag, run `python3 -B tests/smoke_relate.py --relate relate --github`.

The build writes four Relate archives for macOS and Linux (amd64 and
arm64) plus a skill archive and a companion tools archive. Extract the tools
archive into a fresh directory for the Python helpers, examples, local
package and viewer. The model example needs a Git checkout. The Relate payload contains
only the manifest and the executable; it uses the platform's Python 3.
The executable embeds the [Apache 2.0 license](LICENSE). Its initial
comparison logic adapts the Trace Lineage prototype at `7cbb31ca`;
the stdio client adapts Relate's generated Python template at `e218cca7`.
