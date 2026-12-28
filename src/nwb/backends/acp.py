"""Agents that speak the Agent Client Protocol (JSON-RPC over stdio): Antigravity, DeepSeek
harness, Kimi, and others. Tool permission requests are rejected for text/vision prompts and
approved for image generation; every tool call is recorded in the response metadata."""

import base64
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from nwb.backends import (MCP_FILE_READ, BackendError, Request, Response, audit_calls, image_instruction, neutral_inputs,
                          tokens)
from nwb.config import ModelSpec
from nwb.util import IMAGE_SUFFIXES, expand, media_type

PROTOCOL_VERSION = 1
_PATH_RE = re.compile(r"(/[^\"'\s]+\.(?:png|jpe?g|webp))", re.I)
# Antigravity reports an exhausted plan quota as an ordinary end_turn reply, not as an RPC error; when the
# quota runs out mid-answer, the notice is appended as its own line after the truncated text.
_QUOTA_NOTICE = re.compile(r"^\W*Individual quota reached\b", re.I | re.M)
_EXT = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "image/gif": ".gif"}


# ACP tool kinds that may represent an MCP tool call; native shell/filesystem/web/mode kinds are never permitted.
_ACP_SAFE_MCP_KINDS = frozenset({"", "other", "read", "edit", "mcp", "tool"})
_TOOL_CALL_FIELDS = ("title", "kind", "status", "rawInput", "rawOutput", "locations", "server", "tool", "name", "args")
# Antigravity 1.6 calls MCP tools through a native `call_mcp_tool`. It first reads the tool's schema from a file,
# and stores returned images as files that the model opens with `read_file`.
_ANTIGRAVITY_FILES = r"/antigravity-acp/(?:mcp/(?P<server>[^/]+)/(?P<tool>[^/]+)\.json|brain/[\w-]+/\.system_generated/steps/\d+/media_\d+\.\w+)"


def _merge_tool_call(base: dict, incoming: dict) -> dict:
    """Chronologically fold a tool_call / tool_call_update / permission toolCall payload into `base`."""
    for key in _TOOL_CALL_FIELDS:
        if incoming.get(key) is not None:
            base[key] = incoming[key]
    if isinstance(incoming.get("_meta"), dict):
        prev_meta = base.get("_meta") if isinstance(base.get("_meta"), dict) else {}
        base["_meta"] = {**prev_meta, **incoming["_meta"]}
    return base


def _match_allowed_mcp_tool(tool_call: dict, allowed_map: dict[str, str]) -> str | None:
    """Return canonical `server.tool` name if an ACP tool_call unambiguously matches an allowed MCP tool."""
    if not allowed_map:
        return None
    if tool_call.get("name") == "call_mcp_tool":
        args = tool_call.get("rawInput") or tool_call.get("args")
        return allowed_map.get(f"{args.get('ServerName')}.{args.get('ToolName')}") if isinstance(args, dict) else None
    kind = str(tool_call.get("kind") or "").strip().lower()
    if kind not in _ACP_SAFE_MCP_KINDS:
        return None
    meta = tool_call.get("_meta") if isinstance(tool_call.get("_meta"), dict) else {}
    # Authoritative structured server metadata: never fall through to title if present.
    server = meta.get("server") or meta.get("mcpServer") or tool_call.get("server")
    tool = meta.get("tool") or meta.get("mcpTool") or tool_call.get("tool") or tool_call.get("name")
    if isinstance(server, str) and server.strip():
        if isinstance(tool, str) and tool.strip():
            return allowed_map.get(f"{server.strip()}.{tool.strip()}")
        return None
    # Authoritative structured tool/name (e.g. Antigravity's `name="mcp_nwb_blender_read_scene"`):
    # allowed_map only contains server-qualified names, so native tool names return None immediately.
    if isinstance(tool, str) and tool.strip():
        return allowed_map.get(tool.strip())
    title = str(tool_call.get("title") or "").strip()
    if not title:
        return None
    if title in allowed_map:
        return allowed_map[title]
    # Handle titles like "mcp__nwb_blender__read_scene" or "nwb_blender: read_scene (...)" without bare-name aliases.
    head = title.split("(", 1)[0].strip()
    if head in allowed_map:
        return allowed_map[head]
    cleaned = re.sub(r"[\s:/]+", ".", head)
    if cleaned in allowed_map:
        return allowed_map[cleaned]
    return None


