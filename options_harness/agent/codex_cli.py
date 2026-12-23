"""Codex subscription bridge using ephemeral, read-only structured-output runs."""

import json
import os
import shutil
import signal
import subprocess
import tempfile
import uuid
from pathlib import Path

from .claude_code import REPLY_SCHEMA, BRIDGE_PROMPT
from .provider import ProviderError, token_usage
from .tools import loads, validate


class CodexCLI:
    def __init__(self, model="default", executable=None):
        self.name = model or "default"
        local = Path("data/bin/codex").resolve()
        self.executable = (executable or os.environ.get("HARNESS_CODEX_COMMAND") or
                           (str(local) if local.is_file() else None) or shutil.which("codex"))
        if not self.executable:
            raise ValueError("Install Codex and sign in, or set HARNESS_CODEX_COMMAND to its executable")
        if not isinstance(self.name, str) or self.name.startswith("-"):
            raise ValueError("Invalid Codex model")

    def complete(self, messages, tools):
        try:
            with tempfile.TemporaryDirectory(prefix="options-harness-codex-") as directory, \
                    tempfile.TemporaryFile() as output:
                schema = Path(directory) / "response-schema.json"
                last = Path(directory) / "response.json"
                instructions = Path(directory) / "instructions.txt"
                schema.write_text(json.dumps(REPLY_SCHEMA))
                instructions.write_text(BRIDGE_PROMPT)
                args = [self.executable, "exec", "--ignore-user-config", "--ignore-rules", "--ephemeral",
                        "--skip-git-repo-check", "--sandbox", "read-only", "--no-subagents",
                        "--output-schema", str(schema), "--output-last-message", str(last), "--json",
                        "-c", "approval_policy=\"never\"", "-c", "web_search=\"disabled\"",
                        "-c", "model_instructions_file=" + json.dumps(str(instructions)),
                        "-c", "project_doc_max_bytes=0", "-c", "tools.update_plan.enabled=false",
                        "-c", "mcp_servers={}", "-"]
                for feature in ("shell_tool", "unified_exec", "apply_patch_freeform", "apps", "plugins",
                                "hooks", "codex_hooks", "multi_agent", "multi_agent_v2", "browser_use",
                                "computer_use", "image_generation", "js_repl", "code_mode"):
                    args[2:2] = ["--disable", feature]
                if self.name != "default":
                    args[2:2] = ["--model", self.name]
                process = subprocess.Popen(args, cwd=directory, stdin=subprocess.PIPE, stdout=output,
                                           stderr=subprocess.DEVNULL, start_new_session=True)
                try:
                    process.communicate(json.dumps({"messages": messages, "tools": tools},
                                                   allow_nan=False).encode(), timeout=180)
                except (subprocess.TimeoutExpired, KeyboardInterrupt):
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait()
                    raise
                if process.returncode:
                    raise ProviderError("Codex failed; verify local login with codex login status")
                if output.tell() > 2_000_000 or not last.exists() or last.stat().st_size > 2_000_000:
                    raise ProviderError("Codex response missing or exceeded 2 MB")
                reply = loads(last.read_text())
                validate(reply, REPLY_SCHEMA)
                output.seek(0)
                usage = None
                for line in output:
                    event = loads(line.decode())
                    if event.get("type") == "turn.completed":
                        raw = event.get("usage", {})
                        if type(raw.get("input_tokens")) is int and type(raw.get("output_tokens")) is int:
                            usage = token_usage({"prompt_tokens": raw["input_tokens"],
                                                 "completion_tokens": raw["output_tokens"],
                                                 "total_tokens": raw["input_tokens"] + raw["output_tokens"]})
                    if event.get("type") == "item.completed":
                        if event.get("item", {}).get("type") in (
                            "command_execution", "file_change", "mcp_tool_call", "web_search"):
                            raise ProviderError("Codex attempted a native action instead of a harness tool proposal")
                calls = []
                for call in reply["calls"]:
                    arguments = loads(call["arguments_json"])
                    if not isinstance(arguments, dict):
                        raise ValueError("Tool arguments must be an object")
                    calls.append({"id": "codex_" + uuid.uuid4().hex, "type": "function", "function": {
                        "name": call["name"], "arguments": json.dumps(arguments, allow_nan=False)}})
                return {"content": reply["content"] or None, "tool_calls": calls, "usage": usage}
        except subprocess.TimeoutExpired:
            raise ProviderError("Codex response timed out") from None
        except OSError:
            raise ProviderError("Codex could not be started; check HARNESS_CODEX_COMMAND") from None
        except (ValueError, KeyError, TypeError):
            raise ProviderError("Codex returned an invalid structured response") from None
