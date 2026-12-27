import argparse
import json
import math
import os
import random
import sys
import tempfile
from pathlib import Path

from nwb import __version__, bundle, judge, release, report, results, scoring, site, tracks
from nwb.config import SUITES, VIDEO_SUITE, find_root, load_bench, load_models, select_models, validate_run_suite
from nwb.util import read_json, write_json


def _items(bench, spec: str | None):
    if not spec:
        return bench.items
    if spec in ("vision", "text"):
        return [i for i in bench.items if i.modality == spec]
    if spec == "states":
        return bench.state_items
    wanted = [s.strip() for s in spec.split(",") if s.strip()]
    # "write_prompt" selects every per-animal expansion such as write_prompt.cat.
    items = [i for i in bench.all_items if any(i.id == w or i.id.startswith(w + ".") for w in wanted)]
    if not items:
        raise ValueError(f"no items match {spec!r}; see `nwb list`")
    return items


def _tiers(bench, spec: str | None):
    if not spec:
        return list(bench.tiers.values())
    if spec == "states":
        return list(bench.state_tiers.values())
    names = [s.strip() for s in spec.split(",") if s.strip()]
    unknown = [n for n in names if n not in bench.all_tiers]
    if unknown:
        raise ValueError(f"unknown tier(s) {unknown}; choose from: {', '.join(bench.all_tiers)}")
    return [bench.all_tiers[n] for n in names]


def cmd_list(args, root, bench, models, defaults):
    print(f"Suite: {bench.suite}")
    print("Models (backend, vendor, can):")
    for m in models.values():
        if bench.suite != VIDEO_SUITE or tracks.watches_clips(m):
            print(f"  {m.name:20} {m.backend:7} {m.vendor:10} {','.join(sorted(m.can))}")
    if bench.suite == VIDEO_SUITE:
        print("Clips (frame budget), scored locally:")
        for i in bench.items:
            print(f"  {i.id:14} {i.frames:3}  {i.media.relative_to(root)}")
        return 0
    print(f"Default judges: {', '.join(defaults.get('judges', []))}")
    print("Understanding items:")
    for i in bench.all_items:
        extra = " (optional states)" if i.state else ""
        print(f"  {i.id:24} {i.modality:7} {i.lang}{extra}")
    print(f"Image tiers: {', '.join(bench.tiers)}")
    print(f"Optional state tiers (--tiers states): {', '.join(bench.state_tiers)}")
    print(f"Default state-suite animals: {', '.join(bench.state_animals)}")
    print("Animals (* = default subset): " + ", ".join(
        f"{a.id}{'*' if a.default else ''}" for a in bench.animals.values()))
    return 0


def cmd_understand(args, root, bench, models, defaults):
    selected = select_models(models, args.models, "vision" if bench.suite == VIDEO_SUITE else "text")
    jobs = tracks.understanding_jobs(bench, selected, _items(bench, args.items), args.reps, args.run_dir)
    return _collect(args, root, bench, jobs, judges=_scoring_judges(None, models, defaults))


def cmd_imagegen(args, root, bench, models, defaults):
    if bench.suite == VIDEO_SUITE:
        raise ValueError(f"{bench.suite} has no image generation tasks")
    selected = select_models(models, args.models, "image")
    tiers = _tiers(bench, args.tiers)
    animals = bench.select_animals(args.animals)
    if tiers and all(t.state for t in tiers) and args.animals == "default":
        animals = [bench.animals[a] for a in bench.state_animals]
    jobs = tracks.imagegen_jobs(bench, selected, tiers, animals, args.reps, args.run_dir)
    return _collect(args, root, bench, jobs, judges=_scoring_judges(None, models, defaults))


