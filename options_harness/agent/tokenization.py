"""Optional token sizing of serialized requests; provider framing remains an estimate."""

import json


ENCODINGS = ("cl100k_base", "o200k_base")


def load_encoding(name):
    try:
        import tiktoken
    except ImportError:
        raise ValueError("Token context sizing requires: pip install 'options-harness[tokens]'") from None
    return tiktoken.get_encoding(name)


class TokenSizer:
    def __init__(self, encoding):
        self.name = encoding
        self.encoder = load_encoding(encoding)

    def estimate(self, messages, tools):
        # Count the actual JSON structures used by this harness, including schemas.
        # Provider chat templates are not public/portable; this is not an exact API count.
        text = json.dumps({"messages": messages, "tools": tools}, allow_nan=False)
        count = len(self.encoder.encode(text, disallowed_special=()))
        return count + 256 + 8 * len(messages)
