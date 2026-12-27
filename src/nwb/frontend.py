"""Experimental frontend track: models rebuild animated GIFs as 2D inline SVG pages or Blender 3D scenes.

The pipeline is collect (subject calls) -> render (sandboxed Chromium for 2D SVG, `nwb.frontend_render`;
sandboxed Blender Cycles for 3D, `nwb.frontend_blender`) -> report (gates, reference fidelity and a gallery for human
review). Samples are stored as runs/<run>/frontend/<model>/<task>/<kind>__r<rep>.json and renders in the
directory with the same stem. Every stage resumes like the other tracks.
"""

import hashlib
import json
import os
import random
import re
import shutil
import sys
import tempfile
import tomllib
from dataclasses import dataclass, replace
from pathlib import Path

from nwb.backends import BackendError, McpServer, Request, get_backend
from nwb.config import ModelSpec, model_settings, settings_digest
from nwb.tracks import Job, rel
from nwb.util import read_json, write_json

CORPUS = "frontend-v1"
WEB_2D_KINDS = ("2d-s1", "2d-s2", "2d-s3", "2d-mem", "2d-mem2")
BLENDER_KINDS = ("blender-s1", "blender-s2", "blender-mem")
KINDS = WEB_2D_KINDS + BLENDER_KINDS
# Retired three.js kinds, kept only so archived snapshots (such as `frontend-pilot`) remain readable by
# `frontend_results` and `frontend_site`.
LEGACY_3D_KINDS = ("3d-s1", "3d-s2", "3d-s3", "3d-mem", "3d-mem2")
KIND_GROUPS = {
    "2d": WEB_2D_KINDS,
    "blender": BLENDER_KINDS,
    "all": KINDS,
}
# Each later kind is built from the same model's sample of the earlier kind: step 2 animates step 1, and
# the revision kinds (s3, mem2) check the rendered result of their source and revise it once. By default
# only pages that failed a gate are revised (`collect_jobs`).
SOURCE = {"2d-s2": "2d-s1", "2d-s3": "2d-s2", "2d-mem2": "2d-mem", "blender-s2": "blender-s1"}
REVISIONS = ("2d-s3", "2d-mem2")
MEMORY = "mem"  # task id of the from-memory variants, which take no reference image
VIEWS = ("side", "back", "three_quarter", "top")
MAX_KB = 256
# Writing a full page or running a multi-turn Blender modeling session takes far longer than Q&A; timeouts
# are not collection settings.
SUBJECT_TIMEOUT = 1800
BLENDER_ALLOWED_TOOLS = frozenset({
    *(f"nwb_blender.{t}" for t in ("read_scene", "write_scene", "edit_scene", "render_preview")),
    *(f"mcp__nwb_blender__{t}" for t in ("read_scene", "write_scene", "edit_scene", "render_preview")),
})
# Pure in-memory checklist/planning tools built into Codex (`update_plan` -> `todo_list`) and Kimi
# (`SetTodoList`/`TodoList`) that provide no external I/O or information and cannot be disabled per-call.
BLENDER_BOOKKEEPING_TOOLS = frozenset({"todo_list", "SetTodoList", "TodoList"})
# Kimi Code defers MCP tool schemas; its loader call is titled "Loading <tool>, <tool>".
TOOL_LOADER_PREFIX = "Loading "


@dataclass(frozen=True)
class Frame:
    image: Path | None
    timestamp_ms: int
    questions: tuple[str, ...]


@dataclass(frozen=True)
class Task:
    id: str
    title: str
    width: int
    height: int
    duration_ms: int
    eligibility: str
    frames: tuple[Frame, ...]
    views: dict[str, tuple[str, ...]]
    gif: Path | None = None
    difficulty: str = ""
    focus: str = ""  # what a panel task mainly tests, one of the manifest's `focuses`
    inbetweens: tuple[Frame, ...] = ()
    anchor_gif: Path | None = None
    reference_sha256: str = ""

    @property
    def input_gif(self) -> Path | None:
        # Never fall back to the full loop when the task has withheld targets.
        return self.anchor_gif if self.inbetweens else self.gif

    @property
    def evaluation_frames(self) -> tuple[Frame, ...]:
        return tuple(sorted(self.frames + self.inbetweens, key=lambda f: f.timestamp_ms))


@dataclass
class Corpus:
    root: Path
    tasks: dict[str, Task]
    memory: Task
    prompts: dict
    default_tasks: tuple[str, ...]  # the tasks `collect` runs unless told otherwise
    focuses: tuple[str, ...] = ()

    def task(self, task_id: str) -> Task:
        return self.memory if task_id == MEMORY else self.tasks[task_id]

    def for_render(self) -> "Corpus":
        """Both renderers seek task.frames. Keep their full timeline out of collection."""
        return replace(self, tasks={key: replace(t, frames=t.evaluation_frames, inbetweens=())
                                   if t.inbetweens else t for key, t in self.tasks.items()})


