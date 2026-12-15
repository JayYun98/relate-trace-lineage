#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Neo4j, Inc.
# Modified from Relate's examples/trace-lineage/trace_lineage.py (7cbb31ca).
# The stdio client adapts Relate's generated Python glue (e218cca7).
"""Compare sanitized query attempts as a Relate command extension."""

from contextlib import contextmanager
import io
import json
import os
import re
import stat
import sys

PROTOCOL_VERSION = "2025-06-18"
NAME = "trace-lineage"
VERSION = "0.3.0-dev.2"
ARMS = ("base", "head")
MAX_INPUT_BYTES = 4 * 1024**2
MAX_ROWS = 5000
MAX_COUNTER = 10**12
UINT64_MAX = 2**64 - 1
INT64_MAX = 2**63 - 1
MAX_REPORT_BYTES = 7 * 1024**2
MAX_PLAN_DEPTH = 64
MAX_PLAN_OPERATORS = 4096
MAX_GRAPH_GROUPS = 100
TIMINGS = ("duration_ns", "parse_ns", "plan_ns", "execute_ns")
PLAN_CACHE = ("miss", "hit-raw-fastpath", "hit-template", "replan", "bypassed")
EXTRA_TOTALS = (*TIMINGS, "failed_attempts", "plan_cache_misses")
SIGNALS = (
    ("attempts", "attempts_up"),
    ("failed_attempts", "failures_up"),
    ("duration_ns", "duration_up"),
    ("db_reads", "db_reads_up"),
    ("plan_cache_misses", "plan_cache_misses_up"),
)
RANK_METRICS = tuple(metric for metric, _ in SIGNALS)
OTLP_PREFIX = "trace_lineage."
OTLP_STRINGS = ("case", "tool_call", "query_shape", "plan_cache", "call_slot")
OTLP_INTS = ("attempt", "db_reads", "parse_ns", "plan_ns", "execute_ns")
OTLP_REQUIRED = ("case", "tool_call", "query_shape", "attempt")
OTLP_KINDS = {**dict.fromkeys(OTLP_STRINGS, "stringValue"),
              **dict.fromkeys(OTLP_INTS, "intValue")}
DEFAULT_OTLP_MAP = (
    OTLP_PREFIX + "role", "db.attempt", {OTLP_PREFIX + field: field for field in OTLP_KINDS},
)
OTLP_META_TOKEN = re.compile(r"[A-Za-z0-9_.-]{1,128}")
OTLP_CONTENT_FIELDS = frozenset((
    "db.query.text", "db.statement", "exception.message", "gen_ai.tool.call.arguments",
    "gen_ai.tool.call.result", "gen_ai.input.messages", "gen_ai.output.messages",
))
OPERATOR_TYPE = re.compile(r"[A-Za-z][A-Za-z0-9_]*(?:\([A-Za-z][A-Za-z0-9_]*\))?")
IDENTIFIER_ALIASES = {"parent_span_id": "span_id", "call_slot": "tool_call"}
IDENTIFIERS = {
    "case": r"[A-Za-z0-9_.-]{1,64}",
    "tool_call": r"[A-Za-z0-9_.-]{1,64}",
    "query_shape": r"[a-z0-9_.-]{1,64}",
    "trace_id": r"[a-f0-9]{32}",
    "span_id": r"[a-f0-9]{16}",
}
GROUP_FIELDS = ("case_id", "tool_call", "query_shape")
GROUP_KEY = (*GROUP_FIELDS, "call_slot")


class InvalidInput(Exception):
    pass


class NoSelectedAttempts(InvalidInput):
    def __init__(self, detail, next_step):
        super().__init__(detail)
        self.next_step = next_step


class ProtocolError(Exception):
    pass


def unique_object(items):
    result = dict(items)
    if len(result) != len(items):
        raise InvalidInput("duplicate JSON key")
    return result


def invalid_constant(_):
    raise InvalidInput("invalid JSON constant")


def open_nonblocking(path, flags):
    return os.open(path, flags | os.O_NONBLOCK)


def read_file(path, opener=open_nonblocking):
    try:
        with open(path, "rb", opener=opener) as source:
            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                raise InvalidInput("expected a regular input file")
            data = source.read(MAX_INPUT_BYTES + 1)
    except (OSError, OverflowError, ValueError):
        raise InvalidInput("could not read input file") from None
    if len(data) > MAX_INPUT_BYTES:
        raise InvalidInput(f"file size limit is {MAX_INPUT_BYTES} bytes")
    return data


def decode_json(data):
    return json.loads(data.decode("utf-8"), object_pairs_hook=unique_object,
                      parse_constant=invalid_constant)


def load_json(data):
    try:
        return decode_json(data)
    except (InvalidInput, ValueError, RecursionError):
        raise InvalidInput("expected valid UTF-8 JSON with unique object keys") from None


def read_jsonl(data):
    for line in io.BytesIO(data):
        yield load_json(line)


def otlp_envelopes(data):
    try:
        envelope = decode_json(data)
    except json.JSONDecodeError:
        for line in io.BytesIO(data):
            if line.strip():
                yield load_json(line)
    except (InvalidInput, ValueError, RecursionError):
        raise InvalidInput("expected valid UTF-8 JSON with unique object keys") from None
    else:
        yield envelope


def otlp_objects(parent, key, *, required=False):
    values = parent.get(key, None if required else [])
    if not isinstance(values, list):
        raise InvalidInput(f"invalid OTLP {key} array")
    for value in values:
        if not isinstance(value, dict):
            raise InvalidInput(f"invalid OTLP {key} item")
        yield value


def uint(value, maximum, label, *, decimal_string=False):
    if (decimal_string and isinstance(value, str)
            and re.fullmatch(r"0|[1-9][0-9]{0,19}", value)):
        value = int(value)
    if type(value) is not int or not 0 <= value <= maximum:
        raise InvalidInput(f"invalid {label}")
    return value


def identifier(key, value):
    pattern = IDENTIFIERS[IDENTIFIER_ALIASES.get(key, key)]
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise InvalidInput(f"invalid {key} identifier")
    return value


def metadata_token(value):
    return isinstance(value, str) and OTLP_META_TOKEN.fullmatch(value) is not None


def is_content_attribute(key):
    key = key.lower()
    return key in OTLP_CONTENT_FIELDS or key.startswith("db.query.parameter.")


def read_otlp_map(path):
    spec = load_json(read_file(path))
    if not isinstance(spec, dict) or set(spec) != {"select", "attributes"}:
        raise InvalidInput("OTLP map requires select and attributes objects")
    select, attributes = spec["select"], spec["attributes"]
    if (not isinstance(select, dict) or set(select) != {"attribute", "equals"}
            or not all(metadata_token(v) for v in select.values())):
        raise InvalidInput("OTLP map select requires an attribute and an exact string token")
    if not isinstance(attributes, dict) or attributes.keys() - OTLP_KINDS.keys():
        raise InvalidInput("OTLP map attributes must map supported comparison fields")
    target_by_source = {}
    for field in OTLP_REQUIRED:
        if field not in attributes:
            raise InvalidInput(f"OTLP map missing required field {field}")
    for field, source in attributes.items():
        if not metadata_token(source):
            raise InvalidInput(f"invalid OTLP map source for {field}")
        if source in target_by_source:
            raise InvalidInput("OTLP map source attributes must be unique")
        if is_content_attribute(source):
            raise InvalidInput(f"OTLP map source for {field} must contain metadata, not raw content")
        target_by_source[source] = field
    selector = select["attribute"]
    if is_content_attribute(selector):
        raise InvalidInput("OTLP map selector must use metadata, not raw content")
    return selector, select["equals"], target_by_source


