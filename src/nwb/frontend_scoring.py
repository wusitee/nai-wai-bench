"""Measure frontend reference fidelity without executing submissions or calling a judge."""

import json
from collections import defaultdict
from collections.abc import Callable
from statistics import mean

from nwb.frontend import MEMORY, is_animated
from nwb.frontend_metrics import compare

METRIC = "render-fidelity-v1"
DEFAULT_PANEL = ("001", "007", "009")


def measure(entry: dict, record: dict, timeline: list[int], held_out: set[int], render: dict | None,
            reference: Callable[[int], bytes], output: Callable[[str], bytes]) -> dict:
    """Read only timestamp-matched reference-camera stills. Gate failures cannot earn credit."""
    mode = record.get("input_mode", "frames")
    if mode not in ("frames", "gif") or not isinstance(record.get("settings_id"), (str, type(None))):
        raise ValueError(f"invalid collection settings in {entry['sample']}")
    result = {"input": mode, "settings_id": record.get("settings_id"), "score": None,
              "appearance": None, "motion": None, "withheld": None, "frames": []}
    if entry["task"] == MEMORY or entry["status"] == "unrendered":
        return result
    if entry["status"] == "gate failed":
        return {**result, "score": 0.0}

    expected = timeline if is_animated(entry["kind"]) else timeline[:1]
    frames = render.get("frames", []) if render else []
    if (not expected or expected[0] != 0 or expected != sorted(set(expected))
            or (is_animated(entry["kind"]) and len(expected) < 2)
            or [f.get("t") for f in frames] != expected or any(not f.get("file") for f in frames)
            or len({f["file"] for f in frames}) != len(frames)):
        return {**result, "reason": "missing or mismatched frames"}
    if held_out and (len(timeline) % 2 or held_out != set(timeline[1::2])):
        raise ValueError("withheld frames must alternate with visible anchors")
    scores = compare([reference(i) for i in range(len(frames))], [output(f["file"]) for f in frames],
                     interleaved=bool(held_out))
    withheld = [v for t, v in zip(expected, scores["frames"]) if t in held_out]
    return {**result, **scores, "withheld": mean(withheld) if withheld else None}


def _means(values) -> dict:
    result = {}
    for field in ("appearance", "motion", "withheld", "score"):
        scores = [v[field] for v in values]
        result[field] = mean(scores) if None not in scores else None
    return result


def summarize(samples: list[dict], source: str) -> dict:
    """Keep conditions and stages separate. Only average the fixed trio with balanced repetitions."""
    groups = defaultdict(list)
    for s in samples:
        if s["task"] == MEMORY:
            continue
        quality = s["fidelity"]
        groups[s["model"], s["kind"], quality["input"], quality["settings_id"]].append(s)

    rows = []
    for (model, kind, mode, settings), group in groups.items():
        cells = defaultdict(dict)
        for s in group:
            cells[s["task"]][s["rep"]] = s["fidelity"]
        base = {"model": model, "kind": kind, "input": mode, "settings_id": settings}
        tasks = {task: _means(reps.values()) for task, reps in sorted(cells.items())}
        for task, metrics in tasks.items():
            rows.append({**base, "task": task, "reps": len(cells[task]), **metrics})
        panel = [tasks[t] for t in DEFAULT_PANEL if t in tasks and tasks[t]["score"] is not None]
        if settings and len(panel) == len(DEFAULT_PANEL):
            reps = cells[DEFAULT_PANEL[0]].keys()
            if all(cells[t].keys() == reps for t in DEFAULT_PANEL):
                rows.append({**base, "task": "default", "reps": len(reps), **_means(panel)})
    return {"metric": METRIC, "source": source, "panel": list(DEFAULT_PANEL), "rows": rows}


def snapshot_scores(files: dict[str, bytes], summary: dict) -> dict:
    """Recompute from the verified media, never from numbers supplied by a snapshot."""
    samples = []
    for entry in summary["samples"]:
        path = entry["sample"]
        stem = path.removesuffix(".json")
        record = json.loads(files[path])
        task = summary["tasks"][entry["task"]]
        frames = task["frames"]
        render = json.loads(files[f"{stem}/render.json"]) if f"{stem}/render.json" in files else None
        quality = measure(entry, record, [f["t"] for f in frames], {f["t"] for f in frames if f.get("withheld")},
                          render, lambda i: files[f"reference/{entry['task']}/{frames[i]['file']}"],
                          lambda name: files[f"{stem}/{name}"])
        samples.append({**entry, "fidelity": quality})
    return {**summary, "samples": samples, "fidelity": summarize(samples, "snapshot")}


def text_table(summary: dict) -> str:
    fidelity = summary["fidelity"]
    lines = [f"{fidelity['metric']} · {fidelity['source']} · default = {', '.join(fidelity['panel'])}",
             f"{'Model':28} {'Settings':16} {'Kind':11} {'Input':7} {'Task':8} {'Reps':>4}  Appearance  Motion  Withheld   Score"]
    for row in fidelity["rows"]:
        metrics = [row[key] for key in ("appearance", "motion", "withheld", "score")]
        lines.append(f"{row['model']:28} {row['settings_id'] or '–':16} {row['kind']:11} "
                     f"{row['input']:7} {row['task']:8} {row['reps']:>4}"
                     + "    " + "  ".join(f"{v:6.1f}" if v is not None else "     –" for v in metrics))
    return "\n".join(lines)
