from types import SimpleNamespace

import pytest

from nwb import cli, judge, report, scoring, tracks
from nwb.backends import Response
from nwb.config import ModelSpec, find_root, load_bench
from nwb.tracks import Job, is_done
from nwb.util import write_json


def test_is_done_only_for_successful_results_of_the_same_job(tmp_path):
    out = tmp_path / "r.json"
    job = Job(out=out, label="x", base={"prompt": "new"}, fn=lambda: {})
    assert not is_done(job)
    write_json(out, {"prompt": "new", "error": "boom"})
    assert not is_done(job)
    write_json(out, {"prompt": "old", "answer": "a"})  # the prompt changed since this result was made
    assert not is_done(job)
    write_json(out, {"prompt": "new", "answer": "a"})
    assert is_done(job)


@pytest.mark.parametrize("suite, item_count, state_count, image_count", [
    ("core", 27, 6, 12), ("naihub-v1", 48, 16, 32)])
def test_optional_states_forward_the_correct_reference_without_core_cost_or_llm_grading(
        tmp_path, monkeypatch, suite, item_count, state_count, image_count):
    bench = load_bench(find_root(), suite)
    assert cli._items(bench, None) == bench.items and len(bench.items) == item_count
    assert cli._tiers(bench, None) == list(bench.tiers.values()) and len(bench.tiers) == 5
    assert len(cli._items(bench, "states")) == state_count
    requests, jobs = [], []

    def generate(request):
        requests.append(request)
        request.image_out.mkdir(parents=True, exist_ok=True)
        path = request.image_out / "test.png"
        path.write_bytes(bench.reference_image.read_bytes())
        return Response(images=[path], meta={"audit": {"verbatim": True}})

    backend = SimpleNamespace(run=generate)
    monkeypatch.setattr(tracks, "get_backend", lambda _: backend)
    monkeypatch.setattr(tracks, "run_jobs", lambda selected, *args, **kwargs: (jobs.extend(selected) or len(selected), 0))
    model = ModelSpec("image", "stub", "subject", "", frozenset({"image"}))
    args = SimpleNamespace(models="image", tiers="states", animals="default", reps=1,
                           run_dir=tmp_path, jobs=1, force=False)
    assert cli.cmd_imagegen(args, bench.root, bench, {"image": model}, {}) == 0
    assert len(jobs) == image_count and {j.base["animal"] for j in jobs} == {"cat", "frog"}
    for job in jobs:
        tier = bench.state_tiers[job.base["tier"]]
        result = job.fn()
        assert requests[-1].images == ([tier.reference_image] if tier.reference else [])
        assert requests[-1].prompt == tier.render(bench.animals[job.base["animal"]])
        assert job.base["state"] == tier.state
        write_json(job.out, {**job.base, **result})
    # The reference prompt does not leak which state should be extracted from the image.
    assert len({t.render(bench.animals["cat"]) for t in bench.state_tiers.values() if t.reference}) == 1
    monkeypatch.setattr(judge, "get_backend", lambda _: backend)
    grader = ModelSpec("grader", "stub", "other", "", frozenset({"text", "vision"}))
    assert judge.judge_jobs(bench, [grader], tmp_path, {"imagegen"}) == []
    assert len(requests) == image_count
    scores = scoring.aggregate(tmp_path, bench.trait_weights, bench=bench)
    assert scores["imagegen"] == {} and scores["leaderboards"]["imagegen"] == []
    assert all(s["overall"] is None for s in scores["samples"]["imagegen"])
    html = report.render(bench, "states", scores)
    reference = next(t.id for t in bench.state_tiers.values() if t.reference)
    assert "State outputs are unscored" in html and reference in html and "test.png" in html


