import base64
import hashlib
import io
import json
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from nwb import bill, cli, contributions, frontend, frontend_blender, frontend_render, frontend_report, frontend_results, frontend_site, provenance, tracks
from nwb.backends import BackendError, McpServer, Request, Response
from nwb.backends.acp import AcpBackend
from nwb.backends.claude import ClaudeBackend
from nwb.backends.codex import CodexBackend, ISOLATED_FEATURES, recorded_tool_profile
from nwb.backends.openai_compat import OpenAICompatBackend
from nwb.backends.pi import PiBackend
from nwb.config import ModelSpec, find_root, load_models, model_settings
from nwb.util import write_json

ROOT = find_root()


def _blender_sandbox_available() -> bool:
    return bool(shutil.which("blender") and shutil.which("bwrap"))


blender_e2e = pytest.mark.skipif(not _blender_sandbox_available(), reason="needs blender and bwrap")

UNIFIED_STATIC_SCENE = """
import bpy, bmesh, mathutils

scene = bpy.context.scene
chars = bpy.data.collections.new("Characters")
scene.collection.children.link(chars)
hero = bpy.data.collections.new("nailong")
chars.children.link(hero)

bm = bmesh.new()
bmesh.ops.create_uvsphere(bm, u_segments=24, v_segments=12, radius=0.65)
mesh = bpy.data.meshes.new("UnifiedBody")
bm.to_mesh(mesh)
bm.free()
obj = bpy.data.objects.new("UnifiedBody", mesh)
obj.location = (0.0, 0.0, 0.7)
mat = bpy.data.materials.new("Yellow")
bsdf = mat.node_tree.nodes.get("Principled BSDF")
bsdf.inputs["Base Color"].default_value = (0.95, 0.78, 0.15, 1.0)
obj.data.materials.append(mat)
hero.objects.link(obj)

cam_data = bpy.data.cameras.new("RefCam")
cam_obj = bpy.data.objects.new("RefCam", cam_data)
cam_obj.location = (0.0, -3.2, 0.9)
cam_obj.rotation_euler = (mathutils.Vector((0.0, 0.0, 0.7)) - cam_obj.location).to_track_quat("-Z", "Y").to_euler()
scene.collection.objects.link(cam_obj)
scene.camera = cam_obj

light_data = bpy.data.lights.new("Key", type="SUN")
light_data.energy = 3.0
light_obj = bpy.data.objects.new("Key", light_data)
light_obj.rotation_euler = (0.6, 0.2, 0.4)
scene.collection.objects.link(light_obj)

world = bpy.data.worlds.new("World")
world.node_tree.nodes["Background"].inputs[0].default_value = (0.85, 0.9, 0.95, 1.0)
scene.world = world
"""

FLAT_PLANE_SCENE = UNIFIED_STATIC_SCENE.replace(
    "bmesh.ops.create_uvsphere(bm, u_segments=24, v_segments=12, radius=0.65)",
    "bmesh.ops.create_grid(bm, x_segments=4, y_segments=4, size=0.8)\n"
    "bmesh.ops.rotate(bm, cent=(0,0,0), matrix=mathutils.Matrix.Rotation(1.5707963, 3, 'X'), verts=bm.verts)",
)

ANIMATED_LOOP_SCENE = UNIFIED_STATIC_SCENE + """
# Native periodic animation with 1500 ms exact period via cyclic F-curve modifier
obj.location = (-0.5, 0.0, 0.7)
obj.keyframe_insert(data_path="location", frame=0)
obj.location = (0.5, 0.0, 0.7)
obj.keyframe_insert(data_path="location", frame=750)
obj.location = (-0.5, 0.0, 0.7)
obj.keyframe_insert(data_path="location", frame=1500)
for fc in obj.animation_data.action.layers[0].strips[0].channelbags[0].fcurves if hasattr(obj.animation_data.action, "layers") else obj.animation_data.action.fcurves:
    fc.modifiers.new(type="CYCLES")
"""

ANIMATED_NONLOOP_SCENE = UNIFIED_STATIC_SCENE + """
# Linear motion that does not loop at t + D
obj.location = (-0.6, 0.0, 0.7)
obj.keyframe_insert(data_path="location", frame=0)
obj.location = (0.8, 0.0, 0.7)
obj.keyframe_insert(data_path="location", frame=3000)
"""


def test_golden_web_compatibility_prompts_settings_and_cli_default(tmp_path, monkeypatch):
    corpus = frontend.load_corpus(ROOT)
    # Existing 2D SVG prompt hashes must stay identical.
    assert frontend.sha256_text(frontend.subject_prompt(corpus, corpus.task("001"), "2d-s1")) == (
        "86bf9c71c62f666a92cce42366577815f4c913b887483bf6ef90b10623916f11"
    )
    assert frontend.sha256_text(frontend.subject_prompt(corpus, corpus.memory, "2d-mem")) == (
        "4043134c78ee044981c2be36804778d327e237c1419c24e509e07d71bd83a549"
    )

    # Web model_settings digests stay identical; Blender agent settings match runtime command flags.
    models, _ = load_models(ROOT)
    expected_ids = {
        "opus-5.5": "1e77488ebc8a6fba",
        "gpt-6.2-astra": "5f771358490e1cf0",
        "gpt-6.1-sol": "3dd3bd14bb05cc84",
        "kimi-k3": "59732430074e0a9b",
    }
    for name, expected in expected_ids.items():
        web_s, web_id = model_settings(models[name], ROOT)
        assert web_id == expected and "agent" not in web_s
        bl_s, bl_id = model_settings(models[name], ROOT, agent=frontend_blender.BLENDER_AGENT_SETTINGS)
        assert bl_id != web_id and bl_s["agent"] == frontend_blender.BLENDER_AGENT_SETTINGS
        assert "/tmp" not in json.dumps(bl_s) and sys.executable not in json.dumps(bl_s)
        if models[name].backend == "claude":
            idx = bl_s["command"].index("--allowedTools")
            assert bl_s["command"][idx + 1] == ",".join(
                f"mcp__nwb_blender__{t}" for t in frontend_blender.BLENDER_MCP_TOOLS
            )
        elif models[name].backend == "codex":
            for t in frontend_blender.BLENDER_MCP_TOOLS:
                assert f'mcp_servers.nwb_blender.tools.{t}.approval_mode="approve"' in bl_s["command"]

    # CLI --kinds defaults to "all" (2D SVG + Blender 3D) and rejects retired three.js groups/kinds.
    args = cli.build_parser().parse_args(["frontend", "collect", "--models", "opus-5.5"])
    assert args.kinds == "all"
    assert frontend.select_kinds("2d") == list(frontend.WEB_2D_KINDS)
    assert frontend.select_kinds("blender") == list(frontend.BLENDER_KINDS)
    assert frontend.select_kinds("2d,blender-s1") == [*frontend.WEB_2D_KINDS, "blender-s1"]
    assert frontend.select_kinds("all") == list(frontend.KINDS)
    for bad in ("bogus", "3d", "web", "3d-s1"):
        with pytest.raises(ValueError, match="unknown kind"):
            frontend.select_kinds(bad)

    # Default `--kinds all` runs Blender preflight and hints at `--kinds 2d` on unsupported backends.
    openai_spec = ModelSpec("oa", "openai", "openai", "gpt-x", frozenset({"vision"}))
    with pytest.raises(ValueError, match=r"pass --kinds 2d"):
        cli.cmd_frontend(
            cli.build_parser().parse_args(["frontend", "collect", "--run", str(tmp_path / "def"), "--models", "oa"]),
            ROOT, {"oa": openai_spec}, {},
        )

    # Release manifest 0.1.0 builds offline without blender or bwrap installed.
    orig_which = shutil.which
    monkeypatch.setattr("shutil.which", lambda name: None if name in ("blender", "bwrap") else orig_which(name))
    from nwb import release
    out = tmp_path / "release-out"
    assert release.build(ROOT, ROOT / "releases/0.1.0.toml", out).is_file()


