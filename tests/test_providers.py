import json
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from options_harness.agent.providers import Anthropic, Ollama, configured_model, request_json
from options_harness.agent.provider import ProviderError
from options_harness.agent.sessions import Sessions
from options_harness.agent.tasks import Tasks, task_model
from options_harness.agent.tools import Tool, object_schema


TOOLS = [Tool("lookup", "Look up data", object_schema({"name": {"type": "string"}}, ["name"]),
              "read", lambda a, c: a).spec()]
MESSAGES = [
    {"role": "system", "content": "Read only."},
    {"role": "user", "content": "Look up ETH"},
    {"role": "assistant", "content": None, "tool_calls": [
        {"id": "call_1", "type": "function", "function": {"name": "lookup", "arguments": '{"name":"ETH"}'}},
        {"id": "call_2", "type": "function", "function": {"name": "lookup", "arguments": '{"name":"BTC"}'}}]},
    {"role": "tool", "tool_call_id": "call_1", "content": '{"ok":true}'},
    {"role": "tool", "tool_call_id": "call_2", "content": '{"ok":false}'},
]


class ProviderAdapterTests(unittest.TestCase):
    def test_anthropic_round_trip_and_cached_usage(self):
        payload = {"stop_reason": "tool_use", "content": [
            {"type": "thinking", "thinking": "PRIVATE"},
            {"type": "text", "text": "Looking"},
            {"type": "tool_use", "id": "next", "name": "lookup", "input": {"name": "SOL"}}],
            "usage": {"input_tokens": 10, "output_tokens": 5,
                      "cache_read_input_tokens": 20, "cache_creation_input_tokens": 3}}
        with patch("options_harness.agent.providers.request_json", return_value=payload) as send:
            reply = Anthropic("model", api_key="secret").complete(MESSAGES, TOOLS)
        url, body, headers = send.call_args.args
        self.assertTrue(url.endswith("/v1/messages"))
        self.assertEqual(headers["x-api-key"], "secret")
        self.assertEqual(body["system"], "Read only.")
        self.assertEqual(body["messages"][-1]["role"], "user")
        self.assertEqual(len(body["messages"][-1]["content"]), 2)
        self.assertEqual(body["messages"][-1]["content"][1]["tool_use_id"], "call_2")
        self.assertEqual(body["tools"][0]["input_schema"], TOOLS[0]["function"]["parameters"])
        self.assertEqual(reply["usage"]["total_tokens"], 38)
        self.assertEqual(reply["tool_calls"][0]["id"], "next")
        self.assertNotIn("PRIVATE", str(reply))

    def test_ollama_round_trip_and_tool_ids(self):
        payload = {"done": True, "done_reason": "stop", "prompt_eval_count": 12, "eval_count": 3,
                   "message": {"content": "", "thinking": "PRIVATE", "tool_calls": [
                       {"function": {"name": "lookup", "arguments": {"name": "ETH"}}}]}}
        with patch("options_harness.agent.providers.request_json", return_value=payload) as send:
            first = Ollama("model").complete(MESSAGES, TOOLS)
            second = Ollama("model").complete(MESSAGES, TOOLS)
        url, body, headers = send.call_args.args
        self.assertEqual(url, "http://localhost:11434/api/chat")
        self.assertFalse(body["stream"])
        self.assertFalse(body["think"])
        self.assertEqual(body["messages"][-1]["tool_name"], "lookup")
        self.assertEqual(body["messages"][2]["tool_calls"][0]["function"]["arguments"], {"name": "ETH"})
        self.assertNotEqual(first["tool_calls"][0]["id"], second["tool_calls"][0]["id"])
        self.assertEqual(first["usage"]["total_tokens"], 15)
        self.assertNotIn("PRIVATE", str(first))

    def test_incomplete_and_malformed_responses_fail(self):
        for cls, payload in (
            (Anthropic, {"stop_reason": "max_tokens"}),
            (Anthropic, {"stop_reason": "end_turn", "content": "bad"}),
            (Anthropic, {"stop_reason": "tool_use", "content": [{"type": "tool_use", "input": []}]}),
            (Ollama, {"done": False}),
            (Ollama, {"done": True, "done_reason": "length"}),
            (Ollama, {"done": True, "message": {"tool_calls": [{"function": {"arguments": "bad"}}]}}),
        ):
            with patch("options_harness.agent.providers.request_json", return_value=payload):
                with self.assertRaises(ProviderError):
                    cls("model").complete([], [])

    def test_transport_caps_and_sanitizes_errors(self):
        with patch("options_harness.agent.providers.build_opener") as opener:
            opener.return_value.open.side_effect = HTTPError("https://example.test", 401, "SECRET", {}, None)
            with self.assertRaises(ProviderError) as caught:
                request_json("https://example.test", {}, {})
            self.assertNotIn("SECRET", str(caught.exception))
        with patch("options_harness.agent.providers.build_opener") as opener:
            opener.return_value.open.return_value.__enter__.return_value.read.return_value = b"x" * 2_000_001
            with self.assertRaisesRegex(ProviderError, "2 MB"):
                request_json("https://example.test", {}, {})

    def test_factory_and_task_configuration_without_credentials(self):
        store = Sessions(":memory:")
        try:
            for provider, cls in (("anthropic", Anthropic), ("ollama", Ollama)):
                with patch.dict("os.environ", {}, clear=True):
                    task = Tasks(store).enqueue("inspect", {"provider": provider, "model": "test"})
                    self.assertNotIn("api_key", str(task["definition"]))
                    if provider == "ollama":
                        self.assertIsInstance(task_model(task["definition"]), cls)
                    else:
                        with self.assertRaises(ValueError):
                            task_model(task["definition"])
                self.assertIsInstance(configured_model(provider, "test", from_env=False), cls)
            with self.assertRaises(ValueError):
                configured_model("ollama", "test", "http://remote.example", from_env=False)
        finally:
            store.close()

    def test_unknown_usage_is_not_zero(self):
        with patch("options_harness.agent.providers.request_json", return_value={
            "stop_reason": "end_turn", "content": [{"type": "text", "text": "Done"}]}):
            self.assertIsNone(Anthropic("test").complete([], [])["usage"])