def test_settings_identity_tracks_collection_changes_not_display_or_credentials(tmp_path):
    from dataclasses import replace
    from nwb.config import model_settings
    patch = tmp_path / "config/agent.yml"
    patch.parent.mkdir()
    patch.write_text("tools: false")
    spec = ModelSpec("a", "acp", "v", "m", frozenset({"text"}), {
        "command": ["agent", "--patch", "${NWB_ROOT}/config/agent.yml"],
        "effort": "high", "effort_option": "reasoning_effort", "env": {"TOKEN": "secret"}})
    settings, original = model_settings(spec, tmp_path)
    assert settings["config"] == {"reasoning_effort": "high"}
    assert settings["env_keys"] == ["NWB_ROOT", "TOKEN"] and "secret" not in str(settings)
    assert settings["command"][-1] == "${NWB_ROOT}/config/agent.yml"
    assert "config/agent.yml" in settings["files"]
    cosmetic = replace(spec, options={**spec.options, "price": {"input": 12}, "label": "A", "timeout": 1,
                                     "env": {"TOKEN": "new-secret"}})
    assert model_settings(cosmetic, tmp_path)[1] == original
    for changes in ({"effort": "low"}, {"config": {"mode": "default"}}, {"command": ["other"]}):
        assert model_settings(replace(spec, options={**spec.options, **changes}), tmp_path)[1] != original
    absolute = replace(spec, options={**spec.options, "command": ["agent", "--patch", str(patch)]})
    assert model_settings(absolute, tmp_path)[1] == original
    relocated = tmp_path / "another-machine"
    (relocated / "config").mkdir(parents=True)
    (relocated / "config/agent.yml").write_bytes(patch.read_bytes())
    assert model_settings(spec, relocated)[1] == original
    assert model_settings(replace(spec, options={**spec.options, "usage_command": "/usage"}), tmp_path)[1] != original
    patch.write_text("tools: true")
    assert model_settings(spec, tmp_path)[1] != original
    api = replace(spec, backend="openai", options={"base_url": "https://user:secret@api.example/v1"})
    assert model_settings(api, tmp_path)[0]["endpoint"] == "api.example"


@pytest.mark.parametrize("change", [{"model": "another-model"}, {"options": {"effort": "low"}}, {"prompt": "new question"}])
def test_resume_preserves_successes_after_model_effort_or_prompt_changes(tmp_path, change):
    from dataclasses import replace

    bench = load_bench(find_root())
    spec = ModelSpec("m", "codex", "v", "original-model", frozenset({"text"}), {"effort": "high"})
    item = next(i for i in bench.items if i.modality == "text")
    job = tracks.understanding_jobs(bench, [spec], [item], 1, tmp_path)[0]
    write_json(job.out, {**job.base, "answer": "saved answer"})
    assert is_done(job)
    if "prompt" in change:
        changed = tracks.understanding_jobs(bench, [spec], [replace(item, **change)], 1, tmp_path)[0]
    else:
        changed = tracks.understanding_jobs(bench, [replace(spec, **change)], [item], 1, tmp_path)[0]
    assert not is_done(changed)
    before = job.out.read_bytes()
    called = []
    changed.fn = lambda: called.append(True) or {"answer": "replacement"}
    untouched = Job(tmp_path / "new.json", "new sample", {"model": "m"}, lambda: called.append(True))
    with pytest.raises(ValueError, match="choose a new --run.*--force"):
        tracks.run_jobs([untouched, changed], 2, False, run_dir=tmp_path)
    assert called == [] and job.out.read_bytes() == before
    assert not untouched.out.exists() and not (tmp_path / "collection.jsonl").exists()
    assert tracks.run_jobs([changed], 1, True) == (1, 0)
    assert is_done(changed) and called == [True]