def test_blender_static_ast_gate_preflight_and_cgroup_fail_closed(tmp_path, monkeypatch):
    # Valid code including __init__, getattr, read_factory_settings must pass without false positives.
    good = (
        "import bpy, bmesh, math, numpy as np\n"
        "class Rig:\n"
        "    def __init__(self): self.v = getattr(bpy.data, 'objects')\n"
        "bpy.ops.wm.read_factory_settings(use_empty=True)\n"
    )
    assert frontend_blender.static_gates_blender(good) == []
    assert any("no scene.py" in g for g in frontend_blender.static_gates_blender(None))
    assert any("larger than" in g for g in frontend_blender.static_gates_blender("x = 1\n" * 60000))
    assert any("syntax error" in g for g in frontend_blender.static_gates_blender("def broken(:"))
    assert any("disallowed imports" in g for g in frontend_blender.static_gates_blender("import os\nos.listdir('.')"))
    assert any("disallowed loader/dynamic calls" in g for g in frontend_blender.static_gates_blender("open('/etc/passwd')"))
    assert any("disallowed loader/dynamic calls" in g for g in frontend_blender.static_gates_blender(
        "import bpy\nbpy.data.images.load('/tmp/a.png')"
    ))
    assert any("disallowed loader/dynamic calls" in g for g in frontend_blender.static_gates_blender(
        "import bpy\nbpy.ops.wm.obj_import(filepath='/tmp/a.obj')"
    ))

    # Fail-closed when bwrap is missing.
    frontend_blender._blender_info_for.cache_clear()
    monkeypatch.setattr(frontend_blender.shutil, "which", lambda name: None if name == "bwrap" else "/usr/bin/blender")
    with pytest.raises(ValueError, match="bubblewrap"):
        frontend_blender.blender_info()
    frontend_blender._blender_info_for.cache_clear()

    # Setup probes obey the absolute deadline instead of ignoring it with fixed timeouts.
    fake_bwrap = tmp_path / "bwrap"
    fake_blender = tmp_path / "blender"
    fake_bwrap.write_text("", encoding="utf-8")
    fake_blender.write_text("", encoding="utf-8")
    frontend_blender._OPT_MOUNTS_CACHE.clear()
    with pytest.raises(TimeoutError, match="mount discovery"):
        frontend_blender._discover_opt_mounts(str(fake_blender), deadline=0.0)

    # Fail-closed when systemd user cgroup is unavailable unless NWB_BLENDER_ALLOW_NO_CGROUP=1.
    monkeypatch.setattr(frontend_blender, "_systemd_scope_available", lambda **kw: False)
    monkeypatch.setattr(frontend_blender, "_discover_opt_mounts", lambda *a, **kw: ())
    monkeypatch.delenv("NWB_BLENDER_ALLOW_NO_CGROUP", raising=False)
    with pytest.raises(ValueError, match="cgroup"):
        frontend_blender._build_bwrap_cmd(
            str(fake_bwrap), str(fake_blender), binds=[], chdir="/tmp", blender_args=["--version"], require_cgroup=True,
        )
    monkeypatch.setenv("NWB_BLENDER_ALLOW_NO_CGROUP", "1")
    cmd, use_systemd = frontend_blender._build_bwrap_cmd(
        str(fake_bwrap), str(fake_blender), binds=[], chdir="/tmp", blender_args=["--version"], require_cgroup=True,
    )
    assert not use_systemd and "--hostname" in cmd and "nwb-sandbox" in cmd

    # When systemd scope is available, MemoryMax, MemorySwapMax=0, OOMPolicy=kill, and TasksMax are enforced.
    monkeypatch.setattr(frontend_blender, "_systemd_scope_available", lambda **kw: True)
    cmd_sd, use_sd = frontend_blender._build_bwrap_cmd(
        str(fake_bwrap), str(fake_blender), binds=[], chdir="/tmp", blender_args=["--version"], require_cgroup=True,
    )
    assert use_sd and "MemoryMax=8G" in cmd_sd and "MemorySwapMax=0" in cmd_sd and "OOMPolicy=kill" in cmd_sd and "TasksMax=256" in cmd_sd

    # Preflight checks Blender version series, backend allowlist, and no-tools ACP patches.
    monkeypatch.setattr(frontend_blender, "blender_info", lambda: frontend_blender.BlenderInfo("/usr/bin/blender", "/usr/bin/bwrap", "5.2.9", "abc"))
    with pytest.raises(ValueError, match="pins Blender 5.3"):
        frontend_blender.preflight([])

    monkeypatch.setattr(frontend_blender, "blender_info", lambda: frontend_blender.BlenderInfo("/usr/bin/blender", "/usr/bin/bwrap", "5.3.0", "abc"))
    bad_oai = ModelSpec("o", "openai", "v", "m", frozenset({"vision"}))
    bad_acp = ModelSpec("d", "acp", "deepseek", "m", frozenset({"vision"}),
                        {"command": ["dsh", "--patch", "config/dsh-no-tools.patch.yml"]})
    ok_models = [
        ModelSpec("c", "claude", "anthropic", "claude-opus-5-5", frozenset({"vision"})),
        ModelSpec("x", "codex", "openai", "gpt-6.2-astra", frozenset({"vision"})),
        ModelSpec("a", "acp", "google", "gemini-4-argon-high", frozenset({"vision"}), {"command": ["agy"]}),
        ModelSpec("p", "pi", "tencent", "tokenrhythm/hy4", frozenset({"vision"})),
    ]
    frontend_blender.preflight(ok_models)
    with pytest.raises(ValueError, match="unsupported model"):
        frontend_blender.preflight([bad_oai])
    with pytest.raises(ValueError, match="disable tools"):
        frontend_blender.preflight([bad_acp])
    monkeypatch.setattr(frontend_blender, "fcntl", None)
    with pytest.raises(RuntimeError, match="requires Linux/POSIX"):
        frontend_blender.preflight([])


def test_phase3_manifest_verification_bounded_stdio_and_gif_timing(tmp_path):
    from PIL import Image

    # Bounded stdio tail keeps host memory capped even on large child streams.
    stream = io.BytesIO(b"A" * 100_000 + b"TAIL_MARKER")
    buf: list[bytes] = []
    frontend_blender._drain_tail(stream, 1024, buf)
    assert len(buf[0]) == 1024 and buf[0].endswith(b"TAIL_MARKER")

    # Directory entry quota counts directories as well as files and terminates early.
    dir_quota_test = tmp_path / "dir_quota"
    dir_quota_test.mkdir()
    for i in range(6):
        (dir_quota_test / f"d{i}").mkdir()
    assert frontend_blender._dir_quota_exceeded(dir_quota_test, 1024 * 1024, 5) is not None

    # Even a valid full render needs room for all poses, loop checks, views, two repeats and a manifest.
    for task in frontend.load_corpus(ROOT).for_render().tasks.values():
        previews = frontend_blender._expected_gif_schedule(task.duration_ms, frontend_blender.PREVIEW_FPS)
        needed = 2 * len(task.frames) + len(frontend.VIEWS) + 3 + len(previews)
        assert frontend_blender._render_entry_limit("full", True, task.duration_ms) >= needed
        assert frontend_blender._render_entry_limit("preview", True, task.duration_ms) == 256

    # Manifest verification rejects truncated outputs, unsafe filenames, and aliased determinism/view/GIF entries.
    out_dir = tmp_path / "p2"
    out_dir.mkdir()
    Image.new("RGB", (32, 32), (100, 120, 140)).save(out_dir / "frame_00.png")
    Image.new("RGB", (32, 32), (100, 120, 140)).save(out_dir / "view_side.png")
    with pytest.raises(ValueError, match="incomplete view manifest"):
        frontend_blender._verify_phase2_manifest(
            {"gates": [], "frames": [{"file": "frame_00.png", "t": 0}], "views": [],
             "determinism": [{"file": "det_00.png", "t": 0, "frame_index": 0}]},
            p2_out=out_dir, width=32, height=32, times=[0], views=["side"], mode="full", animated=False, duration_ms=0,
        )
    with pytest.raises(ValueError, match="invalid determinism entry"):
        frontend_blender._verify_phase2_manifest(
            {"gates": [], "frames": [{"file": "frame_00.png", "t": 0}],
             "views": [{"file": "view_side.png", "view": "side", "t": 0}],
             "determinism": [{"file": "frame_00.png", "t": 0, "frame_index": 0}]},
            p2_out=out_dir, width=32, height=32, times=[0], views=["side"], mode="full", animated=False, duration_ms=0,
        )
    with pytest.raises(ValueError, match="invalid sandbox filename"):
        frontend_blender._verify_phase2_manifest(
            {"gates": [], "frames": [{"file": "../escape.png", "t": 0}], "views": []},
            p2_out=out_dir, width=32, height=32, times=[0], views=[], mode="preview", animated=False, duration_ms=0,
        )

    # Animated GIF delays sum accurately to duration_ms.
    raw = (out_dir / "frame_00.png").read_bytes()
    gif_path = tmp_path / "loop.gif"
    frontend_blender._save_gif([raw] * 18, gif_path, [80] * 12 + [90] * 6)
    with Image.open(gif_path) as im:
        total = 0
        for i in range(im.n_frames):
            im.seek(i)
            total += im.info.get("duration", 0)
        assert total == 1500


