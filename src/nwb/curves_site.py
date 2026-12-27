"""Interactive Performance vs Output Tokens & API Cost scatter charts for the NaiWai Index overview page.

Normalizes every model configuration to a 1-pass mean across the 37 ranked visual tasks (13 Meme ID +
24 Visual detail) so runs with different repetition counts or extra diagnostic tasks compare on equal
workloads. Extra effort sweeps under results/ are included only when their snapshot digest, suite
identity, judge pool, and model settings verify cleanly. Zero external dependencies: works offline."""

from html import escape as e
import hashlib
import json
import re
from pathlib import Path

from nwb import bundle, scoring
from nwb.config import ModelSpec
from nwb.lang import bi
from nwb.scoring import token_cost
from nwb.util import read_json

EFFORT_ORDER = {"off": 0, "none": 0, "minimal": 1, "low": 2, "medium": 3, "high": 4, "xhigh": 5, "max": 6, "ultra": 7}
_EFFORT_RE = re.compile(r" \((none|off|minimal|low|medium|high|xhigh|max|ultra)\)$")
_DEFAULT_PANEL_SIZE = {"core": 13, "naihub-v1": 24}

CSS = """
.curves-bar{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:10px 14px;margin:14px 0 12px}
.curves-pills{display:flex;flex-wrap:wrap;gap:6px}
.cpill{appearance:none;border:1px solid var(--line-2);background:var(--card);color:var(--ink2);font:600 12px/1.2 var(--sans);
padding:6px 12px;border-radius:999px;cursor:pointer;transition:border-color .12s,color .12s,background .12s}
.cpill:hover{color:var(--fg);border-color:var(--fg)}
.cpill.active{background:var(--fg);color:var(--band);border-color:var(--fg)}
.curves-legend{display:flex;flex-wrap:wrap;gap:8px 14px;font:11.5px var(--mono);color:var(--muted)}
.curves-legend span{display:inline-flex;align-items:center;gap:5px}
.curves-legend i{display:inline-block;flex:none}
.c-dot{width:9px;height:9px;border-radius:50%}
.c-line{width:14px;height:3px;border-radius:2px}
.curves-grid{display:grid;grid-template-columns:1fr;gap:16px}
.curve-card{background:var(--card);border:1px solid var(--line-2);border-radius:12px;padding:16px 18px;min-width:0}
.curve-head{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:baseline;gap:4px 12px;margin-bottom:8px}
.curve-head h3{margin:0;font:600 19px var(--serif)}
.curve-svg{display:block;width:100%;height:auto;overflow:visible}
.curve-svg .grid{stroke:rgba(84,58,18,.12);stroke-width:1;stroke-dasharray:2 3}
.curve-svg .axis{stroke:rgba(42,33,28,.4);stroke-width:1.2}
.curve-svg .tick{fill:var(--muted);font:10.5px var(--mono)}
.curve-svg .ax-t{fill:var(--muted);font:600 11px var(--sans)}
.curve-svg .pareto{fill:none;stroke:rgba(42,33,28,.5);stroke-width:1.4;stroke-dasharray:5 4}
.curve-svg .leader{stroke:rgba(42,33,28,.3);stroke-width:.9;pointer-events:none}
.curve-svg .plab{font:600 10.5px var(--sans);paint-order:stroke;stroke:#fffdf7;stroke-width:3.5px;stroke-linejoin:round;pointer-events:none}
.curve-svg .plab.gem{font-weight:700}
.curve-svg .plab.dim{opacity:.18}
.studio{position:sticky;top:51px;z-index:15;margin:28px calc(50% - 50vw) 0;padding:9px max(20px,calc(50vw - 600px));background:rgba(251,245,230,.97);
border-bottom:1.5px solid var(--fg);border-top:1px solid var(--line-2)}
.st-row{display:flex;flex-wrap:wrap;align-items:center;gap:8px 14px}
.st-group{display:flex;flex-wrap:wrap;align-items:center;gap:5px}.st-k{font:600 11px var(--mono);color:var(--muted);margin-right:2px}
.st-btn,.st-pick,.vchip,.pk-only{appearance:none;border:1px solid var(--line-2);background:var(--card);color:var(--ink2);font:600 12px/1.2 var(--sans);
padding:5px 11px;border-radius:999px;cursor:pointer;transition:border-color .12s,color .12s,background .12s}
.st-btn:hover,.vchip:hover,.pk-only:hover{color:var(--fg);border-color:var(--fg)}.st-btn.on{background:var(--fg);color:var(--band);border-color:var(--fg)}
.st-pick{background:var(--fg);color:var(--band);border-color:var(--fg);padding:6px 13px}.st-pick b{font:700 12px var(--mono)}
.st-vendors{display:flex;flex-wrap:wrap;gap:5px}
.vchip{display:inline-flex;align-items:center;gap:6px;opacity:.55}.vchip i{width:9px;height:9px;border-radius:50%;background:var(--vc)}
.vchip small{font:500 10.5px var(--mono);color:var(--muted)}.vchip.on{opacity:1;border-color:var(--vc);box-shadow:inset 0 0 0 1px var(--vc)}
.vchip.part{opacity:1;border-style:dashed;border-color:var(--vc)}
.st-legend{display:flex;flex-wrap:wrap;gap:4px 12px;font:11.5px var(--sans);color:var(--ink2);max-height:42px;overflow:auto}.st-legend:not(:empty){margin-top:7px}
.st-legend .lg{display:inline-flex;align-items:center;gap:5px;cursor:default}.st-legend i{width:12px;height:4px;border-radius:2px}
.st-legend .lg-k{font:600 11px var(--mono);color:var(--muted)}
.st-panel{position:absolute;left:max(20px,calc(50vw - 600px));top:calc(100% + 6px);width:min(560px,calc(100vw - 40px));max-height:min(70vh,560px);overflow:auto;
background:var(--card);border:1.5px solid var(--fg);border-radius:14px;box-shadow:5px 5px 0 var(--fg);padding:12px 14px}
.st-panel input{width:100%;box-sizing:border-box;background:var(--bg);border:1px solid var(--line-2);border-radius:999px;padding:7px 13px;font:13px var(--sans);color:var(--fg)}
.st-tip{font-size:12px;color:var(--muted);margin:8px 2px}
.pk-g{margin-top:10px}.pk-h{display:flex;align-items:center;gap:7px;font:700 12.5px var(--sans);padding:4px 2px;border-bottom:1px solid var(--line)}
.pk-h i,.pk-r i{width:9px;height:9px;border-radius:50%;flex:none}.pk-h .pk-only{margin-left:auto}
.pk-r{display:flex;align-items:center;gap:8px;padding:4px 4px;border-radius:8px;font-size:13px;cursor:pointer}.pk-r:hover{background:rgba(242,199,68,.18)}
.pk-n{flex:1;min-width:0;overflow:hidden;white-space:nowrap;text-overflow:ellipsis}.pk-t{font:11px var(--mono);color:var(--muted)}
.pk-r b{font:600 12px var(--mono);min-width:34px;text-align:right}.pk-only{padding:2px 8px;font-size:11px}
.rank-card .rc-head{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:8px 14px}
.rank-svg{display:block;width:100%;min-width:760px;height:auto}
.rank-svg .bn{font:11.5px var(--sans);fill:var(--ink2)}.rank-svg .bv{font:600 11px var(--mono);fill:var(--fg)}
.rank-svg .whisk{stroke:var(--fg);stroke-width:1.4;fill:none}
.rank-svg .stk{transform-box:fill-box;transform-origin:50% 100%;transition:transform .22s cubic-bezier(.3,1.6,.5,1)}
.rank-svg .bar-g:hover .stk{transform:translateY(-8px) rotate(-10deg) scale(1.3)}
@media(prefers-reduced-motion:reduce){.rank-svg .stk{transition:none}}.rank-svg .bar{transform-box:fill-box;transform-origin:50% 100%}
.rank-svg .tick,.curve-svg .tick{fill:var(--muted);font:10.5px var(--mono)}
.rank-svg .grid{stroke:rgba(84,58,18,.12);stroke-dasharray:2 3}.rank-svg .axis{stroke:rgba(42,33,28,.45);stroke-width:1.2}
.sw-hatch{display:inline-block;width:16px;height:11px;border-radius:2px;background:repeating-linear-gradient(45deg,#c8643f 0 3px,#e8b9a3 3px 6px)}
.curve-svg .quad{fill:rgba(242,199,68,.16)}.curve-svg .quad-t{font:700 11px var(--sans);fill:var(--yellow-ink)}
.curve-svg .dot{transform-box:fill-box;transform-origin:center}.curve-svg{min-width:720px}
.nwb-scope [data-m]{transition:opacity .16s}.nwb-scope.hl-on [data-m]{opacity:.12}.nwb-scope.hl-on [data-m].is-hl{opacity:1}
.nwb-scope.hl-on .cv.is-hl{stroke-width:3.4}.nwb-scope .bar-g,.nwb-scope .dot{cursor:pointer}
@media(max-width:760px){.studio{position:static;padding:10px 14px}.st-panel{left:14px}}
@media(prefers-reduced-motion:reduce){.nwb-scope [data-m]{transition:none}}
.curve-tip{position:fixed;pointer-events:none;z-index:80;background:var(--card);color:var(--fg);border:1.5px solid var(--fg);
border-radius:8px;padding:8px 11px;font:12px/1.5 var(--sans);box-shadow:4px 4px 0 rgba(42,33,28,.85);display:none;max-width:300px}
.curve-tip b{color:var(--fg)}.curve-tip .mono{font:11.5px var(--mono);color:var(--ink2)}
"""


