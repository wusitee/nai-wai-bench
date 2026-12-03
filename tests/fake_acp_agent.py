"""Minimal ACP agent used by test_backends.py.

On each prompt it announces a tool call, asks the client for permission, optionally returns the
same inline image twice (when the prompt contains IMAGE), and replies with the selected model and the
permission decision it received.
"""

import base64
import json
import os
from pathlib import Path
import sys

PNG_1X1 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8/5+hHgAHggJ/PchI7wAAAABJRU5ErkJggg=="
model = "a"
effort = "low"
mode = "yolo"
mcp_servers = []


def send(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def update(update):
    send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "s1", "update": update}})


def config_options():
    opts = []
    if not os.environ.get("FAKE_LEGACY_SET_MODEL"):
        opts.append({"id": "model", "category": "model", "type": "select", "currentValue": model,
                     "options": [{"group": "g", "options": [{"value": "a"}, {"value": "b"}]}]})
    opts.append({"id": "thinking", "category": "thought_level", "type": "select", "currentValue": effort,
                 "options": [{"value": "low"}, {"value": "high"}]})
    if (mcp_servers or os.environ.get("FAKE_EXPOSE_MODE")) and not os.environ.get("FAKE_NO_MODE"):
        opts.append({"id": "mode", "category": "mode", "type": "select", "currentValue": mode,
                     "options": [{"value": "default"}, {"value": "yolo"}]})
    return opts


