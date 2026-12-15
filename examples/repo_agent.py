"""Run a local model against the tracked files in this checkout, with and without a SQLite index."""

import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.trace_capture import capture


QUESTIONS = {
    "tests": "How many tracked Python files are under tests/?",
    "scripts": "How many tracked Python files are under scripts/?",
}
QUERY = "SELECT count(*) FROM files WHERE folder = ? AND python = 1"


def local_model(path):
    from mlx_lm import load, stream_generate
    model, tokenizer = load(str(path), tokenizer_config={"trust_remote_code": False})

    def ask(question):
        prompt = tokenizer.apply_chat_template(
            [{"role": "user", "content": question}], add_generation_prompt=True,
            tokenize=False, enable_thinking=False)
        text = ""
        for part in stream_generate(model, tokenizer, prompt=prompt, max_tokens=32):
            text += part.text
        return text.strip(), part.prompt_tokens, part.generation_tokens

    return ask


def answer(ask, db, case, label, expected):
    question = QUESTIONS[label]
    choice, inputs, outputs = ask(
        "Choose a folder counting tool: tests or scripts. Reply with exactly one word. " + question)
    if choice not in QUESTIONS:
        raise ValueError("model did not select a supported tool")
    with case.attempt(tool_call="count", query_shape="files.by_folder", attempt=1):
        count, = db.execute(QUERY, (choice,)).fetchone()
    result, more_inputs, more_outputs = ask(
        f"{question} The {choice} tool returned {count}. Reply with the integer only.")
    correct = choice == label and count == expected and result == str(expected)
    return {"case": label, "trace_id": case.trace_id,
            "input_tokens": inputs + more_inputs, "output_tokens": outputs + more_outputs,
            "quality_bps": 10000 if correct else 0}, choice


def save(path, data):
    with open(path, "x", encoding="utf-8",
              opener=lambda name, flags: os.open(name, flags, 0o600)) as output:
        json.dump(data, output, indent=2)
        output.write("\n")


def run(ask, out):
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    files = subprocess.check_output(
        ["git", "ls-tree", "-rz", "--name-only", revision], cwd=ROOT).split(b"\0")[:-1]
    rows = [(name.split(b"/", 1)[0].decode("ascii", "replace"), name.endswith(b".py"))
            for name in files]
    outcomes = {"quality_metric": "tool_and_answer_exact"}
    pairs = {label: {"engine": "sqlite", "case": label, "tool_call": "count",
                     "query_shape": "files.by_folder"} for label in QUESTIONS}
    choices = {}
    for arm in ("base", "head"):
        outcomes[arm] = []
        choices[arm] = {}
        with closing(sqlite3.connect(":memory:")) as db, capture(out / f"{arm}.json") as run:
            db.execute("CREATE TABLE files(folder TEXT, python INTEGER)")
            db.executemany("INSERT INTO files VALUES (?, ?)", rows)
            if arm == "base":
                db.execute("CREATE INDEX by_folder ON files(folder, python)")
            for label in QUESTIONS:
                expected = sum(name.startswith(label.encode() + b"/") and name.endswith(b".py")
                               for name in files)
                with run.case(label) as case:
                    usage, choice = answer(ask, db, case, label, expected)
                outcomes[arm].append(usage)
                choices[arm][label] = choice
                plan = db.execute("EXPLAIN QUERY PLAN " + QUERY, (choice,)).fetchall()
                pairs[label][arm] = f"{label}-{arm}.json"
                save(out / pairs[label][arm], plan)
    save(out / "outcomes.json", outcomes)
    # Do not pair plan replays for different tool arguments.
    comparable = [pair for label, pair in pairs.items()
                  if choices["base"][label] == choices["head"][label]]
    if comparable:
        save(out / "profile-pair.json", comparable[0] if len(comparable) == 1 else {"pairs": comparable})
    return {"revision": revision, "files": len(files), "comparable_plans": len(comparable),
            "choices": choices, "exact_answers": {
                arm: sum(row["quality_bps"] == 10000 for row in outcomes[arm])
                for arm in ("base", "head")}}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-dir", required=True, type=Path, help="existing local MLX model directory")
    parser.add_argument("--out", required=True, type=Path, help="new private output directory")
    args = parser.parse_args()
    if not args.model_dir.is_dir():
        parser.error("expected a local model directory")
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    try:
        args.out.mkdir(mode=0o700)
        print(json.dumps(run(local_model(args.model_dir.resolve()), args.out), indent=2))
    except FileExistsError:
        parser.error("choose a new output directory")
    except ImportError as error:
        parser.error(f"check the optional mlx-lm environment: {error}")
    except ValueError:
        parser.error("invalid local model or tool selection")
