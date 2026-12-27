"""Models through the pi coding agent's RPC mode (`pi --mode rpc`), using pi's own logins, API keys, and
custom providers. Tools, extensions, skills, prompt templates, context files, and automatic network activity
are disabled, and the coding-agent system prompt is replaced with a neutral one."""

import base64
import json
import os
import queue
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from contextlib import nullcontext
from pathlib import Path

from nwb.backends import (BackendError, McpServer, Request, Response, cli_command, cli_version, extra_env,
                          neutral_inputs, tokens)
from nwb.config import ModelSpec
from nwb.util import media_type

SYSTEM_PROMPT = "You are a helpful assistant."
ANSWERED = ("stop", "length")
AGENT_COPY_FILES = ("auth.json", "models.json", "models-store.json", "settings.json")
DIALOG_UI_METHODS = frozenset({"select", "confirm", "input", "editor"})
# Provider rate limits arrive as an assistant error such as `429: {..."retryAfterSeconds":12...}`. pi's own retry
# cannot be used (it ends the turn first), so the prompt is resent in a fresh session after the provider's hint.
# A message that leads with another HTTP status (e.g. `400: invalid rate_limit parameter`) is not a rate limit.
RATE_LIMITED = re.compile(r"^\s*429\b|^(?!\s*\d{3}\b).*rate.?limit", re.I | re.S)
RETRY_AFTER = re.compile(r"retry.?after.?(?:seconds)?[\"'\s:=]*(\d+(?:\.\d+)?)", re.I)
RETRIES = 6


def _rate_limit_wait(error: str, attempt: int, limit: float) -> float | None:
    """Seconds to wait before resending a rate-limited prompt, or None for any other error. The provider's hint
    is honored up to the per-call timeout; without one, waits back off from 5 seconds up to 120."""
    if not RATE_LIMITED.search(error):
        return None
    hint = RETRY_AFTER.search(error)
    return min(float(hint.group(1)) + 1, limit) if hint else min(5 * 2 ** attempt, 120)


def _client() -> str | None:
    version = cli_version("pi")  # e.g. "0.73.1"
    return f"pi {version}" if version else None