def _strip_effort(label: str) -> tuple[str, str]:
    m = _EFFORT_RE.search(label)
    if m:
        return label[:m.start()], m.group(1)
    return label, "default"


def _short_name(model_id: str, label: str) -> str:
    base, eff = _strip_effort(label)
    for junk in (" (pi, Token Plan)", " (Antigravity)", " (Codex)", " (Claude Code)", " (Kimi Code)", " (dsh)", " (pi)",
                 " (pi, TokenRhythm)"):
        base = base.replace(junk, "")
    base = base.replace("egg-alpha · likely Qwen 4", "egg-alpha")
    base = base.replace("Gemini 4 ", "")
    base = base.replace("Claude ", "")
    return f"{base} ({eff})" if eff != "default" else base


def _group_of(model_id: str, vendor: str) -> str:
    if model_id.startswith("gemini-4-carbon"):
        return "carbon"
    if model_id.startswith("gemini-4-hydrogen"):
        return "hydrogen"
    if model_id.startswith("gemini-4-neon"):
        return "neon"
    if vendor == "alibaba" or model_id.startswith("qwen"):
        return "qwen"
    if vendor == "openai" or model_id.startswith("gpt-"):
        return "openai"
    if vendor == "anthropic" or model_id.startswith(("fable", "opus", "sonnet", "haiku")):
        return "anthropic"
    if vendor == "moonshot" or model_id.startswith("kimi"):
        return "kimi"
    return "other"


def _family_key(model_id: str, spec: ModelSpec | None, label: str) -> str:
    if spec and spec.model:
        return spec.model.split("/")[-1]
    base, _ = _strip_effort(label)
    return base.lower()


def _panel_size(suite_name: str, bench) -> int:
    if bench is not None:
        n = sum(1 for i in bench.items if i.modality == "vision")
        if n > 0:
            return n
    return _DEFAULT_PANEL_SIZE[suite_name]


def _panel_metrics(scores: dict, model: str, spec: ModelSpec | None, panel_size: int) -> tuple[float | None, float | None, float | None]:
    """Return 1-pass normalized (output_tokens, estimated_cost_usd, seconds) for a suite's ranked visual panel.

    Requires a complete, balanced panel row (`status == "complete"`) and 100% call coverage for every reported
    metric so partial or uneven workloads never masquerade as a normalized panel total."""
    row = next((r for r in scores.get("leaderboards", {}).get("visual_understanding", []) if r.get("model") == model), None)
    if row is None or row.get("status") != "complete":
        return None, None, None
    vu = (scores.get("efficiency", {}).get("visual_understanding") or {}).get(model) or {}
    tasks = vu.get("tasks") or 0
    if tasks < panel_size or tasks % panel_size != 0:
        return None, None, None
    reps = tasks // panel_size
    counts = vu.get("token_counts") or {}
    totals = vu.get("token_totals") or {}

    out_tok = (totals["output"] / reps) if (counts.get("output") == tasks and totals.get("output") is not None) else None

    price = spec.options.get("price") if spec else None
    cost = None
    if price and counts.get("input") == tasks and counts.get("output") == tasks:
        raw_cost = token_cost(totals, price)
        if raw_cost is not None:
            cost = raw_cost / reps
    elif vu.get("estimated_cost_usd") is not None and vu.get("cost_tasks") == tasks:
        cost = vu["estimated_cost_usd"] / reps

    secs = (vu["total_seconds"] / reps) if (vu.get("timed_tasks") == tasks and vu.get("total_seconds") is not None) else None
    return out_tok, cost, secs


def _snapshot_settings(run_dir: Path, model: str) -> str | None:
    """Return the model's homogeneous `settings_id` fingerprint from a snapshot, or None if missing/inconsistent."""
    mdir = run_dir / "understanding" / model
    if not mdir.is_dir():
        return None
    sids: set[str] = set()
    for p in sorted(mdir.glob("*.json")):
        try:
            rec = read_json(p)
        except Exception:
            return None
        sid = rec.get("settings_id")
        if not isinstance(sid, str) or not sid:
            return None
        sids.add(sid)
    return next(iter(sids)) if len(sids) == 1 else None


