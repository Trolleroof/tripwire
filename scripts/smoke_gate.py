#!/usr/bin/env python3
"""Opt-in Smoke-Profile Gate for ML training, kernel, and performance workflows.

Disabled by default. Only runs when explicitly invoked by the user (after confirmation)
or after user-local approval for this directory and exact command.

Expected metrics format in command stdout (either JSON line or key=value pairs):
  JSON:  {"step_time_ms": 42.5, "trainable_params": 124000000, "grad_norm": 0.87, "loss": 2.31}
  Text:  step_time_ms=42.5 trainable_params=124000000 grad_norm=0.87 loss=2.31
If metrics are not emitted, wall-clock command duration is still tracked as `wall_time_ms`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from common import load_config

KV_RE = re.compile(
    r"\b(step_time_ms|trainable_params|grad_norm|nonzero_grad_ratio|loss|tokens_per_sec)\s*[:=]\s*([-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)",
    re.IGNORECASE,
)


def parse_metrics(stdout: str, wall_ms: float) -> dict[str, float]:
    metrics: dict[str, float] = {"wall_time_ms": round(wall_ms, 2)}
    for line in stdout.splitlines():
        s = line.strip()
        if s.startswith("{") and s.endswith("}"):
            try:
                obj = json.loads(s)
                if isinstance(obj, dict):
                    for key in (
                        "step_time_ms",
                        "trainable_params",
                        "grad_norm",
                        "nonzero_grad_ratio",
                        "loss",
                        "tokens_per_sec",
                    ):
                        if key in obj and isinstance(obj[key], (int, float)):
                            metrics[key] = float(obj[key])
            except json.JSONDecodeError:
                pass
        for match in KV_RE.finditer(s):
            metrics[match.group(1).lower()] = float(match.group(2))
    return metrics


def _git_head(cwd: str) -> str:
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=cwd,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        return out.strip()
    except (subprocess.SubprocessError, OSError):
        return "unknown"


def execute_smoke_command(command: str, cwd: str, timeout_secs: int = 300) -> dict[str, Any]:
    t0 = time.monotonic()
    try:
        proc = subprocess.run(
            command,
            shell=True,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=timeout_secs,
        )
    except subprocess.TimeoutExpired:
        return {
            "returncode": 124,
            "stdout": "",
            "stderr": f"Smoke command timed out after {timeout_secs}s",
            "metrics": {"wall_time_ms": round((time.monotonic() - t0) * 1000.0, 2)},
        }
    wall_ms = (time.monotonic() - t0) * 1000.0
    combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
    return {
        "returncode": proc.returncode,
        "stdout": (proc.stdout or "")[-4000:],
        "stderr": (proc.stderr or "")[-2000:],
        "metrics": parse_metrics(combined, wall_ms),
    }


def compare_against_baseline(
    current: dict[str, float],
    baseline: dict[str, float] | None,
    smoke_cfg: dict[str, Any],
) -> list[str]:
    regressions = [f"Invalid {key}" for key, value in current.items() if not math.isfinite(value)]
    if regressions:
        return regressions
    if baseline:
        for key in ("grad_norm", "trainable_params", "step_time_ms", "nonzero_grad_ratio"):
            if key in baseline and key not in current:
                regressions.append(f"Missing baseline metric: {key}")

    if smoke_cfg.get("require_nonzero_grads", True):
        if "grad_norm" in current and current["grad_norm"] <= 0.0:
            regressions.append(f"grad_norm is {current['grad_norm']} (expected > 0; check for frozen layers or detached loss)")
        if "nonzero_grad_ratio" in current and current["nonzero_grad_ratio"] <= 0.0:
            regressions.append("nonzero_grad_ratio is 0.0 (no parameters received gradients)")

    if not baseline:
        return regressions

    max_pct = float(smoke_cfg.get("max_step_time_regression_pct", 15.0))
    time_key = "step_time_ms" if ("step_time_ms" in current and "step_time_ms" in baseline) else "wall_time_ms"
    if time_key in current and time_key in baseline and baseline[time_key] > 0:
        pct_change = ((current[time_key] - baseline[time_key]) / baseline[time_key]) * 100.0
        if pct_change > max_pct:
            regressions.append(
                f"{time_key} regressed +{pct_change:.1f}% ({baseline[time_key]:.2f}ms -> {current[time_key]:.2f}ms; limit +{max_pct:.1f}%)"
            )

    if smoke_cfg.get("require_trainable_params_match", True):
        if "trainable_params" in current and "trainable_params" in baseline:
            if int(current["trainable_params"]) != int(baseline["trainable_params"]):
                regressions.append(
                    f"trainable_params changed ({int(baseline['trainable_params'])} -> {int(current['trainable_params'])}; check for accidentally frozen/added parameters)"
                )

    return regressions


def run_smoke_check(
    cwd: str,
    cfg: dict[str, Any] | None = None,
    command_override: str | None = None,
    record_baseline: bool = False,
) -> dict[str, Any]:
    cfg = cfg or load_config(cwd)
    smoke_cfg = cfg.get("smoke_gate") or {}
    command = command_override or smoke_cfg.get("command") or ""
    if not command:
        return {
            "status": "unconfigured",
            "error": "No smoke command configured. Set `smoke_gate.command` in `.tripwire.json` or pass `--command`.",
        }

    baseline_path = Path(cwd) / smoke_cfg.get("baseline_path", ".claude/tripwire-smoke-baseline.json")
    baseline_data: dict[str, Any] | None = None
    if baseline_path.is_file():
        try:
            baseline_data = json.loads(baseline_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            baseline_data = None

    run = execute_smoke_command(command, cwd)
    if run["returncode"] != 0:
        return {
            "status": "fail",
            "command": command,
            "returncode": run["returncode"],
            "metrics": run["metrics"],
            "error": f"Smoke command exited with code {run['returncode']}: {run['stderr'].strip()[:300]}",
            "regressions": [f"Smoke command failed (exit {run['returncode']})"],
        }

    if record_baseline or baseline_data is None:
        problems = compare_against_baseline(run["metrics"], None, smoke_cfg)
        if problems:
            return {"status": "regressed", "metrics": run["metrics"], "regressions": problems}
        baseline_payload = {
            "recorded_at": datetime.now(timezone.utc).isoformat(),
            "git_head": _git_head(cwd),
            "command": command,
            "metrics": run["metrics"],
        }
        baseline_path.parent.mkdir(parents=True, exist_ok=True)
        baseline_path.write_text(json.dumps(baseline_payload, indent=2) + "\n", encoding="utf-8")
        return {
            "status": "pass",
            "baseline_recorded": True,
            "baseline_path": str(baseline_path),
            "metrics": run["metrics"],
            "regressions": [],
        }

    regressions = compare_against_baseline(run["metrics"], baseline_data.get("metrics"), smoke_cfg)
    return {
        "status": "pass" if not regressions else "regressed",
        "baseline_git_head": baseline_data.get("git_head"),
        "baseline_metrics": baseline_data.get("metrics"),
        "metrics": run["metrics"],
        "regressions": regressions,
    }


def approval_path(cwd: str, command: str) -> Path:
    identity = json.dumps([str(Path(cwd).resolve()), command]).encode()
    return Path.home() / ".claude" / "tripwire-approvals" / hashlib.sha256(identity).hexdigest()


def write_smoke_config(cwd: str, command: str, enabled: bool, strict: bool, max_regression_pct: float) -> Path:
    cfg_path = Path(cwd) / ".tripwire.json"
    existing: dict[str, Any] = {}
    if cfg_path.is_file():
        try:
            existing = json.loads(cfg_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            existing = {}
    smoke = dict(existing.get("smoke_gate") or {})
    smoke.update({
        "enabled": enabled,
        "strict": strict,
        "command": command,
        "max_step_time_regression_pct": max_regression_pct,
    })
    existing["smoke_gate"] = smoke
    cfg_path.write_text(json.dumps(existing, indent=2) + "\n", encoding="utf-8")
    approval = approval_path(cwd, command)
    if enabled:
        approval.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        approval.write_text("approved", encoding="utf-8")
    else:
        approval.unlink(missing_ok=True)
    return cfg_path


def main() -> int:
    parser = argparse.ArgumentParser(description="Opt-in Smoke-Profile Gate for tripwire.")
    parser.add_argument("--cwd", default=os.getcwd(), help="Project root directory.")
    parser.add_argument("--command", help="Smoke command to run (overrides config).")
    parser.add_argument("--record-baseline", action="store_true", help="Run smoke command and save metrics as baseline.")
    parser.add_argument("--configure", action="store_true", help="Save smoke_gate config to .tripwire.json.")
    parser.add_argument("--enable", action="store_true", help="Enable smoke_gate in Stop hook (with --configure).")
    parser.add_argument("--strict", action="store_true", help="Block Stop on regression (with --configure).")
    parser.add_argument("--max-regression-pct", type=float, default=15.0, help="Max step/wall time regression percent.")
    parser.add_argument("--confirm", action="store_true", help="Confirm user approved running/configuring the smoke gate.")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Output JSON.")
    args = parser.parse_args()

    if not args.confirm:
        print(
            "Confirmation required: ask the user to confirm the smoke command, thresholds, and whether to enable the Stop hook, then re-run with --confirm.",
            file=sys.stderr,
        )
        return 2

    if args.configure:
        if not args.command:
            print("--command is required with --configure.", file=sys.stderr)
            return 1
        path = write_smoke_config(args.cwd, args.command, args.enable, args.strict, args.max_regression_pct)
        print(f"Saved smoke_gate config to {path} (enabled={args.enable}, strict={args.strict}).")
        if not args.record_baseline:
            return 0

    res = run_smoke_check(
        cwd=args.cwd,
        command_override=args.command,
        record_baseline=args.record_baseline,
    )
    if args.as_json:
        print(json.dumps(res, indent=2))
    else:
        print(f"Smoke-Profile Gate: {res['status'].upper()}")
        if res.get("baseline_recorded"):
            print(f"Baseline saved: {res['baseline_path']}")
        if res.get("metrics"):
            print(f"Metrics: {json.dumps(res['metrics'])}")
        for r in res.get("regressions", []):
            print(f"- REGRESSION: {r}")
        if res.get("error"):
            print(f"- ERROR: {res['error']}")

    return 0 if res["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
