"""Additional native transports sharing the harness message/tool contract."""

import json
import os
import uuid
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener
from urllib.parse import urlsplit

from .provider import OpenAICompatible, ProviderError, NoRedirect, token_usage
from .tools import loads


PROVIDERS = ("openai-compatible", "anthropic", "ollama", "claude-code", "codex-cli")
DEFAULT_URLS = {"openai-compatible": "https://api.openai.com/v1",
                "anthropic": "https://api.anthropic.com/v1", "ollama": "http://localhost:11434",
                "claude-code": "", "codex-cli": ""}


def request_json(url, body, headers):
    request = Request(url, data=json.dumps(body, allow_nan=False).encode(),
                      headers=dict({"Content-Type": "application/json"}, **headers))
    try:
        with build_opener(NoRedirect()).open(request, timeout=60) as response:
            data = response.read(2_000_001)
        if len(data) > 2_000_000:
            raise ProviderError("Model response exceeded 2 MB")
        payload = loads(data.decode())
        if not isinstance(payload, dict):
            raise ValueError("Expected response object")
        return payload
    except HTTPError as error:
        raise ProviderError("Model endpoint returned HTTP %s" % error.code) from None
    except (URLError, TimeoutError):
        raise ProviderError("Model endpoint could not be reached") from None
    except (ValueError, TypeError):
        raise ProviderError("Model endpoint returned an invalid response") from None


def aggregate_usage(raw, prompt_key, completion_key, cache_keys=()):
    if not isinstance(raw, dict):
        return None
    counts = [raw.get(prompt_key), raw.get(completion_key)] + [raw.get(k, 0) for k in cache_keys]
    if any(type(v) is not int or v < 0 for v in counts):
        return None
    prompt = counts[0] + sum(counts[2:])
    return token_usage({"prompt_tokens": prompt, "completion_tokens": counts[1],
                        "total_tokens": prompt + counts[1]})


class Anthropic(OpenAICompatible):
    def __init__(self, model, base_url=DEFAULT_URLS["anthropic"], api_key=None):
        super().__init__(model, base_url, api_key)
        self.url = base_url.rstrip("/") + "/messages"

    def complete(self, messages, tools):
        system, converted = [], []
        for message in messages:
            role = message["role"]
            if role == "system":
                system.append(message["content"])
                continue
            blocks = []
            if role == "tool":
                role = "user"
                blocks.append({"type": "tool_result", "tool_use_id": message["tool_call_id"],
                               "content": message["content"]})
            else:
                if message.get("content"):
                    blocks.append({"type": "text", "text": message["content"]})
                for call in message.get("tool_calls", []):
                    blocks.append({"type": "tool_use", "id": call["id"],
                                   "name": call["function"]["name"], "input": loads(call["function"]["arguments"])})
            if converted and converted[-1]["role"] == role:
                converted[-1]["content"].extend(blocks)
            else:
                converted.append({"role": role, "content": blocks})
        body = {"model": self.name, "max_tokens": 4096, "messages": converted, "system": "\n\n".join(system)}
        if tools:
            body["tools"] = [{"name": t["function"]["name"], "description": t["function"]["description"],
                              "input_schema": t["function"]["parameters"]} for t in tools]
        headers = {"anthropic-version": "2023-06-01"}
        if self.api_key:
            headers["x-api-key"] = self.api_key
        payload = request_json(self.url, body, headers)
        try:
            if payload.get("type") == "error":
                raise ProviderError("Model endpoint returned an error")
            if payload.get("stop_reason") not in ("end_turn", "tool_use", "stop_sequence"):
                raise ProviderError("Model response incomplete or unsupported stop reason")
            text, calls = [], []
            if not isinstance(payload["content"], list):
                raise ValueError("Invalid content")
            for block in payload["content"]:
                if not isinstance(block, dict):
                    raise ValueError("Invalid content block")
                if block["type"] == "text":
                    text.append(block["text"])
                elif block["type"] == "tool_use":
                    if not isinstance(block["input"], dict):
                        raise ValueError("Invalid tool input")
                    calls.append({"id": block["id"], "type": "function", "function": {
                        "name": block["name"], "arguments": json.dumps(block["input"], allow_nan=False)}})
                # Thinking and unknown blocks never enter persisted conversation.
            return {"content": "\n".join(text) or None, "tool_calls": calls,
                    "usage": aggregate_usage(payload.get("usage"), "input_tokens", "output_tokens",
                                             ("cache_creation_input_tokens", "cache_read_input_tokens"))}
        except (KeyError, TypeError, ValueError):
            raise ProviderError("Model endpoint returned an invalid response") from None


