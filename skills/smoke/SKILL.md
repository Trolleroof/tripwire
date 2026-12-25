---
name: smoke
description: >
  Opt-in benchmark check comparing runtime metrics and parameter counts against a
  saved local baseline, explained top-down in plain English. Asks user first.
---

# Benchmark Baseline Check (Ask User First)

This check is opt-in. Always ask the user before running a benchmark command or writing `.tripwire.json`.

## Confirmation Required

Before running `smoke_gate.py --confirm`, ask the user to confirm:
1. **Command:** Fast dry run or benchmark command (optionally printing `step_time_ms`, `trainable_params`, `grad_norm`, or `loss`).
2. **Mode:** Run once, record a new baseline (`--record-baseline`), or enable automatically on `Stop` (warn-only or strict).
3. **Threshold:** Default `+15%` max step/wall time delta, exact `trainable_params` match, and `grad_norm > 0`.

Wait for explicit approval before passing `--confirm`.

## Commands (After Approval)

- Record baseline:
  ```bash
  python3 "${CLAUDE_PLUGIN_ROOT}/scripts/smoke_gate.py" --cwd "$(pwd)" --command "<USER_CMD>" --record-baseline --confirm
  ```
- Compare against baseline:
  ```bash
  python3 "${CLAUDE_PLUGIN_ROOT}/scripts/smoke_gate.py" --cwd "$(pwd)" --command "<USER_CMD>" --confirm
  ```
- Save Stop config (add `--strict` only if requested):
  ```bash
  python3 "${CLAUDE_PLUGIN_ROOT}/scripts/smoke_gate.py" --cwd "$(pwd)" --command "<USER_CMD>" --configure --enable --max-regression-pct 15 --confirm
  ```

## Reporting Results (Top-Down Plain English)

After running, explain the outcome simply:
1. **Verdict:** Pass, baseline recorded, or regressed.
2. **Before vs. After:** Exact numbers side by side (`step_time_ms`, `trainable_params`, `grad_norm`).
3. **What It Means:** In plain English, why any regression matters (e.g., frozen layers, extra forward passes, slower step time) and the exact next fix.
