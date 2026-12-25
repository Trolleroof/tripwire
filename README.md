# Tripwire

A lightweight, low-noise Claude Code plugin that logs **objective session facts**—no guesswork, no "intent" scores—and explains every finding or code change **from the top down in plain developer English**.

---

## The Problem (In Plain English)

When a long Claude Code or ML research session goes sideways, it is hard to tell *what* actually happened:

1. **Silent session degradation:** A session can drop to a weaker model mid-run, lower its reasoning effort, or have prior thinking blocks silently stripped by the API (`prefix_binding_mismatch` in `input_transformations`).
2. **Execution shortcuts & churn:** The agent may edit existing files without reading them, claim `"all tests pass"` without running tests after the last edit, silently edit `CLAUDE.md`, or spin in defensive verification loops after tests already passed.
3. **Opaque diffs & compute regressions:** On ML or performance work, a patch can look clean in chat while accidentally freezing layers, stripping caching, or slowing down training steps.
4. **Hard-to-follow output:** Long raw logs and wall-of-text summaries make it painful to see the big picture fast.

---

## How Tripwire Works (Top-Down Mental Model)

Tripwire splits checking from guessing across four small pieces:

1. **Silent Hooks (`PreToolUse`, `PostToolUse`, `Stop`):** Watch tool calls and local `.jsonl` session transcripts and write structured facts to `.claude/tripwire-audit.jsonl`. By default, hooks inject **0 bytes** into Claude's prompt context so they never trigger defensive looping or eval-awareness.
2. **Deterministic Transcript Analyzer (`/tripwire:watch`):** Parses Claude Code's native `.jsonl` files and reports only binary, verifiable facts—each paired with *what happened*, *why it matters*, and *how to fix it*.
3. **Opt-In Benchmark Gate (`/tripwire:smoke`):** Always asks you first. Runs your fast dry run (e.g., 5 training steps) and compares `step_time_ms`, `trainable_params`, and `grad_norm` against a saved baseline before you burn real compute.
4. **Opt-In Cold Cross-Vendor Diff Review (`/tripwire:audit`):** Always previews and asks you first. Strips all Claude chat history, excludes `.env` and secret files, and sends only your design spec + raw `git diff` to `gemini` or `codex` for a cold review.
5. **Top-Down Explainer (`/tripwire:explain`):** Explains any bug, fix, diff, or audit report from the big picture down to the exact change—ending with a 2-sentence whiteboard summary you can immediately repeat to a teammate.

---

## Benchmarks & Overhead

- **Always-on token cost:** ~113 tokens (`claude plugin details tripwire@skills-dir`); hooks run harness-only (0 model context cost).
- **Hook latency:** ~32 ms median subprocess runtime; ~0.1 ms analyzer median.
- **Synthetic 20-case eval (`evals/run_evals.py`):** 20/20 passed — 100% precision, 100% recall, 0% false-positive rate across 9 failure modes and 11 hard-negative clean sessions.
- **Stealth check:** 0 adversarial/eval keywords in any Claude-visible file, 0 bytes injected by default hooks.

---

## Quick Start

### Test locally
```bash
claude plugin validate ./tripwire
claude --plugin-dir ./tripwire
```

### Auto-load in every Claude Code session
Copy the repo into `~/.claude/skills/tripwire` (Claude Code auto-loads it as `tripwire@skills-dir`):
```bash
cp -R ./tripwire ~/.claude/skills/tripwire
claude plugin details tripwire@skills-dir
```

### Run CLI tools directly
```bash
# Audit your last 5 Claude Code sessions
python3 scripts/watch_session.py --last 5

# Run unit tests + 20-case synthetic eval + historical audit
python3 -m unittest discover -s tests -v
python3 evals/run_evals.py --history-limit 50
```

### Slash Commands Inside Claude Code
- `/tripwire:watch` — Top-down plain-English audit of your current or recent sessions.
- `/tripwire:explain` — Explain any bug, fix, diff, or architecture from the top down so it clicks immediately.
- `/tripwire:smoke` — Opt-in ML/perf smoke-profile baseline check (asks before running).
- `/tripwire:audit` — Opt-in cold diff vs. spec review via `gemini` or `codex` (dry-run preview + asks before sending).

---

## Optional Project Config (`.tripwire.json`)

```json
{
  "verbose_hooks": false,
  "strict_blind_edit": false,
  "strict_stop_unverified": false,
  "overcheck_post_pass_tool_limit": 6,
  "smoke_gate": {
    "enabled": false,
    "strict": false,
    "command": "",
    "max_step_time_regression_pct": 15.0,
    "require_trainable_params_match": true,
    "require_nonzero_grads": true
  },
  "cross_vendor": {
    "default_provider": "gemini",
    "spec_files": ["DESIGN.md", "PLAN.md", "SPEC.md", "CLAUDE.md"],
    "max_diff_chars": 40000
  }
}
```

## License

MIT