def _relay(directory: Path) -> Task:
    """Load the versioned long animation independently of the original sampling pool."""
    manifest = directory / "frames.json"
    data = read_json(manifest)

    def verified(name: str, digest: str) -> Path:
        path = directory / name
        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError(f"relay reference checksum mismatch: {path}")
        return path

    frames = data["frames"]
    if (data["duration_ms"] != 18_000 or [f["timestamp_ms"] for f in frames] != list(range(0, 18_000, 500))
            or any(f["file"] != f"frame_{i:02d}.png" for i, f in enumerate(frames))):
        raise ValueError("relay requires 36 ordered frames at 500 ms intervals")
    timeline = tuple(Frame(verified(f["file"], f["sha256"]), f["timestamp_ms"], ()) for f in frames)
    return Task("relay", data["title"], data["width"], data["height"], data["duration_ms"], "challenge",
                timeline[::2], dict.fromkeys(VIEWS, ()), verified("reference.gif", data["sha256"]),
                difficulty="hard", inbetweens=timeline[1::2], anchor_gif=verified("input.gif", data["input_sha256"]),
                reference_sha256=hashlib.sha256(manifest.read_bytes()).hexdigest())


def load_corpus(root: Path) -> Corpus:
    directory = root / "bench" / CORPUS
    with open(directory / "tasks.toml", "rb") as f:
        data = tomllib.load(f)
    with open(directory / "prompts.toml", "rb") as f:
        prompts = tomllib.load(f)
    tasks = {}
    for t in data["tasks"]:
        frames = tuple(Frame(directory / k["file"], k["timestamp_ms"], tuple(k["questions"])) for k in t["keyframes"])
        tasks[t["id"]] = Task(t["id"], t["title"], t["width"], t["height"], t["duration_ms"], t["eligibility"],
                              frames, {v["view"]: tuple(v["questions"]) for v in t["novel_views"]},
                              directory / t["gif"], t["difficulty"], t.get("focus", ""))
    tasks["relay"] = _relay(directory.parent / "frontend-relay-v1")
    m = data["memory"]
    memory = Task(MEMORY, "大笑奶龙 from memory", m["width"], m["height"], 0, "memory",
                  (Frame(None, 0, tuple(m["questions"])),), {v["view"]: tuple(v["questions"]) for v in m["novel_views"]})
    return Corpus(directory, tasks, memory, prompts, tuple(data["dataset"]["default_tasks"]),
                  tuple(data["dataset"]["focuses"]))


def sample_tasks(corpus: Corpus, size: int, seed: int, focuses: list[str] | None = None,
                 difficulties: list[str] | None = None) -> list[str]:
    """Draw `size` panel tasks, spread as evenly as possible across focuses and difficulties.

    Focuses take turns in a seeded order; each turn picks the focus's task whose difficulty is least
    represented so far, ties broken by a seeded shuffle. The same arguments give the same tasks, so every
    model in a comparison can be run on one draw.
    """
    pool = [t for t in corpus.tasks.values() if t.eligibility == "panel"
            and (not focuses or t.focus in focuses) and (not difficulties or t.difficulty in difficulties)]
    if undeclared := sorted({t.focus for t in pool} - set(corpus.focuses)):
        raise ValueError(f"panel task(s) have undeclared focus {undeclared}; declared focuses: {list(corpus.focuses)}")
    rng = random.Random(seed)
    groups = {f: sorted((t for t in pool if t.focus == f), key=lambda t: t.id) for f in corpus.focuses}
    available = sum(len(tasks) for tasks in groups.values())
    if not 1 <= size <= available:
        raise ValueError(f"cannot sample {size} of the {available} panel tasks that match")
    for tasks in groups.values():
        rng.shuffle(tasks)
    order = [f for f in corpus.focuses if groups[f]]
    rng.shuffle(order)
    picked: list[Task] = []
    while len(picked) < size:
        for f in order:
            if len(picked) == size or not groups[f]:
                continue
            counts = {d: sum(t.difficulty == d for t in picked) for d in {t.difficulty for t in groups[f]}}
            task = min(groups[f], key=lambda t: counts[t.difficulty])  # min keeps the shuffled order on ties
            groups[f].remove(task)
            picked.append(task)
    return sorted(t.id for t in picked)


def dimension(kind: str) -> str:
    return kind.split("-")[0]


def step(kind: str) -> str:
    return kind.split("-")[1]


def is_memory(kind: str) -> bool:
    return step(kind).startswith("mem")


def is_animated(kind: str) -> bool:
    return step(kind) in ("s2", "s3")


def is_blender(kind: str) -> bool:
    return dimension(kind) == "blender"


def select_kinds(spec: str) -> list[str]:
    """Expand comma-separated kinds and groups (`2d`, `blender`, `all`), preserving order."""
    tokens = [k.strip() for k in spec.split(",") if k.strip()]
    if not tokens:
        raise ValueError(f"--kinds cannot be empty; choose from groups ({', '.join(KIND_GROUPS)}) or kinds ({', '.join(KINDS)})")
    selected: list[str] = []
    unknown: list[str] = []
    for tok in tokens:
        if tok in KIND_GROUPS:
            for k in KIND_GROUPS[tok]:
                if k not in selected:
                    selected.append(k)
        elif tok in KINDS:
            if tok not in selected:
                selected.append(tok)
        else:
            unknown.append(tok)
    if unknown:
        raise ValueError(f"unknown kind(s) {unknown}; choose from groups ({', '.join(KIND_GROUPS)}) "
                         f"or kinds ({', '.join(KINDS)})")
    return selected


