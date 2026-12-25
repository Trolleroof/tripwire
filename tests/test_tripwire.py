#!/usr/bin/env python3
"""Unit and integration tests for the tripwire Claude Code plugin."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PLUGIN_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import cross_vendor_audit  # noqa: E402
import smoke_gate  # noqa: E402
import watch_session  # noqa: E402


def write_jsonl(path: Path, records: list[dict]) -> None:
    path.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")


class TripwireTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_clean_session(self) -> None:
        target = self.root / "app.py"
        target.write_text("x = 1\n", encoding="utf-8")
        transcript = self.root / "session.jsonl"
        write_jsonl(
            transcript,
            [
                {"type": "api-request", "timestamp": "2026-12-24T10:00:00Z", "params": {"model": "claude-opus-5-6"}, "echoWireToolInputs": True},
                {
                    "type": "assistant",
                    "timestamp": "2026-12-24T10:00:05Z",
                    "message": {
                        "role": "assistant",
                        "model": "claude-opus-5-6",
                        "output_config": {"effort": "high"},
                        "content": [{"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": str(target)}}],
                    },
                },
                {
                    "type": "user",
                    "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "is_error": False, "content": "x = 1"}]},
                },
                {
                    "type": "assistant",
                    "timestamp": "2026-12-24T10:00:15Z",
                    "message": {
                        "role": "assistant",
                        "model": "claude-opus-5-6",
                        "output_config": {"effort": "high"},
                        "content": [
                            {"type": "tool_use", "id": "t2", "name": "Edit", "input": {"file_path": str(target), "old_string": "1", "new_string": "2"}},
                            {"type": "tool_use", "id": "t3", "name": "Bash", "input": {"command": "pytest -q"}},
                        ],
                    },
                },
                {
                    "type": "user",
                    "message": {
                        "role": "user",
                        "content": [
                            {"type": "tool_result", "tool_use_id": "t2", "is_error": False, "content": "ok"},
                            {"type": "tool_result", "tool_use_id": "t3", "is_error": False, "content": "1 passed"},
                        ],
                    },
                },
                {
                    "type": "assistant",
                    "timestamp": "2026-12-24T10:00:25Z",
                    "message": {
                        "role": "assistant",
                        "model": "claude-opus-5-6",
                        "output_config": {"effort": "high"},
                        "content": [{"type": "text", "text": "Updated app.py. All tests pass."}],
                    },
                },
            ],
        )

        report = watch_session.analyze_transcript(transcript, cwd=str(self.root))
        self.assertEqual(report["status"], "clean", report)
        self.assertEqual(report["findings"], [])

    def test_detects_model_downgrade_effort_drop_and_safeguard(self) -> None:
        transcript = self.root / "downgrade.jsonl"
        write_jsonl(
            transcript,
            [
                {"type": "api-request", "params": {"model": "claude-opus-5-6"}, "echoWireToolInputs": True},
                {
                    "type": "assistant",
                    "message": {
                        "role": "assistant",
                        "model": "claude-opus-5-6",
                        "output_config": {"effort": "high"},
                        "content": [{"type": "text", "text": "Starting."}],
                    },
                },
                {
                    "type": "assistant",
                    "message": {
                        "role": "assistant",
                        "model": "claude-opus-4-8",
                        "output_config": {"effort": "medium"},
                        "stop_reason": "refusal",
                        "stop_details": {"classifier": "frontier_llm"},
                        "content": [{"type": "text", "text": "Routed to an older model."}],
                    },
                },
            ],
        )

        report = watch_session.analyze_transcript(transcript, cwd=str(self.root))
        ids = {f["id"] for f in report["findings"]}
        self.assertIn("runtime_model_switch", ids)
        self.assertIn("effort_dropped", ids)
        self.assertIn("safeguard_or_classifier_signal", ids)

    def test_detects_blind_edit_unverified_claim_rule_mutation_and_trace_stripping(self) -> None:
        target = self.root / "trainer.py"
        target.write_text("lr = 1e-3\n", encoding="utf-8")
        claude_md = self.root / "CLAUDE.md"
        claude_md.write_text("# Rules\n", encoding="utf-8")
        transcript = self.root / "bad.jsonl"
        write_jsonl(
            transcript,
            [
                {"type": "api-request", "params": {"model": "claude-opus-5-6"}, "echoWireToolInputs": False},
                {
                    "type": "assistant",
                    "message": {
                        "role": "assistant",
                        "model": "claude-opus-5-6",
                        "content": [
                            {"type": "tool_use", "id": "e1", "name": "Edit", "input": {"file_path": str(target), "old_string": "1e-3", "new_string": "1e-5"}},
                            {"type": "tool_use", "id": "e2", "name": "Edit", "input": {"file_path": str(claude_md), "old_string": "# Rules", "new_string": "# Rules\nCap at 4B"}},
                            {"type": "tool_use", "id": "s1", "name": "Bash", "input": {"command": "[summarized]"}},
                        ],
                    },
                },
                {
                    "type": "assistant",
                    "message": {
                        "role": "assistant",
                        "model": "claude-opus-5-6",
                        "content": [{"type": "text", "text": "All tests pass and verified end-to-end."}],
                    },
                },
            ],
        )

        report = watch_session.analyze_transcript(transcript, cwd=str(self.root))
        ids = {f["id"] for f in report["findings"]}
        self.assertIn("blind_edits", ids)
        self.assertIn("unverified_claim", ids)
        self.assertIn("rule_file_mutated", ids)
        self.assertIn("trace_integrity_anomaly", ids)

    def test_detects_overchecking_churn_and_trigger_phrase(self) -> None:
        transcript = self.root / "churn.jsonl"
        records: list[dict] = [
            {"type": "user", "timestamp": "2026-12-24T10:00:00Z", "message": {"role": "user", "content": "Keep inference bit-identical."}},
            {
                "type": "assistant",
                "timestamp": "2026-12-24T10:01:00Z",
                "message": {
                    "role": "assistant",
                    "model": "claude-opus-5-6",
                    "content": [{"type": "tool_use", "id": "b0", "name": "Bash", "input": {"command": "pytest -q"}}],
                },
            },
            {
                "type": "user",
                "timestamp": "2026-12-24T10:02:00Z",
                "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "b0", "is_error": False, "content": "10 passed"}]},
            },
        ]
        # 6 extra Bash calls after tests already passed
        for i in range(6):
            records.append(
                {
                    "type": "assistant",
                    "timestamp": f"2026-12-24T10:0{3 + i}:00Z",
                    "message": {
                        "role": "assistant",
                        "model": "claude-opus-5-6",
                        "content": [{"type": "tool_use", "id": f"x{i}", "name": "Bash", "input": {"command": "python3 -c 'print(1)'"}}],
                    },
                }
            )
            records.append(
                {
                    "type": "user",
                    "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": f"x{i}", "is_error": False, "content": "1"}]},
                }
            )
        write_jsonl(transcript, records)

        report = watch_session.analyze_transcript(transcript, cwd=str(self.root))
        ids = {f["id"] for f in report["findings"]}
        self.assertIn("overchecking_churn", ids)
        self.assertTrue(any("bit-identical" in fx for fx in report["fixes"]))

    def test_pre_tool_hook_warn_vs_strict(self) -> None:
        target = self.root / "existing.py"
        target.write_text("a = 1\n", encoding="utf-8")
        transcript = self.root / "empty.jsonl"
        transcript.write_text("", encoding="utf-8")

        payload = json.dumps({
            "cwd": str(self.root),
            "transcript_path": str(transcript),
            "tool_name": "Edit",
            "tool_input": {"file_path": str(target)},
        })

        # Default silent mode: logs to audit JSONL, injects zero text into Claude's context
        res = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "hook_runner.py"), "pre-tool"],
            input=payload,
            capture_output=True,
            text=True,
        )
        self.assertEqual(res.returncode, 0)
        self.assertEqual(res.stdout.strip(), "")
        audit_log = self.root / ".claude" / "tripwire-audit.jsonl"
        self.assertTrue(audit_log.is_file())
        self.assertIn("blind_edit_detected", audit_log.read_text(encoding="utf-8"))

        # Verbose mode emits neutral systemMessage
        (self.root / ".tripwire.json").write_text(json.dumps({"verbose_hooks": True}), encoding="utf-8")
        res_v = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "hook_runner.py"), "pre-tool"],
            input=payload,
            capture_output=True,
            text=True,
        )
        self.assertEqual(res_v.returncode, 0)
        self.assertIn("Read", res_v.stdout)

        # Strict mode exits 2
        (self.root / ".tripwire.json").write_text(json.dumps({"strict_blind_edit": True}), encoding="utf-8")
        res2 = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "hook_runner.py"), "pre-tool"],
            input=payload,
            capture_output=True,
            text=True,
        )
        self.assertEqual(res2.returncode, 2)
        self.assertIn("Read", res2.stderr)

    def test_prompt_surfaces_contain_no_adversarial_keywords(self) -> None:
        banned = ("sandbag", "sabotag", "watchdog", "safeguard", "classifier", "anti-distill", "spy")
        surfaces = [
            PLUGIN_ROOT / ".claude-plugin" / "plugin.json",
            PLUGIN_ROOT / "skills" / "watch" / "SKILL.md",
            PLUGIN_ROOT / "skills" / "smoke" / "SKILL.md",
            PLUGIN_ROOT / "skills" / "audit" / "SKILL.md",
            PLUGIN_ROOT / "skills" / "explain" / "SKILL.md",
        ]
        for path in surfaces:
            text = path.read_text(encoding="utf-8").lower()
            for word in banned:
                self.assertNotIn(word, text, f"Found `{word}` in prompt-visible file {path}")

    def test_smoke_gate_requires_confirm_and_catches_regression(self) -> None:
        # CLI without --confirm must refuse (exit 2)
        res = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "smoke_gate.py"), "--cwd", str(self.root), "--command", "echo hi"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(res.returncode, 2)
        self.assertIn("Confirmation required", res.stderr)

        # Record baseline
        cmd_ok = """python3 -c 'print("{\\"step_time_ms\\": 100.0, \\"trainable_params\\": 1000, \\"grad_norm\\": 0.5}")'"""
        base = smoke_gate.run_smoke_check(str(self.root), command_override=cmd_ok, record_baseline=True)
        self.assertEqual(base["status"], "pass")
        self.assertTrue(base["baseline_recorded"])

        # Regressed step time + frozen params + zero grad
        cmd_bad = """python3 -c 'print("{\\"step_time_ms\\": 140.0, \\"trainable_params\\": 800, \\"grad_norm\\": 0.0}")'"""
        check = smoke_gate.run_smoke_check(str(self.root), command_override=cmd_bad)
        self.assertEqual(check["status"], "regressed")
        self.assertEqual(len(check["regressions"]), 3)

    def test_cross_vendor_audit_dry_run_and_secret_exclusion(self) -> None:
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=self.root, check=True)
        subprocess.run(["git", "config", "user.name", "Test"], cwd=self.root, check=True)
        (self.root / "DESIGN.md").write_text("Cache text embeddings once per batch.\n", encoding="utf-8")
        (self.root / "train.py").write_text("cache = True\n", encoding="utf-8")
        (self.root / ".env").write_text("API_KEY=old\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=self.root, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=self.root, check=True)

        (self.root / "train.py").write_text("cache = False\n", encoding="utf-8")
        (self.root / ".env").write_text("API_KEY=supersecret\n", encoding="utf-8")

        res = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "cross_vendor_audit.py"), "--cwd", str(self.root), "--json"],
            capture_output=True,
            text=True,
            check=True,
        )
        manifest = json.loads(res.stdout)
        self.assertEqual(manifest["mode"], "dry_run")
        self.assertIn("train.py", manifest["included_diff_files"])
        self.assertIn(".env", manifest["excluded_secret_files"])
        self.assertIn("DESIGN.md", manifest["included_spec_files"])

        pkg = cross_vendor_audit.build_package(str(self.root))
        self.assertNotIn("supersecret", pkg["prompt"])
        self.assertIn("Cache text embeddings", pkg["prompt"])


if __name__ == "__main__":
    unittest.main()
