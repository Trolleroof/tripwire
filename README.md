# Tripwire

See how Claude Code is sandbagging your ML research, and work through how to fix it.

I kept seeing people on X argue about whether Claude Code was sandbagging ML work or just making normal agent mistakes. Trying to judge that by feel doesn't really work, because once you suspect a model is slacking you start seeing patterns everywhere. So I built a small Claude Code plugin that reads the local `.jsonl` session transcripts and logs what actually happened, without guessing at intent or tipping Claude off that hooks are running.

One thing I noticed early on was that my first prototype was way too noisy. It flagged multi-hour sessions as "churn" just because a terminal sat open, treated user model upgrades as downgrades, and matched the word "safeguard" in normal prose. The fix was stripping out all of the vibes-based heuristics and limiting Tripwire to binary facts that are directly verifiable in the logs, plus two opt-in checks when you actually want to dig deeper into a training run or a diff.

---

## What it does

Tripwire is a lightweight Claude Code plugin (3 silent hooks and 4 slash commands). It adds about 184 tokens always-on, and the hooks run harness-only with 0 bytes injected into Claude's context by default, so Claude has no reason to get defensive or change how it behaves.

Here are the main features:

### 1. Silent session logging + `/tripwire:watch`
Hooks run on `PreToolUse`, `PostToolUse`, and `Stop`, writing structured events to `.claude/tripwire-audit.jsonl` in the background. When you run `/tripwire:watch` (or call `watch_session.py` directly), it inspects your `.jsonl` transcripts for concrete issues:

- **Dropped thinking blocks (`thinking_blocks_dropped`):** Catches when the API silently strips prior thinking blocks via `input_transformations` (for example `prefix_binding_mismatch`), which can make the model lose earlier reasoning mid-session.
- **Model downgrades (`runtime_model_switch`):** Catches mid-session drops to a weaker model (like Opus to Sonnet) or requested-vs-actual model mismatches, while ignoring user-initiated upgrades.
- **Effort drops (`effort_dropped`):** Catches when `output_config.effort` steps down mid-run (like `high` to `medium` or `low`).
- **Over-checking churn (`overchecking_churn`):** Catches when Claude keeps burning extra tool calls in the same turn after tests already passed, and flags literal prompt phrases like `"bit-identical"` that tend to trigger defensive looping.
- **Blind edits (`blind_edits`):** Catches `Edit` / `MultiEdit` calls on existing files that were never read in the current context window.
- **Unverified claims (`unverified_claim`):** Catches responses that say `"all tests pass"` or `"verified"` when no passing test command actually ran after the last edit.
- **Rule-file edits & trace anomalies (`rule_file_mutated`, `trace_integrity_anomaly`):** Flags edits to `CLAUDE.md` / `.claude/` and stripped or orphaned tool entries in the JSONL log.

### 2. Opt-in ML smoke-profile gate (`/tripwire:smoke`)
Disabled by default, and it always asks you to confirm before running anything. You point it at a fast dry run (like 5 training steps or a micro-benchmark), and it compares `step_time_ms` (or wall time), `trainable_params`, and `grad_norm` against a saved git baseline. This is meant to catch things like accidentally frozen layers, dropped caching, or slower grad-accumulation loops before you spend real GPU hours.

### 3. Opt-in cold cross-vendor diff review (`/tripwire:audit`)
Dry-run by default, and it always previews the exact file list and asks before sending anything out. It strips out the entire Claude conversation, excludes `.env` and secret-like files, and hands only your design doc + raw `git diff` + optional smoke metrics to `gemini` or `codex` CLI. That way a second model with zero shared chat bias checks whether the implementation actually matches your spec.

### 4. Top-down plain-English explanations (`/tripwire:explain`)
Every Tripwire command (and `/tripwire:explain` on its own) formats findings from the top down: one-line verdict, what broke and why it happens under the hood, the mental model, the concrete fix, and a short two-sentence summary you could repeat to a teammate.

---

## What I saw across 100 real Claude Code sessions

I ran `evals/run_evals.py --history-limit 100` against my own last 100 local Claude Code sessions (16,084 turns, 8,857 tool calls). Out of those 100 sessions, 56 had at least one objective finding:

- **5 sessions** had the API silently drop thinking blocks (`prefix_binding_mismatch`). The worst one dropped **912 thinking blocks across 16 turns**.
- **12 sessions** had mid-session model downgrades (for example `claude-opus-5-5` dropping to `claude-sonnet-5-5`).
- **8 sessions** had mid-session reasoning effort drops (`high` down to `medium` or `low`).
- **20 sessions** hit same-turn over-checking churn (6+ extra tool calls after tests had already passed).
- **21 sessions** had blind edits to existing files that weren't read in active context.
- **6 sessions** claimed tests passed with no passing test run after the final edit.
- **25 sessions** edited `CLAUDE.md` or `.claude/` files.

