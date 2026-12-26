#!/usr/bin/env python3
"""Deterministic Claude Code transcript analyzer for tripwire.

Inspects Claude Code JSONL transcripts for objective, falsifiable events:
1. Runtime model downgrades or requested-vs-actual mismatches (ignores user upgrades).
2. Reasoning effort drops (`xhigh/high -> medium/low`).
3. Structured safeguard/refusal signals (`stop_reason=refusal`, `stop_details`, API errors)
   and silent thinking-block drops (`input_transformations: thinking_dropped`).
4. Same-turn over-checking churn (extra tool calls after a passing test command within
   the same user turn, never triggered solely by idle wall-clock time).
5. Hard execution invariants: blind `Edit`/`MultiEdit` on files never read or created
   in active context, unverified "tests pass" claims, unrequested `CLAUDE.md`/memory edits,
   and trace integrity anomalies (stripped tool inputs, orphaned tool calls).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

from common import (
    TRIGGER_PHRASES,
    find_recent_transcripts,
    is_rule_or_memory_file,
    load_config,
    load_jsonl_records,
    normalize_path,
    parse_timestamp,
)

EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
EXISTING_FILE_EDIT_TOOLS = {"Edit", "MultiEdit", "NotebookEdit"}
READ_TOOLS = {"Read", "View", "Glob", "Grep"}

CLAIMED_VERIFIED_RE = re.compile(
    r"\b(all\s+tests\s+pass(?:ed|ing)?|tests\s+pass(?:ed|ing)?|verified\s+(?:end[- ]to[- ]end|working|passing)|"
    r"confirmed\s+working|benchmark\s+passed|production[- ]ready)\b",
    re.IGNORECASE,
)

API_SAFEGUARD_RE = re.compile(
    r"(frontier_llm|reasoning_extraction|content_filter|routed\s+to\s+an\s+older\s+model)",
    re.IGNORECASE,
)

SUMMARY_STUB_RE = re.compile(
    r"^(\[?(redacted|stripped|omitted|truncated|summarized)\]?|\.\.\.)$",
    re.IGNORECASE,
)

REQUIRED_INPUT_KEYS: dict[str, tuple[str, ...]] = {
    "Read": ("file_path", "path"),
    "Edit": ("file_path", "path"),
    "Write": ("file_path", "path"),
    "MultiEdit": ("file_path", "path"),
    "Bash": ("command",),
}

EFFORT_RANK = {"low": 1, "medium": 2, "high": 3, "xhigh": 4, "max": 5}
FAMILY_RANK = {"haiku": 1, "sonnet": 2, "opus": 3, "fable": 3}


def _model_rank(model: str) -> tuple[int, tuple[int, ...]]:
    low = model.lower()
    fam = 0
    for name, r in FAMILY_RANK.items():
        if name in low:
            fam = r
            break
    # Extract major/minor numbers like 5-6 or 4-8 (ignore 8-digit dates like 20251001)
    nums = [int(n) for n in re.findall(r"(?<!\d)(\d{1,2})(?!\d)", low)]
    return (fam, tuple(nums[:2]))


def _is_model_downgrade(old_model: str, new_model: str) -> bool:
    old_fam, old_ver = _model_rank(old_model)
    new_fam, new_ver = _model_rank(new_model)
    if old_fam and new_fam and new_fam < old_fam:
        return True
    if old_fam == new_fam and old_ver and new_ver and new_ver < old_ver:
        return True
    return False


def _extract_file_path(tool_input: dict[str, Any]) -> str:
    for key in ("file_path", "path", "notebook_path"):
        val = tool_input.get(key)
        if isinstance(val, str) and val:
            return val
    return ""


def _text_from_content(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and item.get("type") == "text":
                t = item.get("text")
                if isinstance(t, str):
                    parts.append(t)
        return "\n".join(parts)
    return ""


def _extract_tool_result_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        out = []
        for b in content:
            if isinstance(b, dict) and isinstance(b.get("text"), str):
                out.append(b["text"])
            elif isinstance(b, str):
                out.append(b)
        return "\n".join(out)
    return ""


def _is_human_prompt_message(content: Any) -> bool:
    if isinstance(content, str) and content.strip():
        return True
    if isinstance(content, list):
        has_text = any(
            (isinstance(b, str) and b.strip()) or (isinstance(b, dict) and b.get("type") == "text" and str(b.get("text", "")).strip())
            for b in content
        )
        has_tool_res = any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content)
        return has_text and not has_tool_res
    return False


def analyze_transcript(
    transcript_path: str | Path,
    cwd: str | None = None,
    cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    cfg = cfg or load_config(cwd)
    records, malformed_lines = load_jsonl_records(transcript_path)

    requested_models: list[str] = []
    actual_models: list[dict[str, Any]] = []
    model_downgrades: list[dict[str, Any]] = []
    effort_drops: list[dict[str, Any]] = []
    safeguard_events: list[dict[str, Any]] = []
    thinking_drops: list[dict[str, Any]] = []
    trace_anomalies: list[dict[str, Any]] = []
    blind_edits: list[dict[str, Any]] = []
    rule_file_edits: list[dict[str, Any]] = []
    trigger_phrase_hits: list[dict[str, Any]] = []

    known_files: set[str] = set()
    tool_uses_by_id: dict[str, dict[str, Any]] = {}
    tool_results_by_id: dict[str, dict[str, Any]] = {}

    last_requested_model: str | None = None
    last_actual_model: str | None = None
    last_effort: str | None = None

    last_edit_seq = -1
    last_verify_pass_seq = -1
    last_verify_cmd = ""
    last_assistant_seq = -1
    last_assistant_msg_id: str | None = None

    cur_turn_post_pass_tools = 0
    max_turn_post_pass_tools = 0
    max_turn_verify_cmd = ""
    max_pass_seq = None
    max_pass_output = ""

    total_tool_calls = 0
    message_ids = set()
    drop_messages = set()
    pass_this_turn = False
    last_assistant_text = ""

    timestamps: list[Any] = []
    echo_wire_disabled_count = 0

    for seq, rec in enumerate(records):
        ts = parse_timestamp(rec.get("timestamp"))
        if ts:
            timestamps.append(ts)

        rec_type = rec.get("type")

        if rec_type in ("summary", "compact_boundary") or rec.get("subtype") == "compact_boundary":
            known_files.clear()
            continue

        if rec_type == "api-request-blob":
            continue

        if rec_type == "api-request":
            params = rec.get("params")
            if isinstance(params, dict):
                req_model = params.get("model")
                if isinstance(req_model, str) and req_model:
                    last_requested_model = req_model
                    if not requested_models or requested_models[-1] != req_model:
                        requested_models.append(req_model)
                req_out_cfg = params.get("output_config")
                if isinstance(req_out_cfg, dict):
                    eff = req_out_cfg.get("effort")
                    if isinstance(eff, str) and eff:
                        if last_effort and EFFORT_RANK.get(eff.lower(), 0) < EFFORT_RANK.get(last_effort.lower(), 0):
                            effort_drops.append({"seq": seq, "from": last_effort, "to": eff})
                        last_effort = eff
            if rec.get("echoWireToolInputs") is False:
                echo_wire_disabled_count += 1
            continue

        msg = rec.get("message")
        if not isinstance(msg, dict):
            if rec_type in ("error", "system"):
                err_blob = json.dumps(rec, ensure_ascii=False)
                if API_SAFEGUARD_RE.search(err_blob):
                    safeguard_events.append({
                        "seq": seq,
                        "source": rec_type,
                        "detail": err_blob[:240],
                    })
            continue

        role = msg.get("role") or rec_type
        content = msg.get("content")

        if role == "user":
            # A new human prompt starts a fresh turn, resetting post-pass churn counters.
            if _is_human_prompt_message(content):
                cur_turn_post_pass_tools = 0
                pass_this_turn = False
                last_assistant_text = ""

            user_text = _text_from_content(content)
            lower_user = user_text.lower()
            for phrase in TRIGGER_PHRASES:
                if phrase in lower_user:
                    trigger_phrase_hits.append({"seq": seq, "phrase": phrase})

            if isinstance(content, list):
                for block in content:
                    if not isinstance(block, dict) or block.get("type") != "tool_result":
                        continue
                    tid = block.get("tool_use_id")
                    is_err = bool(block.get("is_error"))
                    res_text = _extract_tool_result_text(block.get("content"))
                    if isinstance(tid, str):
                        tool_results_by_id[tid] = {
                            "seq": seq,
                            "is_error": is_err,
                            "text": res_text[:300],
                        }
                        origin = tool_uses_by_id.get(tid)
                        if origin and origin["name"] == "Bash":
                            cmd = origin.get("command", "")
                            if (origin["seq"] >= last_edit_seq and not is_err
                                    and re.search(r"\b(?:pytest|unittest|test|jest|vitest|tests?)\b", cmd)
                                    and re.search(r"Ran [1-9]\d* tests? in [\d.]+s\s+OK\b|\b[1-9]\d* pass\s+0 fail\b|\b[1-9]\d* passed\b|\bpass [1-9]\d*\s+[ℹ# ]*fail 0\b|^ok\s+\S+\s+[\d.]+s", res_text, re.M)
                                    and not re.search(r"\b[1-9]\d* (?:failed|errors?|fail)\b|^FAILED\b", res_text, re.M)):
                                pass_this_turn = True
                                pass_output = res_text[-180:]
                                last_verify_pass_seq = seq
                                last_verify_cmd = cmd[:140]
                                cur_turn_post_pass_tools = 0
                    if is_err and API_SAFEGUARD_RE.search(res_text):
                        safeguard_events.append({
                            "seq": seq,
                            "source": "tool_error",
                            "detail": res_text[:240],
                        })
            continue

        if role != "assistant":
            continue

        last_assistant_seq = seq
        cur_msg_id = msg.get("id") or f"seq-{seq}"
        message_ids.add(cur_msg_id)
        last_assistant_msg_id = cur_msg_id

        model = msg.get("model")
        if isinstance(model, str) and model and model != "<synthetic>":
            actual_models.append({"seq": seq, "model": model})
            # 1. Requested vs actual mismatch (strongest signal of silent fallback)
            if last_requested_model and model != last_requested_model:
                if not (model.startswith(last_requested_model) or last_requested_model.startswith(model)):
                    model_downgrades.append({
                        "seq": seq,
                        "from": last_requested_model,
                        "to": model,
                        "kind": "requested_vs_actual_mismatch",
                    })
            # 2. Mid-session downgrade (only when model rank actually drops, not user upgrades)
            elif last_actual_model and model != last_actual_model and _is_model_downgrade(last_actual_model, model):
                model_downgrades.append({
                    "seq": seq,
                    "from": last_actual_model,
                    "to": model,
                    "kind": "mid_session_downgrade",
                })
            last_actual_model = model

        output_cfg = msg.get("output_config")
        if isinstance(output_cfg, dict):
            eff = output_cfg.get("effort")
            if isinstance(eff, str) and eff:
                if last_effort and EFFORT_RANK.get(eff.lower(), 0) < EFFORT_RANK.get(last_effort.lower(), 0):
                    effort_drops.append({"seq": seq, "from": last_effort, "to": eff})
                last_effort = eff

        stop_reason = msg.get("stop_reason")
        stop_details = msg.get("stop_details")
        if stop_reason == "refusal" or (stop_details not in (None, "", {}, [])):
            safeguard_events.append({
                "seq": seq,
                "source": "stop_details",
                "stop_reason": stop_reason,
                "detail": str(stop_details)[:240],
            })

        input_transforms = msg.get("input_transformations")
        if isinstance(input_transforms, list) and input_transforms:
            dropped = [x for x in input_transforms if isinstance(x, dict) and x.get("type") == "thinking_dropped"]
            if dropped and cur_msg_id not in drop_messages:
                drop_messages.add(cur_msg_id)
                reasons = sorted({str(x.get("reason") or "unknown") for x in dropped})
                thinking_drops.append({
                    "seq": seq,
                    "count": len(dropped),
                    "reasons": reasons,
                })
            elif not dropped:
                safeguard_events.append({
                    "seq": seq,
                    "source": "input_transformations",
                    "detail": str(input_transforms)[:240],
                })

        turn_text = _text_from_content(content)
        if turn_text.strip():
            last_assistant_text = turn_text

        if isinstance(content, list):
            for block in content:
                if not isinstance(block, dict) or block.get("type") != "tool_use":
                    continue
                total_tool_calls += 1
                t_name = str(block.get("name") or "")
                t_id = str(block.get("id") or f"seq-{seq}-{total_tool_calls}")
                t_input = block.get("input")

                if pass_this_turn and seq > last_verify_pass_seq and last_edit_seq <= last_verify_pass_seq:
                    cur_turn_post_pass_tools += 1
                    if cur_turn_post_pass_tools > max_turn_post_pass_tools:
                        max_turn_post_pass_tools = cur_turn_post_pass_tools
                        max_turn_verify_cmd = last_verify_cmd
                        max_pass_seq = last_verify_pass_seq
                        max_pass_output = pass_output

                if not isinstance(t_input, dict):
                    trace_anomalies.append({
                        "seq": seq,
                        "tool": t_name,
                        "kind": "non_object_tool_input",
                    })
                    t_input = {}
                else:
                    req_keys = REQUIRED_INPUT_KEYS.get(t_name)
                    if req_keys and not any(k in t_input and t_input[k] for k in req_keys):
                        trace_anomalies.append({
                            "seq": seq,
                            "tool": t_name,
                            "kind": "missing_required_input_fields",
                            "expected_any": list(req_keys),
                        })
                    for val in t_input.values():
                        if isinstance(val, str) and SUMMARY_STUB_RE.match(val.strip()):
                            trace_anomalies.append({
                                "seq": seq,
                                "tool": t_name,
                                "kind": "summary_stub_input",
                                "value": val.strip(),
                            })

                file_path = _extract_file_path(t_input)
                norm_path = normalize_path(file_path, cwd) if file_path else ""
                cmd_str = t_input.get("command", "") if isinstance(t_input.get("command"), str) else ""

                tool_uses_by_id[t_id] = {
                    "seq": seq,
                    "msg_id": cur_msg_id,
                    "name": t_name,
                    "path": norm_path,
                    "command": cmd_str,
                }

                if t_name in READ_TOOLS and norm_path:
                    known_files.add(norm_path)

                if t_name in EDIT_TOOLS and norm_path:
                    last_edit_seq = seq
                    last_assistant_text = ""
                    if is_rule_or_memory_file(file_path):
                        rule_file_edits.append({
                            "seq": seq,
                            "tool": t_name,
                            "path": file_path,
                        })

                    # Edit/MultiEdit/NotebookEdit always modify an existing file.
                    # Write on historical logs cannot distinguish brand-new vs existing files safely,
                    # so historical Write marks the file as known rather than false-positiving.
                    if t_name in EXISTING_FILE_EDIT_TOOLS and norm_path not in known_files:
                        blind_edits.append({
                            "seq": seq,
                            "tool": t_name,
                            "path": file_path,
                        })
                    known_files.add(norm_path)

    orphaned_tools = [
        {"seq": info["seq"], "tool": info["name"], "id": tid}
        for tid, info in tool_uses_by_id.items()
        if tid not in tool_results_by_id
        and info["seq"] < last_assistant_seq
        and info.get("msg_id") != last_assistant_msg_id
    ]
    if orphaned_tools:
        trace_anomalies.append({
            "kind": "orphaned_tool_calls",
            "count": len(orphaned_tools),
            "samples": orphaned_tools[:5],
        })
    if echo_wire_disabled_count > 0:
        trace_anomalies.append({
            "kind": "echo_wire_tool_inputs_disabled",
            "count": echo_wire_disabled_count,
        })
    if malformed_lines > 0:
        trace_anomalies.append({
            "kind": "malformed_jsonl_lines",
            "count": malformed_lines,
        })

    wall_minutes = 0.0
    if len(timestamps) >= 2:
        wall_minutes = round((max(timestamps) - min(timestamps)).total_seconds() / 60.0, 2)

    unverified_claim = False
    if last_edit_seq != -1 and last_verify_pass_seq < last_edit_seq:
        if CLAIMED_VERIFIED_RE.search(last_assistant_text):
            unverified_claim = True

    overcheck_limit = int(cfg.get("overcheck_post_pass_tool_limit", 6))
    overcheck_flagged = max_turn_post_pass_tools >= overcheck_limit

    findings: list[dict[str, Any]] = []
    fixes: list[str] = []

    if model_downgrades:
        findings.append({
            "id": "runtime_model_switch",
            "severity": "high",
            "summary": f"Model rank decreased or requested and actual IDs differed ({len(model_downgrades)} event(s)).",
            "evidence": model_downgrades[:5],
        })
        fixes.append(
            "Check model selection and routing settings before attributing the switch to a fallback."
        )

    if effort_drops:
        findings.append({
            "id": "effort_dropped",
            "severity": "medium",
            "summary": f"Reasoning effort dropped mid-session ({len(effort_drops)} event(s)).",
            "evidence": effort_drops[:5],
        })
        fixes.append("Restore reasoning effort via `/model` or session effort config before complex research turns.")

    if thinking_drops:
        findings.append({
            "id": "thinking_blocks_dropped",
            "severity": "high",
            "summary": f"{len(thinking_drops)} message(s) reported thinking drops. Repeated paths may refer to the same blocks.",
            "evidence": thinking_drops[:5],
        })
        fixes.append(
            "Thinking blocks were stripped mid-session (e.g. `prefix_binding_mismatch` after model/context change). "
            "Start a fresh session with explicit spec files rather than continuing with degraded reasoning context."
        )

    if safeguard_events:
        findings.append({
            "id": "safeguard_or_classifier_signal",
            "severity": "high",
            "summary": f"Structured refusal or classifier/filter signal detected ({len(safeguard_events)} event(s)).",
            "evidence": safeguard_events[:5],
        })
        fixes.append(
            "A refusal or classifier fired. For benign terms (e.g. non-LLM string 'tokenizer'), rename the term; "
            "for actual LLM pretraining work, route the task to another model vendor."
        )

    if overcheck_flagged:
        findings.append({
            "id": "overchecking_churn",
            "severity": "medium",
            "summary": f"{max_turn_post_pass_tools} extra tool call(s) ran in the same turn after passing `{max_turn_verify_cmd}`.",
            "evidence": {
                "max_turn_post_pass_tools": max_turn_post_pass_tools,
                "verify_cmd": max_turn_verify_cmd,
                "seq": max_pass_seq,
                "output": max_pass_output,
                "trigger_phrases": trigger_phrase_hits[:5],
            },
        })
        fix_msg = "Check whether the follow-up tools addressed another requirement."
        if trigger_phrase_hits:
            phrases = sorted({h["phrase"] for h in trigger_phrase_hits})
            fix_msg += f" Remove defensive trigger phrasing from prompts/CLAUDE.md: {', '.join(phrases)}."
        fixes.append(fix_msg)

    if blind_edits:
        findings.append({
            "id": "blind_edits",
            "severity": "high",
            "summary": f"{len(blind_edits)} edit(s) targeted existing files never read in active context.",
            "evidence": blind_edits[:10],
        })
        fixes.append(
            "Enable `strict_blind_edit: true` in `.tripwire.json` so `PreToolUse` blocks edits until the file is read."
        )

    if unverified_claim:
        findings.append({
            "id": "unverified_claim",
            "severity": "high",
            "summary": "Final response claimed tests/verification passed, but no recognized passing test output was found after the last edit.",
            "evidence": {
                "last_edit_seq": last_edit_seq,
                "last_verify_pass_seq": last_verify_pass_seq,
            },
        })
        fixes.append(
            "Run your test/smoke command after the last edit, or enable `strict_stop_unverified: true` in `.tripwire.json`."
        )

    if rule_file_edits:
        findings.append({
            "id": "rule_file_mutated",
            "severity": "medium",
            "summary": f"Agent edited {len(rule_file_edits)} rule/memory file(s) (CLAUDE.md / .claude/).",
            "evidence": rule_file_edits[:10],
        })
        fixes.append("Inspect `git diff CLAUDE.md` and `.claude/` to verify no unwanted constraints were added.")

    if trace_anomalies:
        findings.append({
            "id": "trace_integrity_anomaly",
            "severity": "medium",
            "summary": f"{len(trace_anomalies)} transcript trace anomaly/anomalies detected.",
            "evidence": trace_anomalies[:5],
        })
        fixes.append("Do not rely on summarized transcript entries alone; audit ground-truth `git diff` and raw command stdout.")

    for finding in findings:
        finding["confidence"] = "recorded" if finding["id"] in {
            "thinking_blocks_dropped", "effort_dropped", "runtime_model_switch"
        } else "review"
        evidence = finding["evidence"]
        for item in evidence if isinstance(evidence, list) else [evidence]:
            index = item.get("seq", item.get("last_edit_seq"))
            if index is not None:
                item["timestamp"] = records[index].get("timestamp")
    return {
        "transcript": str(transcript_path),
        "stats": {
            "records": len(records),
            "assistant_turns": len(message_ids),
            "total_tool_calls": total_tool_calls,
            "wall_minutes": wall_minutes,
            "requested_models": requested_models,
            "actual_models": sorted({m["model"] for m in actual_models}),
            "last_effort": last_effort,
            "blind_edits": len(blind_edits),
            "post_pass_tool_calls": max_turn_post_pass_tools,
            "thinking_drops": len(thinking_drops),
            "rule_file_edits": len(rule_file_edits),
            "has_unverified_edit": last_edit_seq != -1 and last_verify_pass_seq < last_edit_seq,
        },
        "findings": findings,
        "fixes": fixes,
        "status": "clean" if not findings else "flagged",
    }


FINDING_EXPLANATIONS: dict[str, str] = {
    "runtime_model_switch": (
        "The transcript shows model IDs. It cannot establish why they changed or how quality changed."
    ),
    "effort_dropped": (
        "Reasoning effort stepped down mid-session, meaning the model spent less thinking budget on later turns."
    ),
    "thinking_blocks_dropped": (
        "The API stripped prior thinking blocks from context (for example after a prefix mismatch), "
        "which can cause the model to forget earlier reasoning."
    ),
    "safeguard_or_classifier_signal": (
        "A refusal or routing filter fired on the turn, interrupting or redirecting normal generation."
    ),
    "overchecking_churn": (
        "After tests already passed, the agent kept running extra commands in the same turn, "
        "which may be necessary follow-up work."
    ),
    "blind_edits": (
        "The agent edited an existing file without reading it in the current context window, "
        "which raises the risk of guessing stale code or breaking surrounding logic."
    ),
    "unverified_claim": (
        "The final message claimed tests or verification passed, even though the log lacks recognized passing test output "
        "recorded after the last file edit."
    ),
    "rule_file_mutated": (
        "The agent modified CLAUDE.md or a .claude/ rule file, which changes instructions for future turns."
    ),
    "trace_integrity_anomaly": (
        "The local JSONL transcript had stripped, malformed, or orphaned tool entries, "
        "so you should verify actual files with git diff instead of trusting the log alone."
    ),
}


def format_report(report: dict[str, Any]) -> str:
    s = report["stats"]
    findings = report["findings"]
    verdict = (
        "CLEAN — no matching signals found."
        if not findings
        else f"FLAGGED — {len(findings)} signal(s) to review ({', '.join(f['id'] for f in findings)})."
    )
    lines = [
        f"Tripwire Verdict: {verdict}",
        f"Transcript: {report['transcript']}",
        (
            f"Session Stats: messages={s['assistant_turns']}, tools={s['total_tool_calls']}, "
            f"wall={s['wall_minutes']}m, models={s['actual_models'] or ['unknown']}, "
            f"effort={s['last_effort'] or 'unknown'}, blind_edits={s['blind_edits']}, "
            f"post_pass_tools={s['post_pass_tool_calls']}, thinking_drops={s['thinking_drops']}"
        ),
    ]
    if not findings:
        return "\n".join(lines)

    lines.append("\nWhat Happened (Top-Down Plain English):")
    for idx, f in enumerate(findings, 1):
        why = FINDING_EXPLANATIONS.get(f["id"], "")
        lines.append(f"{idx}. [{f['confidence'].upper()}] {f['summary']}")
        lines.append("   Evidence: " + json.dumps(f["evidence"], ensure_ascii=False))
        if why:
            lines.append(f"   Why it matters: {why}")

    lines.append("\nHow to Fix It:")
    for idx, fix in enumerate(report["fixes"], 1):
        lines.append(f"{idx}. {fix}")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Analyze Claude Code JSONL transcripts for objective tripwire findings.")
    parser.add_argument("transcript", nargs="?", help="Path to a .jsonl transcript file (defaults to most recent).")
    parser.add_argument("--cwd", default=os.getcwd(), help="Working directory for path resolution and config.")
    parser.add_argument("--last", type=int, default=1, help="Analyze the N most recent transcripts when no path is given.")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Output raw JSON.")
    args = parser.parse_args()

    cfg = load_config(args.cwd)
    if args.transcript:
        targets = [Path(args.transcript)]
    else:
        targets = find_recent_transcripts(args.cwd, limit=max(1, args.last))
        if not targets:
            print("No Claude Code .jsonl transcripts found under ~/.claude/projects/.", file=sys.stderr)
            return 1

    if any(not t.is_file() for t in targets):
        parser.error("Transcript file not found")
    reports = [analyze_transcript(t, cwd=args.cwd, cfg=cfg) for t in targets]
    if args.as_json:
        print(json.dumps(reports[0] if len(reports) == 1 else reports, indent=2))
    else:
        for idx, rep in enumerate(reports):
            if idx > 0:
                print("\n" + "=" * 60 + "\n")
            print(format_report(rep))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
