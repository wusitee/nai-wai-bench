import io

import pytest

from nwb.frontend_metrics import compare

Image = pytest.importorskip("PIL.Image", reason="frontend scoring requires the optional data extra")


def _tile(x, width=96):
    image = Image.new("RGB", (width, 64), "white")
    image.paste("navy", (x, 16, x + 24, 48))
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


def test_still_rewards_aligned_detail_without_requiring_exact_pixels():
    reference = [_tile(8)]
    exact = compare(reference, reference)
    assert exact["motion"] is None and exact["score"] == 100
    assert 100 > compare(reference, [_tile(9)])["score"] > compare(reference, [_tile(60)])["score"]


def test_animation_needs_motion_in_the_right_direction_and_at_the_right_time():
    left, right = _tile(8), _tile(60)
    loop = [left, right]
    assert compare(loop, loop)["score"] == 100
    # Reversal has identical absolute changes, with the opposite sign everywhere.
    for wrong in ([right, left], [left, left]):
        result = compare(loop, wrong)
        assert result["motion"] == result["score"] == 0

    # Moving early still matches the return to the first frame across the loop boundary.
    early = compare([left, left, right], [left, right, right])
    assert 0 < early["motion"] < 100
    assert early["frames"][0] == early["frames"][2] == 100 > early["frames"][1]


def test_incomplete_or_invalid_evidence_cannot_be_scored():
    frame = _tile(8)
    for rendered in ([frame], [frame, b"broken"], [frame, _tile(8, width=95)]):
        with pytest.raises(ValueError):
            compare([frame, frame], rendered)


def test_withheld_poses_distinguish_interpolation_from_a_slideshow():
    from nwb.frontend_scoring import measure

    entry = {"task": "relay", "kind": "2d-s2", "status": "passed"}
    times = [0, 500, 1000, 1500]
    render = {"frames": [{"file": str(i), "t": t} for i, t in enumerate(times)]}
    loop = [_tile(x) for x in (8, 30, 60, 30)]

    def score(output):
        return measure(entry, {}, times, {500, 1500}, render, loop.__getitem__, lambda name: output[int(name)])

    exact = score(loop)
    assert exact["score"] == exact["withheld"] == 100
    held = score([loop[0], loop[0], loop[2], loop[2]])
    assert held["score"] == held["motion"] == 0 and held["withheld"] < 100
    render["frames"][1]["t"] = 600
    assert score(loop)["score"] is None


def test_default_panel_requires_matching_conditions_and_repetition_ids():
    from nwb.frontend_scoring import summarize

    def sample(task, value, mode="frames", rep=1):
        return {"task": task, "kind": "2d-s2", "model": "m", "rep": rep,
                "fidelity": {"input": mode, "settings_id": "s", "score": value, "appearance": None,
                             "motion": None, "withheld": None}}

    def panel(*samples):
        return [r["score"] for r in summarize(samples, "working")["rows"] if r["task"] == "default"]

    partial = [sample("001", 90), sample("009", 60)]
    assert panel(*partial, sample("007", 0), sample("relay", 100)) == [50]
    assert not panel(*partial, sample("007", 100, mode="gif"))
    assert not panel(*partial, sample("007", 100, rep=2))
    assert not panel(*partial, sample("007", None))
