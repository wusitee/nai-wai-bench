import json
import re
from pathlib import Path

import pytest

from nwb import frontend
from nwb.backends import Response
from nwb.config import find_root
from nwb.util import write_json

ROOT = find_root()
TIMES = [0, 200, 400, 600, 800, 1000, 1200, 1400]

SVG_STATIC = """<!doctype html><html><head></head><body>
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 240 242" width="240" height="242">
<defs><linearGradient id="g"><stop offset="0" stop-color="gold"/><stop offset="1" stop-color="orange"/></linearGradient></defs>
<g id="character"><circle cx="120" cy="120" r="60" fill="url(#g)"/></g></svg></body></html>"""

SVG_CSS_LOOP = """<!doctype html><html><head><style>
@keyframes sway { 0%, 100% { transform: translateX(0) } 50% { transform: translateX(60px) } }
#character { animation: sway 1500ms linear infinite }</style></head><body>
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 240 242" width="240" height="242">
<g id="character"><circle cx="60" cy="120" r="40" fill="gold"/></g></svg></body></html>"""


def svg_scripted(render_body: str, setup: str = "") -> str:
    return f"""<!doctype html><html><body>
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 240 242" width="240" height="242">
<g id="character"><circle id="c" cx="60" cy="120" r="40" fill="gold"/></g></svg>
<script>{setup}
const c = document.getElementById('c');
window.nwb = {{ render(t) {{ {render_body} }} }};</script></body></html>"""


def test_prompts_fill_every_placeholder():
    corpus = frontend.load_corpus(ROOT)
    revision = {"page": "<html></html>", "gates": ["page errors: x"], "images": "image 1: a render."}
    for kind in frontend.KINDS:
        task = corpus.memory if frontend.is_memory(kind) else corpus.task("001")
        prompt = frontend.subject_prompt(corpus, task, kind, step1="<html></html>", revision=revision)
        assert not re.findall(r"\{[A-Z_0-9]+\}", prompt), kind
        assert f"{task.width}x{task.height}" in prompt
        if kind in frontend.REVISIONS:
            assert "- page errors: x" in prompt and "image 1: a render." in prompt
    assert len(frontend.subject_images(corpus.task("001"), "2d-s2")) == 8
    assert frontend.subject_images(corpus.memory, "2d-mem") == []
    assert frontend.subject_images(corpus.memory, "blender-mem") == []


