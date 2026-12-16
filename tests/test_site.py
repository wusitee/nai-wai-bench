from html.parser import HTMLParser
import json
from pathlib import Path

import pytest

from nwb import CANARY, cli, report, scoring, site
from nwb.config import ModelSpec, find_root, load_bench, load_models
from nwb.lang import bi
from nwb.provenance import c2pa_summary
from nwb.util import write_json


def test_c2pa_summary_reads_declarations_and_ignores_missing_or_truncated_text(tmp_path):
    image = tmp_path / "image.png"
    generator = b'\x64name\x67ChatGPT\x67version\x69gpt-image'
    action = b'\x6bdescription\x78\x20Created by Google Generative AI.'
    image.write_bytes(b'PNG c2pa' + generator * 2 + action * 2)
    assert c2pa_summary(image) == {
        "generators": ["ChatGPT gpt-image"], "actions": ["Created by Google Generative AI."]}
    image.write_bytes(b'PNG c2pa\x64name\x67ChatGPT\x67version\x69short')
    assert c2pa_summary(image) == {"generators": ["ChatGPT"], "actions": []}
    image.write_bytes(b'PNG no credentials')
    assert c2pa_summary(image) is None


@pytest.mark.parametrize("resize, suite", [(False, "core"), (True, "core"), (False, "naihub-v1")])
def test_site_builds_portable_assets_and_shows_recorded_provenance(tmp_path, monkeypatch, resize, suite):
    bench = load_bench(find_root(), suite)
    models, _ = load_models(bench.root)
    model = models["chatgpt-image"]
    run = tmp_path / "run"
    image = run / "imagegen" / model.name / "name_zh" / "cat__r1.png"
    image.parent.mkdir(parents=True)
    image.write_bytes(bench.reference_image.read_bytes())
    relative = image.relative_to(run).as_posix()
    record = {
        "track": "imagegen", "model": model.name, "vendor": model.vendor,
        "suite": suite,
        "tier": "name_zh", "animal": "cat", "rep": 1, "prompt": bench.tiers["name_zh"].render(bench.animals["cat"]),
        "images": [relative], "meta": {"client": "codex-cli test", "model": "recorded-model", "seconds": 12.5,
        "c2pa": {"generators": ["ChatGPT gpt-image"], "actions": []}, "audit": {"verbatim": False}},
    }
    write_json(image.with_suffix(".json"), record)
    item = bench.items[0]
    answer = '<unsafe> & ' + 'Full answer. ' * 40
    write_json(run / "understanding" / model.name / "answer__r1.json", {
        "track": "understanding", "model": model.name, "vendor": model.vendor, "item": item.id,
        "suite": suite,
        "modality": item.modality, "lang": item.lang, "rep": 1, "prompt": item.prompt,
        "answer": answer,
    })
    if suite == "naihub-v1":
        # An effort alias is still the model that supplied the labels.
        write_json(run / "understanding/astra-review/answer__r1.json", {
            "track": "understanding", "model": "astra-review", "vendor": "openai", "item": item.id,
            "suite": suite, "modality": "vision", "lang": item.lang, "rep": 1, "prompt": item.prompt,
            "answer": json.dumps(item.answers)})
        models["astra-review"] = ModelSpec("astra-review", "codex", "openai", "gpt-6.3-astra", frozenset({"vision"}))
        # A text-only model answers only the no-image control of an image nobody saw; its card and reply
        # must still be shown.
        text_model, unseen = models["deepseek-v4-pro"], bench.items[2]
        write_json(run / "understanding" / text_model.name / "blind__r1.json", {
            "track": "understanding", "model": text_model.name, "vendor": text_model.vendor,
            "item": f"{unseen.id}.blind", "suite": suite, "modality": "text", "lang": unseen.lang, "rep": 1,
            "prompt": unseen.prompt, "answer": json.dumps({**unseen.answers, "note": "blind-only reply"})})
    state_item = bench.state_items[0]
    write_json(run / "understanding" / model.name / "states.angry__r1.json", {
        "track": "understanding", "model": model.name, "vendor": model.vendor, "item": state_item.id,
        "suite": suite,
        "modality": "vision", "lang": "en", "rep": 1, "prompt": state_item.prompt,
        "answer": json.dumps(state_item.answers)})
    state_tier = next(t for t in bench.state_tiers.values() if t.reference)
    write_json(run / "imagegen" / model.name / state_tier.id / "cat__r1.json", {
        **record, "tier": state_tier.id, "prompt": state_tier.render(bench.animals["cat"])})
    scores = scoring.aggregate(run, bench.trait_weights, bench=bench)
    out = tmp_path / "site"
    out.mkdir()
    unrelated = out / "keep.txt"
    unrelated.write_text("keep")
    monkeypatch.setattr(site.shutil, "which", lambda _: "magick" if resize else None)
    if resize:
        run_command = site.subprocess.run

        def convert(command, **kwargs):
            if command[0] != "magick":
                return run_command(command, **kwargs)
            assert kwargs == {"check": True}
            Path(command[-1]).write_bytes(Path(command[1]).read_bytes())
        monkeypatch.setattr(site.subprocess, "run", convert)
    index = site.build(bench, models, run, scores, out, repo_url="https://example.com/repo", suite_tabs=True, bundle_url="https://example.com/results.zip")
    html = index.read_text()
    assert CANARY in html and "nai-wai-bench 0.1.0" in html
    assert "https://example.com/results.zip" in html and "Download raw results" in html
    assert "Efficiency" in html and "Stale judgments ignored" not in html  # shown only when some were ignored
    assert "Run time" in html and "Total client time" in html and "25.0 s" in html
    assert "0.1.0 " + bi("首个版本", "First release") in html and "Release 0.1.0 results:" in html
    assert "<div class=lang" in html and f"data-titleen='{site.SUITE_TEXT[suite]['name'][1]} · 奶蛙bench'" in html
    assert "models whose intervals largely overlap are not clearly ordered" in html
    assert model.label in html and "codex-cli test" in html and "recorded-model" in html
    assert "ChatGPT gpt-image" in html and "Prompt changed" in html
    assert answer.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;') in html
    assert unrelated.read_text() == "keep"
    ranking_name = site.SUITE_TEXT[suite]["name"][1] + " ranking"
    assert "Experimental · image generation" in html and "Image generation ranking" in html
    assert html.index(ranking_name) < html.index("Experimental · image generation")
    assert "incomplete" in html and "0/30" in html
    assert "Optional state transfer · unscored" in html and f"Source: {state_item.state}" in html
    assert "Optional state extraction · answer-keyed" in html
    if suite == "naihub-v1":
        # Answer-keyed images appear as casebook cards; the annotator is flagged; tabs follow the published layout.
        assert "all seven fields" in html and "Family macro" in html and f"id='case-{item.id.split('.')[1]}'" in html
        ranking = html.split("<table class=ranking>", 1)[1].split("</table>", 1)[0]
        assert bi("评审", "Judges") not in ranking
        assert "gpt-6.3-astra, gpt-6-astra" in html and "Human validation is pending" in html
        assert "Key annotator" in ranking and "href='../meme-id/'" in html and "blind-only reply" in html
        assert f"id='case-{unseen.id.split('.')[1]}'" in html
    else:
        assert "Answer-key diagnostics" not in html and "href='../visual-detail/'" in html and "href='../'" in html
    local_report = report.render(bench, "test", scores)
    assert "Run time" in local_report and "25.0 s" in local_report
    assert "Image generation ranking" in local_report and "Visual understanding ranking" in local_report
    assert "incomplete" in local_report and "&lt;unsafe&gt;" in local_report
    assert "Optional state extraction · answer-keyed" in local_report and "State outputs are unscored" in local_report
    if suite == "core":
        assert "Answer-key diagnostics" not in local_report

    class Assets(HTMLParser):
        def handle_starttag(self, tag, attrs):
            attrs = dict(attrs)
            if tag == "img":
                assert (out / attrs["src"]).is_file()
    Assets().feed(html)
    suffix = ".jpg" if resize else ".png"
    assert (out / f"images/{model.name}/name_zh/cat__r1{suffix}").is_file()


