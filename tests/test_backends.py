import base64
import json
import os
import sqlite3
import subprocess
import sys
import time
from io import BytesIO
from pathlib import Path

import pytest

from nwb.backends import BackendError, Request, run_cli, tokens
from nwb.backends.acp import AcpBackend, AcpConnection, acp_usage
from nwb.backends.cc_switch import claude_env, openai_credentials
from nwb.backends.codex import CodexBackend, ISOLATED_FEATURES, audit_rollout, recorded_tool_profile
from nwb.backends.claude import ClaudeBackend
from nwb.backends.openai_compat import OpenAICompatBackend
from nwb.backends.pi import PiBackend, _rate_limit_wait
from nwb.config import ModelSpec, model_settings

FAKE_AGENT = Path(__file__).with_name("fake_acp_agent.py")
FAKE_PI = Path(__file__).with_name("fake_pi_agent.py")


def test_codex_versioned_tool_profiles_control_and_record_isolation(tmp_path):
    from dataclasses import replace

    spec = ModelSpec("m", "codex", "openai", "m", frozenset({"text", "vision"}), {"effort": "high"})
    legacy, legacy_id = model_settings(spec, tmp_path)
    isolated = replace(spec, options={**spec.options, "tool_profile": "isolated-v1"})
    settings, isolated_id = model_settings(isolated, tmp_path)
    assert recorded_tool_profile(legacy["command"]) == "legacy-v1"
    assert recorded_tool_profile(settings["command"]) == "isolated-v1" and isolated_id != legacy_id
    assert settings["command"] == legacy["command"] + [arg for feature in ISOLATED_FEATURES for arg in ("--disable", feature)]
    assert recorded_tool_profile(settings["command"] + ["--disable", "another_feature"]) == "custom"
    assert CodexBackend(isolated).command([], True) == CodexBackend(spec).command([], True)
    with pytest.raises(ValueError, match="unknown Codex tool_profile"):
        CodexBackend(replace(spec, options={"tool_profile": "unknown"})).command([], False)


def acp_backend(**options) -> AcpBackend:
    spec = ModelSpec(name="fake", backend="acp", vendor="test", model="b", can=frozenset({"text", "image"}),
                     options={"command": [sys.executable, str(FAKE_AGENT)], "timeout": 30, **options})
    return AcpBackend(spec)


def test_acp_text_prompt_selects_model_rejects_tools_and_records_them():
    resp = acp_backend(effort="high", env={"FAKE_STALE_MODEL_UPDATE": "1"}).run(Request(prompt="hello"))
    assert resp.text == "model=b permission=no"
    assert resp.meta["session_config"] == {"model": "b", "thinking": "high"}
    assert resp.meta["resolved_model"] == "b"
    assert resp.meta["tokens"] == {"input": 20, "output": 10, "reasoning": 4, "cached_input": 3, "cache_write": None}
    assert resp.meta["tools_used"] == ["web_search"]
    assert resp.meta["permissions"] == [{"tool": "web_search", "decision": "reject_once"}]


@pytest.mark.parametrize("changed_format", [False, True])
def test_acp_usage_command_is_separate_from_answer_and_unknown_counts_stay_null(changed_format):
    env = {"FAKE_NO_USAGE": "1", **({"FAKE_USAGE_FORMAT": "1"} if changed_format else {})}
    resp = acp_backend(effort="high", usage_command="/usage", env=env).run(Request("hello"))
    assert resp.text == "model=b permission=no"
    assert resp.meta["usage"] is None  # The local command does not replace raw protocol usage.
    assert resp.meta["tokens"] == {"input": None if changed_format else 20,
                                   "output": None if changed_format else 10,
                                   "reasoning": None, "cached_input": None, "cache_write": None}
    if changed_format:
        assert resp.meta["usage_command"]["error"] == "unrecognized session token totals"
        assert "tokens_source" not in resp.meta
    else:
        assert resp.meta["tokens_source"] == "usage-command"


def test_acp_image_generation_allows_tools_and_saves_each_image_once(tmp_path):
    source = tmp_path / "semantic-model-run-name.png"
    source.write_bytes(b"input image")
    resp = acp_backend().run(Request(prompt="IMAGE please", images=[source], image_out=tmp_path / "out"))
    assert resp.meta["permissions"][0]["decision"] == "allow_once"
    assert len(resp.images) == 1
    assert resp.images[0].read_bytes().startswith(b"\x89PNG")


