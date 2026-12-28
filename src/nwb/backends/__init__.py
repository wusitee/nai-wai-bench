"""Backends drive locally installed agent CLIs, so runs use existing logins or the CLIs' own provider
configuration instead of keys in this repository, or call OpenAI-compatible APIs directly.

Every call runs in a fresh, empty temporary working directory so agents never pick up this
repository's AGENTS.md / CLAUDE.md or any other project context.
"""

import functools
import json
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field, replace
from pathlib import Path

from nwb.config import ModelSpec
from nwb.util import expand


# Pure in-memory checklist/planning tools built into Codex (`update_plan` -> `todo_list`) and Kimi
# (`SetTodoList`/`TodoList`) that provide no external I/O or information and cannot be disabled per-call.
BOOKKEEPING_TOOLS = frozenset({"todo_list", "SetTodoList", "TodoList"})
# Kimi Code defers MCP tool schemas; its loader call is titled "Loading <tool>, <tool>".
TOOL_LOADER_PREFIX = "Loading "
MCP_FILE_READ = "read_file (allowed MCP tool)"  # Antigravity opening an allowed tool's schema or returned image


class BackendError(RuntimeError):
    """A call that produced no usable answer. `meta`, when set, is the usage the client reported for it: a
    call can fail after the provider has billed it (an output-limit error, for one), and that is recorded."""

    def __init__(self, message: str = "", meta: dict | None = None):
        super().__init__(message)
        self.meta = meta


class ProviderRefusal(BackendError):
    """The provider's safety system rejected the request or its output. This is a model outcome, not an
    infrastructure error: it is recorded and scored instead of retried."""

    def __init__(self, message: str, meta: dict):
        super().__init__(message, meta)


@dataclass(frozen=True)
class McpServer:
    """Stdio MCP server configuration attached to an official agent CLI harness."""
    name: str
    command: list[str]
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    tool_timeout_sec: int = 300


@dataclass
class Request:
    prompt: str
    images: list[Path] = field(default_factory=list)
    # When set, the backend generates an image for `prompt` and saves it into this directory.
    image_out: Path | None = None
    # When set, the backend attaches these stdio MCP servers and restricts tool use to `allowed_tools`.
    mcp_servers: list[McpServer] = field(default_factory=list)
    allowed_tools: list[str] = field(default_factory=list)
    max_turns: int | None = None


@dataclass
class Response:
    """meta always includes "tools_used": the tool calls the agent made (empty when it used none)."""
    text: str = ""
    images: list[Path] = field(default_factory=list)
    meta: dict = field(default_factory=dict)


def allowed_names(server: str, tools) -> frozenset[str]:
    """How the backends spell the tools of one MCP server."""
    return frozenset(name for t in tools for name in (f"{server}.{t}", f"mcp__{server}__{t}"))


def _arguments(label: str, call: dict) -> dict:
    """Recorded arguments of a Kimi built-in call. The title is display text, so it must match the label, and no
    other tool identity may be recorded."""
    if call.get("title") != label or call.get("kind") != "other" or call.keys() & {"name", "tool", "server", "_meta"}:
        return {}
    try:
        args = json.loads(call.get("rawInput") or "")
    except ValueError:
        return {}
    return args if isinstance(args, dict) else {}


def loads_only(label: str, call: dict, allowed: frozenset[str]) -> bool:
    """Whether a recorded tool call only loads the schemas of `allowed` MCP tools."""
    args = _arguments(label, call)
    names = args.get("names") if args.keys() == {"names"} else None
    return isinstance(names, list) and bool(names) and all(isinstance(n, str) for n in names) and \
        set(names) <= allowed and label == TOOL_LOADER_PREFIX + ", ".join(names)


def reopens_mcp_image(label: str, call: dict, session: str | None) -> bool:
    """Whether Kimi opens its own stored copy of an image that an MCP tool returned in this session. Older records name
    no session."""
    path = _arguments(label, call).get("path")
    match = isinstance(path, str) and label == f"Reading media: {path}" and \
        re.search(r"/\.kimi-code/sessions/[\w-]+/([\w-]+)/media/f_mcp_[0-9a-f]{64}\.\w+\Z", path)
    return bool(match) and session in (None, match[1])


def other_tools(meta: dict, allowed: frozenset[str]) -> list[tuple[str, dict]]:
    """Tool calls beyond the `allowed` MCP tools, planning checklists, and opening those tools' schemas or images."""
    # ACP records one `tool_calls` entry per `tools_used` label, in the same order.
    calls = meta.get("tool_calls") or []
    pairs = [(t, calls[i] if i < len(calls) else {}) for i, t in enumerate(meta.get("tools_used", []))]
    return [(t, call) for t, call in pairs
            if t not in allowed | BOOKKEEPING_TOOLS | {MCP_FILE_READ}
            and not loads_only(t, call, allowed) and not reopens_mcp_image(t, call, meta.get("session"))]


def neutral_inputs(run):
    """Stage every attachment at call time, including judges' generated-image inputs."""
    @functools.wraps(run)
    def staged(self, req: Request) -> Response:
        with tempfile.TemporaryDirectory(prefix="nwb-input-") as directory:
            images = []
            for i, source in enumerate(req.images, 1):
                target = Path(directory) / f"image-{i}{source.suffix.lower()}"
                shutil.copyfile(source, target)
                images.append(target)
            return run(self, replace(req, images=images))
    return staged