def test_export_is_deterministic_sanitized_and_rescorable(tmp_path, capsys):
    import hashlib
    import zipfile
    from types import SimpleNamespace
    from nwb.judge import understanding_prompt

    bench = load_bench(find_root())
    models, _ = load_models(bench.root)
    run = tmp_path / "release-run"
    item = next(i for i in bench.items if i.id == "recognize_zh")
    target = "understanding/m/answer.json"
    answer = "A " + str(Path.home() / "private")
    write_json(run / target, {"track": "understanding", "model": "m", "vendor": "v", "item": item.id,
                            "modality": "vision", "lang": "zh", "rep": 1, "prompt": item.prompt,
                            "answer": answer, "meta": {"path": str(Path.home() / "private")}})
    write_json(run / "judgments/j/answer.json", {
        "judge": "j", "judge_vendor": "other", "target": target,
        "target_mtime": (run / target).stat().st_mtime,
        "judge_prompt": hashlib.sha256(understanding_prompt(bench, item, answer).encode()).hexdigest()[:16],
        "judge_images": [str(p) for p in item.images], "scores": {c: 2 for c in item.checklist},
        "hallucinations": [], "rationale": ""})
    stale = json.loads((run / "judgments/j/answer.json").read_text())
    write_json(run / "judgments/stale/answer.json", {**stale, "judge": "stale", "target_sha256": "old-content"})
    write_json(run / "judgments/old_prompt/answer.json", {**stale, "judge": "old_prompt", "judge_prompt": "old-rubric"})
    image = run / "imagegen/m/reference/image.png"
    image.parent.mkdir(parents=True)
    image.write_bytes(b"image bytes")
    (run / "report.html").write_text("excluded")
    (run / "secrets.log").write_text("excluded")
    (run / "collection.jsonl").write_text(json.dumps({"path": str(Path.home() / "private")}) + "\n")
    args = SimpleNamespace(run_dir=run, out=str(tmp_path / "bundles"), judges=None)
    assert cli.cmd_export(args, bench.root, bench, models, {}) == 0
    archive = next((tmp_path / "bundles").glob("*.zip"))
    original = archive.read_bytes()
    assert cli.cmd_export(args, bench.root, bench, models, {}) == 0
    assert archive.read_bytes() == original
    with zipfile.ZipFile(archive) as bundle:
        assert bundle.namelist() == sorted(bundle.namelist())
        assert set(bundle.namelist()) == {target, "judgments/j/answer.json", "judgments/stale/answer.json",
                                         "judgments/old_prompt/answer.json", "imagegen/m/reference/image.png",
                                         "scores.json", "collection.jsonl", "BUNDLE-README.md"}
        assert CANARY in bundle.read("BUNDLE-README.md").decode()
        assert str(Path.home()) not in bundle.read(target).decode()
        assert json.loads(bundle.read(target))["meta"]["path"] == "~/private"
        assert json.loads(bundle.read("collection.jsonl"))["path"] == "~/private"
        restored = tmp_path / "restored"
        bundle.extractall(restored)
    rescored = scoring.aggregate(restored, bench.trait_weights, bench=bench)
    assert rescored["stale_judgments"] == {"total": 2, "reasons": {"target changed": 1, "judge prompt changed": 1}}
    assert rescored["understanding"]["m"]["vision"] == 100
    assert cli.build_parser().parse_args(["site", "--bundle-url", "https://example.com/b.zip"]).bundle_url
    with pytest.raises(SystemExit) as stopped:
        cli.main(["--version"])
    assert stopped.value.code == 0 and "nwb 0.1.0" in capsys.readouterr().out