def collect_points(suites: dict, index: dict, models: dict[str, ModelSpec], root: Path | None = None) -> dict:
    """Gather all release models + verified complete saved effort sweeps under results/ for the charts."""
    core_bench, core_scores = suites["core"]
    nh_bench, nh_scores = suites["naihub-v1"]
    core_n = _panel_size("core", core_bench)
    nh_n = _panel_size("naihub-v1", nh_bench)
    labels = {m: lab for _, sc in suites.values() for m, lab in sc.get("labels", {}).items()}
    points: dict[str, dict] = {}
    comp_ci = {key: {r["model"]: r.get("score_interval") for r in sc.get("leaderboards", {}).get("visual_understanding", [])}
               for key, sc in (("core", core_scores), ("nh", nh_scores))}

    # 1. Release models from the pinned suites
    for row in index["rows"]:
        m = row["model"]
        if row["score"] is None:
            continue
        spec = models.get(m)
        lab = labels.get(m, spec.label if spec else m)
        c_out, c_cost, c_sec = _panel_metrics(core_scores, m, spec, core_n)
        n_out, n_cost, n_sec = _panel_metrics(nh_scores, m, spec, nh_n)
        out_tok = (c_out + n_out) if (c_out is not None and n_out is not None) else None
        cost = (c_cost + n_cost) if (c_cost is not None and n_cost is not None) else None
        secs = (c_sec + n_sec) if (c_sec is not None and n_sec is not None) else None
        vendor = spec.vendor if spec else "other"
        _, eff = _strip_effort(lab)
        spec_eff = spec.options.get("effort") if spec else None
        if spec_eff and eff == "default":
            eff = spec_eff
        c_score = (row.get("components") or {}).get("core", {}).get("score")
        n_score = (row.get("components") or {}).get("naihub-v1", {}).get("score")
        points[m] = {
            "id": m, "label": lab, "short": _short_name(m, lab),
            "family": _family_key(m, spec, lab), "vendor": vendor, "group": _group_of(m, vendor),
            "effort": eff, "effort_ord": EFFORT_ORDER.get(eff, 4),
            "score": float(row["score"]), "rank": row["rank"],
            "core": float(c_score) if c_score is not None else None,
            "nh": float(n_score) if n_score is not None else None,
            "out": float(out_tok) if out_tok is not None else None,
            "cost": float(cost) if cost is not None else None,
            "seconds": float(secs) if secs is not None else None,
            "release": True,
            "ci": row.get("score_interval"), "rr": row.get("rank_range"),
            "core_ci": comp_ci["core"].get(m), "nh_ci": comp_ci["nh"].get(m),
        }

    # 2. Additional verified complete (core + naihub-v1) snapshots under results/
    expected_core_judges = set(core_scores.get("judges") or [])
    if root and (root / "results/core").is_dir() and (root / "results/naihub-v1").is_dir():
        def scan(suite_name: str, bench) -> dict[str, list[tuple[Path, dict, dict, str]]]:
            found: dict[str, list[tuple[Path, dict, dict, str]]] = {}
            for d in sorted((root / "results" / suite_name).iterdir()):
                sc_path, snap_path = d / "scores.json", d / "snapshot.json"
                if not sc_path.is_file() or not snap_path.is_file():
                    continue
                try:
                    sc = read_json(sc_path)
                    snap = read_json(snap_path)
                except Exception:
                    continue
                if snap.get("suite") != suite_name or sc.get("suite") != suite_name:
                    continue
                if (snap.get("files") or {}).get("scores.json") != hashlib.sha256(sc_path.read_bytes()).hexdigest():
                    continue
                if sc.get("stale_judgments", {}).get("total", 0) != 0:
                    continue
                if suite_name == "core" and expected_core_judges and set(sc.get("judges") or []) != expected_core_judges:
                    continue
                if bench is not None:
                    try:
                        if bundle.input_digest(d, bench) != snap.get("input_sha256"):
                            continue
                        judges = expected_core_judges if suite_name == "core" else set()
                        sc = scoring.aggregate(d, bench.trait_weights, judges, bench=bench)
                    except Exception:
                        continue
                    if sc.get("stale_judgments", {}).get("total", 0) != 0:
                        continue
                    if suite_name == "core" and expected_core_judges and set(sc.get("judges") or []) != expected_core_judges:
                        continue
                for r in sc.get("leaderboards", {}).get("visual_understanding", []):
                    if r.get("status") == "complete" and r.get("score") is not None:
                        sig = _snapshot_settings(d, r["model"])
                        if sig is not None:
                            found.setdefault(r["model"], []).append((d, sc, r, sig))
            return found

        loc_c = scan("core", core_bench)
        loc_n = scan("naihub-v1", nh_bench)
        for m in sorted(set(loc_c) & set(loc_n)):
            if m in points:
                continue
            spec = models.get(m)
            if spec is None:
                continue
            # Match a verified (core, naihub-v1) pair with identical (backend, model, effort) settings.
            pair = next(((c, n) for c in loc_c[m] for n in loc_n[m] if c[3] == n[3]), None)
            if pair is None:
                continue
            (_, cs, cr, _), (_, ns, nr, _) = pair
            lab = cs.get("labels", {}).get(m, spec.label)
            c_out, c_cost, c_sec = _panel_metrics(cs, m, spec, core_n)
            n_out, n_cost, n_sec = _panel_metrics(ns, m, spec, nh_n)
            out_tok = (c_out + n_out) if (c_out is not None and n_out is not None) else None
            cost = (c_cost + n_cost) if (c_cost is not None and n_cost is not None) else None
            secs = (c_sec + n_sec) if (c_sec is not None and n_sec is not None) else None
            vendor = spec.vendor if spec else "other"
            _, eff = _strip_effort(lab)
            spec_eff = spec.options.get("effort") if spec else None
            if spec_eff and eff == "default":
                eff = spec_eff
            w_c, w_n = index["weights"]["core"], index["weights"]["naihub-v1"]
            idx_score = (w_c * cr["score"] + w_n * nr["score"]) / (w_c + w_n)
            points[m] = {
                "id": m, "label": lab, "short": _short_name(m, lab),
                "family": _family_key(m, spec, lab), "vendor": vendor, "group": _group_of(m, vendor),
                "effort": eff, "effort_ord": EFFORT_ORDER.get(eff, 4),
                "score": float(idx_score), "rank": None,
                "core": float(cr["score"]), "nh": float(nr["score"]),
                "out": float(out_tok) if out_tok is not None else None,
                "cost": float(cost) if cost is not None else None,
                "seconds": float(secs) if secs is not None else None,
                "release": False,
                "ci": None, "rr": None, "core_ci": cr.get("score_interval"), "nh_ci": nr.get("score_interval"),
            }

    # Build multi-effort curves strictly in ascending known reasoning-effort order (preferring release rows on ties).
    by_fam: dict[str, list[dict]] = {}
    for p in points.values():
        by_fam.setdefault(p["family"], []).append(p)
    curves = []
    for fam, members in sorted(by_fam.items()):
        known = [x for x in members if x["effort"] in EFFORT_ORDER]
        if len(known) < 2:
            continue
        known.sort(key=lambda x: (x["effort_ord"], not x["release"], x["id"]))
        seen_ord = set()
        ordered_ids = []
        for x in known:
            if x["effort_ord"] not in seen_ord:
                seen_ord.add(x["effort_ord"])
                ordered_ids.append(x["id"])
        if len(ordered_ids) >= 2:
            grp = known[0]["group"]
            curves.append({
                "family": fam,
                "group": grp,
                "gemini": grp in ("carbon", "hydrogen", "neon"),
                "ids": ordered_ids,
            })

    return {"models": list(points.values()), "curves": curves, "panel_tasks": {"core": core_n, "naihub": nh_n}}


VENDOR_NAMES = {"openai": "OpenAI", "anthropic": "Anthropic", "google": "Google", "alibaba": "Qwen",
                "moonshot": "Kimi", "deepseek": "DeepSeek", "zhipu": "GLM"}


def _vkey(vendor: str | None) -> str:
    return vendor if vendor in VENDOR_NAMES else "other"