class Ollama(OpenAICompatible):
    def __init__(self, model, base_url=DEFAULT_URLS["ollama"], api_key=None):
        super().__init__(model, base_url, api_key)
        self.url = base_url.rstrip("/") + "/api/chat"

    def complete(self, messages, tools):
        converted, names = [], {}
        for message in messages:
            item = {"role": message["role"], "content": message.get("content") or ""}
            if message.get("tool_calls"):
                item["tool_calls"] = []
                for call in message["tool_calls"]:
                    names[call["id"]] = call["function"]["name"]
                    item["tool_calls"].append({"function": {"name": call["function"]["name"],
                                                           "arguments": loads(call["function"]["arguments"])}})
            if message["role"] == "tool":
                item["tool_name"] = names[message["tool_call_id"]]
            converted.append(item)
        body = {"model": self.name, "messages": converted, "stream": False, "think": False,
                "options": {"num_predict": 4096}}
        if tools:
            body["tools"] = tools
        headers = {"Authorization": "Bearer " + self.api_key} if self.api_key else {}
        payload = request_json(self.url, body, headers)
        try:
            if "error" in payload:
                raise ProviderError("Model endpoint returned an error")
            if payload.get("done") is not True or payload.get("done_reason") == "length":
                raise ProviderError("Model response incomplete")
            message = payload["message"]
            if not isinstance(message, dict) or not isinstance(message.get("tool_calls", []), list):
                raise ValueError("Invalid message")
            calls = []
            for call in message.get("tool_calls", []):
                function = call["function"]
                if not isinstance(function["arguments"], dict):
                    raise ValueError("Invalid tool arguments")
                calls.append({"id": "ollama_" + uuid.uuid4().hex, "type": "function", "function": {
                    "name": function["name"], "arguments": json.dumps(function["arguments"], allow_nan=False)}})
            return {"content": message.get("content"), "tool_calls": calls,
                    "usage": aggregate_usage(payload, "prompt_eval_count", "eval_count")}
        except (KeyError, TypeError, ValueError):
            raise ProviderError("Model endpoint returned an invalid response") from None


def configured_model(provider=None, model=None, base_url=None, from_env=True):
    provider = provider or os.environ.get("HARNESS_PROVIDER", "openai-compatible")
    if provider not in PROVIDERS:
        raise ValueError("Unknown model provider")
    if provider in ("claude-code", "codex-cli"):
        from .claude_code import ClaudeCode
        from .codex_cli import CodexCLI
        if base_url:
            raise ValueError("CLI providers use a local executable, not a base URL")
        cls = ClaudeCode if provider == "claude-code" else CodexCLI
        return cls(model or (os.environ.get("HARNESS_MODEL") if from_env else None) or "default")
    base = base_url or (os.environ.get("HARNESS_BASE_URL") if from_env else None) or DEFAULT_URLS[provider]
    name = model or (os.environ.get("HARNESS_MODEL") if from_env else None)
    key = None
    if from_env:
        specific = {"openai-compatible": "OPENAI_API_KEY", "anthropic": "ANTHROPIC_API_KEY",
                    "ollama": "OLLAMA_API_KEY"}[provider]
        key = os.environ.get("HARNESS_API_KEY") or os.environ.get(specific)
        if urlsplit(base).hostname in ("api.openai.com", "api.anthropic.com") and not key:
            raise ValueError("Configure HARNESS_API_KEY or " + specific + " in the environment")
    cls = {"openai-compatible": OpenAICompatible, "anthropic": Anthropic, "ollama": Ollama}[provider]
    return cls(name, base, key)