def test_revision_jobs_show_reference_and_render(tmp_path, monkeypatch):
    from nwb import frontend_render
    from nwb.config import ModelSpec

    corpus = frontend.load_corpus(ROOT)
    task = corpus.task("001")
    run = tmp_path / "run"
    spec = ModelSpec("subject", "claude", "anthropic", "claude-x", frozenset({"vision"}))
    monkeypatch.setattr(frontend_render, "harness_id", lambda: "h")
    stem = frontend.sample_stem(run, "subject", "001", "2d-s2", 1)
    write_json(stem.with_suffix(".json"), {"track": "frontend", "model": "subject", "task": "001", "kind": "2d-s2",
                                           "rep": 1, "html": SVG_CSS_LOOP, "html_sha256": "x", "width": 240,
                                           "height": 242})
    # Without a current render of the source page, the revision waits and counts as blocked.
    assert frontend.collect_jobs(corpus, [spec], ["001"], ["2d-s3"], 1, run, stage_no=3) == ([], 1)
    # A page that used tools fails for good: its revision is left out without waiting for a render.
    source = json.loads(stem.with_suffix(".json").read_text())
    write_json(stem.with_suffix(".json"), {**source, "meta": {"tools_used": ["shell"]}})
    assert frontend.collect_jobs(corpus, [spec], ["001"], ["2d-s3"], 1, run, stage_no=3) == ([], 0)
    assert frontend.revision_sources([spec], ["001"], ["2d-s3"], 1, run) == set()
    write_json(stem.with_suffix(".json"), source)
    frames = [{"file": f"frame_{i:02d}.png", "t": f.timestamp_ms} for i, f in enumerate(task.frames)]
    for item in frames:
        (stem / item["file"]).parent.mkdir(parents=True, exist_ok=True)
        (stem / item["file"]).write_bytes(item["file"].encode())
    render = {"html_sha256": "x", "harness": "h", "frames": frames}
    # A page that passed its gates is revised only on request.
    write_json(stem / "render.json", {**render, "gates": []})
    assert frontend.collect_jobs(corpus, [spec], ["001"], ["2d-s3"], 1, run, stage_no=3) == ([], 0)
    assert len(frontend.collect_jobs(corpus, [spec], ["001"], ["2d-s3"], 1, run, stage_no=3, revise="all")[0]) == 1
    write_json(stem / "render.json", {**render, "gates": ["does not loop"]})
    [job], blocked = frontend.collect_jobs(corpus, [spec], ["001"], ["2d-s3"], 1, run, stage_no=3)
    assert blocked == 0 and frontend.stage("2d-mem2") == 3
    assert [Path(p).name for p in job.base["images"]] == [Path(f.image).name for f in task.frames]
    rendered = job.base["depends_on"]["rendered"]
    assert [Path(r["file"]).name for r in rendered] == [f["file"] for f in frames]
    assert job.base["depends_on"]["gates"] == ["does not loop"]

    # The model is shown copies kept with the revision, in reference-then-render order.
    class Backend:
        def run(self, req):
            self.images = req.images
            return Response(text="```html\n<p>x</p>\n```", meta={})
    backend = Backend()
    job.fn(backend=backend)
    copies = [run / r["file"] for r in rendered]
    assert backend.images == [f.image for f in task.frames] + copies and all(p.is_file() for p in copies)

    # On resume, lost copies come back from the unchanged source render, also for a revision that would no
    # longer be collected because its page passes; a lost source image is a re-render.
    write_json(job.out, {**job.base, "html": "<p>x</p>"})
    copies[0].unlink()
    write_json(stem / "render.json", {**render, "gates": []})
    assert frontend.collect_jobs(corpus, [spec], ["001"], ["2d-s3"], 1, run, stage_no=3) == ([], 0)
    assert copies[0].read_bytes() == b"frame_00.png"
    (stem / "frame_07.png").unlink()
    assert frontend_render.render_current(json.loads(stem.with_suffix(".json").read_text()), stem) is None