def render_current(record: dict, render_dir: Path) -> dict | None:
    """Dispatch render freshness check to the web or Blender harness."""
    if is_blender(record["kind"]):
        from nwb.frontend_blender import render_current as blender_render_current
        return blender_render_current(record, render_dir)
    from nwb.frontend_render import render_current as web_render_current
    return web_render_current(record, render_dir)


def render_all(corpus: Corpus, run_dir: Path, force: bool = False, only: set[Path] | None = None) -> tuple[int, int]:
    """Dispatch rendering to web Chromium and/or sandboxed Blender harnesses as needed."""
    corpus = corpus.for_render()
    found = [(p, r) for p, r in samples(run_dir) if only is None or p in only]
    web_paths = {p for p, r in found if not is_blender(r["kind"])}
    blender_paths = {p for p, r in found if is_blender(r["kind"])}
    ok = failed = 0
    if web_paths:
        from nwb import frontend_render
        w_ok, w_bad = frontend_render.render_all(corpus, run_dir, force=force, only=web_paths)
        ok, failed = ok + w_ok, failed + w_bad
    if blender_paths:
        from nwb import frontend_blender
        b_ok, b_bad = frontend_blender.render_all(corpus, run_dir, force=force, only=blender_paths)
        ok, failed = ok + b_ok, failed + b_bad
    return ok, failed


def stage(kind: str) -> int:
    """Collection stage: 1 for pages from scratch, 2 for step 2, 3 for revisions, which also need the
    renders of the pages they revise."""
    return 3 if kind in REVISIONS else 2 if kind in SOURCE else 1


def fill(template: str, **values) -> str:
    """Substitute {NAME} placeholders only, so literal braces in prompts (JSON, JS) stay untouched."""
    return re.sub(r"\{([A-Z_0-9]+)\}", lambda m: str(values[m[1]]) if m[1] in values else m[0], template)


_OMITTED = object()


def subject_prompt(corpus: Corpus, task: Task, kind: str, step1: str | None = None,
                   revision: dict | None = None, *, blender_version: str = "5.3", input_mode: str = "frames") -> str:
    """The prompt for one sample. Step 2 embeds the step 1 page (`step1`) for web kinds, while `blender-s2`
    pre-populates the workspace with `scene.py` instead; revision kinds embed the source page, its gate
    results, and the attached image list (`revision`, see `revision_inputs`)."""
    p = corpus.prompts
    values = dict(W=task.width, H=task.height, D=task.duration_ms, MAX_KB=MAX_KB)
    if step(kind) == "s2":
        times = [f"{f.timestamp_ms} ms" for f in task.frames]
        if input_mode == "frames":
            times = [f"image {i} at {t}" for i, t in enumerate(times, 1)]
        count = "eight" if len(times) == 8 else len(times)  # preserve the original panel prompts
        values["REFERENCE"] = fill(p[f"reference_{input_mode}"], COUNT=count, TIMES=", ".join(times), **values)
        if task.inbetweens:
            values["REFERENCE"] += " " + p["interpolation"]
    if is_blender(kind):
        values["BLENDER_VERSION"] = blender_version
        values.update(RULES_BLENDER=fill(p["rules_blender"], **values),
                      CONTRACT_BLENDER=fill(p["contract_blender"], **values))
        return fill(p["tasks"][kind]["prompt"], **values).strip()
    values.update(RULES=fill(p["rules"], **values), CONTRACT_2D=fill(p["contract_2d"], **values))
    if step(kind) == "s2":
        values["STEP1"] = ("(Omitted here: your step 2 page below was built from it.)" if step1 is _OMITTED
                           else f"```html\n{step1}\n```" if step1 is not None
                           else "(Your step 1 reply contained no ```html block, so build the page from scratch.)")
    if kind in REVISIONS:
        source = SOURCE[kind]
        # The source task as it was posed; a step 2 page's own step 1 input is superseded by the page itself.
        values["TASK"] = subject_prompt(corpus, task, source, _OMITTED, input_mode=input_mode)
        values["PAGE"] = (f"```html\n{revision['page']}\n```" if revision["page"] is not None
                          else "(Your reply contained no ```html block, so there was no page to render.)")
        gates = revision["gates"]
        values["GATES"] = ("The page passed every automated check." if not gates else
                           "The page failed these automated checks; a page that fails any check scores 0:\n"
                           + "\n".join(f"- {g}" for g in gates))
        values["IMAGES"] = revision["images"]
    return fill(p["tasks"][kind]["prompt"], **values).strip()


def subject_images(task: Task, kind: str, *, input_mode: str = "frames") -> list[Path]:
    """Reference images; revision kinds add their renders (`revision_inputs`)."""
    if is_memory(kind):
        return []
    if step(kind) == "s1":
        return [task.frames[0].image]
    if input_mode == "gif":
        gif = task.input_gif
        if not gif or gif.suffix.lower() != ".gif" or not gif.is_file():
            raise ValueError(f"task {task.id} lacks an input GIF")
        if task.inbetweens and gif.samefile(task.gif):
            raise ValueError(f"task {task.id} input GIF must exclude withheld frames")
        return [gif]
    return [f.image for f in task.frames]


