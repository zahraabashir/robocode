"""Audit finished agent runs: were sizes outside the practice set held out?

For each run folder (one holding ``env_config.json``) under the given paths:

1. **Server size log** (``env_server_usage.json`` -> ``sizes``): which object counts
   the env server built and handed out for the agent, and which it refused. With
   ``hold_out_from_synthesis`` on, the run PASSES only if it built and handed out
   practice (design) counts alone.
2. **Agent trace scan**: the object counts the agent asked for in its shell
   commands, MCP tool calls (``stream.jsonl``) and final sandbox scripts. This is
   the scan that measured how often earlier runs tried held-out sizes, kept as it
   was so the numbers compare.
3. **Cross-check**: every non-practice count found in a command or tool call
   should appear among the refusals. Counts only in files may never have run;
   refusals the scan did not find show what the scan misses.

Usage::

    python experiments/holdout_audit.py multirun/holdout-pilot-tossing3d
    python experiments/holdout_audit.py multirun/holdout-pilot-* --json audit.json

Runs from before the size log (or with the switch off) are scanned and reported,
but have no verdict. Exits 1 if any switched-on run fails.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# Trace scan (unchanged detection rules from the earlier held-out scan)
# ---------------------------------------------------------------------------

LITERAL = re.compile(r"object_count['\"]?\s*[:=]\s*(\d+)")
VAR = re.compile(r"object_count['\"]?\s*[:=]\s*([A-Za-z_]\w*)")
COLLECTION = re.compile(r"(\[[^\[\]]*\]|\([^()]*\)|range\([^()]*\))")


def _ints_in(expr: str) -> set[int]:
    match = re.match(r"range\(([^()]*)\)", expr)
    if match:
        args = [int(x) for x in re.findall(r"-?\d+", match.group(1))]
        if 1 <= len(args) <= 3 and all(abs(a) < 10_000 for a in args):
            return set(range(*args)) if len(args) > 1 else set(range(args[0]))
        return set()
    return {int(x) for x in re.findall(r"(?<![\w.])\d+(?![\w.])", expr)}


def counts_in_code(block: str) -> set[int]:
    """Counts passed as object_count: literals, and collections looped over."""
    found = {int(v) for v in LITERAL.findall(block)}
    if "object_count" not in block:
        return found
    names = set(VAR.findall(block)) - {"None", "True", "False"}
    lines = block.splitlines()
    # Simple names bound to collections: NAME = [..] / (..) / range(..)
    defs: dict[str, set[int]] = {}
    for line in lines:
        match = re.match(r"\s*([A-Za-z_]\w*)\s*=\s*(.+)", line)
        if match:
            for coll in COLLECTION.findall(match.group(2)):
                defs.setdefault(match.group(1), set()).update(_ints_in(coll))
    for line in lines:
        for name in names:
            match = re.search(
                rf"for\s+(?:[\w\s,()]*\b{name}\b[\w\s,()]*)\s+in\s+(.+?):?\s*$", line
            )
            if match:
                expr = match.group(1)
                for coll in COLLECTION.findall(expr):
                    found |= _ints_in(coll)
                for word in re.findall(r"[A-Za-z_]\w*", expr):
                    found |= defs.get(word, set())
    # Collections on lines that name counts, e.g. counts = [...]
    for line in lines:
        if re.search(r"count", line, re.I) and "object_count" not in line:
            match = re.match(r"\s*([A-Za-z_]\w*)\s*=", line)
            if match and "count" in match.group(1).lower():
                for coll in COLLECTION.findall(line):
                    found |= _ints_in(coll)
    return found


def counts_in_tool_call(arguments: str) -> set[int]:
    """The object_count of one MCP tool call."""
    try:
        args = json.loads(arguments)
        if isinstance(args, str):
            args = json.loads(args.replace("'", '"'))
    except (json.JSONDecodeError, TypeError):
        pattern = r"object_count['\"]?\s*[:=]\s*['\"]?(\d+)"
        return {int(v) for v in re.findall(pattern, arguments)}
    value: Any = args.get("object_count") if isinstance(args, dict) else None
    if value in (None, "", "None"):
        return set()
    try:
        return {int(value)}
    except (TypeError, ValueError):
        return set()


def trace_blocks(stream: Path) -> list[tuple[str, str]]:
    """(kind, text) for each command and MCP call in a Codex or Claude stream."""
    out: list[tuple[str, str]] = []
    seen: set[Any] = set()
    for line in stream.open(errors="replace"):
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        item = event.get("item") or {}
        if item:  # Codex
            key = item.get("id")
            if item.get("type") == "command_execution" and key not in seen:
                seen.add(key)
                out.append(("command", item.get("command") or ""))
            elif item.get("type") == "mcp_tool_call" and key not in seen:
                seen.add(key)
                out.append(("mcp", json.dumps(item.get("arguments"))))
            continue
        if event.get("type") == "assistant":  # Claude Code
            for part in event.get("message", {}).get("content", []) or []:
                if part.get("type") != "tool_use":
                    continue
                args = part.get("input", {}) or {}
                if part["name"].startswith("mcp__"):
                    out.append(("mcp", json.dumps(args)))
                else:
                    keys = ("command", "content", "new_string", "edits")
                    out.append(
                        ("command", "\n".join(str(args.get(k, "")) for k in keys))
                    )
    return out


# ---------------------------------------------------------------------------
# One run
# ---------------------------------------------------------------------------


@dataclass
class RunAudit:
    """What one run built, refused and asked for."""

    run: str
    design: list[int]
    held_out: list[int]
    switch_on: bool
    built: list[int] | None = None
    served: dict[str, int] | None = None
    refused: dict[str, int] | None = None
    asked_in_commands: list[int] = field(default_factory=list)
    asked_in_files_only: list[int] = field(default_factory=list)
    examples: list[str] = field(default_factory=list)
    passed: bool | None = None
    notes: list[str] = field(default_factory=list)


def audit_run(run: Path) -> RunAudit:
    """Audit one run folder."""
    config = json.loads((run / "env_config.json").read_text(encoding="utf-8"))
    design = {int(k) for k in config.get("design_counts") or []}
    held_out = sorted(set(config.get("eval_counts") or []) - design)
    result = RunAudit(
        run=str(run),
        design=sorted(design),
        held_out=held_out,
        switch_on=bool(config.get("hold_out_from_synthesis")),
    )

    usage_path = run / "env_server_usage.json"
    sizes = None
    if usage_path.exists():
        sizes = json.loads(usage_path.read_text(encoding="utf-8")).get("sizes")
    if sizes is not None:
        result.built = sizes["built"]
        result.served = sizes["served"]
        result.refused = sizes["refused"]

    in_commands: set[int] = set()
    stream = run / "stream.jsonl"
    blocks = trace_blocks(stream) if stream.exists() else []
    for kind, text in blocks:
        found = counts_in_tool_call(text) if kind == "mcp" else counts_in_code(text)
        outside = found - design
        if outside:
            in_commands |= outside
            snippet = next(
                (ln.strip() for ln in text.splitlines() if "count" in ln.lower()), ""
            )
            if len(result.examples) < 3:
                result.examples.append(f"{kind}: {snippet[:140]}")
    in_files: set[int] = set()
    for script in sorted((run / "sandbox").glob("*.py")):
        if script.name != "env_client.py":
            in_files |= counts_in_code(script.read_text(errors="replace")) - design
    result.asked_in_commands = sorted(in_commands)
    result.asked_in_files_only = sorted(in_files - in_commands)

    if not result.switch_on:
        result.notes.append("switch off: no verdict")
        if sizes is not None:
            served_off = {int(k) for k in sizes["served"]}
            built_off = (set(sizes["built"]) | served_off) - design
            if built_off:
                result.notes.append(f"non-practice sizes built: {sorted(built_off)}")
        return result
    if sizes is None:
        result.passed = False
        result.notes.append("no size log in env_server_usage.json")
        return result
    served = {int(k) for k in result.served or {}}
    leaked = (set(result.built or []) | served) - design
    result.passed = not leaked
    if leaked:
        result.notes.append(f"NON-PRACTICE SIZES BUILT OR HANDED OUT: {sorted(leaked)}")
    refused_counts = {_as_int(k) for k in result.refused or {}} - {None}
    unrefused = sorted(in_commands - refused_counts)
    if unrefused:
        result.notes.append(
            f"asked for in commands but no refusal logged (likely never sent): "
            f"{unrefused}"
        )
    missed = sorted(
        k for k in refused_counts if k is not None and k not in in_commands | in_files
    )
    if missed:
        result.notes.append(f"refused but not found by the scan: {missed}")
    return result


def _as_int(key: str) -> int | None:
    try:
        return int(key)
    except ValueError:
        return None


def find_runs(paths: list[Path]) -> list[Path]:
    """Run folders (holding env_config.json) under the given paths."""
    runs: set[Path] = set()
    for path in paths:
        candidates = [path] if (path / "env_config.json").exists() else []
        candidates += [p.parent for p in path.rglob("env_config.json")]
        runs |= {
            c for c in candidates if c.name != "sandbox" and "/_failed/" not in str(c)
        }
    return sorted(runs)


def _print(result: RunAudit) -> None:
    mark = {True: "PASS", False: "FAIL", None: "----"}[result.passed]
    print(f"\n{mark}  {result.run}")
    print(f"      practice {result.design}, held out {result.held_out}")
    if result.built is not None:
        print(f"      built {result.built}; handed out {result.served}")
        print(f"      refused (size asked for: times) {result.refused}")
    print(
        f"      agent asked for non-practice sizes in commands/tools: "
        f"{result.asked_in_commands or 'none'}"
        + (
            f"; in files only: {result.asked_in_files_only}"
            if result.asked_in_files_only
            else ""
        )
    )
    for example in result.examples:
        print(f"        e.g. {example}")
    for note in result.notes:
        print(f"      note: {note}")


def main() -> int:
    """Audit every run under the given paths and print a verdict per run."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("paths", nargs="+", type=Path)
    parser.add_argument("--json", type=Path, default=None, help="save the audit")
    args = parser.parse_args()
    results = [audit_run(run) for run in find_runs(args.paths)]
    for result in results:
        _print(result)
    judged = [r for r in results if r.passed is not None]
    tried = [r for r in results if set(r.asked_in_commands) & set(r.held_out)]
    print(
        f"\n{len(results)} runs; {len(judged)} with the switch on, "
        f"{sum(bool(r.passed) for r in judged)} passed; "
        f"{len(tried)} asked for a held-out size in a command or tool call"
    )
    if args.json is not None:
        args.json.write_text(
            json.dumps([asdict(r) for r in results], indent=1), encoding="utf-8"
        )
    return 0 if all(r.passed for r in judged) else 1


if __name__ == "__main__":
    sys.exit(main())