def cmd_judge(args, root, bench, models, defaults):
    if bench.suite == VIDEO_SUITE:
        print(f"{bench.suite} is scored locally by nwb report")
        return 0
    track_names = ["understanding", "imagegen"] if args.track == "all" else [args.track]
    jobs = []
    for track in track_names:
        default = defaults.get("image_judges" if track == "imagegen" else "judges") or defaults.get("judges", [])
        names = args.judges or ",".join(default)
        judges = [models[n] for n in select_names(models, names)]
        jobs += judge.judge_jobs(bench, judges, args.run_dir, {track})
    if not jobs:
        print("no judge calls needed; grounding checks are scored locally by `nwb report`", file=sys.stderr)
    return _collect(args, root, bench, jobs, judges=_scoring_judges(None, models, defaults))


def _collect(args, root, bench, jobs, *, judges):
    outcome = tracks.run_jobs(jobs, args.jobs, args.force, run_dir=args.run_dir)
    if any(outcome):
        _sync_results(args, root, bench, judges=judges)
    return _finish(*outcome)


def _sync_results(args, root, bench, *, judges=None, scores=None):
    if getattr(args, "no_sync", False):
        return
    has_samples = any(next((args.run_dir / track).glob(pattern), None) is not None
                      for track, pattern in (("understanding", "*/*.json"), ("imagegen", "*/*/*.json")))
    if not has_samples:
        return
    snapshot = results.sync(root, bench, args.run_dir, judges=judges, scores=scores)
    print(f"saved results to {snapshot}")


def cmd_report(args, root, bench, models, defaults):
    if not args.run_dir.is_dir():
        raise FileNotFoundError(f"run not found: {args.run_dir}")
    judges = _scoring_judges(args.judges, models, defaults)
    scores = scoring.aggregate(args.run_dir, bench.trait_weights, judges, bench=bench)
    write_json(args.run_dir / "scores.json", scores)
    html_path = args.run_dir / "report.html"
    html_path.write_text(report.render(bench, args.run, scores), encoding="utf-8")
    _sync_results(args, root, bench, judges=judges, scores=scores)
    for track, rows in scores["leaderboards"].items():
        print(track)
        for row in rows:
            rank = row["rank"] if row["rank"] is not None else "–"
            print(f"  {rank!s:>2}  {row['label']:25} {report.score_text(row)}  "
                  f"rank range {report.rank_range(row)}  {row['completed']}/{row['required']} cells  "
                  f"{report.row_details(row) or row['status']}")
    print(f"wrote {html_path}")
    return 0


def cmd_site(args, root, bench, models, defaults):
    if not args.run_dir.is_dir():
        raise FileNotFoundError(f"run not found: {args.run_dir}")
    judges = _scoring_judges(args.judges, models, defaults)
    scores = scoring.aggregate(args.run_dir, bench.trait_weights, judges, bench=bench)
    out = Path(args.out) if args.out else root / "site"
    index = site.build(bench, models, args.run_dir, scores, out, repo_url=args.repo_url,
                       suite_tabs=args.suite_tabs, bundle_url=args.bundle_url)
    print(f"wrote {index}")
    return 0


def cmd_export(args, root, bench, models, defaults):
    archive = bundle.export(args.run_dir, bench, Path(args.out) if args.out else args.run_dir,
                            judges=_scoring_judges(args.judges, models, defaults))
    print(f"wrote {archive}")
    return 0


def cmd_sync(args, root, bench, models, defaults):
    judges = _scoring_judges(args.judges, models, defaults)
    snapshot = results.sync(root, bench, args.run_dir, judges=judges)
    print(f"saved results to {snapshot}")
    return 0


def cmd_restore(args, root, bench, models, defaults):
    path = results.restore(root, bench.suite, args.run_dir)
    print(f"restored {path}")
    return 0


def cmd_merge(args, root, bench, models, defaults):
    names = [s.strip() for s in args.sources.split(",") if s.strip()]
    path = results.merge(root, bench.suite, args.run_dir, [root / "runs" / name for name in names])
    _sync_results(args, root, bench, judges=_scoring_judges(None, models, defaults))
    print(f"merged {len(names)} runs into {path}")
    return 0


