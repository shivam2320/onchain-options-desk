"""Deterministic evidence references, without generated summaries or content loss in storage."""

import json
import re


def evidence(message):
    if message.get("role") != "tool":
        return None
    try:
        value = json.loads(message["content"])
    except (KeyError, TypeError, ValueError):
        return None
    if not isinstance(value, dict) or not isinstance(value.get("artifact_id"), str):
        return None
    if not re.fullmatch(r"[0-9a-f]{32}", value["artifact_id"]):
        return None
    if type(value.get("ok")) is not bool:
        return None
    return {"artifact_id": value["artifact_id"], "ok": value["ok"]}


def compact(messages):
    result, count = [], 0
    for message in messages:
        reference = evidence(message)
        if reference and len(message["content"]) > 800:
            replacement = dict(reference, compacted=True,
                               instruction="Use artifact_read to retrieve the saved result before citing its details.")
            result.append(dict(message, content=json.dumps(replacement)))
            count += 1
        else:
            result.append(message)
    return result, count


def references(turns):
    found = {}
    for turn in turns:
        for message in turn:
            reference = evidence(message)
            if reference:
                found.pop(reference["artifact_id"], None)
                found[reference["artifact_id"]] = reference
    return list(found.values())
