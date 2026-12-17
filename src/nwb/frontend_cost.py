"""Cost estimate printed before `nwb frontend collect` spends anything.

The estimate prices the token use of frontend samples already collected (saved results under
results/frontend/ and the run's own samples) at each selected model's list price (`price` in models.toml).
It uses the model's own history when it has enough of it, else every model's history for that kind. It
reports the median sample as "typical" and the 90th percentile as "high". Revisions count as if every page
needed one, so the sample count is an upper bound. Kinds without history (new kinds such as Blender 3D)
are listed as not estimated rather than guessed.
"""

import math
import re
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median

from nwb.config import ModelSpec
from nwb import frontend
from nwb.frontend import MEMORY, Corpus, is_memory, sample_stem, stage
from nwb.tracks import is_done
from nwb.scoring import token_cost
from nwb.util import read_json

OWN_HISTORY = 3  # samples of the model's own needed before they replace every model's history
SAMPLE = re.compile(r"(?P<kind>[a-z0-9-]+)__r\d+\.json$")


def history(root: Path, run_dir: Path) -> dict[str, list[dict]]:
    """Kind → successful samples with reported tokens: {"model", "tokens", "seconds"}."""
    out: dict[str, list[dict]] = defaultdict(list)
    seen = set()
    for base in [*sorted((root / "results" / "frontend").glob("*/frontend")), run_dir / "frontend"]:
        for path in sorted(base.glob("*/*/*__r*.json")):
            if not (m := SAMPLE.fullmatch(path.name)):
                continue
            try:
                record = read_json(path)
            except ValueError:
                continue
            if not isinstance(record, dict) or not isinstance(record.get("meta"), dict):
                continue
            tokens = record["meta"].get("tokens") or {}
            if "error" in record or not isinstance(tokens, dict) or not all(
                    isinstance(tokens.get(k), int) for k in ("input", "output")):
                continue
            identity = (base.parent.name, path.relative_to(base), record.get("collected", {}).get("started_at"))
            if identity in seen:
                continue
            seen.add(identity)
            out[m["kind"]].append({"model": record.get("model"), "tokens": tokens,
                                   "seconds": (record.get("meta") or {}).get("seconds")})
    return out


def plan(corpus: Corpus, models: list[ModelSpec], task_ids: list[str], kinds: list[str], reps: int,
         run_dir: Path, force: bool, *, input_mode: str = "frames") -> dict[tuple[str, str], int]:
    """Count potential calls. Only skip current jobs whose source will also be reused.

    Revisions depend on future renders, so always include them in the upper bound.
    """
    pending = {}
    for model in models:
        for kind in kinds:
            for task_id in ([MEMORY] if is_memory(kind) else task_ids):
                for rep in range(1, reps + 1):
                    path = sample_stem(run_dir, model.name, task_id, kind, rep).with_suffix(".json")
                    pending[path] = (model.name, kind)
    if not force:
        for number in (1, 2):
            existing = {kind for path, (_, kind) in pending.items() if stage(kind) == number and path.is_file()}
            if not existing:
                continue
            jobs, _ = frontend.collect_jobs(corpus, models, task_ids, sorted(existing), reps, run_dir,
                                            stage_no=number, input_mode=input_mode)
            for job in jobs:
                source = job.base.get("depends_on", {}).get("sample")
                if (not source or run_dir / source not in pending) and is_done(job):
                    pending.pop(job.out, None)
    return dict(Counter(pending.values()))


def price_for(model: ModelSpec) -> dict | None:
    price = model.options.get("price")
    if not isinstance(price, dict) or not {"input", "output"} <= price.keys():
        return None
    for key in ("input", "output", "cached_input", "cache_write"):
        if key in price and (type(price[key]) not in (int, float) or not math.isfinite(price[key]) or price[key] < 0):
            return None
    return price


def _quantile(values: list[float], q: float) -> float:
    ordered = sorted(values)
    pos = (len(ordered) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo)


def estimate(planned: dict[tuple[str, str], int], models: list[ModelSpec], hist: dict[str, list[dict]]) -> dict:
    """Per model: samples, typical and high USD (flagged when unpriced), seconds of model time, and the
    kinds that could not be estimated."""
    rows = {}
    for model in models:
        price = price_for(model)
        row = {"samples": 0, "typical": 0.0, "high": 0.0, "seconds": 0.0, "unpriced": not price,
               "unknown": []}
        for (name, kind), n in sorted(planned.items()):
            if name != model.name or not n:
                continue
            row["samples"] += n
            past = hist.get(kind, [])
            own = [h for h in past if h["model"] == model.name]
            basis = own if len(own) >= OWN_HISTORY else past
            if not basis:
                row["unknown"].append(kind)
                continue
            if price:
                costs = [c for h in basis if (c := token_cost(h["tokens"], price)) is not None]
                if costs:
                    row["typical"] += n * median(costs)
                    row["high"] += n * _quantile(costs, 0.9)
            secs = [h["seconds"] for h in basis if isinstance(h["seconds"], (int, float))]
            row["seconds"] += n * (median(secs) if secs else 0)
        rows[model.name] = row
    return rows


def report(rows: dict, jobs: int, max_cost: float | None) -> str:
    """The estimate as printed before collection."""
    lines = ["Estimated cost (list prices; revisions counted as if every page needed one):",
             f"  {'model':28} {'samples':>7} {'typical':>9} {'high':>9} {'model time':>11}"]
    dollars = lambda v: f"${v:,.2f}"
    total_typ = total_high = 0.0
    priced_all = True
    for name, row in rows.items():
        usd = (lambda v: "no price") if row["unpriced"] else dollars
        hours = row["seconds"] / 3600
        lines.append(f"  {name:28} {row['samples']:>7} {usd(row['typical']):>9} {usd(row['high']):>9} {hours:>9.1f} h")
        if row["unknown"]:
            lines.append(f"    not estimated, no history yet: {', '.join(row['unknown'])}")
        priced_all &= not row["unpriced"]
        total_typ += row["typical"]
        total_high += row["high"]
    if len(rows) > 1 and priced_all:
        lines.append(f"  {'total':28} {sum(r['samples'] for r in rows.values()):>7} "
                     f"{dollars(total_typ):>9} {dollars(total_high):>9}")
    if any(r["unknown"] for r in rows.values()):
        lines.append("Samples not estimated are left out of the dollar and time figures.")
    total_hours = sum(r["seconds"] for r in rows.values()) / 3600
    lines.append(f"Wall time is about {total_hours / max(1, jobs):.1f} h with --jobs {jobs}. "
                 "Failed calls are billed too and are not in this estimate.")
    if max_cost is not None:
        lines.append(f"Budget: no new call starts once ${max_cost:,.2f} is spent; calls already running finish.")
        if priced_all and total_typ > max_cost:
            lines.append("  The typical estimate is above the budget, so the run will likely stop partway.")
    else:
        lines.append("No budget set: pass --max-cost USD to stop before the spending gets out of hand.")
    return "\n".join(lines)