def test_sampled_tasks_spread_across_focuses_and_are_pinned_to_the_run(tmp_path, monkeypatch):
    from nwb import cli

    corpus = frontend.load_corpus(ROOT)
    for seed in range(20):
        picked = [corpus.tasks[t] for t in frontend.sample_tasks(corpus, 3, seed)]
        assert {t.focus for t in picked} == set(corpus.focuses)
        assert {t.difficulty for t in picked} == {"easy", "medium"}
        assert frontend.sample_tasks(corpus, 3, seed) == [t.id for t in picked]
    assert all(corpus.tasks[t].focus == "motion" and corpus.tasks[t].difficulty == "medium"
               for t in frontend.sample_tasks(corpus, 2, 0, ["motion"], ["medium"]))
    with pytest.raises(ValueError, match="cannot sample"):
        frontend.sample_tasks(corpus, 4, 0, ["scene"])

    runs = []
    monkeypatch.setattr(frontend, "collect_jobs", lambda c, m, task_ids, *a, **k: runs.append(task_ids) or ([], 0))
    monkeypatch.setattr(cli, "select_models", lambda *a: [])
    collect = lambda *extra: cli.cmd_frontend(cli.build_parser().parse_args(
        ["frontend", "collect", "--run", str(tmp_path), "--kinds", "2d-s1", *extra]), ROOT, {}, {})
    collect("--sample", "3")
    collect("--sample", "3")  # a later model in the same run gets the recorded draw, whatever the new seed
    assert runs[0] == runs[1] and len(runs[0]) == 3
    with pytest.raises(ValueError, match="different draw"):
        collect("--sample", "2")
    with pytest.raises(ValueError, match="replaces --tasks"):
        collect("--sample", "3", "--tasks", "001")
    with pytest.raises(ValueError, match="require --sample"):
        collect("--focus", "expression")
    with pytest.raises(ValueError, match="require --sample"):
        collect("--focus", "")
    with pytest.raises(ValueError, match="require --sample"):
        collect("--difficulty", "")
    with pytest.raises(ValueError, match="cannot be empty"):
        collect("--sample", "3", "--focus", "")
    with pytest.raises(ValueError, match="unknown difficulty"):
        collect("--sample", "3", "--difficulty", "easy,typo")
    fresh_dir = tmp_path / "bad-kinds"
    with pytest.raises(ValueError, match="unknown kind"):
        cli.cmd_frontend(cli.build_parser().parse_args(
            ["frontend", "collect", "--run", str(fresh_dir), "--kinds", "typo", "--sample", "3"]), ROOT, {}, {})
    with pytest.raises(ValueError, match="--kinds cannot be empty"):
        cli.cmd_frontend(cli.build_parser().parse_args(
            ["frontend", "collect", "--run", str(fresh_dir), "--kinds", "", "--sample", "3"]), ROOT, {}, {})
    assert not (fresh_dir / "frontend" / "selection.json").exists()

    # Concurrent first draw: if another collector publishes selection.json before os.link, reuse its draw.
    race_dir = tmp_path / "race"
    sel_path = race_dir / "frontend" / "selection.json"
    real_link = cli.os.link
    winner = {"seed": 42, "size": 3, "focus": [], "difficulty": [],
              "tasks": frontend.sample_tasks(corpus, 3, 42)}

    def racing_link(src, dst):
        write_json(sel_path, winner)
        return real_link(src, dst)

    monkeypatch.setattr(cli.os, "link", racing_link)
    runs.clear()
    cli.cmd_frontend(cli.build_parser().parse_args(
        ["frontend", "collect", "--run", str(race_dir), "--kinds", "2d-s1", "--sample", "3"]), ROOT, {}, {})
    assert runs == [winner["tasks"]] and json.loads(sel_path.read_text()) == winner

    # Malformed corpus with undeclared focus raises instead of looping forever.
    from dataclasses import replace
    bad_corpus = replace(corpus, focuses=("motion",))
    with pytest.raises(ValueError, match="undeclared focus"):
        frontend.sample_tasks(bad_corpus, 3, 0)


def test_extract_html_uses_last_block():
    reply = "draft:\n```html\n<p>old</p>\n```\nfinal:\n```HTML\n<p>new</p>\n```\n"
    assert frontend.extract_html(reply) == "<p>new</p>"
    assert frontend.extract_html("no code here") is None


@pytest.mark.parametrize("html, kind, expected", [
    (SVG_STATIC, "2d-s1", None),
    (SVG_STATIC.replace('<circle', '<image href="data:image/png;base64,iVBORw0KGgo="/><circle'), "2d-s1",
     "raster or embedded element"),
    (SVG_STATIC.replace("</defs>", '<linearGradient id="g2" href="#g"/></defs>'), "2d-s1", None),
    # Comparisons in code are not element tags.
    (svg_scripted("for (let i = 0; i < track.length && i <base.length; i++) {}"), "2d-s2", None),
    (SVG_STATIC.replace("<head>", "<head><link rel=stylesheet href=#x>"), "2d-s1",
     "raster or embedded element"),
    (SVG_STATIC.replace("<circle", '<a href="https://example.com"></a><circle'), "2d-s1", "non-fragment href"),
    (SVG_STATIC.replace('viewBox="0 0 240 242"', 'viewBox="nonsense"'), "2d-s1", "viewBox"),
    (SVG_CSS_LOOP, "2d-s1", "CSS animation or transition"),
    (SVG_STATIC.replace('viewBox="0 0 240 242"', 'viewBox="0 0 100 100"'), "2d-s1", "viewBox"),
])
def test_static_gates(html, kind, expected):
    failures = frontend.static_gates(html, kind, 240, 242)
    if expected is None:
        assert failures == []
    else:
        assert any(expected in f for f in failures), failures


