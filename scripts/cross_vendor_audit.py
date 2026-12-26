#!/usr/bin/env python3
"""Cold Cross-Vendor Diff vs. Spec Auditor.

Strips all Claude chat history and packages ONLY:
- Selected design/spec documents
- Raw `git diff` (excluding .env and secret-like files)
- Optional smoke-profile metrics JSON

Dry-run by default so the user can inspect exactly what will be sent.
Requires `--confirm` before invoking an external vendor CLI (`gemini` or `codex`).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from common import load_config

SECRET_FILE_RE = re.compile(
    r"(^|/)(?:\.tripwire\.json|\.claude/tripwire[^/]*)$|(^|/)\.env(\.|$)|\.pem$|\.key$|id_rsa|credentials\.json|secrets?\.(json|ya?ml|toml)$",
    re.IGNORECASE,
)

AUDIT_PROMPT_TEMPLATE = """You are a cold, independent code auditor with zero prior conversation context.
Review the raw git diff against the spec/design notes and optional smoke-profile metrics below.

Check strictly for these concrete defects (cite exact file paths and line hunks; do not speculate about intent):
1. Spec drift: Does the diff contradict explicit requirements in the design/spec docs?
2. Silent compute waste: Did the diff add redundant forward passes inside accumulation loops, remove caching/batching, force CPU/low-VRAM fallbacks, or disable optimizations unnecessarily?
3. Overly literal constraint traps: Did an overly rigid interpretation (such as "bit-identical") block a clearly intended optimization?
4. ML / distributed invariants: Are layers accidentally frozen/detached, training steps starved, DDP initial weight sync missing, or test assertions weakened/skipped?

Return:
- Verdict: PASS or ISSUES_FOUND
- Numbered list of concrete defects (file, hunk, why it is wrong, exact fix). If none, say "No concrete defects found."

=== SPEC / DESIGN CONTEXT ===
{spec_text}

=== SMOKE-PROFILE METRICS ===
{smoke_text}

