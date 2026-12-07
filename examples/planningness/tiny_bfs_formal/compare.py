"""Compare the custom source frontend and Nagini on the isolated tiny BFS demo.

Nagini verifies an explicitly adapted counterpart, not policy.py directly.
No discovery, production integration, or general Python adapter is claimed.
"""

import argparse
import ast
import contextlib
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

from nagini_adapter import annotated_source, erased_source, expected_counterpart


HERE = Path(__file__).resolve().parent
MUTATIONS = ("none", "lifo", "wrong_cost", "wrong_return")
SCOPE = "Exact integer coordinates in the fixed open 2x2 grid; fixed right/left/up/down neighbor order; FIFO, discover on enqueue, goal test after removal; observe loop states and returned dictionary contents. Resource exhaustion and asynchronous interference are excluded."
RELATION = "At outer-loop checkpoints, todo equals the model FIFO sequence, and pred/dist have the same discovered domain and parent/cost values as the model. Cells (x,y) are represented by 2*x+y; None is represented by -1."
TRUST = "The annotated counterpart, reference specification, manual annotation-erasure rules, Nagini/Viper library models and translation, Silicon and Z3, and Python's execution semantics are trusted. The finite bridge is exhaustive within this four-cell input domain, not a proof of a general source transformation."


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def source_variant(source, mutation):
    if mutation == "none":
        return source
    old, new = {
        "lifo": ("todo.pop(0)", "todo.pop()"),
        "wrong_cost": ("dist[cur] + 1", "dist[cur] + 2"),
        "wrong_return": ("return pred, dist", "return dist, pred"),
    }[mutation]
    if source.count(old) != 1:
        raise ValueError(f"Expected exactly one mutation target {old!r}")
    return source.replace(old, new, 1)


def concrete_trace(source, original, start, target):
    """Trace actual Python loop-head and return states, with a line-event bound."""
    module = ast.parse(source)
    if original:
        cls = next(n for n in module.body if isinstance(n, ast.ClassDef))
        fn = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == "search")
    else:
        fn = next(n for n in module.body if isinstance(n, ast.FunctionDef) and n.name == "search_ids")
    head = next(n.lineno for n in fn.body if isinstance(n, ast.While))
    namespace = {}
    exec(compile(module, "<original>" if original else "<counterpart>", "exec"), namespace)
    routine = namespace[cls.name]().search if original else namespace["search_ids"]

    def cell(value):
        return 2 * value[0] + value[1] if type(value) is tuple else value

    def item(value):
        return -1 if value is None else cell(value)

    def mapping(value):
        return sorted([[cell(k), item(v)] for k, v in value.items()])

    rows, events = [], 0

    def trace(frame, event, arg):
        nonlocal events
        if frame.f_code is not routine.__code__:
            return None
        if event == "line":
            events += 1
            if events > 2000:
                raise RuntimeError("Concrete bridge exceeded its execution limit")
        if (event == "line" and frame.f_lineno == head) or event == "return":
            state = frame.f_locals
            rows.append({
                "checkpoint": "return" if event == "return" else "loop_head",
                "root": cell(state["root"] if original else state["start"]),
                "goal": cell(state["goal"] if original else state["target"]),
                "todo": [cell(v) for v in state["todo"]],
                "pred": mapping(state["pred"]),
                "dist": mapping(state["dist"]),
            })
        return trace

    previous = sys.gettrace()
    try:
        sys.settrace(trace)
        result = routine(start, target)
    finally:
        sys.settrace(previous)
    return {"checkpoints": rows, "returned_maps": [mapping(v) for v in result]}


def check_bridge(source, counterpart):
    cases = []
    for start in range(4):
        for target in range(4):
            a = concrete_trace(source, True, divmod(start, 2), divmod(target, 2))
            b = concrete_trace(counterpart, False, start, target)
            cases.append({"start": start, "target": target, "match": a == b,
                          "original": a, "counterpart": b})
    return {"status": "matched" if all(c["match"] for c in cases) else "mismatch",
            "method": "Exhaustive concrete comparison of 16 input pairs, loop-head/return snapshots and returned maps after representation mapping. This is separate from Nagini's symbolic induction proof.",
            "cases": cases}


def erasure_matches(annotated, expected):
    return ast.dump(ast.parse(erased_source(annotated))) == ast.dump(ast.parse(expected))


def classify_nagini(returncode, output, timed_out=False):
    if timed_out:
        return "timeout"
    if returncode == 0 and "Verification successful" in output:
        return "verified_counterpart"
    if "Verification failed" in output:
        return "verification_failed"
    if "Translation failed" in output or "Type checking failed" in output:
        return "translation_failed"
    return "error"


def expected_outcome(backend, mutation, report):
    if mutation == "none":
        return report["status"] == ("proved_within_scope" if backend == "custom" else "verified_counterpart")
    if backend == "custom":
        results = report.get("results", [])
        obligation = "08_return_agreement" if mutation == "wrong_return" else "06_state_correspondence"
        return (report["status"] == "unproved"
                and all(r["actual"] in ("sat", "unsat") for r in results)
                and any(r["name"] == obligation and r["expected"] == "unsat" and r["actual"] == "sat" for r in results))
    assertion = {"lifo": "cur == _model_cur", "wrong_cost": "_model_agree(pred, dist,",
                 "wrong_return": "_model_agree(returned_pred, returned_dist,"}[mutation]
    return (report["status"] == "verification_failed"
            and any(assertion in line for line in report.get("failed_assertions", [])))