def parts(suites: dict, index: dict, models: dict[str, ModelSpec], root: Path | None = None,
          faces: dict[str, str] | None = None, stickers: dict[str, list[str]] | None = None) -> dict[str, str]:
    """The overview's chart studio, in three pieces the page places apart: `top` (the shared model picker
    and the ranking bar chart), `curves` (the two efficiency scatters) and `script` (one script that draws
    every chart, the forest plot included, from the same selection, color scheme and hover state)."""
    from nwb.site import VENDOR_COLOR  # imported here: site imports this module while building the page
    payload = collect_points(suites, index, models, root=root)
    for m in payload["models"]:
        m["vk"] = _vkey(m["vendor"])
    best: dict[str, float] = {}
    for m in payload["models"]:
        best[m["vk"]] = max(best.get(m["vk"], -1), m["score"])
    payload["vendors"] = [{"k": k, "name": VENDOR_NAMES.get(k, "其他 · Other"), "color": VENDOR_COLOR.get(k, VENDOR_COLOR["other"])}
                          for k in sorted(best, key=lambda k: (k == "other", -best[k]))]
    ranked = [r for r in index["rows"] if r.get("rank") is not None and r.get("score") is not None]
    top = next((r for r in ranked if r["rank"] == 1 and r.get("score_interval")), None)
    payload["lead"] = top["model"] if top else None
    payload["lead_lo"] = top["score_interval"][0] if top else None
    payload["last"] = max(ranked, key=lambda r: (r["rank"], r["model"]))["model"] if len(ranked) > 3 else None
    payload["faces"] = {k: v for k, v in (faces or {}).items() if k in ("laugh", "facepalm")}
    payload["stickers"] = stickers or {}
    core_n, nh_n = payload["panel_tasks"]["core"], payload["panel_tasks"]["naihub"]
    total_n = core_n + nh_n
    payload["total_n"] = total_n
    tok_count = sum(1 for m in payload["models"] if m["out"] and m["out"] > 0)
    cost_count = sum(1 for m in payload["models"] if m["cost"] and m["cost"] > 0)
    no_tok = [m["short"] for m in payload["models"] if not m["out"]]
    no_price = sorted({m["family"] for m in payload["models"] if m["out"] and m["cost"] is None})
    data_json = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")

    presets = "".join(f"<button type=button class=st-btn data-preset={k}>{bi(zh, en)}</button>" for k, zh, en in (
        ("release", "正式榜", "Release"), ("top10", "前 10", "Top 10"), ("curves", "推理曲线", "Effort ladders"),
        ("all", "全部", "All"), ("none", "清空", "None")))
    schemes = "".join(f"<button type=button class='st-btn{' on' if k == 'vendor' else ''}' data-color={k}>{bi(zh, en)}</button>"
                      for k, zh, en in (("vendor", "厂商", "Maker"), ("family", "系列", "Family"), ("effort", "推理档位", "Effort")))
    metrics = "".join(f"<button type=button class='st-btn{' on' if k == 'score' else ''}' data-metric={k}>{bi(zh, en)}</button>"
                      for k, zh, en in (("score", "奶蛙指数", "NaiWai Index"), ("core", "识梗", "Meme ID"), ("nh", "看图", "Visual detail"),
                                        ("cost", "单轮费用", "1-pass cost"), ("out", "单轮输出", "1-pass tokens")))
    top_html = f"""<div class=studio id=nwbStudio>
<div class=st-row>
<button type=button class=st-pick id=nwbPickBtn aria-expanded=false aria-controls=nwbPickPanel>{bi('选模型', 'Models')} <b id=nwbPickN></b> ▾</button>
<div class=st-vendors id=nwbVend role=group aria-label='Makers'></div>
<div class=st-group>{presets}</div>
<div class=st-group><span class=st-k>{bi('配色', 'Color by')}</span>{schemes}</div>
</div>
<div class=st-legend id=nwbLegend></div>
<div class=st-panel id=nwbPickPanel hidden><input type=search id=nwbPickQ placeholder='搜索模型 / Search models…' aria-label='Search models'>
<p class=st-tip>{bi('单击厂商开关整家，双击只看这一家；模型行右边的「只看」只留它一个。悬停任何一个点、柱或行，所有图都只亮它。',
                   'Click a maker to toggle it, double-click to show only that maker; “Only” keeps a single model. Hover any dot, bar or row to light it up in every chart.')}</p>
<div id=nwbPickList></div></div>
</div>
<figure class='chart-card rank-card' id=ranks>
<div class=rc-head><h3>{bi('排名柱状图', 'Ranking chart')}</h3><div class=st-group id=nwbMetric>{metrics}</div></div>
<p class=hint id=nwbMetricHint></p>
<div class=scroll><svg id=nwbRankChart class='rank-svg nwb-scope' viewBox='0 0 1060 460' role=img aria-label='Ranking bar chart'></svg></div>
<figcaption class=legend-row><span><i class=sw-hatch></i>{bi('斜纹 = 未入 0.1.0 正式榜的已校验扩展存档', 'Hatched = verified sweep outside the 0.1.0 release')}</span>
<span>{bi('须线 = 95% 区间', 'Whiskers = 95% interval')}</span><span>{bi('柱子从 0 起画', 'Bars start at zero')}</span></figcaption>
</figure>"""

    no_tok_html = (" " + bi(f"无完整 token 记录未绘入：{e(', '.join(no_tok))}。",
                            f"Omitted (incomplete token telemetry): {e(', '.join(no_tok))}.") if no_tok else "")
    no_price_html = (" " + bi(f"无公开 API 标价仅绘于 Token 图：{e(', '.join(no_price))}。",
                              f"Omitted here (no public API list price): {e(', '.join(no_price))}.") if no_price else "")
    curves_html = "" if tok_count < 2 and cost_count < 2 else f"""<section id=curves>
<h2>{bi('效率与推理曲线', 'Performance vs Tokens &amp; Cost')}</h2>
<p class=muted>{bi(
    f'所有模型统一按 {total_n} 道计分看图题（识梗 {core_n} 题 + 看图 {nh_n} 题）单轮均值归一，避免不同重复轮次或附加诊断题造成偏差。横轴为对数刻度，左上角代表“又省又强”，浅黄区域是当前所选模型里比中位数更省、也比中位数更强的一角；虚线为帕累托前沿，连线按推理强度由低到高连接。上方选模型和配色对这里同样生效。',
    f'Normalized to a 1-pass mean across the {total_n} ranked visual tasks ({core_n} Meme ID + {nh_n} Visual detail) so runs with different repetition counts compare on equal workloads. Log X-axis; top-left is stronger and cheaper, and the pale corner is cheaper and stronger than the median of the models shown. The dashed line marks the Pareto frontier; paths follow ascending reasoning effort. The model picker and color scheme above apply here too.'
)}</p>
<div class=curves-bar><div class=st-group id=curvePills>
<button type=button class=st-btn data-ctoggle=curvesOnly>{bi('只看多档推理曲线', 'Effort ladders only')}</button>
<button type=button class='st-btn on' data-ctoggle=labels>{bi('显示标签', 'Labels')}</button>
<button type=button class='st-btn on' data-ctoggle=quad>{bi('又省又强区', 'Sweet spot')}</button></div></div>
<div class=curves-grid>
  <div class=curve-card>
    <div class=curve-head>
      <h3>{bi('① 输出 Token vs 奶蛙指数', '1. Output Tokens vs NaiWai Index')}</h3>
      <span class=muted>{bi(f'计分看图 {total_n} 题单轮均值（含思考）· 对数刻度', f'1-pass mean over {total_n} ranked visual tasks (incl. thinking) · log scale')}</span>
    </div>
    <div class=scroll><svg id=nwbTokChart class='curve-svg nwb-scope' viewBox='0 0 1060 420' role=img aria-label='Output tokens vs NaiWai Index'></svg></div>
    <p class=muted style='margin:8px 0 0;font-size:12px'>{bi(
        '大点属于多档推理曲线（按推理强度由低到高连线），小点为单档配置；斜纹柱和空心点是未入 0.1.0 正式榜的已校验扩展存档。',
        'Larger dots belong to multi-effort ladders (connected in ascending effort order); smaller dots are single-effort runs. Hollow dots are verified sweeps outside the 0.1.0 release.'
    )}{no_tok_html}</p>
  </div>
  <div class=curve-card>
    <div class=curve-head>
      <h3>{bi('② 估算 API 费用 (USD) vs 奶蛙指数', '2. Est. API Cost (USD) vs NaiWai Index')}</h3>
      <span class=muted>{bi(f'计分看图 {total_n} 题单轮估算（按 models.toml 标价，非订阅账单）· 对数刻度', f'1-pass estimate over {total_n} ranked visual tasks (models.toml list prices, not subscription bills) · log scale')}</span>
    </div>
    <div class=scroll><svg id=nwbCostChart class='curve-svg nwb-scope' viewBox='0 0 1060 410' role=img aria-label='Estimated API cost vs NaiWai Index'></svg></div>
    <p class=muted style='margin:8px 0 0;font-size:12px'>{bi(
        '免费预览 ($0.00) 不绘入对数费用轴。',
        'Free preview tiers ($0.00) are omitted from the log cost axis.'
    )}{no_price_html}</p>
  </div>
</div>
</section>"""
    script = ("<div id=nwbCurveTip class=curve-tip></div><script>" + STUDIO_JS.replace("__DATA__", data_json)
              + "</script>")
    return {"top": top_html, "curves": curves_html, "script": script}


def section(suites: dict, index: dict, models: dict[str, ModelSpec], root: Path | None = None) -> str:
    """The efficiency curves with the script that draws them (the overview places the picker separately)."""
    p = parts(suites, index, models, root=root)
    return p["curves"] + p["script"] if p["curves"] else ""