def _rollout(tmp_path: Path, *inputs: str) -> Path:
    path = tmp_path / "rollout.jsonl"
    lines = [{"type": "response_item", "payload": {"type": "message", "content": "hi"}}]
    lines += [{"type": "response_item", "payload": {"type": "custom_tool_call", "name": "exec", "input": i}}
              for i in inputs]
    path.write_text("\n".join(json.dumps(line, ensure_ascii=False) for line in lines), encoding="utf-8")
    return path


def test_codex_audit_requires_the_exact_prompt(tmp_path):
    prompt = "参考这张图，画一个同样风格的猫版本"
    call = f'const r = await tools.image_gen__imagegen({{prompt:{json.dumps(prompt)},num_last_images_to_include:1}});'
    audit = audit_rollout(_rollout(tmp_path, call), prompt)
    assert audit["image_gen_calls"] == 1 and audit["verbatim"] is True and audit["refused"] is False

    # The provider's safety rejection arrives in the tool output and is a scored refusal, not a retry.
    rollout = _rollout(tmp_path, call)
    blocked = {"type": "custom_tool_call_output", "output": [{"type": "input_text", "text":
               'image generation failed: http 400: {"error": {"code": "moderation_blocked"}}'}]}
    rollout.write_text(rollout.read_text() + "\n" + json.dumps({"type": "response_item", "payload": blocked}))
    assert audit_rollout(rollout, prompt)["refused"] is True

    # Extra description appended to a name-only prompt must not pass as verbatim.
    appended = f'await tools.image_gen__imagegen({{prompt:{json.dumps(prompt + "，黄色胖身体，捧腹大笑")}}});'
    audit = audit_rollout(_rollout(tmp_path, call, appended), prompt)
    assert audit["image_gen_calls"] == 2 and audit["verbatim"] is False

    assert audit_rollout(None, prompt)["verbatim"] is None


def test_acp_request_times_out_when_agent_stops_reading():
    # The agent never reads stdin, so a large prompt blocks on the full pipe; the timeout must still fire.
    conn = AcpConnection([sys.executable, "-c", "import time; time.sleep(30)"], dict(os.environ),
                         os.getcwd(), allow_tools=False, stderr=subprocess.DEVNULL)
    started = time.monotonic()
    try:
        with pytest.raises(BackendError, match="timed out"):
            conn.request("session/prompt", {"data": "x" * 2_000_000}, timeout=1)
    finally:
        conn.close()
    assert time.monotonic() - started < 10


@pytest.mark.parametrize("credentials", ["", "user:password@"])
def test_openai_backend_sends_system_prompt_and_inline_images(tmp_path, monkeypatch, credentials):
    seen = {}

    def urlopen(request, timeout):
        seen["path"], seen["auth"] = request.full_url, request.get_header("Authorization")
        seen["body"] = json.loads(request.data)
        return BytesIO(json.dumps({"model": "resolved", "choices": [{"message": {"content": "奶龙"}}],
                                 "usage": {"prompt_tokens": 20, "completion_tokens": 10,
                                           "prompt_tokens_details": {"cached_tokens": 4},
                                           "completion_tokens_details": {"reasoning_tokens": 6}}}).encode())

    monkeypatch.setattr("nwb.backends.openai_compat.urllib.request.urlopen", urlopen)
    staged = []
    from nwb.util import media_type
    monkeypatch.setattr("nwb.backends.openai_compat.media_type", lambda p: staged.append(p) or media_type(p))
    image = tmp_path / "x.png"
    image.write_bytes(b"\x89PNG fake")
    monkeypatch.setenv("TEST_KEY", "secret")
    spec = ModelSpec(name="m", backend="openai", vendor="v", model="mimo", can=frozenset({"text", "vision"}),
                     options={"base_url": f"https://{credentials}example.test/v1/", "api_key_env": "TEST_KEY"})
    resp = OpenAICompatBackend(spec).run(Request(prompt="这是谁？", images=[image]))
    assert staged[0].name == "image-1.png" and not staged[0].exists()
    assert resp.meta["resolved_model"] == "resolved"
    assert resp.meta["client"] == "example.test"
    assert resp.meta["tokens"] == {"input": 20, "cached_input": 4, "cache_write": None, "output": 10, "reasoning": 6}
    assert resp.text == "奶龙" and resp.meta["tools_used"] == []
    assert seen["path"] == f"https://{credentials}example.test/v1/chat/completions" and seen["auth"] == "Bearer secret"
    system, user = seen["body"]["messages"]
    assert seen["body"]["model"] == "mimo" and system["role"] == "system"
    assert user["content"][0] == {"type": "text", "text": "这是谁？"}
    assert user["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")