def otlp_row(span, mapping):
    attributes = span.get("attributes", [])
    if not isinstance(attributes, list):
        raise InvalidInput("invalid OTLP span attributes")
    selector, expected, target_by_source = mapping
    selections = [
        attr.get("value") for attr in attributes
        if isinstance(attr, dict) and attr.get("key") == selector
    ]
    if not any(isinstance(value, dict) and value.get("stringValue") == expected
               for value in selections):
        return None
    if selections != [{"stringValue": expected}]:
        label = "role" if mapping is DEFAULT_OTLP_MAP else "selector"
        raise InvalidInput(f"invalid or duplicate OTLP {label} attribute")

    row = {}
    for attr in attributes:
        key = attr.get("key") if isinstance(attr, dict) else None
        field = target_by_source.get(key) if isinstance(key, str) else None
        if field is None:
            continue
        kind = OTLP_KINDS[field]
        value = attr.get("value")
        if field in row or not isinstance(value, dict) or set(value) != {kind}:
            raise InvalidInput(f"invalid or duplicate OTLP {field} attribute")
        value = value[kind]
        if kind == "intValue":
            value = uint(value, INT64_MAX, f"OTLP {field} attribute", decimal_string=True)
        elif not isinstance(value, str):
            raise InvalidInput(f"invalid OTLP {field} attribute")
        row[field] = value
    if mapping is not DEFAULT_OTLP_MAP:
        for field in OTLP_REQUIRED:
            if field not in row:
                raise InvalidInput(f"selected OTLP span is missing mapped {field} attribute")

    for source, field in (("traceId", "trace_id"), ("spanId", "span_id"),
                          ("parentSpanId", "parent_span_id")):
        value = span.get(source)
        if field == "parent_span_id" and (source not in span or value == ""):
            continue
        if not isinstance(value, str) or not value.isascii():
            raise InvalidInput(f"invalid OTLP {field} identifier")
        row[field] = value.lower()

    times = {
        key: uint(span[key], UINT64_MAX, f"OTLP {key}", decimal_string=True)
        for key in ("startTimeUnixNano", "endTimeUnixNano") if key in span
    }
    row["_times"] = times
    if len(times) == 2:
        duration = times["endTimeUnixNano"] - times["startTimeUnixNano"]
        if duration < 0:
            raise InvalidInput("OTLP span end time precedes start time")
        row["duration_ns"] = duration
        row["_start_ns"] = times["startTimeUnixNano"]

    status = span.get("status", {})
    if not isinstance(status, dict):
        raise InvalidInput("invalid OTLP span status")
    code = uint(status.get("code", 0), 2, "OTLP status code")
    if code:
        row["status"] = "ok" if code == 1 else "error"
    return row


def read_otlp(parts, mapping):
    found = False
    envelopes = (item for part in parts for item in otlp_envelopes(part))
    for envelope in envelopes:
        if not isinstance(envelope, dict):
            raise InvalidInput("expected an OTLP export object")
        for resource in otlp_objects(envelope, "resourceSpans", required=True):
            for scope in otlp_objects(resource, "scopeSpans"):
                for span in otlp_objects(scope, "spans"):
                    row = otlp_row(span, mapping)
                    if row is not None:
                        found = True
                        yield row
    if not found and mapping is DEFAULT_OTLP_MAP:
        raise NoSelectedAttempts(
            "no OTLP spans with trace_lineage.role=db.attempt",
            "Export marked spans with stable labels, or provide an explicit --otlp-map.",
        )
    if not found:
        raise NoSelectedAttempts(
            "no OTLP spans matched the configured selector",
            "Check the map's select.attribute and select.equals against the export.",
        )


def validate_rows(sources, report_version, *, timeline=False, shards=False):
    seen = {}
    count, spans, ordinals = 0, set(), set()
    trace_roots, root_traces, slot_modes = {}, {}, {}
    for arm, events in sources:
        for event in events:
            count += 1
            if count > MAX_ROWS:
                raise InvalidInput(f"row limit is {MAX_ROWS} total")
            if not isinstance(event, dict):
                raise InvalidInput("expected a JSON object per row")
            if event.get("arm", arm) != arm:
                raise InvalidInput("row arm conflicts with input flag")
            row = {key: identifier(key, event.get(key)) for key in IDENTIFIERS}
            if "call_slot" in event:
                if report_version == 1:
                    raise InvalidInput("call_slot requires report version 2")
                row["call_slot"] = identifier("call_slot", event["call_slot"])
            call = arm, row["case"], row["tool_call"]
            slotted = "call_slot" in row
            if slot_modes.setdefault(call, slotted) != slotted:
                raise InvalidInput("mixed slotted and unslotted attempts for a tool call")
            trace_id, span_id = row["trace_id"], row["span_id"]
            if trace_id == "0" * 32 or span_id == "0" * 16:
                raise InvalidInput("zero trace or span ID")
            attempt, reads = event.get("attempt"), event.get("db_reads")
            if type(attempt) is not int or not 1 <= attempt <= MAX_COUNTER:
                raise InvalidInput("invalid attempt counter")
            if reads is not None:
                uint(reads, MAX_COUNTER, "db_reads counter")
            row["attempt"] = attempt
            if "db_reads" in event:
                row["db_reads"] = reads

            if report_version == 2:
                if timeline and "_start_ns" in event:
                    row["_start_ns"] = event["_start_ns"]
                parent = event.get("parent_span_id")
                if parent is not None:
                    identifier("parent_span_id", parent)
                    if parent == "0" * 16:
                        raise InvalidInput("zero parent span ID")
                    row["parent_span_id"] = parent
                for metric in TIMINGS:
                    if event.get(metric) is not None:
                        row[metric] = uint(event[metric], UINT64_MAX, metric)
                for field, choices in (("status", ("ok", "error")), ("plan_cache", PLAN_CACHE)):
                    value = event.get(field)
                    if value is not None:
                        if value not in choices:
                            raise InvalidInput(f"invalid {field}")
                        row[field] = value

            span = trace_id, span_id
            ordinal = trace_id, row["tool_call"], row.get("call_slot"), attempt
            root = arm, row["case"]
            if shards:
                record = (arm, row, event.get("_times"))
                if span in seen:
                    if seen[span] != record:
                        raise InvalidInput("conflicting records for the same span")
                    continue
                seen[span] = record
            if span in spans or ordinal in ordinals:
                raise InvalidInput("duplicate span or attempt ordinal")
            if (trace_roots.setdefault(trace_id, root) != root
                    or root_traces.setdefault(root, trace_id) != trace_id):
                raise InvalidInput("expected one distinct trace per arm and case")
            spans.add(span)
            ordinals.add(ordinal)
            yield arm, row


def group_key(row):
    return row["case"], row["tool_call"], row.get("call_slot", ""), row["query_shape"]


def same_group(left, right):
    return all(left.get(field) == right.get(field) for field in GROUP_KEY)


def inspect_sources(sources, *, shards=False):
    report = {"schema_version": 1, "mode": "doctor", "status": "single_input",
              "inputs": {}, "pairing": None, "issues": []}
    rows_by_arm, groups_by_arm = {}, {}
    for arm, source in sources:
        try:
            rows = [row for _, row in validate_rows(((arm, source),), 2, shards=shards)]
        except NoSelectedAttempts as error:
            rows = []
            report["issues"].append({
                "arm": arm, "detail": str(error),
                "next": error.next_step,
            })
        except InvalidInput as error:
            report["inputs"][arm] = {"status": "invalid"}
            report["issues"].append({
                "arm": arm, "detail": str(error),
                "next": "Correct the input or export it again using the specified format.",
            })
            continue
        else:
            if not rows:
                report["issues"].append({
                    "arm": arm, "detail": "no attempt records",
                    "next": "Supply a nonempty export for this run.",
                })
        rows_by_arm[arm] = rows
        groups = groups_by_arm[arm] = {group_key(row) for row in rows}
        report["inputs"][arm] = {
            "status": "valid" if rows else "empty", "attempts": len(rows),
            "groups": len(groups), "measured": {
                field: sum(row.get(field) is not None for row in rows)
                for field in (*TIMINGS, "db_reads", "status", "plan_cache")
            },
        }
    if any(side["status"] == "invalid" for side in report["inputs"].values()):
        report["status"] = "invalid"
    elif any(not rows for rows in rows_by_arm.values()):
        report["status"] = "unpairable"
    elif len(rows_by_arm) == 2:
        try:
            for _ in validate_rows(rows_by_arm.items(), 2):
                pass
        except InvalidInput as error:
            report["status"] = "invalid"
            report["issues"].append({
                "arm": "pair", "detail": str(error),
                "next": "Use distinct runs for base and head and check the combined row limit.",
            })
            return report
        base, head = (groups_by_arm[arm] for arm in ARMS)
        matched = len(base & head)
        report["pairing"] = {"matched": matched, "base_only": len(base - head),
                             "head_only": len(head - base)}
        if matched == 0:
            report["status"] = "unpairable"
        elif base != head:
            report["status"] = "partial"
        else:
            report["status"] = "ready"
        if base != head:
            report["issues"].append({
                "arm": "pair",
                "detail": "some groups have no match" if matched else "no groups match",
                "next": "Check the workload, stable labels, and call slots before interpreting the comparison.",
            })
    return report