def _kill_tree(proc: subprocess.Popen) -> None:
    """Kill pi with its children: on Windows pi runs under an npm `.cmd` launcher, and the node process it
    starts keeps the pipes open when only the launcher is killed."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
        return
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass  # already exited


def _total(values) -> float | None:
    values = list(values)
    return sum(values) if values and all(isinstance(v, (int, float)) for v in values) else None


class PiBackend:
    def __init__(self, spec: ModelSpec):
        self.spec = spec
        self.timeout = spec.options.get("timeout", 600)
        self.effort = spec.options.get("effort", "default")

    def command(self, *, agent_mode: bool = False, allowed_tools: list[str] | None = None) -> list[str]:
        # In single-turn mode, --no-extensions also disables pi's built-in MCP support, so no MCP servers start.
        # In MCP agent mode, built-in tools and all other extensions stay off; only builtin:mcp and the allowlisted
        # MCP tools are enabled. An empty --append-system-prompt keeps pi from appending a global APPEND_SYSTEM.md.
        if agent_mode:
            patterns = list(allowed_tools) if allowed_tools else ["mcp__nwb_blender__*"]
            cmd = [
                "pi", "--mode", "rpc", "--no-session", "--offline",
                "--no-builtin-tools", "--tools", ",".join(patterns),
                "--no-extensions", "--extension", "builtin:mcp",
                "--no-skills", "--no-prompt-templates", "--no-themes", "--no-context-files",
                "--system-prompt", SYSTEM_PROMPT, "--append-system-prompt", "",
                "--model", self.spec.model,
            ]
        else:
            cmd = [
                "pi", "--mode", "rpc", "--no-session", "--offline", "--no-tools", "--no-extensions", "--no-skills",
                "--no-prompt-templates", "--no-themes", "--no-context-files", "--system-prompt", SYSTEM_PROMPT,
                "--append-system-prompt", "", "--model", self.spec.model,
            ]
        if self.effort != "default":
            cmd += ["--thinking", self.effort]
        return cmd

    def _stage_mcp_agent_dir(self, base_env: dict[str, str], mcp_servers: list[McpServer], target: Path) -> None:
        """Build an isolated PI_CODING_AGENT_DIR carrying only auth/model/settings files plus the requested MCP
        servers, so no global mcp.json, extensions, skills, or SYSTEM.md leak into the agent run."""
        source = Path(os.path.expanduser(
            base_env.get("PI_CODING_AGENT_DIR")
            or os.environ.get("PI_CODING_AGENT_DIR")
            or str(Path.home() / ".pi" / "agent")
        ))
        for fname in AGENT_COPY_FILES:
            src = source / fname
            if src.is_file():
                dst = target / fname
                shutil.copy2(src, dst)
        servers = {
            srv.name: {
                "command": srv.command[0],
                "args": [*srv.command[1:], *srv.args],
                "env": dict(srv.env),
                "timeout": int(srv.tool_timeout_sec),
                "exposure": "direct",
            }
            for srv in mcp_servers
        }
        (target / "mcp.json").write_text(
            json.dumps({"autoEnableCodemode": False, "mcpServers": servers}, ensure_ascii=False),
            encoding="utf-8",
        )

    @neutral_inputs
    def run(self, req: Request) -> Response:
        if req.image_out is not None:
            raise BackendError("the pi backend cannot generate images")
        agent_mode = bool(req.mcp_servers)
        images = [{"type": "image", "data": base64.b64encode(Path(p).read_bytes()).decode(),
                   "mimeType": media_type(Path(p))} for p in req.images]
        allowed = (
            list(req.allowed_tools) if req.allowed_tools else [f"mcp__{s.name}__*" for s in req.mcp_servers]
        ) if agent_mode else None
        max_attempts = 1 if agent_mode else RETRIES + 1
        max_turns_reached = False
        for attempt in range(max_attempts):
            started = time.monotonic()
            env = {**os.environ, **extra_env(self.spec)}
            agent_ctx = tempfile.TemporaryDirectory(prefix="nwb-pi-agent-") if agent_mode else nullcontext(None)
            with tempfile.TemporaryDirectory(prefix="nwb-pi-") as cwd, \
                    agent_ctx as agent_dir, \
                    tempfile.TemporaryFile("w+", encoding="utf-8") as stderr:
                if agent_mode:
                    assert agent_dir is not None
                    self._stage_mcp_agent_dir(env, req.mcp_servers, Path(agent_dir))
                    env["PI_CODING_AGENT_DIR"] = agent_dir
                try:
                    state, messages, max_turns_reached = self._session(
                        cwd, stderr, env, req.prompt, images,
                        agent_mode=agent_mode, allowed_tools=allowed, max_turns=req.max_turns,
                    )
                except BackendError as e:
                    stderr.seek(0)
                    tail = stderr.read()[-600:].strip()
                    raise BackendError(f"{e}{' | stderr: ' + tail if tail else ''}") from e
            replies = [m for m in messages if m.get("role") == "assistant"]
            if not replies:
                raise BackendError("pi returned no assistant message")
            last = replies[-1]
            if agent_mode:
                break
            wait = _rate_limit_wait(str(last.get("errorMessage", "")), attempt, self.timeout)
            if last.get("stopReason") != "error" or wait is None or attempt == RETRIES:
                break
            time.sleep(wait)
        if not max_turns_reached and last.get("stopReason") not in ANSWERED:
            raise BackendError(f"pi {last.get('stopReason')}: {str(last.get('errorMessage', ''))[:800]}")
        # Sum counters over assistant messages that reported usage (excluding aborted shells lacking usage).
        usages = [m["usage"] for m in replies if isinstance(m.get("usage"), dict) and m["usage"]]
        usage = {k: _total(u.get(k) for u in usages)
                 for k in ("input", "output", "cacheRead", "cacheWrite", "reasoning")}
        usage["cost"] = _total((u.get("cost") or {}).get("total") for u in usages)
        text = "".join(b.get("text", "") for b in last.get("content", []) if b.get("type") == "text")
        if agent_mode and not text:
            for m in reversed(replies):
                candidate = "".join(b.get("text", "") for b in m.get("content", []) if b.get("type") == "text")
                if candidate:
                    text = candidate
                    break
        resolved_msg = next((m for m in reversed(replies) if m.get("provider") or m.get("model")), last)
        meta = {
            "backend": "pi", "model": self.spec.model, "client": _client(),
            "seconds": round(time.monotonic() - started, 1),
            "stop_reason": "max_turns" if max_turns_reached else last.get("stopReason"),
            "rate_limit_retries": attempt,
            "tools_used": [b.get("name") or "tool" for m in replies for b in m.get("content", [])
                           if b.get("type") == "toolCall"],
            "usage": usage, "tokens": tokens("pi", usage),
            "session_config": {"thinkingLevel": state.get("thinkingLevel")},
            "resolved_model": f"{resolved_msg.get('provider')}/{resolved_msg.get('responseModel') or resolved_msg.get('model')}",
            # pi's estimate from its model registry's list prices, also for subscription logins.
            "cost_usd_reported": usage["cost"],
        }
        if agent_mode:
            meta["turns"] = len(replies)
        return Response(text=text, meta=meta)

    def _session(self, cwd: str, stderr, env: dict[str, str], prompt: str, images: list[dict], *,
                 agent_mode: bool = False, allowed_tools: list[str] | None = None,
                 max_turns: int | None = None) -> tuple[dict, list[dict], bool]:
        """Confirm the model and thinking level, then prompt once. Closing stdin ends pi, so it stays open
        until the agent finishes."""
        cmd = self.command(agent_mode=True, allowed_tools=allowed_tools) if agent_mode else self.command()
        proc = subprocess.Popen(cli_command(cmd), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=stderr, cwd=cwd, env=env, text=True,
                                encoding="utf-8", start_new_session=True)
        lines = queue.Queue()

        def read():
            try:
                for line in proc.stdout:  # split on "\n" only: JSON strings may contain U+2028
                    lines.put(line)
            except (OSError, ValueError):
                pass  # pi was killed mid-read
            lines.put(None)

        threading.Thread(target=read, daemon=True).start()
        expired = threading.Event()
        # The watchdog bounds writes as well as waits: a large prompt (base64 images) blocks on a full pipe if
        # pi stops reading, and killing pi unblocks it.
        watchdog = threading.Timer(self.timeout, lambda: (expired.set(), _kill_tree(proc)))
        watchdog.start()

        def send(command: dict) -> None:
            try:
                proc.stdin.write(json.dumps(command, ensure_ascii=False) + "\n")
                proc.stdin.flush()
            except OSError:
                pass  # pi exited or was killed; reported by the next wait

        def _maybe_cancel_ui(event: dict) -> None:
            if event.get("type") == "extension_ui_request" and event.get("method") in DIALOG_UI_METHODS:
                send({"type": "extension_ui_response", "id": event.get("id"), "cancelled": True})

        def wait(name: str) -> dict:
            """The successful response to command `name`, or the next event of type `name`."""
            while (line := lines.get()) is not None:
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                _maybe_cancel_ui(event)
                if event.get("type") == "response":
                    if not event.get("success"):
                        raise BackendError(f"pi {event.get('command')} failed: {event.get('error')}")
                    if event.get("id") == name:
                        return event.get("data") or {}
                elif event.get("type") == name:
                    return event
            raise BackendError(f"pi timed out after {self.timeout}s" if expired.is_set()
                               else f"pi exited while waiting for {name}")

        def wait_agent_run() -> tuple[list[dict], bool]:
            """Wait for a multi-turn MCP agent run to settle, enforcing `max_turns` when set."""
            turns = 0
            max_turns_reached = False
            last_messages: list[dict] = []
            while (line := lines.get()) is not None:
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                _maybe_cancel_ui(event)
                etype = event.get("type")
                if etype == "response":
                    if not event.get("success"):
                        if event.get("id") == "abort_max_turns":
                            continue
                        raise BackendError(f"pi {event.get('command')} failed: {event.get('error')}")
                elif etype == "turn_end":
                    turns += 1
                    msg = event.get("message") or {}
                    if (
                        max_turns is not None
                        and not max_turns_reached
                        and turns >= max_turns
                        and msg.get("stopReason") == "toolUse"
                    ):
                        max_turns_reached = True
                        send({"id": "abort_max_turns", "type": "abort"})
                elif etype == "turn_start":
                    if max_turns is not None and not max_turns_reached and turns >= max_turns:
                        max_turns_reached = True
                        send({"id": "abort_max_turns", "type": "abort"})
                elif etype == "agent_end":
                    last_messages = event.get("messages") or last_messages
                elif etype == "agent_settled":
                    return last_messages, max_turns_reached
            raise BackendError(f"pi timed out after {self.timeout}s" if expired.is_set()
                               else "pi exited while waiting for agent_settled")

        try:
            # In single-turn mode pi's own retry is off (it emits agent_end first, and run() retries in a fresh
            # session). In MCP agent mode keep in-session retry on and wait for agent_settled so mid-session 429s
            # do not discard workspace progress or double-charge stateful MCP budgets.
            send({"id": "set_auto_retry", "type": "set_auto_retry", "enabled": agent_mode})
            wait("set_auto_retry")
            send({"id": "get_state", "type": "get_state"})
            state = wait("get_state")
            self._check(state, bool(images))
            send({"id": "prompt", "type": "prompt", "message": prompt, "images": images})
            if not agent_mode:
                return state, wait("agent_end").get("messages", []), False
            last_messages, max_turns_reached = wait_agent_run()
            send({"id": "get_messages", "type": "get_messages"})
            fetched = wait("get_messages").get("messages")
            return state, fetched or last_messages, max_turns_reached
        finally:
            watchdog.cancel()
            try:
                proc.stdin.close()
            except OSError:
                pass
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                _kill_tree(proc)

    def _check(self, state: dict, has_images: bool) -> None:
        """pi falls back to another model and clamps unsupported thinking levels without failing."""
        model = state.get("model")
        if not model:
            raise BackendError(f"pi has no model {self.spec.model!r}; see `pi --list-models`")
        resolved = f"{model.get('provider')}/{model.get('id')}"
        if self.spec.model.lower() not in (str(model.get("id")).lower(), resolved.lower()):
            raise BackendError(f"pi selected {resolved}, not {self.spec.model}; use an exact provider/id")
        if self.effort != "default" and state.get("thinkingLevel") != self.effort:
            raise BackendError(f"pi did not confirm thinking level {self.effort!r} for {resolved} "
                               f"(session uses {state.get('thinkingLevel')!r})")
        if has_images and "image" not in model.get("input", []):
            raise BackendError(f"pi model {resolved} does not accept image input")
