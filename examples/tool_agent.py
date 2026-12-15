"""Quote synthetic carts with a scripted policy and a real temporary Relate DB.

Run from this checkout: python3 examples/tool_agent.py --relate /path/to/relate --out demo
This is not a production or LLM trace. Span time includes CLI startup, database
open and JSON handling. PROFILE replays are separate from the timed calls.
"""

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.trace_capture import capture


SEED = """CREATE (:Cart {id:1, subtotal:30, zone:7}), (:Cart {id:2, subtotal:65, zone:9}),
                 (:Cart {id:3, subtotal:22, zone:9}),
                 (:Rate {zone:7, fee:5}), (:Rate {zone:9, fee:8})"""
CART = "MATCH (c:Cart) WHERE c.id = $id RETURN c.subtotal AS subtotal, c.zone AS zone"
RATE = "MATCH (r:Rate) WHERE r.zone = $zone RETURN r.fee AS fee"
SHIPPING = dict(tool_call="lookup", call_slot="shipping", query_shape="rate.by_zone")
CASES = {"standard": 1, "free": 2, "remote": 3}
EXPECTED = {"standard": 35, "free": 65, "remote": 30}


class MissingZone(Exception):
    pass


class Relate:
    def __init__(self, binary, scratch):
        self.binary = binary
        self.scratch = scratch
        self.env = {"PATH": os.environ.get("PATH", os.defpath), "HOME": scratch,
                    "XDG_CONFIG_HOME": scratch, "DO_NOT_TRACK": "1"}

    def cli(self, *args):
        result = subprocess.run([self.binary, *args], cwd=self.scratch, env=self.env,
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=45)
        if result.returncode:
            if result.returncode == 6 and b"ParameterMissing" in result.stdout:
                raise MissingZone
            raise RuntimeError(f"Relate exited {result.returncode}")
        return result.stdout

    def query(self, statement, *binding):
        reply = json.loads(self.cli("query", "--database", "store", "--mode", "envelope",
                                    "--read-only", *binding, statement))
        if "error" in reply or reply.get("truncated") or len(reply["rows"]) != 1:
            raise RuntimeError("expected a single successful result")
        return reply


def lookup(db, case, labels, statement, *binding, attempt=1):
    with case.attempt(**labels, attempt=attempt) as span:
        result = db.query(statement, *binding)
        timings = result.get("timings", {})
        phases = {phase + "_ns": round(timings[phase + "_ms"] * 1_000_000)
                  for phase in ("parse", "plan", "execute") if phase + "_ms" in timings}
        span.measure(plan_cache=result.get("planCache"), **phases)
        return result["rows"][0]


def quote(db, case, cart_id, *, omit_zone=False):
    cart = lookup(db, case, dict(tool_call="lookup", call_slot="cart", query_shape="cart.by_id"),
                  CART, "--param", f"id={cart_id}")
    if cart["subtotal"] >= 50:
        return cart["subtotal"]
    binding = ("--param", f"zone={cart['zone']}")
    try:
        rate = lookup(db, case, SHIPPING, RATE, *(() if omit_zone else binding))
    except MissingZone:
        if not omit_zone:
            raise
        rate = lookup(db, case, SHIPPING, RATE, *binding, attempt=2)
    return cart["subtotal"] + rate["fee"]


def plan_only(node):
    """Discard rows, identifiers, query strings, details and notifications."""
    operator = node["operatorType"]
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", operator):
        raise ValueError("unexpected PROFILE operator")
    args = {key: node["args"][key] for key in ("Rows", "DbHits", "TimeNs")
            if key in node.get("args", {})}
    if any(type(value) is not int or not 0 <= value < 2**64 for value in args.values()):
        raise ValueError("unexpected PROFILE measurement")
    return {"operatorType": operator, "args": args,
            "children": [plan_only(child) for child in node.get("children", [])]}


def save(path, value):
    with open(path, "x", opener=lambda name, flags: os.open(name, flags, 0o600)) as out:
        json.dump(value, out, indent=2)
        out.write("\n")


def demo(db, out):
    db.cli("query", "--database", "store", SEED)
    pair = {"case": "standard", **SHIPPING}
    totals = {}
    for arm in ("base", "head"):
        totals[arm] = {}
        with capture(out / f"{arm}.json") as run:
            for label, cart_id in CASES.items():
                with run.case(label) as case:
                    totals[arm][label] = quote(db, case, cart_id,
                                               omit_zone=arm == "head" and label == "standard")
        if totals[arm] != EXPECTED:
            raise RuntimeError("unexpected cart totals")
        replay = db.query("PROFILE " + RATE, "--param", "zone=7")
        if replay["rows"] != [{"fee": 5}]:
            raise RuntimeError("unexpected replay result")
        pair[arm] = f"profile-{arm}.json"
        save(out / pair[arm], {"plan": plan_only(replay["plan"])})
    save(out / "profile-pair.json", pair)

    db.cli("extension", "install", "trace-lineage", "--from", ROOT / "package")
    report = json.loads(db.cli("run", "trace-lineage", "--database", ":memory:",
                               "--input-format", "otlp-json", "--diagnose", "--base", out / "base.json",
                               "--head", out / "head.json", "--profile-pair", out / "profile-pair.json"))
    group, = [g for g in report["groups"]
              if g["case_id"] == pair["case"] and g["call_slot"] == pair["call_slot"]]
    if (not {"attempts_up", "failures_up"}.issubset(group["signals"])
            or group["deltas"]["attempts"] != 1 or group["deltas"]["failed_attempts"] != 1
            or any(g["status"] != "paired" for g in report["groups"])):
        raise RuntimeError("unexpected retry evidence")
    save(out / "report.json", report)
    return {"report": "report.json", "policy": "scripted, no LLM", "database": "temporary Relate",
            "duration_ns": "client elapsed including CLI", "verified_totals": totals,
            "retry_case": pair["case"], "signals": group["signals"],
            "replay_same_tree": report["profile"]["tree_diff"]["same_tree"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--relate", default="relate", help="local Relate CLI path")
    parser.add_argument("--out", required=True, type=Path, help="new output directory")
    args = parser.parse_args()
    binary = shutil.which(args.relate)
    if not binary:
        parser.error("Relate executable not found")
    try:
        out = args.out.absolute()
        out.mkdir(mode=0o700)
        with tempfile.TemporaryDirectory(dir=out) as scratch:
            summary = demo(Relate(Path(binary).resolve(), scratch), out)
    except FileExistsError:
        parser.error("choose a new output directory")
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, MissingZone):
        parser.error("could not complete the local Relate example")
    except RuntimeError as error:
        parser.error(str(error))
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