def test_static_gates_rejects_retired_3d_kind():
    with pytest.raises(ValueError, match="unsupported HTML kind"):
        frontend.static_gates(SVG_STATIC, "3d-s1", 240, 242)


def _browser_available() -> bool:
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            return __import__("os").path.exists(p.chromium.executable_path)
    except Exception:
        return False


browser = pytest.mark.skipif(not _browser_available(), reason="needs the frontend extra and Playwright Chromium")


@browser
@pytest.mark.parametrize("html, kind, expected", [
    (SVG_CSS_LOOP, "2d-s2", None),
    # Raster and network access hidden from the static gates: a script-built data: image, and fetch whose
    # evidence the page tries to erase.
    (svg_scripted("c.setAttribute('cx', 60 + t / 25);",
                  "const i = document.createElementNS('http://www.w3.org/2000/svg', 'image');"
                  "i.setAttribute('href', 'da' + 'ta:image/png;base64,iVBORw0KGgo=');"
                  "document.querySelector('svg').append(i);"),
     "2d-s2", "forbidden elements: image"),
    (svg_scripted("c.setAttribute('cx', 60 + t / 25);",
                  "window['fe' + 'tch']('https://example.com/x'); console.debug = () => {};"),
     "2d-s2", "forbidden API calls: fetch"),
    (svg_scripted("c.setAttribute('cx', 60 + t / 25);",
                  "const host = document.createElement('div'); document.body.append(host);"
                  "host.attachShadow({ mode: 'closed' }).append(document.createElement('canvas'));"
                  "document.querySelectorAll = () => [];"),
     "2d-s2", "shadow root"),
    (svg_scripted("c.setAttribute('cx', 60 + t / 25 + (t === 200 ? Math.random() * 50 : 0));"), "2d-s2",
     "non-deterministic"),
    (svg_scripted("c.setAttribute('cx', 60 + 100 * Math.sin(Math.PI * t / 1500));"), "2d-s2", "does not loop"),
    (svg_scripted(""), "2d-s2", "static animation"),
])
def test_runtime_gates(tmp_path, html, kind, expected):
    from nwb.frontend_render import render_page

    result = render_page(html, kind, 240, 242, 1500, TIMES, tmp_path)
    if expected is None:
        assert result["gates"] == []
        assert len(result["frames"]) == 8 and (tmp_path / "preview.gif").is_file()
    else:
        assert any(expected in g for g in result["gates"]), result["gates"]