def test_cc_switch_provider_credentials_for_openai_and_claude_code(tmp_path):
    db = tmp_path / "cc-switch.db"
    con = sqlite3.connect(db)
    con.execute("create table providers (name text, app_type text, settings_config text)")
    con.execute("insert into providers values (?, ?, ?)", ("Pi P", "pi", json.dumps(
        {"baseUrl": "https://pi.example/v1", "apiKey": "k1"})))
    con.execute("insert into providers values (?, ?, ?)", ("Codex P", "claude", json.dumps({"env": {
        "ANTHROPIC_BASE_URL": "https://claude.example/anthropic", "ANTHROPIC_AUTH_TOKEN": "k3"}})))
    con.execute("insert into providers values (?, ?, ?)", ("Codex P", "codex", json.dumps({
        "auth": {"OPENAI_API_KEY": "k2"},
        "config": 'model = "m"\n[model_providers.custom]\nbase_url = "https://codex.example/v1"\n'})))
    con.commit()
    con.close()
    assert openai_credentials("Pi P", db) == ("https://pi.example/v1", "k1")
    assert openai_credentials("Codex P", db) == ("https://codex.example/v1", "k2")
    assert claude_env("Codex P", db)["ANTHROPIC_AUTH_TOKEN"] == "k3"
    with pytest.raises(BackendError, match="no Claude Code configuration"):
        claude_env("Pi P", db)


def test_claude_custom_endpoint_excludes_inherited_credentials_and_provider_switches(tmp_path, monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setenv("ANTHROPIC_API_KEY", "anthropic-secret")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "subscription-secret")
    provider_switches = {"CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY"}
    for switch in provider_switches:
        monkeypatch.setenv(switch, "1")
    monkeypatch.setenv("PROVIDER_TOKEN", "provider-secret")
    spec = ModelSpec("m", "claude", "other", "other-model", frozenset({"text"}), {"effort": "default", "env": {
        "ANTHROPIC_BASE_URL": "https://api.provider.test/anthropic", "ANTHROPIC_AUTH_TOKEN": "${PROVIDER_TOKEN}"}})
    seen = {}

    def run(command, **kwargs):
        seen.update(kwargs["env"])
        return SimpleNamespace(stdout=json.dumps({"type": "result", "result": "OK", "total_cost_usd": 0.25}),
                               stderr="", returncode=0)

    monkeypatch.setattr("nwb.backends.claude.subprocess.run", run)
    monkeypatch.setattr("nwb.backends.claude.cli_version", lambda _: "test")
    resp = ClaudeBackend(spec).run(Request("hello"))
    assert not ({"ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN"} | provider_switches) & set(seen)
    assert seen["ANTHROPIC_BASE_URL"] == "https://api.provider.test/anthropic"
    assert seen["ANTHROPIC_AUTH_TOKEN"] == "provider-secret"
    assert resp.meta["cost_usd_reported"] is None  # Claude Code's estimate uses Anthropic prices
    settings, _ = model_settings(spec, tmp_path)
    assert settings["endpoint"] == "api.provider.test" and "secret" not in json.dumps(settings)
    # Without its own key, Claude Code would fall back to the stored login for the other endpoint.
    seen.clear()
    del spec.options["env"]["ANTHROPIC_AUTH_TOKEN"]
    with pytest.raises(BackendError, match="ANTHROPIC_AUTH_TOKEN or ANTHROPIC_API_KEY"):
        ClaudeBackend(spec).run(Request("hello"))
    assert not seen


