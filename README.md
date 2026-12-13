# Relate Trace Lineage

`trace-lineage` compares sanitized query attempt metadata from a base run
and a head run. It reports changes in attempt counts and database reads
for the same case, tool call, and query shape.

Use it after a replay or agent benchmark to find which calls retried or
did more database work. It consumes existing trace metadata. It does not
instrument the Relate server or export spans.

## Install v0.1.0

You need the Relate CLI (tested with v1.6.0) and Python 3 on `PATH`.

```sh
relate extension install trace-lineage --github JayYun98/relate-trace-lineage@v0.1.0
relate run trace-lineage --database :memory: --base base.jsonl --head head.jsonl
```

See the input fields below or use the synthetic files under
[`tests/fixtures`](tests/fixtures/) to try the comparison.

## Install and run from a checkout

You need a Relate CLI with MCP command extensions and Python 3 on `PATH`.
From this directory, run:

```sh
relate extension check ./package
relate extension install trace-lineage --from ./package
relate run trace-lineage --database :memory: \
  --base tests/fixtures/synthetic-base.jsonl \
  --head tests/fixtures/synthetic-head.jsonl
```

Relate prints one JSON object to stdout. The sample reports one
regression for `case-a / lookup / entity.lookup`: one extra attempt and
ten extra reads. Use shell redirection to save the report.

Both flags take paths to regular files. Relative paths resolve from the
working directory where you invoke Relate. Use an explicit `:memory:`
database to avoid the interactive shell on a terminal. The host opens an
in-memory store, but the extension does not query or change it.

`extension check` uses empty defaults and checks the MCP handshake.
It does not read trace files or verify a comparison. Missing or invalid
input in a mounted run produces a diagnostic on stderr and no report.
Relate reports child failures with exit status 1.

## Input fields

Each line is a UTF-8 JSON object. Empty files are valid. Blank lines and
duplicate JSON keys are invalid. Each file can contain up to 4 MiB, with
a total limit of 5,000 rows across both files.

| Field | Accepted values |
| --- | --- |
| `case`, `tool_call` | Stable labels using 1 to 64 ASCII letters, digits, periods, underscores, or hyphens. |
| `query_shape` | A stable label using the same characters, with lowercase letters only. |
| `trace_id`, `span_id` | Nonzero lowercase hex, with 32 digits for traces and 16 for spans. |
| `attempt` | An integer from 1 to 10¹². |
| `db_reads` | An integer from 0 to 10¹². Omit it or use `null` if unknown. |
| `arm` | Optional. If present, it must match the flag, `base` or `head`. |

Each arm and case has one distinct trace. Span IDs must be unique within
a trace. Attempt ordinals must be unique per trace and tool call, even
when the query shape changes. Duplicate rows fail validation.

Supply only sanitized metadata. The extension ignores fields outside the
table, but includes validated case, tool, shape, and trace identifiers in
the report. The command accepts paired JSONL files. The old standalone
script's positional JSON array mode remains separate.

## Read the report

`missing_cases.base` lists cases found only in head, and
`missing_cases.head` lists cases found only in base. Both lists are sorted.

`groups` is sorted by case, tool call, and query shape. Each group lists
its status, `paired`, `base_only`, or `head_only`. Each side contains the
trace ID, attempt count, and read total, or is `null` if absent.
`shape_changed` is true on a group with one side if the other arm contains
the same case and tool call with another shape.

Deltas are head minus base. Both sides must be present to compute an
attempt delta. If a group has any unknown reads, its read total is
`null`. A read delta requires two known totals. `regression` is true
when both deltas are positive.

## Test and build the assets

```sh
python3 -B -m unittest discover -s tests -v
./build-assets.sh
```

The script writes four local ustar archives under `dist/`. Names follow
`trace-lineage-<version>-<os>-<arch>.tar.gz` for macOS and Linux on
amd64 and arm64. The payload is identical for all four platforms. The
executable uses the platform's Python 3 interpreter.

Each archive contains exactly `extension.json` and the executable with
its execute bit. For third-party distribution, attach all four to one
GitHub Release tagged `v0.1.0`. Consumers can then pin that release:

```sh
relate extension install trace-lineage --github OWNER/REPO@v0.1.0
```

That command requires the tag and matching platform asset to have been
published. See the [Relate extension install guide](https://github.com/relatedb/relate/blob/e218cca7e565dfac000f35b95fe07f6bbc04ab2f/docs/api/extensions/install.md).

The executable embeds the [Apache 2.0 license](LICENSE) so the license
stays with the two-file archive. The validation and report logic adapt
the `examples/trace-lineage` prototype at `7cbb31ca`. The stdio client
adapts Relate's generated Python template at `e218cca7`.
