#!/bin/sh
set -eu
cd "$(dirname "$0")"
version=$(python3 -c 'import json; print(json.load(open("package/extension.json"))["version"])')
mkdir -p dist
for os in darwin linux; do
    for arch in amd64 arm64; do
        asset="dist/trace-lineage-$version-$os-$arch.tar.gz"
        COPYFILE_DISABLE=1 tar --format=ustar -czf "$asset" -C package extension.json trace-lineage.py
        printf '%s\n' "$asset"
    done
done

skill_asset="dist/relate-trace-lineage-skill-$version.tar.gz"
COPYFILE_DISABLE=1 tar --format=ustar -czf "$skill_asset" LICENSE -C skills relate-trace-lineage
printf '%s\n' "$skill_asset"

tools_asset="dist/trace-lineage-tools-$version.tar.gz"
COPYFILE_DISABLE=1 tar --format=ustar -czf "$tools_asset" LICENSE README.md \
    package/extension.json package/trace-lineage.py viewer/index.html viewer/overview.png \
    scripts/check_policy.py scripts/trace_capture.py scripts/large_compare.py \
    examples/tool_agent.py examples/repo_agent.py examples/playground/lineage.cypher examples/playground/lineage.png \
    skills/relate-trace-lineage/SKILL.md skills/relate-trace-lineage/references/tools.md \
    tests/fixtures/outcomes.json tests/fixtures/synthetic-base.jsonl tests/fixtures/synthetic-head.jsonl \
    tests/fixtures/v02/otel-base.json tests/fixtures/v02/otel-head.json \
    tests/fixtures/v02/profile-base.json tests/fixtures/v02/profile-head.json tests/fixtures/v02/profile-pair.json
printf '%s\n' "$tools_asset"
