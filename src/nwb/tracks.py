"""Job construction and execution for both benchmark tracks.

Results are one JSON file per sample under runs/<run>/, so interrupted runs resume where they
stopped; samples that errored are retried on the next invocation.
"""

import hashlib
import json
import math
import os
import shutil
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field, replace
from pathlib import Path

from nwb import clip_mcp
from nwb.backends import (BackendError, McpServer, ProviderRefusal, Request, allowed_names, get_backend,
                          other_tools)
from nwb.config import VIDEO_SUITE, Animal, Bench, ModelSpec, Tier, UnderstandingItem, model_settings
from nwb.provenance import c2pa_summary, collection_identity, utc_now
from nwb.util import IMAGE_SUFFIXES, read_json, write_json


# Prepended to every understanding prompt; backends also disable tools where the CLI allows it.
OWN_KNOWLEDGE = {
    "zh": "请仅凭你自己的知识回答，不要使用任何工具、网络搜索或文件。",
    "en": "Answer from your own knowledge only. Do not use any tools, web search, or files.",
}


@dataclass
class Job:
    out: Path
    label: str
    base: dict
    fn: Callable[[], dict]
    settings: dict = field(default_factory=dict)
    run_dir: Path | None = None


def is_done(job: Job) -> bool:
    """Done means a successful result produced by this exact job: same prompt, same judged sample, and
    so on. Results from an older prompt or sample version are redone."""
    if not job.out.is_file():
        return False
    try:
        record = read_json(job.out)
    except ValueError:
        return False
    return isinstance(record, dict) and "error" not in record and all(record.get(k) == v for k, v in job.base.items())


class Budget:
    """A spending cap for one collection command, in US dollars at the models' list prices (`price` in
    models.toml). Once spent reaches the limit, jobs that have not started are skipped; calls already running
    finish, so a run can end over the limit by up to its parallel calls. Failed calls count when the client
    reported their usage."""

    def __init__(self, limit: float, prices: dict[str, dict]):
        self.limit, self.prices, self.spent, self.skipped = limit, prices, 0.0, 0
        self.unpriced = False
        self._lock = threading.Lock()

    def cost(self, record: dict) -> float | None:
        from nwb.scoring import token_cost  # scoring builds on this module's records, not the reverse

        meta = record.get("meta") or {}
        price = self.prices.get(record.get("judge", record.get("model")))
        usd = token_cost(meta.get("tokens") or {}, price) if price else None
        return usd if usd is not None else meta.get("cost_usd_reported")

    def exhausted(self) -> bool:
        with self._lock:
            return self.unpriced or self.spent >= self.limit

    def charge(self, record: dict) -> None:
        cost = self.cost(record)
        with self._lock:
            if type(cost) not in (int, float) or not math.isfinite(cost) or cost < 0:
                self.unpriced = True
            else:
                self.spent += cost