def add_total(side, field, value):
    if value is None:
        side[field] = None
    elif side[field] is not None:
        side[field] += value


def total_delta(base, head, field):
    if base is None or head is None or base[field] is None or head[field] is None:
        return None
    return head[field] - base[field]


def compare(rows, report_version, min_latency_ns):
    groups, calls = {}, {arm: set() for arm in ARMS}
    for arm, row in rows:
        key = group_key(row)
        sides = groups.setdefault(key, {})
        if arm not in sides:
            sides[arm] = {"trace_id": row["trace_id"], "attempts": 0, "db_reads": 0}
            if report_version == 2:
                sides[arm].update(dict.fromkeys(EXTRA_TOTALS, 0), spans=[])
        side = sides[arm]
        side["attempts"] += 1
        add_total(side, "db_reads", row.get("db_reads"))
        if report_version == 2:
            for metric in TIMINGS:
                add_total(side, metric, row.get(metric))
            for field, metric, counted in (("status", "failed_attempts", "error"),
                                           ("plan_cache", "plan_cache_misses", "miss")):
                value = row.get(field)
                add_total(side, metric, None if value is None else int(value == counted))
            side["spans"].append({
                "attempt": row["attempt"], "span_id": row["span_id"],
                "parent_span_id": row.get("parent_span_id"),
            })
        calls[arm].add(key[:3])

    cases = {arm: {key[0] for key in calls[arm]} for arm in ARMS}
    missing_cases = {
        "base": sorted(cases["head"] - cases["base"]),
        "head": sorted(cases["base"] - cases["head"]),
    }
    comparisons = []
    for key, sides in sorted(groups.items()):
        case, tool_call, slot, shape = key
        base, head = (sides.get(arm) for arm in ARMS)
        attempt_delta = total_delta(base, head, "attempts")
        db_reads_delta = total_delta(base, head, "db_reads")
        shape_changed = False
        if base is not None and head is not None:
            status = "paired"
        else:
            present, missing = ARMS if base is not None else ARMS[::-1]
            status = f"{present}_only"
            shape_changed = key[:3] in calls[missing]
        group = {
            "case_id": case, "tool_call": tool_call, "query_shape": shape,
            "status": status, "shape_changed": shape_changed,
            "base": base, "head": head, "attempt_delta": attempt_delta,
            "db_reads_delta": db_reads_delta,
            "regression": db_reads_delta is not None and db_reads_delta > 0 and attempt_delta > 0,
        }
        if slot:
            group["call_slot"] = slot
        if report_version == 2:
            for side in sides.values():
                side["spans"].sort(key=lambda span: span["attempt"])
            deltas = None
            signals = []
            if status == "paired":
                deltas = {"attempts": attempt_delta, "db_reads": db_reads_delta}
                deltas.update({field: total_delta(base, head, field) for field in EXTRA_TOTALS})
                for field, signal in SIGNALS:
                    delta = deltas[field]
                    if delta is not None and delta > 0 and (
                        field != "duration_ns" or delta >= min_latency_ns
                    ):
                        signals.append(signal)
            group.update(deltas=deltas, signals=signals)
        comparisons.append(group)
    report = {} if report_version == 1 else {"schema_version": 2}
    report.update(missing_cases=missing_cases, groups=comparisons)
    return report


def interval_stats(intervals):
    """Sweep half-open intervals; simultaneous boundaries share one change."""
    if not intervals:
        return None
    changes = {}
    for start, end in intervals:
        changes[start] = changes.get(start, 0) + 1
        changes[end] = changes.get(end, 0) - 1
    times = sorted(changes)
    active = peak = covered = overlap = 0
    previous = times[0]
    for time in times:
        if active:
            covered += time - previous
        if active > 1:
            overlap += time - previous
        active += changes[time]
        peak = max(peak, active)
        previous = time
    window = times[-1] - times[0]
    return {
        "summed_ns": sum(end - start for start, end in intervals),
        "covered_ns": covered, "window_ns": window, "gap_ns": window - covered,
        "overlap_ns": overlap, "peak_concurrency": peak,
    }


def attempt_timeline(rows):
    cases = {}
    for arm, row in rows:
        cases.setdefault((arm, row["case"]), []).append(row)
    output = []
    for (arm, case), attempts in sorted(cases.items()):
        attempts.sort(key=lambda row: (row.get("_start_ns", UINT64_MAX + 1), row["span_id"]))
        origin = attempts[0].get("_start_ns")
        intervals, events = [], []
        for row in attempts:
            offset = None
            if "_start_ns" in row:
                offset = row["_start_ns"] - origin
                intervals.append((offset, offset + row["duration_ns"]))
            event = {field: row.get(field) for field in (
                "span_id", "parent_span_id", "tool_call", "query_shape", "attempt",
                "status", "plan_cache", "duration_ns",
            )}
            if "call_slot" in row:
                event["call_slot"] = row["call_slot"]
            event["offset_ns"] = offset
            events.append(event)
        coverage = "complete" if len(intervals) == len(events) else "partial"
        output.append({
            "arm": arm, "case_id": case, "trace_id": attempts[0]["trace_id"],
            "coverage": coverage if intervals else "unavailable",
            "timed_attempts": len(intervals), "total_attempts": len(events),
            "observed": interval_stats(intervals), "attempts": events,
        })
    return {"mode": "timeline", "schema_version": 1, "cases": output}


def rank_increases(groups, metric):
    """Reference the original comparison so every entry retains its span evidence."""
    items = []
    excluded = {"unmatched": [], "unmeasured": [], "non_increasing": []}
    for index, group in enumerate(groups):
        if group["status"] != "paired":
            excluded["unmatched"].append(index)
            continue
        delta = group["deltas"][metric]
        if delta is None:
            excluded["unmeasured"].append(index)
        elif delta <= 0:
            excluded["non_increasing"].append(index)
        else:
            items.append({"group_index": index, "base": group["base"][metric],
                          "head": group["head"][metric], "delta": delta})
    # Stable sort keeps compare's deterministic case/call/slot/shape order for ties.
    items.sort(key=lambda item: item["delta"], reverse=True)
    return {"metric": metric, "unit": "ns" if metric == "duration_ns" else "count",
            "items": items, "excluded": excluded}


def read_profile(data):
    envelope = load_json(data)
    if not isinstance(envelope, dict) or "queryPlan" in envelope:
        raise InvalidInput("expected a PROFILE JSON envelope")
    http = "profiledQueryPlan" in envelope
    root = envelope.get("profiledQueryPlan" if http else "plan")
    operators = {}

    def visit(node, path):
        if len(path) > MAX_PLAN_DEPTH or len(operators) >= MAX_PLAN_OPERATORS:
            raise InvalidInput("PROFILE plan size or depth limit exceeded")
        if not isinstance(node, dict):
            raise InvalidInput("invalid PROFILE operator")
        operator = node.get("operatorType")
        if isinstance(operator, str) and http and operator.endswith("@relate"):
            operator = operator[:-len("@relate")]
        if not isinstance(operator, str) or len(operator) > 64 or not OPERATOR_TYPE.fullmatch(operator):
            raise InvalidInput("invalid PROFILE operator type")

        args = node.get("arguments" if http else "args", {})
        children = node.get("children", [])
        if not isinstance(args, dict) or not isinstance(children, list):
            raise InvalidInput("invalid PROFILE operator arguments or children")
        entry = {"operator_type": operator}
        for metric, arg, http_field in (("rows", "Rows", "records"),
                                         ("db_hits", "DbHits", "dbHits"),
                                         ("time_ns", "TimeNs", "time")):
            value = args.get(arg)
            if value is None and http:
                value = node.get(http_field)
                if metric == "time_ns" and value is not None:
                    if type(value) not in (int, float) or not 0 <= value <= UINT64_MAX / 10**6:
                        raise InvalidInput("invalid PROFILE time")
                    value = round(value * 10**6)
            entry[metric] = None if value is None else uint(value, UINT64_MAX, f"PROFILE {metric}")
        operators[path] = entry
        for index, child in enumerate(children):
            visit(child, (*path, index))

    visit(root, ())
    if not http and not any(
        any(entry[field] is not None for field in ("rows", "db_hits", "time_ns"))
        for entry in operators.values()
    ):
        raise InvalidInput("CLI plan has no measured PROFILE metrics")
    return operators