def cmd_frontend(args, root, models, defaults) -> int:
    from nwb import frontend, frontend_report, frontend_results, frontend_scoring

    if args.action == "score":
        all_saved = args.snapshot and args.run == "*"
        runs = ([p.parent.name for p in sorted((root / "results/frontend").glob("*/snapshot.json"))]
                if all_saved else [args.run])
        summaries = {}
        for name in runs:
            if args.snapshot:
                summaries[name] = frontend_results.load(root, name)[1]
            else:
                summaries[name] = frontend.summary(frontend.load_corpus(root), root / "runs" / name, score=True)
        if not any(s["samples"] for s in summaries.values()):
            raise ValueError(f"no current frontend samples for run {args.run!r}")
        if args.json:
            print(json.dumps(summaries if all_saved else summaries[args.run], ensure_ascii=False, indent=2))
        elif args.html:
            print(frontend_report.scorecard(summaries))
        else:
            for name, summary in summaries.items():
                print(name, frontend_scoring.text_table(summary), sep="\n")
        return 0
    if args.snapshot or args.json or args.html:
        raise ValueError("--snapshot, --html and --json require frontend score")
    corpus = frontend.load_corpus(root)
    run_dir = root / "runs" / args.run
    if args.action != "collect" and not run_dir.is_dir():
        raise FileNotFoundError(f"run not found: {run_dir}")
    if args.action == "collect":
        if args.sample is None and (args.seed is not None or args.focus is not None or args.difficulty is not None):
            raise ValueError("--seed, --focus, and --difficulty require --sample")
        selected = select_models(models, args.models, "vision")
        kinds = frontend.select_kinds(args.kinds)
        if any(frontend.is_blender(k) for k in kinds):
            from nwb import frontend_blender
            try:
                frontend_blender.preflight(selected)
            except ValueError as e:
                if args.kinds == "all":
                    raise ValueError(f"{e} (pass --kinds 2d to collect only 2D SVG samples)") from e
                raise
        draw = _frontend_sample(args, corpus, run_dir) if args.sample is not None else None
        task_ids = (draw["tasks"] if draw
                    else list(corpus.default_tasks) if args.tasks == "default"
                    else [t.id for t in corpus.tasks.values() if t.eligibility != "challenge"] if args.tasks == "all"
                    else [t.strip() for t in args.tasks.split(",") if t.strip()])
        if not task_ids:
            raise ValueError("--tasks cannot be empty")
        if unknown := [t for t in task_ids if t not in corpus.tasks]:
            raise ValueError(f"unknown frontend task(s) {unknown}; choose from: {', '.join(corpus.tasks)}")
        if args.input_mode == "gif" and any(frontend.is_animated(k) for k in kinds):
            print("warning: sending animated GIFs. Some clients or providers reject them or read only the "
                  "first frame. Use --input frames for stills.", file=sys.stderr)
        budget = _frontend_budget(args, root, corpus, run_dir, selected, task_ids, kinds)
        if budget is False:
            return 1
        if draw and not _publish_draw(run_dir, draw):
            # A concurrent first collector may have selected different tasks. Confirm the actual draw.
            task_ids = _frontend_sample(args, corpus, run_dir)["tasks"]
            if task_ids != draw["tasks"]:
                budget = _frontend_budget(args, root, corpus, run_dir, selected, task_ids, kinds)
                if budget is False:
                    return 1
        ok = failed = 0
        stopped = False  # by the budget, with work left
        for stage_no in (1, 2, 3):  # later prompts embed or pre-populate the collected stage they build on
            if not any(frontend.stage(k) == stage_no for k in kinds):
                continue
            if budget is not None and budget.exhausted():
                stopped = True
                break
            if stage_no == 3:  # revisions are shown the renders of the pages they revise
                sources = frontend.revision_sources(selected, task_ids, kinds, args.reps, run_dir, args.revise)
                failed += frontend.render_all(corpus, run_dir, only=sources)[1]
            jobs, blocked = frontend.collect_jobs(corpus, selected, task_ids, kinds, args.reps, run_dir,
                                                  stage_no=stage_no, revise=args.revise, input_mode=args.input_mode)
            done, bad = tracks.run_jobs(jobs, args.jobs, args.force, run_dir=run_dir, budget=budget)
            # A sample that cannot be collected because its source is missing counts as a failure.
            ok, failed = ok + done, failed + bad + blocked
        if budget is not None and budget.unpriced:
            print("stopped by --max-cost: missing call cost or usage, unable to verify spending", file=sys.stderr)
            return _finish(ok, failed) or 1
        if budget is not None and (stopped or budget.skipped):
            print(f"stopped by --max-cost after ${budget.spent:.2f}: later samples were not collected; "
                  "rerun with a larger budget to resume", file=sys.stderr)
            return _finish(ok, failed) or 1
        return _finish(ok, failed)
    if args.action == "render":
        return _finish(*frontend.render_all(corpus, run_dir, args.force))
    if args.action == "sync":
        snapshot, digest = frontend_results.sync(root, corpus, run_dir, models)
        print(f"saved results to {snapshot}\ninput sha256 (release pin): {digest}")
        return 0
    if retired := frontend.retired_samples(run_dir):
        print(f"warning: skipping {len(retired)} retired three.js (3d-*) sample(s) in {run_dir}", file=sys.stderr)
    result = frontend.summary(corpus, run_dir, score=True)
    write_json(run_dir / "frontend" / "summary.json", result)
    for row in result["rows"]:
        print(f"  {row['model']:20} {row['kind']:11} gates passed {row['passed']}/{row['samples']}"
              + (f" ({row['unrendered']} unrendered)" if row["unrendered"] else ""))
    print(frontend_scoring.text_table(result))
    print(f"wrote {frontend_report.gallery(corpus, run_dir, result)}")
    return 0