def revision_inputs(task: Task, kind: str, render_dir: Path, render: dict, *,
                    input_mode: str = "frames") -> tuple[list[Path], str]:
    """Rendered images of a revision's source sample and the prompt's description of all attachments.

    Animated sources show their original reference input, then renders at visible times.
    A page that failed before rendering shows the harness's screenshot of it."""
    source = SOURCE[kind]
    references = subject_images(task, kind, input_mode=input_mode)
    visible = [f.timestamp_ms for f in task.frames]
    frames = render.get("frames", [])
    if task.inbetweens:
        frames = [f for f in frames if f["t"] in visible]
    rendered = [render_dir / f["file"] for f in frames]
    parts, n = [], 0

    def describe(count: int, what: str) -> None:
        nonlocal n
        if count:
            parts.append(f"image{'s' if count > 1 else ''} {n + 1}{f'-{n + count}' if count > 1 else ''}: {what}")
            n += count

    times = ", ".join(f"{t} ms" for t in visible)
    describe(len(references), "the animated reference GIF" if input_mode == "gif" else f"the GIF's keyframes at {times}")
    if is_animated(source):
        same_times = input_mode == "frames" and (not task.inbetweens or [f["t"] for f in frames] == visible)
        when = "the same times" if same_times else ", ".join(f"{f['t']} ms" for f in frames)
        describe(len(rendered), f"your page rendered by the harness at {when}")
    else:
        describe(len(rendered), "your page rendered by the harness")
    failed = [render_dir / render["failed_screenshot"]] if render.get("failed_screenshot") else []
    describe(len(failed), "a screenshot of your page when it failed")
    images = references + rendered + failed
    return images, ("; ".join(parts) + ".") if parts else "none: the page could not be rendered."


_HTML_BLOCK = re.compile(r"```html[^\n]*\n(.*?)\n?```", re.S | re.I)


def extract_html(text: str) -> str | None:
    """The last ```html block of a reply; earlier blocks are drafts."""
    blocks = _HTML_BLOCK.findall(text or "")
    return blocks[-1] if blocks else None


# Static gates check what can be read from the source. Behaviour (network, timers, errors, determinism)
# is checked at render time, so comments that merely mention an API never fail a sample.
# Element tags in the markup; script bodies are skipped, so code such as `i < track.length` does not match.
# Elements a script creates are caught by the renderer's live DOM check.
_ELEMENTS = re.compile(r"<(img|image|picture|iframe|frame|object|embed|video|audio|source|track|link|base|portal)(?=[\s/>])",
                       re.I)
_SCRIPT_BODY = re.compile(r"(<script\b[^>]*>).*?(</script\s*>)", re.S | re.I)
_COMMON = {
    "meta refresh": r"<\s*meta\b[^>]*http-equiv",
    "CSS import or web font": r"@import\b|@font-face\b",
    "url() other than a fragment reference": r"(?<![\w.$])url\(\s*(?![\"']?\s*#)",
    "data: URI": r"\bdata:[\w.+-]+/[\w.+-]+",
    "base64 decoding": r"\batob\s*\(",
    "external script": r"<\s*script\b[^>]*\bsrc\s*=",
}
_HREF = re.compile(r"""\bhref\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""", re.I)
_STATIC_2D = {
    "SMIL animation": r"<\s*(animate|animateTransform|animateMotion|set)\b",
    "CSS animation or transition": r"@keyframes\b|\banimation(-name)?\s*:|\btransition\s*:",
    "script": r"<\s*script\b",
}


def static_gates(html: str | None, kind: str, width: int, height: int) -> list[str]:
    """Failed static rules; an empty list passes."""
    if html is None:
        return ["no ```html block"]
    failures = []
    if len(html.encode()) > MAX_KB * 1024:
        failures.append(f"larger than {MAX_KB} KB")
    if _ELEMENTS.search(_SCRIPT_BODY.sub(r"\1\2", html)):
        failures.append("raster or embedded element")
    for name, pattern in _COMMON.items():
        if re.search(pattern, html, re.I):
            failures.append(name)
    if any(not "".join(m.groups(default="")).strip().startswith("#") for m in _HREF.finditer(html)):
        failures.append("non-fragment href")
    if dimension(kind) != "2d":
        raise ValueError(f"unsupported HTML kind: {kind!r}")
    svgs = re.findall(r"<\s*svg\b[^>]*>", html, re.I)
    if len(svgs) != 1:
        failures.append(f"expected one inline <svg>, found {len(svgs)}")
    else:
        box = re.search(r"\bviewBox\s*=\s*[\"']([^\"']*)[\"']", svgs[0])
        try:
            numbers = [float(n) for n in re.split(r"[\s,]+", box[1].strip())] if box else []
        except ValueError:
            numbers = []
        if numbers != [0, 0, width, height]:
            failures.append(f'svg viewBox is not "0 0 {width} {height}"')
    if re.search(r"<\s*(foreignObject|canvas)\b", html, re.I):
        failures.append("<foreignObject> or <canvas> in 2D")
    if not is_animated(kind):
        failures += [name for name, pattern in _STATIC_2D.items() if re.search(pattern, html, re.I)]
    return failures


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def sample_stem(run_dir: Path, model: str, task_id: str, kind: str, rep: int) -> Path:
    return run_dir / "frontend" / model / task_id / f"{kind}__r{rep}"


def _subject(spec: ModelSpec) -> ModelSpec:
    return replace(spec, options={**spec.options, "timeout": max(spec.options.get("timeout", 600), SUBJECT_TIMEOUT)})


