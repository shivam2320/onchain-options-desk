import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

from options_harness.agent.provider import OpenAICompatible, ProviderError
from options_harness.agent.providers import Anthropic, Ollama
from options_harness.agent.runtime import Agent
from options_harness.agent.sessions import Sessions
from options_harness.agent.skills import Skills
from options_harness.agent.tools import Registry, Tool, object_schema


class WireHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.received.append((self.path, body, dict(self.headers)))
        if self.server.redirect:
            self.send_response(302)
            self.send_header("Location", self.server.base + "/should-not-follow")
            self.end_headers()
            return
        second = len(self.server.received) == 2
        if self.path == "/chat/completions":
            message = {"content": "Measured 9."} if second else {"content": None, "tool_calls": [
                {"id": "call", "type": "function", "function": {"name": "measure", "arguments": "{}"}}]}
            response = {"choices": [{"message": message, "finish_reason": "stop" if second else "tool_calls"}],
                        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}}
        elif self.path == "/messages":
            content = [{"type": "text", "text": "Measured 9."}] if second else [
                {"type": "tool_use", "id": "call", "name": "measure", "input": {}}]
            response = {"content": content, "stop_reason": "end_turn" if second else "tool_use",
                        "usage": {"input_tokens": 10, "output_tokens": 5}}
        else:
            message = {"content": "Measured 9."} if second else {"content": "", "tool_calls": [
                {"function": {"name": "measure", "arguments": {}}}]}
            response = {"message": message, "done": True, "done_reason": "stop",
                        "prompt_eval_count": 10, "eval_count": 5}
        data = json.dumps(response).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class ProviderWireTests(unittest.TestCase):
    def setUp(self):
        self.server = HTTPServer(("127.0.0.1", 0), WireHandler)
        self.server.base = "http://127.0.0.1:%d" % self.server.server_port
        self.server.received = []
        self.server.redirect = False
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def test_three_native_transports_complete_real_http_tool_rounds(self):
        for cls in (OpenAICompatible, Anthropic, Ollama):
            with self.subTest(provider=cls.__name__):
                self.server.received = []
                store = Sessions(":memory:")
                try:
                    effects = []
                    registry = Registry()
                    registry.register(Tool("measure", "Measure a fixture", object_schema(), "read",
                                           lambda a, c: effects.append(9) or {"value": 9}))
                    result = Agent(cls("fixture-model", self.server.base, "local-fixture-key"),
                                   registry, store, Skills()).run("Measure the fixture")
                    self.assertEqual(result["status"], "completed")
                    self.assertEqual(effects, [9])
                    self.assertEqual(result["usage"]["total_tokens"], 30)
                    self.assertEqual(len(self.server.received), 2)
                    self.assertNotIn("local-fixture-key", str(store.turns(result["session_id"])))
                finally:
                    store.close()

    def test_redirects_never_forward_credentials(self):
        self.server.redirect = True
        for cls in (OpenAICompatible, Anthropic, Ollama):
            self.server.received = []
            with self.assertRaises(ProviderError):
                cls("fixture-model", self.server.base, "local-fixture-key").complete(
                    [{"role": "user", "content": "test"}], [])
            self.assertEqual(len(self.server.received), 1)
