"""Provider interface and an OpenAI-compatible Chat Completions transport."""

import json
import os
from typing import Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .tools import loads


class Model(Protocol):
    name: str

    def complete(self, messages: list, tools: list) -> dict:
        """Return assistant content and/or OpenAI-format tool_calls."""
        ...


class ProviderError(Exception):
    pass


def token_usage(raw):
    """Only standard aggregate counters; absent/invalid usage is unknown."""
    keys = ("prompt_tokens", "completion_tokens", "total_tokens")
    if not isinstance(raw, dict) or any(type(raw.get(k)) is not int or not 0 <= raw[k] <= 2**63 - 1
                                        for k in keys):
        return None
    if raw["total_tokens"] != raw["prompt_tokens"] + raw["completion_tokens"]:
        return None
    return {k: raw[k] for k in keys}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class OpenAICompatible:
    def __init__(self, model, base_url="https://api.openai.com/v1", api_key=None):
        if not model:
            raise ValueError("Set HARNESS_MODEL or pass --model")
        url = urlsplit(base_url)
        if url.scheme != "https" and not (
            url.scheme == "http" and url.hostname in ("localhost", "127.0.0.1", "::1")
        ):
            raise ValueError("Model endpoint must use HTTPS (HTTP allowed for localhost)")
        if not url.hostname or url.username or url.password or url.query or url.fragment:
            raise ValueError("Use a base URL without credentials, query, or fragment")
        self.name = model
        self.url = base_url.rstrip("/") + "/chat/completions"
        self.api_key = api_key

    @classmethod
    def from_env(cls, model=None, base_url=None):
        base = base_url or os.environ.get("HARNESS_BASE_URL", "https://api.openai.com/v1")
        key = os.environ.get("HARNESS_API_KEY") or os.environ.get("OPENAI_API_KEY")
        if urlsplit(base).hostname == "api.openai.com" and not key:
            raise ValueError("Set HARNESS_API_KEY or OPENAI_API_KEY")
        return cls(model or os.environ.get("HARNESS_MODEL"), base, key)

    def complete(self, messages, tools):
        body = {"model": self.name, "messages": messages}
        if tools:
            body.update(tools=tools, tool_choice="auto")
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = "Bearer " + self.api_key
        request = Request(self.url, data=json.dumps(body, allow_nan=False).encode(), headers=headers)
        try:
            with build_opener(NoRedirect()).open(request, timeout=60) as response:
                data = response.read(2_000_001)
            if len(data) > 2_000_000:
                raise ProviderError("Model response exceeded 2 MB")
            payload = loads(data.decode())
            choice = payload["choices"][0]
            if choice.get("finish_reason") in ("length", "content_filter"):
                raise ProviderError("Model response incomplete: " + choice["finish_reason"])
            message = choice["message"]
            # Intentionally discard provider reasoning fields and other unknown metadata.
            return {"role": "assistant", "content": message.get("content"),
                    "tool_calls": message.get("tool_calls", []),
                    "usage": token_usage(payload.get("usage"))}
        except HTTPError as error:
            raise ProviderError("Model endpoint returned HTTP %s" % error.code) from None
        except (URLError, TimeoutError):
            raise ProviderError("Model endpoint could not be reached") from None
        except (ValueError, KeyError, IndexError, TypeError):
            raise ProviderError("Model endpoint returned an invalid response") from None