def revision_inputs_dir(stem: Path) -> Path:
    """Copies of the rendered images a revision was shown, kept with the revision sample."""
    return stem.parent / f"{stem.name}.inputs"


def collect_jobs(corpus: Corpus, models: list[ModelSpec], task_ids: list[str], kinds: list[str], reps: int,
                 run_dir: Path, *, stage_no: int, revise: str = "failed",
                 input_mode: str = "frames") -> tuple[list[Job], int]:
    """Subject jobs of one collection stage (see `stage`), and the number of samples blocked because the
    sample they build on, or for revisions its current render, is missing. Stages run in order, with the
    sources of stage 3 rendered first.

    `revise` selects the pages that get a revision: "failed" for those that failed a gate the revision can
    repair, "all" for every page. A revision that is not needed is neither a job nor blocked."""
    if input_mode not in ("frames", "gif"):
        raise ValueError(f"unknown animation input {input_mode!r}")
    stage_kinds = [k for k in kinds if stage(k) == stage_no]
    has_blender = any(is_blender(k) for k in stage_kinds)
    has_web = any(not is_blender(k) for k in stage_kinds)
    blender_prompt_ver = "5.3"
    blender_ver = "5.3.0"
    blender_build_hash = "unknown"
    blender_device = "CPU"
    blender_req_device = None
    blender_exe = None
    bwrap_exe = None
    blender_agent_settings = None
    if has_blender:
        from nwb.frontend_blender import (
            BLENDER_AGENT_SETTINGS,
            BLENDER_PROMPT_VERSION,
            blender_info,
            requested_device,
        )
        binfo = blender_info()
        blender_prompt_ver = BLENDER_PROMPT_VERSION
        blender_ver = binfo.version_string
        blender_build_hash = binfo.build_hash
        blender_device = binfo.compute_device
        blender_req_device = requested_device()
        blender_exe = binfo.executable
        bwrap_exe = binfo.bwrap
        blender_agent_settings = BLENDER_AGENT_SETTINGS

    root = corpus.root.parents[1]
    jobs, blocked, unneeded = [], 0, 0
    for model in models:
        backend = get_backend(_subject(model))
        web_cfg = model_settings(model, root) if has_web else None
        blender_cfg = model_settings(model, root, agent=blender_agent_settings) if has_blender else None
        for kind in stage_kinds:
            blender_kind = is_blender(kind)
            settings, settings_id = blender_cfg if blender_kind else web_cfg
            # Preserve the original identity of still, memory and frame-based jobs.
            send_gif = input_mode == "gif" and is_animated(kind)
            if send_gif:
                settings = {**settings, "input_mode": input_mode}
                settings_id = settings_digest(settings)
            for task_id in ([MEMORY] if is_memory(kind) else task_ids):
                task = corpus.task(task_id)
                images = subject_images(task, kind, input_mode=input_mode)
                reference = {"reference_sha256": task.reference_sha256} if task.reference_sha256 else {}
                if send_gif:
                    reference.update(input_mode=input_mode, input_sha256=hashlib.sha256(images[0].read_bytes()).hexdigest())
                for rep in range(1, reps + 1):
                    stem = sample_stem(run_dir, model.name, task_id, kind, rep)
                    depends = {}
                    step1 = revision = None
                    step1_script: str | None = None
                    feedback: list[tuple[Path, Path]] = []  # (rendered image, copy shown to the model)
                    if kind in SOURCE:
                        source = sample_stem(run_dir, model.name, task_id, SOURCE[kind], rep).with_suffix(".json")
                        record = load_sample(run_dir, source)
                        if record is None:
                            print(f"{model.name} {task_id} {kind} r{rep}: waiting for a current {SOURCE[kind]} sample",
                                  file=sys.stderr)
                            blocked += 1
                            continue
                        if task.reference_sha256 and record.get("reference_sha256") != task.reference_sha256:
                            raise ValueError(f"{source} used a different reference. Recollect {SOURCE[kind]} first.")
                        if kind in REVISIONS and is_animated(kind):
                            previous = record.get("input_mode", "frames")
                            if previous != input_mode:
                                raise ValueError(f"{source} used --input {previous}. Use the same input for its revision.")
                            if send_gif and record.get("input_sha256") != reference["input_sha256"]:
                                raise ValueError(f"{source} used a different GIF. Recollect {SOURCE[kind]} first.")
                        # A source page that failed its gates is still used; the dependency is recorded. Step 2
                        # keeps the gates stored with its source, so a later checker change does not alter its
                        # identity; revisions record the recomputed gates they were shown.
                        depends = {"sample": rel(source, run_dir),
                                   "sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
                                   "static_gates": (record["static_gates"] if kind in REVISIONS
                                                    else read_json(source).get("static_gates", []))}
                        if kind in REVISIONS:
                            collected = stem.with_suffix(".json").is_file()
                            hopeless = revise != "all" and unrepairable(record)
                            if hopeless and not collected:  # decided without the render
                                unneeded += 1
                                continue
                            render = render_current(record, source.with_suffix(""))
                            if render is None:
                                print(f"{model.name} {task_id} {kind} r{rep}: waiting for its {SOURCE[kind]} render",
                                      file=sys.stderr)
                                blocked += 1
                                continue
                            attached, described = revision_inputs(task, kind, source.with_suffix(""), render,
                                                                  input_mode=input_mode)
                            if missing := [p.name for p in attached if not p.is_file()]:
                                print(f"{model.name} {task_id} {kind} r{rep}: source render lacks {missing}",
                                      file=sys.stderr)
                                blocked += 1
                                continue
                            gates = record["static_gates"] + render["gates"]
                            revision = {"page": record.get("html"), "gates": gates, "images": described}
                            inputs = revision_inputs_dir(stem)
                            feedback = [(p, inputs / p.name) for p in attached[len(images):]]
                            # The model is shown copies, so later re-renders cannot change what it saw.
                            depends.update(harness=render["harness"], gates=gates, rendered=[
                                {"file": rel(copy, run_dir), "sha256": hashlib.sha256(p.read_bytes()).hexdigest()}
                                for p, copy in feedback])
                            # A finished revision whose copies were lost or altered gets them back from the
                            # unchanged source render, whether or not it would be collected today. If the
                            # render changed, the copies stay as its record and the job, if any, reruns.
                            if collected and ((read_json(stem.with_suffix(".json")).get("depends_on") or {})
                                              .get("rendered") == depends["rendered"]):
                                for (src, copy), item in zip(feedback, depends["rendered"]):
                                    if not copy.is_file() or hashlib.sha256(copy.read_bytes()).hexdigest() != item["sha256"]:
                                        copy.parent.mkdir(parents=True, exist_ok=True)
                                        shutil.copyfile(src, copy)
                            if hopeless or (revise != "all" and not gates):
                                unneeded += 1
                                continue
                        elif blender_kind:
                            step1_script = record.get("script")
                        else:
                            step1 = record.get("html")
                        depends = {"depends_on": depends}
                    prompt = subject_prompt(corpus, task, kind, step1, revision, blender_version=blender_prompt_ver,
                                            input_mode=input_mode)
                    attached = images + [copy for _, copy in feedback]

                    if blender_kind:
                        def fn(prompt=prompt, images=attached, kind=kind, task=task, backend=backend,
                               model=model, step1_script=step1_script, blender_ver=blender_ver,
                               blender_build_hash=blender_build_hash, blender_device=blender_device,
                               blender_req_device=blender_req_device, blender_exe=blender_exe,
                               bwrap_exe=bwrap_exe):
                            from nwb.blender_mcp import summarize_audit
                            from nwb.frontend_blender import (
                                BLENDER_MCP_SERVER,
                                BLENDER_MCP_TOOLS,
                                DEFAULT_BUDGET,
                                DEFAULT_MAX_TURNS,
                                MCP_TOOL_TIMEOUT_SEC,
                                static_gates_blender,
                            )

                            with (
                                tempfile.TemporaryDirectory(prefix="nwb-blender-ws-") as ws_str,
                                tempfile.TemporaryDirectory(prefix="nwb-blender-cfg-") as cfg_str,
                            ):
                                ws_dir = Path(ws_str)
                                cfg_dir = Path(cfg_str)
                                if isinstance(step1_script, str) and step1_script.strip():
                                    (ws_dir / "scene.py").write_text(step1_script, encoding="utf-8")
                                audit_path = cfg_dir / "audit.jsonl"
                                mcp_cfg_path = cfg_dir / "mcp_server_config.json"
                                write_json(mcp_cfg_path, {
                                    "workspace": str(ws_dir),
                                    "audit_path": str(audit_path),
                                    "kind": kind,
                                    "width": task.width,
                                    "height": task.height,
                                    "duration_ms": task.duration_ms,
                                    "timestamps": [f.timestamp_ms for f in task.frames],
                                    "budget": dict(DEFAULT_BUDGET),
                                    "device": blender_req_device,
                                    "blender_exe": blender_exe,
                                    "bwrap_exe": bwrap_exe,
                                })
                                mcp_env = {
                                    k: os.environ[k]
                                    for k in ("PATH", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS",
                                              "NWB_BLENDER_DEVICE", "NWB_BLENDER_ALLOW_NO_CGROUP")
                                    if k in os.environ
                                }
                                server = McpServer(
                                    name=BLENDER_MCP_SERVER,
                                    command=[sys.executable, "-P"],
                                    args=["-m", "nwb.blender_mcp", "--config", str(mcp_cfg_path)],
                                    env=mcp_env,
                                    tool_timeout_sec=MCP_TOOL_TIMEOUT_SEC,
                                )
                                allowed = (
                                    [f"mcp__{BLENDER_MCP_SERVER}__{t}" for t in BLENDER_MCP_TOOLS]
                                    if model.backend in ("claude", "pi")
                                    else [f"{BLENDER_MCP_SERVER}.{t}" for t in BLENDER_MCP_TOOLS]
                                )
                                resp = backend.run(Request(
                                    prompt=prompt,
                                    images=images,
                                    mcp_servers=[server],
                                    allowed_tools=allowed,
                                    max_turns=DEFAULT_MAX_TURNS,
                                ))
                                scene_file = ws_dir / "scene.py"
                                raw_script = scene_file.read_text(encoding="utf-8") if scene_file.is_file() else None
                                script = raw_script if (isinstance(raw_script, str) and raw_script.strip()) else None
                                if script is None and not resp.text.strip():
                                    raise BackendError("empty answer", meta=resp.meta)
                                script_sha = sha256_text(script) if script is not None else None
                                audit = summarize_audit(audit_path, final_script_sha256=script_sha)
                                meta = {
                                    **resp.meta,
                                    "blender_agent": {
                                        **audit,
                                        "blender_version": blender_ver,
                                        "blender_build_hash": blender_build_hash,
                                        "device": blender_device,
                                    },
                                }
                                return {
                                    "prompt": prompt,
                                    "text": resp.text,
                                    "script": script,
                                    "script_sha256": script_sha,
                                    "static_gates": static_gates_blender(script, kind),
                                    "meta": meta,
                                }
                    else:
                        def fn(prompt=prompt, images=attached, kind=kind, task=task, backend=backend, feedback=feedback,
                               expected=[r["sha256"] for r in depends.get("depends_on", {}).get("rendered", [])]):
                            for (src, copy), sha in zip(feedback, expected):
                                copy.parent.mkdir(parents=True, exist_ok=True)
                                shutil.copyfile(src, copy)
                                if hashlib.sha256(copy.read_bytes()).hexdigest() != sha:
                                    raise BackendError(f"feedback image {src.name} changed since the job was built")
                            resp = backend.run(Request(prompt=prompt, images=images))
                            if not resp.text.strip():
                                raise BackendError("empty answer", meta=resp.meta)
                            html = extract_html(resp.text)
                            return {"prompt": prompt, "text": resp.text, "html": html,
                                    "html_sha256": sha256_text(html) if html is not None else None,
                                    "static_gates": static_gates(html, kind, task.width, task.height), "meta": resp.meta}
                    jobs.append(Job(
                        out=stem.with_suffix(".json"), label=f"{model.name} {task_id} {kind} r{rep}",
                        base={"settings_id": settings_id, "track": "frontend", "corpus": CORPUS, "model": model.name,
                              "vendor": model.vendor, "task": task_id, "kind": kind, "rep": rep,
                              "prompt_sha256": sha256_text(prompt), "width": task.width, "height": task.height,
                              "duration_ms": task.duration_ms,
                              **({"input_names": "neutral"} if attached else {}),
                              "images": [p.relative_to(root).as_posix() for p in images], **reference, **depends},
                        fn=fn, settings=settings, run_dir=run_dir))
    if unneeded:
        print(f"{unneeded} revision(s) not needed: the page passed its gates or cannot be repaired", file=sys.stderr)
    return jobs, blocked