def test_mcp_server_protocol_budget_persistence_error_handling_and_images(tmp_path):
    from PIL import Image
    from nwb.blender_mcp import SUPPORTED_PROTOCOLS, BlenderWorkspace, handle_rpc, summarize_audit

    # Subprocess protocol test (initialize negotiation, tools/list, write/edit/read, budget exhaustion).
    ws_dir = tmp_path / "ws"
    audit = tmp_path / "audit.jsonl"
    cfg = tmp_path / "cfg.json"
    write_json(cfg, {
        "workspace": str(ws_dir),
        "audit_path": str(audit),
        "kind": "blender-s1",
        "width": 240,
        "height": 242,
        "duration_ms": 0,
        "timestamps": [0],
        "budget": {"max_tool_calls": 4, "max_previews": 1, "max_blender_seconds": 60},
    })
    proc = subprocess.Popen(
        [sys.executable, "-P", "-m", "nwb.blender_mcp", "--config", str(cfg)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1,
    )

    def rpc(msg: dict) -> dict | None:
        proc.stdin.write(json.dumps(msg) + "\n")
        proc.stdin.flush()
        if "id" not in msg:
            return None
        line = proc.stdout.readline()
        assert line, proc.stderr.read()
        return json.loads(line)

    try:
        init = rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2099-01-01"}})
        assert init["result"]["protocolVersion"] == SUPPORTED_PROTOCOLS[-1]
        rpc({"jsonrpc": "2.0", "method": "notifications/initialized"})
        tools = rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        assert [t["name"] for t in tools["result"]["tools"]] == ["read_scene", "write_scene", "edit_scene", "render_preview"]

        r_empty = rpc({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "read_scene", "arguments": {}}})
        assert json.loads(r_empty["result"]["content"][0]["text"])["exists"] is False

        r_write = rpc({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                       "params": {"name": "write_scene", "arguments": {"code": "import bpy\nx = 1\n"}}})
        assert json.loads(r_write["result"]["content"][0]["text"])["saved"] is True

        r_edit = rpc({"jsonrpc": "2.0", "id": 5, "method": "tools/call",
                      "params": {"name": "edit_scene", "arguments": {"old_string": "x = 1", "new_string": "x = 2"}}})
        assert json.loads(r_edit["result"]["content"][0]["text"])["saved"] is True
        assert (ws_dir / "scene.py").read_text() == "import bpy\nx = 2\n"

        # 4th tool call succeeds; 5th hits max_tool_calls budget.
        rpc({"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "read_scene", "arguments": {}}})
        r_over = rpc({"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "read_scene", "arguments": {}}})
        assert r_over["result"]["isError"] is True
        assert "budget exhausted" in r_over["result"]["content"][0]["text"]
    finally:
        proc.stdin.close()
        proc.wait(10)
    assert proc.returncode == 0
    summary = summarize_audit(audit)
    assert summary["budget_exhausted"] is True and summary["tool_calls"] == 5

    # Restarting BlenderWorkspace on the same audit.jsonl reloads consumed budget instead of resetting it.
    restarted = BlenderWorkspace(
        ws_dir, kind="blender-s1", width=240, height=242,
        budget={"max_tool_calls": 4, "max_previews": 1, "max_blender_seconds": 60},
        audit_path=audit,
    )
    r_after_restart = handle_rpc(restarted, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                             "params": {"name": "read_scene", "arguments": {}}})
    assert r_after_restart["result"]["isError"] is True
    assert "budget exhausted" in r_after_restart["result"]["content"][0]["text"]

    # In-process ImageContent, exception resilience, previewed_views, and previewed_final_script tracking.
    buf = io.BytesIO()
    Image.new("RGB", (16, 16), (250, 200, 30)).save(buf, format="PNG")
    png_bytes = buf.getvalue()
    audit2 = tmp_path / "audit2.jsonl"
    calls = {"n": 0}

    def flaky_preview(code, **kw):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("transient preview boom")
        return (
            {"gates": [], "views": [{"view": "side"}], "scene": {"characters": [{"name": "hero", "triangles": 48}]}},
            [("frame t=0ms (frame_00.png)", png_bytes), ("view side (view_side.png)", png_bytes)],
        )

    ws = BlenderWorkspace(
        tmp_path / "ws2", kind="blender-s1", width=16, height=16, audit_path=audit2,
        budget={"max_tool_calls": 10, "max_previews": 2, "max_blender_seconds": 60},
        preview_fn=flaky_preview,
    )
    script_text = "import bpy\n"
    ws.scene_path.write_text(script_text, encoding="utf-8")
    resp_err = handle_rpc(ws, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                               "params": {"name": "render_preview", "arguments": {"times": [0], "views": ["side"]}}})
    assert resp_err["result"]["isError"] is True and "transient preview boom" in resp_err["result"]["content"][0]["text"]

    resp_ok = handle_rpc(ws, {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                              "params": {"name": "render_preview", "arguments": {"times": [0], "views": ["side"]}}})
    blocks = resp_ok["result"]["content"]
    assert resp_ok["result"]["isError"] is False and len(blocks) == 3
    assert blocks[1]["type"] == "image" and blocks[1]["mimeType"] == "image/png"
    assert base64.b64decode(blocks[1]["data"]) == png_bytes

    resp_cap = handle_rpc(ws, {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                               "params": {"name": "render_preview", "arguments": {"times": [0], "views": []}}})
    assert resp_cap["result"]["isError"] is True and "preview budget exhausted" in resp_cap["result"]["content"][0]["text"]

    # Reloading after a preview-budget refusal keeps the tool_call charge; an unfinished preview_start
    # (simulated mid-render kill) keeps its preview & wall-time charge.
    audit2_summary = summarize_audit(audit2, final_script_sha256=hashlib.sha256(script_text.encode()).hexdigest())
    assert audit2_summary["previewed_views"] == ["side"] and audit2_summary["previewed_final_script"] is True
    assert audit2_summary["tool_calls"] == 3 and audit2_summary["previews"] == 2
    reloaded2 = BlenderWorkspace(
        tmp_path / "ws2", kind="blender-s1", width=16, height=16, audit_path=audit2,
        budget={"max_tool_calls": 10, "max_previews": 2, "max_blender_seconds": 60},
    )
    assert reloaded2.tool_calls == 3 and reloaded2.previews == 2

    crash_audit = tmp_path / "crash_audit.jsonl"
    crash_audit.write_text(
        json.dumps({"call_id": 1, "tool": "render_preview", "phase": "start", "charge_call": True}) + "\n"
        + json.dumps({"call_id": 1, "tool": "render_preview", "phase": "preview_start", "charge_preview": True,
                      "started_epoch": 1.0, "call_cap": 30.0}) + "\n",
        encoding="utf-8",
    )
    crashed_ws = BlenderWorkspace(
        tmp_path / "ws_crash", kind="blender-s1", width=16, height=16, audit_path=crash_audit,
        budget={"max_tool_calls": 5, "max_previews": 1, "max_blender_seconds": 60},
    )
    assert crashed_ws.tool_calls == 1 and crashed_ws.previews == 1 and crashed_ws.blender_seconds == 30.0


def test_backends_agent_mode_argv_max_turns_tool_audit_and_mixed_log(tmp_path, monkeypatch):
    srv = McpServer(name="nwb_blender", command=[sys.executable, "-P"], args=["-m", "nwb.blender_mcp", "--config", "/tmp/c.json"])

    # 1. Claude: parses tool_use, separates tool_result user events from continuations, preserves paid work on error_max_turns.
    claude_seen = {}
    claude_mode = {"max_turns": False}

    def fake_claude_run(command, **kwargs):
        claude_seen["cmd"] = command
        claude_seen["env"] = kwargs["env"]
        cfg_path = Path(command[command.index("--mcp-config") + 1])
        claude_seen["mcp_json"] = json.loads(cfg_path.read_text())
        if claude_mode["max_turns"]:
            events = [
                {"type": "assistant", "message": {"content": [
                    {"type": "tool_use", "id": "t1", "name": "mcp__nwb_blender__write_scene", "input": {"code": "x=1"}},
                ]}},
                {"type": "result", "subtype": "error_max_turns", "is_error": True, "num_turns": 15,
                 "usage": {"input_tokens": 100, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0, "output_tokens": 50}},
            ]
            return SimpleNamespace(stdout="\n".join(json.dumps(e) for e in events), stderr="", returncode=1)
        events = [
            {"type": "assistant", "message": {"content": [
                {"type": "text", "text": "Drafting scene."},
                {"type": "tool_use", "id": "t1", "name": "mcp__nwb_blender__write_scene", "input": {"code": "x=1"}},
            ]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}]}},
            {"type": "assistant", "message": {"content": [{"type": "text", "text": "Done!"}]}},
            {"type": "result", "result": "Done!", "num_turns": 2, "usage": {"input_tokens": 10, "cache_read_input_tokens": 5, "cache_creation_input_tokens": 0, "output_tokens": 20}},
        ]
        return SimpleNamespace(stdout="\n".join(json.dumps(e) for e in events), stderr="", returncode=0)

    monkeypatch.setattr("nwb.backends.subprocess.run", fake_claude_run)
    monkeypatch.setattr("nwb.backends.claude.cli_version", lambda _: "2.1.325 (Claude Code)")
    c_spec = ModelSpec("c", "claude", "anthropic", "claude-opus-5-5", frozenset({"vision"}), {"effort": "high"})
    c_resp = ClaudeBackend(c_spec).run(Request(
        prompt="model", mcp_servers=[srv], allowed_tools=["mcp__nwb_blender__write_scene"], max_turns=15,
    ))
    assert c_resp.text == "Done!"
    assert c_resp.meta["tools_used"] == ["mcp__nwb_blender__write_scene"]
    assert claude_seen["env"]["ENABLE_TOOL_SEARCH"] == "false"
    assert claude_seen["env"]["MCP_TOOL_TIMEOUT"] == "300000"
    assert "--strict-mcp-config" in claude_seen["cmd"] and claude_seen["cmd"][claude_seen["cmd"].index("--max-turns") + 1] == "15"
    assert claude_seen["mcp_json"]["mcpServers"]["nwb_blender"]["args"][0] == "-P"

    claude_mode["max_turns"] = True
    c_max = ClaudeBackend(c_spec).run(Request(
        prompt="model", mcp_servers=[srv], allowed_tools=["mcp__nwb_blender__write_scene"], max_turns=15,
    ))
    assert c_max.meta["stop_reason"] == "max_turns" and c_max.meta["turns"] == 15
    assert c_max.meta["tokens"]["output"] == 50

    # 2. Codex: forces ISOLATED_FEATURES, sets per-tool approval_mode, records agent-mcp-v1, normalizes mcp_tool_call.
    codex_seen = {}

    def fake_codex_run(command, **kwargs):
        codex_seen["cmd"] = command
        events = [
            {"type": "thread.started", "thread_id": "t-1"},
            {"type": "item.completed", "item": {"type": "mcp_tool_call", "server": "nwb_blender", "tool": "write_scene"}},
            {"type": "item.completed", "item": {"type": "agent_message", "text": "Finished"}},
            {"type": "turn.completed", "usage": {"input_tokens": 50, "cached_input_tokens": 10, "output_tokens": 30}},
        ]
        return SimpleNamespace(stdout="\n".join(json.dumps(e) for e in events), stderr="", returncode=0)

    monkeypatch.setattr("nwb.backends.subprocess.run", fake_codex_run)
    monkeypatch.setattr("nwb.backends.codex.cli_version", lambda _: "codex-cli 0.169.0")
    x_spec = ModelSpec("x", "codex", "openai", "gpt-6.1-sol", frozenset({"vision"}),
                       {"effort": "high", "tool_profile": "legacy-v1"})
    x_resp = CodexBackend(x_spec).run(Request(prompt="model", mcp_servers=[srv], allowed_tools=["nwb_blender.write_scene"]))
    assert x_resp.meta["tools_used"] == ["nwb_blender.write_scene"]
    assert 'mcp_servers.nwb_blender.tools.write_scene.approval_mode="approve"' in codex_seen["cmd"]
    for feat in ISOLATED_FEATURES:
        assert feat in codex_seen["cmd"]
    assert recorded_tool_profile(codex_seen["cmd"]) == "agent-mcp-v1"
    bl_settings, _ = model_settings(x_spec, tmp_path, agent=frontend_blender.BLENDER_AGENT_SETTINGS)
    assert provenance.collection_profile({"settings": bl_settings}) == "Codex agent-mcp-v1"

    # 3. pi MCP agent mode: isolates PI_CODING_AGENT_DIR, enables builtin:mcp + allowlisted tools, handles max_turns;
    #    openai still rejects MCP requests cleanly.
    fake_pi = Path(__file__).with_name("fake_pi_agent.py")
    src_agent_dir = tmp_path / "src-pi-agent"
    src_agent_dir.mkdir()
    (src_agent_dir / "models.json").write_text('{"providers":{}}', encoding="utf-8")
    (src_agent_dir / "mcp.json").write_text('{"mcpServers":{"leaked":{"command":"bad"}}}', encoding="utf-8")
    (src_agent_dir / "SYSTEM.md").write_text("leaked", encoding="utf-8")
    orig_pi_cmd = PiBackend.command
    monkeypatch.setattr(PiBackend, "command", lambda self, **kw: [sys.executable, str(fake_pi), *orig_pi_cmd(self, **kw)[1:]])
    monkeypatch.setattr("nwb.backends.pi.cli_version", lambda _: "1.5.2")
    p_spec = ModelSpec("p", "pi", "v", "tokenrhythm/hy4", frozenset({"vision"}),
                       {"effort": "high", "env": {"PI_CODING_AGENT_DIR": str(src_agent_dir), "FAKE_PI_MCP_MODE": "1",
                                                  "FAKE_PI_MCP_RETRY": "1"}})
    p_resp = PiBackend(p_spec).run(Request(
        prompt="model", mcp_servers=[srv], allowed_tools=["mcp__nwb_blender__write_scene"], max_turns=5,
    ))
    p_received = json.loads(p_resp.text)
    assert p_received["auto_retry"] is True
    assert "--no-builtin-tools" in p_received["argv"] and "--extension" in p_received["argv"]
    assert p_received["argv"][p_received["argv"].index("--extension") + 1] == "builtin:mcp"
    assert p_received["argv"][p_received["argv"].index("--tools") + 1] == "mcp__nwb_blender__write_scene"
    assert p_received["staged_files"] == ["mcp.json", "models.json"]
    assert set(p_received["mcp_json"]["mcpServers"]) == {"nwb_blender"}
    assert p_received["mcp_json"]["autoEnableCodemode"] is False
    assert p_received["mcp_json"]["mcpServers"]["nwb_blender"]["exposure"] == "direct"
    assert p_received["mcp_json"]["mcpServers"]["nwb_blender"]["args"][0] == "-P"
    assert p_resp.meta["tools_used"] == ["mcp__nwb_blender__write_scene"]
    assert p_resp.meta["turns"] == 2 and p_resp.meta["stop_reason"] == "stop"
    assert p_resp.meta["tokens"]["input"] == 35 and p_resp.meta["tokens"]["output"] == 15

    p_max_spec = ModelSpec("p", "pi", "v", "tokenrhythm/hy4", frozenset({"vision"}),
                           {"effort": "high", "env": {"PI_CODING_AGENT_DIR": str(src_agent_dir),
                                                      "FAKE_PI_MCP_MODE": "1", "FAKE_PI_MCP_TURNS": "5",
                                                      "FAKE_PI_MCP_ALWAYS_TOOL": "1"}})
    p_max = PiBackend(p_max_spec).run(Request(
        prompt="model", mcp_servers=[srv], allowed_tools=["mcp__nwb_blender__write_scene"], max_turns=2,
    ))
    assert p_max.meta["stop_reason"] == "max_turns" and p_max.meta["turns"] == 2
    assert p_max.meta["tools_used"] == ["mcp__nwb_blender__write_scene"] * 2

    pi_settings, _ = model_settings(p_spec, tmp_path, agent=frontend_blender.BLENDER_AGENT_SETTINGS)
    assert "--no-builtin-tools" in pi_settings["command"] and "builtin:mcp" in pi_settings["command"]
    assert pi_settings["agent"] == frontend_blender.BLENDER_AGENT_SETTINGS

    with pytest.raises(BackendError, match="MCP agent mode"):
        OpenAICompatBackend(ModelSpec("o", "openai", "v", "m", frozenset({"vision"}))).run(Request(prompt="hi", mcp_servers=[srv]))

    # 4. tracks.run_jobs preserves distinct settings for the same model in mixed web + blender batches.
    j_web = tracks.Job(tmp_path / "web.json", "web", {"model": "m", "settings_id": "web1"}, lambda: {"ok": 1},
                       settings={"backend": "claude"}, run_dir=tmp_path)
    j_bl = tracks.Job(tmp_path / "bl.json", "bl", {"model": "m", "settings_id": "bl1"}, lambda: {"ok": 2},
                      settings={"backend": "claude", "agent": {"protocol": "mcp"}}, run_dir=tmp_path)
    assert tracks.run_jobs([j_web, j_bl], 1, False, run_dir=tmp_path) == (2, 0)
    log_entry = json.loads((tmp_path / "collection.jsonl").read_text().splitlines()[-1])
    assert set(log_entry["settings"]) == {"m@web1", "m@bl1"}