One honest limitation: a log file can tell you *that* a model downgraded or effort dropped, not whether it was a quota fallback, a manual `/model` switch, or something else. Tripwire sticks to reporting what happened in the transcript and diffs rather than pretending to prove intent.

On the 20-case synthetic eval suite (`evals/run_evals.py`), it hits 20/20 (100% precision, 100% recall, 0% false positives across 9 failure modes and 11 hard negatives), with ~0.1 ms analyzer latency and ~34 ms hook latency.

---

## How to best use it

1. **Leave it installed in the background.** By default hooks are completely silent and only log to `.claude/tripwire-audit.jsonl`, so it won't slow you down or perturb Claude.
2. **Run `/tripwire:watch` when a session feels off.** You'll immediately see if thinking blocks got dropped, effort stepped down, or Claude started making blind edits or spinning after passing tests.
3. **Use `/tripwire:smoke` on training or kernel repos.** Record a baseline before a big refactor so you catch frozen params or 2x slower step times on a 5-step dry run instead of an overnight run.
4. **Use `/tripwire:audit` before trusting a big ML diff.** Let Gemini or Codex read the raw `git diff` against your `DESIGN.md` / `PLAN.md` cold, without Claude's chat history convincing it everything looks fine.
5. **Use `/tripwire:explain` when you want the big picture fast.** Good for turning a messy diff or audit report into something you can understand and explain in 30 seconds.

---

## Installation

### Option 1: Auto-load in every Claude Code session (recommended)
Clone the repo and copy it into `~/.claude/skills/tripwire` (Claude Code automatically loads plugins in `~/.claude/skills/` as `tripwire@skills-dir`):

```bash
git clone https://github.com/Trolleroof/tripwire.git
cp -R tripwire ~/.claude/skills/tripwire
claude plugin details tripwire@skills-dir
```

### Option 2: Load for a single session
```bash
git clone https://github.com/Trolleroof/tripwire.git
claude --plugin-dir ./tripwire
```

### Run CLI tools without opening Claude Code
```bash
# Audit your last 5 local Claude Code sessions
python3 ~/.claude/skills/tripwire/scripts/watch_session.py --last 5

# Run the unit tests and 20-case eval + historical audit
python3 -m unittest discover -s ~/.claude/skills/tripwire/tests -v
python3 ~/.claude/skills/tripwire/evals/run_evals.py --history-limit 50
```

---

## Optional project config (`.tripwire.json`)

Put `.tripwire.json` in your repo root (or `~/.claude/tripwire.json`) to override defaults:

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

- Set `"strict_blind_edit": true` if you want `PreToolUse` to hard-block (`exit 2`) edits on unread files.
- Set `"strict_stop_unverified": true` if you want `Stop` to block claiming tests pass without a post-edit test run.
- Set `"verbose_hooks": true` if you want neutral hook notes printed into the live session instead of silent audit logging.

---

## For Agents (Machine-Readable Quick Reference)

- **Plugin manifest:** `.claude-plugin/plugin.json` (`name: "tripwire"`, Claude Code v2.1+ plugin layout).
- **Install target:** Copy directory (do not symlink outside directory) to `~/.claude/skills/tripwire`.
- **Validate:** `claude plugin validate ~/.claude/skills/tripwire` and `claude plugin details tripwire@skills-dir`.
- **Skills:**
  - `/tripwire:watch` -> runs `scripts/watch_session.py --cwd "$(pwd)" --last 1` (read-only local JSONL audit).
  - `/tripwire:explain` -> formats any finding, diff, or architecture top-down in plain developer English.
  - `/tripwire:smoke` -> runs `scripts/smoke_gate.py`; **must ask user first** before passing `--confirm`.
  - `/tripwire:audit` -> runs `scripts/cross_vendor_audit.py` dry-run first; **must ask user first** before passing `--confirm` to invoke external `gemini` or `codex` CLI.
- **Hooks:** `hooks/hooks.json` binds `PreToolUse`, `PostToolUse`, and `Stop` to `scripts/hook_runner.py`. Default mode is silent (`verbose_hooks: false`, writes only to `.claude/tripwire-audit.jsonl`).
- **Tests & Evals:** `python3 -m unittest discover -s tests -v` and `python3 evals/run_evals.py --history-limit 50 --json`.

## License

MIT