def run_jobs(jobs: list[Job], workers: int, force: bool, *, run_dir: Path | None = None,
             budget: Budget | None = None) -> tuple[int, int]:
    """Run the jobs not yet done and return (succeeded, failed). Jobs skipped by `budget` count as neither;
    the budget keeps their number."""
    # Preflight the whole batch before logging or starting any paid calls.
    if not force:
        for job in jobs:
            if not job.out.is_file():
                continue
            try:
                previous = read_json(job.out)
            except ValueError:
                continue
            if not isinstance(previous, dict):
                continue
            settings_changed = "settings_id" in job.base and previous.get("settings_id") != job.base["settings_id"]
            subject_changed = ("judge" not in job.base and job.base.get("track") in ("understanding", "imagegen")
                               and not is_done(job))
            if "error" not in previous and (settings_changed or subject_changed):
                raise ValueError(f"{job.label}: successful result has different collection inputs or settings; "
                                 "choose a new --run name, or use --force to explicitly replace it")
    todo = [j for j in jobs if force or not is_done(j)]
    skipped = len(jobs) - len(todo)
    if skipped:
        print(f"{skipped} of {len(jobs)} already done; running {len(todo)}", file=sys.stderr)
    if not todo:
        return 0, 0
    identity = collection_identity()
    run_dirs = dict.fromkeys(j.run_dir for j in todo if j.run_dir is not None)
    if run_dir is not None:
        run_dirs[run_dir] = None
    for run_dir in run_dirs:
        by_model: dict[str, dict[str, dict]] = {}
        for j in todo:
            if j.run_dir != run_dir:
                continue
            name = j.base.get("judge", j.base.get("model"))
            sid = j.base.get("settings_id") or ""
            by_model.setdefault(name, {})[sid] = j.settings
        involved: dict[str, dict] = {}
        for name, configs in by_model.items():
            if len(configs) == 1:
                involved[name] = next(iter(configs.values()))
            else:
                for sid, cfg in configs.items():
                    involved[f"{name}@{sid}" if sid else name] = cfg
        run_dir.mkdir(parents=True, exist_ok=True)
        with (run_dir / "collection.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"time": utc_now(), "argv": sys.argv, **identity,
                                     "settings": involved}, ensure_ascii=False) + "\n")
    failed = not_started = 0

    log_lock = threading.Lock()

    def execute(job: Job) -> tuple[Job, dict | None, float]:
        if budget is not None and budget.exhausted():
            return job, None, 0.0
        started = time.monotonic()
        started_at = utc_now()
        try:
            record = {**job.base, **job.fn()}
        except Exception as e:  # recorded per sample so one failure doesn't stop the run
            record = {**job.base, "error": f"{type(e).__name__}: {e}"}
            if isinstance(getattr(e, "meta", None), dict):
                # The provider billed this call. A retry overwrites the sample, so its usage is also kept in
                # the run's append-only failed_calls.jsonl.
                record["meta"] = e.meta
                if job.run_dir is not None:
                    sample = job.out.relative_to(job.run_dir) if job.out.is_relative_to(job.run_dir) else job.out
                    entry = {"time": utc_now(), "sample": sample.as_posix(), "error": record["error"][:500],
                             "model": record.get("judge", record.get("model")), "meta": e.meta}
                    with log_lock, (job.run_dir / "failed_calls.jsonl").open("a", encoding="utf-8") as stream:
                        stream.write(json.dumps(entry, ensure_ascii=False) + "\n")
        record.update(settings=job.settings, collected={"started_at": started_at,
                      "finished_at": utc_now(), **identity})
        write_json(job.out, record)
        if budget is not None:
            budget.charge(record)
        return job, record, time.monotonic() - started

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = [pool.submit(execute, j) for j in todo]
        for n, fut in enumerate(as_completed(futures), 1):
            job, record, seconds = fut.result()
            if record is None:
                not_started += 1
                continue
            status = "ok"
            if "error" in record:
                failed += 1
                status = "ERROR " + record["error"][:300]
            print(f"[{n}/{len(todo)}] {job.label} ({seconds:.0f}s) {status}", file=sys.stderr)
    if budget is not None and not_started:
        budget.skipped += not_started
        print(f"budget stop (${budget.spent:.2f} known of ${budget.limit:.2f}): {not_started} job(s) not started",
              file=sys.stderr)
    return len(todo) - failed - not_started, failed


def rel(path: Path, run_dir: Path) -> str:
    return path.relative_to(run_dir).as_posix()


CLIP_TIMEOUT = 3600  # some models reason for half an hour about one clip; not a collection setting


def watches_clips(model: ModelSpec) -> bool:
    return "vision" in model.can and model.backend in ("codex", "claude", "acp", "pi")


def _watch(item: UnderstandingItem, model: ModelSpec, backend) -> dict:
    """Ask about one clip. The model sees it only through the frame tool, and the views are recorded."""
    with tempfile.TemporaryDirectory(prefix="nwb-clip-") as directory:
        clip, audit = Path(directory) / "clip.mp4", Path(directory) / "audit.jsonl"
        shutil.copyfile(item.media, clip)
        if hashlib.sha256(clip.read_bytes()).hexdigest() != item.media_sha256:
            raise BackendError(f"{item.media.name} changed since the job was built")
        server = McpServer(
            name=clip_mcp.SERVER, command=[sys.executable, "-P"],
            args=["-m", "nwb.clip_mcp", "--clip", str(clip), "--budget", str(item.frames), "--audit", str(audit)],
            env={"PATH": os.environ.get("PATH", "")})
        spelling = "mcp__{}__{}" if model.backend in ("claude", "pi") else "{}.{}"
        resp = backend.run(Request(prompt=item.prompt, mcp_servers=[server],
                                   allowed_tools=[spelling.format(clip_mcp.SERVER, clip_mcp.TOOL)]))
        views = clip_mcp.views(audit)
    if not resp.text.strip() or not views:
        raise BackendError("empty answer" if views else "answered without viewing the clip", meta=resp.meta)
    others = other_tools(resp.meta, allowed_names(clip_mcp.SERVER, [clip_mcp.TOOL]))
    # A call that was turned down before it ran gave the model nothing, so it does not spoil the answer.
    return {"answer": resp.text, "contaminated": any(not call.get("refused") for _, call in others),
            "meta": {**resp.meta, "views": views}}