def test_summary_recomputes_gates_and_drops_stale_chains(tmp_path, monkeypatch):
    from nwb import frontend_render

    corpus = frontend.load_corpus(ROOT)
    run = tmp_path / "run"
    monkeypatch.setattr(frontend_render, "harness_id", lambda: "h")

    def sample(kind, html, source=None, task="001", **extra):
        stem = frontend.sample_stem(run, "subject", task, kind, 1)
        record = {"track": "frontend", "model": "subject", "task": task, "kind": kind, "rep": 1, "html": html,
                  "html_sha256": kind, "width": 240, "height": 242 if task == "001" else 240,
                  "static_gates": ["non-fragment href"], **extra}
        if source:
            path = frontend.sample_stem(run, "subject", task, source, 1).with_suffix(".json")
            record["depends_on"] = {"sample": path.relative_to(run).as_posix(),
                                    "sha256": __import__("hashlib").sha256(path.read_bytes()).hexdigest()}
        write_json(stem.with_suffix(".json"), record)
        write_json(stem / "render.json", {"html_sha256": kind, "harness": "h", "gates": []})

    # A stored gate failure from an older checker no longer counts; a runtime gate failure does.
    sample("2d-mem", SVG_STATIC.replace('viewBox="0 0 240 242"', 'viewBox="0 0 240 240"'), task="mem")
    write_json(frontend.sample_stem(run, "subject", "mem", "2d-mem", 1) / "render.json",
               {"html_sha256": "2d-mem", "harness": "h", "gates": ["page errors: boom"]})
    # Retired 3d-* files left in an old run directory are ignored cleanly.
    sample("3d-s1", SVG_STATIC)
    # Tool use fails a sample and every sample built on it.
    sample("2d-s1", SVG_STATIC, meta={"tools_used": ["command_execution"]})
    sample("2d-s2", SVG_CSS_LOOP, "2d-s1")
    sample("2d-s3", SVG_CSS_LOOP, "2d-s2")
    checked = frontend.summary(corpus, run, score=True)["samples"]
    gates = {s["kind"]: s["gates"] for s in checked}
    assert gates["2d-s1"] == ["used tools: command_execution"] and gates["2d-s3"] == [frontend.TAINTED]
    assert gates["2d-mem"] == ["page errors: boom"] and "3d-s1" not in gates
    assert all(s["fidelity"]["score"] == 0 for s in checked if s["task"] != "mem")
    # Recollecting step 1 makes step 2 and its revision stale.
    sample("2d-s1", SVG_STATIC)
    scores = {s["kind"]: s["fidelity"]["score"] for s in frontend.summary(corpus, run, score=True)["samples"]}
    assert scores == {"2d-s1": None, "2d-mem": None}  # a passed gate with missing frames has no score


