# Relate Trace Lineage

Compare two agent runs and find which database calls retried, slowed
down, failed more often, or did more database work. Trace Lineage is a
third-party Relate command extension. It reads local files, prints a JSON
report by default, and does not query or modify the database.

## Install

You need the Relate CLI (tested with v1.6.0) and Python 3 on `PATH`.

```sh
relate extension install trace-lineage --github JayYun98/relate-trace-lineage@v0.2.1
relate extension list
```

If Relate already has a GitHub pin for an older release, review the new tag and
[approve the new pin](https://relatedb.ai/docs/reference/cli/extension/).
Use `--re-approve` on the install command to accept the new release or
`--approve <full-commit-sha>` to require the commit you reviewed.

### Try the development commands

From this checkout, use a temporary configuration to install the local
package and its matching commands. The published v0.2.1 package does not
include the development features.

```sh
export XDG_CONFIG_HOME="$(mktemp -d)"
relate extension install trace-lineage --from "$PWD/package"
relate run trace-lineage --help
```

## Try it

```sh
git clone --branch v0.2.1 https://github.com/JayYun98/relate-trace-lineage.git
cd relate-trace-lineage

relate run trace-lineage --database :memory: --input-format otlp-json \
  --base tests/fixtures/v02/otel-base.json \
  --head tests/fixtures/v02/otel-head.json \
  --profile-pair tests/fixtures/v02/profile-pair.json
```

In development builds, set a stable `call_slot` for repeated tool calls with
the same name so the report shows which call changed. See
[how to label repeated calls](skills/relate-trace-lineage/references/tools.md#distinguish-calls-that-share-a-name).

The example finds one more attempt, failure, and plan cache miss. The
sum of attempt durations grows from 8 to 22 ms. DB reads are unknown.
The attached PROFILE files show a label scan replaced by an index seek.
They came from a separate replay of the same synthetic lookup before and
after creating an index; they do not add DB read counts to the traces.

## Tools and agent setup

| Capability | Entry point |
| --- | --- |
| Diagnose local inputs (development build) | Add `--doctor` with `--base` and optional `--head` |
| Compare sanitized JSONL or OTLP JSON | `relate run trace-lineage --base ... --head ...` |
| [Inspect overlapping DB attempts](skills/relate-trace-lineage/references/tools.md#inspect-an-attempt-timeline) (development build) | `--timeline --input-format otlp-json --base run.json` |
| [Find the largest increases](skills/relate-trace-lineage/references/tools.md#rank-increases) (development build) | Add `--rank-by db_reads` or `--rank-by duration_ns` |
| Connect existing OTLP metadata (development build) | Add `--otlp-map map.json` to an OTLP command |
| Convert marked OTLP spans into sanitized attempt records | `relate run trace-lineage --normalize --input-format otlp-json --base ...` |
| Attach two saved PROFILE plans to a paired query | Add `--profile-pair pair.json` to a comparison |
| Keep the v0.1 JSON report schema | Add `--report-version 1` when comparing JSONL |
| [Combine files from one run](skills/relate-trace-lineage/references/tools.md#combine-split-exports) (development build) | `--shards --base before.json --head after.json` |
| [Check repeatability](skills/relate-trace-lineage/references/tools.md#compare-repeated-runs) (development build) | `--runs pairs.json` |
| [Apply CI limits](skills/relate-trace-lineage/references/tools.md#check-regression-limits) (development build) | `--policy limits.json` |
| [Compare multiple PROFILE replays](skills/relate-trace-lineage/references/tools.md#attach-several-replay-plans) (development build) | `--profile-pair plans.json` |
| [Find failure and recovery boundaries](skills/relate-trace-lineage/references/tools.md#locate-a-regression) (development build) | `--history --runs pairs.json --policy limits.json` |
| Explore a comparison in Relate Playground | Add `--graph` and save the Cypher output |

The [tool reference and how-to](skills/relate-trace-lineage/references/tools.md)
describe capture, input tags, replay, and report interpretation.

To make the workflow discoverable by Codex, install the
[agent skill](skills/relate-trace-lineage/SKILL.md) from your agent project's
root:

```sh
gh skill install JayYun98/relate-trace-lineage relate-trace-lineage \
  --pin v0.2.1 --agent codex --scope project
```

Choose a different `--agent` for other supported agents. If your GitHub
CLI has no `gh skill` command, copy the whole `skills/relate-trace-lineage`
folder from the tagged checkout into the agent's skills directory
(`.agents/skills/` for a Codex project).

Ask the agent to compare two run exports using Trace Lineage. The skill
guides it to the correct command and to install the Relate package on
demand when allowed. The skill and Relate executable are installed
separately. The agent invokes the tools through its shell.

## Visualize a comparison in Relate Playground

Try the [ready-to-paste Cypher example](examples/playground/lineage.cypher)
in [Relate Playground](https://relatedb.ai/playground/), or see the
[screenshot](examples/playground/lineage.png). To generate the same Cypher,
run this in the tagged checkout after installation:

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

## Develop the package

```sh
python3 -B -m unittest discover -s tests -v
python3 -B tests/smoke_relate.py --relate relate
gh skill publish --dry-run
./build-assets.sh
```

The build writes four Relate archives for macOS and Linux (amd64 and
arm64) plus a separate agent skill archive. The Relate payload contains
only the manifest and the executable; it uses the platform's Python 3.
The executable embeds the [Apache 2.0 license](LICENSE). Its initial
comparison logic adapts the Trace Lineage prototype at `7cbb31ca`;
the stdio client adapts Relate's generated Python template at `e218cca7`.