def test_collection_records_requests_and_keeps_no_ops_unchanged(tmp_path):
    import json
    from datetime import datetime
    from nwb.util import read_json

    def fail():
        raise RuntimeError("failure")

    jobs = [Job(tmp_path / f"{name}.json", name, {"model": "m", "settings_id": "0123456789abcdef"}, fn,
                settings={"backend": "test", "effort": "high"}, run_dir=tmp_path)
            for name, fn in [("ok", lambda: {"answer": "OK"}), ("error", fail)]]
    assert tracks.run_jobs(jobs, 2, False) == (1, 1)
    for job in jobs:
        rec = read_json(job.out)
        assert rec["settings"] == job.settings
        collected = rec["collected"]
        assert collected["nwb_version"] == "0.1.0" and collected["revision"]
        assert datetime.fromisoformat(collected["finished_at"]) >= datetime.fromisoformat(collected["started_at"])
    before = (tmp_path / "collection.jsonl").read_bytes()
    assert tracks.run_jobs(jobs[:1], 1, False) == (0, 0)
    assert tracks.run_jobs([], 1, False, run_dir=tmp_path) == (0, 0)
    assert (tmp_path / "collection.jsonl").read_bytes() == before
    log = [json.loads(line) for line in (tmp_path / "collection.jsonl").read_text().splitlines()]
    assert len(log) == 1 and log[0]["argv"] and log[0]["settings"]["m"]["effort"] == "high"
    assert is_done(jobs[0])
    jobs[0].base["settings_id"] = "changed"
    assert not is_done(jobs[0])


@pytest.mark.parametrize("command", [cli.cmd_understand, cli.cmd_imagegen, cli.cmd_judge])
def test_cli_empty_collection_invocations_leave_no_log(tmp_path, command):
    bench = load_bench(find_root())
    model = ModelSpec("m", "acp", "v", "m", frozenset({"text", "vision", "image"}), {"command": ["unused"]})
    args = SimpleNamespace(models="m", items=None, tiers=None, animals="default", reps=0,
                           run_dir=tmp_path, jobs=1, force=False, track="all", judges="m")
    assert command(args, bench.root, bench, {"m": model}, {}) == 0
    assert not (tmp_path / "collection.jsonl").exists()


def test_budget_stops_new_calls_and_counts_billed_failures(tmp_path):
    import json
    from nwb.backends import BackendError
    from nwb.util import read_json

    tok = {"input": 100_000, "output": 100_000}  # $1.10 at the price below

    def billed_failure():
        raise BackendError("output limit", meta={"tokens": tok})

    jobs = [Job(tmp_path / f"{i}.json", str(i), {"model": "m"}, fn, run_dir=tmp_path)
            for i, fn in enumerate([billed_failure] + [lambda: {"meta": {"tokens": tok}}] * 3)]
    budget = tracks.Budget(2.0, {"m": {"input": 1.0, "output": 10.0}})
    jobs[0].base.update(judge="m", model="subject")
    assert tracks.run_jobs(jobs, 1, False, budget=budget) == (1, 1)
    assert budget.skipped == 2 and round(budget.spent, 2) == 2.2 and not jobs[2].out.exists()
    assert read_json(jobs[0].out)["meta"]["tokens"] == tok  # the failed call keeps what it was billed
    logged = [json.loads(line) for line in (tmp_path / "failed_calls.jsonl").read_text().splitlines()]
    assert [(e["model"], e["sample"], e["meta"]["tokens"]) for e in logged] == [("m", "0.json", tok)]
    assert tracks.run_jobs(jobs[2:], 1, False, budget=budget) == (0, 0)


def test_budget_finishes_in_flight_calls_and_stops_on_missing_cost(tmp_path):
    from threading import Barrier

    started = Barrier(2, timeout=5)

    def call():
        started.wait()
        return {"meta": {"cost_usd_reported": 1}}

    jobs = [Job(tmp_path / f"{i}.json", str(i), {}, call) for i in range(3)]
    budget = tracks.Budget(1, {})
    assert tracks.run_jobs(jobs, 2, False, budget=budget) == (2, 0)
    assert budget.spent == 2 and budget.skipped == 1
    budget = tracks.Budget(1, {})
    budget.charge({"meta": {"tokens": {"output": 9}}})
    assert budget.exhausted() and budget.unpriced