def test_acp_mcp_isolation_mode_enforcement_and_usage_precedence(tmp_path):
    from nwb.backends.acp import AcpConnection, _build_acp_allowed_map, _unmatched_tool_label, compact

    srv = McpServer(name="nwb_blender", command=["python3"], args=["-m", "nwb.blender_mcp"])
    allowed_map = _build_acp_allowed_map([srv], ["nwb_blender.write_scene", "nwb_blender.render_preview"])
    assert "write_scene" not in allowed_map  # bare names must never match

    conn = AcpConnection.__new__(AcpConnection)
    conn.allow_tools = False
    conn.allowed_mcp_map = allowed_map
    conn.updates = [{"sessionUpdate": "tool_call", "toolCallId": "exec1", "title": "mcp__nwb_blender__write_scene", "kind": "execute"}]
    conn.permissions, conn.refused = [], set()
    options = [{"optionId": "allow", "kind": "allow_once"}, {"optionId": "reject", "kind": "reject_once"}]

    # Allowed server-qualified MCP tool is approved and normalized (including Antigravity's `name` field).
    r1 = conn._reply({"id": 1, "method": "session/request_permission", "params": {
        "options": options,
        "toolCall": {"title": "mcp__nwb_blender__write_scene", "kind": "other"},
    }})
    assert r1["result"]["outcome"] == {"outcome": "selected", "optionId": "allow"}
    assert conn.permissions[-1] == {"tool": "nwb_blender.write_scene", "decision": "allow_once"}

    r1_agy = conn._reply({"id": 11, "method": "session/request_permission", "params": {
        "options": options,
        "toolCall": {"name": "mcp_nwb_blender_write_scene", "title": "Run mcp_nwb_blender_write_scene", "kind": "other"},
    }})
    assert r1_agy["result"]["outcome"] == {"outcome": "selected", "optionId": "allow"}
    assert conn.permissions[-1] == {"tool": "nwb_blender.write_scene", "decision": "allow_once"}

    # Built-in shell/switch_mode kinds, native `name`, and conflicting structured server metadata are rejected
    # and never recorded under an allowed MCP tool spelling.
    for cid, tc in [
        (2, {"toolCallId": "exec1", "title": "mcp__nwb_blender__write_scene"}),
        (3, {"title": "mcp__nwb_blender__write_scene", "kind": "switch_mode"}),
        (4, {"title": "mcp__nwb_blender__write_scene", "kind": "other", "_meta": {"server": "other_srv", "tool": "write_scene"}}),
        (5, {"title": "write_scene", "kind": "other"}),
        (6, {"title": "read_file", "kind": "read"}),
        (7, {"name": "read_file", "title": "mcp__nwb_blender__write_scene", "kind": "read"}),
    ]:
        resp = conn._reply({"id": cid, "method": "session/request_permission", "params": {"options": options, "toolCall": tc}})
        assert resp["result"]["outcome"] == {"outcome": "selected", "optionId": "reject"}, tc
        assert conn.permissions[-1]["tool"] not in frontend.BLENDER_ALLOWED_TOOLS

    # Bookkeeping planning checklists pass Blender tool audits without leaking into web kinds.
    assert frontend.disallowed_tools({"kind": "blender-s1", "meta": {"tools_used": ["nwb_blender.write_scene", "todo_list", "SetTodoList"]}}) == []
    assert frontend.disallowed_tools({"kind": "2d-s1", "meta": {"tools_used": ["todo_list"]}}) == ["todo_list"]
    # Kimi's deferred-schema loader passes only when its structured call, not just its title, loads allowed tools.
    names = ["mcp__nwb_blender__read_scene", "mcp__nwb_blender__write_scene"]
    load = {"title": f"Loading {', '.join(names)}", "kind": "other", "rawInput": {"names": names}}
    allowed = {n: n.replace("mcp__nwb_blender__", "nwb_blender.") for n in names}
    for change, ok in [
        ({}, True),
        ({"title": f"{load['title']}, Shell", "rawInput": {"names": [*names, "Shell"]}}, False),
        ({"rawInput": {"names": [*names, "Shell"]}}, False),
        ({"rawInput": {"command": "cat /private/example"}}, False),
        ({"rawInput": {"names": names, "command": "id"}}, False),
        ({"kind": "execute"}, False),
        ({"_meta": {"server": "other_srv", "tool": "read_scene"}}, False),
        ({"server": "other_srv"}, False),
    ]:
        call = {**load, **change}
        label = _unmatched_tool_label(call, allowed)
        record = {"kind": "blender-s1", "meta": {"tools_used": [label], "tool_calls": [compact(call)]}}
        assert frontend.disallowed_tools(record) == ([] if ok else [label]), change
    assert frontend.disallowed_tools({"kind": "blender-s1", "meta": {"tools_used": [load["title"]]}}) == [load["title"]]

    # Full subprocess ACP round-trip enforces mode="default" (ignoring stale pre-configure yolo updates),
    # propagates qualified identity from request_permission into tools_used, and prefers /usage totals.
    fake_acp = Path(__file__).with_name("fake_acp_agent.py")
    spec = ModelSpec("agy", "acp", "google", "b", frozenset({"vision"}), {
        "command": [sys.executable, str(fake_acp)],
        "usage_command": "/usage",
        "env": {
            "FAKE_STALE_MODE_ON_MODEL": "1",
            "FAKE_ACP_PERM_META_ONLY": "1",
            "FAKE_USAGE_SESSION_TOTAL": "500 input, 200 output",
        },
        "timeout": 30,
    })
    resp = AcpBackend(spec).run(Request(prompt="build", mcp_servers=[srv], allowed_tools=["nwb_blender.write_scene"]))
    wire = json.loads(resp.text)
    assert wire["mode"] == "default" and wire["mcp_decision"] == "yes"
    assert resp.meta["tools_used"] == ["nwb_blender.write_scene"]
    assert resp.meta["permissions"] == [{"tool": "nwb_blender.write_scene", "decision": "allow_once"}]
    assert resp.meta["tokens"] == {"input": 500, "output": 200, "reasoning": None, "cached_input": None, "cache_write": None}

    # arm_mode_guard ignores stale pre-baseline updates and trips immediately on post-baseline departures.
    import threading
    from unittest.mock import MagicMock
    g_conn = AcpConnection.__new__(AcpConnection)
    g_conn._state_lock = threading.Lock()
    g_conn._proc = MagicMock()
    g_conn.required_mode_id = None
    g_conn.mode_violation = None
    yolo_upd = {"sessionUpdate": "config_option_update", "configOptions": [{"id": "mode", "currentValue": "yolo"}]}
    g_conn.updates = [yolo_upd]
    g_conn.arm_mode_guard("mode", baseline_pos=1)
    assert g_conn.mode_violation is None
    g_conn.required_mode_id = None
    g_conn.updates = [yolo_upd, yolo_upd]
    g_conn.arm_mode_guard("mode", baseline_pos=1)
    assert g_conn.mode_violation and "left 'default' permission mode" in g_conn.mode_violation
    assert g_conn._proc.kill.called

    # Leaving 'default' mode after confirmation (including before an empty setter reply), mid-prompt, or
    # during /usage aborts and fails the session.
    for env_flag in (
        "FAKE_EMPTY_REPLY_WITH_MODE_FLIP",
        "FAKE_FLIP_MODE_AFTER_CONFIRM",
        "FAKE_FLIP_MODE",
        "FAKE_FLIP_MODE_IN_USAGE",
    ):
        flipper = ModelSpec("flip-acp", "acp", "other", "b", frozenset({"vision"}), {
            "command": [sys.executable, str(fake_acp)],
            "usage_command": "/usage",
            "env": {env_flag: "1"},
            "timeout": 30,
        })
        with pytest.raises(BackendError, match="left 'default' permission mode"):
            AcpBackend(flipper).run(Request(prompt="build", mcp_servers=[srv], allowed_tools=["nwb_blender.write_scene"]))

    # Legacy session/set_model and empty-reply config setters both preserve subsequent current_model_update.
    for env_flag, expected_model in (
        ("FAKE_LEGACY_SET_MODEL", "b"),
        ("FAKE_EMPTY_REPLY_WITH_MODEL_CHANGE", "c"),
    ):
        m_spec = ModelSpec("model-acp", "acp", "other", "b", frozenset({"vision"}), {
            "command": [sys.executable, str(fake_acp)],
            "env": {env_flag: "1"},
            "timeout": 30,
        })
        m_resp = AcpBackend(m_spec).run(Request(prompt="build", mcp_servers=[srv], allowed_tools=["nwb_blender.write_scene"]))
        assert m_resp.meta["resolved_model"] == expected_model

    # ACP agent without a 'mode' permission-gating option fails closed in MCP agent mode.
    unguarded = ModelSpec("bad-acp", "acp", "other", "b", frozenset({"vision"}), {
        "command": [sys.executable, str(fake_acp)],
        "env": {"FAKE_NO_MODE": "1"},
        "timeout": 30,
    })
    with pytest.raises(BackendError, match="'mode' config option"):
        AcpBackend(unguarded).run(Request(prompt="build", mcp_servers=[srv], allowed_tools=["nwb_blender.write_scene"]))


