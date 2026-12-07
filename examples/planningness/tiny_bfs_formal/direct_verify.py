"""Print and save direct-source Nagini verification with a manual BFS mapping."""

import argparse
import ast
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from compare import runtime_info
from direct_annotations import SPEC, Unsupported, build_annotations, digest, diff

HERE = Path(__file__).resolve().parent
TRUST = "The restricted source audit, reviewed annotation templates and erasure/noninterference checks, Python AST parser, Nagini Python semantics and pure-model libraries, Viper/Silicon and Z3 are trusted. The injector itself has not been mechanically proved correct."


def numbered(source):
    return "\n".join(f"{i:3}: {line}" for i, line in enumerate(source.splitlines(), 1))


def classify(code, output, timed_out=False):
    if timed_out:
        return "inconclusive"
    if code == 0 and "Verification successful" in output:
        return "verified_under_recorded_assumptions"
    if "Translation failed" in output or "Type checking failed" in output:
        return "unsupported"
    if any(
        t in output.lower() for t in ("timed out", "timeout", "solver returned unknown")
    ):
        return "inconclusive"
    if "Verification failed" in output:
        return "obligations_not_established"
    return "tool_error"


def illustrate(source, mapping):
    """One ordinary execution for explanation, never used as proof acceptance."""
    ns = {}
    exec(compile(source, "<supplied-source-illustration>", "exec"), ns)
    method = ns["GeneratedApproach"]().search
    tree = ast.parse(source)
    loop = next(n for n in ast.walk(tree) if isinstance(n, ast.While))
    roles = mapping["roles"]
    rows, events = [], 0

    def trace(frame, event, arg):
        nonlocal events
        if frame.f_code is not method.__code__:
            return None
        if event == "line":
            events += 1
            if events > 2000:
                raise RuntimeError("Illustration execution limit reached")
        if (event == "line" and frame.f_lineno == loop.lineno) or event == "return":
            row = {"checkpoint": "return" if event == "return" else "loop_head"}
            for role in ("root", "goal", "frontier", "parents", "costs"):
                value = frame.f_locals[roles[role]]
                row[role] = value.copy() if isinstance(value, (list, dict)) else value
            rows.append(row)
        return trace

    previous = sys.gettrace()
    try:
        sys.settrace(trace)
        result = method(0, 3)
    finally:
        sys.settrace(previous)
    return {
        "start": 0,
        "target": 3,
        "checkpoints": rows,
        "return": result,
        "role": "One execution illustration only; no input enumeration supplies the formal proof",
    }