def revision_sources(models: list[ModelSpec], task_ids: list[str], kinds: list[str], reps: int,
                     run_dir: Path, revise: str = "failed") -> set[Path]:
    """Sample files whose renders `collect_jobs` needs for the selected revisions."""
    sources = set()
    for model in models:
        for kind in kinds:
            if kind not in REVISIONS:
                continue
            for task_id in ([MEMORY] if is_memory(kind) else task_ids):
                for rep in range(1, reps + 1):
                    source = sample_stem(run_dir, model.name, task_id, SOURCE[kind], rep).with_suffix(".json")
                    if revise != "all" and not sample_stem(run_dir, model.name, task_id, kind, rep).with_suffix(".json").is_file():
                        record = load_sample(run_dir, source)
                        if record is not None and unrepairable(record):
                            continue
                    sources.add(source)
    return sources


TAINTED = "builds on a sample that used tools"


def unrepairable(record: dict) -> bool:
    """Whether a loaded sample used tools or builds on one that did: its revision would fail with it."""
    return any(g.startswith(("used tools", TAINTED)) for g in record["static_gates"])


def tool_use(record: dict) -> list[str]:
    """Tools the subject used or asked to use."""
    meta = record.get("meta") or {}
    return [*meta.get("tools_used", []), *(p.get("tool") or "tool" for p in meta.get("permissions", []))]


