---
name: relate-trace-lineage
description: Compare or visualize agent database traces from local files. Use for Relate retries, latency regressions, plan-cache misses, and PROFILE changes.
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
   If the files are missing, use the capture recipe in
   [Tools and how-to](references/tools.md#capture-a-run).
2. Check `relate run trace-lineage --help` for the requested flags.
   If a development command is missing, use the matching checkout's local
   package in an isolated config or explain which version is needed.
   Check `relate --version`, `python3 --version`, and
   `relate extension list`. With permission to install the tool and network
   access, install this release for supported v0.2.1 features if absent:

   ```sh
   relate extension install trace-lineage --github JayYun98/relate-trace-lineage@v0.2.1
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

**Split files:** [Combine exports](references/tools.md#combine-split-exports) only when they belong to the same run.

**Repeatability:** [Compare independent pairs](references/tools.md#compare-repeated-runs) and report measurement coverage with the increase frequency.

**CI:** [Check regression limits](references/tools.md#check-regression-limits) and distinguish missing evidence from a passing check.

**Several slow calls:** [Attach multiple PROFILE pairs](references/tools.md#attach-several-replay-plans) by exact labels and slot, then inspect each replay independently.

**History:** [Locate the first observed failure and recovery](references/tools.md#locate-a-regression) in manifest order. Report gaps and distinguish the latest observation from the last measurement.

**Visualization:** Follow [Visualize a comparison](references/tools.md#visualize-a-comparison)
when the user asks to see the graph. Check `relate run trace-lineage --help`
for `--graph` when using an older installation.

Prefer local exports and stable labels. Use only authorized read queries
on a disposable or read-only replay store when generating PROFILE files.