PG_NODES = frozenset("""
Result|ProjectSet|ModifyTable|Append|Merge Append|Recursive Union|BitmapAnd|BitmapOr|
Seq Scan|Sample Scan|Index Scan|Index Only Scan|Bitmap Index Scan|Bitmap Heap Scan|
Tid Scan|Tid Range Scan|Subquery Scan|Function Scan|Table Function Scan|Values Scan|
CTE Scan|Named Tuplestore Scan|WorkTable Scan|Foreign Scan|Custom Scan|Nested Loop|
Merge Join|Hash Join|Materialize|Memoize|Sort|Incremental Sort|Group|Aggregate|
WindowAgg|Unique|Gather|Gather Merge|Hash|SetOp|LockRows|Limit
""".replace("\n", "").split("|"))


def postgres_plan(data):
    plans = load_json(data)
    if not isinstance(plans, list) or len(plans) != 1 or not isinstance(plans[0], dict):
        raise InvalidInput("expected one PostgreSQL EXPLAIN ANALYZE JSON statement")
    operators = {}

    def visit(node, path):
        if len(path) > MAX_PLAN_DEPTH or len(operators) >= MAX_PLAN_OPERATORS:
            raise InvalidInput("PostgreSQL plan size or depth limit exceeded")
        if not isinstance(node, dict):
            raise InvalidInput("invalid PostgreSQL plan node")
        kind = node.get("Node Type")
        children = node.get("Plans", [])
        if not isinstance(kind, str) or kind not in PG_NODES or not isinstance(children, list):
            raise InvalidInput("unsupported PostgreSQL plan node")
        rows = node.get("Actual Rows")
        if type(rows) not in (int, float) or not 0 <= rows <= UINT64_MAX:
            raise InvalidInput("expected PostgreSQL EXPLAIN ANALYZE with actual rows")
        op = {"operator_type": kind, "rows_per_loop": rows,
              "loops": uint(node.get("Actual Loops"), UINT64_MAX, "Actual Loops")}
        if "Actual Total Time" in node:
            ms = node["Actual Total Time"]
            if type(ms) not in (int, float) or not 0 <= ms <= UINT64_MAX / 10**6:
                raise InvalidInput("invalid PostgreSQL execution time")
            op["time_ns_per_loop"] = round(ms * 10**6)
        for field in ("Shared Read Blocks", "Shared Hit Blocks", "Temp Read Blocks", "Temp Written Blocks"):
            if field in node:
                op[field.lower().replace(" ", "_")] = uint(node[field], UINT64_MAX, field)
        operators[path] = op
        for index, child in enumerate(children):
            visit(child, (*path, index))

    visit(plans[0].get("Plan"), ())
    return operators


def sqlite_operator(detail):
    if re.fullmatch(r"SCAN (?:[0-9]+ )?CONSTANT ROWS?", detail):
        return "ConstantRows"
    verb = detail.split(" ", 1)[0]
    if verb in ("SCAN", "SEARCH") and " " in detail:
        for token, kind in (("COVERING INDEX", "CoveringIndex"), ("INTEGER PRIMARY KEY", "PrimaryKey"),
                            ("VIRTUAL TABLE INDEX", "VirtualTable"), ("INDEX", "Index")):
            if " " + token + " " in detail:
                return verb.title() + kind
        return verb.title()
    for token, kind in (("USE TEMP B-TREE FOR ", "TempBTree"), ("CO-ROUTINE ", "Coroutine"),
                        ("MATERIALIZE ", "Materialize"), ("SCALAR SUBQUERY ", "ScalarSubquery"),
                        ("CORRELATED SCALAR SUBQUERY ", "CorrelatedSubquery"),
                        ("MULTI-INDEX OR", "MultiIndexOr"), ("INDEX ", "IndexBranch")):
        if detail.startswith(token):
            return kind
    raise InvalidInput("unsupported SQLite EXPLAIN QUERY PLAN detail")


def sqlite_plan(data):
    rows = load_json(data)
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_PLAN_OPERATORS:
        raise InvalidInput("expected SQLite EXPLAIN QUERY PLAN rows")
    nodes, children, operators = {}, {}, {}
    for row in rows:
        if isinstance(row, dict):
            row = [row.get(key) for key in ("id", "parent", "notused", "detail")]
        if not isinstance(row, list) or len(row) != 4 or not isinstance(row[3], str):
            raise InvalidInput("invalid SQLite plan row")
        key, parent, _ = (uint(value, INT64_MAX, "SQLite plan field") for value in row[:3])
        if not key or key in nodes:
            raise InvalidInput("invalid or duplicate SQLite node ID")
        nodes[key] = sqlite_operator(row[3])
        children.setdefault(parent, []).append(key)

    def visit(parent, path):
        for index, key in enumerate(children.get(parent, ())):
            if len(path) >= MAX_PLAN_DEPTH:
                raise InvalidInput("SQLite plan depth limit exceeded")
            child = (*path, index)
            operators[child] = {"operator_type": nodes[key]}
            visit(key, child)

    visit(0, ())
    if len(nodes) != len(operators):
        raise InvalidInput("disconnected SQLite plan")
    return operators


PLAN_READERS = {"relate": read_profile, "postgresql": postgres_plan, "sqlite": sqlite_plan}


