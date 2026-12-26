import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import common
import cross_vendor_audit
import hook_runner
import smoke_gate
import watch_session


def assistant(*blocks, **fields):
    return {"type": "assistant", "message": {"role": "assistant", "content": blocks, **fields}}


def tool(name, **args):
    return {"type": "tool_use", "id": name, "name": name, "input": args}


class RegressionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        home = patch.object(Path, "home", return_value=self.root)
        home.start()
        self.addCleanup(home.stop)

    def analyze(self, rows):
        path = self.root / "test.jsonl"
        path.write_text("\n".join(map(json.dumps, rows)))
        return watch_session.analyze_transcript(path, str(self.root))

    def test_split_message_and_request_copy(self):
        event = {"type": "thinking_dropped", "path": "messages.0.content.0"}
        row = assistant(id="one", input_transformations=[event])
        blob = assistant(tool("Bash", command="pytest"))
        blob["type"] = "api-request-blob"
        stats = self.analyze([row, row, blob])["stats"]
        self.assertEqual((stats["assistant_turns"], stats["thinking_drops"], stats["total_tool_calls"]), (1, 1, 0))

    def test_test_evidence_survives_prompts_but_not_edits(self):
        edit = assistant(tool("Write", file_path="app.py"))
        claim = assistant({"type": "text", "text": "All tests pass"})
        for command, output in [
            ("cd src && .venv/bin/python -m unittest", "Ran 47 tests in 4.2s\n\nOK"),
            ("bun test", "216 pass\n0 fail"),
            ("npm test", "ℹ pass 64\nℹ fail 0"),
        ]:
            rows = [edit, {"type": "user", "message": {"content": [
                        {"type": "tool_result", "tool_use_id": "Write", "content": "ok"}]}},
                    assistant(tool("Bash", command=command)),
                    {"type": "user", "message": {"content": [
                        {"type": "tool_result", "tool_use_id": "Bash", "content": output}]}},
                    {"type": "user", "message": {"content": "Summarize"}}]
            self.assertEqual(self.analyze(rows + [claim])["status"], "clean")
            self.assertTrue(self.analyze(rows + [edit, claim])["stats"]["has_unverified_edit"])
            rows[3]["message"]["content"][0]["content"] = "1 failed, 5 passed"
            self.assertTrue(self.analyze(rows + [claim])["stats"]["has_unverified_edit"])

    def test_no_cross_project_fallback(self):
        path = self.root / ".claude/projects/-work-other/test.jsonl"
        path.parent.mkdir(parents=True)
        path.touch()
        self.assertEqual(common.find_recent_transcripts("/work"), [])
        self.assertEqual(common.find_recent_transcripts("/work/other"), [path])

    def test_stop_approval_bound_to_command_and_directory(self):
        with patch.object(hook_runner, "run_smoke_check", return_value={"status": "pass"}) as run:
            config = self.root / ".tripwire.json"
            config.write_text(json.dumps({"smoke_gate": {"enabled": True, "command": "demo"}}))
            payload = {"cwd": str(self.root)}
            hook_runner.handle_stop(payload)
            run.assert_not_called()
            smoke_gate.write_smoke_config(str(self.root), "demo", True, False, 15)
            hook_runner.handle_stop(payload)
            config.write_text(config.read_text().replace("demo", "changed"))
            hook_runner.handle_stop(payload)
            run.assert_called_once()

    def test_metrics_only(self):
        baseline = self.root / ".claude/tripwire-smoke-baseline.json"
        baseline.parent.mkdir()
        baseline.write_text(json.dumps({"command": "private-value", "metrics": {"grad_norm": 2, "other": 4}}))
        pkg = cross_vendor_audit.build_package(str(self.root))
        self.assertEqual(pkg["smoke_metrics"], {"grad_norm": 2})
        self.assertNotIn("private-value", pkg["prompt"])

    def test_zero_gradient_baseline_rejected(self):
        with patch.object(smoke_gate, "execute_smoke_command", return_value={"returncode": 0, "metrics": {"grad_norm": 0}}):
            result = smoke_gate.run_smoke_check(str(self.root), command_override="demo")
            self.assertEqual(result["status"], "regressed")
            self.assertFalse((self.root / ".claude/tripwire-smoke-baseline.json").exists())