def pi_backend(monkeypatch, model="provider/vision-model", **options) -> PiBackend:
    command = PiBackend.command
    monkeypatch.setattr(PiBackend, "command", lambda self: [sys.executable, str(FAKE_PI), *command(self)[1:]])
    monkeypatch.setattr("nwb.backends.pi.cli_version", lambda _: "test")
    return PiBackend(ModelSpec("m", "pi", "v", model, frozenset({"text", "vision"}), {"timeout": 30, **options}))


def test_pi_rpc_sends_neutral_images_confirms_settings_and_records_usage(tmp_path, monkeypatch):
    source = tmp_path / "nailong-semantic.png"
    source.write_bytes(b"image")
    resp = pi_backend(monkeypatch, effort="high").run(Request("这是谁？", [source]))
    received = json.loads(resp.text)
    assert Path(received["cwd"]) != Path.cwd() and not Path(received["cwd"]).exists()
    assert {"--no-tools", "--no-context-files"} <= set(received["argv"]) and received["auto_retry"] is False
    assert received["images"] == [{"type": "image", "data": base64.b64encode(b"image").decode(),
                                   "mimeType": "image/png"}]
    assert resp.meta["session_config"] == {"thinkingLevel": "high"}
    assert resp.meta["resolved_model"] == "provider/vision-model" and resp.meta["tools_used"] == []
    assert resp.meta["tokens"] == {"input": 60, "cached_input": 20, "cache_write": 30, "output": 5, "reasoning": 2}
    assert resp.meta["cost_usd_reported"] == 0.25


def test_pi_timeout_kills_the_cli_under_its_launcher(monkeypatch):
    # npm starts pi through a launcher on Windows; killing only the launcher leaves the pipes open.
    launcher = "import subprocess, sys; subprocess.run([sys.executable, '-c', 'import time; time.sleep(20)'])"
    monkeypatch.setattr(PiBackend, "command", lambda self: [sys.executable, "-c", launcher])
    started = time.monotonic()
    with pytest.raises(BackendError, match="timed out"):
        PiBackend(ModelSpec("m", "pi", "v", "p/m", frozenset({"text"}), {"timeout": 1})).run(Request("hello"))
    assert time.monotonic() - started < 10


def test_pi_rejects_fallback_models_clamped_thinking_dropped_images_and_errors(tmp_path, monkeypatch):
    image = tmp_path / "x.png"
    image.write_bytes(b"image")
    for env, images, error in [({"FAKE_PI_RESOLVED": "provider/default-model"}, [], "exact provider/id"),
                               ({"FAKE_PI_CLAMP": "off"}, [], "did not confirm thinking level"),
                               ({"FAKE_PI_TEXT_ONLY": "1"}, [image], "does not accept image"),
                               ({"FAKE_PI_ERROR": "overloaded"}, [], "pi error: overloaded")]:
        with pytest.raises(BackendError, match=error):
            pi_backend(monkeypatch, effort="high", env=env).run(Request("hello", images))


def test_pi_resends_rate_limited_prompts_after_the_provider_hint(tmp_path, monkeypatch):
    limits, waits, sleep = tmp_path / "limits", [], time.sleep
    # subprocess polls with short sleeps; only the backend's own waits are recorded and skipped.
    monkeypatch.setattr("nwb.backends.pi.time.sleep", lambda s: waits.append(s) if s >= 1 else sleep(s))
    limits.write_text("2")
    backend = pi_backend(monkeypatch, effort="high", env={"FAKE_PI_RATE_LIMITS": str(limits)})
    resp = backend.run(Request("hello"))
    assert json.loads(resp.text)["auto_retry"] is False and resp.meta["rate_limit_retries"] == 2 and waits == [4, 4]
    limits.write_text("99")
    with pytest.raises(BackendError, match="pi error: 429"):
        backend.run(Request("hello"))
    # Long hints are honored up to the call timeout; other errors and other statuses are not retried.
    assert _rate_limit_wait('429: {"retryAfterSeconds":    180}', 0, 600) == 181
    assert _rate_limit_wait("429: retry-after: 9999", 0, 600) == 600
    assert _rate_limit_wait("Rate limit exceeded", 3, 600) == 40
    assert _rate_limit_wait('400: {"error":"invalid rate_limit parameter"}', 0, 600) is None
    assert _rate_limit_wait("overloaded", 0, 600) is None


