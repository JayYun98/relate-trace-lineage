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
