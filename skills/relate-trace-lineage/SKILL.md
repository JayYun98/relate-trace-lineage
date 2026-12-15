---
name: relate-trace-lineage
description: Compare or visualize agent database traces from local files. Use for DB retries, latency, reads, PostgreSQL, SQLite and Relate plan changes, or agent cost and quality regressions.
license: Apache-2.0
---

# Relate Trace Lineage

1. For overlap, gaps, or retry timing, check the installed command's help for
   `--timeline` and [inspect the original OTLP spans](references/tools.md#inspect-an-attempt-timeline).
   One export is enough. Report timing coverage and avoid inferring the cause of gaps.
   For comparisons, pair files from the same workload. Identify
   their format: sanitized attempt JSONL or OTLP JSON with database attempt
   spans. For existing OTLP attributes, see
   [explicit mappings](references/tools.md#map-existing-otlp-exports).
   If no traces exist, [wrap Python calls without a collector](references/tools.md#capture-without-a-collector)
   or use the [OTLP recipe](references/tools.md#capture-a-run).
   Companion scripts and the offline viewer require the matching checkout or [tools archive](https://github.com/JayYun98/relate-trace-lineage/releases/download/v0.3.0/trace-lineage-tools-0.3.0.tar.gz).
2. Check `relate run trace-lineage --help` for the requested flags.
   If a v0.3.0 command is missing, use the matching checkout's local
   package in an isolated config or explain which version is needed.
   Check `relate --version`, `python3 --version`, and
   `relate extension list`. With permission to install the tool and network
   access, install v0.3.0 if the extension is absent:

   ```sh
   relate extension install trace-lineage --github JayYun98/relate-trace-lineage@v0.3.0
   ```

   If an older pin is installed, surface the pin change for review. Use an
   isolated `XDG_CONFIG_HOME` if you need a temporary installation alongside it.
3. If the installed extension supports `--doctor`, use it before a comparison.
   Check its JSON status and follow [the input diagnostics](references/tools.md#diagnose-local-inputs).
   If it is unavailable, use `--normalize` to check marked OTLP.
   Run the matching command in [Tools and how-to](references/tools.md#tool-list)
   with `--database :memory:`. Confirm a version 2 JSON report for a normal
   comparison. For saved PROFILE evidence, use the paired-plan recipe.
4. To find the largest increases, check `relate run trace-lineage --help`
   for `--rank-by`. [Rank the requested metric](references/tools.md#rank-increases)
   and follow each index to its group's spans. State how many groups were
   unmatched or lacked measurements before drawing conclusions.
5. Report the case, tool call, query shape, and call slot if present. If an
   export contains repeated calls with one name, use [stable call slots](references/tools.md#distinguish-calls-that-share-a-name).
   Show retry, failure, latency, cache, and measured DB work changes separately. Call
   missing data unknown. Report PROFILE evidence as replay evidence and
   name any comparability gaps.

**Investigation:** Add [`--diagnose`](references/tools.md#investigate-a-call).
Cite the attempt status and measurements before suggesting a change. Distinguish
a [PostgreSQL or SQLite plan](references/tools.md#compare-postgresql-or-sqlite-plans)
from live trace evidence. Verify answers separately.

**Model tradeoffs:** If recorded, [join case outcomes](references/tools.md#compare-case-outcomes)
by case and trace ID. Report paired coverage, cost units and the evaluator.
Do not infer token prices or count one case per tool call.

**Large files:** Use [the large JSONL ranker](references/tools.md#rank-large-files)
for normalized exports over the regular limits. Report the omitted groups.
A top selection cannot establish that the full run passed.

**Split files:** [Combine exports](references/tools.md#combine-split-exports) only when they belong to the same run.

**Repeatability:** [Compare independent pairs](references/tools.md#compare-repeated-runs) and report measurement coverage with the increase frequency.

**CI:** [Check regression limits](references/tools.md#check-regression-limits) and distinguish missing evidence from a passing check.

**Several slow calls:** [Attach multiple PROFILE pairs](references/tools.md#attach-several-replay-plans) by exact labels and slot, then inspect each replay independently.

**History:** [Locate the first observed failure and recovery](references/tools.md#locate-a-regression) in manifest order. Report gaps and distinguish the latest observation from the last measurement.

**Visualization:** [Open the local viewer](references/tools.md#open-a-report-offline)
to explore a comparison without uploading it. Follow [Visualize a comparison](references/tools.md#visualize-a-comparison)
when the user asks to see the graph. Check `relate run trace-lineage --help`
for `--graph` when using an older installation.

Prefer local exports and stable labels. Use only authorized read queries
on a disposable or read-only replay store when generating PROFILE files.
