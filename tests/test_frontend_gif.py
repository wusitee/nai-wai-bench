import base64
import hashlib
import io
import json

import pytest

from nwb import cli, frontend
from nwb.config import ModelSpec, find_root
from nwb.util import read_json


def test_gif_collection_preserves_still_and_sends_one_animated_input(tmp_path, monkeypatch):
    root = find_root()
    task = frontend.load_corpus(root).task("001")
    spec = ModelSpec("model", "openai", "vendor", "test", frozenset({"vision"}),
                     {"base_url": "https://example.test", "api_key_env": "TEST_KEY"})
    calls = []

    def send(request, timeout):
        calls.append(json.loads(request.data)["messages"][-1]["content"])
        return io.BytesIO(b'{"choices":[{"message":{"content":"```html\\n<html></html>\\n```"}}]}')

    monkeypatch.setenv("TEST_KEY", "test")
    monkeypatch.setattr("nwb.backends.openai_compat.urllib.request.urlopen", send)

    def collect(*extra):
        args = cli.build_parser().parse_args(["frontend", "collect", "--run", str(tmp_path),
                                              "--models", spec.name, "--tasks", task.id, *extra])
        return cli.cmd_frontend(args, root, {spec.name: spec}, {})

    assert collect("--kinds", "2d-s1,2d-s2", "--input", "gif") == 0
    still, animated = calls
    assert still[1]["image_url"]["url"].startswith("data:image/png;base64,")
    prompt, attachment = animated
    assert "animated GIF" in prompt["text"] and "1400 ms" in prompt["text"]
    prefix, encoded = attachment["image_url"]["url"].split(",")
    assert prefix == "data:image/gif;base64" and base64.b64decode(encoded) == task.gif.read_bytes()
    record = read_json(frontend.sample_stem(tmp_path, spec.name, task.id, "2d-s2", 1).with_suffix(".json"))
    assert record["input_mode"] == record["settings"]["input_mode"] == "gif"
    assert record["input_sha256"] == hashlib.sha256(task.gif.read_bytes()).hexdigest()

    # Default frame mode can reuse the identical still but never a GIF-based animation or its feedback.
    assert collect("--kinds", "2d-s1") == 0
    with pytest.raises(ValueError, match="different collection inputs"):
        collect("--kinds", "2d-s2")
    with pytest.raises(ValueError, match="used --input gif"):
        frontend.collect_jobs(frontend.load_corpus(root), [spec], [task.id], ["2d-s3"], 1, tmp_path, stage_no=3)
    assert len(calls) == 2


def test_relay_keeps_intermediate_frames_out_of_both_input_modes_and_feedback(tmp_path):
    Image = pytest.importorskip("PIL.Image")
    corpus = frontend.load_corpus(find_root())
    task = corpus.task("relay")
    visible = frontend.subject_images(task, "2d-s2")
    [gif] = frontend.subject_images(task, "2d-s2", input_mode="gif")
    with Image.open(gif) as loop:
        assert loop.n_frames == len(visible) == 18
        for i, path in enumerate(visible):
            loop.seek(i)
            assert loop.info["duration"] == 1000
            with Image.open(path) as frame:
                assert loop.convert("RGB").tobytes() == frame.convert("RGB").tobytes()
    render = {"frames": [{"t": t, "file": f"{t}.png"} for t in range(0, 18000, 500)]}
    for mode, refs in (("frames", visible), ("gif", [gif])):
        images, description = frontend.revision_inputs(task, "2d-s3", tmp_path, render, input_mode=mode)
        assert images == refs + [tmp_path / f"{t}.png" for t in range(0, 18000, 1000)]
        prompt = frontend.subject_prompt(corpus, task, "2d-s3", input_mode=mode,
                                         revision={"page": None, "gates": [], "images": description})
        assert "withheld" in prompt and "17000 ms" in prompt and "17500 ms" not in prompt