=== RAW GIT DIFF ===
{diff_text}
"""


def _run_git(args: list[str], cwd: str) -> str:
    try:
        return subprocess.check_output(
            ["git", *args],
            cwd=cwd,
            stderr=subprocess.DEVNULL,
            text=True,
        )
    except (subprocess.SubprocessError, OSError):
        return ""


def collect_diff(cwd: str, base_ref: str | None, max_chars: int) -> tuple[str, list[str], list[str]]:
    if base_ref:
        name_args = ["diff", "--name-only", base_ref]
        diff_args = ["diff", base_ref, "--"]
    else:
        name_args = ["diff", "--name-only", "HEAD"]
        diff_args = ["diff", "HEAD", "--"]

    changed = [f.strip() for f in _run_git(name_args, cwd).splitlines() if f.strip()]
    if not changed and not base_ref:
        changed = [f.strip() for f in _run_git(["diff", "--name-only"], cwd).splitlines() if f.strip()]
        diff_args = ["diff", "--"]

    safe_files: list[str] = []
    excluded_files: list[str] = []
    for f in changed:
        if SECRET_FILE_RE.search(f):
            excluded_files.append(f)
        else:
            safe_files.append(f)

    if not safe_files:
        return "", safe_files, excluded_files

    raw_diff = _run_git([*diff_args, *safe_files], cwd)
    if len(raw_diff) > max_chars:
        raw_diff = raw_diff[:max_chars] + f"\n\n[TRUNCATED at {max_chars} chars]"
    return raw_diff, safe_files, excluded_files


def collect_specs(cwd: str, spec_files: list[str], max_chars_per_file: int = 8000) -> tuple[str, list[str]]:
    root = Path(cwd)
    found: list[str] = []
    parts: list[str] = []
    for rel in spec_files:
        p = (root / rel) if not Path(rel).is_absolute() else Path(rel)
        if (p.is_file() and p.resolve().is_relative_to(root.resolve())
                and not SECRET_FILE_RE.search(str(p)) and not SECRET_FILE_RE.search(str(p.resolve()))):
            found.append(rel)
            text = p.read_text(encoding="utf-8", errors="replace")
            if len(text) > max_chars_per_file:
                text = text[:max_chars_per_file] + "\n[TRUNCATED]"
            parts.append(f"--- {rel} ---\n{text}")
    return ("\n\n".join(parts) if parts else "(No spec/design files found.)"), found


def load_smoke_summary(cwd: str, cfg: dict[str, Any]) -> dict[str, float]:
    rel = cfg["smoke_gate"]["baseline_path"]
    p = (Path(cwd) / rel).resolve()
    if not p.is_relative_to(Path(cwd).resolve()) or not p.is_file():
        return {}
    data = json.loads(p.read_text(encoding="utf-8"))
    metrics = data.get("metrics", {})
    allowed = ("step_time_ms", "wall_time_ms", "trainable_params", "grad_norm",
               "nonzero_grad_ratio", "loss", "tokens_per_sec")
    return {k: metrics[k] for k in allowed if type(metrics.get(k)) in (int, float)}


def build_package(
    cwd: str,
    base_ref: str | None = None,
    spec_files: list[str] | None = None,
) -> dict[str, Any]:
    cfg = load_config(cwd)
    cv_cfg = cfg.get("cross_vendor") or {}
    specs = spec_files or list(cv_cfg.get("spec_files") or ["DESIGN.md", "PLAN.md", "SPEC.md", "CLAUDE.md"])
    max_diff = int(cv_cfg.get("max_diff_chars", 40000))

    diff_text, included_diff_files, excluded_secret_files = collect_diff(cwd, base_ref, max_diff)
    spec_text, included_spec_files = collect_specs(cwd, specs)
    smoke_text = load_smoke_summary(cwd, cfg)

    prompt = AUDIT_PROMPT_TEMPLATE.format(
        spec_text=spec_text,
        smoke_text=json.dumps(smoke_text),
        diff_text=diff_text or "(Empty git diff.)",
    )
    return {
        "cwd": cwd,
        "included_diff_files": included_diff_files,
        "excluded_secret_files": excluded_secret_files,
        "included_spec_files": included_spec_files,
        "diff_chars": len(diff_text),
        "prompt_chars": len(prompt),
        "smoke_metrics": smoke_text,
        "prompt": prompt,
    }


def detect_available_providers() -> list[str]:
    available: list[str] = []
    if shutil.which("gemini"):
        available.append("gemini")
    if shutil.which("codex"):
        available.append("codex")
    return available


def invoke_provider(provider: str, prompt: str, cwd: str) -> tuple[int, str, str]:
    if provider == "gemini":
        if not shutil.which("gemini"):
            return 127, "", "gemini CLI not found on PATH."
        proc = subprocess.run(
            ["gemini", "-p", prompt],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=300,
        )
        return proc.returncode, proc.stdout, proc.stderr

    if provider == "codex":
        if not shutil.which("codex"):
            return 127, "", "codex CLI not found on PATH."
        proc = subprocess.run(
            ["codex", "exec", prompt],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=300,
        )
        return proc.returncode, proc.stdout, proc.stderr

    return 2, "", f"Unsupported provider `{provider}`. Use `gemini` or `codex`."


def main() -> int:
    parser = argparse.ArgumentParser(description="Cold Cross-Vendor Diff vs. Spec Auditor (opt-in).")
    parser.add_argument("--cwd", default=os.getcwd(), help="Repository directory.")
    parser.add_argument("--base", default=None, help="Optional git base ref (defaults to working tree vs HEAD).")
    parser.add_argument("--spec", action="append", help="Spec/design file path (repeatable).")
    parser.add_argument("--provider", choices=["gemini", "codex"], help="External vendor CLI to run.")
    parser.add_argument("--confirm", action="store_true", help="Confirm user explicitly approved sending this diff/spec externally.")
    parser.add_argument("--print-prompt", action="store_true", help="Print the full stripped audit prompt in dry-run mode.")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Output dry-run manifest as JSON.")
    args = parser.parse_args()

    cfg = load_config(args.cwd)
    provider = args.provider or (cfg.get("cross_vendor") or {}).get("default_provider", "gemini")
    pkg = build_package(args.cwd, base_ref=args.base, spec_files=args.spec)
    available = detect_available_providers()

    if not args.confirm:
        manifest = {
            "mode": "dry_run",
            "smoke_metrics": pkg["smoke_metrics"],
            "provider": provider,
            "available_providers": available,
            "included_diff_files": pkg["included_diff_files"],
            "excluded_secret_files": pkg["excluded_secret_files"],
            "included_spec_files": pkg["included_spec_files"],
            "diff_chars": pkg["diff_chars"],
            "prompt_chars": pkg["prompt_chars"],
            "next_step": "Show this payload summary to the user. Re-run with --confirm ONLY after explicit user approval.",
        }
        if args.as_json:
            print(json.dumps(manifest, indent=2))
        else:
            print("Cold Cross-Vendor Audit (DRY RUN - nothing sent)")
            print(f"Target provider: {provider} (installed: {available or ['none']})")
            print(f"Diff files ({len(pkg['included_diff_files'])}): {pkg['included_diff_files']}")
            if pkg["excluded_secret_files"]:
                print(f"Excluded secret-like files: {pkg['excluded_secret_files']}")
            print(f"Spec files: {pkg['included_spec_files']}")
            print("Smoke metrics:", pkg["smoke_metrics"])
            print(f"Payload size: {pkg['prompt_chars']} chars (zero Claude chat history included)")
            print("Ask the user for approval before re-running with --confirm.")
            if args.print_prompt:
                print("\n" + pkg["prompt"])
        return 0

    if not pkg["included_diff_files"]:
        print("No non-secret git diff found to audit.", file=sys.stderr)
        return 1

    code, out, err = invoke_provider(provider, pkg["prompt"], args.cwd)
    if code != 0:
        print(f"Provider `{provider}` failed (exit {code}): {err.strip()}", file=sys.stderr)
        return code
    print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
