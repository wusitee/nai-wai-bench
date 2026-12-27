"""Minimal `pi --mode rpc` agent used by test_backends.py.

It reports the requested model and thinking level, unless FAKE_PI_* variables make it fall back, clamp, or
fail like pi does, and answers each prompt with JSON describing what it received. FAKE_PI_RATE_LIMITS names a
file counting the prompts, across processes, still to be refused with a provider rate-limit error.
"""

import json
import os
import sys

args = sys.argv[1:]
provider, _, model_id = os.environ.get("FAKE_PI_RESOLVED", args[args.index("--model") + 1]).partition("/")
model = {"provider": provider, "id": model_id,
         "input": ["text"] if os.environ.get("FAKE_PI_TEXT_ONLY") else ["text", "image"]}
thinking = os.environ.get("FAKE_PI_CLAMP") or (args[args.index("--thinking") + 1] if "--thinking" in args else "off")
auto_retry = True
session_messages = []
aborted = False


def send(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


for line in sys.stdin:
    command = json.loads(line)
    reply = {"id": command.get("id"), "type": "response", "command": command["type"], "success": True}
    if command["type"] == "set_auto_retry":
        auto_retry = command["enabled"]
        send(reply)
    elif command["type"] == "get_state":
        send({**reply, "data": {"model": model, "thinkingLevel": thinking}})
    elif command["type"] == "get_messages":
        send({**reply, "data": {"messages": session_messages}})
    elif command["type"] == "abort":
        aborted = True
        send(reply)
    elif command["type"] == "prompt":
        send(reply)
        agent_dir = os.environ.get("PI_CODING_AGENT_DIR")
        mcp_json = None
        staged_files = []
        if agent_dir and os.path.isdir(agent_dir):
            staged_files = sorted(os.listdir(agent_dir))
            mcp_path = os.path.join(agent_dir, "mcp.json")
            if os.path.isfile(mcp_path):
                mcp_json = json.loads(open(mcp_path, encoding="utf-8").read())
        received = {
            "cwd": os.getcwd(), "argv": args, "auto_retry": auto_retry,
            "images": command.get("images", []),
            "mcp_json": mcp_json, "staged_files": staged_files,
        }
        error = os.environ.get("FAKE_PI_ERROR")
        if limits := os.environ.get("FAKE_PI_RATE_LIMITS"):
            left = int(open(limits).read())
            if left:
                open(limits, "w").write(str(left - 1))
                error = '429: {"code":"MODEL_CALL_FAILED","data":{"retryAfterSeconds":3}}'
        if os.environ.get("FAKE_PI_MCP_MODE"):
            turns = int(os.environ.get("FAKE_PI_MCP_TURNS", "2"))
            session_messages = [{"role": "user", "content": command["message"]}]
            if os.environ.get("FAKE_PI_MCP_RETRY"):  # a refused request ends the agent loop, then pi retries in session
                refused = {"role": "assistant", "content": [], "stopReason": "error", "errorMessage": "429"}
                send({"type": "agent_end", "messages": [*session_messages, refused]})
            for t in range(turns):
                is_last = (t == turns - 1) and not os.environ.get("FAKE_PI_MCP_ALWAYS_TOOL")
                if not is_last:
                    msg = {
                        "role": "assistant", "provider": provider, "model": model_id,
                        "content": [{"type": "toolCall", "id": f"tc-{t}", "name": "mcp__nwb_blender__write_scene",
                                     "arguments": {"code": "x=1"}}],
                        "usage": {"input": 10, "output": 5, "cacheRead": 0, "cacheWrite": 0, "reasoning": 1,
                                  "cost": {"total": 0.05}},
                        "stopReason": "toolUse",
                    }
                    session_messages.append(msg)
                    send({"type": "turn_start"})
                    send({"type": "message_end", "message": msg})
                    send({"type": "turn_end", "message": msg})
                    # Give parent a brief chance to send abort if max_turns was hit.
                    import select
                    if select.select([sys.stdin], [], [], 0.05)[0]:
                        extra = json.loads(sys.stdin.readline())
                        if extra["type"] == "abort":
                            aborted = True
                            send({"id": extra.get("id"), "type": "response", "command": "abort", "success": True})
                            break
                else:
                    msg = {
                        "role": "assistant", "provider": provider, "model": model_id,
                        "content": [{"type": "text", "text": json.dumps(received)}],
                        "usage": {"input": 20, "output": 10, "cacheRead": 5, "cacheWrite": 0, "reasoning": 2,
                                  "cost": {"total": 0.10}},
                        "stopReason": "stop",
                    }
                    session_messages.append(msg)
                    send({"type": "turn_start"})
                    send({"type": "message_end", "message": msg})
                    send({"type": "turn_end", "message": msg})
            send({"type": "agent_end", "messages": session_messages})
            send({"type": "agent_settled", "aborted": aborted})
            continue
        message = {"role": "assistant", "provider": provider, "model": model_id,
                   "content": [{"type": "thinking", "thinking": "..."}, {"type": "text", "text": json.dumps(received)}],
                   "usage": {"input": 10, "output": 5, "cacheRead": 20, "cacheWrite": 30, "reasoning": 2, "totalTokens": 65,
                             "cost": {"total": 0.25}},
                   "stopReason": "error" if error else "stop", **({"errorMessage": error} if error else {})}
        session_messages = [{"role": "user", "content": command["message"]}, message]
        send({"type": "message_end", "message": message})
        send({"type": "agent_end", "messages": session_messages})
