#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Neo4j, Inc.
# Modified from Relate's examples/trace-lineage/trace_lineage.py (7cbb31ca).
# The stdio client adapts Relate's generated Python glue (e218cca7).
"""Compare sanitized query attempts as a Relate command extension."""

import io
import json
import os
import re
import stat
import sys

PROTOCOL_VERSION = "2025-06-18"
NAME = "trace-lineage"
VERSION = "0.1.0"
ARMS = ("base", "head")
MAX_INPUT_BYTES = 4 * 1024**2
MAX_ROWS = 5000
MAX_COUNTER = 10**12
IDENTIFIERS = {
    "case": r"[A-Za-z0-9_.-]{1,64}",
    "tool_call": r"[A-Za-z0-9_.-]{1,64}",
    "query_shape": r"[a-z0-9_.-]{1,64}",
    "trace_id": r"[a-f0-9]{32}",
    "span_id": r"[a-f0-9]{16}",
}
GROUP_KEY = ("case_id", "tool_call", "query_shape")


class InvalidInput(Exception):
    pass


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


def read_jsonl(path):
    try:
        with open(path, "rb", opener=open_nonblocking) as source:
            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                raise InvalidInput("expected a regular input file")
            data = source.read(MAX_INPUT_BYTES + 1)
    except (OSError, OverflowError, ValueError):
        raise InvalidInput("could not read input file") from None
    if len(data) > MAX_INPUT_BYTES:
        raise InvalidInput(f"file size limit is {MAX_INPUT_BYTES} bytes")
    for line in io.BytesIO(data):
        try:
            yield json.loads(line.decode("utf-8"), object_pairs_hook=unique_object,
                             parse_constant=invalid_constant)
        except (InvalidInput, ValueError, RecursionError):
            raise InvalidInput("expected valid UTF-8 JSON with unique object keys") from None


def validate_rows(sources):
    count, spans, ordinals = 0, set(), set()
    trace_roots, root_traces = {}, {}
    for arm, events in sources:
        for event in events:
            count += 1
            if count > MAX_ROWS:
                raise InvalidInput(f"row limit is {MAX_ROWS} total")
            if not isinstance(event, dict):
                raise InvalidInput("expected a JSON object per row")
            if event.get("arm", arm) != arm:
                raise InvalidInput("row arm conflicts with input flag")
            row = {}
            for key, pattern in IDENTIFIERS.items():
                value = event.get(key)
                if not isinstance(value, str) or not re.fullmatch(pattern, value):
                    raise InvalidInput(f"invalid {key} identifier")
                row[key] = value
            trace_id, span_id = row["trace_id"], row["span_id"]
            if trace_id == "0" * 32 or span_id == "0" * 16:
                raise InvalidInput("zero trace or span ID")
            attempt, reads = event.get("attempt"), event.get("db_reads")
            if type(attempt) is not int or not 1 <= attempt <= MAX_COUNTER:
                raise InvalidInput("invalid attempt counter")
            if reads is not None and (type(reads) is not int or not 0 <= reads <= MAX_COUNTER):
                raise InvalidInput("invalid db_reads counter")

            span = trace_id, span_id
            ordinal = trace_id, row["tool_call"], attempt
            root = arm, row["case"]
            if span in spans or ordinal in ordinals:
                raise InvalidInput("duplicate span or attempt ordinal")
            if (trace_roots.setdefault(trace_id, root) != root
                    or root_traces.setdefault(root, trace_id) != trace_id):
                raise InvalidInput("expected one distinct trace per arm and case")
            spans.add(span)
            ordinals.add(ordinal)
            yield arm, row, reads


def compare(rows):
    groups, calls = {}, {arm: set() for arm in ARMS}
    for arm, row, reads in rows:
        key = row["case"], row["tool_call"], row["query_shape"]
        sides = groups.setdefault(key, {})
        side = sides.setdefault(arm, {"trace_id": row["trace_id"], "attempts": 0, "db_reads": 0})
        side["attempts"] += 1
        if reads is None:
            side["db_reads"] = None
        elif side["db_reads"] is not None:
            side["db_reads"] += reads
        calls[arm].add(key[:2])

    cases = {arm: {case for case, _ in calls[arm]} for arm in ARMS}
    missing_cases = {
        "base": sorted(cases["head"] - cases["base"]),
        "head": sorted(cases["base"] - cases["head"]),
    }
    comparisons = []
    for key, sides in sorted(groups.items()):
        base, head = (sides.get(arm) for arm in ARMS)
        attempt_delta = db_reads_delta = None
        shape_changed = False
        if base is not None and head is not None:
            status = "paired"
            attempt_delta = head["attempts"] - base["attempts"]
            if base["db_reads"] is not None and head["db_reads"] is not None:
                db_reads_delta = head["db_reads"] - base["db_reads"]
        else:
            present, missing = ARMS if base is not None else ARMS[::-1]
            status = f"{present}_only"
            shape_changed = key[:2] in calls[missing]
        comparisons.append({
            **dict(zip(GROUP_KEY, key)), "status": status, "shape_changed": shape_changed,
            "base": base, "head": head, "attempt_delta": attempt_delta,
            "db_reads_delta": db_reads_delta,
            "regression": db_reads_delta is not None and db_reads_delta > 0 and attempt_delta > 0,
        })
    return {"missing_cases": missing_cases, "groups": comparisons}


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
        result = self.request("tools/call", {
            "name": "report_output",
            "arguments": {"text": json.dumps(report, separators=(",", ":"))},
        })
        if result.get("isError") is not False or result.get("content") != [
            {"type": "text", "text": "{}"}
        ]:
            raise ProtocolError


def walk(envelope):
    if any(not isinstance(envelope.get(arm), str) or not envelope[arm] for arm in ARMS):
        raise InvalidInput("supply both --base and --head JSONL paths")
    sources = ((arm, read_jsonl(envelope[arm])) for arm in ARMS)
    return compare(validate_rows(sources))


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