def test_published_snapshot_is_pinned_web_media_and_pages_never_embed_model_code(tmp_path, monkeypatch, capsys):
    Image = pytest.importorskip("PIL.Image", reason="frontend sync requires the optional frontend extra")
    from nwb import cli, frontend_render, frontend_results, frontend_site
    from nwb.config import ModelSpec

    corpus = frontend.load_corpus(ROOT)
    monkeypatch.setattr(frontend_render, "harness_id", lambda: "h")
    monkeypatch.setattr(frontend_results, "harness_id", lambda: "h")
    run = tmp_path / "runs" / "pub"
    # The short anchor GIF avoids encoding 360 frames twice. The scored PNG timeline is unchanged.
    from dataclasses import replace
    relay = corpus.task("relay")
    corpus.tasks["relay"] = replace(relay, gif=relay.anchor_gif)
    for task in (corpus.task("001"), corpus.task("relay")):
        html = SVG_CSS_LOOP.replace("240 242", f"{task.width} {task.height}")
        stem = frontend.sample_stem(run, "subject", task.id, "2d-s2", 1)
        write_json(stem.with_suffix(".json"), {"track": "frontend", "model": "subject", "task": task.id, "kind": "2d-s2",
                                               "rep": 1, "html": html, "html_sha256": "x", "width": task.width,
                                               "height": task.height, "settings": {"effort": "xhigh"},
                                               "reference_sha256": task.reference_sha256,
                                               "meta": {"seconds": 12.0, "tokens": {"output": 345}}})
        stem.mkdir(parents=True)
        frames = []
        for i, frame in enumerate(task.evaluation_frames):
            Image.new("RGB", (task.width, task.height), (40 * i % 255, 200, 90)).save(stem / f"frame_{i:02d}.png")
            frames.append({"file": f"frame_{i:02d}.png", "t": frame.timestamp_ms})
        loop = [Image.new("RGB", (task.width, task.height), color) for color in ("gold", "orange")]
        loop[0].save(stem / "preview.gif", save_all=True, append_images=loop[1:], duration=[100, 300], loop=0)
        write_json(stem / "render.json", {"html_sha256": "x", "harness": "h", "gates": [], "frames": frames,
                                          "preview": "preview.gif"})
    spec = ModelSpec("subject", "claude", "anthropic", "m", frozenset({"vision"}), {"label": "Subject"})

    snapshot, digest = frontend_results.sync(tmp_path, corpus, run, {"subject": spec})
    saved = snapshot / "frontend/subject/001/2d-s2__r1"
    render = json.loads((saved / "render.json").read_text())
    assert render["preview"] == "preview.webp" and render["frames"][0]["file"] == "frame_00.webp"
    with Image.open(saved / "preview.webp") as preview:  # per-frame GIF delays survive re-encoding
        durations = []
        for index in range(preview.n_frames):
            preview.seek(index)
            preview.load()
            durations.append(preview.info["duration"])
    assert durations == [100, 300]
    summary = json.loads((snapshot / "summary.json").read_text())
    assert summary["labels"] == {"subject": "Subject (xhigh)"} and len(summary["tasks"]["001"]["frames"]) == 8
    # A re-sync of unchanged inputs keeps the pin; a changed file breaks it.
    assert frontend_results.sync(tmp_path, corpus, run, {"subject": spec})[1] == digest
    files, loaded = frontend_results.load(tmp_path, "pub", digest)
    results = {entry["task"]: entry["fidelity"] for entry in loaded["samples"]}
    assert results["relay"]["withheld"] is not None
    ref = loaded["tasks"]["relay"]["frames"]
    assert [f["t"] for f in ref if f.get("withheld")] == list(range(500, 18000, 1000))
    quality = results["001"]
    assert len(quality["frames"]) == 8 and quality["motion"] is not None
    assert loaded["fidelity"]["rows"][0]["score"] == quality["score"]
    args = cli.build_parser().parse_args(["frontend", "score", "--snapshot", "--run", "*", "--html"])
    cli.cmd_frontend(args, tmp_path, {}, {})
    scorecard = capsys.readouterr().out
    assert "Render fidelity" in scorecard and f"{quality['score']:.1f}" in scorecard
    with pytest.raises(ValueError, match="saved results changed"):
        frontend_results.load(tmp_path, "pub", "0" * 64)

    out = tmp_path / "site"
    frontend_site.build(files, loaded, out)
    assert json.loads((out / "frontend/scores.json").read_text())["samples"][0]["fidelity"] == quality
    page = (out / "frontend/001/index.html").read_text()
    assert "@keyframes sway" not in page and "<iframe" not in page
    assert (out / "frontend/m/subject/001/2d-s2__r1/source.txt").read_text() == SVG_CSS_LOOP
    assert "Subject" in page and "loading=lazy" in page and "prefers-reduced-motion" in page
    assert "passed, not revised" in page  # the missing revision of a passing page is not a gap
    assert (out / "frontend/m/subject/001/2d-s2__r1/preview.webp").is_file()
    overview = (out / "frontend/index.html").read_text()
    assert "Withheld appearance" in overview
    assert all(f"reference/relay/{f['file']}" not in overview for f in ref if f.get("withheld"))
    assert "class=belt-stage" in overview and "querySelectorAll('.belt-track')" in overview and "@keyframes" not in overview


def test_sync_refuses_to_drop_retired_3d_samples(tmp_path):
    from nwb import frontend_results

    corpus = frontend.load_corpus(ROOT)
    # Working run containing a retired 3d-* sample is refused so sync cannot drop it silently.
    run = tmp_path / "runs" / "legacy-run"
    stem = frontend.sample_stem(run, "subject", "001", "3d-s1", 1)
    write_json(stem.with_suffix(".json"), {
        "track": "frontend", "model": "subject", "task": "001", "kind": "3d-s1", "rep": 1,
        "html": "<html></html>", "width": 240, "height": 242,
    })
    with pytest.raises(ValueError, match="retired three.js"):
        frontend_results.sync(tmp_path, corpus, run, {})

    # Existing saved snapshot containing an archived 3d-* sample is also protected from deletion.
    clean_run = tmp_path / "runs" / "archived-snap"
    (clean_run / "frontend").mkdir(parents=True)
    snap = tmp_path / "results" / "frontend" / "archived-snap"
    write_json(snap / "snapshot.json", {
        "format": 1, "track": "frontend", "run": "archived-snap",
        "files": {"frontend/subject/001/3d-s1__r1.json": "0" * 64},
    })
    with pytest.raises(ValueError, match="archived three.js"):
        frontend_results.sync(tmp_path, corpus, clean_run, {})


