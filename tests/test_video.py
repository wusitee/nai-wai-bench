"""The clip suite: frame tool, tool policy, exact-match scoring, and the playable page."""

import base64
import json
import shutil
import subprocess
import sys
from collections import Counter

import pytest

from nwb import cli, clip_mcp, scoring, tracks
from nwb.backends import McpServer, Response
from nwb.backends.acp import (_GATE_LOG, _build_acp_allowed_map, _install_antigravity_pretool_hook,
                              _match_allowed_mcp_tool, _unmatched_tool_label, command_template, mark_refused)
from nwb.config import VIDEO_SUITE, find_root, load_bench, load_models, model_settings
from nwb.util import read_json, write_json

ALLOWED = _build_acp_allowed_map([McpServer("clip", ["python3"])], ["clip.view_frames"])


@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="needs FFmpeg")
def test_frame_tool_enforces_one_budget_across_calls_and_restarts(tmp_path, monkeypatch):
    item = load_bench(find_root(), VIDEO_SUITE).items[0]
    audit = tmp_path / "audit.jsonl"

    def ask(*calls):
        lines = [json.dumps({"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {
            "name": "view_frames", "arguments": {"times": call}}}) for i, call in enumerate(calls)]
        proc = subprocess.run([sys.executable, "-P", "-m", "nwb.clip_mcp", "--clip", str(item.media), "--budget", "5",
                               "--audit", str(audit)], input="\n".join(lines), text=True, capture_output=True, check=True)
        return [json.loads(line)["result"] for line in proc.stdout.splitlines()]

    first, again, bad = ask([1, 1.734], [1.01], "x")
    assert [c["text"] for c in first["content"] if c["type"] == "text"] == [
        "Frame at 1.000 s", "Frame at 1.734 s", "3 frames left."]
    pictures = [base64.b64decode(c["data"]) for c in first["content"] if c["type"] == "image"]
    assert all(p.startswith(clip_mcp.PNG) for p in pictures) and pictures[0] != pictures[1]
    assert again["content"][-1]["text"] == "2 frames left." and bad["isError"]
    assert str(item.media) not in json.dumps(bad)
    # Every server reads the count from the audit; the call that runs over returns only what is left.
    clip = clip_mcp.Clip(item.media, 5, audit)
    over, empty = ask([0, 1, 2], [0])
    assert sum(c["type"] == "image" for c in over["content"]) == 2 and "image" not in str(empty)
    assert clip.view([1]) == empty["content"]
    assert [len(v["frames"]) for v in clip_mcp.views(audit)] == [2, 1, 2]
    # Frames that could not be shown are not counted as viewed.
    roomy = clip_mcp.Clip(item.media, 9, audit)
    monkeypatch.setattr(roomy, "_decode", lambda numbers: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        roomy.view([1])
    assert len(clip_mcp.views(audit)) == 3


def test_antigravity_opens_only_files_of_the_allowed_tool(tmp_path):
    session = tmp_path / "antigravity-acp/brain/s1"
    _install_antigravity_pretool_hook(tmp_path, ALLOWED)
    call = {"ServerName": "clip", "ToolName": "view_frames"}
    media = session / ".system_generated/steps/4/media_0.png"
    schema = tmp_path / "antigravity-acp/mcp/clip/view_frames.json"
    for name, args, permitted in [
        ("call_mcp_tool", call, True),
        ("call_mcp_tool", {**call, "ServerName": "other"}, False),
        ("read_file", {"Path": str(media)}, True),
        ("read_file", {"Path": str(schema)}, True),
        ("read_file", {"Path": str(schema.with_name("other.json"))}, False),
        ("read_file", {"Path": f"{media.parent}/../../../../../../secret.png"}, False),
        ("read_file", {"Path": str(media.with_name("notes.txt"))}, False),
        ("run_command", {"CommandLine": str(media)}, False),
    ]:
        hook = subprocess.run([sys.executable, "-P", str(tmp_path / ".agents/nwb_mcp_gate.py")], capture_output=True, text=True,
                              input=json.dumps({"artifactDirectoryPath": str(session), "toolCall": {"name": name, "args": args}}))
        assert json.loads(hook.stdout)["decision"] == ("allow" if permitted else "deny"), args
        # Only a call that the gate turned down is marked; one that failed while running may have returned something.
        failed = [{"name": name, "status": "failed", "rawInput": a} for a in (args, {**args, "Path": "/x", "CommandLine": "/x"})]
        mark_refused(failed, set(), tmp_path / _GATE_LOG)
        assert [c.get("refused", False) for c in failed] == [not permitted, False]
        (tmp_path / _GATE_LOG).unlink(missing_ok=True)
        # The recorded label must agree with the gate, and only the MCP call itself may be approved on request.
        event = {"name": name, "args": args, "kind": "execute" if name != "read_file" else "read", "title": "clip.view_frames"}
        label = _match_allowed_mcp_tool(event, ALLOWED) or _unmatched_tool_label(event, ALLOWED)
        others = tracks.other_tools({"tools_used": [label]}, tracks.allowed_names("clip", ["view_frames"]))
        assert (not others) == permitted, args
        assert (_match_allowed_mcp_tool(event, ALLOWED) is not None) == (permitted and name == "call_mcp_tool")


def test_clips_are_collected_scored_and_published(tmp_path, monkeypatch):
    root = find_root()
    bench = load_bench(root, VIDEO_SUITE)
    assert Counter(i.category for i in bench.items) == {"recut": 8, "fried": 8, "offbeat": 8}
    models = load_models(root)[0]
    model, gemini = models["gpt-6.3-astra"], models["gemini-4-neon"]
    # Antigravity's text entries switch MCP tools off, so clips use another command under other settings.
    settings, settings_id = model_settings(gemini, root, agent={"server": "clip", "tools": ["view_frames"]})
    assert not any("no-tools" in arg for arg in settings["command"]) and settings_id != model_settings(gemini, root)[1]
    assert "--agent" in command_template(gemini) and "--agent" not in command_template(gemini, agent_mode=True)

    requests, meta = [], {}

    class Backend:
        def run(self, request):
            requests.append(request)
            args = request.mcp_servers[0].args
            if meta["view"]:
                with open(args[args.index("--audit") + 1], "w") as f:
                    f.write(json.dumps({"times": [1], "frames": [1.0]}) + "\n")
            return Response(text="{}", meta=dict(meta))

    monkeypatch.setattr(tracks, "get_backend", lambda m: Backend())
    monkeypatch.setattr(tracks.shutil, "which", lambda tool: tool)
    with pytest.raises(ValueError, match="frame tool"):
        tracks.understanding_jobs(bench, [models["mimo-v2.6-pro"]], bench.items, 1, tmp_path)
    # Every job keeps its own model's spelling of the tool.
    mixed = tracks.understanding_jobs(bench, [models["opus-5.6"], model], bench.items[:1], 1, tmp_path)
    meta["view"] = True
    for job in mixed:
        job.fn()
    assert [r.allowed_tools for r in requests] == [["mcp__clip__view_frames"], ["clip.view_frames"]]
    requests.clear()
    jobs = tracks.understanding_jobs(bench, [model], bench.items, 1, tmp_path)
    # A refused tool gave the model nothing. Kimi may reopen a frame returned in this session, but no other file.
    kimi = "/home/u/.kimi-code/sessions/wd_a/session_b/media/"
    read = lambda path: {"title": f"Reading media: {path}", "kind": "other", "status": "completed",
                         "rawInput": json.dumps({"path": path, "full_resolution": True})}
    for call, spoiled in [({"title": "Bash", "status": "failed", "refused": True}, False),
                          ({"title": "Bash", "status": "failed"}, True),
                          (read(f"{kimi}f_mcp_{'a' * 64}.png"), False), (read(f"{kimi}notes.png"), True),
                          (read(f"{kimi}f_mcp_{'a' * 64}.png".replace("session_b", "session_c")), True)]:
        meta.update(view=True, session="session_b", tools_used=["clip.view_frames", call["title"]], tool_calls=[{}, call])
        result = jobs[0].fn()
        assert result["contaminated"] is spoiled and result["meta"]["views"][0]["frames"] == [1.0]
    assert requests[0].prompt == bench.items[0].prompt and requests[0].allowed_tools == ["clip.view_frames"]
    meta["view"] = False
    with pytest.raises(tracks.BackendError, match="without viewing"):
        jobs[0].fn()

    # Exact match, forgiving only about separators, case, and the order of the reversed letters.
    replies = {i.id: json.dumps(i.answers) for i in bench.items}
    key = bench.items[0].answers
    replies[bench.items[0].id] = json.dumps({"order": "-".join(key["order"]).lower(), "reversed": key["reversed"][::-1]})
    last = bench.items[-1]
    replies[last.id] = json.dumps({**last.answers, "6": "0"})
    for job in jobs:
        write_json(job.out, {**job.base, "answer": replies[job.base["item"]],
                             "meta": {"views": [{"times": [1], "frames": [1.0]}]}})
    scores = scoring.aggregate(tmp_path, bench.trait_weights, bench=bench)
    [row] = scores["leaderboards"]["video_understanding"]
    assert row["rank"] == 1 and row["score"] == pytest.approx(100 * 23 / 24) and row["bootstrap"]["clusters"] == 24
    projects = scores["understanding"][model.name]["projects"]
    assert projects["recut"] == {"joint": 100, "fields": 100, "completed": 8}
    assert projects["offbeat"]["joint"] == 87.5 and projects["offbeat"]["fields"] == pytest.approx(100 * 47 / 48)

    assert cli.main(["site", "--run", str(tmp_path), "--suite", VIDEO_SUITE, "--out", str(tmp_path / "site")]) == 0
    page = (tmp_path / "site/index.html").read_text()
    assert page.count("<video ") == 24 == len(list((tmp_path / "site/media").glob("*.mp4")))
    assert "<td>5/6</td>" in page and page.count("<td class=ok>") == 23
    assert page.count("comes first") == 8
    # An answer about an older clip no longer counts, nor does one without a plausible record of its views.
    for views in ([], [{"times": [1] * 99, "frames": [1.0] * 99}]):
        write_json(jobs[2].out, {**read_json(jobs[2].out), "meta": {"views": views}})
        assert scoring.aggregate(tmp_path, bench.trait_weights, bench=bench)["understanding"][model.name]["contaminated"] == 1
    write_json(jobs[1].out, {**read_json(jobs[1].out), "media_sha256": "old"})
    assert scoring.aggregate(tmp_path, bench.trait_weights, bench=bench)["leaderboards"]["video_understanding"][0]["rank"] is None