def _loads_only_blender_tools(label: str, call: dict) -> bool:
    """Whether a recorded tool call only loads the schemas of allowed `nwb_blender` tools. The title is display
    text, so the call's kind and arguments must agree with it and no other tool identity may be recorded."""
    if call.get("title") != label or call.get("kind") != "other" or call.keys() & {"name", "tool", "server", "_meta"}:
        return False
    try:
        args = json.loads(call.get("rawInput") or "")
    except ValueError:
        return False
    names = args.get("names") if isinstance(args, dict) and args.keys() == {"names"} else None
    return isinstance(names, list) and bool(names) and all(isinstance(n, str) for n in names) and \
        set(names) <= BLENDER_ALLOWED_TOOLS and label == TOOL_LOADER_PREFIX + ", ".join(names)


def disallowed_tools(record: dict) -> list[str]:
    """Tools that violate the kind's policy: any tool for web kinds; any tool outside `nwb_blender` MCP
    (excluding pure in-memory planning checklists and loading the allowed tools' schemas) or any rejected
    permission for Blender kinds."""
    if not is_blender(record.get("kind", "")):
        return tool_use(record)
    meta = record.get("meta") or {}
    permitted = BLENDER_ALLOWED_TOOLS | BLENDER_BOOKKEEPING_TOOLS
    # ACP records one `tool_calls` entry per `tools_used` label, in the same order.
    calls = meta.get("tool_calls") or []
    bad = [t for i, t in enumerate(meta.get("tools_used", []))
           if t not in permitted and not _loads_only_blender_tools(t, calls[i] if i < len(calls) else {})]
    for p in meta.get("permissions", []):
        name = p.get("tool") or "tool"
        decision = str(p.get("decision") or "")
        if name not in BLENDER_ALLOWED_TOOLS or not decision.startswith("allow"):
            bad.append(name)
    return bad