def tokens(backend: str, usage: dict | None) -> dict:
    """Normalize client telemetry; absent counters remain unknown, including partial usage."""
    u = usage or {}
    result = dict.fromkeys(("input", "cached_input", "cache_write", "output", "reasoning"))
    if backend == "codex":
        # Output already includes reasoning; total_tokens may be absent.
        result.update(input=u.get("input_tokens"), cached_input=u.get("cached_input_tokens"),
                      cache_write=u.get("cache_write_input_tokens"), output=u.get("output_tokens"),
                      reasoning=u.get("reasoning_output_tokens"))
    elif backend == "claude":
        counters = [u.get(k) for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")]
        result.update(input=sum(counters) if all(v is not None for v in counters) else None,
                      cached_input=u.get("cache_read_input_tokens"), cache_write=u.get("cache_creation_input_tokens"),
                      output=u.get("output_tokens"), reasoning=u.get("reasoning_tokens"))
    elif backend == "openai":
        result.update(input=u.get("prompt_tokens"),
                      cached_input=(u.get("prompt_tokens_details") or {}).get("cached_tokens"),
                      output=u.get("completion_tokens"),
                      reasoning=(u.get("completion_tokens_details") or {}).get("reasoning_tokens"))
    elif backend == "pi":
        # pi reports uncached input; cache reads and writes are additional, and output includes reasoning.
        counters = [u.get(k) for k in ("input", "cacheRead", "cacheWrite")]
        result.update(input=sum(counters) if all(v is not None for v in counters) else None,
                      cached_input=u.get("cacheRead"), cache_write=u.get("cacheWrite"), output=u.get("output"),
                      reasoning=u.get("reasoning"))
    elif backend == "acp":
        result.update(input=u.get("inputTokens"), cached_input=u.get("cachedReadTokens"),
                      cache_write=u.get("cachedWriteTokens"), output=u.get("outputTokens"),
                      reasoning=u.get("thoughtTokens"))
        # Some ACP adapters report uncached input. Add cache categories only when the
        # reported total demonstrates that they are additional, rather than subsets.
        if all(result[k] is not None for k in ("input", "output")):
            cache = (result["cached_input"] or 0) + (result["cache_write"] or 0)
            if u.get("totalTokens") == result["input"] + result["output"] + cache:
                result["input"] += cache
    return result


def get_backend(spec: ModelSpec):
    if spec.backend == "codex":
        from nwb.backends.codex import CodexBackend
        return CodexBackend(spec)
    if spec.backend == "claude":
        from nwb.backends.claude import ClaudeBackend
        return ClaudeBackend(spec)
    if spec.backend == "acp":
        from nwb.backends.acp import AcpBackend
        return AcpBackend(spec)
    if spec.backend == "openai":
        from nwb.backends.openai_compat import OpenAICompatBackend
        return OpenAICompatBackend(spec)
    if spec.backend == "pi":
        from nwb.backends.pi import PiBackend
        return PiBackend(spec)
    raise ValueError(f"model {spec.name}: unknown backend {spec.backend!r}")


def extra_env(spec: ModelSpec) -> dict[str, str]:
    """The model entry's `env` table with ~ and ${VAR} expanded; an unset variable fails the call."""
    try:
        return {k: expand(v) for k, v in spec.options.get("env", {}).items()}
    except RuntimeError as e:
        raise BackendError(f"model {spec.name}: {e}") from e


def cli_command(command: list[str]) -> list[str]:
    """`command` started through its executable on PATH; recorded command templates keep the bare name.
    Windows starts npm-installed CLIs only through the full path of their `.cmd` shim, and cmd.exe parses
    that command line again, so arguments it would reinterpret are refused."""
    command = [shutil.which(command[0]) or command[0], *command[1:]]
    if Path(command[0]).suffix.lower() in {".bat", ".cmd"}:
        if unsafe := next((arg for arg in command if set(arg) & set("%!&|<>^")), None):
            raise BackendError(f"cannot pass {unsafe!r} safely through {Path(command[0]).name}; use paths "
                               "without % ! & | < > ^ (e.g. set TEMP) or a native executable")
    return command


def run_cli(command: list[str], **kwargs) -> subprocess.CompletedProcess:
    """Run a CLI through `cli_command` and read its output as UTF-8."""
    # Errors from a shim can use the console code page; decoding must not hide the exit status.
    return subprocess.run(cli_command(command), capture_output=True, encoding="utf-8", errors="replace", **kwargs)


@functools.cache
def cli_version(command: str) -> str | None:
    """`<command> --version` output (first line), recorded with each result as the client version."""
    try:
        out = run_cli([command, "--version"], timeout=30).stdout
    except (OSError, subprocess.TimeoutExpired, BackendError):
        return None
    return out.strip().splitlines()[0] if out.strip() else None


def audit_calls(sent: list[str | None], raw: list[str], prompt: str) -> dict:
    """Report how many image tool calls were made and whether each one's prompt argument (`sent`, None
    when it could not be read) equals `prompt` exactly, ignoring surrounding whitespace."""
    return {
        "image_gen_calls": len(sent),
        "verbatim": bool(sent) and all(isinstance(s, str) and s.strip() == prompt.strip() for s in sent),
        "sent": sent,
        "calls": [c[:2000] for c in raw],
    }


def image_instruction(prompt: str, with_reference: bool, tool: str, save_hint: str = "") -> str:
    """Wrap a benchmark prompt so an agent forwards it to its image tool untouched."""
    ref = ", using the attached image as the reference image" if with_reference else ""
    return (
        f"Call the {tool} tool exactly once{ref}. Pass this prompt to it verbatim, character for "
        f"character, with no additions, rewrites, or translation:\n\n{prompt}\n\n"
        f"Do not search the web, do not run shell commands, do not ask questions.{save_hint} "
        "After the tool returns, reply with the single word DONE."
    )
