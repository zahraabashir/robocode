"""Capture real Silicon/Z3 traffic, then replay two queue-equality obligations.

Run direct_verify.py first. This script consumes its already audited Nagini
input; it does not change the source, annotations, or verification conditions.
Use --reuse-capture to extract/replay an existing successful capture.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time


HERE = Path(__file__).resolve().parent


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def find_after(lines, start, prefix):
    for i in range(start, len(lines)):
        if lines[i].startswith(prefix):
            return i
    raise ValueError(f"Missing log marker after line {start + 1}: {prefix}")


def extract(log, name, anchor, annotated_line, out, z3):
    lines = log.read_text().splitlines(keepends=True)
    start = find_after(lines, 0, anchor)
    # Match the actual equality goal, excluding type/permission/precondition
    # checks that occur while evaluating that same Viper expression.
    goal = find_after(lines, start, "(assert (not (PSeq___eq__ ")
    check = find_after(lines, goal, "(check-sat)")
    if lines[check + 1].strip() != "; unsat":
        raise ValueError(f"Selected {name} check did not return unsat")
    if not lines[goal - 1].startswith("(push)"):
        raise ValueError("Unexpected solver assertion mode")

    # Keep EVERY earlier command: axioms, declarations, assertions, options,
    # earlier checks, and push/pop scopes. Nothing is minimized or invented.
    # Stop before the post-check pop and the subsequent assertion of the goal.
    prefix = "".join(lines[: check + 2])
    replay = out / f"{name}.smt2"
    replay.write_text(prefix + "(exit)\n")
    excerpt = out / f"{name}_goal.txt"
    excerpt.write_text("".join(lines[goal - 1 : check + 2]))
    print(f"\n{name}: {log.name}:{goal + 1} -> annotated.py:{annotated_line}", flush=True)
    print(excerpt.read_text(), end="", flush=True)
    print(f"Replaying complete prefix: {replay}", flush=True)
    started = time.monotonic()
    proc = subprocess.run(
        [str(z3), "-smt2", "-in"], input=replay.read_text(),
        text=True, capture_output=True, timeout=180,
    )
    (out / f"{name}.stdout.txt").write_text(proc.stdout)
    (out / f"{name}.stderr.txt").write_text(proc.stderr)
    replies = [s for s in proc.stdout.splitlines() if s in {"sat", "unsat", "unknown"}]
    checks = sum(line.startswith("(check-sat)") for line in lines[: check + 1])
    ok = (
        proc.returncode == 0
        and "(error" not in proc.stdout
        and not proc.stderr.strip()
        and len(replies) == checks
        and replies[-1:] == ["unsat"]
    )
    result = {
        "name": name, "annotated_line": annotated_line,
        "log": log.name, "goal_line": goal + 1, "check_line": check + 1,
        "captured_result": "unsat", "replay_result": replies[-1] if replies else None,
        "replay_ok": ok, "replay_exit_code": proc.returncode,
        "replayed_checks": len(replies), "expected_checks": checks,
        "elapsed_seconds": round(time.monotonic() - started, 2),
        "log_sha256": digest(log), "replay_sha256": digest(replay),
        "extraction": "Exact log prefix through selected check and response comment; only (exit) appended",
    }
    print(f"Replay: {result['replay_result']}; validated: {ok}", flush=True)
    if not ok:
        raise RuntimeError(f"Replay failed: {result}")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=HERE / "artifacts/direct_smt")
    parser.add_argument("--reuse-capture", action="store_true")
    args = parser.parse_args()
    out = args.output.resolve()
    baseline = HERE / "artifacts/direct/bfs"
    report = json.loads((baseline / "report.json").read_text())
    source = baseline / "annotated.py"
    if report["status"] != "verified_under_recorded_assumptions":
        raise ValueError("Run a successful direct_verify.py baseline first")
    if digest(source) != report["annotated_sha256"]:
        raise ValueError("Annotated source no longer matches the audited report")
    z3 = Path(report["versions"]["z3_executable"])
    out.mkdir(parents=True, exist_ok=True)

    if not args.reuse_capture:
        if list(out.glob("solver-*.smt2")):
            raise ValueError("Existing capture: use --reuse-capture or a new --output directory")
        command = [
            report["command"][0], "--z3", str(z3),
            "--viper-arg=--proverLogFile," + str(out / "solver") + ",--numberOfParallelVerifiers,1",
            "--write-viper-to-file", str(out / "translated.vpr"), str(source),
        ]
        meta = {
            "command": command, "environment": report["environment"],
            "versions": report["versions"], "input": str(source),
            "annotated_sha256": digest(source),
        }
        (out / "capture.json").write_text(json.dumps(meta, indent=2) + "\n")
        print("Capturing Nagini -> Silicon -> Z3:", json.dumps(command), flush=True)
        started = time.monotonic()
        with (out / "nagini.log").open("w") as log:
            try:
                proc = subprocess.run(
                    command, env=dict(os.environ, **report["environment"]),
                    stdout=log, stderr=subprocess.STDOUT, timeout=600,
                )
                meta["exit_code"] = proc.returncode
            except subprocess.TimeoutExpired:
                meta.update(exit_code=None, timed_out=True)
        meta["elapsed_seconds"] = round(time.monotonic() - started, 2)
        (out / "capture.json").write_text(json.dumps(meta, indent=2) + "\n")
    meta = json.loads((out / "capture.json").read_text())
    if meta.get("exit_code") != 0 or "Verification successful" not in (out / "nagini.log").read_text():
        raise ValueError("Capture did not complete a successful Nagini verification")
    if Path(meta["input"]).resolve() != source.resolve():
        raise ValueError("Capture used a different annotated input")
    if meta.get("annotated_sha256") != digest(source):
        raise ValueError("Capture input hash differs from the audited input")
    if digest(source) != report["annotated_sha256"]:
        raise ValueError("Annotated source changed during capture")

    # Preserve the exact input beside the capture for future inspection.
    (out / "annotated.py").write_bytes(source.read_bytes())
    candidates = [
        p for p in sorted(out.glob("solver-*.smt2"))
        if "; ---------- GeneratedApproach_search ----------" in p.read_text()
    ]
    if len(candidates) != 1:
        raise ValueError(f"Expected exactly one log for search; found {candidates}")
    annotated = source.read_text().splitlines()
    invariant_line = next(i + 1 for i, s in enumerate(annotated) if "Invariant(ToSeq(todo) == _proof_q)" in s)
    pop_line = next(i + 1 for i, s in enumerate(annotated) if "Assert(ToSeq(todo) == _proof_q)" in s)
    results = [
        extract(candidates[0], "initial_queue", "; Loop head block: Establish invariant", invariant_line, out, z3),
        extract(candidates[0], "after_pop_queue", "; _proof_q := PSeq_drop(", pop_line, out, z3),
    ]
    summary = {
        "claim": "Two real queue-equality obligations captured and replayed; not a standalone proof of all BFS properties",
        "source_sha256": report["source_sha256"], "annotated_sha256": digest(source),
        "viper_sha256": digest(out / "translated.vpr"), "z3_executable": str(z3),
        "z3_version": subprocess.check_output([str(z3), "-version"], text=True).strip(),
        "scope": report["scope"], "baseline_report_sha256": digest(baseline / "report.json"),
        "nagini_log": "nagini.log", "capture": "capture.json", "checks": results,
    }
    (out / "replay_report.json").write_text(json.dumps(summary, indent=2) + "\n")
    print("\nBoth actual queries replayed as unsat. See replay_report.json.")


if __name__ == "__main__":
    main()