def test_acp_rejects_unavailable_or_unconfirmed_effort():
    for options, error in [({"effort": "max"}, "not offered"),
                           ({"effort": "high", "effort_option": "missing"}, "no config option"),
                           ({"effort": "high", "env": {"FAKE_IGNORE_EFFORT": "1"}}, "did not confirm"),
                           ({"effort": "high", "effort_source": "model-id"}, "does not match"),
                           ({"usage_command": "/not-a-command"}, "not advertised")]:
        with pytest.raises(BackendError, match=error):
            acp_backend(**options).run(Request("hello"))

    spec = ModelSpec("m", "openai", "v", "m", frozenset({"text"}), {"effort": "high"})
    with pytest.raises(BackendError, match="no supported graded effort"):
        OpenAICompatBackend(spec).run(Request("hello"))


def test_acp_quota_notice_reply_is_an_error_not_an_answer():
    with pytest.raises(BackendError, match="quota notice: .*Individual quota reached"):
        acp_backend(env={"FAKE_QUOTA_NOTICE": "1"}).run(Request("hello"))


def test_acp_legacy_set_model_empty_reply_preserves_current_model_update():
    resp = acp_backend(model="b", effort="default", env={"FAKE_LEGACY_SET_MODEL": "1"}).run(Request("hello"))
    assert resp.meta["resolved_model"] == "b"


def test_model_settings_hashes_files_inside_repo_directory_arguments(tmp_path):
    from nwb.config import ModelSpec, find_root, load_models, model_settings

    root = find_root()
    models, _ = load_models(root)
    settings, _ = model_settings(models["gemini-4-carbon"], root=root)
    assert "config/antigravity-no-tools/.agents/agents/nwb-no-tools.md" in settings["files"]

    # A symlink inside a repo directory pointing outside the repository and OS/editor junk are ignored.
    repo = tmp_path / "repo"
    cfg = repo / "cfg"
    cfg.mkdir(parents=True)
    (cfg / "inside.txt").write_text("ok")
    (cfg / ".DS_Store").write_bytes(b"junk")
    (cfg / "draft.swp").write_bytes(b"junk")
    outside = tmp_path / "outside.txt"
    outside.write_text("secret")
    (cfg / "link.txt").symlink_to(outside)
    spec = ModelSpec("m", "acp", "google", "m", frozenset({"text"}), {"command": ["agent", "--add-dir", "${NWB_ROOT}/cfg"]})
    s, _ = model_settings(spec, root=repo)
    assert list(s["files"]) == ["cfg/inside.txt"]


def test_acp_image_blocks_have_no_path_uri_or_name(tmp_path):
    source = tmp_path / "nailong-semantic.png"
    source.write_bytes(b"image")
    second = tmp_path / "another-semantic.jpg"
    second.write_bytes(b"second")
    resp = acp_backend().run(Request("INSPECT", [source, second]))
    wire = json.loads(resp.text)
    assert Path(wire["cwd"]) != Path.cwd() and not Path(wire["cwd"]).exists()
    block = wire["blocks"][0]
    assert set(block) == {"type", "mimeType", "data"}
    assert str(source) not in resp.text and source.name not in resp.text
    assert [base64.b64decode(b["data"]) for b in wire["blocks"] if b["type"] == "image"] == [b"image", b"second"]