def relative_opener(directory, directory_fd, label):
    def open_profile(path, flags):
        if os.path.isabs(path) or ".." in path.split(os.sep):
            raise InvalidInput(f"paths must stay inside the {label} directory")
        resolved = os.path.realpath(os.path.join(directory, path))
        if os.path.commonpath((directory, resolved)) != directory:
            raise InvalidInput(f"paths must stay inside the {label} directory")
        parts = os.path.relpath(resolved, directory).split(os.sep)
        fd = os.dup(directory_fd)
        try:
            for part in parts[:-1]:
                child_fd = os.open(part, os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                os.close(fd)
                fd = child_fd
            return os.open(parts[-1], flags | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=fd)
        finally:
            os.close(fd)

    return open_profile


@contextmanager
def manifest_files(path, label):
    directory = os.path.realpath(os.path.dirname(path) or ".")
    try:
        fd = os.open(directory, os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        raise InvalidInput(f"could not open {label} directory") from None
    try:
        yield relative_opener(directory, fd, label)
    finally:
        os.close(fd)


def input_parts(path, shards):
    if not shards:
        yield read_file(path)
        return
    spec = load_json(read_file(path))
    if not isinstance(spec, dict) or set(spec) != {"files"}:
        raise InvalidInput("expected a shard manifest with files")
    files = spec["files"]
    if not isinstance(files, list) or not 1 <= len(files) <= 64:
        raise InvalidInput("expected 1 to 64 shard paths")
    size = 0
    with manifest_files(path, "shard") as opener:
        for name in files:
            if not isinstance(name, str) or not name:
                raise InvalidInput("invalid shard path")
            part = read_file(name, opener)
            size += len(part)
            if size > MAX_INPUT_BYTES:
                raise InvalidInput("combined shard size exceeds 4 MiB")
            yield part


def read_runs(path):
    spec = load_json(read_file(path))
    if not isinstance(spec, dict) or set(spec) != {"runs"}:
        raise InvalidInput("expected a runs manifest")
    runs = spec["runs"]
    if not isinstance(runs, list) or not 2 <= len(runs) <= 32:
        raise InvalidInput("expected 2 to 32 run pairs")
    ids, traces, indexed = [], set(), []
    size = count = 0
    with manifest_files(path, "runs") as opener:
        for run in runs:
            if not isinstance(run, dict) or set(run) != {"id", "base", "head"}:
                raise InvalidInput("each run requires id, base and head")
            run_id = run["id"]
            if not isinstance(run_id, str) or not re.fullmatch(IDENTIFIERS["case"], run_id):
                raise InvalidInput("invalid run ID")
            if run_id in ids:
                raise InvalidInput("duplicate run ID")
            ids.append(run_id)
            sources = []
            for arm in ARMS:
                name = run[arm]
                if not isinstance(name, str) or not name:
                    raise InvalidInput("expected a relative run file path")
                data = read_file(name, opener)
                size += len(data)
                if size > 2 * MAX_INPUT_BYTES:
                    raise InvalidInput("combined runs size exceeds 8 MiB")
                sources.append((arm, read_jsonl(data)))
            rows = list(validate_rows(sources, 2))
            count += len(rows)
            if count > MAX_ROWS:
                raise InvalidInput("runs exceed the combined row limit")
            current = {row["trace_id"] for _, row in rows}
            if traces & current:
                raise InvalidInput("trace reused across run pairs")
            traces.update(current)
            groups = compare(rows, 2, 0)["groups"]
            indexed.append({
                (g["case_id"], g["tool_call"], g.get("call_slot", ""), g["query_shape"]): g
                for g in groups
            })
    return ids, indexed


def run_comparison(path):
    ids, runs = read_runs(path)
    results = []
    keys = set().union(*runs)
    if len(keys) * len(ids) > 50000:
        raise InvalidInput("too many group/run combinations; reduce the input selection")
    for key in sorted(keys):
        samples = []
        for run_id, run in zip(ids, runs):
            group = run.get(key)
            samples.append({
                "run_id": run_id,
                "status": group["status"] if group else "absent",
                "deltas": group["deltas"] if group else None,
            })
        metrics = {}
        for field in RANK_METRICS:
            values = [s["deltas"][field] for s in samples
                      if s["deltas"] is not None and s["deltas"][field] is not None]
            increases = sum(value > 0 for value in values)
            metrics[field] = {
                "measured": len(values), "increased": increases,
                "increase_fraction": increases / len(values) if values else None,
            }
        case, tool, slot, shape = key
        result = {"case_id": case, "tool_call": tool, "query_shape": shape,
                  "samples": samples, "metrics": metrics}
        if slot:
            result["call_slot"] = slot
        results.append(result)
    return {"mode": "runs", "schema_version": 1, "run_ids": ids, "groups": results}


def policy_limits(spec):
    if not isinstance(spec, dict) or set(spec) != {"max_delta"}:
        raise InvalidInput("expected a max_delta policy")
    limits = spec["max_delta"]
    if not isinstance(limits, dict) or not limits or limits.keys() - set(RANK_METRICS):
        raise InvalidInput("max_delta requires one or more supported ranking metrics")
    for field, limit in limits.items():
        uint(limit, UINT64_MAX, field + " limit")
    return limits


def evaluate_policy(report, limits):
    evaluations = []
    repeated = report.get("mode") == "runs"
    for index, group in enumerate(report["groups"]):
        samples = group["samples"] if repeated else [group]
        for sample in samples:
            for field, limit in sorted(limits.items()):
                delta = sample["deltas"][field] if sample["status"] == "paired" else None
                status = "inconclusive" if delta is None else ("fail" if delta > limit else "pass")
                evaluations.append({
                    "group_index": index, "run_id": sample.get("run_id"),
                    "metric": field, "delta": delta, "limit": limit, "status": status,
                })
    states = {entry["status"] for entry in evaluations}
    verdict = "pass" if states == {"pass"} else "inconclusive"
    if "fail" in states:
        verdict = "fail"
    return {"verdict": verdict, "max_delta": limits, "evaluations": evaluations}


def regression_history(evaluations):
    series = {}
    for entry in evaluations:
        key = entry["group_index"], entry["metric"]
        series.setdefault(key, []).append(entry)

    history = []
    for (index, metric), observations in series.items():
        previous_pass = failure = recovery = last_measured = None
        gaps = []
        for observation in observations:
            status, run_id = observation["status"], observation["run_id"]
            if status == "inconclusive":
                if failure is None:
                    gaps.append(run_id)
                continue
            last_measured = observation
            if failure is None:
                if status == "fail":
                    failure = run_id
                else:
                    previous_pass = run_id
                    gaps.clear()
            elif status == "pass" and recovery is None:
                recovery = run_id
        history.append({
            "group_index": index, "metric": metric,
            "last_pass_before_failure": previous_pass if failure else None,
            "gap_run_ids": gaps if failure else [],
            "first_failure": failure, "first_recovery": recovery,
            "current_run_id": observations[-1]["run_id"],
            "current_state": observations[-1]["status"],
            "last_measured_run_id": last_measured["run_id"] if last_measured else None,
            "last_measured_state": last_measured["status"] if last_measured else None,
        })
    return history


def attach_profiles(report, path):
    spec = load_json(read_file(path))
    with manifest_files(path, "pair") as opener:
        if not isinstance(spec, dict) or "pairs" not in spec:
            report["profile"] = profile_diff(spec, report["groups"], opener)
            return
        pairs = spec["pairs"]
        if set(spec) != {"pairs"} or not isinstance(pairs, list) or not 2 <= len(pairs) <= 32:
            raise InvalidInput("expected a list of 2 to 32 PROFILE pairs")
        profiles = []
        for index, pair in enumerate(pairs):
            try:
                if not isinstance(pair, dict) or set(pair) - {
                        "case", "tool_call", "call_slot", "query_shape", "base", "head", "engine"}:
                    raise InvalidInput("unexpected PROFILE pair fields")
                profile = profile_diff(pair, report["groups"], opener)
                if any(same_group(profile, other) for other in profiles):
                    raise InvalidInput("duplicate PROFILE group")
                profiles.append(profile)
            except InvalidInput as error:
                raise InvalidInput(f"pairs[{index}]: {error}") from None
        report["profiles"] = profiles


def profile_diff(pair, groups, opener):
    if not isinstance(pair, dict):
        raise InvalidInput("expected a PROFILE pair object")
    fields = ("case", "tool_call", "query_shape")
    identity = {target: identifier(field, pair.get(field))
                for field, target in zip(fields, GROUP_FIELDS)}
    if "call_slot" in pair:
        identity["call_slot"] = identifier("call_slot", pair["call_slot"])
    if not any(group["status"] == "paired" and same_group(group, identity) for group in groups):
        raise InvalidInput("PROFILE pair must select a paired group (including call_slot if used)")
    if any(not isinstance(pair.get(arm), str) or not pair[arm] for arm in ARMS):
        raise InvalidInput("expected base and head PROFILE paths")
    engine = pair.get("engine", "relate")
    if not isinstance(engine, str) or engine not in PLAN_READERS:
        raise InvalidInput("expected relate, postgresql or sqlite plan engine")
    if engine != "relate":
        identity["engine"] = engine
    base, head = (PLAN_READERS[engine](read_file(pair[arm], opener)) for arm in ARMS)
    operators = [
        {"path": path, "base": base.get(path), "head": head.get(path)}
        for path in sorted(base.keys() | head.keys())
    ]
    same_tree = base.keys() == head.keys() and all(
        node["operator_type"] == head[path]["operator_type"] for path, node in base.items()
    )
    return {**identity, "tree_diff": {"same_tree": same_tree, "operators": operators}}


OUTCOME_LIMITS = {"input_tokens": MAX_COUNTER, "output_tokens": MAX_COUNTER,
                  "cost_usd_micros": MAX_COUNTER, "quality_bps": 10_000}


def compare_outcomes(groups, spec):
    if (not isinstance(spec, dict) or set(spec) - {"base", "head", "quality_metric"}
            or any(not isinstance(spec.get(arm), list) for arm in ARMS)):
        raise InvalidInput("expected base and head outcome lists")
    if "quality_metric" in spec:
        identifier("case", spec["quality_metric"])
    traces = {(arm, group["case_id"]): group[arm]["trace_id"]
              for group in groups for arm in ARMS if group[arm]}
    measurements = {}
    for arm in ARMS:
        for row in spec[arm]:
            if not isinstance(row, dict) or set(row) - {"case", "trace_id", *OUTCOME_LIMITS}:
                raise InvalidInput("unexpected outcome fields")
            key = arm, identifier("case", row.get("case"))
            trace = identifier("trace_id", row.get("trace_id"))
            if key in measurements or traces.get(key) != trace:
                raise InvalidInput("duplicate outcome or no matching case and trace in this arm")
            values = {name: None if row.get(name) is None else uint(row[name], limit, name)
                      for name, limit in OUTCOME_LIMITS.items()}
            if not any(value is not None for value in values.values()):
                raise InvalidInput("expected a measured outcome")
            if values["quality_bps"] is not None and "quality_metric" not in spec:
                raise InvalidInput("quality_bps requires a common quality_metric")
            measurements[key] = values
    if not measurements:
        raise InvalidInput("expected at least one outcome")

    cases = []
    for case in sorted({case for _, case in traces}):
        base, head = (measurements.get((arm, case)) for arm in ARMS)
        deltas = {name: total_delta(base, head, name) for name in OUTCOME_LIMITS}
        worse = [key for key, delta in deltas.items() if delta is not None
                 and (delta < 0 if key == "quality_bps" else delta > 0)]
        cases.append({"case_id": case, "base": base, "head": head,
                      "deltas": deltas, "worse": worse})

    summary = {}
    for name in OUTCOME_LIMITS:
        measured = [case for case in cases if case["deltas"][name] is not None]
        quality = name == "quality_bps"
        result = {"measured_pairs": len(measured), "aggregation": "mean" if quality else "sum"}
        for source, target in (("base", "base"), ("head", "head"), ("deltas", "delta")):
            total = sum(case[source][name] for case in measured)
            if quality and measured:
                total = round(total / len(measured), 3)
            result[target] = total if measured else None
        summary[name] = result
    return {"quality_metric": spec.get("quality_metric"), "cases": cases, "summary": summary}


GUIDANCE = {
    "attempts_and_failures": "Check the failed attempts and retry order. Validate inputs and retry only transient errors.",
    "failures": "Inspect the failing span and its parent for errors or timeouts.",
    "attempts": "Check retry limits and repeated tool invocations. Separate distinct calls with call slots.",
    "more_reads": "Hold parameters and data fixed. Compare access paths and rows visited in a saved plan.",
    "scan_change": "The replay has more scan operators. Check selectivity and index eligibility on the same data.",
    "plan_change": "Compare the changed replay operators on identical inputs. Verify output equivalence separately.",
    "cache_miss": "Compare warm runs with stable parameters. Check plan reuse and query shape churn.",
    "parse_ns": "Check statement size and whether repeated parsing can be avoided.",
    "plan_ns": "Inspect plan reuse and planning time with the same inputs.",
    "execute_ns": "Inspect execution operators, reads and selectivity on comparable data.",
    "duration": "Check the parent timeline for waits, client overhead and overlap. Attempt sums are not wall time.",
}


def replay_check(profile):
    tree = profile["tree_diff"]
    if tree["same_tree"]:
        return None
    scans = {"Seq Scan", "Scan", "NodeByLabelScan", "AllNodesScan"}
    base, head = (sum((pair[arm] or {}).get("operator_type") in scans
                      for pair in tree["operators"]) for arm in ARMS)
    return "scan_change" if head > base else "plan_change"


def diagnose(report, rows=()):
    attempts = {
        (row["trace_id"], row["span_id"]): {
            key: row.get(key) for key in ("attempt", "span_id", "status", "duration_ns", "plan_cache")
        } for _, row in rows
    }
    profiles = [report["profile"]] if "profile" in report else report.get("profiles", [])
    items = []
    unmatched = 0
    for index, group in enumerate(report["groups"]):
        if group["status"] != "paired":
            unmatched += 1
            continue
        signals = group["signals"]
        delta = group["deltas"]
        checks = []
        if "failures_up" in signals:
            checks.append("attempts_and_failures" if "attempts_up" in signals else "failures")
        elif "attempts_up" in signals:
            checks.append("attempts")
        if "db_reads_up" in signals:
            checks.append("more_reads")
        profile = next((p for p in profiles if same_group(p, group)), None)
        replay = replay_check(profile) if profile else None
        if replay:
            checks.append(replay)
        if "plan_cache_misses_up" in signals:
            checks.append("cache_miss")
        phase = None
        if "duration_up" in signals:
            increases = [key for key in TIMINGS[1:] if (delta[key] or 0) > 0]
            phase = max(increases, key=delta.get, default=None)
            checks.append(phase or "duration")
        if checks:
            item = {"group_index": index, "checks": checks,
                    "largest_phase_increase": phase,
                    "unmeasured": [name for name, value in delta.items() if value is None]}
            if attempts:
                item["attempts"] = {}
                for arm in ARMS:
                    side = group[arm]
                    item["attempts"][arm] = [
                        attempts[side["trace_id"], span["span_id"]] for span in side["spans"]
                    ]
            items.append(item)

    def priority(item):
        group = report["groups"][item["group_index"]]
        delta = group["deltas"]
        return ("failures_up" in group["signals"], "duration_up" in group["signals"],
                max(delta["duration_ns"] or 0, 0), max(delta["db_reads"] or 0, 0))

    items.sort(key=priority, reverse=True)
    return {"items": items, "unmatched": unmatched,
            "guidance": {key: GUIDANCE[key] for item in items for key in item["checks"]}}


def cypher_literal(value):
    if isinstance(value, dict):
        return "{" + ", ".join(f"{key}: {cypher_literal(item)}" for key, item in value.items()) + "}"
    if isinstance(value, list):
        return "[" + ", ".join(map(cypher_literal, value)) + "]"
    return json.dumps(value, ensure_ascii=True)


def graph_metrics(metrics, suffix=""):
    return {
        key + suffix: str(value) if key in TIMINGS else value
        for key in ("attempts", "db_reads", *EXTRA_TOTALS)
        if (value := metrics.get(key)) is not None
    }


def graph_cypher(report, case):
    groups = [group for group in report["groups"] if not case or group["case_id"] == case]
    if not groups:
        raise InvalidInput("no comparison groups match the graph selection")
    if len(groups) > MAX_GRAPH_GROUPS:
        raise InvalidInput(f"graph limit is {MAX_GRAPH_GROUPS} groups; use --graph-case or the JSON report")

    profiles = [report["profile"]] if "profile" in report else report.get("profiles", [])
    entries = []
    for group in groups:
        comparison = {key: group[key] for key in (*GROUP_KEY, "status", "shape_changed", "signals")
                      if key in group}
        name = group["query_shape"]
        if "call_slot" in group:
            name = f"{name} [{group['call_slot']}]"
        comparison.update(name=name, **graph_metrics(group["deltas"] or {}, "_delta"))
        profile = next((p for p in profiles if same_group(p, group)), None)
        if profile:
            comparison["profile_tree_changed"] = not profile["tree_diff"]["same_tree"]
        arms = [
            {"name": arm, **graph_metrics(group[arm])}
            for arm in ARMS if group[arm] is not None
        ]
        entries.append({"comparison": comparison, "arms": arms})

    return (
        "UNWIND [\n  " + ",\n  ".join(map(cypher_literal, entries)) + "\n] AS entry\n"
        "CREATE (c:LineageComparison) SET c = entry.comparison\n"
        "WITH c, entry.arms AS arms\n"
        "UNWIND arms AS props\n"
        "CREATE (a:LineageArm) SET a = props\n"
        "CREATE (c)-[r:HAS_ARM]->(a)\n"
        "RETURN c AS comparison, r AS arm_link, a AS arm;\n"
    )


def read_message():
    line = sys.stdin.readline()
    if not line:
        raise ProtocolError
    message = json.loads(line)
    if not isinstance(message, dict):
        raise ProtocolError
    return message


class Client:
    def __init__(self):
        self.next_id = 0

    def send(self, **message):
        print(json.dumps({"jsonrpc": "2.0", **message}, separators=(",", ":")), flush=True)

    def request(self, method, params):
        self.next_id += 1
        self.send(id=self.next_id, method=method, params=params)
        while True:
            message = read_message()
            if message.get("id") != self.next_id:
                continue
            result = message.get("result")
            if message.get("jsonrpc") != "2.0" or "error" in message or not isinstance(result, dict):
                raise ProtocolError
            return result

    def start(self):
        envelope = read_message()
        result = self.request("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": NAME, "version": VERSION},
        })
        if result.get("protocolVersion") != PROTOCOL_VERSION:
            raise ProtocolError
        self.send(method="notifications/initialized")
        return envelope

    def report(self, report):
        text = report if isinstance(report, str) else json.dumps(report, separators=(",", ":"))
        if len(json.dumps(text)) > MAX_REPORT_BYTES:
            raise InvalidInput("encoded report size limit is 7 MiB")
        result = self.request("tools/call", {
            "name": "report_output",
            "arguments": {"text": text},
        })
        if result.get("isError") is not False or result.get("content") != [
            {"type": "text", "text": "{}"}
        ]:
            raise ProtocolError