def runtime_info(env, executable):
    python = Path(executable).with_name("python")
    probe = "import sys,json,importlib.metadata as m; print(json.dumps({'python':sys.version,'packages':{n:m.version(n) for n in ('nagini','mypy','jpype1','z3-solver')}}))"
    proc = subprocess.run([str(python), "-B", "-c", probe], env=env, capture_output=True, text=True, check=True)
    result = json.loads(proc.stdout)
    java = Path(env["JAVA_HOME"]) / "bin/java"
    proc = subprocess.run([str(java), "-version"], capture_output=True, text=True, check=True)
    result["java"] = (proc.stdout + proc.stderr).strip()
    # Nagini 1.3.1 selects the z3 executable shipped by z3-solver on macOS ARM.
    # Pass it explicitly to make the backend choice reproducible in the report.
    z3 = Path(executable).with_name("z3")
    proc = subprocess.run([str(z3), "-version"], capture_output=True, text=True, check=True)
    result["z3"] = proc.stdout.strip()
    result["z3_executable"] = str(z3)
    return result


def nagini_run(source, mutation, output_dir, timeout):
    output_dir.mkdir(parents=True, exist_ok=True)
    # Avoid attributing an older run's translation/log to a failed new attempt.
    for filename in ("translated.vpr", "nagini.log", "bridge.json"):
        (output_dir / filename).unlink(missing_ok=True)
    annotated = annotated_source(mutation)
    erased = erased_source(annotated)
    expected = expected_counterpart(mutation)
    for name, code in (("original.py", source), ("annotated.py", annotated),
                       ("erased.py", erased), ("expected_counterpart.py", expected)):
        (output_dir / name).write_text(code)
    report = {
        "backend": "nagini", "mutation": mutation, "scope": SCOPE,
        "relation": RELATION, "trust": TRUST,
        "proof_subject": "annotated.py, a typed integer-cell counterpart of original.py",
        "source_sha256": sha(source), "annotated_sha256": sha(annotated),
        "erased_sha256": sha(erased), "expected_counterpart_sha256": sha(expected),
        "adapter_sha256": sha((HERE / "nagini_adapter.py").read_text()),
        "runner_sha256": sha(Path(__file__).read_text()),
        "erasure_ast_matches": erasure_matches(annotated, expected),
    }
    log = ["NAGINI COMPARISON WALKTHROUGH", "SCOPE (supplied by us): " + SCOPE,
           "MAPPING / RELATION (supplied by us): " + RELATION,
           "INVARIANT: see the Invariant(...) annotations below; supplied by us.",
           "TRANSLATION: Nagini translates annotated.py to Viper automatically; Silicon generates verification queries for Z3.",
           "Actual original source is saved in original.py. Integer encoding and supported syntax are supplied by this demo's adapter.",
           "ANNOTATED SOURCE (program, model and contracts; the proof subject):",
           "\n".join(f"{i:3}: {line}" for i, line in enumerate(annotated.splitlines(), 1))]
    try:
        bridge = check_bridge(source, erased)
        (output_dir / "bridge.json").write_text(json.dumps(bridge, indent=2) + "\n")
        report["bridge"] = {"status": bridge["status"], "cases": len(bridge["cases"]),
                            "details": "bridge.json", "method": bridge["method"]}
        log.append("BRIDGE: " + json.dumps(report["bridge"]))
        if not report["erasure_ast_matches"] or bridge["status"] != "matched":
            report["status"] = "adapter_mismatch"
        else:
            runtime = HERE / ".runtime"
            executable = runtime / "venv/bin/nagini"
            homes = sorted(runtime.glob("jdk-*-jre/Contents/Home"))
            homes += sorted(runtime.glob("jdk-*-jre")) if not homes else []
            java_home = os.environ.get("JAVA_HOME") or (str(homes[-1]) if homes else None)
            if not executable.exists() or not java_home:
                report["status"] = "missing_runtime"
                report["reason"] = "Run setup_nagini.py first, or provide JAVA_HOME. The Nagini environment is local to this example."
            else:
                env = dict(os.environ, JAVA_HOME=java_home, PYTHONDONTWRITEBYTECODE="1",
                           MYPY_CACHE_DIR=str(runtime / "mypy-cache"))
                versions = runtime_info(env, executable)
                report["versions"] = versions
                command = [str(executable), "--z3", versions["z3_executable"],
                           "--write-viper-to-file", str(output_dir / "translated.vpr"),
                           str(output_dir / "annotated.py")]
                report["command"] = command
                report["environment"] = {k: env[k] for k in ("JAVA_HOME", "PYTHONDONTWRITEBYTECODE", "MYPY_CACHE_DIR")}
                report["timeout_seconds"] = timeout
                started = time.monotonic()
                timed_out = False
                try:
                    proc = subprocess.run(command, env=env, capture_output=True, text=True, timeout=timeout)
                    raw, returncode = proc.stdout + proc.stderr, proc.returncode
                except subprocess.TimeoutExpired as exc:
                    out, err = exc.stdout or b"", exc.stderr or b""
                    raw = (out.decode(errors="replace") if isinstance(out, bytes) else out)
                    raw += (err.decode(errors="replace") if isinstance(err, bytes) else err)
                    raw += "\nRunner timeout: no proof acceptance.\n"
                    returncode, timed_out = None, True
                report["elapsed_seconds"] = round(time.monotonic() - started, 2)
                report["exit_code"] = returncode
                report["status"] = classify_nagini(returncode, raw, timed_out)
                report["failed_assertions"] = [line for line in raw.splitlines()
                                               if line.startswith("Assert might fail.")]
                (output_dir / "nagini.log").write_text(raw)
                viper = output_dir / "translated.vpr"
                if viper.exists():
                    report["viper_sha256"] = sha(viper.read_text())
                log += ["VERSIONS: " + json.dumps(versions, indent=2),
                        "GENERATED VIPER: translated.vpr (automatically produced by Nagini).",
                        "NAGINI / SILICON RAW OUTPUT:\n" + raw,
                        "Nagini reports aggregate verification success or failed obligations. This log does not expose every Z3 sat/unsat query."]
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as exc:
        report["status"] = "error"
        report["reason"] = f"{type(exc).__name__}: {exc}"
    log += ["TRUST / LIMITS: " + TRUST, "FINAL REPORT:\n" + json.dumps(report, indent=2)]
    (output_dir / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    (output_dir / "walkthrough.txt").write_text("\n\n".join(log) + "\n")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend", choices=("custom", "nagini", "both"), default="both")
    parser.add_argument("--mutation", action="store_true", help="Also check LIFO against the same FIFO reference")
    parser.add_argument("--all-mutations", action="store_true", help="Also check wrong costs and swapped return maps")
    parser.add_argument("--output", type=Path, default=HERE / "artifacts/comparison")
    parser.add_argument("--timeout", type=int, default=180, help="Seconds per Nagini invocation")
    parser.add_argument("--verbose", action="store_true", help="Print saved walkthroughs in full")
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    base_source = (HERE / "policy.py").read_text()
    mutations = MUTATIONS if args.all_mutations else (("none", "lifo") if args.mutation else ("none",))
    results = []
    for mutation in mutations:
        label = "bfs" if mutation == "none" else mutation
        source = source_variant(base_source, mutation)
        for backend in (("custom", "nagini") if args.backend == "both" else (args.backend,)):
            destination = output / backend / label
            destination.mkdir(parents=True, exist_ok=True)
            print(f"Running {backend}: {label} ...", flush=True)
            if backend == "custom":
                from verify import verify
                z3 = shutil.which("z3")
                if not z3:
                    report = {"status": "missing_runtime", "reason": "A z3 executable is required on PATH"}
                    (destination / "report.json").write_text(json.dumps(report, indent=2) + "\n")
                else:
                    with (destination / "console.log").open("w") as stream, contextlib.redirect_stdout(stream):
                        report = verify(source, destination, z3, f"CUSTOM FRONTEND: {label}")
            else:
                report = nagini_run(source, mutation, destination, args.timeout)
            # An infrastructure error or timeout is not a successful negative test.
            matched_expectation = expected_outcome(backend, mutation, report)
            results.append({"backend": backend, "case": label, "status": report["status"],
                            "expected_result_observed": matched_expectation,
                            "report": str((destination / "report.json").relative_to(output))})
            print(f"  {report['status']}; {destination / 'walkthrough.txt'}", flush=True)
            if args.verbose and (destination / "walkthrough.txt").exists():
                print((destination / "walkthrough.txt").read_text(), flush=True)
    (output / "comparison.json").write_text(json.dumps(results, indent=2) + "\n")
    table = ["# Tiny BFS verification comparison", "", "| Case | Backend | Observed result | Expected result observed? |", "| --- | --- | --- | --- |"]
    table += [f"| {r['case']} | {r['backend']} | {r['status']} | {r['expected_result_observed']} |" for r in results]
    table += ["", "Custom: AST-to-SMT frontend on original Python. Nagini: automatic translation of the annotated integer-cell counterpart via Viper/Silicon to Z3.",
              "", "Each Nagini case includes a 16-input execution bridge and an annotation-erasure AST check. These checks and the symbolic proof are separate evidence. Different frontends, invariants, and solver versions mean this is not a controlled performance benchmark.",
              "", "See each case's walkthrough.txt, report.json and source files. Nagini cases also include translated.vpr, nagini.log and full bridge.json traces."]
    (output / "comparison.md").write_text("\n".join(table) + "\n")
    print(f"Comparison: {output / 'comparison.md'}", flush=True)
    raise SystemExit(0 if all(r["expected_result_observed"] for r in results) else 1)


if __name__ == "__main__":
    main()
