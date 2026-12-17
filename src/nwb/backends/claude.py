"""Models through `claude -p`, with tools, MCP servers, settings, and the coding-agent system prompt all
disabled so the model answers from its own knowledge. Anthropic models use the Claude Code login; other
models use an Anthropic-compatible endpoint from the entry's `env` or a CC Switch provider."""

import base64
import json
import os
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

from nwb.backends import BackendError, Request, Response, cli_version, extra_env, neutral_inputs, run_cli, tokens
from nwb.backends.cc_switch import claude_env
from nwb.config import ModelSpec
from nwb.util import media_type

SYSTEM_PROMPT = "You are a helpful assistant."


def _client() -> str | None:
    version = cli_version("claude")  # e.g. "2.1.306 (Claude Code)"
    return f"claude-code {version.split()[0]}" if version else None


class ClaudeBackend:
    def __init__(self, spec: ModelSpec):
        self.spec = spec
        self.timeout = spec.options.get("timeout", 600)

    def command(self, *, mcp_config: Path | str | None = None, allowed_tools: list[str] | None = None,
                max_turns: int | None = None, agent_mode: bool = False) -> list[str]:
        cmd = [
            "claude", "-p", "--model", self.spec.model, "--tools", "", "--setting-sources", "",
            "--strict-mcp-config", "--no-session-persistence", "--system-prompt", SYSTEM_PROMPT,
            "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
        ]
        if (effort := self.spec.options.get("effort")) and effort != "default":
            cmd += ["--effort", effort]
        if agent_mode or mcp_config is not None:
            cmd += ["--mcp-config", str(mcp_config) if mcp_config is not None else "<mcp-config>"]
            patterns = list(allowed_tools) if allowed_tools else ["mcp__nwb_blender__*"]
            cmd += ["--allowedTools", ",".join(patterns), "--permission-mode", "dontAsk"]
            if max_turns is not None:
                cmd += ["--max-turns", str(int(max_turns))]
        return cmd

    def configured_env(self) -> dict[str, str]:
        """The CC Switch provider's environment, overridden by the entry's `env` table."""
        env = claude_env(self.spec.options["cc_switch"]) if self.spec.options.get("cc_switch") else {}
        return env | extra_env(self.spec)

    @neutral_inputs
    def run(self, req: Request) -> Response:
        if req.image_out is not None:
            raise BackendError("the claude backend cannot generate images")
        configured = self.configured_env()
        custom = bool(configured.get("ANTHROPIC_BASE_URL"))
        if custom and not (configured.get("ANTHROPIC_AUTH_TOKEN") or configured.get("ANTHROPIC_API_KEY")):
            raise BackendError(f"model {self.spec.name}: its endpoint needs ANTHROPIC_AUTH_TOKEN or ANTHROPIC_API_KEY; "
                               "otherwise Claude Code would send its own login there")
        # Inherited credentials and provider switches must not override the configured endpoint.
        provider_switches = {"CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY"}
        env = {**{k: v for k, v in os.environ.items()
                  if not (custom and (k.startswith("ANTHROPIC_") or k == "CLAUDE_CODE_OAUTH_TOKEN"
                                      or k in provider_switches))},
               **configured}
        if req.mcp_servers:
            max_timeout_ms = max(s.tool_timeout_sec for s in req.mcp_servers) * 1000
            env["ENABLE_TOOL_SEARCH"] = "false"
            env["MCP_TOOL_TIMEOUT"] = str(max_timeout_ms)
        content = [
            {"type": "image", "source": {"type": "base64", "media_type": media_type(Path(p)),
                                         "data": base64.b64encode(Path(p).read_bytes()).decode()}}
            for p in req.images
        ]
        content.append({"type": "text", "text": req.prompt})
        message = json.dumps({"type": "user", "message": {"role": "user", "content": content}})
        started = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="nwb-claude-") as cwd, \
                tempfile.TemporaryDirectory(prefix="nwb-claude-mcp-") as mcp_dir:
            mcp_config: Path | None = None
            allowed: list[str] | None = None
            if req.mcp_servers:
                servers = {}
                for srv in req.mcp_servers:
                    servers[srv.name] = {
                        "type": "stdio",
                        "command": srv.command[0],
                        "args": [*srv.command[1:], *srv.args],
                        "env": dict(srv.env),
                    }
                mcp_config = Path(mcp_dir) / "mcp.json"
                mcp_config.write_text(json.dumps({"mcpServers": servers}, ensure_ascii=False), encoding="utf-8")
                allowed = list(req.allowed_tools) if req.allowed_tools else [
                    f"mcp__{srv.name}__*" for srv in req.mcp_servers
                ]
            cmd = self.command(mcp_config=mcp_config, allowed_tools=allowed, max_turns=req.max_turns)
            try:
                proc = run_cli(cmd, input=message + "\n", cwd=cwd, env=env, timeout=self.timeout)
            except subprocess.TimeoutExpired as e:
                raise BackendError(f"claude timed out after {self.timeout}s") from e
        # A reply that reaches the output limit is continued in further turns after Claude Code's own text
        # user prompt. Tool results also arrive as `user` events, so only non-tool-result user events trigger
        # output-limit continuation concatenation.
        result, earlier, turn, tools_used = None, [], [], []
        for line in proc.stdout.splitlines():
            if line.startswith("{"):
                event = json.loads(line)
                if event.get("type") == "assistant":
                    for block in (event.get("message") or {}).get("content", []):
                        if not isinstance(block, dict):
                            continue
                        btype = block.get("type")
                        if btype == "text":
                            turn.append(block["text"])
                        elif btype == "tool_use":
                            tools_used.append(block.get("name") or "tool")
                elif event.get("type") == "user":
                    blocks = (event.get("message") or {}).get("content")
                    is_tool_result = isinstance(blocks, list) and any(
                        isinstance(b, dict) and b.get("type") == "tool_result" for b in blocks
                    )
                    if is_tool_result:
                        turn = []
                    else:
                        earlier.append("".join(turn))
                        turn = []
                elif event.get("type") == "result":
                    result = event
        max_turns_reached = bool(req.mcp_servers and result is not None and result.get("subtype") == "error_max_turns")

        def call_meta() -> dict:
            # Claude Code also lists auxiliary models in modelUsage, sometimes first; the answer costs the most.
            usage_by_model = result.get("modelUsage") or {}
            # Claude Code's cost estimate uses Anthropic prices, which do not apply to other providers' models.
            cost = None if custom else result.get("total_cost_usd")
            return {
                "backend": "claude", "model": self.spec.model, "client": _client(),
                "seconds": round(time.monotonic() - started, 1), "turns": result.get("num_turns"),
                "tokens": tokens("claude", result.get("usage")),
                "resolved_model": max(usage_by_model, key=lambda m: usage_by_model[m].get("costUSD") or 0,
                                      default=None),
                "cost_usd_reported": cost, "tools_used": tools_used, "cost_usd": cost, "usage": result.get("usage"),
            }

        if not max_turns_reached and (proc.returncode != 0 or result is None or result.get("is_error")):
            detail = (result or {}).get("result") or proc.stderr.strip()[-800:]
            # A call that fails after the model ran (output limit, mid-run API error) is still billed: keep
            # the usage Claude Code reported, so the sample record and the --max-cost budget count it.
            raise BackendError(f"claude exited {proc.returncode}: {detail}",
                               meta=call_meta() if result is not None else None)
        text = result.get("result") or ""
        if earlier:
            text = "".join(earlier) + ("".join(turn) or text)
        elif not text and turn:
            text = "".join(turn)
        meta = call_meta()
        if max_turns_reached:
            meta["stop_reason"] = "max_turns"
        return Response(text=text, meta=meta)


def endpoint(spec: ModelSpec) -> str | None:
    """Hostname of a configured Anthropic-compatible endpoint, for collection settings (never credentials)."""
    try:
        base = ClaudeBackend(spec).configured_env().get("ANTHROPIC_BASE_URL")
    except BackendError:
        return None  # Missing credentials are reported as a per-job backend error.
    return urlsplit(base).hostname if base else None