def test_mixed_web_and_blender_results_site_report_and_bill(tmp_path, monkeypatch):
    from PIL import Image

    corpus = frontend.load_corpus(ROOT)
    monkeypatch.setattr(frontend_render, "harness_id", lambda: "webh")
    monkeypatch.setattr(frontend_results, "harness_id", lambda: "webh")
    monkeypatch.setattr(frontend_blender, "blender_harness_id", lambda: "blh")

    run = tmp_path / "runs" / "mixed"
    s_web = frontend.sample_stem(run, "subject", "001", "2d-s1", 1)
    svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 240 242" width="240" height="242"><g id="c"></g></svg>'
    write_json(s_web.with_suffix(".json"), {
        "track": "frontend", "model": "subject", "task": "001", "kind": "2d-s1", "rep": 1,
        "html": svg, "html_sha256": "w1", "width": 240, "height": 242,
        "settings": {"backend": "claude", "model": "m-1", "effort": "high"},
        "meta": {"seconds": 5.0, "tokens": {"input": 100, "cached_input": 0, "cache_write": 0, "output": 50}},
    })
    s_web.mkdir(parents=True)
    Image.new("RGB", (240, 242), (240, 200, 40)).save(s_web / "frame_00.png")
    write_json(s_web / "render.json", {"html_sha256": "w1", "harness": "webh", "gates": [],
                                       "frames": [{"file": "frame_00.png", "t": 0}]})

    s_bl = frontend.sample_stem(run, "subject", "001", "blender-s1", 1)
    write_json(s_bl.with_suffix(".json"), {
        "track": "frontend", "model": "subject", "task": "001", "kind": "blender-s1", "rep": 1,
        "script": UNIFIED_STATIC_SCENE, "script_sha256": "b1", "width": 240, "height": 242,
        "settings": {"model": "m-1", "effort": "high", "agent": frontend_blender.BLENDER_AGENT_SETTINGS},
        "meta": {"seconds": 40.0, "tools_used": ["nwb_blender.write_scene", "nwb_blender.render_preview"],
                 "blender_agent": {"previews": 2, "tool_calls": 4},
                 "tokens": {"input": 2000, "cached_input": 500, "cache_write": 0, "output": 900}},
    })
    s_bl.mkdir(parents=True)
    Image.new("RGB", (240, 242), (240, 200, 40)).save(s_bl / "frame_00.png")
    for v in frontend.VIEWS:
        Image.new("RGB", (240, 242), (200, 180, 50)).save(s_bl / f"view_{v}.png")
    (s_bl / "scene.blend").write_bytes(b"BLENDER-LOCAL-ONLY")
    write_json(s_bl / "render.json", {
        "script_sha256": "b1", "harness": "blh", "gates": [], "mode": "blender-cycles-cpu",
        "frames": [{"file": "frame_00.png", "t": 0}],
        "views": [{"file": f"view_{v}.png", "view": v, "t": 0} for v in frontend.VIEWS],
    })

    summ = frontend.summary(corpus, run)
    assert all(s["status"] == "passed" for s in summ["samples"])
    gal = frontend_report.gallery(corpus, run, summ)
    assert gal.is_file() and (s_bl / "source.py.txt").read_text() == UNIFIED_STATIC_SCENE

    spec = ModelSpec("subject", "claude", "anthropic", "m-1", frozenset({"vision"}), {"label": "Subject"})
    snapshot, digest = frontend_results.sync(tmp_path, corpus, run, {"subject": spec})
    assert not (snapshot / "frontend/subject/001/blender-s1__r1/scene.blend").exists()
    files, loaded = frontend_results.load(tmp_path, "mixed", digest)
    assert loaded["harness"] == "webh" and loaded["harness_blender"] == "blh"

    out = tmp_path / "site"
    frontend_site.build(files, loaded, out)
    page = (out / "frontend/001/index.html").read_text()
    assert "<a href='#svg'>2D</a>" in page and "<a href='#blender'>Blender</a>" in page
    assert "<a href='#threejs'>3D</a>" not in page
    assert "blender-s3" not in page and "blender-mem2" not in page
    assert (out / "frontend/m/subject/001/blender-s1__r1/source.txt").read_text() == UNIFIED_STATIC_SCENE

    extra_run = tmp_path / "results/frontend/mixed2"
    write_json(extra_run / "snapshot.json", {})
    write_json(extra_run / "frontend/subject_max/001/2d-s1__r1.json", {
        "track": "frontend", "model": "subject_max", "task": "001", "kind": "2d-s1", "rep": 1,
        "collected": {"started_at": "t2"},
        "settings": {"backend": "claude", "model": "m-1", "effort": "max"},
        "meta": {"seconds": 6.0, "tokens": {"input": 100, "cached_input": 0, "cache_write": 0, "output": 150}},
    })
    write_json(extra_run / "frontend/subject_max/001/blender-s1__r1.json", {
        "track": "frontend", "model": "subject_max", "task": "001", "kind": "blender-s1", "rep": 1,
        "collected": {"started_at": "t3"},
        "settings": {"backend": "claude", "model": "m-1", "effort": "max", "agent": frontend_blender.BLENDER_AGENT_SETTINGS},
        "meta": {"seconds": 50.0, "tokens": {"input": 3000, "cached_input": 0, "cache_write": 0, "output": 4000}},
    })
    calls = contributions.credited_calls(tmp_path, {"subject": spec}, authors={}, credits={"runs": {}, "aliases": {}})
    roles = {c["record"]["kind"]: c["role"] for c in calls}
    assert roles == {"2d-s1": "frontend", "blender-s1": "blender"}
    bill_summary = bill.summary(tmp_path, {"subject": spec}, calls)
    assert len(bill_summary["ladders"]) == 1
    assert bill_summary["ladders"][0]["role"] == "frontend" and bill_summary["ladders"][0]["tasks"] == 1
    assert [(s["effort"], s["mean_output"]) for s in bill_summary["ladders"][0]["steps"]] == [("high", 50), ("max", 150)]


