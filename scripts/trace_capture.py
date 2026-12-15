"""Collector-free OTLP file capture for a single synchronous run.

Use stable, non-sensitive labels, never arguments, statements or results.
One writer per new path. A run is saved on context exit, including on error.
Elapsed time covers the caller's block; supply engine measurements separately.
"""

import json
import os
import re
import secrets
import time
from contextlib import contextmanager


# Two maximally populated runs must fit the extension's 5,000 attempts
# combined and 4 MiB per file (compact JSON, bounded ASCII fields).
MAX_ATTEMPTS = 2500
_CACHE = ("miss", "hit-raw-fastpath", "hit-template", "replan", "bypassed")


def _label(field, value):
    pattern = r"[a-z0-9_.-]{1,64}" if field == "query_shape" else r"[A-Za-z0-9_.-]{1,64}"
    if type(value) is not str or not re.fullmatch(pattern, value):
        raise ValueError(f"invalid {field} label")
    return value


def _id(size):
    return format(1 + secrets.randbelow(16**size - 1), f"0{size}x")


class _Measurements:
    def __init__(self):
        self._values = {}

    def measure(self, *, db_reads=None, parse_ns=None, plan_ns=None, execute_ns=None,
                plan_cache=None):
        """Record measured fields only. Zero is measured; None is unknown."""
        fields = {}
        for key, value in (("db_reads", db_reads), ("parse_ns", parse_ns),
                           ("plan_ns", plan_ns), ("execute_ns", execute_ns)):
            if value is not None:
                limit = 10**12 if key == "db_reads" else 2**63 - 1
                if type(value) is not int or not 0 <= value <= limit:
                    raise ValueError(f"invalid {key} counter")
                fields[key] = value
        if plan_cache is not None:
            if type(plan_cache) is not str or plan_cache not in _CACHE:
                raise ValueError("invalid plan_cache")
            fields["plan_cache"] = plan_cache
        self._values.update(fields)


class _Case:
    def __init__(self, run, label):
        self._run = run
        self._label = label
        self._trace_id = _id(32)
        self._slots = {}
        self._ordinals = set()

    @property
    def trace_id(self):
        return self._trace_id

    @contextmanager
    def attempt(self, *, tool_call, query_shape, attempt, call_slot=None):
        """Time one DB attempt. Let failures escape this block before retrying."""
        if self._run is None or self._run._closed:
            raise RuntimeError("case is closed")
        fields = {"role": "db.attempt", "case": self._label,
                  "tool_call": _label("tool_call", tool_call),
                  "query_shape": _label("query_shape", query_shape)}
        if call_slot is not None:
            fields["call_slot"] = _label("call_slot", call_slot)
        if type(attempt) is not int or not 1 <= attempt <= 10**12:
            raise ValueError("invalid attempt number")
        fields["attempt"] = attempt
        ordinal = tool_call, call_slot, attempt
        if ordinal in self._ordinals:
            raise ValueError("duplicate attempt number for this call")
        if self._run._count >= MAX_ATTEMPTS:
            raise ValueError("attempt limit exceeded")
        slotted = call_slot is not None
        if self._slots.setdefault(tool_call, slotted) != slotted:
            raise ValueError("inconsistent call slots for this tool")
        self._ordinals.add(ordinal)
        self._run._count += 1

        measurements = _Measurements()
        code = 2
        start = time.monotonic_ns()
        try:
            yield measurements
            code = 1
        finally:
            end = time.monotonic_ns()
            fields.update(measurements._values)
            attributes = [
                {"key": "trace_lineage." + key,
                 "value": {"intValue": str(value)} if type(value) is int else {"stringValue": value}}
                for key, value in fields.items()
            ]
            self._run._spans.append({
                "name": "db.attempt", "traceId": self.trace_id, "spanId": _id(16),
                "startTimeUnixNano": str(self._run._epoch + start),
                "endTimeUnixNano": str(self._run._epoch + end),
                "status": {"code": code}, "attributes": attributes,
            })


class _Run:
    def __init__(self):
        self._epoch = time.time_ns() - time.monotonic_ns()
        self._spans = []
        self._count = 0
        self._closed = False
        self._cases = set()

    @contextmanager
    def case(self, label):
        """Group the calls for one unique case under a fresh trace ID."""
        if self._closed:
            raise RuntimeError("capture is closed")
        label = _label("case", label)
        if label in self._cases:
            raise ValueError("duplicate case")
        if len(self._cases) >= MAX_ATTEMPTS:
            raise ValueError("case limit exceeded")
        self._cases.add(label)
        case = _Case(self, label)
        try:
            yield case
        finally:
            case._run = None


@contextmanager
def capture(path):
    """Create a private OTLP JSON file; refuse existing files and symlinks."""
    with open(os.fspath(path), "x", encoding="ascii",
              opener=lambda name, flags: os.open(name, flags, 0o600)) as output:
        run = _Run()
        try:
            yield run
        finally:
            run._closed = True
            scope = {"scope": {"name": "trace-lineage.capture"}, "spans": run._spans}
            envelope = {"resourceSpans": [{"resource": {}, "scopeSpans": [scope]}]}
            json.dump(envelope, output, separators=(",", ":"))
            output.write("\n")