def run(
    source,
    mapping,
    output,
    title,
    timeout=240,
    full_viper=False,
    emit=print,
    source_origin=None,
):
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    for name in (
        "annotated.py",
        "translated.vpr",
        "nagini.log",
        "annotation_blocks.json",
        "line_provenance.json",
        "recovered_source.py",
        "annotations.diff",
        "illustration.json",
    ):
        (output / name).unlink(missing_ok=True)
    transcript = []

    def log(value=""):
        value = str(value)
        transcript.append(value)
        emit(value)

    def save(name, value):
        (output / name).write_text(json.dumps(value, indent=2) + "\n")

    report = {
        "status": "not_run",
        "title": title,
        "source_origin": source_origin,
        "proof_subject": "The supplied GeneratedApproach.search method; implementation statements preserved",
        "source_sha256": digest(source),
        "specification_sha256": digest(json.dumps(SPEC, sort_keys=True)),
        "manual_mapping_sha256": digest(json.dumps(mapping, sort_keys=True)),
        "source_artifact": "source.py",
        "mapping_artifact": "manual_mapping.json",
        "specification_artifact": "specification.json",
        "trust": TRUST,
        "tool_source_hashes": {
            name: digest((HERE / name).read_text())
            for name in ("direct_verify.py", "direct_annotations.py", "compare.py")
        },
        "proof_kind": "Relational loop-induction proof and termination obligations, under the recorded scope",
        "invariant_origin": "Manually authored, fixed templates instantiated with the manual mapping",
        "obligations": [
            "initial invariant",
            "operation safety/permissions",
            "FIFO selection and remaining queue",
            "goal decision",
            "reference/implementation agreement after each neighbor",
            "invariant preservation",
            "actual returned maps and exit queue",
            "termination budget",
        ],
        "scope": SPEC,
    }
    (output / "source.py").write_text(source)
    save("manual_mapping.json", mapping)
    save("specification.json", SPEC)
    log(f"=== {title} ===")
    log(
        "STEP 1 — SUPPLIED SOURCE (read from the input; not synthesized by this verifier)"
    )
    if source_origin:
        log("INPUT ORIGIN: " + source_origin)
    log("SHA256: " + report["source_sha256"])
    log(numbered(source))
    log("STEP 2 — MANUAL SCOPE AND INDEPENDENT SEARCH SPECIFICATION (written by us)")
    log(json.dumps(SPEC, indent=2))
    log(
        "The domain is nonempty: start=0, target=3 satisfies the exact-int/range precondition. The precondition is fixed by this specification; candidates cannot narrow it."
    )
    log("STEP 3 — MANUAL MAPPING (input JSON; no discovery or LLM)")
    log(json.dumps(mapping, indent=2))
    try:
        annotated, blocks, provenance, audit = build_annotations(source, mapping)
        report["source_audit"] = audit
        report["annotated_sha256"] = digest(annotated)
        save("annotation_blocks.json", blocks)
        save("line_provenance.json", provenance)
        (output / "annotated.py").write_text(annotated)
        (output / "recovered_source.py").write_text(
            "".join(
                line
                for line, origin in zip(annotated.splitlines(True), provenance)
                if origin is not None
            )
        )
        (output / "annotations.diff").write_text(diff(source, annotated))
        log("STEP 4 — SUPPORT AND SOURCE-PRESERVATION AUDIT (automatic checks)")
        log(json.dumps(audit, indent=2))
        log(
            "This audit connects annotations to the supplied source. It is not the old 16-input comparison and does not rewrite unsupported operations."
        )
        log("STEP 5 — MANUAL INVARIANTS AND PROOF ANNOTATIONS (inserted automatically)")
        log(
            "Meaning: queues agree in order; discovered domains agree; parents and costs agree for each discovered node. Permission and bounds facts make operations well-defined. The termination rank decreases. The reference uses its own state; source changes do not change its FIFO rule."
        )
        for i, block in enumerate(blocks, 1):
            log(
                f"Annotation block {i}: {block['purpose']}; inserted before source line {block['before_source_line']} -> annotated lines {block['annotated_start_line']}..{block['annotated_end_line']}"
            )
            log(block["code"])
        log("FULL NAGINI INPUT (original statements + annotations):")
        log(numbered(annotated))
        runtime = HERE / ".runtime"
        executable = runtime / "venv/bin/nagini"
        homes = sorted(runtime.glob("jdk-*-jre/Contents/Home")) or sorted(
            runtime.glob("jdk-*-jre")
        )
        java_home = os.environ.get("JAVA_HOME") or (str(homes[-1]) if homes else None)
        if not executable.exists() or not java_home:
            report.update(
                status="tool_error",
                reason="Missing isolated runtime; run setup_nagini.py",
            )
        else:
            env = dict(
                os.environ,
                JAVA_HOME=java_home,
                PYTHONDONTWRITEBYTECODE="1",
                MYPY_CACHE_DIR=str(runtime / "mypy-cache"),
            )
            report["versions"] = runtime_info(env, executable)
            command = [
                str(executable),
                "--z3",
                report["versions"]["z3_executable"],
                "--write-viper-to-file",
                str(output / "translated.vpr"),
                str(output / "annotated.py"),
            ]
            report["command"] = command
            report["environment"] = {
                k: env[k]
                for k in ("JAVA_HOME", "PYTHONDONTWRITEBYTECODE", "MYPY_CACHE_DIR")
            }
            report["timeout_seconds"] = timeout
            log(
                "STEP 6 — PYTHON-TO-VIPER TRANSLATION AND VERIFICATION (Nagini → Silicon → Z3)"
            )
            log(
                "Nagini translates the actual annotated.py above. Silicon checks the obligations using Z3. No selection, ignored obligations, or skipped method bodies are requested."
            )
            log(
                "Conceptually an invariant-preservation query asks whether invariant AND loop-condition AND step can violate the next invariant. This sentence is an explanation, not a literal captured SMT query."
            )
            log("VERSIONS:\n" + json.dumps(report["versions"], indent=2))
            log("COMMAND:\n" + json.dumps(command))
            started = time.monotonic()
            timed_out = False
            try:
                proc = subprocess.run(
                    command, env=env, capture_output=True, text=True, timeout=timeout
                )
                raw, code = proc.stdout + proc.stderr, proc.returncode
            except subprocess.TimeoutExpired as exc:

                def decode(value):
                    return (
                        value.decode(errors="replace")
                        if isinstance(value, bytes)
                        else value or ""
                    )

                raw = (
                    decode(exc.stdout)
                    + decode(exc.stderr)
                    + "\nRunner timeout; no proof acceptance.\n"
                )
                code, timed_out = None, True
            report["elapsed_seconds"] = round(time.monotonic() - started, 2)
            report["exit_code"] = code
            report["status"] = classify(code, raw, timed_out)
            report["failed_assertions"] = [
                line
                for line in raw.splitlines()
                if line.startswith("Assert might fail.")
            ]
            (output / "nagini.log").write_text(raw)
            if (
                digest((output / "annotated.py").read_text())
                != report["annotated_sha256"]
            ):
                report.update(
                    status="tool_error",
                    reason="Annotated input changed during verification",
                )
            viper = output / "translated.vpr"
            if viper.exists():
                translated = viper.read_text()
                report["viper_sha256"] = digest(translated)
                log(f"GENERATED VIPER: {viper}\nSHA256: {report['viper_sha256']}")
                if full_viper:
                    log("FULL GENERATED VIPER:\n" + translated)
                else:
                    viper_lines = translated.splitlines()
                    start = next(
                        (
                            i
                            for i, line in enumerate(viper_lines)
                            if line.startswith("method GeneratedApproach_search(")
                        ),
                        0,
                    )
                    end = next(
                        (
                            i
                            for i in range(start + 1, len(viper_lines))
                            if viper_lines[i].startswith("method ")
                        ),
                        len(viper_lines),
                    )
                    indices = set(range(start, min(start + 12, end)))
                    for i in range(start, end):
                        if (
                            viper_lines[i]
                            .lstrip()
                            .startswith(("invariant ", "assert "))
                        ):
                            indices.update(range(i, min(i + 3, end)))
                    selected = [(i + 1, viper_lines[i]) for i in sorted(indices)]
                    log(
                        "SELECTED GENERATED VIPER LINES (the complete translation is saved; --full-viper prints it):"
                    )
                    log("\n".join(f"{i}: {line}" for i, line in selected[:80]))
            elif report["status"] == "verified_under_recorded_assumptions":
                report.update(
                    status="tool_error",
                    reason="Successful output without the requested Viper artifact",
                )
            log("STEP 7 — ACTUAL VERIFIER OUTPUT")
            log(raw)
            log(
                "This is Nagini/Silicon output. Z3 is underneath; individual sat/unsat queries are not exposed by this log. 'Verification successful' covers all enabled obligations in this invocation. A failed obligation need not identify a reachable counterexample."
            )
        log(
            "STEP 8 — ONE ORDINARY EXECUTION OF THE UNANNOTATED SOURCE (illustration, not proof)"
        )
        try:
            illustration = illustrate(source, mapping)
            save("illustration.json", illustration)
            log(json.dumps(illustration, indent=2))
        except Exception as exc:
            # Never disregard a possible contradiction with an accepted proof.
            report["illustration_error"] = f"{type(exc).__name__}: {exc}"
            if report["status"] == "verified_under_recorded_assumptions":
                report.update(
                    status="tool_error",
                    reason="Ordinary execution illustration failed despite verifier success; investigate before accepting",
                )
            log(f"Illustration stopped: {type(exc).__name__}: {exc}")
    except (Unsupported, SyntaxError) as exc:
        report.update(status="unsupported", reason=str(exc))
        log("SUPPORT/ANNOTATION CHECK STOPPED: " + str(exc))
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        subprocess.SubprocessError,
    ) as exc:
        report.update(status="tool_error", reason=f"{type(exc).__name__}: {exc}")
        log("TOOL ERROR: " + report["reason"])
    log("STEP 9 — FINAL CLAIM AND LIMITS")
    if report["status"] == "verified_under_recorded_assumptions":
        log(
            "The supplied GeneratedApproach.search, under the fixed input precondition, maintains correspondence with the specified FIFO BFS at the checked boundaries, returns the same parent/cost maps, and discharges the termination obligations. This is conditional on the recorded trusted tooling and annotation boundary. No claim is made about the older policy.py, arbitrary Python/graphs, environment consistency, or actions."
        )
    else:
        log("No formal acceptance. Result: " + report["status"])
    log("TRUST: " + TRUST)
    save("report.json", report)
    log(json.dumps(report, indent=2))
    (output / "walkthrough.txt").write_text("\n\n".join(transcript) + "\n")
    return report