def walk(envelope):
    input_format = envelope.get("input-format", "jsonl")
    otlp_map = envelope.get("otlp-map", "")
    report_version = envelope.get("report-version", 2)
    min_latency_ms = envelope.get("min-latency-ms", 5)
    rank_by = envelope.get("rank-by", "")
    profile_pair = envelope.get("profile-pair", "")
    normalize = envelope.get("normalize", False)
    timeline = envelope.get("timeline", False)
    shards = envelope.get("shards", False)
    if type(shards) is not bool or (shards and report_version != 2):
        raise InvalidInput("--shards requires version 2 inputs")
    doctor = envelope.get("doctor", False)
    graph = envelope.get("graph", False)
    graph_case = envelope.get("graph-case", "")
    if input_format not in ("jsonl", "otlp-json"):
        raise InvalidInput("--input-format must be jsonl or otlp-json")
    if not isinstance(otlp_map, str) or (otlp_map and input_format != "otlp-json"):
        raise InvalidInput("--otlp-map requires a file path and --input-format otlp-json")
    if type(report_version) is not int or report_version not in (1, 2):
        raise InvalidInput("--report-version must be 1 or 2")
    if type(min_latency_ms) is not int or min_latency_ms < 0:
        raise InvalidInput("--min-latency-ms must be a nonnegative integer")
    if not isinstance(profile_pair, str):
        raise InvalidInput("--profile-pair must be a file path")
    if type(timeline) is not bool:
        raise InvalidInput("--timeline must be boolean")
    if type(doctor) is not bool:
        raise InvalidInput("--doctor must be boolean")
    if type(normalize) is not bool:
        raise InvalidInput("--normalize must be boolean")
    if type(graph) is not bool or not isinstance(graph_case, str):
        raise InvalidInput("invalid --graph or --graph-case value")
    if not isinstance(rank_by, str) or (rank_by and rank_by not in RANK_METRICS):
        raise InvalidInput("--rank-by must be one of " + ", ".join(RANK_METRICS))
    if rank_by and (doctor or normalize or graph or report_version != 2):
        raise InvalidInput("--rank-by requires a version 2 JSON comparison")
    if graph and (normalize or report_version != 2):
        raise InvalidInput("--graph requires a comparison using report version 2")
    if graph_case:
        if not graph:
            raise InvalidInput("--graph-case requires --graph")
        identifier("case", graph_case)
    if any(not isinstance(envelope.get(arm, ""), str) for arm in ARMS):
        raise InvalidInput("--base and --head must be file paths")
    base, head = (envelope.get(arm, "") for arm in ARMS)
    policy = envelope.get("policy", "")
    if not isinstance(policy, str) or (policy and (
            doctor or normalize or timeline or graph or report_version != 2)):
        raise InvalidInput("--policy requires a version 2 comparison or --runs")
    limits = policy_limits(load_json(read_file(policy))) if policy else None
    runs = envelope.get("runs", "")
    if not isinstance(runs, str):
        raise InvalidInput("--runs requires a manifest path")
    history = envelope.get("history", False)
    if type(history) is not bool or (history and (not runs or not limits)):
        raise InvalidInput("--history requires --runs and --policy")
    outcomes = envelope.get("outcomes", "")
    diagnosis = envelope.get("diagnose", False)
    if not isinstance(outcomes, str) or type(diagnosis) is not bool:
        raise InvalidInput("expected --outcomes path or --diagnose flag")
    if (outcomes or diagnosis) and (
            runs or doctor or normalize or timeline or graph or report_version != 2):
        raise InvalidInput("--outcomes and --diagnose require a version 2 JSON comparison")
    if runs:
        if (input_format != "jsonl" or report_version != 2 or base or head or shards
                or doctor or normalize or timeline or graph or profile_pair or rank_by):
            raise InvalidInput("--runs requires a standalone normalized JSONL manifest")
        report = run_comparison(runs)
        if limits:
            report["policy"] = evaluate_policy(report, limits)
        if history:
            report["history"] = regression_history(report["policy"]["evaluations"])
        return report
    mapping = read_otlp_map(otlp_map) if otlp_map else DEFAULT_OTLP_MAP

    selected = 0

    def read(path):
        nonlocal selected
        parts = input_parts(path, shards)
        if input_format == "jsonl":
            events = (row for data in parts for row in read_jsonl(data))
        else:
            events = read_otlp(parts, mapping)
        for row in events:
            if shards:
                selected += 1
                if selected > MAX_ROWS:
                    raise InvalidInput("shard row limit is 5000 before deduplication")
            yield row

    if timeline:
        if (input_format != "otlp-json" or report_version != 2 or not base
                or doctor or normalize or graph or profile_pair or rank_by):
            raise InvalidInput("--timeline requires --input-format otlp-json and --base, "
                               "optionally --head and --otlp-map, without other output modes")
        sources = ((arm, read(path)) for arm, path in zip(ARMS, (base, head)) if path)
        return attempt_timeline(validate_rows(sources, report_version, timeline=True, shards=shards))
    if doctor:
        if not base or normalize or graph or profile_pair or report_version != 2:
            raise InvalidInput("--doctor requires --base and cannot be combined with "
                               "--normalize, --graph, --profile-pair, or report version 1")
        return inspect_sources(
            ((arm, read(path)) for arm, path in zip(ARMS, (base, head)) if path), shards=shards
        )
    if normalize:
        if input_format != "otlp-json" or report_version != 2 or not base or head or profile_pair:
            raise InvalidInput("--normalize requires --input-format otlp-json, --base and report version 2"
                               " without --head or --profile-pair")
        return {"schema_version": 2, "rows": [
            row for _, row in validate_rows((("base", read(base)),), report_version, shards=shards)
        ]}
    if report_version == 1 and (input_format != "jsonl" or profile_pair):
        raise InvalidInput("--report-version 1 requires JSONL without --profile-pair")
    if not base or not head:
        raise InvalidInput("supply both --base and --head input paths")
    sources = ((arm, read(path)) for arm, path in zip(ARMS, (base, head)))
    rows = validate_rows(sources, report_version, shards=shards)
    if diagnosis:
        rows = list(rows)
    report = compare(rows, report_version, min_latency_ms * 10**6)
    if limits:
        report["policy"] = evaluate_policy(report, limits)
    if rank_by:
        report["ranking"] = rank_increases(report["groups"], rank_by)
    if profile_pair:
        attach_profiles(report, profile_pair)
    if outcomes:
        report["outcomes"] = compare_outcomes(report["groups"], load_json(read_file(outcomes)))
    if diagnosis:
        report["diagnosis"] = diagnose(report, rows)
    return graph_cypher(report, graph_case) if graph else report