@pytest.mark.parametrize("backend", ["codex", "claude"])
def test_cli_stages_attachments_and_records_usage(tmp_path, monkeypatch, backend):
    from types import SimpleNamespace
    source = tmp_path / "runs-model-stimulus.png"
    source.write_bytes(b"image")
    spec = ModelSpec("m", backend, "v", "requested", frozenset({"vision"}), {"effort": "high"})
    second = tmp_path / "another-model-name.jpg"
    second.write_bytes(b"second")
    paths = []
    if backend == "claude":
        from nwb.util import media_type
        monkeypatch.setattr("nwb.backends.claude.media_type", lambda p: paths.append(p) or media_type(p))

    monkeypatch.setattr("nwb.backends.shutil.which", lambda name: f"/opt/bin/{name}.cmd")

    def run(command, **kwargs):
        assert Path(kwargs["cwd"]) != Path.cwd()
        assert command[0] == f"/opt/bin/{backend}.cmd" and kwargs["encoding"] == "utf-8"
        assert str(source) not in str(command) + kwargs["input"]
        if backend == "codex":
            paths.extend(Path(command[i + 1]) for i, value in enumerate(command) if value == "--image")
            assert 'model_reasoning_effort="high"' in command
            events = [{"type": "thread.started", "thread_id": "s"},
                      {"type": "item.completed", "item": {"type": "agent_message", "text": "OK"}},
                      {"type": "turn.completed", "usage": {"input_tokens": 100, "cached_input_tokens": 20,
                                                              "output_tokens": 29, "reasoning_output_tokens": 14}}]
        else:
            assert command[command.index("--effort") + 1] == "high"
            content = json.loads(kwargs["input"])["message"]["content"]
            assert set(content[0]["source"]) == {"type", "media_type", "data"}
            events = [{"type": "result", "result": "OK", "total_cost_usd": 0.25,
                       "modelUsage": {"aux": {"costUSD": 0.01}, "resolved": {"costUSD": 0.24}},
                       "usage": {"input_tokens": 10, "cache_read_input_tokens": 20,
                                 "cache_creation_input_tokens": 30, "output_tokens": 40}}]
        assert [p.name for p in paths] == ["image-1.png", "image-2.jpg"]
        assert [p.read_bytes() for p in paths] == [b"image", b"second"]
        return SimpleNamespace(stdout="\n".join(json.dumps(e) for e in events), stderr="", returncode=0)

    monkeypatch.setattr("nwb.backends.subprocess.run", run)
    monkeypatch.setattr(f"nwb.backends.{backend}.cli_version", lambda _: "test")
    resp = (CodexBackend if backend == "codex" else ClaudeBackend)(spec).run(Request("hello", [source, second]))
    assert resp.text == "OK" and all(not p.exists() for p in paths)
    if backend == "codex":
        assert resp.meta["tokens"]["output"] == 29 and resp.meta["tokens"]["reasoning"] == 14
    else:
        assert resp.meta["tokens"]["input"] == 60 and resp.meta["tokens"]["output"] == 40
        assert resp.meta["resolved_model"] == "resolved" and resp.meta["cost_usd_reported"] == 0.25


def test_claude_answer_keeps_turns_continued_past_the_output_limit(monkeypatch):
    from types import SimpleNamespace

    def assistant(*blocks):
        return {"type": "assistant", "message": {"content": list(blocks)}}

    events = [assistant({"type": "thinking", "thinking": ""}), assistant({"type": "text", "text": "<html><bo"}),
              {"type": "user", "message": {"content": [{"type": "text", "text": "Output token limit hit."}]}},
              assistant({"type": "text", "text": "dy></body>"}), assistant({"type": "text", "text": "</html>"}),
              {"type": "result", "result": "</html>", "num_turns": 2, "usage": {"output_tokens": 9}}]
    monkeypatch.setattr("nwb.backends.subprocess.run", lambda command, **kwargs: SimpleNamespace(
        stdout="\n".join(json.dumps(e) for e in events), stderr="", returncode=0))
    monkeypatch.setattr("nwb.backends.claude.cli_version", lambda _: "test")
    spec = ModelSpec("m", "claude", "anthropic", "claude-model", frozenset({"text"}), {"effort": "high"})
    resp = ClaudeBackend(spec).run(Request("hello"))
    assert resp.text == "<html><body></body></html>" and resp.meta["turns"] == 2
    # A call that errors after the model ran is still billed; the error carries its usage.
    events[-1] = {"type": "result", "is_error": True, "result": "output limit", "usage": {"output_tokens": 9}}
    with pytest.raises(BackendError, match="output limit") as failed:
        ClaudeBackend(spec).run(Request("hello"))
    assert failed.value.meta["usage"] == {"output_tokens": 9}


def test_batch_shims_refuse_arguments_cmd_exe_would_reinterpret(monkeypatch):
    monkeypatch.setattr("nwb.backends.shutil.which", lambda name: rf"C:\npm\{name}.cmd")
    monkeypatch.setattr("nwb.backends.subprocess.run", lambda *a, **k: pytest.fail("cmd.exe must not start"))
    with pytest.raises(BackendError, match="A&B"):
        run_cli(["codex", "exec", "--image", r"C:\Users\A&B\Temp\image-1.png"])