def _frontend_budget(args, root, corpus, run_dir, selected, task_ids, kinds):
    """Print the collection's cost estimate and, on a terminal, ask before starting. Returns the --max-cost
    budget (None without one), or False when the user declines."""
    from nwb import frontend_cost

    if args.max_cost is not None:
        if not math.isfinite(args.max_cost) or args.max_cost <= 0:
            raise ValueError("--max-cost must be a positive amount in US dollars")
        if unpriced := [m.name for m in selected if not frontend_cost.price_for(m)]:
            raise ValueError(f"--max-cost needs a list price for {', '.join(unpriced)} (`price` in models.toml)")
    planned = frontend_cost.plan(corpus, selected, task_ids, kinds, args.reps, run_dir, args.force, input_mode=args.input_mode)
    rows = frontend_cost.estimate(planned, selected, frontend_cost.history(root, run_dir))
    print(f"tasks: {', '.join(task_ids)} | kinds: {', '.join(kinds)} | reps: {args.reps}", file=sys.stderr)
    print(frontend_cost.report(rows, args.jobs, args.max_cost), file=sys.stderr)
    if not args.yes and sys.stdin.isatty() and sum(r["samples"] for r in rows.values()):
        print("Start collecting? [y/N] ", file=sys.stderr, end="", flush=True)
        if sys.stdin.readline().strip().lower() not in ("y", "yes"):
            print("cancelled; nothing was collected", file=sys.stderr)
            return False
    if args.max_cost is None:
        return None
    return tracks.Budget(args.max_cost, {m.name: m.options["price"] for m in selected})


