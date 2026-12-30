#!/usr/bin/env python3
"""Stand-in for Google's ``agy``, replaying the event shapes it really sends (1.6.4)."""
import json
import os
import sys
import time

log = os.environ["FAKE_AGY_LOG"]
mode = os.environ.get("FAKE_AGY_MODE", "ok")


def note(**row):
    with open(log, "a") as f:
        f.write(json.dumps(row) + "\n")


def emit(row):
    print(json.dumps(row), flush=True)


note(start=sys.argv[1:], pid=os.getpid(), cwd=os.getcwd(), env=sorted(os.environ))
if sys.argv[1:] == ["models"]:
    if mode == "signed_out":
        print("Error: Please sign in to view available models. Launch the CLI without arguments to sign in.")
        sys.exit(1)
    print("gemini-4-neon-high\tGemini Neon (High)")
    print("gemini-4-hydrogen-low\tGemini Hydrogen (Low)")
    sys.exit(0)

emit({"event": "init", "conversation_id": "c1", "init": {"permission_mode": "request-review"}})
for line in sys.stdin:
    text = json.loads(line)["message"]["content"]
    note(prompt=text, pid=os.getpid())
    if mode == "crash":
        emit({"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": "part"}})
        print("something broke", file=sys.stderr, flush=True)
        sys.exit(3)
    if mode == "hang":
        time.sleep(60)
    if mode == "empty":
        emit({"event": "result", "result": {"status": "SUCCESS", "response": ""}})
        continue
    if mode == "limit":
        emit({"event": "result", "result": {"status": "ERROR", "error": "RESOURCE_EXHAUSTED: quota"}})
        continue
    emit({"event": "something_new", "x": 1})
    print("not json", flush=True)
    for piece in ("Hel", "lo"):
        emit({"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": piece}})
    emit({"event": "result", "result": {"status": "SUCCESS", "response": "Hello",
                                       "usage": {"input_tokens": 7, "output_tokens": 2}}})
