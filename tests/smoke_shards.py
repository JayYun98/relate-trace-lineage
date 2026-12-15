"""Synthetic shard checks for the Relate CLI smoke harness."""

import json


def smoke_shards(trace, scratch, fixtures):
    def manifest(folder, names):
        path = folder / "manifest.json"
        path.write_text(json.dumps({"files": names}), encoding="utf-8")
        return path

    def rejected(label, *flags):
        try:
            trace("--shards", *flags)
        except RuntimeError as error:
            assert "invalid trace metadata:" in str(error), str(error)
            return
        raise AssertionError(f"accepted {label}")

    for otlp in (False, True):
        flags = ("--input-format", "otlp-json") if otlp else ()
        single, split = [], []
        for arm in ("base", "head"):
            source = (fixtures / "v02" / f"otel-{arm}.json" if otlp
                      else fixtures / f"synthetic-{arm}.jsonl")
            folder = scratch / f"shards-{source.stem}"
            folder.mkdir(exist_ok=True)
            if otlp:
                export = json.loads(source.read_text())
                scope = export["resourceSpans"][0]["scopeSpans"][0]
                records = scope["spans"]  # The unmarked parent forms an empty selection.
            else:
                records = [json.loads(line) for line in source.read_text().splitlines()]

            def write(name, record):
                if otlp:
                    scope["spans"] = [record]
                (folder / name).write_text(json.dumps(export if otlp else record) + "\n")
                return name

            names = [write(f"{i}{source.suffix}", row) for i, row in enumerate(records)]
            duplicate = write("copy" + source.suffix, records[-1])
            single.extend((f"--{arm}", source))
            split.extend((f"--{arm}", manifest(folder, [*reversed(names), duplicate])))

        def equivalent(mode, count):
            expected = trace(*mode, *flags, *single[:count])
            actual = trace("--shards", *mode, *flags, *split[:count])
            assert actual == expected, (source.suffix, mode, count)

        equivalent((), 4)
        equivalent(("--doctor",), 4)
        if otlp:
            equivalent(("--timeline",), 4)
            equivalent(("--timeline",), 2)
            shifted = records[-1].copy()
            for key in ("startTimeUnixNano", "endTimeUnixNano"):
                shifted[key] = str(int(shifted[key]) + 1)
            write(duplicate, shifted)
            rejected("shifted span", *flags, *split)
            rejected("shifted timeline span", "--timeline", *flags, *split)
        else:
            write(duplicate, dict(records[-1], db_reads=records[-1]["db_reads"] + 1))
            rejected("conflicting JSONL span", *split)
            (scratch / "outside.jsonl").write_bytes(source.read_bytes())
            manifest(folder, ["../outside.jsonl"])
            rejected("manifest path escape", *split)
            (folder / "many").write_text((json.dumps(records[-1]) + "\n") * 5000)
            manifest(folder, ["many"])
            rejected("over-budget retransmissions", *split)
    print("JSONL and OTLP shards match single exports and reject conflicts and escapes")
