---
name: audit
description: >
  Opt-in diff review helper that packages git diff and design docs for an external
  CLI review, then explains findings top-down in plain English. Asks user first.
---

# External Diff Review (Ask User First)

Packages local design docs, raw `git diff`, and optional benchmark metrics for an external CLI (`gemini` or `codex`) with zero conversation history. Always preview first and wait for user approval before sending.

## Step 1: Dry-Run Preview

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/cross_vendor_audit.py" --cwd "$(pwd)"
```

## Step 2: Confirm With User

Show the dry-run summary and confirm:
1. Target CLI (`gemini` or `codex`).
2. Exact diff files, spec files, smoke metric values, and character count (`.env` and secret-like files are excluded).

Wait for approval before passing `--confirm`.

## Step 3: Run Review (After Approval)

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/cross_vendor_audit.py" --cwd "$(pwd)" --provider <gemini|codex> --confirm
```

## Step 4: Present Findings Clearly

1. Show the external reviewer's verdict and numbered defects verbatim (never soften or omit findings).
2. Add a short **Top-Down Plain-English Summary** underneath:
   - **Big Picture:** One sentence on whether the diff matches the design spec.
   - **Problem -> Solution:** For each real defect, explain what broke, why it happens, and the concrete fix in plain developer English.
   - **Teammate Takeaway:** Two sentences summarizing the review so the user can act or explain it immediately.