def mutations(source, mapping):
    r = mapping["roles"]
    q, d, cur, p = (r[k] for k in ("frontier", "costs", "selected", "parents"))
    return {
        "lifo": source.replace(f"{cur} = {q}[0]", f"{cur} = {q}[-1]").replace(
            f"{q} = {q}[1:]", f"{q} = {q}[:-1]"
        ),
        "wrong_cost": source.replace(f"{d}[{cur}] + 1", f"{d}[{cur}] + 2"),
        "wrong_return": source.replace(f"return {p}, {d}", f"return {d}, {p}"),
        "wrong_goal": source.replace(
            f"if {cur} == {r['goal']}:", f"if {cur} != {r['goal']}:"
        ),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=HERE / "supported_policy.py")
    parser.add_argument("--mapping", type=Path, default=HERE / "manual_mapping.json")
    parser.add_argument("--output", type=Path, default=HERE / "artifacts/direct")
    parser.add_argument("--timeout", type=int, default=240)
    parser.add_argument(
        "--full-viper",
        action="store_true",
        help="Also print every generated Viper line",
    )
    parser.add_argument(
        "--mutations",
        action="store_true",
        help="Run four explicitly altered negative-control inputs, each against the unchanged specification",
    )
    args = parser.parse_args()
    source = args.source.read_text()
    mapping = json.loads(args.mapping.read_text())
    cases = {"bfs": source}
    if args.mutations:
        cases.update(mutations(source, mapping))
    results = []
    for name, supplied in cases.items():
        if name != "bfs" and supplied == source:
            parser.error(
                f"Mutation {name} did not change this source; run negative controls on the default fixture"
            )
        report = run(
            supplied,
            mapping,
            args.output / name,
            "DIRECT SOURCE BFS" if name == "bfs" else f"NEGATIVE CONTROL INPUT: {name}",
            args.timeout,
            args.full_viper,
            lambda value: print(value, flush=True),
            str(args.source.resolve())
            + (
                "" if name == "bfs" else f"; explicit negative-control mutation: {name}"
            ),
        )
        expected = (
            report["status"] == "verified_under_recorded_assumptions"
            if name == "bfs"
            else report["status"] == "obligations_not_established"
            and bool(report.get("failed_assertions"))
        )
        results.append(
            {
                "case": name,
                "status": report["status"],
                "expected_result_observed": expected,
                "report": f"{name}/report.json",
            }
        )
    (args.output / "summary.json").write_text(json.dumps(results, indent=2) + "\n")
    print("\nSUMMARY:\n" + json.dumps(results, indent=2))
    raise SystemExit(0 if all(r["expected_result_observed"] for r in results) else 1)


if __name__ == "__main__":
    main()
