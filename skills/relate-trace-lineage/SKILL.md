---
name: relate-trace-lineage
description: Compare agent database traces before and after a change. Use when asked to investigate Relate query retries, latency regressions, plan-cache misses, or relate PROFILE changes using local trace exports.
license: Apache-2.0
---

# Relate Trace Lineage

1. Pair the baseline and candidate files from the same workload. Identify
   their format: sanitized attempt JSONL or OTLP JSON with marked database
   attempt spans. If the files are missing, use the capture recipe in
   [Tools and how-to](references/tools.md#capture-a-run).
2. Check `relate --version`, `python3 --version`, and
   `relate extension list`. With permission to install the tool and network
   access, install the pinned release if absent:

   ```sh
   relate extension install trace-lineage --github JayYun98/relate-trace-lineage@v0.2.0
   ```

   If an older pin is installed, surface the pin change for review. Use an
   isolated `XDG_CONFIG_HOME` if you need a temporary installation alongside it.
3. Run the matching command in [Tools and how-to](references/tools.md#tool-list)
   with `--database :memory:`. Confirm a version 2 JSON report for a normal
   comparison. For saved PROFILE evidence, use the paired-plan recipe.
4. Report the case, tool call, and query shape for each change. Show retry,
   failure, latency, cache, and measured DB work changes separately. Call
   missing data unknown. Report PROFILE evidence as replay evidence and
   name any comparability gaps.

Prefer local exports and stable labels. Use only authorized read queries
on a disposable or read-only replay store when generating PROFILE files.