def _reads_mcp_file(tool_call: dict, allowed_map: dict[str, str]) -> bool:
    """Whether Antigravity only opens the schema or a returned image of an allowed MCP tool."""
    args = tool_call.get("args") or tool_call.get("rawInput")
    if tool_call.get("name") != "read_file" or not isinstance(args, dict):
        return False
    match = re.search(_ANTIGRAVITY_FILES + r"\Z", str(args.get("Path")))
    return bool(match) and (match["server"] is None or f"{match['server']}.{match['tool']}" in allowed_map)


def _unmatched_tool_label(tool_call: dict, allowed_map: dict[str, str]) -> str:
    """Display label for a tool call that failed canonical MCP matching; never collides with allowed spellings."""
    if allowed_map and _reads_mcp_file(tool_call, allowed_map):
        return MCP_FILE_READ
    raw = str(tool_call.get("name") or tool_call.get("tool") or tool_call.get("title") or tool_call.get("kind") or "tool")
    if allowed_map and (raw in allowed_map or raw in allowed_map.values() or raw == MCP_FILE_READ):
        return f"unmatched:{raw}"
    return raw


_GATE_LOG = ".agents/denied.jsonl"  # the calls that the gate turned down
_ANTIGRAVITY_GATE = r"""
import json, re, sys
from pathlib import Path

try:
    data = json.load(sys.stdin)
    call = data.get("toolCall") or {}
    name, args = str(call.get("name") or ""), call.get("args") or {}
    allowed = name in ALLOWED
    if name == "call_mcp_tool":
        allowed = f"{args.get('ServerName')}.{args.get('ToolName')}" in ALLOWED
    elif name == "read_file" and data.get("artifactDirectoryPath"):
        session, path = Path(data["artifactDirectoryPath"]).resolve(), Path(str(args.get("Path"))).resolve()
        if path.is_relative_to(session / ".system_generated/steps"):
            allowed = bool(re.fullmatch(r"media_\d+\.\w+", path.name))
        elif path.suffix == ".json" and path.parent.parent == session.parents[1] / "mcp":
            allowed = f"{path.parent.name}.{path.stem}" in ALLOWED
except Exception:
    name, args, allowed = "", {}, False
if not allowed:
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps({"name": name, "args": args}) + "\n")
print(json.dumps({"decision": "allow"} if allowed else
                 {"decision": "deny", "reason": f"Tool {name!r} is disabled in nwb MCP mode"}))
"""


def _install_antigravity_pretool_hook(cwd: Path, allowed_map: dict[str, str]) -> None:
    """Install a PreToolUse hook in the session cwd so Antigravity 1.5+ hard-blocks non-MCP native tools.

    Reading files is limited to the allowed tools' schemas and the images returned in the same session."""
    agents_dir = cwd / ".agents"
    agents_dir.mkdir(parents=True, exist_ok=True)
    allowed_names = sorted(set(allowed_map.keys()) | set(allowed_map.values()))
    gate_script = agents_dir / "nwb_mcp_gate.py"
    gate_script.write_text(f"ALLOWED = frozenset({allowed_names!r})\nLOG = {str(cwd / _GATE_LOG)!r}\n{_ANTIGRAVITY_GATE}", encoding="utf-8")
    (agents_dir / "hooks.json").write_text(json.dumps({
        "nwb-mcp-only-gate": {
            "PreToolUse": [{
                "matcher": "*",
                "hooks": [{"type": "command", "command": f"{shlex.quote(sys.executable)} -P ./nwb_mcp_gate.py", "timeout": 10}],
            }]
        }
    }), encoding="utf-8")


def _build_acp_allowed_map(mcp_servers, allowed_tools: list[str]) -> dict[str, str]:
    """Map exact server-qualified MCP tool identifier spellings to canonical `server.tool` names."""
    mapping: dict[str, str] = {}
    servers = [s.name for s in mcp_servers]
    if not servers:
        return mapping
    for spec in allowed_tools:
        if "." in spec:
            srv, tool = spec.split(".", 1)
            pairs = [(srv, tool)]
        else:
            pairs = [(srv, spec) for srv in servers]
        for srv, tool in pairs:
            canonical = f"{srv}.{tool}"
            for alias in (
                canonical,
                f"mcp__{srv}__{tool}",
                f"mcp_{srv}_{tool}",
                f"{srv}__{tool}",
                f"{srv}:{tool}",
                f"{srv}: {tool}",
                f"{srv}/{tool}",
            ):
                mapping[alias] = canonical
    return mapping