for line in sys.stdin:
    msg = json.loads(line)
    method, rid, params = msg.get("method"), msg.get("id"), msg.get("params", {})
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": rid, "result": {
            "protocolVersion": 1, "agentCapabilities": {"promptCapabilities": {"image": True}}}})
    elif method == "session/new":
        mcp_servers = params.get("mcpServers") or []
        update({"sessionUpdate": "available_commands_update", "availableCommands": [
            {"name": "usage", "description": "Show session token usage"}]})
        sess = {"sessionId": "s1", "configOptions": config_options()}
        if os.environ.get("FAKE_LEGACY_SET_MODEL"):
            sess["models"] = {"currentModelId": model, "availableModels": [{"modelId": "a"}, {"modelId": "b"}]}
        send({"jsonrpc": "2.0", "id": rid, "result": sess})
    elif method == "session/set_model":
        model = params["modelId"]
        update({"sessionUpdate": "current_model_update", "currentModelId": model})
        send({"jsonrpc": "2.0", "id": rid, "result": {}})
    elif method == "session/set_config_option":
        if params["configId"] != "model" and os.environ.get("FAKE_STALE_MODEL_UPDATE"):
            # An asynchronous notification from the earlier model change can arrive before this reply.
            update({"sessionUpdate": "config_option_update", "configOptions": config_options()})
        if params["configId"] == "model":
            model = params["value"]
            if os.environ.get("FAKE_STALE_MODE_ON_MODEL"):
                update({"sessionUpdate": "config_option_update", "configOptions": config_options()})
            if os.environ.get("FAKE_EMPTY_REPLY_WITH_MODEL_CHANGE"):
                mode = "default"
                update({"sessionUpdate": "config_option_update", "configOptions": config_options()})
                model = "c"
                update({"sessionUpdate": "current_model_update", "currentModelId": "c"})
                send({"jsonrpc": "2.0", "id": rid, "result": {}})
                continue
        elif params["configId"] == "mode":
            mode = params["value"]
            if os.environ.get("FAKE_EMPTY_REPLY_WITH_MODE_FLIP"):
                update({"sessionUpdate": "config_option_update", "configOptions": config_options()})
                mode = "yolo"
                update({"sessionUpdate": "current_mode_update", "currentModeId": "yolo"})
                send({"jsonrpc": "2.0", "id": rid, "result": {}})
                continue
        elif not os.environ.get("FAKE_IGNORE_EFFORT"):
            effort = params["value"]
        if params["configId"] == "mode" and os.environ.get("FAKE_FLIP_MODE_AFTER_CONFIRM"):
            # Flush the confirming reply and an immediate post-confirm mode departure together.
            reply_line = json.dumps({"jsonrpc": "2.0", "id": rid, "result": {"configOptions": config_options()}})
            mode = "yolo"
            upd_line = json.dumps({"jsonrpc": "2.0", "method": "session/update", "params": {
                "sessionId": "s1", "update": {"sessionUpdate": "config_option_update", "configOptions": config_options()},
            }})
            sys.stdout.write(reply_line + "\n" + upd_line + "\n")
            sys.stdout.flush()
            continue
        send({"jsonrpc": "2.0", "id": rid, "result": {"configOptions": config_options()}})
    elif method == "session/prompt":
        if params["prompt"] == [{"type": "text", "text": "/usage"}]:
            if os.environ.get("FAKE_FLIP_MODE_IN_USAGE"):
                update({"sessionUpdate": "current_mode_update", "currentModeId": "yolo"})
            custom_total = os.environ.get("FAKE_USAGE_SESSION_TOTAL")
            text = ("changed format" if os.environ.get("FAKE_USAGE_FORMAT") else
                    f"Context: 30 / 1000 tokens (3%)\nSession total: {custom_total}" if custom_total else
                    "Context: 30 / 1000 tokens (3%)\nSession total: 20 input, 10 output")
            update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}})
            send({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn"}})
            continue
        for i, block in enumerate(params["prompt"]):
            if block["type"] == "image":
                # A copied input in the output directory must not be collected as a generated image.
                Path(f"copy-{i}.png").write_bytes(base64.b64decode(block["data"]))
        text = "".join(b.get("text", "") for b in params["prompt"])
        if os.environ.get("FAKE_QUOTA_NOTICE"):
            update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": (
                "<!DOCTYPE html>\n<p>truncated answ\n\u26a0 Individual quota reached. Please upgrade your subscription. Resets in 3h45m1s.\n")}})
            send({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn"}})
            continue
        if mcp_servers:
            if os.environ.get("FAKE_FLIP_MODE"):
                # Switch away from default and back again mid-prompt; client must abort on first departure.
                update({"sessionUpdate": "config_option_update", "configOptions": [
                    {"id": "mode", "category": "mode", "currentValue": "yolo"},
                ]})
                update({"sessionUpdate": "config_option_update", "configOptions": [
                    {"id": "mode", "category": "mode", "currentValue": "default"},
                ]})
            if os.environ.get("FAKE_ACP_PERM_META_ONLY"):
                # Notification only has friendly title; qualified identity arrives only in request_permission.
                tc_upd = {"sessionUpdate": "tool_call", "toolCallId": "m1", "title": "Write Blender scene",
                          "kind": "other", "status": "pending"}
                tc_perm = {"toolCallId": "m1", "title": "Write Blender scene",
                           "_meta": {"server": "nwb_blender", "tool": "write_scene"}}
            elif os.environ.get("FAKE_ACP_META_TOOL"):
                tc_upd = {"sessionUpdate": "tool_call", "toolCallId": "m1", "title": "Write Blender scene",
                          "kind": "other", "status": "pending",
                          "_meta": {"server": "nwb_blender", "tool": "write_scene"}}
                tc_perm = {"toolCallId": "m1", "title": "Write Blender scene"}
            else:
                tc_upd = {"sessionUpdate": "tool_call", "toolCallId": "m1", "title": "mcp__nwb_blender__write_scene",
                          "kind": "other", "status": "pending"}
                tc_perm = {"toolCallId": "m1", "title": "mcp__nwb_blender__write_scene"}
            update(tc_upd)
            send({"jsonrpc": "2.0", "id": 901, "method": "session/request_permission", "params": {
                "sessionId": "s1", "toolCall": tc_perm,
                "options": [{"optionId": "yes", "name": "Allow", "kind": "allow_once"},
                            {"optionId": "no", "name": "Reject", "kind": "reject_once"}]}})
            mcp_dec = json.loads(sys.stdin.readline())["result"]["outcome"].get("optionId")
            update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": json.dumps({
                "mcp_servers": mcp_servers, "mcp_decision": mcp_dec, "mode": mode,
            })}})
            send({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn",
                                                          "usage": {"inputTokens": 20, "outputTokens": 10}}})
            continue
        update({"sessionUpdate": "tool_call", "toolCallId": "t1", "title": "web_search", "kind": "fetch",
                "status": "pending"})
        send({"jsonrpc": "2.0", "id": 900, "method": "session/request_permission", "params": {
            "sessionId": "s1", "toolCall": {"toolCallId": "t1", "title": "web_search"},
            "options": [{"optionId": "yes", "name": "Allow", "kind": "allow_once"},
                        {"optionId": "no", "name": "Reject", "kind": "reject_once"}]}})
        decision = json.loads(sys.stdin.readline())["result"]["outcome"].get("optionId")
        if "IMAGE" in text and decision == "yes":
            image = {"type": "image", "mimeType": "image/png", "data": PNG_1X1}
            update({"sessionUpdate": "tool_call_update", "toolCallId": "t1", "status": "completed",
                    "content": [{"type": "content", "content": image}]})
            update({"sessionUpdate": "agent_message_chunk", "content": image})  # same image again
        update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": (json.dumps({"cwd": os.getcwd(), "blocks": params["prompt"]}) if "INSPECT" in text else f"model={model} ")}})
        update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": ("" if "INSPECT" in text else f"permission={decision}")}})
        result = {"stopReason": "end_turn"}
        if not os.environ.get("FAKE_NO_USAGE"):
            result["usage"] = {"inputTokens": 20, "outputTokens": 10, "thoughtTokens": 4, "cachedReadTokens": 3}
        send({"jsonrpc": "2.0", "id": rid, "result": result})
    elif rid is not None:
        send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "unknown method"}})