def _frontend_sample(args, corpus, run_dir) -> dict:
    """Draw the run's tasks, or reuse the draw recorded in the run so every model gets the same tasks."""
    from nwb import frontend

    if args.tasks != "default":
        raise ValueError("--sample replaces --tasks; pass only one of them")
    split = lambda spec: sorted({v.strip() for v in spec.split(",") if v.strip()}) if spec else []
    focuses, difficulties = split(args.focus), split(args.difficulty)
    if args.focus is not None and not focuses:
        raise ValueError("--focus cannot be empty")
    if args.difficulty is not None and not difficulties:
        raise ValueError("--difficulty cannot be empty")
    if unknown := [f for f in focuses if f not in corpus.focuses]:
        raise ValueError(f"unknown focus {unknown}; choose from: {', '.join(corpus.focuses)}")
    valid_difficulties = sorted({t.difficulty for t in corpus.tasks.values() if t.eligibility == "panel" and t.difficulty})
    if unknown := [d for d in difficulties if d not in valid_difficulties]:
        raise ValueError(f"unknown difficulty {unknown}; choose from: {', '.join(valid_difficulties)}")
    path = run_dir / "frontend" / "selection.json"
    criteria = {"size": args.sample, "focus": focuses, "difficulty": difficulties}

    if path.exists():
        recorded = read_json(path)
        if ({k: recorded[k] for k in criteria} != criteria
                or (args.seed is not None and args.seed != recorded["seed"])):
            raise ValueError(f"{path} already records a different draw (seed {recorded['seed']}, "
                             f"{recorded['tasks']}); use another run or the same options")
        print(f"reusing the run's sampled tasks (seed {recorded['seed']}): {', '.join(recorded['tasks'])}")
        return recorded
    seed = args.seed if args.seed is not None else random.SystemRandom().randrange(1 << 31)
    tasks = frontend.sample_tasks(corpus, args.sample, seed, focuses, difficulties)
    return {"seed": seed, **criteria, "tasks": tasks}


def _publish_draw(run_dir: Path, draw: dict) -> bool:
    """Publish only confirmed selections. A different winner must be checked against the CLI options."""
    path = run_dir / "frontend" / "selection.json"
    if path.exists():
        return read_json(path) == draw
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(draw, indent=2, ensure_ascii=False) + "\n"
    # Publish atomically without overwriting: if another collector won the race, reuse or reject its draw.
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".selection.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
        try:
            os.link(tmp_path, path)
        except FileExistsError:
            return False
    finally:
        tmp_path.unlink(missing_ok=True)
    print(f"sampled tasks (seed {draw['seed']}): {', '.join(draw['tasks'])}")
    return True


def select_names(models, spec: str) -> list[str]:
    names = [s.strip() for s in spec.split(",") if s.strip()]
    unknown = [n for n in names if n not in models]
    if unknown:
        raise ValueError(f"unknown model(s) {unknown}; choose from: {', '.join(models)}")
    return names


def _scoring_judges(spec, models, defaults):
    """Judges counted in scores: an explicit selection for both tracks, else the configured pools (per track
    when they differ). `nwb judge --judges` only chooses which judges to call."""
    if spec is not None:
        return set(select_names(models, spec))
    if "judges" not in defaults and "image_judges" not in defaults:
        return None
    text = set(select_names(models, ",".join(defaults.get("judges", []))))
    image = set(select_names(models, ",".join(defaults.get("image_judges") or defaults.get("judges", []))))
    return text if text == image else {"understanding": text, "imagegen": image}