class AcpConnection:
    def __init__(self, command: list[str], env: dict, cwd: str, allow_tools: bool, stderr,
                 allowed_mcp_map: dict[str, str] | None = None):
        self.allow_tools = allow_tools
        self.allowed_mcp_map = allowed_mcp_map or {}
        self.updates: list[dict] = []
        self.permissions: list[dict] = []
        self.session: str | None = None
        self.refused: set[str] = set()  # ids of the tool calls whose permission request was turned down
        self._perm_tc_events: list[tuple[int, dict]] = []
        self._pending: dict[int, list] = {}
        self._next_id = 0
        self._expired = False
        self.required_mode_id: str | None = None
        self.mode_violation: str | None = None
        self.agent_info: dict = {}
        self._lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr,
                                      cwd=cwd, env=env, text=True, encoding="utf-8", bufsize=1)
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()

    def _send(self, obj: dict) -> None:
        with self._lock:
            self._proc.stdin.write(json.dumps(obj, ensure_ascii=False) + "\n")
            self._proc.stdin.flush()

    def request_with_pos(self, method: str, params: dict, timeout: float) -> tuple[dict, int]:
        with self._lock:
            self._next_id += 1
            rid = self._next_id
            slot = self._pending[rid] = [threading.Event(), None, 0]
        # The watchdog bounds the write as well as the wait: a large prompt (base64 images) blocks on a
        # full pipe if the agent stops reading, and killing the agent unblocks it.
        watchdog = threading.Timer(timeout, self._expire)
        watchdog.start()
        try:
            try:
                self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
            except OSError:
                pass  # the agent exited or was killed; reported below
            answered = slot[0].wait(timeout)
        finally:
            watchdog.cancel()
        _, msg, reply_pos = self._pending.pop(rid)
        if msg is None:
            if self.mode_violation:
                raise BackendError(self.mode_violation)
            if not answered or self._expired:
                raise BackendError(f"ACP {method} timed out after {timeout}s")
            raise BackendError(f"ACP agent exited during {method}")
        if "error" in msg:
            raise BackendError(f"ACP {method} failed: {json.dumps(msg['error'], ensure_ascii=False)[:800]}")
        return msg.get("result") or {}, reply_pos

    def request(self, method: str, params: dict, timeout: float) -> dict:
        return self.request_with_pos(method, params, timeout)[0]

    def arm_mode_guard(self, mode_id: str | None, baseline_pos: int) -> None:
        """Atomically enable live mode enforcement and validate updates emitted since baseline_pos."""
        with self._state_lock:
            self.required_mode_id = mode_id
            if mode_id is not None:
                for upd in self.updates[baseline_pos:]:
                    self._check_mode_update(upd)

    def _expire(self) -> None:
        self._expired = True
        self._proc.kill()

    def _trip_mode_violation(self, detail: str) -> None:
        if self.mode_violation is None:
            self.mode_violation = f"ACP session left 'default' permission mode ({detail})"
        try:
            self._proc.kill()
        except OSError:
            pass

    def _check_mode_update(self, upd: object) -> None:
        if not self.required_mode_id or self.mode_violation is not None or not isinstance(upd, dict):
            return
        kind = upd.get("sessionUpdate")
        if kind == "config_option_update":
            opts = upd.get("configOptions")
            if isinstance(opts, list):
                found = next(
                    (o for o in opts if isinstance(o, dict) and o.get("id") == self.required_mode_id),
                    None,
                )
                if found is None:
                    self._trip_mode_violation(f"config option {self.required_mode_id!r} removed mid-session")
                elif found.get("currentValue") != "default":
                    self._trip_mode_violation(f"{self.required_mode_id}={found.get('currentValue')!r}")
        elif kind in ("current_mode_update", "mode_update"):
            cur = upd.get("currentModeId") or upd.get("modeId") or upd.get("mode")
            if cur is not None and cur != "default":
                self._trip_mode_violation(f"{self.required_mode_id}={cur!r}")

    def _read(self) -> None:
        try:
            for line in self._proc.stdout:
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(msg, dict):
                    continue
                if "method" not in msg:
                    slot = self._pending.get(msg.get("id"))
                    if slot:
                        with self._state_lock:
                            slot[2] = len(self.updates)
                        slot[1] = msg
                        slot[0].set()
                elif "id" in msg:
                    self._answer(msg)
                elif msg["method"] == "session/update":
                    params = msg.get("params")
                    upd = params.get("update", {}) if isinstance(params, dict) else {}
                    if isinstance(upd, dict):
                        with self._state_lock:
                            self.updates.append(upd)
                            self._check_mode_update(upd)
        except (OSError, ValueError):
            pass  # the agent was killed mid-read or its pipe closed
        finally:
            for slot in list(self._pending.values()):
                slot[0].set()

    def _answer(self, msg: dict) -> None:
        try:
            self._send(self._reply(msg))
        except OSError:
            pass  # the agent is gone; the pending request reports it

    def _reply(self, msg: dict) -> dict:
        if msg["method"] != "session/request_permission":
            return {"jsonrpc": "2.0", "id": msg["id"],
                    "error": {"code": -32601, "message": f"{msg['method']} is not supported"}}
        params = msg.get("params", {})
        options = params.get("options", [])
        incoming_tc = params.get("toolCall") if isinstance(params.get("toolCall"), dict) else {}
        tc_id = incoming_tc.get("toolCallId")
        perm_events = getattr(self, "_perm_tc_events", [])
        tool_call: dict = {}
        if tc_id is not None:
            for ev in _chronological_tool_events(self.updates, perm_events):
                if ev.get("toolCallId") == tc_id:
                    _merge_tool_call(tool_call, ev)
            if isinstance(perm_events, list):
                perm_events.append((len(self.updates), dict(incoming_tc)))
        _merge_tool_call(tool_call, incoming_tc)
        matched = _match_allowed_mcp_tool(tool_call, self.allowed_mcp_map)
        permit = self.allow_tools or (matched is not None)
        prefix = "allow" if permit else "reject"
        choice = next((o for o in options if o.get("kind") == f"{prefix}_once"), None) or \
            next((o for o in options if o.get("kind", "").startswith(prefix)), None)
        recorded = matched if matched is not None else (
            _unmatched_tool_label(tool_call, self.allowed_mcp_map) if self.allowed_mcp_map else tool_call.get("title")
        )
        self.permissions.append({"tool": recorded,
                                 "decision": choice.get("kind") if choice else "cancelled"})
        if not permit and tc_id is not None:
            self.refused.add(tc_id)
        outcome = {"outcome": "selected", "optionId": choice["optionId"]} if choice else {"outcome": "cancelled"}
        return {"jsonrpc": "2.0", "id": msg["id"], "result": {"outcome": outcome}}

    def close(self) -> None:
        try:
            self._proc.stdin.close()
        except OSError:
            pass
        self._proc.terminate()
        try:
            self._proc.wait(10)
        except subprocess.TimeoutExpired:
            self._proc.kill()