def _repin(snapshot: Path, changes: dict[str, bytes]) -> str:
    """Rewrite snapshot files with consistent checksums, as a hostile or broken sync could, and return the pin."""
    import hashlib
    from nwb import frontend_results

    meta = json.loads((snapshot / "snapshot.json").read_text())
    for name, data in changes.items():
        (snapshot / name).parent.mkdir(parents=True, exist_ok=True)
        (snapshot / name).write_bytes(data)
        meta["files"][name] = hashlib.sha256(data).hexdigest()
    (snapshot / "snapshot.json").write_text(json.dumps(meta))
    return frontend_results._digest({name: (snapshot / name).read_bytes() for name in meta["files"]})


@pytest.mark.parametrize("change, message", [
    ("task", "task '../meme-id'"),
    ("index", "task 'index.html'"),
    ("model", "labels"),
    ("image", "is not a saved image"),
    ("frame", "frame in"),
    ("duplicate", "sample 'frontend/subject/mem/2d-mem__r1.json'"),
    ("status", "status of"),
])
def test_published_snapshot_rejects_unsafe_identifiers_and_unverified_files(tmp_path, change, message):
    from nwb import frontend_results

    snapshot = tmp_path / "results/frontend/pub"
    sample = "frontend/subject/mem/2d-mem__r1"
    files = {"summary.json": {"run": "pub", "corpus": "frontend-v1", "harness": "h", "labels": {"subject": "S"},
                              "tasks": {"mem": {"title": "t", "width": 240, "height": 240, "duration_ms": 0,
                                                "frames": []}},
                              "samples": [{"sample": f"{sample}.json", "model": "subject", "task": "mem",
                                           "kind": "2d-mem", "rep": 1, "status": "passed", "gates": []}]},
             f"{sample}.json": {"html": SVG_CSS_LOOP},
             f"{sample}/render.json": {"frames": [{"file": "frame_00.webp", "t": 0}]}}
    data = {name: json.dumps(value).encode() for name, value in files.items()}
    data[f"{sample}/frame_00.webp"] = b"webp"
    (snapshot).mkdir(parents=True)
    (snapshot / "snapshot.json").write_text(json.dumps({"format": 1, "track": "frontend", "run": "pub", "files": {}}))
    assert frontend_results.load(tmp_path, "pub", _repin(snapshot, data))[1]["labels"] == {"subject": "S"}

    summary = files["summary.json"]
    if change in ("task", "index"):
        summary["tasks"]["../meme-id" if change == "task" else "index.html"] = summary["tasks"]["mem"]
    elif change == "duplicate":  # would count one sample twice in the gate table
        summary["samples"].append(summary["samples"][0])
    elif change == "status":
        summary["samples"][0]["gates"] = ["page errors: x"]
    elif change == "frame":
        data[f"{sample}/render.json"] = json.dumps({"frames": [{"t": 0}]}).encode()
    elif change == "model":
        summary["labels"]["m'><svg onload=alert(1)>"] = "x"
    else:  # a reference to an image outside the checksummed files
        (snapshot / sample / "extra.webp").write_bytes(b"unlisted")
        data[f"{sample}/render.json"] = json.dumps({"frames": [{"file": "extra.webp", "t": 0}]}).encode()
    data["summary.json"] = json.dumps(summary).encode()
    with pytest.raises(ValueError, match=re.escape(message)):
        frontend_results.load(tmp_path, "pub", _repin(snapshot, data))