def _finish(ok: int, failed: int) -> int:
    print(f"done: {ok} ok, {failed} failed", file=sys.stderr)
    return 1 if failed else 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="nwb", description="大笑奶龙 / 奶蛙 understanding and image-generation benchmark")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    def with_run(sp, jobs=True, sync=False):
        sp.add_argument("--suite", choices=SUITES, default="core", help="evaluation suite (default: core)")
        sp.add_argument("--run", default="main", help="run name; results go to runs/<run>/ (default: main)")
        if jobs:
            sp.add_argument("--jobs", type=int, default=2, help="parallel calls (default: 2)")
            sp.add_argument("--force", action="store_true", help="redo samples that already succeeded")
        if sync:
            sp.add_argument("--no-sync", action="store_true", help="skip saving a Git-ready results snapshot")
        return sp

    sp = sub.add_parser("list", help="show models, items, tiers, and animals")
    sp.add_argument("--suite", choices=SUITES, default="core", help="evaluation suite (default: core)")

    sp = with_run(sub.add_parser("understand", help="part 1: ask models about the meme"), sync=True)
    sp.add_argument("--models", required=True, help="comma-separated model names")
    sp.add_argument("--items", help="'vision', 'text', 'states', or comma-separated ids/prefixes (default: suite's main items)")
    sp.add_argument("--reps", type=int, default=1, help="samples per item (default: 1)")

    sp = with_run(sub.add_parser("imagegen", help="part 2: generate meme-style animal images"), sync=True)
    sp.add_argument("--models", required=True, help="comma-separated image model names")
    sp.add_argument("--tiers", help="'states' or comma-separated tiers (default: five core tiers)")
    sp.add_argument("--animals", default="default", help="'default', 'all', or ids (states default: cat,frog)")
    sp.add_argument("--reps", type=int, default=1, help="images per prompt (default: 1)")

    sp = with_run(sub.add_parser("judge", help="score results with judge models"), sync=True)
    sp.add_argument("--judges", help="comma-separated judge models (default: [defaults].judges, "
                    "and [defaults].image_judges for imagegen)")
    sp.add_argument("--track", choices=["understanding", "imagegen", "all"], default="all")

    sp = with_run(sub.add_parser("report", help="aggregate scores and write report.html"), jobs=False, sync=True)
    sp.add_argument("--judges", help="comma-separated judges to count (default: configured judge pools)")

    sp = with_run(sub.add_parser("site", help="build a static results site (for GitHub Pages)"), jobs=False)
    sp.add_argument("--out", help="output directory (default: site/)")
    sp.add_argument("--judges", help="comma-separated judges to count (default: configured judge pools)")
    sp.add_argument("--bundle-url", help="download URL for the raw results zip")
    sp.add_argument("--repo-url", help="link to the source repository in the footer")
    sp.add_argument("--suite-tabs", action="store_true",
                    help="link every page of the published release layout (index at the root, meme-id/, visual-detail/, frontend/)")
    sp = with_run(sub.add_parser("export", help="export a portable raw results bundle"), jobs=False)
    sp.add_argument("--out", help="output directory (default: run directory)")
    sp.add_argument("--judges", help="comma-separated judges to count (default: configured judge pools)")
    sp = with_run(sub.add_parser("sync", help="save an existing run as Git-ready results"), jobs=False)
    sp.add_argument("--judges", help="comma-separated recorded judges to count (default: configured judge pools)")
    with_run(sub.add_parser("restore", help="restore working files from saved repository results"), jobs=False)
    sp = with_run(sub.add_parser("merge", help="combine runs into a new run without model calls"), jobs=False, sync=True)
    sp.add_argument("--from", dest="sources", required=True, help="comma-separated source runs")
    sp = sub.add_parser("frontend", help="experimental: rebuild GIFs as 2D SVG pages or Blender 3D scenes (docs/frontend.md)")
    sp.add_argument("action", choices=["collect", "render", "score", "report", "sync"],
                    help="score measures render fidelity offline, report adds a gallery, sync saves release inputs")
    sp.add_argument("--snapshot", action="store_true",
                    help="score saved media under results/frontend/<run>. Use --run '*' for all snapshots")
    output = sp.add_mutually_exclusive_group()
    output.add_argument("--json", action="store_true", help="score: print the full per-sample results as JSON")
    output.add_argument("--html", action="store_true", help="score: print a standalone interactive HTML scorecard")
    sp.add_argument("--run", default="frontend", help="run name; results go to runs/<run>/ (default: frontend)")
    sp.add_argument("--models", help="collect: comma-separated subject models")
    sp.add_argument("--tasks", default="default",
                    help="collect: 'default', 'all' (panel and showcase), or task ids such as '001,007' or 'relay'")
    sp.add_argument("--input", dest="input_mode", choices=["frames", "gif"], default="frames",
                    help="collect: animation reference as timestamped stills (default) or one animated GIF "
                         "for clients and models that support it")
    sp.add_argument("--sample", type=int, metavar="N",
                    help="collect: draw N panel tasks spread across focuses and difficulties instead of --tasks; "
                         "the draw is recorded in the run and reused for every model")
    sp.add_argument("--seed", type=int, help="collect --sample: random seed (default: a new random seed)")
    sp.add_argument("--focus", help="collect --sample: comma-separated focuses to draw from "
                                    "(expression, motion, scene; default: all)")
    sp.add_argument("--difficulty", help="collect --sample: comma-separated difficulties (easy, medium; default: all)")
    sp.add_argument("--kinds", default="all",
                    help="collect: 'all' (default: 2D SVG + Blender 3D), '2d', 'blender', "
                         "or comma-separated kinds/groups")
    sp.add_argument("--revise", choices=["failed", "all"], default="failed",
                    help="collect: pages the revision kinds revise: those that failed a gate (default) or all")
    sp.add_argument("--reps", type=int, default=1, help="collect: samples per task and kind (default: 1)")
    sp.add_argument("--jobs", type=int, default=2, help="collect: parallel calls (default: 2)")
    sp.add_argument("--max-cost", type=float, metavar="USD",
                    help="collect: start no new call once this much is spent at the models' list prices")
    sp.add_argument("-y", "--yes", action="store_true",
                    help="collect: start without asking after the cost estimate (non-interactive runs never ask)")
    sp.add_argument("--force", action="store_true", help="redo work that already succeeded")
    sp = sub.add_parser("contributions", help="rank contributors by the API list-price value of their saved calls")
    sp.add_argument("--json", action="store_true", help="print the full ranking as JSON")
    sp.add_argument("--brief", action="store_true", help="omit the per-model breakdown")
    sp = sub.add_parser("release", help="build all suites and raw bundles from a pinned release manifest (offline)")
    sp.add_argument("--manifest", required=True, help="release TOML selecting runs, content hashes, and judges")
    sp.add_argument("--out", help="output directory (default: site/)")
    return p