def test_ranking_discloses_intervals_conditions_and_display_judges():
    row = {"model": "m", "rank": 1, "score": 87.5, "score_interval": [70.8, 100], "rank_range": [1, 5],
           "status": "complete", "settings_status": "settings unrecorded", "completed": 24, "required": 24,
           "repetitions": 1, "judges": {"judge-id": 17}}
    html = site._ranking([row], lambda m: "Model (high)", {}, lambda j: "Judge Label")
    assert "87.5 [70.8–100.0]" in html and ">1–5</td>" in html
    assert "class=interval style='left:70.800%;width:29.200%'" in html
    assert "Model<span class=muted> (high)</span>" in html
    assert bi("评审", "Judges") + ": Judge Label ×17" in html and "judge-id" not in html
    assert "<span class=status>settings unrecorded</span>" in html
    mixed = {**row, "rank": None, "score": None, "status": "mixed conditions", "diagnostic_score": 87.5,
             "conditions": ["effort: high, low", "alternate route: <API>"]}
    html = site._ranking([mixed], lambda m: m, {}, lambda j: j)
    assert "class='status mixed'" in html and "title='effort: high, low; alternate route: &lt;API&gt;" in html


def test_site_css_has_no_heavy_compositor_filters_and_curves_enforce_equal_workload_and_verification(tmp_path, monkeypatch):
    import hashlib
    from nwb import bill_site, bundle, curves_site, frontend_site
    all_css = site.CSS + site.FUN_CSS + curves_site.CSS + frontend_site.CSS + bill_site.CSS
    assert "feTurbulence" not in all_css
    assert "backdrop-filter" not in all_css
    assert "@keyframes" not in all_css
    assert "content-visibility:auto" in site.CSS
    assert ".nores[hidden],.quiz-res[hidden]{display:none}" in site.FUN_CSS
    models, _ = load_models(find_root())

    def vu_entry(tasks, out_tok, in_tok, cost, *, out_count=None, in_count=None, cost_tasks=None):
        return {
            "tasks": tasks,
            "token_counts": {"input": tasks if in_count is None else in_count,
                             "output": tasks if out_count is None else out_count},
            "token_totals": {"input": in_tok, "output": out_tok},
            "cost_tasks": tasks if cost_tasks is None else cost_tasks,
            "estimated_cost_usd": cost,
        }

    # Test 1-pass normalization (3-rep vs 1-rep), partial telemetry rejection, incomplete-panel rejection
    # (13 calls over an incomplete panel), unknown-effort exclusion, and effort-order curves.
    suites = {
        "core": (None, {"labels": {"m-min": "Foo (minimal)", "m-high": "Foo (high)", "m-def": "Foo",
                                   "m-partial": "Bar (high)", "m-incomp": "Baz (high)"},
                        "judges": ["opus-5.5"],
                        "leaderboards": {"visual_understanding": [
                            {"model": "m-min", "status": "complete", "score": 50.0},
                            {"model": "m-high", "status": "complete", "score": 32.0},
                            {"model": "m-def", "status": "complete", "score": 40.0},
                            {"model": "m-partial", "status": "complete", "score": 30.0},
                            {"model": "m-incomp", "status": "incomplete", "score": None},
                        ]},
                        "efficiency": {"visual_understanding": {
                            "m-min": vu_entry(13, 26000, 13000, 0.26),
                            "m-high": vu_entry(13, 13000, 13000, 0.13),
                            "m-def": vu_entry(13, 15000, 13000, 0.15),
                            "m-partial": vu_entry(13, 10000, 10000, None, out_count=12, in_count=12, cost_tasks=12),
                            "m-incomp": vu_entry(13, 20000, 13000, 0.20)}}}),
        "naihub-v1": (None, {"labels": {"m-min": "Foo (minimal)", "m-high": "Foo (high)", "m-def": "Foo",
                                        "m-partial": "Bar (high)", "m-incomp": "Baz (high)"},
                             "judges": [],
                             "leaderboards": {"visual_understanding": [
                                 {"model": "m-min", "status": "complete", "score": 86.0},
                                 {"model": "m-high", "status": "complete", "score": 74.0},
                                 {"model": "m-def", "status": "complete", "score": 80.0},
                                 {"model": "m-partial", "status": "complete", "score": 67.5},
                                 {"model": "m-incomp", "status": "complete", "score": 80.0},
                             ]},
                             "efficiency": {"visual_understanding": {
                                 "m-min": vu_entry(72, 144000, 72000, 1.44),   # 3 reps -> 48k / $0.48 per pass
                                 "m-high": vu_entry(24, 24000, 24000, 0.24),   # 1 rep  -> 24k / $0.24 per pass
                                 "m-def": vu_entry(24, 20000, 20000, 0.20),
                                 "m-partial": vu_entry(24, 20000, 20000, 0.20),
                                 "m-incomp": vu_entry(24, 20000, 20000, 0.20)}}}),
    }
    index = {"weights": {"core": 1, "naihub-v1": 2}, "rows": [
        {"model": "m-min", "rank": 1, "score": 74.0, "components": {"core": {"score": 50.0}, "naihub-v1": {"score": 86.0}}},
        {"model": "m-def", "rank": 2, "score": 66.7, "components": {"core": {"score": 40.0}, "naihub-v1": {"score": 80.0}}},
        {"model": "m-high", "rank": 3, "score": 60.0, "components": {"core": {"score": 32.0}, "naihub-v1": {"score": 74.0}}},
        {"model": "m-partial", "rank": 4, "score": 55.0, "components": {"core": {"score": 30.0}, "naihub-v1": {"score": 67.5}}},
    ]}
    out = curves_site.collect_points(suites, index, models, root=None)
    by_id = {m["id"]: m for m in out["models"]}
    assert by_id["m-min"]["out"] == pytest.approx(26000 + 48000)
    assert by_id["m-min"]["cost"] == pytest.approx(0.26 + 0.48)
    assert by_id["m-high"]["out"] == pytest.approx(13000 + 24000)
    assert by_id["m-partial"]["out"] is None and by_id["m-partial"]["cost"] is None
    assert curves_site._panel_metrics(suites["core"][1], "m-incomp", None, 13) == (None, None, None)
    # Unknown/default effort is excluded from connecting curves, and known efforts connect in effort order.
    assert len(out["curves"]) == 1 and out["curves"][0]["ids"] == ["m-min", "m-high"]
    sec = curves_site.section(suites, index, models, root=None)
    assert "id=curves" in sec and "nwbTokChart" in sec and "nwbCostChart" in sec and "37" in sec

    # Test archive discovery under root: accepts verified registered matching pair, rejects unregistered /
    # wrong suite / stale / recomputed-stale / wrong judge / mismatched settings / tampered input or scores.
    from types import SimpleNamespace
    from nwb import scoring
    from nwb.config import ModelSpec

    models["m-ok"] = ModelSpec("m-ok", "acp", "google", "demo-model", frozenset({"vision"}), {"effort": "low", "label": "Demo (low)"})
    models["m-stale-recomp"] = ModelSpec("m-stale-recomp", "acp", "google", "demo-model", frozenset({"vision"}), {"effort": "low"})

    def write_snap(suite_name, dirname, model_id, *, snap_suite=None, stale=0, judges=None,
                   effort="low", settings_id=None, tamper=False, tamper_scores=False):
        d = tmp_path / "results" / suite_name / dirname
        rec_path = d / "understanding" / model_id / "item__r1.json"
        write_json(rec_path, {"track": "understanding", "suite": suite_name, "model": model_id,
                              "settings_id": settings_id or f"sid-{model_id}-{effort}",
                              "settings": {"backend": "acp", "model": "demo-model", "effort": effort}})
        n = 13 if suite_name == "core" else 24
        sc_path = d / "scores.json"
        write_json(sc_path, {
            "suite": suite_name, "judges": judges if judges is not None else (["opus-5.5"] if suite_name == "core" else []),
            "stale_judgments": {"total": stale},
            "labels": {model_id: f"Demo ({effort})"},
            "leaderboards": {"visual_understanding": [{"model": model_id, "status": "complete", "score": 70.0}]},
            "efficiency": {"visual_understanding": {model_id: vu_entry(n, n * 1000, n * 500, n * 0.01)}},
        })
        sc_sha = "0" * 64 if tamper_scores else hashlib.sha256(sc_path.read_bytes()).hexdigest()
        write_json(d / "snapshot.json", {"suite": snap_suite or suite_name,
                                         "input_sha256": "bad" if tamper else "ok",
                                         "files": {"scores.json": sc_sha}})

    write_snap("core", "a-good", "m-ok", effort="low")
    write_snap("naihub-v1", "a-good", "m-ok", effort="low")
    write_snap("core", "a2-unreg", "m-unreg", effort="low")
    write_snap("naihub-v1", "a2-unreg", "m-unreg", effort="low")
    write_snap("core", "a3-recomp-stale", "m-stale-recomp", effort="low")
    write_snap("naihub-v1", "a3-recomp-stale", "m-stale-recomp", effort="low")
    write_snap("core", "b-wrong-suite", "m-bad-suite", snap_suite="naihub-v1")
    write_snap("naihub-v1", "b-wrong-suite", "m-bad-suite")
    write_snap("core", "c-stale", "m-stale", stale=1)
    write_snap("naihub-v1", "c-stale", "m-stale")
    write_snap("core", "d-wrong-judge", "m-judge", judges=["other-judge"])
    write_snap("naihub-v1", "d-wrong-judge", "m-judge")
    write_snap("core", "e-mismatch", "m-mismatch", effort="low", settings_id="sid-a")
    write_snap("naihub-v1", "e-mismatch", "m-mismatch", effort="low", settings_id="sid-b")
    write_snap("core", "f-tamper", "m-tamper", tamper=True)
    write_snap("naihub-v1", "f-tamper", "m-tamper")
    write_snap("core", "g-tamper-scores", "m-tamper-scores", tamper_scores=True)
    write_snap("naihub-v1", "g-tamper-scores", "m-tamper-scores")

    monkeypatch.setattr(bundle, "input_digest", lambda d, bench: "ok")
    def fake_aggregate(d, weights, judges, bench=None):
        sc = json.loads((d / "scores.json").read_text())
        if d.name == "a3-recomp-stale":
            sc = {**sc, "stale_judgments": {"total": 1, "reasons": {"prompt": 1}}}
        return sc
    monkeypatch.setattr(scoring, "aggregate", fake_aggregate)
    fake_bench = SimpleNamespace(trait_weights={})
    suites_with_bench = {
        "core": (fake_bench, suites["core"][1]),
        "naihub-v1": (fake_bench, suites["naihub-v1"][1]),
    }
    monkeypatch.setattr(curves_site, "_panel_size", lambda name, b: 13 if name == "core" else 24)
    out_root = curves_site.collect_points(suites_with_bench, index, models, root=tmp_path)
    extra_ids = {m["id"] for m in out_root["models"] if not m["release"]}
    assert extra_ids == {"m-ok"}