def command_template(spec: ModelSpec, agent_mode: bool = False) -> list[str]:
    """The configured command; `agent_command` replaces one that turns MCP tools off along with native tools."""
    return spec.options.get("agent_command" if agent_mode and "agent_command" in spec.options else "command", [])


class AcpBackend:
    def __init__(self, spec: ModelSpec):
        self.spec = spec
        self.timeout = spec.options.get("timeout", 600)

    def _command_and_env(self, agent_mode: bool = False) -> tuple[list[str], dict]:
        try:
            command = [expand(c) for c in command_template(self.spec, agent_mode)]
            extra = {k: expand(v) for k, v in self.spec.options.get("env", {}).items()}
        except RuntimeError as e:
            raise BackendError(f"model {self.spec.name}: {e}") from e
        if shutil.which(command[0]) is None:
            raise BackendError(f"model {self.spec.name}: command not found: {command[0]}")
        return command, {**os.environ, **extra}

    @neutral_inputs
    def run(self, req: Request) -> Response:
        gen = req.image_out is not None
        if gen and req.mcp_servers:
            raise BackendError("acp cannot combine image generation and MCP agent mode")
        command, env = self._command_and_env(agent_mode=bool(req.mcp_servers))
        allowed_map = _build_acp_allowed_map(req.mcp_servers, req.allowed_tools) if req.mcp_servers else {}
        started = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="nwb-acp-") as cwd, \
                tempfile.TemporaryFile("w+", encoding="utf-8") as stderr:
            if allowed_map:
                _install_antigravity_pretool_hook(Path(cwd), allowed_map)
            conn = AcpConnection(command, env, cwd, allow_tools=gen, stderr=stderr, allowed_mcp_map=allowed_map)
            try:
                result = self._session(conn, cwd, req, gen)
            except BackendError as e:
                stderr.seek(0)
                tail = stderr.read()[-600:].strip()
                raise BackendError(f"{e}{' | stderr: ' + tail if tail else ''}") from e
            finally:
                conn.close()
            text, tool_calls, inline = summarize(conn.updates, conn._perm_tc_events)
            mark_refused(tool_calls, conn.refused, Path(cwd) / _GATE_LOG)
            if notice := _QUOTA_NOTICE.search(text):
                raise BackendError(f"agent quota notice: {' '.join(text[notice.start():].split())[:200]}")
            tools_used = [
                (_match_allowed_mcp_tool(c, allowed_map) or _unmatched_tool_label(c, allowed_map))
                if allowed_map
                else (c.get("title") or c.get("kind") or "tool")
                for c in tool_calls
            ]
            resp = Response(text=text, meta={
                "backend": "acp", "model": self.spec.model, "stop_reason": result.get("stopReason"),
                "client": " ".join(str(conn.agent_info[k]) for k in ("name", "version") if conn.agent_info.get(k)) or None,
                "seconds": round(time.monotonic() - started, 1),
                "tools_used": tools_used,
                "tool_calls": [compact(c) for c in tool_calls], "permissions": conn.permissions,
                "session": conn.session,
            })
            usage = acp_usage(result, conn.updates)
            resp.meta.update(usage=usage, tokens=tokens("acp", usage),
                             session_config=result.get("_nwb_session_config", {}),
                             resolved_model=result.get("_nwb_resolved_model"), cost_usd_reported=None)
            if telemetry := result.get("_nwb_usage_command"):
                resp.meta["usage_command"] = telemetry
                if t_usage := telemetry.get("usage"):
                    # Authoritative /usage session totals take precedence over partial or last-turn protocol counters.
                    if usage and usage.get("inputTokens") in (None, t_usage.get("inputTokens")):
                        merged = {**{k: v for k, v in usage.items() if k != "totalTokens"}, **t_usage}
                    else:
                        merged = t_usage
                    resp.meta["tokens"] = tokens("acp", merged)
                    resp.meta["tokens_source"] = "usage-command"
            occupancy = [u for u in conn.updates if u.get("sessionUpdate") == "usage_update"]
            if occupancy:
                resp.meta["usage_updates"] = occupancy
            if result.get("_meta"):
                resp.meta["usage_meta"] = result["_meta"]
            if gen:
                inputs = {hashlib.sha256(Path(p).read_bytes()).hexdigest() for p in req.images}
                resp.images = collect_images(inline, tool_calls, Path(cwd), req.image_out, exclude=inputs)
                image_calls = [c for c in tool_calls if "image" in f"{c.get('title', '')} {c.get('kind', '')}".lower()]
                sent = [c["rawInput"].get("prompt") if isinstance(c.get("rawInput"), dict) else None
                        for c in image_calls]
                raw = [json.dumps(c.get("rawInput"), ensure_ascii=False) for c in image_calls]
                resp.meta["audit"] = audit_calls(sent, raw, req.prompt)
                if not resp.images:
                    raise BackendError(f"agent produced no image: {text[:300]}")
        return resp

    def _session(self, conn: AcpConnection, cwd: str, req: Request, gen: bool) -> dict:
        init = conn.request("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "clientCapabilities": {"fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False},
        }, 120)
        conn.agent_info = init.get("agentInfo") or {}
        if req.images and not init.get("agentCapabilities", {}).get("promptCapabilities", {}).get("image"):
            raise BackendError(f"model {self.spec.name}: agent does not accept image input")
        if auth := self.spec.options.get("auth"):
            conn.request("authenticate", {"methodId": auth}, 300)
        mcp_servers = [
            {
                "name": srv.name,
                "command": srv.command[0],
                "args": [*srv.command[1:], *srv.args],
                "env": [{"name": k, "value": v} for k, v in sorted(srv.env.items())],
            }
            for srv in req.mcp_servers
        ]
        session, session_pos = conn.request_with_pos("session/new", {"cwd": cwd, "mcpServers": mcp_servers}, 120)
        sid = conn.session = session["sessionId"]
        session_config, resolved_model, mode_id, baseline_pos, model_baseline_pos = self._configure(
            conn, sid, session, session_pos, enforce_default_mode=bool(req.mcp_servers),
        )
        conn.arm_mode_guard(mode_id, baseline_pos)
        if conn.mode_violation:
            raise BackendError(f"model {self.spec.name}: {conn.mode_violation}")
        usage_command = self.spec.options.get("usage_command")
        if usage_command:
            with conn._state_lock:
                avail_snapshot = list(conn.updates)
            commands = [c for u in avail_snapshot if u.get("sessionUpdate") == "available_commands_update"
                        for c in u.get("availableCommands", [])]
            if not any("/" + c["name"] == usage_command for c in commands):
                raise BackendError(f"usage command {usage_command!r} is not advertised by the agent")

        prompt = req.prompt
        if gen:
            hint = f" Save the generated image file into {cwd}."
            prompt = image_instruction(req.prompt, bool(req.images), "image generation", hint)
        blocks = [{"type": "image", "mimeType": media_type(Path(p)),
                   "data": base64.b64encode(Path(p).read_bytes()).decode()} for p in req.images]
        blocks.append({"type": "text", "text": prompt})
        if conn.mode_violation:
            raise BackendError(f"model {self.spec.name}: {conn.mode_violation}")
        result = conn.request("session/prompt", {"sessionId": sid, "prompt": blocks}, self.timeout)
        if conn.mode_violation:
            raise BackendError(f"model {self.spec.name}: {conn.mode_violation}")
        # Apply only updates emitted after _configure() confirmed the baseline session_config/model.
        with conn._state_lock:
            post_updates = list(conn.updates)
        for idx, update in enumerate(post_updates[baseline_pos:], start=baseline_pos):
            if update.get("sessionUpdate") == "config_option_update":
                for option in update.get("configOptions", []):
                    if isinstance(option, dict) and "id" in option:
                        session_config[option["id"]] = option.get("currentValue")
                        if option.get("category") == "model" or option["id"] == "model":
                            resolved_model = option.get("currentValue")
            elif update.get("sessionUpdate") == "current_model_update" and idx >= model_baseline_pos:
                resolved_model = update.get("currentModelId")
        if mode_id is not None and session_config.get(mode_id) != "default":
            raise BackendError(
                f"model {self.spec.name}: ACP session left 'default' permission mode "
                f"({mode_id}={session_config.get(mode_id)!r})"
            )
        if usage_command:
            with conn._state_lock:
                offset = len(conn.updates)
            perm_offset = len(conn._perm_tc_events)
            telemetry = {"command": usage_command}
            try:
                conn.request("session/prompt", {"sessionId": sid, "prompt": [
                    {"type": "text", "text": usage_command}]}, self.timeout)
                with conn._state_lock:
                    usage_tail = list(conn.updates[offset:])
                telemetry["text"] = summarize(usage_tail)[0]
                match = re.search(r"(?:^|\n)Session total: (\d+) input, (\d+) output(?:\n|$)", telemetry["text"])
                if match:
                    telemetry["usage"] = {"inputTokens": int(match[1]), "outputTokens": int(match[2])}
                else:
                    telemetry["error"] = "unrecognized session token totals"
            except BackendError as exc:
                telemetry["error"] = str(exc)
            finally:
                # A diagnostic command must never become part of the answer or tool audit.
                with conn._state_lock:
                    del conn.updates[offset:]
                del conn._perm_tc_events[perm_offset:]
            if conn.mode_violation:
                raise BackendError(f"model {self.spec.name}: {conn.mode_violation}")
            result = {**result, "_nwb_usage_command": telemetry}
        return {**result, "_nwb_session_config": session_config, "_nwb_resolved_model": resolved_model}

    def _configure(self, conn: AcpConnection, sid: str, session: dict, session_pos: int = 0,
                   *, enforce_default_mode: bool = False) -> tuple[dict, str | None, str | None, int, int]:
        wanted = dict(self.spec.options.get("config", {}))
        mode_id: str | None = None
        if enforce_default_mode:
            mode_opt = next(
                (o for o in (session.get("configOptions") or [])
                 if o.get("id") == "mode" or o.get("category") == "mode"),
                None,
            )
            if mode_opt is None or "default" not in option_values(mode_opt.get("options", [])):
                raise BackendError(
                    f"model {self.spec.name}: MCP agent mode requires an ACP 'mode' config option "
                    "supporting 'default' permission gating"
                )
            mode_id = mode_opt["id"]
            wanted.pop(mode_id, None)
        effort = self.spec.options.get("effort", "default")
        source = self.spec.options.get("effort_source")
        if source == "model-id":
            if not self.spec.model.endswith(f"-{effort}"):
                raise BackendError(f"effort={effort!r} does not match model id {self.spec.model!r}")
        elif effort not in ("default", "unexposed"):
            option = self.spec.options.get("effort_option")
            if not option:
                option = next((o["id"] for o in session.get("configOptions", [])
                               if o.get("category") == "thought_level"), None)
            if not option:
                raise BackendError(f"agent exposes no effort option for effort={effort!r}")
            if option in wanted and wanted[option] != effort:
                raise BackendError(f"conflicting effort and config.{option}")
            wanted[option] = effort
        if self.spec.model:
            wanted = {"model": self.spec.model, **wanted}
        if mode_id is not None:
            # Confirm/apply permission mode LAST so earlier model/effort switches cannot leave it off 'default'.
            wanted[mode_id] = "default"
        options = session.get("configOptions") or []
        resolved_model = (session.get("models") or {}).get("currentModelId")
        baseline_pos = session_pos
        model_pos = session_pos if resolved_model is not None else 0
        for cid, value in wanted.items():
            opt = next((o for o in options if o.get("id") == cid), None)
            if opt is None and cid == "model":
                opt = next((o for o in options if o.get("category") == "model"), None)
            if opt is None:
                if cid == "model" and session.get("models"):
                    available = [m.get("modelId") for m in session["models"].get("availableModels", [])]
                    if value not in available:
                        raise BackendError(f"model {value!r} not offered; available: {available}")
                    with conn._state_lock:
                        offset = len(conn.updates)
                    reply, set_model_pos = conn.request_with_pos(
                        "session/set_model", {"sessionId": sid, "modelId": value}, 60,
                    )
                    reported_model = (reply.get("models") or {}).get("currentModelId")
                    if reported_model is not None:
                        resolved_model = reported_model
                    else:
                        resolved_model = None
                        with conn._state_lock:
                            model_tail = list(conn.updates[offset:set_model_pos])
                        for update in model_tail:
                            if update.get("sessionUpdate") == "current_model_update" and "currentModelId" in update:
                                resolved_model = update.get("currentModelId")
                    model_pos = set_model_pos
                    continue
                raise BackendError(f"agent has no config option {cid!r}")
            values = option_values(opt.get("options", []))
            if value not in values:
                raise BackendError(f"{cid}={value!r} not offered; available: {values}")
            if opt.get("currentValue") != value:
                with conn._state_lock:
                    offset = len(conn.updates)
                reply, reply_pos = conn.request_with_pos("session/set_config_option", {
                    "sessionId": sid, "configId": opt["id"], "value": value}, 60)
                reported = reply.get("configOptions")
                if reported is not None:
                    options = reported
                    baseline_pos = reply_pos
                else:
                    with conn._state_lock:
                        cfg_tail = list(enumerate(conn.updates[offset:reply_pos], start=offset))
                    last_cfg_idx = None
                    for idx, update in cfg_tail:
                        if update.get("sessionUpdate") == "config_option_update" and update.get("configOptions"):
                            reported = update.get("configOptions")
                            last_cfg_idx = idx
                    if reported is not None and last_cfg_idx is not None:
                        options = reported
                        baseline_pos = last_cfg_idx + 1
                confirmed = next((o for o in options if isinstance(o, dict) and o.get("id") == opt["id"]), {})
                if confirmed.get("currentValue") != value:
                    raise BackendError(f"agent did not confirm {cid}={value!r}")
        current = {o["id"]: o.get("currentValue") for o in options if isinstance(o, dict) and "id" in o}
        if mode_id is not None and current.get(mode_id) != "default":
            raise BackendError(
                f"model {self.spec.name}: ACP session did not stay in 'default' permission mode "
                f"({mode_id}={current.get(mode_id)!r})"
            )
        model_option = next(
            (o for o in options if isinstance(o, dict) and (o.get("category") == "model" or o.get("id") == "model")),
            None,
        )
        if model_option:
            resolved_model = model_option.get("currentValue")
            model_baseline_pos = baseline_pos
        else:
            with conn._state_lock:
                intervening = list(conn.updates[model_pos:baseline_pos])
            for update in intervening:
                if update.get("sessionUpdate") == "current_model_update" and "currentModelId" in update:
                    resolved_model = update.get("currentModelId")
            model_baseline_pos = max(baseline_pos, model_pos)
        return current, resolved_model, mode_id, baseline_pos, model_baseline_pos