COMMANDS = {"list": cmd_list, "understand": cmd_understand, "imagegen": cmd_imagegen,
            "judge": cmd_judge, "report": cmd_report, "site": cmd_site, "export": cmd_export,
            "sync": cmd_sync, "restore": cmd_restore, "merge": cmd_merge}


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        root = find_root()
        os.environ.setdefault("NWB_ROOT", str(root))
        if args.command == "frontend":
            if args.action == "collect" and not args.models:
                raise ValueError("frontend collect needs --models")
            models, defaults = load_models(root)
            return cmd_frontend(args, root, models, defaults)
        if args.command == "contributions":
            from nwb import contributions

            board = contributions.leaderboard(root, load_models(root)[0])
            print(json.dumps(board, ensure_ascii=False, indent=2) if args.json
                  else contributions.render_text(board, details=not args.brief))
            return 0
        if args.command == "release":
            index = release.build(root, Path(args.manifest), Path(args.out) if args.out else root / "site")
            print(f"wrote {index}")
            return 0
        bench = load_bench(root, args.suite)
        models, defaults = load_models(root)
        if hasattr(args, "run"):
            args.run_dir = root / "runs" / args.run
            if (not args.run_dir.exists() and args.command != "restore"
                    and args.run_dir.parent == root / "runs"
                    and (root / "results" / bench.suite / args.run / results.METADATA).is_file()):
                results.restore(root, bench.suite, args.run_dir)
            validate_run_suite(args.run_dir, bench.suite)
            if (hasattr(args, "no_sync") and not args.no_sync) or args.command == "sync":
                results.directory(root, bench.suite, args.run_dir)
        return COMMANDS[args.command](args, root, bench, models, defaults)
    except (ValueError, FileNotFoundError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