def load_sample(run_dir: Path, path: Path, _seen: dict | None = None) -> dict | None:
    """A successful sample whose whole dependency chain is current, or None.

    Static gates are recomputed, so gate fixes apply to samples collected earlier, and gain a tool-use
    gate when the sample or any sample it builds on used disallowed tools. A sample is stale when a sample
    it builds on changed, is stale itself, or (for revisions) when the copied feedback images are missing or
    changed."""
    seen = {} if _seen is None else _seen
    if path in seen:
        return seen[path]
    seen[path] = None
    record = read_json(path) if path.is_file() else {"error": "missing"}
    if record.get("track") != "frontend" or "error" in record or record.get("kind") not in KINDS:
        return None
    if is_blender(record["kind"]):
        from nwb.frontend_blender import static_gates_blender
        gates = static_gates_blender(record.get("script"), record["kind"])
    else:
        gates = static_gates(record.get("html"), record["kind"], record["width"], record["height"])
    if used := disallowed_tools(record):
        gates.append(f"used tools: {', '.join(sorted(set(used)))}")
    if depends := record.get("depends_on"):
        source_path = run_dir / depends["sample"]
        if not source_path.is_file() or hashlib.sha256(source_path.read_bytes()).hexdigest() != depends["sha256"]:
            return None
        source = load_sample(run_dir, source_path, seen)
        if source is None:
            return None
        for item in depends.get("rendered", []):
            copy = run_dir / item["file"]
            if not copy.is_file() or hashlib.sha256(copy.read_bytes()).hexdigest() != item["sha256"]:
                return None
        if unrepairable(source):
            gates.append(TAINTED)
    record["static_gates"] = gates
    seen[path] = record
    return record


def samples(run_dir: Path) -> list[tuple[Path, dict]]:
    """Successful samples whose dependency chains are current (see `load_sample`)."""
    seen: dict = {}
    found = []
    for path in sorted((run_dir / "frontend").glob("*/*/*__r*.json")):
        if (record := load_sample(run_dir, path, seen)) is not None:
            found.append((path, record))
    return found


def retired_samples(run_dir: Path) -> list[Path]:
    """Successful retired three.js (`3d-*`) sample files present in a working run directory."""
    found = []
    for path in sorted((run_dir / "frontend").glob("*/*/*__r*.json")):
        record = read_json(path)
        if record.get("track") == "frontend" and "error" not in record and record.get("kind") in LEGACY_3D_KINDS:
            found.append(path)
    return found


def rendered_images(task: Task, record: dict, render_dir: Path) -> list[tuple[str, Path, Frame | None, tuple[str, ...]]]:
    """(name, rendered image, matching reference keyframe, checklist questions) for review."""
    frames = task.evaluation_frames if is_animated(record["kind"]) else task.frames[:1]
    images = [(f"frame_{i:02d}", render_dir / f"frame_{i:02d}.png", f, f.questions) for i, f in enumerate(frames)]
    if is_blender(record["kind"]):
        images += [(f"view_{v}", render_dir / f"view_{v}.png", None, task.views[v]) for v in VIEWS if v in task.views]
    return images


def summary(corpus: Corpus, run_dir: Path, *, score: bool = False) -> dict:
    """Current gate results, optionally with reference fidelity on the original PNGs."""
    from nwb import frontend_scoring

    rows, entries = {}, []
    for path, record in samples(run_dir):
        task = corpus.task(record["task"])
        if task.reference_sha256 and record.get("reference_sha256") != task.reference_sha256:
            raise ValueError(f"{path}: changed task reference, collect again in a new run")
        if record.get("input_mode") == "gif" and (
                task.input_gif is None or record.get("input_sha256") != hashlib.sha256(task.input_gif.read_bytes()).hexdigest()):
            raise ValueError(f"{path}: changed GIF input, collect again in a new run")
        render = render_current(record, path.with_suffix(""))
        gates = record["static_gates"] + (render["gates"] if render else [])
        status = "unrendered" if render is None else "gate failed" if gates else "passed"
        entries.append({"sample": rel(path, run_dir), "model": record["model"], "task": record["task"],
                        "kind": record["kind"], "rep": record["rep"], "status": status, "gates": gates})
        if score:
            timeline = task.evaluation_frames
            entries[-1]["fidelity"] = frontend_scoring.measure(
                entries[-1], record, [f.timestamp_ms for f in timeline], {f.timestamp_ms for f in task.inbetweens},
                render, lambda i: timeline[i].image.read_bytes(), lambda name: (path.with_suffix("") / name).read_bytes())
        row = rows.setdefault((record["model"], record["kind"]), {"model": record["model"], "kind": record["kind"],
                                                                   "samples": 0, "passed": 0, "unrendered": 0})
        row["samples"] += 1
        row["passed"] += status == "passed"
        row["unrendered"] += status == "unrendered"
    order = sorted(rows.values(), key=lambda r: (r["model"], KINDS.index(r["kind"])))
    result = {"corpus": CORPUS, "experimental": True, "index_included": False, "review": "human",
              "rows": order, "samples": entries}
    if score:
        result["fidelity"] = frontend_scoring.summarize(entries, "working")
    return result