def test_windows_kill_tree_falls_back_to_proc_kill_when_taskkill_cannot_launch(monkeypatch):
    from types import SimpleNamespace
    from nwb import frontend_render

    killed = []
    proc = SimpleNamespace(pid=12345, kill=lambda: killed.append(True))

    def missing_taskkill(*args, **kwargs):
        raise FileNotFoundError("taskkill not found")

    monkeypatch.setattr(frontend_render.subprocess, "run", missing_taskkill)
    frontend_render._kill_tree_nt(proc)
    assert killed == [True]


def test_cost_estimate_prices_history_and_skips_finished_samples(tmp_path):
    from nwb import frontend_cost
    from nwb.config import ModelSpec

    corpus = frontend.load_corpus(find_root())
    task = next(iter(corpus.default_tasks))
    snap = tmp_path / "results" / "frontend" / "pilot" / "frontend" / "m"
    for i, out in enumerate((80_000, 100_000, 120_000)):  # $0.80, $1.00, $1.20 at $10 per million output
        write_json(snap / f"t{i}" / "2d-s1__r1.json", {"model": "m", "kind": "2d-s1",
                                                       "meta": {"tokens": {"input": 0, "output": out}, "seconds": 60}})
    run_dir = tmp_path / "runs" / "r"
    spec = ModelSpec("m", "claude", "x", "m", frozenset({"vision"}), {"price": {"input": 1.0, "output": 10.0}})
    [done], _ = frontend.collect_jobs(corpus, [spec], [task], ["2d-s1"], 1, run_dir, stage_no=1)
    write_json(done.out, {**done.base, "prompt_sha256": "stale"})
    assert frontend_cost.plan(corpus, [spec], [task], ["2d-s1"], 1, run_dir, False) == {("m", "2d-s1"): 1}
    write_json(done.out, done.base)
    planned = frontend_cost.plan(corpus, [spec], [task], ["2d-s1", "blender-s1"], 2, run_dir, force=False)
    assert planned == {("m", "2d-s1"): 1, ("m", "blender-s1"): 2}  # r1 of 2d-s1 is already done
    row = frontend_cost.estimate(planned, [spec], frontend_cost.history(tmp_path, run_dir))["m"]
    assert row["samples"] == 3 and row["typical"] == pytest.approx(1.0) and row["high"] == pytest.approx(1.16)
    assert row["unknown"] == ["blender-s1"]
    text = frontend_cost.report({"m": row}, 2, 0.5)
    assert "$1.00" in text and "not estimated" in text and "stop partway" in text


def test_collection_confirms_before_pinning_and_stops_before_next_stage(tmp_path, monkeypatch):
    from io import StringIO
    from nwb import cli, frontend_cost
    from nwb.config import ModelSpec
    from nwb.tracks import Job

    spec = ModelSpec("m", "claude", "x", "m", frozenset({"vision"}), {"price": {"input": 1}})
    monkeypatch.setattr(frontend_cost, "history", lambda *_: {})
    stages = []

    def jobs(*args, stage_no, **kwargs):
        stages.append(stage_no)
        return [Job(tmp_path / "a.json", "a", {"model": "m"},
                    lambda: {"meta": {"tokens": {"input": 0, "output": 1_000_000}}})], 0

    monkeypatch.setattr(frontend, "collect_jobs", jobs)

    def collect(reply, limit="1"):
        tty = StringIO(reply)
        tty.isatty = lambda: True
        monkeypatch.setattr(cli.sys, "stdin", tty)
        args = cli.build_parser().parse_args(["frontend", "collect", "--run", str(tmp_path), "--models", "m",
                                              "--kinds", "2d", "--sample", "2", "--max-cost", limit])
        return cli.cmd_frontend(args, ROOT, {"m": spec}, {})

    with pytest.raises(ValueError, match="list price"):
        collect("yes")
    spec.options["price"]["output"] = 2
    with pytest.raises(ValueError, match="positive"):
        collect("yes", "inf")
    assert collect("n") == collect("") == 1
    selection = tmp_path / "frontend/selection.json"
    assert not selection.exists() and not stages
    assert collect("y") == 1 and selection.is_file() and stages == [1]
