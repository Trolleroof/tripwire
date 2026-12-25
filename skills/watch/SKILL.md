---
name: watch
description: >
  Summarize local session metrics, model and effort history, edit checks, and tool
  counts from project JSONL logs, explained top-down in plain developer English.
---

# Session Log Report

Run the local log summary script on project `.jsonl` session files and present the results from the top down in plain developer English.

## Steps

1. Run:
   ```bash
   python3 "${CLAUDE_PLUGIN_ROOT}/scripts/watch_session.py" --cwd "$(pwd)" --last 1
   ```
   Pass `--last N` or a specific `.jsonl` path when requested.

2. Present the output using this simple top-down structure so the developer understands immediately:
   - **One-Line Verdict:** Clean or flagged, plus the headline reason.
   - **What Happened (Plain English):** Explain each finding in simple terms — what occurred in the log, why it matters for code quality or compute cost, and the exact turn/file/count from the script. Never invent numbers or soften failures.
   - **How to Fix It:** Concrete, ordered steps to resolve each finding.
   - **Teammate Summary:** Two sentences summing up what went wrong and what fixes it.

3. If a follow-up benchmark check (`/tripwire:smoke`) or external diff review (`/tripwire:audit`) is useful, ask the user for approval first before running either.