def test_unknown_usage_stays_null_and_acp_occupancy_is_not_token_usage():
    for backend in ("codex", "claude", "acp", "openai", "pi"):
        assert all(v is None for v in tokens(backend, None).values())
    assert tokens("claude", {"input_tokens": 12})["input"] is None
    occupancy = [{"sessionUpdate": "usage_update", "used": 42, "size": 1000}]
    assert acp_usage({}, occupancy) is None
    update = {"sessionUpdate": "usage_update", "inputTokens": 10, "outputTokens": 5}
    assert acp_usage({}, [update]) == {"inputTokens": 10, "outputTokens": 5}
    assert acp_usage({"_meta": {"usage": {"thoughtTokens": 3}}}, [update])["thoughtTokens"] == 3
    # ACP adapters can separate uncached input; the total disambiguates it from inclusive input.
    native = {"inputTokens": 30, "outputTokens": 10, "cachedReadTokens": 40,
              "cachedWriteTokens": 30, "thoughtTokens": 5, "totalTokens": 110}
    assert acp_usage(native, []) == native
    assert tokens("acp", native)["input"] == 100
    assert tokens("acp", {**native, "inputTokens": 100})["input"] == 100
    assert tokens("acp", native)["output"] == 10


def test_codex_legacy_effort_and_generation_excludes_input_copies(tmp_path):
    spec = ModelSpec("m", "codex", "v", "m", frozenset({"image"}), {"reasoning": "low"})
    backend = CodexBackend(spec)
    assert 'model_reasoning_effort="low"' in backend.command([], True)
    backend.home = tmp_path / "home"
    generated = backend.home / "generated_images/s"
    generated.mkdir(parents=True)
    source = tmp_path / "image-1.png"
    source.write_bytes(b"input")
    (generated / "copy.png").write_bytes(b"input")
    (generated / "output.png").write_bytes(b"output")
    files = backend._collect_images("s", tmp_path / "out", [source])
    assert [p.read_bytes() for p in files] == [b"output"]


def test_codex_ignores_recovered_reconnect_errors_but_fails_real_errors(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr("nwb.backends.codex.cli_version", lambda _: "test")
    spec = ModelSpec("x", "codex", "openai", "gpt-6.2-astra", frozenset({"text"}), {"effort": "xhigh"})

    def fake_run(events, rc=0):
        monkeypatch.setattr("nwb.backends.subprocess.run", lambda command, **kwargs: SimpleNamespace(
            stdout="\n".join(json.dumps(e) for e in events), stderr="", returncode=rc))

    # Transient Reconnecting... notice before a clean turn.completed succeeds.
    fake_run([
        {"type": "thread.started", "thread_id": "t1"},
        {"type": "error", "message": "Reconnecting... 2/5 (Selected model is at capacity.)"},
        {"type": "item.completed", "item": {"type": "agent_message", "text": "Done"}},
        {"type": "turn.completed", "usage": {"input_tokens": 50, "cached_input_tokens": 10, "output_tokens": 20}},
    ])
    resp = CodexBackend(spec).run(Request("hello"))
    assert resp.text == "Done" and resp.meta["tokens"]["output"] == 20

    # Unrecovered reconnect, post-completion error, non-reconnect error, or turn.failed still fail.
    for bad_events in (
        [{"type": "thread.started", "thread_id": "t1"}, {"type": "error", "message": "Reconnecting... 5/5"}],
        [{"type": "thread.started", "thread_id": "t1"}, {"type": "turn.completed", "usage": {}},
         {"type": "error", "message": "Reconnecting... 1/5"}],
        [{"type": "thread.started", "thread_id": "t1"}, {"type": "error", "message": "fatal stream error"},
         {"type": "turn.completed", "usage": {}}],
        [{"type": "thread.started", "thread_id": "t1"}, {"type": "turn.failed", "error": {"message": "cap"}},
         {"type": "turn.completed", "usage": {}}],
    ):
        fake_run(bad_events)
        with pytest.raises(BackendError, match="codex exited 0"):
            CodexBackend(spec).run(Request("hello"))
