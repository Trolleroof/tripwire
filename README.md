# Tripwire

Is Claude Code sandbagging your ML research? Check the logs, see what happened, and figure out how to fix it.

I wanted to see how often Claude told me tests passed without running them. The first version flagged six sessions. When I checked the actual output, all six had passing tests. In one case, Bun reported 216 passes and zero failures. My parser had missed the format.

So I changed Tripwire to show the evidence behind each flag. You can check the command and output yourself before deciding whether anything needs fixing.

## How I use it

- **`/tripwire:watch`** checks the latest session in this project. It shows model and effort changes, thinking-drop notices, edits without a recorded read, and tool calls after a passing check. The three hooks log findings locally in `.claude/tripwire-audit.jsonl` and stay quiet by default.
- **`/tripwire:smoke`** compares a short training run against a saved baseline. Have your command print `step_time_ms`, `trainable_params` and `grad_norm`. Automatic runs need local approval for the exact directory and command. Re-enable them after upgrading from 0.1.0.
- **`/tripwire:audit`** previews a tracked Git diff, design files and selected numeric smoke metrics before asking to send them to Gemini or Codex. Review the payload for sensitive content. Filename filters can miss secrets in source code.
- **`/tripwire:explain`** walks through the problem, the proposed fix and how to check whether it worked.

## What I found in 100 sessions

I reran the analyzer on 100 recent local sessions covering 6,919 assistant messages and 7,076 tool calls. Half had at least one flag. These counts overlap.

- 8 sessions showed a lower-ranked model or a mismatch with the requested model. 8 showed an effort decrease.
- 6 had thinking-drop notices. Multiple transcript rows can describe a single response, so I count affected messages. My earlier claim of 912 distinct lost blocks was wrong.
- 28 had at least six more tool calls after a passing check in the same turn. Some of those calls may have been necessary.
- 15 had edits without a recorded read or prior write. 21 touched rules or memory files.
- 0 ended with a recognized verification claim that lacked matching test evidence.

These are my own sessions across projects. The logs can't tell me why a model changed or whether the change hurt my results. Shell edits, custom test runners and truncated logs can still fool the analyzer.

## Installation

Requires Claude Code, Git and Python 3.9 or newer.

### Option 1: Auto-load in every Claude Code session (recommended)
Clone the repo and copy it into `~/.claude/skills/tripwire` (Claude Code automatically loads plugins in `~/.claude/skills/` as `tripwire@skills-dir`):

```bash
git clone https://github.com/Trolleroof/tripwire.git
mkdir -p ~/.claude/skills/tripwire
cp -R tripwire/. ~/.claude/skills/tripwire/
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

<details>
<summary>Optional configuration</summary>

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

</details>

## For agents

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
