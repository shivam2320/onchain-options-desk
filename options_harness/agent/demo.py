"""Offline deterministic model substitute exercising the real runtime."""

import json


def call(identifier, name, arguments):
    return {"role": "assistant", "content": None, "tool_calls": [{
        "id": identifier, "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }]}


class DemoModel:
    name = "offline-scripted-demo"

    def __init__(self):
        self.step = 0

    def complete(self, messages, tools):
        self.step += 1
        if self.step == 1:
            return call("demo-skill", "load_skill", {"name": "options-analysis"})
        if self.step == 2:
            return call("demo-price", "option_price", {
                "kind": "C", "spot": "3000", "strike": "3000",
                "days": "30", "volatility": "0.60", "rate": "0",
            })
        evidence = json.loads(messages[-1]["content"])
        data = evidence["data"]
        return {"content": (
            "Hypothetical ETH call: spot/strike $3,000, 30 days, 60%% annualized IV, 0%% rate.\n"
            "Black-Scholes premium: $%.2f per ETH; delta: %.4f; vega: $%.2f per IV point.\n"
            "This is a theoretical calculation, not an executable quote.\nEvidence: %s"
        ) % (data["premium"], data["delta"], data["vega_per_vol_point"], evidence["artifact_id"])}


class ScriptedModel:
    name = "scripted-evaluation"

    def __init__(self, replies):
        self.replies = iter(replies)
        self.requests = []

    def complete(self, messages, tools):
        self.requests.append({"messages": messages, "tools": tools})
        return next(self.replies)