def main():
    try:
        client = Client()
        client.report(walk(client.start()))
    except InvalidInput as error:
        print(f"invalid trace metadata: {error}", file=sys.stderr)
        return 2
    except (OSError, ValueError, RecursionError, ProtocolError):
        print("trace lineage: Relate MCP session failed", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

# The license text is included here because Relate installs only two files.
#                                  Apache License
#                            Version 2.0, January 2004
#                         http://www.apache.org/licenses/
#
#    TERMS AND CONDITIONS FOR USE, REPRODUCTION, AND DISTRIBUTION
#
#    1. Definitions.
#
#       "License" shall mean the terms and conditions for use, reproduction,
#       and distribution as defined by Sections 1 through 9 of this document.
#
#       "Licensor" shall mean the copyright owner or entity authorized by
#       the copyright owner that is granting the License.
#
#       "Legal Entity" shall mean the union of the acting entity and all
#       other entities that control, are controlled by, or are under common
#       control with that entity. For the purposes of this definition,
#       "control" means (i) the power, direct or indirect, to cause the
#       direction or management of such entity, whether by contract or
#       otherwise, or (ii) ownership of fifty percent (50%) or more of the
#       outstanding shares, or (iii) beneficial ownership of such entity.
#
#       "You" (or "Your") shall mean an individual or Legal Entity
#       exercising permissions granted by this License.
#
#       "Source" form shall mean the preferred form for making modifications,
#       including but not limited to software source code, documentation
#       source, and configuration files.
#
#       "Object" form shall mean any form resulting from mechanical
#       transformation or translation of a Source form, including but
#       not limited to compiled object code, generated documentation,
#       and conversions to other media types.
#
#       "Work" shall mean the work of authorship, whether in Source or
#       Object form, made available under the License, as indicated by a
#       copyright notice that is included in or attached to the work
#       (an example is provided in the Appendix below).
#
#       "Derivative Works" shall mean any work, whether in Source or Object
#       form, that is based on (or derived from) the Work and for which the
#       editorial revisions, annotations, elaborations, or other modifications
#       represent, as a whole, an original work of authorship. For the purposes
#       of this License, Derivative Works shall not include works that remain
#       separable from, or merely link (or bind by name) to the interfaces of,
#       the Work and Derivative Works thereof.
#
#       "Contribution" shall mean any work of authorship, including
#       the original version of the Work and any modifications or additions
#       to that Work or Derivative Works thereof, that is intentionally
#       submitted to Licensor for inclusion in the Work by the copyright owner
#       or by an individual or Legal Entity authorized to submit on behalf of
#       the copyright owner. For the purposes of this definition, "submitted"
#       means any form of electronic, verbal, or written communication sent
#       to the Licensor or its representatives, including but not limited to
#       communication on electronic mailing lists, source code control systems,
#       and issue tracking systems that are managed by, or on behalf of, the
#       Licensor for the purpose of discussing and improving the Work, but
#       excluding communication that is conspicuously marked or otherwise
#       designated in writing by the copyright owner as "Not a Contribution."
#
#       "Contributor" shall mean Licensor and any individual or Legal Entity
#       on behalf of whom a Contribution has been received by Licensor and
#       subsequently incorporated within the Work.
#
#    2. Grant of Copyright License. Subject to the terms and conditions of
#       this License, each Contributor hereby grants to You a perpetual,
#       worldwide, non-exclusive, no-charge, royalty-free, irrevocable
#       copyright license to reproduce, prepare Derivative Works of,
#       publicly display, publicly perform, sublicense, and distribute the
#       Work and such Derivative Works in Source or Object form.
#
#    3. Grant of Patent License. Subject to the terms and conditions of
#       this License, each Contributor hereby grants to You a perpetual,
#       worldwide, non-exclusive, no-charge, royalty-free, irrevocable
#       (except as stated in this section) patent license to make, have made,
#       use, offer to sell, sell, import, and otherwise transfer the Work,
#       where such license applies only to those patent claims licensable
#       by such Contributor that are necessarily infringed by their
#       Contribution(s) alone or by combination of their Contribution(s)
#       with the Work to which such Contribution(s) was submitted. If You
#       institute patent litigation against any entity (including a
#       cross-claim or counterclaim in a lawsuit) alleging that the Work
#       or a Contribution incorporated within the Work constitutes direct
#       or contributory patent infringement, then any patent licenses
#       granted to You under this License for that Work shall terminate
#       as of the date such litigation is filed.
#
#    4. Redistribution. You may reproduce and distribute copies of the
#       Work or Derivative Works thereof in any medium, with or without
#       modifications, and in Source or Object form, provided that You
#       meet the following conditions:
#
#       (a) You must give any other recipients of the Work or Derivative
#           Works a copy of this License; and
#
#       (b) You must cause any modified files to carry prominent notices
#           stating that You changed the files; and
#
#       (c) You must retain, in the Source form of any Derivative Works
#           that You distribute, all copyright, patent, trademark, and
#           attribution notices from the Source form of the Work,
#           excluding those notices that do not pertain to any part of
#           the Derivative Works; and
#
#       (d) If the Work includes a "NOTICE" text file as part of its
#           distribution, then any Derivative Works that You distribute must
#           include a readable copy of the attribution notices contained
#           within such NOTICE file, excluding those notices that do not
#           pertain to any part of the Derivative Works, in at least one
#           of the following places: within a NOTICE text file distributed
#           as part of the Derivative Works; within the Source form or
#           documentation, if provided along with the Derivative Works; or,
#           within a display generated by the Derivative Works, if and
#           wherever such third-party notices normally appear. The contents
#           of the NOTICE file are for informational purposes only and
#           do not modify the License. You may add Your own attribution
#           notices within Derivative Works that You distribute, alongside
#           or as an addendum to the NOTICE text from the Work, provided
#           that such additional attribution notices cannot be construed
#           as modifying the License.
#
#       You may add Your own copyright statement to Your modifications and
#       may provide additional or different license terms and conditions
#       for use, reproduction, or distribution of Your modifications, or
#       for any such Derivative Works as a whole, provided Your use,
#       reproduction, and distribution of the Work otherwise complies with
#       the conditions stated in this License.
#
#    5. Submission of Contributions. Unless You explicitly state otherwise,
#       any Contribution intentionally submitted for inclusion in the Work
#       by You to the Licensor shall be under the terms and conditions of
#       this License, without any additional terms or conditions.
#       Notwithstanding the above, nothing herein shall supersede or modify
#       the terms of any separate license agreement you may have executed
#       with Licensor regarding such Contributions.
#
#    6. Trademarks. This License does not grant permission to use the trade
#       names, trademarks, service marks, or product names of the Licensor,
#       except as required for reasonable and customary use in describing the
#       origin of the Work and reproducing the content of the NOTICE file.
#
#    7. Disclaimer of Warranty. Unless required by applicable law or
#       agreed to in writing, Licensor provides the Work (and each
#       Contributor provides its Contributions) on an "AS IS" BASIS,
#       WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or
#       implied, including, without limitation, any warranties or conditions
#       of TITLE, NON-INFRINGEMENT, MERCHANTABILITY, or FITNESS FOR A
#       PARTICULAR PURPOSE. You are solely responsible for determining the
#       appropriateness of using or redistributing the Work and assume any
#       risks associated with Your exercise of permissions under this License.
#
#    8. Limitation of Liability. In no event and under no legal theory,
#       whether in tort (including negligence), contract, or otherwise,
#       unless required by applicable law (such as deliberate and grossly
#       negligent acts) or agreed to in writing, shall any Contributor be
#       liable to You for damages, including any direct, indirect, special,
#       incidental, or consequential damages of any character arising as a
#       result of this License or out of the use or inability to use the
#       Work (including but not limited to damages for loss of goodwill,
#       work stoppage, computer failure or malfunction, or any and all
#       other commercial damages or losses), even if such Contributor
#       has been advised of the possibility of such damages.
#
#    9. Accepting Warranty or Additional Liability. While redistributing
#       the Work or Derivative Works thereof, You may choose to offer,
#       and charge a fee for, acceptance of support, warranty, indemnity,
#       or other liability obligations and/or rights consistent with this
#       License. However, in accepting such obligations, You may act only
#       on Your own behalf and on Your sole responsibility, not on behalf
#       of any other Contributor, and only if You agree to indemnify,
#       defend, and hold each Contributor harmless for any liability
#       incurred by, or claims asserted against, such Contributor by reason
#       of your accepting any such warranty or additional liability.
#
#    END OF TERMS AND CONDITIONS
#
#    APPENDIX: How to apply the Apache License to your work.
#
#       To apply the Apache License to your work, attach the following
#       boilerplate notice, with the fields enclosed by brackets "[]"
#       replaced with your own identifying information. (Don't include
#       the brackets!)  The text should be enclosed in the appropriate
#       comment syntax for the file format. We also recommend that a
#       file or class name and description of purpose be included on the
#       same "printed page" as the copyright notice for easier
#       identification within third-party archives.
#
#    Copyright 2026 Neo4j, Inc.
#
#    Licensed under the Apache License, Version 2.0 (the "License");
#    you may not use this file except in compliance with the License.
#    You may obtain a copy of the License at
#
#        http://www.apache.org/licenses/LICENSE-2.0
#
#    Unless required by applicable law or agreed to in writing, software
#    distributed under the License is distributed on an "AS IS" BASIS,
#    WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#    See the License for the specific language governing permissions and
#    limitations under the License.