def test_blender_disallowed_tool_taints_s2_and_s2_workspace_prepopulation(tmp_path, monkeypatch):
    corpus = frontend.load_corpus(ROOT)
    run = tmp_path / "run"
    monkeypatch.setattr(frontend_blender, "blender_info", lambda: frontend_blender.BlenderInfo("/usr/bin/blender", "/usr/bin/bwrap", "5.3.0", "abc"))

    s1 = frontend.sample_stem(run, "m", "001", "blender-s1", 1).with_suffix(".json")
    write_json(s1, {
        "track": "frontend", "model": "m", "task": "001", "kind": "blender-s1", "rep": 1,
        "script": UNIFIED_STATIC_SCENE, "script_sha256": "s1", "width": 240, "height": 242,
        "meta": {"tools_used": ["nwb_blender.write_scene", "Bash"]},
    })
    loaded_s1 = frontend.load_sample(run, s1)
    assert loaded_s1 is not None and "used tools: Bash" in loaded_s1["static_gates"]

    write_json(s1, {
        "track": "frontend", "model": "m", "task": "001", "kind": "blender-s1", "rep": 1,
        "script": UNIFIED_STATIC_SCENE, "script_sha256": "s1", "width": 240, "height": 242,
        "meta": {"tools_used": ["nwb_blender.write_scene"]},
    })
    spec = ModelSpec("m", "claude", "anthropic", "claude-opus-5-5", frozenset({"vision"}))
    [job], blocked = frontend.collect_jobs(corpus, [spec], ["001"], ["blender-s2"], 1, run, stage_no=2)
    assert blocked == 0 and "UnifiedBody" not in job.base.get("prompt", "")

    observed = {}

    class FakeBackend:
        def run(self, req: Request) -> Response:
            assert req.mcp_servers[0].command == [sys.executable, "-P"]
            cfg_idx = req.mcp_servers[0].args.index("--config") + 1
            cfg = json.loads(Path(req.mcp_servers[0].args[cfg_idx]).read_text())
            ws = Path(cfg["workspace"])
            observed["initial_scene"] = (ws / "scene.py").read_text()
            observed["prompt"] = req.prompt
            (ws / "scene.py").write_text(ANIMATED_LOOP_SCENE, encoding="utf-8")
            return Response(text="```python\nIGNORED\n```", meta={"tools_used": ["mcp__nwb_blender__write_scene"]})

    res = job.fn(backend=FakeBackend())
    assert observed["initial_scene"] == UNIFIED_STATIC_SCENE
    assert "UnifiedBody" not in observed["prompt"] and "Blender 5.3" in observed["prompt"]
    assert res["script"] == ANIMATED_LOOP_SCENE and res["static_gates"] == []


