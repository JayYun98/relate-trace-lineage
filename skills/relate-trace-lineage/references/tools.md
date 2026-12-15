# Trace Lineage tools and how-to

The Relate extension analyzes local files and sends only its report to the
Relate host. The optional capture and model examples run local queries.
Run companion tools from the matching checkout or tools archive.

## Tool list

Set `--database :memory:` so the host uses an isolated in-memory store.
Use the explicit input format when reading OTLP.

| Task | Flags after `relate run trace-lineage --database :memory:` |
| --- | --- |
| Check input readiness (development build) | `--doctor --base run.jsonl`, or also add `--head` |
| Compare normalized attempts | `--base before.jsonl --head after.jsonl` |
| Compare OpenTelemetry exports | `--input-format otlp-json --base before.otlp.json --head after.otlp.json` |
| Use existing export attributes (development build) | Add `--otlp-map map.json` to OTLP doctor, normalize, or compare |
| Extract sanitized attempt records | `--normalize --input-format otlp-json --base run.otlp.json` |
| Compare with saved PROFILE evidence | Add `--profile-pair pair.json` |
| Use the v0.1 JSONL report contract | Add `--report-version 1` |
| Inspect overlapping attempts (development build) | `--timeline --input-format otlp-json --base run.json`, optionally `--head other.json` |
| Rank increases (development build) | Add `--rank-by db_reads` to a version 2 JSON comparison |
| Combine files from one run (development build) | `--shards --base before.json --head after.json` |
| Check repeatability (development build) | `--runs pairs.json` |
| Apply CI limits (development build) | `--policy limits.json` |
| Compare multiple PROFILE replays (development build) | `--profile-pair plans.json` |
| Find failure and recovery boundaries (development build) | `--history --runs pairs.json --policy limits.json` |
| Suggest checks for measured changes (development) | [`--diagnose`](#investigate-a-call) |
| Compare token use, cost and quality (development) | [`--outcomes outcomes.json`](#compare-case-outcomes) |
| Compare PostgreSQL or SQLite plans (development) | [`--profile-pair pair.json` with engine](#compare-postgresql-or-sqlite-plans) |
| Tune latency reporting | Add `--min-latency-ms N` (default 5; integer) |
| Export a Playground graph (v0.2.1+) | Add `--graph`; optionally add `--graph-case CASE` |

**Companion tools:** [Capture](#capture-without-a-collector) · [Local model](#run-a-local-model) · [Large JSONL](#rank-large-files) · [Offline viewer](#open-a-report-offline).

The compare command writes one JSON object to stdout by default. Redirect it
to a file to keep it. Failures return a nonzero exit and no report. Inputs are
limited to 4 MiB per file and 5,000 selected attempts across the run.

To save normalized records as JSONL:

```sh
relate run trace-lineage --database :memory: --normalize \
  --input-format otlp-json --base run.otlp.json > normalized.json
jq -c '.rows[]' normalized.json > run.jsonl
```

## Diagnose local inputs

Check one export with `--doctor --base FILE`, or supply both `--base` and
`--head` for a pairing check. Add `--input-format otlp-json` for OTLP.
The diagnostic returns JSON even when it identifies a problem. Read
`status`; a successful command exit only means the diagnostic ran.

- `single_input`: this file has valid attempts; supply the other run to check pairing.
- `ready`: every group matches by case, tool call, call slot (if used), and query shape.
- `partial`: at least one group matches. Check the counts for each unmatched side.
- `unpairable`: a run has no attempts or no group matches.
- `invalid`: an input or the pair violates the comparison format. See `issues` for the affected side and next action.

`inputs.*.measured` counts how many attempts supply each optional metric.
An explicit zero is a measurement. A missing measurement is unknown.
A matching group is only a label match; confirm the workload stayed comparable.
If `--doctor` is unavailable in the installed release, use `--normalize`
for a single marked OTLP export.

## Map existing OTLP exports

If your spans already carry stable case, call, query shape, and attempt
metadata under other attribute names, you can use them without editing the
export. Create a local mapping file. For example:

```json
{
  "select": {"attribute": "app.span.type", "equals": "database-attempt"},
  "attributes": {
    "case": "app.case",
    "tool_call": "app.tool",
    "query_shape": "app.query.shape",
    "attempt": "app.retry.ordinal",
    "call_slot": "app.workload.step",
    "db_reads": "app.db.reads"
  }
}
```

```sh
relate run trace-lineage --database :memory: --doctor \
  --input-format otlp-json --otlp-map map.json --base before.otlp.json --head after.otlp.json
```

Use a selector key and exact, case-sensitive OTLP `stringValue` that
identifies DB attempt spans. Keys and selector values allow 1–128 ASCII
letters, digits, dots, underscores, or hyphens. Map the four required fields
shown above. Only map optional fields that you measure. The table below gives
supported field types (string or integer); an `intValue` may use OTLP's
decimal string encoding. Native span IDs, timestamps, and status are still
read from the span.

Map only safe metadata. Query text, tool arguments, and output do not belong
in labels or selectors. A selected span missing a required field or carrying
duplicate or incorrectly typed mapped attributes invalidates its input. An
optional field absent from a selected span stays unknown.

The map replaces the standard marker and attribute names for that command.
The same map applies to both files. If the runs use different conventions,
normalize each separately with the appropriate map, save the normalized rows
as JSONL, and compare the two JSONL files.

## Capture without a collector

Use the development checkout or extracted tools archive as your Python import
root. You can also copy `scripts/trace_capture.py` into a Python application.
Wrap only the client operation you want to time:

```python
import sqlite3
from contextlib import closing
from scripts.trace_capture import capture

with closing(sqlite3.connect(":memory:")) as db, capture("run.json") as run:
    with run.case("case-a") as case:
        with case.attempt(tool_call="lookup", query_shape="item.lookup", attempt=1):
            answer = db.execute("SELECT 42").fetchone()
        trace_id = case.trace_id
```

Each case gets a new trace ID. Save it with that case's evaluation if you
want [outcomes](#compare-case-outcomes). Reuse the labels across runs.
For repeated calls, add `call_slot="shipping"` or another stable slot. Use
attempt 2 in the same slot for the first retry. Catch errors **outside** the
attempt block. Exceptions propagate; only their status enters the export.
Raise on failed result envelopes inside the block if the driver does not.

If your driver reports engine counters, bind the context as `span` and call
`span.measure(db_reads=reads, execute_ns=elapsed)` with measured integers.
Never use returned row counts as reads. The span measures the entire block
on the client clock. Keep labels free of user data. One synchronous writer
can record up to 2,500 attempts per new file. The file is created privately,
refuses overwrites and is finalized on context exit, including exceptions.
A failed run can contain only partial coverage.

Run this twice with new paths. Check each export with `--doctor --input-format
otlp-json --base run.json`. For a full example with a disposable Relate
database, run `python3 -B examples/tool_agent.py --out demo`. Open
`demo/report.json` in the [offline viewer](#open-a-report-offline).

## Investigate a call

Use `--diagnose` with a version 2 JSON comparison. It works with `--rank-by`,
`--policy`, `--profile-pair`, and `--outcomes`. It cannot be combined with
`--runs`, `--doctor`, `--normalize`, `--timeline` or `--graph`.

1. Start at `diagnosis.items[0]` if present. Follow `group_index` to
   `groups` for exact labels, totals and deltas. Increases in failures come
   first, then duration signals, positive time changes and read changes.
2. Inspect `attempts.base` and `attempts.head` by ordinal. Check status,
   duration, plan cache and span ID. Use the original trace for retry reasons.
   `largest_phase_increase` selects the largest measured increase among
   parse, plan and execution when the duration threshold is met.
3. Look up each `checks` key in `diagnosis.guidance`. Verify one hypothesis
   at a time. A changed plan may merit inspection even with no time increase.
   A suggested check is not a proven cause or a CI failure.
4. Report `diagnosis.unmatched` and each item's `unmeasured` fields. Inspect
   the other groups before treating an empty list as a clean run.

## Compare case outcomes

Pass `--outcomes outcomes.json` to the same comparison. Supply one row per
observed arm and case, aggregating **all** model calls for that case once.
The trace ID must match that arm's DB evidence. For example:

```json
{
  "quality_metric": "answer_score",
  "base": [
    {"case": "case-a", "trace_id": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", "input_tokens": 820, "output_tokens": 110, "cost_usd_micros": 1250, "quality_bps": 9500}
  ],
  "head": [
    {"case": "case-a", "trace_id": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb", "input_tokens": 930, "output_tokens": 160, "cost_usd_micros": 1700, "quality_bps": 9000}
  ]
}
```

Use the same evaluator and scale on both sides. Scores are higher-is-better
integers from 0 to 10,000 (100%); `quality_metric` is required for scores.
Token totals and cost in millionths of a US dollar are nonnegative integers
up to 10¹². Use recorded costs or omit them. No price lookup is performed.
Omit unavailable fields or use null. Include at least one measurement per
supplied row. Duplicate rows, unknown fields, and mismatched IDs are rejected.

`outcomes.cases` includes cases with missing measurements. `worse` lists
increases in tokens or cost and decreases in quality. Judge those tradeoffs
against the task. For each metric `summary.measured_pairs` counts only cases
measured on both sides. Totals for usage and mean scores use those same cases.
Zero measured pairs yield null, not zero. DB policy verdicts exclude outcomes.

## Run a local model

From a Git checkout, use a separate Python environment with MLX LM on a
supported Mac and an existing local model. The example was exercised with
Qwen3-4B and MLX LM 0.31.3. The extension itself uses only the standard library.

```sh
python3 -B examples/repo_agent.py --model-dir /path/to/local/model --out model-demo
relate run trace-lineage --database :memory: --input-format otlp-json \
  --base model-demo/base.json --head model-demo/head.json --diagnose \
  --outcomes model-demo/outcomes.json --profile-pair model-demo/profile-pair.json
```

The model chooses a folder counting tool and answers from a SQLite lookup
over files tracked at `HEAD`. The candidate omits an index. Exact match requires
both the requested tool and the correct count from Git. Different choices
produce unmatched slots. If `comparable_plans` is zero, omit `--profile-pair`.
The model supplies no SQL. Only counts and fixed tool names enter prompts.
No billing amount is inferred. This exercises a local model, not production traffic.

## Capture a run

Use the same stable case, tool call, and query shape labels in each run.
Record one DB attempt span per actual attempt inside the tool call's trace.
For HTTP, capture Relate's `timings.parse_ms`, `plan_ms`, `execute_ms`,
and `planCache` when present. Convert milliseconds to integer nanoseconds
for the fields below. Use the span's own start and end for caller-observed
duration, and set an explicit OTLP status when known. For streaming
responses, check the body for query errors too.

Save the exported spans as [OTLP JSON](https://opentelemetry.io/docs/specs/otlp/#json-protobuf-encoding),
either one `ExportTraceServiceRequest` object or one such object per line.
The adapter looks in `resourceSpans[].scopeSpans[].spans[]`. It selects only
spans with the attribute `trace_lineage.role = "db.attempt"` and uses an
allowlist. Other spans, raw query text, parameters, status messages, and
result rows are not copied. If none are marked, add the labels at capture
time; the adapter cannot infer stable case and query labels from raw text. If the
labels already exist under other span attributes, use the explicit map above.

| OTLP span attribute | Type | Meaning |
| --- | --- | --- |
| `trace_lineage.role` | string | Required marker: `db.attempt` |
| `trace_lineage.case` | string | Stable case label across runs |
| `trace_lineage.tool_call` | string | Stable call label within the case |
| `trace_lineage.call_slot` | string | Stable workload step for a repeated call name; optional |
| `trace_lineage.query_shape` | string | Stable normalized query label |
| `trace_lineage.attempt` | integer | Ordinal within a case and tool call, starting at 1 |
| `trace_lineage.db_reads` | integer | Optional measured work count; omit if unavailable |
| `trace_lineage.parse_ns`, `trace_lineage.plan_ns`, `trace_lineage.execute_ns` | integer | Optional engine phase durations |
| `trace_lineage.plan_cache` | string | Optional: `miss`, `hit-raw-fastpath`, `hit-template`, `replan`, or `bypassed` |

Native OTLP span IDs, parent ID, start and end times, and status are read
directly. Status `OK`/1 and `ERROR`/2 are counted; unset status is unknown.
Use local files; this command does not collect spans or connect to Tempo.

### Normalized JSONL

One object per line. Required keys: `case`, `tool_call`, `query_shape`,
`trace_id`, `span_id`, `attempt`. Optional: `call_slot`, `parent_span_id`, `duration_ns`,
`parse_ns`, `plan_ns`, `execute_ns`, `db_reads`, `status` (`ok`/`error`),
`plan_cache`, and `arm` (`base` or `head`, if supplied). Use null or omit an
unmeasured value. Labels use up to 64 ASCII letters, digits, dots,
underscores, or hyphens; query shapes use lowercase. IDs use nonzero
lowercase hex (32 trace digits, 16 span digits). Use one distinct trace
per case and arm, unique span IDs within a trace, and unique attempt
ordinals per logical call and trace across its query shapes.

### Distinguish calls that share a name

In development builds with call slots, give each logical call a stable
`call_slot` (OTLP: `trace_lineage.call_slot`). For example, two calls to
`lookup` in one case could use slots `lookup-account` and `lookup-owner`.
Both can start at attempt 1; keep the slot on retries of the same call.
Choose slots from the workload definition. Do not use generated span IDs,
timestamps, or observed execution order as slots.

For each case and tool name within a run, every attempt must either have a
slot or omit it. A slot only matches an identical slot in the other run.
If one run has slots and the other omits them, those calls are unmatched.
The version 1 report accepts only input without slots. Doctor uses the same
matching keys as version 2, whose groups include `call_slot` when supplied.

## Interpret a comparison

Read `groups` by case, tool call, query shape, and call slot if present. In report version 2,
`signals` names independent increases in attempts, failures, duration,
database reads, and plan-cache misses. Deltas are head minus base.
Optional totals are null when any attempt lacks that measurement. A
matched pair can flag more attempts even when DB reads are unknown.
The legacy `regression` field still means both attempts and DB reads rose.
Use `missing_cases` and `shape_changed` for unmatched groups.

Duration is the sum of attempt spans, subject to `--min-latency-ms` for its
signal. Concurrent spans can overlap. Treat elapsed run time, summed
attempt time, and measured engine phase time as different measurements.
Parent span IDs identify the parent of a span; their presence alone
does not establish why the agent retried.

## Rank increases

To decide where to investigate first, choose one metric: `db_reads`,
`attempts`, `failed_attempts`, `plan_cache_misses`, or `duration_ns`.
Use the development build from this checkout. With the sample inputs:

```sh
relate run trace-lineage --database :memory: --rank-by db_reads \
  --base tests/fixtures/synthetic-base.jsonl --head tests/fixtures/synthetic-head.jsonl \
  > ranked.json
jq '.groups as $groups | .ranking.items[] |
    . as $item | $groups[$item.group_index] |
    {case_id, tool_call, call_slot, query_shape, change: $item.delta}' ranked.json
```

The example ranks `case-a` (+10) before `case-b` (+9). Every item includes
the base and head totals and their difference. Use its zero-based
`group_index` in this report's `groups` array to find trace IDs and spans.
Ties follow case, call, slot, and shape order. The unit is `count` or `ns`.
Duration sums attempt spans; `--min-latency-ms` controls the warning
signal only. A small increase can still appear in the ranking.

Check `ranking.excluded` before interpreting an empty list. It lists group
indexes for `unmatched` calls, `unmeasured` pairs (including incomplete
attempt data), and `non_increasing` pairs. Only measured positive deltas
are ranked. Use the flag with a version 2 JSON comparison, optionally
including a PROFILE pair.

## Inspect an attempt timeline

Use the original OTLP export. Normalized JSONL keeps durations but omits
timestamps. Add `--otlp-map map.json` if your export uses custom attributes.
For one run, supply only `--base`. To inspect two runs with the development
build, use:

```sh
relate run trace-lineage --database :memory: --timeline --input-format otlp-json \
  --base tests/fixtures/v02/otel-base.json --head tests/fixtures/v02/otel-head.json
```

The head case starts with a 4 ms failure and a cache miss. The next
attempt starts at 30 ms and lasts 18 ms. The two attempts cover 22 ms
of a 48 ms window. The 26 ms gap has no observed DB attempt. Its cause
is unknown.

Each entry in `cases` is one arm and case. Match attempts to a ranked
group by case, tool, slot, query shape, and span IDs. The earliest fully
timed attempt in each case starts at `offset_ns: 0`. Offsets are independent
between cases and runs. The extension assumes comparable clocks within a trace.

Read `timed_attempts` and `total_attempts` before interpreting `observed`:

- `summed_ns` adds attempt durations, counting concurrent attempts separately.
- `covered_ns` counts time with at least one active attempt. `overlap_ns`
  counts time with at least two active attempts, even if three or more overlap.
- `window_ns` spans the first start to the last end. `gap_ns` is the window
  minus coverage. These numbers describe the selected spans, not the entire run.
- `peak_concurrency` is the largest number of simultaneous attempts.
  An end and start at the same instant do not overlap.

If either timestamp is missing, the attempt appears last with null timing.
For `partial` coverage, summaries describe only the fully timed subset.
With no complete intervals, `coverage` is `unavailable` and `observed` is null.
Use this mode separately from ranking, doctor, normalization, PROFILE, or graph export.

## Combine split exports

Create a manifest per run, for example `{"files":["part-1.jsonl","part-2.jsonl"]}`.
With `--shards`, pass manifests in place of input paths. Select
`--input-format otlp-json` for OTLP parts. Each manifest accepts 1–64
relative files below its directory, totaling at most 4 MiB per run.
The 5,000 selected attempts limit applies across runs before deduplication.

The same trace and span IDs count once when their comparison metadata
and OTLP timestamps agree. A conflict stops comparison. Distinct attempts
still require distinct span IDs and ordinals. Use one run per manifest.

## Compare repeated runs

Use a separate baseline and candidate for every repetition. Supply a JSON
manifest of 2–32 pairs in observation order. Paths are relative to the
manifest directory. Use normalized JSONL (at most 8 MiB and 5,000 attempts
combined, up to 50,000 group/run combinations). Reusing a trace across pairs or repeating a run ID is rejected.

```json
{"runs":[{"id":"r1","base":"b1.jsonl","head":"h1.jsonl"},
         {"id":"r2","base":"b2.jsonl","head":"h2.jsonl"}]}
```

In each group, read `samples` in manifest order. A paired sample may
lack a particular measurement. A group present in neither file for a
repetition is `absent`; one-sided groups are `base_only` or `head_only`.
For each metric, `increase_fraction` uses only measured pairs. Report
both increased/measured and measured/total. No measurements means a null
fraction. These are observed counts, not statistical significance.

## Check regression limits

Use a file such as `{"max_delta":{"duration_ns":10000000,"failed_attempts":0}}`.
Choose one or more ranking metrics with nonnegative integer limits. A measured
increase strictly above its limit fails the check, even if other measurements
are unavailable. Without a violation, empty input, unmatched groups, or
missing required measurements make the result inconclusive. Only a fully
measured comparison within limits passes. Each repetition is evaluated
individually. Inspect `policy.evaluations` by run ID and zero-based group index.

The extension emits JSON for all verdicts. From the development checkout,
use the matching script for a CI exit status:

```sh
relate run trace-lineage --database :memory: --runs pairs.json --policy limits.json > report.json &&
  python3 scripts/check_policy.py limits.json < report.json
```

The script checks the supplied policy against the comparison and exits
0 for pass, 1 for failure, 2 for inconclusive, or 3 for invalid input.
It also accepts version 2 comparisons from `--base` and `--head`.

## Attach several replay plans

To investigate several ranked calls in a single comparison, wrap 2–32
[PROFILE pairs](#attach-a-profile-pair) in one file:

```json
{"pairs":[
  {"case":"case-a","tool_call":"lookup","query_shape":"entity.lookup","base":"a0.json","head":"a1.json"},
  {"case":"case-b","tool_call":"lookup","query_shape":"entity.lookup","base":"b0.json","head":"b1.json"}
]}
```

Include the exact `call_slot` for slotted calls. Every pair must match a
different paired group. Invalid entries stop the command; `pairs[0]` means
the first entry. The report includes `profiles` in input order. The single
object form still returns `profile`. The graph marks only attached groups.
Labels identify the intended group; verify replay provenance separately.
Use this with two traces, not a repeated-run manifest.

## Locate a regression

Put independent matched pairs in observation order, earliest first.
Use equivalent baselines and a consistent workload. The manifest order,
not the spelling of run IDs or file modification time, defines the history.

```sh
relate run trace-lineage --database :memory: --history --runs pairs.json --policy limits.json
```

Look up each `history` entry in `groups` by its zero-based `group_index`.
For each metric the report gives the last confirmed pass before the first
observed violation, any intervening inconclusive run IDs, the first failure,
and the next measured pass. Missing boundaries are null. No observed failure
means an empty gap list. A later relapse does not erase the first recovery.

For example, pass → unknown → fail → pass identifies a failure at the
third observation. The second observation cannot establish when it began.
If the latest sample is missing, `current_state` remains `inconclusive`;
`last_measured_run_id` and `last_measured_state` describe older evidence.
The overall policy verdict still covers the entire set of observations.

## Visualize a comparison

On v0.2.1 or later, add `--graph` to a version 2 comparison and redirect
stdout to `lineage.cypher`.
Use `--graph-case CASE` for one exact case label. The export accepts up
to 100 selected groups; use the JSON report for larger selections.

Paste the generated query into a disposable [Relate Playground](https://relatedb.ai/playground/)
session, run it, and open **Graph**. Confirm each comparison has one
node per observed arm; an absent arm has no node. The comparison node
holds the signals and deltas. Inspect the connected arms for totals.
Missing properties mean unknown, and nanoseconds are decimal strings
to preserve precision. `profile_tree_changed`, when present, describes
the separate PROFILE replay.

The script includes case, tool call, and shape labels and aggregate
metrics. It omits trace and span IDs, raw queries, parameters, and result
rows. Use synthetic labels for demos and a local Playground checkout for
private comparisons. The export itself does not write to a Relate store;
the script creates nodes when run.

## Compare PostgreSQL or SQLite plans

Add `engine` to each [PROFILE pair](#attach-a-profile-pair) in the development
build. Both files in a pair must use the same engine and capture method:

```json
{"case":"case-a","tool_call":"lookup","query_shape":"item.lookup",
 "engine":"postgresql","base":"before.json","head":"after.json"}
```

- **`relate`** (default): use a saved CLI or HTTP PROFILE.
- **`postgresql`**: save one [EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)](https://www.postgresql.org/docs/17/sql-explain.html)
  result. ANALYZE executes the statement; use an authorized read query on a
  replay database. The adapter reports actual average rows and time per loop,
  loops and available block counters. It rejects estimates without actuals.
  Block reads do not populate trace `db_reads`.
- **`sqlite`**: JSON-encode the raw four-column rows returned by
  [EXPLAIN QUERY PLAN](https://sqlite.org/eqp.html), for example
  `json.dumps(db.execute("EXPLAIN QUERY PLAN " + sql, params).fetchall())`.
  Use matching SQLite versions. This is structural evidence only. The adapter
  recognizes common scans, searches and a subset of auxiliary operations.
  It rejects unsupported detail formats.

Compare sanitized operator types by position. Matching structure says nothing
about table names, index identities, predicates or answer equality. Never
add parent and child metrics together. Plan files can contain sensitive SQL:
keep them local. Reports omit raw predicates, relation names and index names.

## Rank large files

Use the standalone script from the development checkout or tools archive when
normalized JSONL exceeds the extension's limits:

```sh
python3 -B scripts/large_compare.py --base before.jsonl --head after.jsonl \
  --rank-by duration_ns --limit 50 --diagnose > top.json
```

The script streams unsorted records to a private temporary SQLite store.
It retains only validated attempt fields, then compares each case and removes
the store on completion. Allow local disk space for the records and indexes.
Limits: 512 MiB combined input, 64 KiB per line, 5,000 attempts **per case**
across both arms, 1–1,000 returned groups and 2 MiB of output.

Only measured increases in the chosen [ranking metric](#rank-increases) can
appear. Check `large.omitted` for unmatched, unmeasured, non-increasing and
over-limit groups. `diagnosis` covers only returned groups and omits span
details. Use the original case for trace evidence. Never use the partial
selection to pass a CI policy. Raw OTLP needs a separate normalization step.

## Open a report offline

Open `viewer/index.html` locally. Choose **Open report** and load a regular
version 2 comparison or a large-file selection (up to 7 MiB). A browser can
open the HTML file directly. It does not send data to a server. Select a case,
sort by time or reads, and change the chart metric. The bar lengths show sums,
not elapsed timeline positions. Use **Plan replay**, **Case outcome** or
**Spans** when available. Use **Show example** to return to the synthetic data.
Raw OTLP, run histories, and doctor output are not comparison reports.

## Attach a PROFILE pair

When a compare report identifies a slow or expensive shape, replay a
known read query with the same inputs and equivalent graph data. For an
index test, change only the intended index configuration between runs.
Use a read-only store or a disposable copy. `PROFILE` executes the query.

```sh
relate query --database ./baseline.rl --read-only --mode envelope \
  'PROFILE MATCH (n:Item) WHERE n.id = 42 RETURN n.id AS id' > base.profile.json
relate query --database ./candidate.rl --read-only --mode envelope \
  'PROFILE MATCH (n:Item) WHERE n.id = 42 RETURN n.id AS id' > head.profile.json
```

Write `pair.json` with the group's exact labels and include `call_slot` if
the group uses one. Use relative capture paths under the pair file's directory. Use only files
you want the tool to read.

```json
{"case":"case-a","tool_call":"lookup","query_shape":"item.lookup",
 "base":"base.profile.json","head":"head.profile.json"}
```

Rerun compare with `--profile-pair pair.json`. It accepts a Relate CLI
envelope or HTTP `profiledQueryPlan`. In the report, `profile.tree_diff`
identifies the selected group's operator changes. Inspect operator types and
available counters by tree position; absent counters remain unknown.
A matching tree does not prove result equality. The comparison does not
sum nested operator counters or mix replay metrics into trace metrics.
