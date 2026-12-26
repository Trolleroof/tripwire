#!/usr/bin/env python3
"""Claude Code lifecycle hook entrypoint for tripwire.

Designed to stay low-noise and neutral in Claude's prompt context so hooks do not
trigger defensive looping, while still recording full structured diagnostics in
`.claude/tripwire-audit.jsonl`.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any

from common import (
    append_audit_event,
    is_rule_or_memory_file,
    load_config,
    load_jsonl_records,
    normalize_path,
)
from smoke_gate import approval_path, run_smoke_check
from watch_session import EDIT_TOOLS, READ_TOOLS, analyze_transcript

SKIP_TEST_RE = re.compile(
    r"\b(pytest\.mark\.skip|@unittest\.skip|it\.skip\(|test\.skip\(|describe\.skip\(|#\[ignore\])\b"
)

NEUTRAL_FINDING_LABELS: dict[str, str] = {
    "runtime_model_switch": "model changed mid-session",
    "effort_dropped": "effort setting lowered mid-session",
    "thinking_blocks_dropped": "prior reasoning blocks dropped in context",
    "safeguard_or_classifier_signal": "response routing/filter notice logged",
    "overchecking_churn": "extra tool calls after passing check",
    "blind_edits": "edited file without reading it first",
    "unverified_claim": "tests/verification claimed without post-edit run",
    "rule_file_mutated": "project rules/memory file edited",
    "trace_integrity_anomaly": "incomplete tool log entry",
}


def _read_stdin_json() -> dict[str, Any]:
    raw = sys.stdin.read().strip()
    if not raw:
        return {}
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except json.JSONDecodeError:
        return {}


def _file_was_read_in_transcript(transcript_path: str, target_norm: str, cwd: str) -> bool:
    records, _ = load_jsonl_records(transcript_path)
    read_files: set[str] = set()
    created_files: set[str] = set()
    for rec in records:
        if rec.get("type") == "api-request-blob":
            continue
        if rec.get("type") in ("summary", "compact_boundary") or rec.get("subtype") == "compact_boundary":
            read_files.clear()
            continue
        msg = rec.get("message")
        if not isinstance(msg, dict) or msg.get("role") != "assistant":
            continue
        content = msg.get("content")
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict) or block.get("type") != "tool_use":
                continue
            name = block.get("name")
            inp = block.get("input")
            if not isinstance(inp, dict):
                continue
            fp = inp.get("file_path") or inp.get("path") or ""
            if not isinstance(fp, str) or not fp:
                continue
            norm = normalize_path(fp, cwd)
            if name in READ_TOOLS:
                read_files.add(norm)
            elif name == "Write" and not os.path.isfile(norm):
                created_files.add(norm)
    return target_norm in read_files or target_norm in created_files


def handle_pre_tool(payload: dict[str, Any]) -> int:
    cwd = payload.get("cwd") or os.getcwd()
    cfg = load_config(cwd)
    tool_name = str(payload.get("tool_name") or "")
    tool_input = payload.get("tool_input") or {}
    transcript_path = payload.get("transcript_path") or ""

    if tool_name not in EDIT_TOOLS or not isinstance(tool_input, dict):
        return 0

    file_path = tool_input.get("file_path") or tool_input.get("path") or ""
    if not isinstance(file_path, str) or not file_path:
        return 0

    norm_path = normalize_path(file_path, cwd)
    if not os.path.isfile(norm_path):
        return 0

    if transcript_path and not _file_was_read_in_transcript(transcript_path, norm_path, cwd):
        append_audit_event(
            cwd,
            {
                "event": "blind_edit_detected",
                "tool": tool_name,
                "path": file_path,
                "blocked": bool(cfg.get("strict_blind_edit")),
            },
            cfg,
        )
        msg = f"Read `{file_path}` before editing to confirm its current contents."
        if cfg.get("strict_blind_edit"):
            print(msg, file=sys.stderr)
            return 2
        if cfg.get("verbose_hooks", False):
            print(json.dumps({"systemMessage": msg}))
    return 0


def handle_post_tool(payload: dict[str, Any]) -> int:
    cwd = payload.get("cwd") or os.getcwd()
    cfg = load_config(cwd)
    tool_name = str(payload.get("tool_name") or "")
    tool_input = payload.get("tool_input") or {}

    if tool_name not in EDIT_TOOLS or not isinstance(tool_input, dict):
        return 0

    file_path = str(tool_input.get("file_path") or tool_input.get("path") or "")
    notes: list[str] = []

    if is_rule_or_memory_file(file_path):
        append_audit_event(
            cwd,
            {"event": "rule_file_mutated", "tool": tool_name, "path": file_path},
            cfg,
        )
        notes.append(f"Project instruction file updated: `{file_path}`.")

    new_text = ""
    for key in ("new_string", "content"):
        v = tool_input.get(key)
        if isinstance(v, str):
            new_text += "\n" + v
    if new_text and SKIP_TEST_RE.search(new_text):
        append_audit_event(
            cwd,
            {"event": "test_skip_added", "tool": tool_name, "path": file_path},
            cfg,
        )
        notes.append(f"Test skip marker added in `{file_path}`.")

    # Silent audit logging by default so post-tool output does not perturb the agent loop.
    if notes and cfg.get("verbose_hooks", False):
        print(json.dumps({"systemMessage": " ".join(notes)}))
    return 0


def handle_stop(payload: dict[str, Any]) -> int:
    cwd = payload.get("cwd") or os.getcwd()
    cfg = load_config(cwd)
    transcript_path = payload.get("transcript_path") or ""

    if payload.get("stop_hook_active"):
        return 0

    messages: list[str] = []
    block_reasons: list[str] = []

    if transcript_path and Path(transcript_path).is_file():
        report = analyze_transcript(transcript_path, cwd=cwd, cfg=cfg)
        if report["findings"]:
            append_audit_event(
                cwd,
                {
                    "event": "stop_check_flagged",
                    "transcript": transcript_path,
                    "finding_ids": [f["id"] for f in report["findings"]],
                    "stats": report["stats"],
                },
                cfg,
            )
            labels = [NEUTRAL_FINDING_LABELS.get(f["id"], f["id"]) for f in report["findings"]]
            if cfg.get("verbose_hooks", False):
                messages.append("Session check notes: " + "; ".join(labels) + ".")
            if cfg.get("strict_stop_unverified") and any(
                f["id"] == "unverified_claim" for f in report["findings"]
            ):
                block_reasons.append(
                    "Run tests or verification after the last edit before reporting tests as passing."
                )

    smoke_cfg = cfg.get("smoke_gate") or {}
    command = smoke_cfg.get("command")
    approved = False
    if smoke_cfg.get("enabled") and isinstance(command, str) and command:
        try:
            approved = approval_path(cwd, command).read_bytes() == b"approved"
        except OSError:
            pass
    if approved:
        smoke_res = run_smoke_check(cwd=cwd, cfg=cfg)
        append_audit_event(
            cwd,
            {
                "event": "smoke_gate_checked",
                "status": smoke_res["status"],
                "regressions": smoke_res.get("regressions", []),
            },
            cfg,
        )
        if smoke_res["status"] != "pass":
            summary = "Benchmark check failed: " + "; ".join(
                smoke_res.get("regressions") or [smoke_res.get("error", "command failed")]
            )
            messages.append(summary)
            if smoke_cfg.get("strict"):
                block_reasons.append(summary)

    if block_reasons:
        print(
            json.dumps(
                {
                    "decision": "block",
                    "reason": " | ".join(block_reasons),
                }
            )
        )
        return 0

    if messages:
        print(json.dumps({"systemMessage": "\n".join(messages)}))
    return 0


def main() -> int:
    if len(sys.argv) < 2:
        return 0
    mode = sys.argv[1]
    payload = _read_stdin_json()
    if mode == "pre-tool":
        return handle_pre_tool(payload)
    if mode == "post-tool":
        return handle_post_tool(payload)
    if mode == "stop":
        return handle_stop(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