def acp_usage(result: dict, updates: list[dict]) -> dict | None:
    """Keep billable counters separate from usage_update.used/size context occupancy."""
    usage = {}
    for source in [*updates, result]:
        raw = source.get("usage") or (source.get("_meta") or {}).get("usage")
        if isinstance(raw, dict):
            usage.update(raw)
        for counters in (source, source.get("_meta") or {}):
            usage.update({k: counters[k] for k in ("totalTokens", "inputTokens", "outputTokens", "thoughtTokens",
                                                  "cachedReadTokens", "cachedWriteTokens") if k in counters})
    return usage or None


def option_values(options: list) -> list:
    values = []
    for o in options:
        if "options" in o:
            values += option_values(o["options"])
        elif "value" in o:
            values.append(o["value"])
    return values


def _chronological_tool_events(updates: list[dict], perm_events: list[tuple[int, dict]] | None = None):
    """Yield tool_call / tool_call_update / permission toolCall payloads in exact arrival order."""
    by_pos: dict[int, list[dict]] = {}
    for pos, tc in (perm_events or ()):
        by_pos.setdefault(pos, []).append(tc)
    for idx, u in enumerate(updates):
        for tc in by_pos.get(idx, ()):
            yield tc
        if isinstance(u, dict) and u.get("sessionUpdate") in ("tool_call", "tool_call_update"):
            yield u
    for pos in sorted(p for p in by_pos if p >= len(updates)):
        yield from by_pos[pos]


