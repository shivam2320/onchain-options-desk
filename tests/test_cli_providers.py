import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from options_harness.agent.claude_code import ClaudeCode
from options_harness.agent.codex_cli import CodexCLI
from options_harness.agent.provider import ProviderError


class CLIProviderTests(unittest.TestCase):
    def claude_process(self, payload, status=0):
        def start(args, **kwargs):
            kwargs["stdout"].write(json.dumps(payload).encode())
            process = Mock(returncode=status)
            return process
        return start

    def test_claude_native_tools_disabled_and_proposals_only(self):
        raw = {"subtype": "success", "is_error": False, "structured_output": {
            "content": "", "calls": [{"name": "artifact_list", "arguments_json": "{}"}]},
            "reasoning": "PRIVATE", "usage": {"input_tokens": 3, "output_tokens": 2}}
        with patch("subprocess.Popen", side_effect=self.claude_process(raw)) as start:
            result = ClaudeCode(executable="/explicit/claude").complete([{"role": "user", "content": "test"}], [])
        args = start.call_args.args[0]
        self.assertEqual(args[args.index("--tools") + 1], "")
        self.assertIn("--safe-mode", args)
        self.assertIn("--strict-mcp-config", args)
        self.assertNotIn("--dangerously-skip-permissions", args)
        self.assertEqual(result["tool_calls"][0]["function"]["name"], "artifact_list")
        self.assertNotIn("PRIVATE", str(result))
        self.assertEqual(result["usage"]["total_tokens"], 5)
        self.assertNotEqual(start.call_args.kwargs["cwd"], os.getcwd())

    def test_claude_malformed_or_error_never_passes(self):
        for raw in ({"subtype": "success", "is_error": True, "result": "SECRET"},
                    {"subtype": "success", "structured_output": {"content": "x", "calls": [
                        {"name": "test", "arguments_json": "[]"}]}}):
            with patch("subprocess.Popen", side_effect=self.claude_process(raw)):
                with self.assertRaises(ProviderError) as error:
                    ClaudeCode(executable="/explicit/claude").complete([], [])
            self.assertNotIn("SECRET", str(error.exception))

    def test_codex_sandbox_and_event_usage(self):
        def start(args, **kwargs):
            Path(args[args.index("--output-last-message") + 1]).write_text(
                json.dumps({"content": "Done", "calls": []}))
            kwargs["stdout"].write((json.dumps({"type": "turn.completed",
                                                "usage": {"input_tokens": 9, "output_tokens": 3}}) + "\n").encode())
            return Mock(returncode=0)
        with patch("subprocess.Popen", side_effect=start) as process:
            result = CodexCLI(executable="/explicit/codex").complete([], [])
        args = process.call_args.args[0]
        self.assertEqual(args[args.index("--sandbox") + 1], "read-only")
        self.assertIn("--ignore-user-config", args)
        self.assertIn("--ephemeral", args)
        self.assertEqual(result["content"], "Done")
        self.assertEqual(result["usage"]["total_tokens"], 12)

    def test_codex_native_action_invalidates_result(self):
        def start(args, **kwargs):
            Path(args[args.index("--output-last-message") + 1]).write_text(
                '{"content":"Done","calls":[]}')
            kwargs["stdout"].write(b'{"type":"item.completed","item":{"type":"command_execution"}}\n')
            return Mock(returncode=0)
        with patch("subprocess.Popen", side_effect=start):
            with self.assertRaisesRegex(ProviderError, "native action"):
                CodexCLI(executable="/explicit/codex").complete([], [])

    def test_launch_failures_sanitized(self):
        for cls in (ClaudeCode, CodexCLI):
            with patch("subprocess.Popen", side_effect=OSError("SECRET")):
                with self.assertRaises(ProviderError) as caught:
                    cls(executable="/missing/cli").complete([], [])
                self.assertNotIn("SECRET", str(caught.exception))
