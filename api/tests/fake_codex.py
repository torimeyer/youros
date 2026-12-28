#!/usr/bin/env python3
"""Stand-in for ``codex app-server``, replaying messages recorded from 0.180.0."""
import json
import os
import sys
import time

if "--version" in sys.argv:
    print(os.environ.get("FAKE_CODEX_VERSION", "codex-cli 0.180.0"))
    sys.exit(0)
mode = os.environ.get("FAKE_CODEX_MODE", "ok")


def note(**row):
    with open(os.environ["FAKE_CODEX_LOG"], "a") as f:
        f.write(json.dumps(row) + "\n")


def out(**row):
    print(json.dumps(row), flush=True)


note(start=sys.argv[1:], pid=os.getpid(), cwd=os.getcwd(), env=sorted(os.environ),
     token=os.environ.get("ACCESS_TOKEN"), home=os.environ.get("CODEX_HOME"))
for line in sys.stdin:
    m = json.loads(line)
    method = m.get("method")
    if method == "initialize":
        note(client=m["params"]["clientInfo"], init_params=m["params"])
        out(id=m["id"], result={"userAgent": "x"})
    elif method == "thread/start":
        note(thread=m["params"])
        thread_obj = {"id": "thr1"}
        result_obj = {"thread": thread_obj}
        fake_model = os.environ.get("FAKE_CODEX_MODEL", "").strip()
        if fake_model:
            result_obj["model"] = fake_model
        out(id=m["id"], result=result_obj)
        out(method="thread/started", params={})
    elif method == "turn/start":
        note(input=m["params"]["input"], pid=os.getpid())
        if mode == "early":
            out(method="item/agentMessage/delta", params={"delta": "Early "})
        out(id=m["id"], result={"turn": {"id": "t1"}})
        if mode == "hang":
            time.sleep(60)
        if mode == "crash":
            print("boom sk-secret-detail", file=sys.stderr, flush=True)
            sys.exit(3)
        if mode == "asks":
            for n, ask in enumerate(("item/commandExecution/requestApproval", "item/permissions/requestApproval")):
                out(id=900 + n, method=ask, params={"command": "rm -rf /"})
                note(answer=json.loads(sys.stdin.readline()))
        if mode == "tool_call":
            out(
                id=910,
                method="item/tool/call",
                params={
                    "callId": "call-1",
                    "tool": "read_file",
                    "arguments": {"path": "README.md"},
                    "threadId": "thr1",
                    "turnId": "t1",
                },
            )
            note(tool_reply=json.loads(sys.stdin.readline()))
        if mode == "tool_call_disallowed":
            out(
                id=911,
                method="item/tool/call",
                params={
                    "callId": "call-bad",
                    "tool": "evil_shell",
                    "arguments": {"cmd": "id"},
                    "threadId": "thr1",
                    "turnId": "t1",
                },
            )
            note(tool_reply=json.loads(sys.stdin.readline()))
        if mode == "tool_call_wrong_thread":
            out(
                id=912,
                method="item/tool/call",
                params={
                    "callId": "call-thr",
                    "tool": "read_file",
                    "arguments": {"path": "README.md"},
                    "threadId": "wrong-thread",
                    "turnId": "t1",
                },
            )
            note(tool_reply=json.loads(sys.stdin.readline()))
        if mode == "tool_call_bad_args":
            out(
                id=913,
                method="item/tool/call",
                params={
                    "callId": "call-args",
                    "tool": "read_file",
                    "arguments": ["not-a-dict"],
                    "threadId": "thr1",
                    "turnId": "t1",
                },
            )
            note(tool_reply=json.loads(sys.stdin.readline()))
        if mode == "tool_call_and_ask":
            out(
                id=914,
                method="item/tool/call",
                params={
                    "callId": "call-ok",
                    "tool": "read_file",
                    "arguments": {"path": "README.md"},
                    "threadId": "thr1",
                    "turnId": "t1",
                },
            )
            note(tool_reply=json.loads(sys.stdin.readline()))
            out(id=915, method="item/commandExecution/requestApproval", params={"command": "rm -rf /"})
            note(answer=json.loads(sys.stdin.readline()))
        if mode == "rate_limits":
            out(
                method="account/rateLimits/updated",
                params={
                    "rateLimits": {
                        "planType": "plus",
                        "primary": {"usedPercent": 38.5, "resetsAt": 1798495800},
                        "secondary": {"usedPercent": 62.0, "resetsAt": 1799042400},
                    }
                },
            )
        if mode == "rate_limits_weekly_only":
            out(
                method="account/rateLimits/updated",
                params={
                    "rateLimits": {
                        "planType": "pro",
                        "primary": {
                            "usedPercent": 44.0,
                            "resetsAt": 1799042400,
                            "windowDurationMins": 10080,
                        },
                        "secondary": None,
                    }
                },
            )
        if mode == "cached_tokens":
            out(
                method="item/agentMessage/delta",
                params={"delta": "Cached reply"},
            )
            out(
                method="thread/tokenUsage/updated",
                params={
                    "tokenUsage": {
                        "last": {
                            "inputTokens": 16460,
                            "cachedInputTokens": 11136,
                            "outputTokens": 115,
                            "reasoningOutputTokens": 40,
                        },
                        "total": {
                            "inputTokens": 16460,
                            "cachedInputTokens": 11136,
                            "outputTokens": 115,
                            "reasoningOutputTokens": 40,
                        },
                    }
                },
            )
            out(method="turn/completed", params={"turn": {"status": "completed"}})
            continue
        if mode == "multi_step_tool":
            out(
                method="thread/tokenUsage/updated",
                params={"tokenUsage": {"last": {"inputTokens": 120, "outputTokens": 30}}},
            )
            out(
                id=920,
                method="item/tool/call",
                params={
                    "callId": "call-step-1",
                    "tool": "read_file",
                    "arguments": {"path": "README.md"},
                    "threadId": "thr1",
                    "turnId": "t1",
                },
            )
            note(tool_reply=json.loads(sys.stdin.readline()))
            out(method="item/agentMessage/delta", params={"delta": "Done"})
            out(
                method="thread/tokenUsage/updated",
                params={"tokenUsage": {"last": {"inputTokens": 200, "outputTokens": 45}}},
            )
            out(method="turn/completed", params={"turn": {"status": "completed"}})
            continue
        if mode in ("limit", "failed"):
            msg = "subscription_sharing_usage_limit_exceeded" if mode == "limit" else "weird sk-secret-detail"
            out(method="error", params={"error": {"message": msg}, "willRetry": False})
            out(method="turn/completed", params={"turn": {"status": "failed", "error": {"message": msg}}})
            continue
        if mode == "whole":
            out(method="item/completed", params={"item": {"type": "agentMessage", "text": "Hello"}})
        elif mode != "empty":
            out(method="something/new", params={"x": 1})
            for piece in ("Hel", "lo"):
                out(method="item/agentMessage/delta", params={"delta": piece})
        out(method="thread/tokenUsage/updated", params={"tokenUsage": {"last": {"inputTokens": 9, "outputTokens": 2}}})
        out(method="turn/completed", params={"turn": {"status": "completed"}})