def summarize(updates: list[dict], perm_events: list[tuple[int, dict]] | None = None) -> tuple[str, list[dict], list[dict]]:
    """Fold session/update notifications (and permission payloads) into reply text, tool calls, and inline images."""
    text, tools, inline = [], {}, []
    for u in updates:
        kind = u.get("sessionUpdate")
        if kind == "agent_message_chunk":
            content = u.get("content", {})
            if content.get("type") == "text":
                text.append(content.get("text", ""))
            elif content.get("type") == "image":
                inline.append(content)
        elif kind in ("tool_call", "tool_call_update"):
            for c in u.get("content") or []:
                inner = c.get("content") if c.get("type") == "content" else None
                if inner and inner.get("type") == "image":
                    inline.append(inner)
    for ev in _chronological_tool_events(updates, perm_events):
        call = tools.setdefault(ev.get("toolCallId"), {"toolCallId": ev.get("toolCallId")})
        _merge_tool_call(call, ev)
    return "".join(text), list(tools.values()), inline


def mark_refused(calls: list[dict], refused: set[str], gate_log: Path) -> None:
    """Set `refused` on failed calls that were turned down before they ran, by our permission reply or by the gate."""
    lines = gate_log.read_text(encoding="utf-8").splitlines() if gate_log.is_file() else []
    denied = [(d["name"], d["args"]) for d in map(json.loads, lines)]
    for call in calls:
        if call.get("status") != "failed":
            continue
        args = call.get("args") or call.get("rawInput")
        args = args if isinstance(args, dict) else {}
        # The client may add or drop arguments between the gate and its report, so compare the shared ones.
        match = next((d for d in denied if d[0] == call.get("name") and (args.keys() & d[1].keys() or args == d[1])
                      and all(args[k] == d[1][k] for k in args.keys() & d[1].keys())), None)
        if match:
            denied.remove(match)
        if match or call.get("toolCallId") in refused:
            call["refused"] = True