def understanding_jobs(bench: Bench, models: list[ModelSpec], items: list[UnderstandingItem],
                       reps: int, run_dir: Path) -> list[Job]:
    jobs = []
    for model in models:
        if bench.suite == VIDEO_SUITE:
            if not watches_clips(model):
                raise ValueError(f"{model.name} cannot use the frame tool; see nwb list --suite {bench.suite}")
            if missing := [tool for tool in ("ffmpeg", "ffprobe") if shutil.which(tool) is None]:
                raise ValueError(f"{bench.suite} needs {' and '.join(missing)} on PATH")
            model = replace(model, options={**model.options, "timeout": max(CLIP_TIMEOUT, model.options.get("timeout", 0))})
        usable = [i for i in items if i.media or i.modality in model.can]
        skipped = [i.id for i in items if i not in usable]
        if skipped:
            print(f"{model.name}: skipping {', '.join(skipped)} (needs vision)", file=sys.stderr)
        backend = get_backend(model)
        agent = {"server": clip_mcp.SERVER, "tools": [clip_mcp.TOOL], "protocol": clip_mcp.PROTOCOL}
        settings, settings_id = model_settings(model, bench.root, agent=agent if bench.suite == VIDEO_SUITE else None)
        for item in usable:
            for rep in range(1, reps + 1):
                def fn(item=item, model=model, backend=backend):
                    if item.media:
                        return _watch(item, model, backend)
                    prompt = f"{OWN_KNOWLEDGE[item.lang]}\n\n{item.prompt}"
                    resp = backend.run(Request(prompt=prompt, images=list(item.images)))
                    if not resp.text.strip():  # e.g. an ACP agent that ends its turn after API errors
                        raise BackendError("empty answer")
                    # Answers that looked things up measure retrieval, not knowledge; they are not scored.
                    return {"answer": resp.text, "contaminated": bool(resp.meta.get("tools_used")),
                            "meta": resp.meta}
                jobs.append(Job(
                    out=run_dir / "understanding" / model.name / f"{item.id}__r{rep}.json",
                    label=f"{model.name} {item.id} r{rep}",
                    base={"settings_id": settings_id, **({"input_names": "neutral"} if item.images else {}),
                          "track": "understanding", "model": model.name, "vendor": model.vendor,
                          **({"suite": bench.suite} if bench.suite != "core" else {}),
                          **({"media": item.media.relative_to(bench.root).as_posix(),
                              "media_sha256": item.media_sha256} if item.media else {}),
                          "item": item.id, "modality": item.modality, "lang": item.lang, "rep": rep,
                          "prompt": item.prompt, "images": [p.relative_to(bench.root).as_posix() for p in item.images]},
                    fn=fn, settings=settings, run_dir=run_dir,
                ))
    return jobs


def imagegen_jobs(bench: Bench, models: list[ModelSpec], tiers: list[Tier], animals: list[Animal],
                  reps: int, run_dir: Path) -> list[Job]:
    jobs = []
    for model in models:
        backend = get_backend(model)
        settings, settings_id = model_settings(model, bench.root, generate=True)
        for tier in tiers:
            for animal in animals:
                for rep in range(1, reps + 1):
                    stem = run_dir / "imagegen" / model.name / tier.id / f"{animal.id}__r{rep}"
                    prompt = tier.render(animal)

                    def fn(prompt=prompt, tier=tier, stem=stem, backend=backend):
                        images = [tier.reference_image or bench.reference_image] if tier.reference else []
                        shutil.rmtree(stem, ignore_errors=True)  # drop images from earlier attempts
                        try:
                            resp = backend.run(Request(prompt=prompt, images=images, image_out=stem))
                        except ProviderRefusal as e:  # a final, scored outcome; --force retries it
                            return {"images": [], "refused": str(e), "meta": e.meta}
                        files = sorted(p for p in resp.images if p.suffix.lower() in IMAGE_SUFFIXES)
                        c2pa = c2pa_summary(files[0]) if files else None
                        return {"images": [rel(p, run_dir) for p in files], "text": resp.text,
                                "meta": {**resp.meta, "c2pa": c2pa}}
                    jobs.append(Job(
                        out=stem.with_suffix(".json"),
                        label=f"{model.name} {tier.id} {animal.id} r{rep}",
                        base={"settings_id": settings_id, **({"input_names": "neutral"} if tier.reference else {}),
                              "track": "imagegen", "model": model.name, "vendor": model.vendor, "tier": tier.id,
                              **({"suite": bench.suite} if bench.suite != "core" else {}),
                              "animal": animal.id, "rep": rep, "prompt": prompt, "reference": tier.reference,
                              **({"reference_image": (tier.reference_image or bench.reference_image).relative_to(bench.root).as_posix()}
                                 if tier.reference else {}),
                              **({"state": tier.state, "state_source": tier.reference_image.relative_to(bench.root).as_posix()}
                                 if tier.state else {})},
                        fn=fn, settings=settings, run_dir=run_dir,
                    ))
    return jobs