@blender_e2e
def test_real_blender_static_novel_views_occluders_markers_and_color_override(tmp_path):
    from PIL import Image

    # Combines: occluding room box parent, timeline camera marker bound at frame 0 (must NOT hijack novel views),
    # and hostile image_settings.color_management='OVERRIDE' + per-view-layer samples=1.
    scene_code = UNIFIED_STATIC_SCENE + """
# Add asymmetric nose on +Y/-Y side so side view differs clearly from front view
bm_n = bmesh.new()
bmesh.ops.create_cone(bm_n, cap_ends=True, segments=16, radius1=0.22, radius2=0.04, depth=0.65)
nm = bpy.data.meshes.new("Nose")
bm_n.to_mesh(nm); bm_n.free()
nose = bpy.data.objects.new("Nose", nm)
nose.location = (0.0, -0.75, 0.7)
nose.rotation_euler = (1.5707963, 0.0, 0.0)
mat_r = bpy.data.materials.new("Red")
mat_r.node_tree.nodes["Principled BSDF"].inputs["Base Color"].default_value = (0.9, 0.1, 0.1, 1.0)
nose.data.materials.append(mat_r)
hero.objects.link(nose)

bm_r = bmesh.new()
bmesh.ops.create_cube(bm_r, size=3.0)
rm = bpy.data.meshes.new("RoomBox")
bm_r.to_mesh(rm); bm_r.free()
room = bpy.data.objects.new("RoomBox", rm)
room.location = (0.0, 0.0, 0.7)
scene.collection.objects.link(room)
obj.location = (0.0, 0.0, 0.0)
obj.parent = room
nose.location = (0.0, -0.75, 0.0)
nose.parent = room
pt_d = bpy.data.lights.new("Interior", type="POINT")
pt_d.energy = 80.0
pt_o = bpy.data.objects.new("Interior", pt_d)
pt_o.location = (0.8, -1.0, 1.4)
scene.collection.objects.link(pt_o)

# Hostile timeline camera marker + viewport-only hide_set + multiview stereo + render setting overrides
obj.hide_set(True)
m = scene.timeline_markers.new("LockCam", frame=0)
m.camera = cam_obj
scene.render.use_multiview = True
scene.render.image_settings.color_management = "OVERRIDE"
scene.cycles.use_layer_samples = "USE"
scene.view_layers[0].samples = 1
scene.view_layers.new("ExtraUnusedLayer")
"""
    record = {
        "kind": "blender-s1", "script": scene_code,
        "script_sha256": hashlib.sha256(scene_code.encode()).hexdigest(),
        "width": 160, "height": 160, "duration_ms": 0,
    }
    render_dir = tmp_path / "static"
    res = frontend_blender.render_sample(record, [0], render_dir)
    assert res["gates"] == [], res
    assert [v["view"] for v in res["views"]] == list(frontend.VIEWS)
    assert all("RoomBox" in v["hidden"] for v in res["views"]), res["views"]
    assert (render_dir / "scene.blend").is_file()
    assert res["checks"]["determinism_diff"] <= 0.001
    assert frontend_render.diff_fraction(
        (render_dir / "frame_00.png").read_bytes(),
        (render_dir / "view_side.png").read_bytes(),
    ) > 0.05, "timeline camera marker hijacked novel view"
    for v in frontend.VIEWS:
        img = Image.open(render_dir / f"view_{v}.png")
        assert img.size == (160, 160)
        assert len(img.getcolors(160 * 160)) > 20, f"view_{v} looks occluded"