def compact(call: dict) -> dict:
    """Tool call record for result metadata: display fields, any structured tool identity, and truncated inputs."""
    out = {k: call[k] for k in ("title", "kind", "status", "name", "tool", "server", "refused") if k in call}
    meta = call.get("_meta") if isinstance(call.get("_meta"), dict) else {}
    if identity := {k: meta[k] for k in ("server", "mcpServer", "tool", "mcpTool") if meta.get(k)}:
        out["_meta"] = identity
    if "rawInput" in call:
        out["rawInput"] = json.dumps(call["rawInput"], ensure_ascii=False)[:1000]
    return out


def collect_images(inline: list[dict], tool_calls: list[dict], cwd: Path, out_dir: Path,
                   exclude: set[str] = frozenset()) -> list[Path]:
    """Save images returned inline, written to the session directory, or referenced by tool calls,
    skipping duplicates (agents often return the same image inline and as a file) and any image whose
    SHA-256 is in `exclude` (the input images, which agents may copy and reference)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    saved, seen = [], set(exclude)

    def keep(data: bytes, name: str) -> None:
        digest = hashlib.sha256(data).hexdigest()
        if digest not in seen:
            seen.add(digest)
            dst, n = out_dir / name, 1
            while dst.exists():  # distinct images can share a file name
                dst = out_dir / f"{Path(name).stem}-{n}{Path(name).suffix}"
                n += 1
            dst.write_bytes(data)
            saved.append(dst)

    for i, block in enumerate(inline):
        keep(base64.b64decode(block["data"]), f"inline-{i}{_EXT.get(block.get('mimeType'), '.png')}")
    files = [p for p in cwd.rglob("*") if p.suffix.lower() in IMAGE_SUFFIXES]
    files += [Path(m) for m in _PATH_RE.findall(json.dumps(tool_calls, ensure_ascii=False))]
    for src in files:
        if src.is_file():
            keep(src.read_bytes(), src.name)
    return saved