# One script draws every overview chart from shared state: the selected models (saved per browser), the color
# scheme, the ranking metric, and the hovered models (lit in every chart at once). Bars start at zero;
# growth/fade transitions use Web Animations and are skipped under prefers-reduced-motion.
STUDIO_JS = r"""(()=>{
const D=__DATA__,M=D.models,BY=Object.fromEntries(M.map(m=>[m.id,m])),NS="http://www.w3.org/2000/svg";
const IN_CURVE=new Set(D.curves.flatMap(c=>c.ids));
const isEn=()=>document.documentElement.dataset.lang==="en",T=(zh,en)=>isEn()?en:zh;
const calm=matchMedia("(prefers-reduced-motion: reduce)");
const mk=(tag,a={},txt)=>{const n=document.createElementNS(NS,tag);for(const[k,v]of Object.entries(a))if(v!=null)n.setAttribute(k,String(v));if(txt!==undefined)n.textContent=txt;return n;};
const el=(tag,cls,txt)=>{const n=document.createElement(tag);if(cls)n.className=cls;if(txt!==undefined)n.textContent=txt;return n;};
const VC=Object.fromEntries(D.vendors.map(v=>[v.k,v.color])),VN=Object.fromEntries(D.vendors.map(v=>[v.k,v.name]));
const vname=k=>k==="other"?T("其他","Other"):VN[k];
const PAL=["#d8362a","#2e8b57","#3456d1","#6a4bd6","#c8643f","#138a8a","#9a5a8c","#b8860b","#2a211c","#7a8b2e","#a3361f","#4f6d8f","#d06a9a","#5c7d3a","#8a6200","#1f6f8b"];
const FAMS=[...new Set([...M].sort((a,b)=>b.score-a.score).map(m=>m.family))];
const FC=Object.fromEntries(FAMS.map((f,i)=>[f,PAL[i%PAL.length]]));
const FNAME=Object.fromEntries(FAMS.map(f=>{const m=M.find(x=>x.family===f);return[f,m.short.replace(/ \([^)]*\)$/,"")];}));
const EFFS=["none","minimal","low","medium","high","xhigh","max","ultra"],ERAMP=["#f2c08f","#e7a06e","#d98152","#c6613e","#a8432f","#852d27","#601d22","#3d1118"];
const effIdx=m=>{const e=m.effort==="off"?"none":m.effort;return EFFS.indexOf(e);};
const S={sel:new Set(),hl:new Set(),color:"vendor",metric:"score",curvesOnly:false,labels:true,quad:true};
const colorOf=m=>S.color==="family"?FC[m.family]:S.color==="effort"?(effIdx(m)<0?"#b5a899":ERAMP[effIdx(m)]):(VC[m.vk]||"#9c8f80");
const KEY="nwb-studio-v1";
// A saved selection remembers which models existed when it was saved, so release models added later still
// show up for returning visitors; an empty saved selection falls back to the release default.
const DEF=()=>new Set(M.filter(m=>m.release).map(m=>m.id));
try{const s=JSON.parse(localStorage.getItem(KEY)||"null");S.sel=DEF();
if(s&&Array.isArray(s.sel)){const known=new Set(Array.isArray(s.known)?s.known:M.map(m=>m.id));
const sel=new Set(s.sel.filter(i=>BY[i]));M.forEach(m=>{if(m.release&&!known.has(m.id))sel.add(m.id);});
if(sel.size)S.sel=sel;if(["vendor","family","effort"].includes(s.color))S.color=s.color;if(["score","core","nh","cost","out"].includes(s.metric))S.metric=s.metric;}}catch(_e){S.sel=DEF();}
const save=()=>{try{localStorage.setItem(KEY,JSON.stringify({sel:[...S.sel],known:M.map(m=>m.id),color:S.color,metric:S.metric}));}catch(_e){}};
const grow=(n,i,kind)=>{if(calm.matches||!n.animate)return;
  n.animate(kind==="bar"?[{transform:"scaleY(0)"},{transform:"scaleY(1)"}]:[{opacity:0,transform:"scale(.2)"},{opacity:1,transform:"scale(1)"}],
  {duration:kind==="bar"?560:420,delay:Math.min(i*22,600),easing:"cubic-bezier(.2,.9,.25,1)",fill:"backwards"});};

/* ---------- tooltip ---------- */
const tip=document.getElementById("nwbCurveTip");
const money=v=>v==null?T("无公开标价","No list price"):"$"+v.toFixed(2),toks=v=>v==null?"—":v>=1e6?(v/1e6).toFixed(2)+"M":(v/1e3).toFixed(1)+"k";
function showTip(ev,m){if(!tip)return;tip.textContent="";
  const h=el("div");h.append(el("b","",m.label)," ",el("span","status",m.release?(m.rank?"#"+m.rank+" · ":"")+T("0.1.0 正式榜","0.1.0 release"):T("扩展存档","Verified sweep")));
  const c=m.core!=null?m.core.toFixed(1):"—",n=m.nh!=null?m.nh.toFixed(1):"—";
  const ci=m.ci?` [${m.ci[0].toFixed(1)}–${m.ci[1].toFixed(1)}]`:"";
  const r1=el("div");r1.append(T("奶蛙指数：","NaiWai Index: "),el("span","mono",m.score.toFixed(1)+ci),T(`（识梗 ${c} · 看图 ${n}）`,` (Meme ID ${c} · Visual ${n})`));
  const r2=el("div");r2.append(T(`单轮输出（${D.total_n} 题）：`,`1-pass output (${D.total_n} tasks): `),el("span","mono",toks(m.out)));
  const r3=el("div");r3.append(T("单轮估算费用：","1-pass est. cost: "),el("span","mono",money(m.cost)));
  const r4=el("div","mono",`${vname(m.vk)} · ${T("推理档位","effort")} ${m.effort}`+(m.rr?` · ${T("名次范围","rank range")} ${m.rr[0]}–${m.rr[1]}`:""));
  tip.append(h,r1,r2,r3,r4);tip.style.display="block";moveTip(ev);}
function moveTip(ev){if(!tip)return;tip.style.left=Math.min(innerWidth-310,ev.clientX+14)+"px";tip.style.top=Math.max(10,ev.clientY-18)+"px";}
document.addEventListener("mousemove",ev=>{const t=ev.target.closest&&ev.target.closest(".nwb-scope [data-tip]");
  if(t&&BY[t.dataset.tip])showTip(ev,BY[t.dataset.tip]);else if(tip)tip.style.display="none";});

/* ---------- linked highlight ---------- */
let hlKey="";
function setHl(ids){const k=ids.join(" ");if(k===hlKey)return;hlKey=k;S.hl=new Set(ids);
  document.querySelectorAll(".nwb-scope").forEach(sc=>{sc.classList.toggle("hl-on",S.hl.size>0);
    sc.querySelectorAll("[data-m]").forEach(n=>n.classList.toggle("is-hl",n.dataset.m.split(" ").some(i=>S.hl.has(i))));});}
document.addEventListener("mouseover",ev=>{const t=ev.target.closest&&ev.target.closest("[data-m]");setHl(t?t.dataset.m.split(" ").filter(i=>BY[i]):[]);});

/* ---------- picker ---------- */
const btn=document.getElementById("nwbPickBtn"),panel=document.getElementById("nwbPickPanel"),list=document.getElementById("nwbPickList"),
      q=document.getElementById("nwbPickQ"),vend=document.getElementById("nwbVend"),legend=document.getElementById("nwbLegend");
function preset(p){const pick=f=>new Set(M.filter(f).map(m=>m.id));
  S.sel=p==="all"?pick(()=>true):p==="none"?new Set():p==="release"?pick(m=>m.release):p==="top10"?pick(m=>m.release&&m.rank&&m.rank<=10):pick(m=>IN_CURVE.has(m.id));commit();}
function drawPicker(){if(!vend)return;
  document.getElementById("nwbPickN").textContent=`${S.sel.size}/${M.length}`;
  vend.textContent="";
  for(const v of D.vendors){const mine=M.filter(m=>m.vk===v.k),on=mine.filter(m=>S.sel.has(m.id)).length;
    const b=el("button","vchip"+(on===mine.length?" on":on?" part":""));b.type="button";b.style.setProperty("--vc",v.color);
    b.title=T("单击开关，双击只看这家","Click to toggle, double-click for only this maker");
    b.append(el("i"),vname(v.k),el("small","",`${on}/${mine.length}`));
    let timer=0;b.addEventListener("click",()=>{clearTimeout(timer);timer=setTimeout(()=>{const all=on===mine.length;mine.forEach(m=>all?S.sel.delete(m.id):S.sel.add(m.id));commit();},220);});
    b.addEventListener("dblclick",()=>{clearTimeout(timer);S.sel=new Set(mine.map(m=>m.id));commit();});
    vend.append(b);}
  legend.textContent="";
  if(S.color==="family"){const fams=FAMS.filter(f=>M.some(m=>m.family===f&&S.sel.has(m.id)));
    fams.forEach(f=>{const s=el("span","lg");s.dataset.m=M.filter(m=>m.family===f).map(m=>m.id).join(" ");s.append(el("i"),FNAME[f]);s.firstChild.style.background=FC[f];legend.append(s);});}
  else if(S.color==="effort"){legend.append(el("span","lg-k",T("推理档位：","Effort: ")));
    EFFS.forEach((e,i)=>{if(!M.some(m=>effIdx(m)===i))return;const s=el("span","lg");s.append(el("i"),e);s.firstChild.style.background=ERAMP[i];legend.append(s);});
    const s=el("span","lg");s.append(el("i"),T("未标档位","unrecorded"));s.firstChild.style.background="#b5a899";legend.append(s);}
  if(panel.hidden)return;
  const term=(q.value||"").trim().toLowerCase();list.textContent="";
  for(const v of D.vendors){const mine=M.filter(m=>m.vk===v.k&&(!term||m.label.toLowerCase().includes(term))).sort((a,b)=>b.score-a.score);
    if(!mine.length)continue;const g=el("div","pk-g");const h=el("div","pk-h");h.append(el("i"),vname(v.k));h.firstChild.style.background=v.color;
    const only=el("button","pk-only",T("只看这家","Only this maker"));only.type="button";only.onclick=()=>{S.sel=new Set(M.filter(m=>m.vk===v.k).map(m=>m.id));commit();};
    h.append(only);g.append(h);
    for(const m of mine){const row=el("label","pk-r");row.dataset.m=m.id;const cb=el("input");cb.type="checkbox";cb.checked=S.sel.has(m.id);
      cb.onchange=()=>{cb.checked?S.sel.add(m.id):S.sel.delete(m.id);commit();};
      const dot=el("i");dot.style.background=colorOf(m);
      const o=el("button","pk-only",T("只看","Only"));o.type="button";o.onclick=ev=>{ev.preventDefault();S.sel=new Set([m.id]);commit();};
      row.append(cb,dot,el("span","pk-n",m.label),el("span","pk-t",m.release?(m.rank?"#"+m.rank:"—"):T("扩展","sweep")),el("b","",m.score.toFixed(1)),o);g.append(row);}
    list.append(g);}}
if(btn){btn.onclick=()=>{panel.hidden=!panel.hidden;btn.setAttribute("aria-expanded",String(!panel.hidden));drawPicker();if(!panel.hidden)q.focus();};
  q.addEventListener("input",drawPicker);
  document.addEventListener("click",ev=>{if(!panel.hidden&&!ev.target.closest("#nwbStudio")){panel.hidden=true;btn.setAttribute("aria-expanded","false");}});
  document.addEventListener("keydown",ev=>{if(ev.key==="Escape"&&!panel.hidden){panel.hidden=true;btn.setAttribute("aria-expanded","false");btn.focus();}});}
document.querySelectorAll("[data-preset]").forEach(b=>b.onclick=()=>preset(b.dataset.preset));
document.querySelectorAll("[data-color]").forEach(b=>b.onclick=()=>{S.color=b.dataset.color;save();renderAll(false);});
document.querySelectorAll("[data-metric]").forEach(b=>b.onclick=()=>{S.metric=b.dataset.metric;save();renderAll(false,true);});
document.querySelectorAll("[data-ctoggle]").forEach(b=>b.onclick=()=>{S[b.dataset.ctoggle]=!S[b.dataset.ctoggle];renderAll(false);});

/* ---------- ranking bar chart ---------- */
const METRIC={
  score:{get:m=>m.score,ci:m=>m.ci,hi:true,f:v=>v.toFixed(1),max:100,zh:"奶蛙指数，越高越好。识梗 1/3 + 看图 2/3 加权；须线是 95% 区间（只有正式榜模型有）。",en:"NaiWai Index, higher is better: Meme ID 1/3 + Visual detail 2/3. Whiskers are 95% intervals (release models only)."},
  core:{get:m=>m.core,ci:m=>m.core_ci,hi:true,f:v=>v.toFixed(1),max:100,zh:"识梗得分，越高越好；须线是 95% 区间。",en:"Meme ID score, higher is better; whiskers are 95% intervals."},
  nh:{get:m=>m.nh,ci:m=>m.nh_ci,hi:true,f:v=>v.toFixed(1),max:100,zh:"看图得分（七项全对才得分），越高越好；须线是 95% 区间。",en:"Visual detail score (all seven fields right), higher is better; whiskers are 95% intervals."},
  cost:{get:m=>m.cost,ci:()=>null,hi:false,f:v=>"$"+v.toFixed(2),zh:`单轮 ${D.total_n} 题估算 API 费用（美元），越低越好；按 models.toml 标价估算，不是订阅账单。`,en:`Estimated API cost for one pass over ${D.total_n} tasks (USD), lower is better; list prices, not subscription bills.`},
  out:{get:m=>m.out,ci:()=>null,hi:false,f:toks,zh:`单轮 ${D.total_n} 题输出 token（含思考），越低越省。`,en:`Output tokens for one pass over ${D.total_n} tasks (incl. thinking), lower is leaner.`}};
function nice(v){if(!(v>0))return 1;const p=Math.pow(10,Math.floor(Math.log10(v))),r=v/p;return(r<=1?1:r<=2?2:r<=2.5?2.5:r<=5?5:10)*p;}
function drawRank(animate){const svg=document.getElementById("nwbRankChart");if(!svg)return;svg.textContent="";
  const mt=METRIC[S.metric];document.getElementById("nwbMetricHint").textContent=T(mt.zh,mt.en);
  document.querySelectorAll("[data-metric]").forEach(b=>b.classList.toggle("on",b.dataset.metric===S.metric));
  const pts=M.filter(m=>S.sel.has(m.id)&&mt.get(m)!=null).sort((a,b)=>mt.hi?mt.get(b)-mt.get(a):mt.get(a)-mt.get(b));
  const W=1060,H=460,narrow=pts.length&&(1060-106)/pts.length<36,pad={l:92,r:14,t:narrow?104:68,b:150},pw=W-pad.l-pad.r,ph=H-pad.t-pad.b,base=pad.t+ph;
  if(!pts.length){svg.append(mk("text",{x:W/2,y:H/2,"text-anchor":"middle",class:"tick"},T("没选模型，或所选模型没有这项数据。上方点「正式榜」试试。","No selected model has this metric. Try “Release” above.")));return;}
  const top=Math.max(...pts.map(p=>Math.max(mt.get(p),(mt.ci(p)||[0,0])[1])))||1;
  const step=nice(top*1.08/5),vmax=mt.max?Math.min(100,Math.ceil(top*1.02/step)*step):Math.ceil(top*1.08/step)*step,sy=v=>base-ph*v/vmax;
  const defs=mk("defs");defs.innerHTML="<pattern id=nwbHatch width=6 height=6 patternUnits=userSpaceOnUse patternTransform='rotate(45)'><rect width=3 height=6 fill='rgba(255,253,247,.55)'/></pattern>";svg.append(defs);
  for(let v=0;v<=vmax+1e-9;v+=step){const y=sy(v);svg.append(mk("line",{x1:pad.l,x2:W-pad.r,y1:y,y2:y,class:v?"grid":"axis"}));
    svg.append(mk("text",{x:pad.l-8,y:y+4,"text-anchor":"end",class:"tick"},mt.f(v).replace(/\.0$/,"").replace(/\.00$/,"")));}
  const bw=pw/pts.length,barW=Math.max(6,Math.min(46,bw*.68));
  pts.forEach((m,i)=>{const x=pad.l+bw*i+bw/2,v=mt.get(m),y=sy(v),c=colorOf(m),ci=mt.ci(m);
    const tie=m.release&&m.id!==D.lead&&m.ci&&D.lead_lo!=null&&m.ci[1]>=D.lead_lo?1:0;
    const g=mk("g",Object.assign({"data-m":m.id,"data-tip":m.id,class:"bar-g"},S.metric==="score"&&m.rank?{"data-roast":"","data-label":m.label,"data-s":m.score.toFixed(1),"data-rank":m.rank,"data-tie":tie}:{}));
    const r=mk("rect",{x:x-barW/2,y:Math.min(y,base-1),width:barW,height:Math.max(1,base-y),rx:3,fill:c,class:"bar"});g.append(r);
    if(!m.release)g.append(mk("rect",{x:x-barW/2,y:Math.min(y,base-1),width:barW,height:Math.max(1,base-y),rx:3,fill:"url(#nwbHatch)",class:"bar"}));
    let ty=y-7;
    if(ci){const y0=sy(ci[0]),y1=sy(ci[1]);g.append(mk("path",{d:`M${x} ${y0}V${y1}M${x-5} ${y0}H${x+5}M${x-5} ${y1}H${x+5}`,class:"whisk"}));ty=Math.min(ty,y1-7);}
    const vt=mt.f(v);g.append(narrow?mk("text",{x:x+3.5,y:ty,transform:`rotate(-90 ${x+3.5} ${ty})`,class:"bv"},vt):mk("text",{x,y:ty,"text-anchor":"middle",class:"bv"},vt));
    if(narrow)ty-=vt.length*6.6+4;
    g.append(mk("text",{x:x+3,y:base+12,"text-anchor":"end",transform:`rotate(-42 ${x+3} ${base+12})`,class:"bn"},m.short.length>26?m.short.slice(0,25)+"…":m.short));
    const face=i===0&&pts.length>1?"laugh":i===pts.length-1&&pts.length>3?"facepalm":null;
    const stk=face?D.faces[face]:(!narrow&&D.stickers[m.id]?D.stickers[m.id][0]:null);
    if(stk){const fy=ty-(narrow?32:41),id="rf"+i,sg=mk("g",{class:"stk"});{const cp=mk("clipPath",{id});cp.append(mk("circle",{cx:x,cy:fy+14,r:14}));g.append(cp);}
      sg.append(mk("image",{href:stk,x:x-14,y:fy,width:28,height:28,preserveAspectRatio:face?"xMidYMin slice":"xMidYMid slice","clip-path":`url(#${id})`}));
      sg.append(mk("circle",{cx:x,cy:fy+14,r:14,fill:"none",stroke:"#2a211c","stroke-width":1.5}));
      if(!face&&D.stickers[m.id])sg.append(mk("title",{},D.stickers[m.id][1]));g.append(sg);}
    svg.append(g);if(animate){g.querySelectorAll(".bar").forEach(b=>grow(b,i,"bar"));}});
  svg.setAttribute("aria-label",T("排名柱状图","Ranking bar chart")+": "+pts.map(p=>`${p.short} ${mt.f(mt.get(p))}`).join(", "));}

/* ---------- forest plot ---------- */
function drawForest(){const fig=document.getElementById("forest");if(!fig)return;const box=fig.querySelector(".scroll");
  const rows=M.filter(m=>m.release&&m.ci&&m.rank&&S.sel.has(m.id)).sort((a,b)=>a.rank-b.rank||b.score-a.score);
  const W=1000,L=318,R=70,RH=30,TOP=30,lead=D.lead_lo;box.textContent="";
  if(!rows.length){box.append(el("p","muted",T("所选模型都没有正式榜区间。","None of the selected models has a release interval.")));return;}
  const lo=Math.min(...rows.map(r=>r.ci[0]),lead??100),hi=Math.max(...rows.map(r=>r.ci[1]),lead??0);
  const x0=Math.max(0,Math.floor(lo/10)*10),x1=Math.min(100,Math.ceil(hi/10)*10),sx=v=>L+(v-x0)/((x1-x0)||1)*(W-L-R),H=TOP+rows.length*RH+8;
  const svg=mk("svg",{class:"forest nwb-scope",viewBox:`0 0 ${W} ${H}`,role:"img","aria-label":"95% intervals of the NaiWai Index"});
  let ties=0;rows.forEach((r,i)=>{if(r.id!==D.lead&&lead!=null&&r.ci[1]>=lead){ties++;svg.append(mk("rect",{class:"tie",x:0,y:TOP+i*RH,width:W,height:RH,rx:4}));}
    else if(r.id===D.lead)svg.append(mk("rect",{class:"tie",x:0,y:TOP+i*RH,width:W,height:RH,rx:4}));});
  for(let t=x0;t<=x1;t+=10){svg.append(mk("line",{class:"fg",x1:sx(t),x2:sx(t),y1:TOP-6,y2:H-4}));svg.append(mk("text",{class:"ft",x:sx(t),y:TOP-12,"text-anchor":"middle"},String(t)));}
  if(lead!=null)svg.append(mk("line",{class:"flo",x1:sx(lead),x2:sx(lead),y1:TOP-4,y2:H-4}));
  rows.forEach((r,i)=>{const y=TOP+i*RH+RH/2,c=colorOf(r),g=mk("g",{"data-m":r.id,"data-tip":r.id,"data-roast":"","data-label":r.label,"data-s":r.score.toFixed(1),"data-rank":r.rank,"data-tie":r.id!==D.lead&&lead!=null&&r.ci[1]>=lead?1:0});
    g.append(mk("rect",{x:0,y:y-RH/2,width:W,height:RH,fill:"transparent"}));
    g.append(mk("text",{class:"fr",x:8,y:y+4},String(r.rank).padStart(2,"0")));
    g.append(mk("text",{x:40,y:y+4},r.label.length>40?r.label.slice(0,39)+"…":r.label));
    const ln=mk("line",{x1:sx(r.ci[0]),x2:sx(r.ci[1]),y1:y,y2:y,stroke:c,"stroke-width":2.6,"stroke-linecap":"round"});g.append(ln);
    const face=r.id===D.lead?"laugh":r.id===D.last?"facepalm":null;
    if(face&&D.faces[face]){const id="ff"+i;{const cp=mk("clipPath",{id});cp.append(mk("circle",{cx:sx(r.score),cy:y,r:11}));g.append(cp);}
      g.append(mk("image",{href:D.faces[face],x:sx(r.score)-11,y:y-11,width:22,height:22,preserveAspectRatio:"xMidYMin slice","clip-path":`url(#${id})`}));
      g.append(mk("circle",{cx:sx(r.score),cy:y,r:11,fill:"none",stroke:"#2a211c","stroke-width":1.4}));}
    else g.append(mk("circle",{cx:sx(r.score),cy:y,r:5.2,fill:c,stroke:"#fffdf7","stroke-width":1.6}));
    g.append(mk("text",{class:"fv",x:sx(r.ci[1])+8,y:y+4},r.score.toFixed(1)));svg.append(g);
    if(!calm.matches&&ln.animate)ln.animate([{opacity:0},{opacity:1}],{duration:380,delay:Math.min(i*25,500),fill:"backwards"});});
  box.append(svg);fig.querySelectorAll(".ties-n").forEach(n=>n.textContent=String(ties));}

/* ---------- efficiency scatters ---------- */
function pareto(pts,xk){const s=[...pts].sort((a,b)=>(a[xk]-b[xk])||(b.score-a.score)),f=[];let best=-1e9;for(const p of s)if(p.score>best){f.push(p);best=p.score;}return f;}
const median=a=>{const s=[...a].sort((x,y)=>x-y),k=s.length>>1;return s.length%2?s[k]:(s[k-1]+s[k])/2;};
function drawScatter(id,cfg,animate){const svg=document.getElementById(id);if(!svg)return;svg.textContent="";
  const W=1060,H=cfg.H,pad={l:54,r:28,t:22,b:46},pw=W-pad.l-pad.r,ph=H-pad.t-pad.b;
  let pts=M.filter(m=>S.sel.has(m.id)&&cfg.ok(m));if(S.curvesOnly)pts=pts.filter(m=>IN_CURVE.has(m.id));
  if(!pts.length){svg.append(mk("text",{x:W/2,y:H/2,"text-anchor":"middle",class:"tick"},T("当前所选模型在这张图上没有数据","No selected model has data for this chart")));return;}
  const xs=pts.map(p=>p[cfg.xk]),ys=pts.map(p=>p.score);
  const lx0=Math.log10(Math.min(...xs)*.72),lx1=Math.log10(Math.max(...xs)*1.4);
  const yMin=Math.max(0,Math.floor((Math.min(...ys)-4)/5)*5),yMax=Math.min(100,Math.ceil((Math.max(...ys)+4)/5)*5);
  const sx=v=>pad.l+pw*(Math.log10(v)-lx0)/Math.max(.2,lx1-lx0),sy=v=>pad.t+ph*(1-(v-yMin)/Math.max(5,yMax-yMin));
  if(S.quad&&pts.length>2){const mx=sx(median(xs)),my=sy(median(ys));svg.append(mk("rect",{x:pad.l,y:pad.t,width:mx-pad.l,height:my-pad.t,class:"quad"}));
    svg.append(mk("text",{x:pad.l+8,y:pad.t+16,class:"quad-t"},T("又省又强 ↖","Cheaper & stronger ↖")));}
  for(let y=yMin;y<=yMax;y+=5){const yy=sy(y);svg.append(mk("line",{x1:pad.l,x2:W-pad.r,y1:yy,y2:yy,class:y===yMin?"axis":"grid"}));
    svg.append(mk("text",{x:pad.l-9,y:yy+3.5,"text-anchor":"end",class:"tick"},String(y)));}
  for(const[xt,lab]of cfg.ticks){if(Math.log10(xt)<lx0||Math.log10(xt)>lx1)continue;const xx=sx(xt);
    svg.append(mk("line",{x1:xx,x2:xx,y1:pad.t,y2:H-pad.b,class:"grid"}));svg.append(mk("text",{x:xx,y:H-pad.b+17,"text-anchor":"middle",class:"tick"},lab));}
  svg.append(mk("text",{x:pad.l+pw/2,y:H-6,"text-anchor":"middle",class:"ax-t"},T(cfg.zh,cfg.en)));
  svg.append(mk("text",{x:15,y:pad.t+ph/2,"text-anchor":"middle",class:"ax-t",transform:`rotate(-90 15 ${pad.t+ph/2})`},T("奶蛙指数","NaiWai Index")));
  const pf=pareto(pts,cfg.xk);if(pf.length>1)svg.append(mk("path",{d:pf.map((p,i)=>`${i?"L":"M"}${sx(p[cfg.xk]).toFixed(1)} ${sy(p.score).toFixed(1)}`).join(" "),class:"pareto"}));
  const allowed=new Set(pts.map(p=>p.id));
  for(const c of D.curves){const cp=c.ids.filter(i=>allowed.has(i)).map(i=>BY[i]);if(cp.length<2)continue;
    svg.append(mk("path",{d:cp.map((p,i)=>`${i?"L":"M"}${sx(p[cfg.xk]).toFixed(1)} ${sy(p.score).toFixed(1)}`).join(" "),fill:"none",stroke:colorOf(cp[cp.length-1]),
      "stroke-width":2.2,"stroke-linecap":"round","stroke-linejoin":"round",opacity:.8,class:"cv","data-m":c.ids.join(" ")}));}
  const dots=pts.map(m=>[sx(m[cfg.xk]),sy(m.score)]);
  pts.forEach((m,i)=>{const[cx,cy]=dots[i],c=colorOf(m),big=IN_CURVE.has(m.id);
    const d=mk("circle",{cx,cy,r:big?5.4:4.4,fill:m.release?c:"#fffdf7",stroke:m.release?"#fffdf7":c,"stroke-width":m.release?1.4:2.2,"data-m":m.id,"data-tip":m.id,class:"dot"});
    svg.append(d);if(animate)grow(d,i,"dot");});
  if(!S.labels)return;
  const pfIds=new Set(pf.map(p=>p.id)),placed=[];
  const order=pts.map((m,i)=>({m,i,pri:(pfIds.has(m.id)?30:0)+(m.release?5:0)+m.score/20})).sort((a,b)=>b.pri-a.pri);
  const offs=[[9,-6,"start"],[-9,-6,"end"],[0,-11,"middle"],[9,14,"start"],[-9,14,"end"],[0,16,"middle"],[13,3,"start"],[-13,3,"end"],
    [16,-14,"start"],[-16,-14,"end"],[16,20,"start"],[-16,20,"end"],[22,-6,"start"],[-22,-6,"end"],[0,-23,"middle"],[0,27,"middle"],
    [26,-22,"start"],[-26,-22,"end"],[26,28,"start"],[-26,28,"end"],[0,-36,"middle"],[0,40,"middle"],[38,-10,"start"],[-38,-10,"end"]];
  const measure=t=>{const p=mk("text",{x:-9999,y:-9999,class:"plab"},t);svg.append(p);let w=t.length*6.5+6,h=13;try{const b=p.getBBox();if(b.width>0){w=b.width+4;h=b.height+2;}}catch(_e){}p.remove();return[w,h];};
  for(const{m,i}of order){const[cx,cy]=dots[i],[w,h]=measure(m.short);let best=null;
    for(const[dx,dy,anc]of offs){const x=cx+dx,y=cy+dy,x0=(anc==="end"?x-w:anc==="middle"?x-w/2:x)-1.5,x1=x0+w+3,y0=y-h+2,y1=y+3;
      if(x0<pad.l||x1>W-pad.r||y0<pad.t||y1>H-pad.b)continue;
      if(placed.some(b=>x0<b[2]&&x1>b[0]&&y0<b[3]&&y1>b[1]))continue;
      if(dots.some(([px,py])=>px>x0-6&&px<x1+6&&py>y0-6&&py<y1+6))continue;
      best=[x,y,anc,x0,y0,x1,y1,Math.hypot(dx,dy)];break;}
    if(!best)continue;placed.push(best.slice(3,7));
    if(best[7]>17){const lx=best[2]==="end"?best[0]+2:best[2]==="start"?best[0]-2:best[0];svg.append(mk("line",{x1:cx,y1:cy,x2:lx,y2:best[1]-3,class:"leader","data-m":m.id}));}
    svg.append(mk("text",{x:best[0],y:best[1],"text-anchor":best[2],class:"plab",fill:S.color==="vendor"&&m.vk==="openai"?"#2a211c":colorOf(m),"data-m":m.id},m.short));}}

/* ---------- everything ---------- */
function renderAll(animate,rankOnly){drawPicker();drawRank(animate||rankOnly);if(rankOnly)return;drawForest();
  drawScatter("nwbTokChart",{H:420,xk:"out",ok:m=>m.out!=null&&m.out>0,ticks:[[3000,"3k"],[5000,"5k"],[10000,"10k"],[30000,"30k"],[100000,"100k"],[300000,"300k"],[1000000,"1M"]],
    zh:`计分看图 ${D.total_n} 题单轮输出 Token（含思考，对数刻度）`,en:`1-Pass Output Tokens Across ${D.total_n} Ranked Visual Tasks (incl. thinking, log scale)`},animate);
  drawScatter("nwbCostChart",{H:410,xk:"cost",ok:m=>m.cost!=null&&m.cost>0,ticks:[[0.03,"$0.03"],[0.1,"$0.10"],[0.3,"$0.30"],[1,"$1"],[3,"$3"],[10,"$10"]],
    zh:`计分看图 ${D.total_n} 题单轮估算 API 费用 USD（对数刻度）`,en:`1-Pass Est. API Cost USD Across ${D.total_n} Ranked Visual Tasks (log scale)`},animate);
  document.querySelectorAll("[data-color]").forEach(b=>b.classList.toggle("on",b.dataset.color===S.color));
  document.querySelectorAll("[data-ctoggle]").forEach(b=>b.classList.toggle("on",!!S[b.dataset.ctoggle]));
  hlKey="";setHl([...S.hl]);}
function commit(){save();renderAll(true);document.dispatchEvent(new CustomEvent("nwb:sel",{detail:{sel:S.sel,known:new Set(M.map(m=>m.id))}}));}
document.addEventListener("click",ev=>{if(ev.target.closest&&ev.target.closest(".lang button"))setTimeout(()=>renderAll(false),0);});
renderAll(true);document.dispatchEvent(new CustomEvent("nwb:sel",{detail:{sel:S.sel,known:new Set(M.map(m=>m.id))}}));
})();"""