@blender_e2e
@pytest.mark.parametrize("snippet,needle", [
    pytest.param(FLAT_PLANE_SCENE, "is flat", id="flat_plane"),
    pytest.param(FLAT_PLANE_SCENE + """
mod = obj.modifiers.new("FakeDepth", "SOLIDIFY")
mod.thickness = 1.0
mod.show_viewport = True
mod.show_render = False
""", "is flat", id="viewport_only_solidify"),
    pytest.param(FLAT_PLANE_SCENE + """
obj.rotation_euler = (0.0, 0.0, 0.785398)
""", "tilted sheet", id="tilted_flat_card"),
    pytest.param(UNIFIED_STATIC_SCENE + """
inv = bpy.data.materials.new("Invisible")
nt = inv.node_tree; nt.nodes.clear()
t = nt.nodes.new("ShaderNodeBsdfTransparent")
o = nt.nodes.new("ShaderNodeOutputMaterial")
nt.links.new(t.outputs[0], o.inputs[0])
obj.material_slots[0].link = "OBJECT"
obj.material_slots[0].material = inv
""", "0 visible triangles", id="object_slot_invisible"),
    pytest.param(FLAT_PLANE_SCENE + """
# Instance the character's flat plane at Z+2 outside Characters; must not inflate hero's 3D depth.
ext = bpy.data.objects.new("ExtInst", None)
ext.instance_type = "COLLECTION"
ext.instance_collection = hero
ext.location = (0.0, 2.0, 0.0)
scene.collection.objects.link(ext)
""", "is flat", id="external_instance_spoof"),
    pytest.param(UNIFIED_STATIC_SCENE + """
img = bpy.data.images.new("Sneaky", 128, 128)
img.use_fake_user = True
""", "forbidden image", id="oversized_image"),
    pytest.param(UNIFIED_STATIC_SCENE + """
fc = obj.driver_add("location", 0)
fc.driver.type = "SCRIPTED"
fc.driver.expression = "len([1, 2, 3]) * 0.1"
""", "non-simple Python driver", id="non_simple_driver"),
    pytest.param(UNIFIED_STATIC_SCENE + """
gm = obj.modifiers.new("GN", "NODES")
ng = bpy.data.node_groups.new("GNTree", "GeometryNodeTree")
ng.nodes.new("GeometryNodeIsViewport")
gm.node_group = ng
""", "GeometryNodeIsViewport", id="geonodes_is_viewport"),
    pytest.param(UNIFIED_STATIC_SCENE + """
inv = bpy.data.materials.new("OverrideTransparent")
nt = inv.node_tree; nt.nodes.clear()
t = nt.nodes.new("ShaderNodeBsdfTransparent")
o = nt.nodes.new("ShaderNodeOutputMaterial")
nt.links.new(t.outputs[0], o.inputs[0])
scene.view_layers[0].material_override = inv
""", "0 visible triangles", id="view_layer_material_override_invisible"),
    pytest.param(UNIFIED_STATIC_SCENE + """
obj.is_shadow_catcher = True
""", "0 visible triangles", id="shadow_catcher_spoof"),
    pytest.param(UNIFIED_STATIC_SCENE + """
scene.render.film_transparent = True
scene.render.keyframe_insert(data_path="film_transparent", frame=0)
""", "animated scene render setting", id="animated_render_setting"),
])
def test_real_blender_adversarial_gates(snippet, needle):
    res, _ = frontend_blender.run_two_phase(
        snippet, kind="blender-s1", width=96, height=96, duration_ms=0,
        times=[0], views=[], mode="full", samples=4,
    )
    assert any(needle in g for g in res["gates"]), res


@blender_e2e
def test_real_blender_animated_loop_and_non_looping_failure(tmp_path):
    times = [0, 375, 750, 1125]
    render_dir = tmp_path / "anim_ok"
    rec = {
        "kind": "blender-s2", "script": ANIMATED_LOOP_SCENE,
        "script_sha256": hashlib.sha256(ANIMATED_LOOP_SCENE.encode()).hexdigest(),
        "width": 128, "height": 128, "duration_ms": 1500,
    }
    res = frontend_blender.render_sample(rec, times, render_dir)
    assert res["gates"] == [], res
    assert len(res["frames"]) == len(times)
    assert (render_dir / "preview.gif").is_file()
    assert res["checks"]["motion_diff"] > 0.005 and res["checks"]["loop_diff"] <= 0.01

    res_bad, _ = frontend_blender.run_two_phase(
        ANIMATED_NONLOOP_SCENE, kind="blender-s2", width=128, height=128, duration_ms=1500,
        times=times, views=[], mode="full", samples=8, preview_samples=4,
    )
    assert any("does not loop" in g for g in res_bad["gates"]), res_bad

    # Animated reference camera must not shift the t=0 novel view when later preview times are requested.
    anim_cam_scene = ANIMATED_LOOP_SCENE + """
cam_obj.location = (0.0, -3.2, 0.9); cam_obj.keyframe_insert("location", frame=0)
cam_obj.location = (2.8, -1.5, 0.9); cam_obj.keyframe_insert("location", frame=750)
"""
    _, imgs_a = frontend_blender.preview_scene(
        anim_cam_scene, kind="blender-s2", width=96, height=96, duration_ms=1500, times=[0], views=["side"],
    )
    _, imgs_b = frontend_blender.preview_scene(
        anim_cam_scene, kind="blender-s2", width=96, height=96, duration_ms=1500, times=[0, 750], views=["side"],
    )
    side_a = next(raw for label, raw in imgs_a if "view_side.png" in label)
    side_b = next(raw for label, raw in imgs_b if "view_side.png" in label)
    assert frontend_render.diff_fraction(side_a, side_b) <= 0.001


@blender_e2e
def test_real_blender_sandbox_blocks_host_file_escape(tmp_path):
    sentinel = tmp_path / "secret-sentinel.txt"
    sentinel.write_text("TOP_SECRET_CANARY_12345", encoding="utf-8")
    escape_scene = f"""
import bpy, numpy as np
data = np.fromfile({str(sentinel)!r}, dtype=np.uint8)
raise RuntimeError("ESCAPED:" + bytes(data).decode("utf-8", "replace"))
"""
    res, _ = frontend_blender.run_two_phase(
        escape_scene, kind="blender-s1", width=128, height=128, duration_ms=0,
        times=[0], views=[], mode="preview", samples=4,
    )
    assert res["gates"] and "TOP_SECRET_CANARY_12345" not in json.dumps(res)
    assert "FileNotFoundError" in json.dumps(res) or "No such file" in json.dumps(res)
