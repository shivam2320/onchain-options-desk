import unittest
from unittest.mock import Mock, patch

from options_harness.agent.runtime import Agent, Limits
from options_harness.agent.demo import ScriptedModel
from options_harness.agent.sessions import Sessions
from options_harness.agent.skills import Skills
from options_harness.agent.tools import Registry
from options_harness.agent.tokenization import TokenSizer, load_encoding
from options_harness.agent.tasks import Tasks


class TokenizationTests(unittest.TestCase):
    def test_sizer_includes_schemas_and_treats_special_tokens_as_text(self):
        encoder = Mock()
        encoder.encode.return_value = [1, 2, 3]
        with patch("options_harness.agent.tokenization.load_encoding", return_value=encoder):
            count = TokenSizer("o200k_base").estimate([{"role": "user", "content": "<|endoftext|>"}],
                                                     [{"function": {"name": "tool"}}])
        self.assertEqual(count, 267)
        self.assertIn('"name": "tool"', encoder.encode.call_args.args[0])
        self.assertEqual(encoder.encode.call_args.kwargs, {"disallowed_special": ()})

    def test_missing_optional_dependency_is_explicit(self):
        with patch.dict("sys.modules", {"tiktoken": None}):
            with self.assertRaisesRegex(ValueError, "options-harness\\[tokens\\]"):
                load_encoding("cl100k_base")

    def test_invalid_configuration(self):
        for values in ({"max_context_tokens": 2048}, {"max_context_tokens": True},
                       {"response_token_reserve": 0}, {"context_encoding": "unknown"}):
            with self.assertRaises(ValueError):
                Limits(**values)

    def test_token_limit_prunes_even_when_character_limit_fits(self):
        store = Sessions(":memory:")
        try:
            with patch("options_harness.agent.runtime.TokenSizer") as factory:
                sizer = factory.return_value
                sizer.name = "cl100k_base"
                sizer.estimate.side_effect = lambda messages, tools: (
                    900 if any(m.get("content") == "old" for m in messages) else 400)
                agent = Agent(ScriptedModel([]), Registry(), store, Skills(),
                              limits=Limits(max_context_tokens=1000, response_token_reserve=200))
                request, dropped = agent.context([[{"role": "user", "content": "old"}]],
                                                 [{"role": "user", "content": "new"}])
                self.assertEqual(dropped, 1)
                self.assertEqual(request[-1]["content"], "new")
                self.assertEqual(agent.context_size["estimated_input_tokens"], 400)
        finally:
            store.close()

    def test_response_reserve_and_no_request_on_oversize(self):
        store = Sessions(":memory:")
        try:
            with patch("options_harness.agent.runtime.TokenSizer") as factory:
                factory.return_value.estimate.return_value = 801
                factory.return_value.name = "cl100k_base"
                model = ScriptedModel([])
                agent = Agent(model, Registry(), store, Skills(),
                              limits=Limits(max_context_tokens=1000, response_token_reserve=200))
                result = agent.run("hello")
                self.assertEqual(result["status"], "halted")
                self.assertEqual(model.requests, [])
                factory.return_value.estimate.return_value = 800
                request, _ = agent.context([], [{"role": "user", "content": "hello"}])
                self.assertIsNotNone(request)
        finally:
            store.close()

    def test_default_needs_no_tokenizer_and_tasks_retain_config(self):
        store = Sessions(":memory:")
        try:
            with patch("options_harness.agent.runtime.TokenSizer") as factory:
                Agent(ScriptedModel([]), Registry(), store, Skills())
                factory.assert_not_called()
            result = Tasks(store).enqueue("inspect", {"provider": "demo"}, limits={
                "max_context_tokens": 8192, "context_encoding": "o200k_base", "response_token_reserve": 1024})
            self.assertEqual(result["definition"]["limits"]["max_context_tokens"], 8192)
        finally:
            store.close()
