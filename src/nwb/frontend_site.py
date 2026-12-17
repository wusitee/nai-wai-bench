"""Release pages of the experimental frontend track (frontend/ of the published site).

Built only from the checksum-verified files of a saved run, after `nwb.frontend_results.load` has checked
every identifier and reference in them. Like the local gallery, the pages never run model
code: they show the harness renders beside the reference GIFs and link each page's source as plain text.
Images are lazy-loaded with fixed dimensions, sample details load only when opened, and each task has its
own page, so the overview stays light."""

import json
import shutil
from html import escape as e
from pathlib import Path

from nwb.frontend import (
    BLENDER_KINDS,
    MEMORY,
    REVISIONS,
    SOURCE,
    VIEWS,
    dimension,
    is_blender,
)
from nwb.frontend_report import FIDELITY_STYLE, fidelity_table
from nwb.lang import bi, bie
from nwb.report import model_html
from nwb.site import FRONTEND_NAME, FUN_CSS, FUN_JS, _belt, _footer, _head, _header
from nwb.util import write_json

CSS = """
.fe-tasks{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,210px),1fr));gap:14px;margin-top:12px}
.fe-task{display:flex;flex-direction:column;background:var(--card);border:1px solid var(--line-2);border-radius:12px;overflow:hidden;
text-decoration:none;color:var(--fg);transition:border-color .15s}.fe-task:hover{border-color:var(--fg)}
.fe-task img,.fe-task .fe-mem{display:block;width:100%;height:auto;aspect-ratio:1;object-fit:contain;background:var(--soft)}
.fe-mem{display:flex!important;align-items:center;justify-content:center;font-size:44px;font-weight:800;color:var(--mouth)}
.fe-task div{padding:10px 12px;font-size:13px;line-height:1.35}.fe-task b{display:block;font:700 12px var(--mono);color:var(--yellow-ink)}
.fe-ref{display:flex;flex-wrap:wrap;gap:16px;align-items:flex-start;margin-top:16px}
.fe-ref figure{margin:0}.fe-ref img{display:block;height:auto;border-radius:6px;background:var(--soft)}
.fe-ref figcaption,.fe-cell figcaption,.fe-pair figcaption{font:11px/1.4 var(--mono);color:var(--muted);margin-top:4px}
.fe-strip{display:grid;grid-template-columns:repeat(8,minmax(0,1fr));gap:6px;flex:1;min-width:min(100%,420px)}
.fe-strip img{width:100%}.fe-ref>figure{max-width:100%}
@media(max-width:760px){.fe-strip{grid-template-columns:repeat(4,minmax(0,1fr))}}
.fe-cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,500px),1fr));gap:14px;margin-top:12px}
.fe-card{background:var(--card);border:1px solid var(--line-2);border-radius:12px;padding:12px 14px;min-width:0;
content-visibility:auto;contain-intrinsic-size:auto 340px}
.fe-card h3{margin:0 0 10px;font-size:14px;text-transform:none;letter-spacing:0}
.fe-row{display:grid;grid-template-columns:repeat(var(--cols),minmax(0,1fr));gap:8px}
.fe-cell{margin:0;min-width:0}.fe-cell img,.fe-pair img{display:block;width:100%;height:auto;border-radius:5px;background:var(--soft)}
.fe-none{display:flex;align-items:center;justify-content:center;text-align:center;padding:6px;border:1px dashed var(--line);
border-radius:5px;color:var(--muted);font-size:12px}
.fe-none.bad{color:var(--bad-ink);border-color:rgba(216,54,42,.4)}
.fe-card details{margin:10px 0 0;background:none;padding:6px 10px}
.fe-card h4{margin:12px 0 6px;font:600 11px var(--mono);text-transform:uppercase;letter-spacing:.06em;color:var(--ink2)}
.fe-pairs{display:grid;grid-template-columns:repeat(auto-fill,minmax(130px,1fr));gap:8px}
.fe-views{display:grid;grid-template-columns:repeat(auto-fill,minmax(64px,1fr));gap:8px;margin-top:8px}
.fe-pair{margin:0}.fe-pair>div{display:grid;grid-template-columns:1fr 1fr;gap:2px}
.fe-gates{color:var(--bad-ink);font-size:12px;word-break:break-word}
.fe-table td.n,.fe-table th.n{text-align:center}
"""
# Columns of a card: per dimension, the kinds from initial build to optional revision.
# `"3d"` is kept only to render archived snapshots (such as `frontend-pilot` in `releases/0.1.0.toml`),
# preserving the historical column order (`2d-s*`, `3d-s*`, `2d-mem*`, `3d-mem*`, `blender-*`).
_PUBLISHED_KINDS = ("2d-s1", "2d-s2", "2d-s3", "3d-s1", "3d-s2", "3d-s3",
                    "2d-mem", "2d-mem2", "3d-mem", "3d-mem2", *BLENDER_KINDS)
_PUBLISHED_SOURCE = {**SOURCE, "3d-s2": "3d-s1", "3d-s3": "3d-s2", "3d-mem2": "3d-mem"}
_PUBLISHED_REVISIONS = (*REVISIONS, "3d-s3", "3d-mem2")
STAGES = {
    "2d": {"gif": (("s1", "静态", "Still"), ("s2", "动画", "Animated"), ("s3", "修订", "Revision")),
           "mem": (("mem", "初稿", "First page"), ("mem2", "修订", "Revision"))},
    "3d": {"gif": (("s1", "静态", "Still"), ("s2", "动画", "Animated"), ("s3", "修订", "Revision")),
           "mem": (("mem", "初稿", "First page"), ("mem2", "修订", "Revision"))},
    "blender": {"gif": (("s1", "静态", "Still"), ("s2", "动画", "Animated")),
                "mem": (("mem", "初稿", "From memory"),)},
}
DIMENSIONS = (
    ("2d", "svg", "2D", "2D · SVG", "手写内联 SVG", "hand-written inline SVG"),
    ("3d", "threejs", "3D", "3D · three.js", "代码生成几何体的 three.js 场景", "three.js scenes built in code"),
    ("blender", "blender", "Blender", "3D · Blender", "用 Python 在 Blender 中迭代建模的 Cycles 3D 场景",
     "Blender 3D scenes modeled iteratively in Python (Cycles)"),
)
VIEW_TEXT = {"side": ("侧面", "side"), "back": ("背面", "back"), "three_quarter": ("四分之三", "three-quarter"),
             "top": ("顶视", "top")}


def _img(src: str, width: int, height: int, alt: str, still: str | None = None) -> str:
    img = (f"<img src='{e(src, quote=True)}' width={width} height={height} alt='{e(alt, quote=True)}' "
           "loading=lazy decoding=async>")
    if still:  # animated loops fall back to their first frame for readers who prefer reduced motion
        return f"<picture><source srcset='{e(still, quote=True)}' media='(prefers-reduced-motion: reduce)'>{img}</picture>"
    return img


def _number(value, pattern: str) -> str:
    return pattern.format(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0 else ""


def build(files: dict[str, bytes], summary: dict, out: Path, repo_url: str | None = None,
          blob: str | None = None) -> Path:
    """Write out/frontend/: the fidelity and gate tables, scores.json and a page per task."""
    base = out / "frontend"
    if base.exists():
        shutil.rmtree(base)
    tasks = summary["tasks"]
    labels = summary["labels"]
    status = {entry["sample"]: entry for entry in summary["samples"]}
    models = sorted(labels, key=lambda m: labels[m].lower())
    by_key = {(s["model"], s["task"], s["kind"], s["rep"]): s["sample"] for s in summary["samples"]}

    def write(stem: str, name: str, data: bytes) -> str:
        """Write a file of snapshot directory `stem` (reference/<task>/ stays, frontend/<model>/... goes under
        m/) and return its path below frontend/."""
        relative = ("m/" + stem.removeprefix("frontend/") if stem.startswith("frontend/") else stem) + "/" + name
        target = base / relative
        if not target.resolve().is_relative_to(base.resolve()):
            raise ValueError(f"frontend page file leaves the output directory: {relative!r}")
        if not target.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        return relative

    def media(name: str | None, stem: str, depth: str) -> str | None:
        """Publish one verified image and return its link from a page `depth` levels below frontend/."""
        return depth + write(stem, name, files[f"{stem}/{name}"]) if name else None

    docs = f"<a href='{e(blob, quote=True)}/docs/frontend.md'>{bi('方法', 'Method')}</a>" if blob else ""
    head = _head(*FRONTEND_NAME) + f"<style>{CSS}{FIDELITY_STYLE}</style><style>{FUN_CSS}</style>"
    intro = bi(
        "模型根据参考帧或动图编写代码，用内联 SVG 或 Blender 复刻动画。渲染在离线沙箱中进行，不能直接贴图。",
        "Models reconstruct an animation from stills or a GIF using inline SVG or Blender. "
        "Renders run in an offline sandbox with no embedded images.")
    if any(dimension(s["kind"]) == "3d" for s in summary["samples"]):
        intro += bi("本页也展示已归档的 three.js 样本。", "This snapshot includes archived three.js samples.")
    intro = f"<p class=lede>{intro}</p>"
    note = '<div class=note>' + bi(
        "实验项目，不计入奶蛙指数。复刻分为 0–100 分，静态图比较颜色与轮廓，动画取外观和运动的几何平均。"
        "分数来自已保存的渲染，压缩可能影响结果。请对照原图检查表情和动作细节。凭记忆绘制及新视角没有参考图，不计分。",
        "Experimental and outside the NaiWai Index. Stills score 0–100 on color and structure. Animation scores "
        "use the geometric mean of appearance and motion. Compression of saved frames can affect scores. "
        "Check expressions and interactions visually. Memory tasks and novel views have no reference score.") + '</div>'

    # --- overview ---
    rows: dict[tuple[str, str], dict] = {}
    for entry in summary["samples"]:
        row = rows.setdefault((entry["model"], entry["kind"]), {"samples": 0, "passed": 0})
        row["samples"] += 1
        row["passed"] += entry["status"] == "passed"
    kinds = [k for k in _PUBLISHED_KINDS if any(kind == k for _, kind in rows)]
    table = [f"<div class='scroll card-table'><table class=fe-table><tr><th>{bi('模型', 'Model')}</th>"
             + "".join(f"<th class=n>{e(k)}</th>" for k in kinds) + "</tr>"]
    for model in models:
        cells = []
        for kind in kinds:
            row = rows.get((model, kind))
            if row is None:
                cells.append("<td class=n>–</td>")
            else:
                mark = "mark-ok" if row["passed"] == row["samples"] else "mark-no"
                cells.append(f"<td class=n><span class={mark}>{row['passed']}</span>/{row['samples']}</td>")
        table.append(f"<tr><td><b>{model_html(labels[model])}</b></td>{''.join(cells)}</tr>")
    table.append("</table></div>")
    cards = []
    for task_id, task in tasks.items():
        count = sum(1 for s in summary["samples"] if s["task"] == task_id)
        if task["frames"]:
            thumb = _img(media(task["frames"][0]["file"], f"reference/{task_id}", ""), task["width"], task["height"],
                         task["title"])
            name = task_id
        else:
            thumb, name = "<span class=fe-mem>?</span>", bi("凭记忆", "From memory")
        cards.append(f"<a class=fe-task href='{e(task_id, quote=True)}/'>{thumb}<div><b>{name}</b>{e(task['title'])}"
                     f"<br><span class=muted>{bi(f'{count} 个样本', f'{count} samples')}</span></div></a>")
    stickers = [(media(frame["file"], f"reference/{task_id}", ""), f"{task_id}/", f"{task_id} · {task['title']}")
                for task_id, task in tasks.items() for frame in task["frames"][::3] if not frame.get("withheld")]
    belt = _belt(stickers, bi(f"参考帧选集 · {len(stickers)} 张",
                              f"Selected reference frames · {len(stickers)}"))
    blender_stamp = (f" · blender harness <code>{e(summary['harness_blender'])}</code>"
                     if summary.get("harness_blender") else "")
    fidelity = fidelity_table(summary, bilingual=True)
    score_link = f"<a href='#fidelity'>{bi('复刻分', 'Fidelity')}</a>" if fidelity else ""
    page = [head, _header("frontend", score_link + f"<a href='#tasks'>{bi('题目', 'Tasks')}</a><a href='#gates'>{bi('检查', 'Gates')}</a>"
                          + docs, True),
            "<div class='hero solo'><div>"
            f"<h1>{bi('前端复刻', 'Frontend rebuild')}</h1>{intro}"
            f"<span class=badge>{bi('实验', 'Experimental')}</span> <span class=stamp>run <code>{e(summary['run'])}</code> · "
            f"corpus <code>{e(summary['corpus'])}</code> · harness <code>{e(summary['harness'])}</code>{blender_stamp}</span>"
            f"</div></div>{belt}{note}",
            f"<h2 id=tasks>{bi('题目', 'Tasks')}</h2><div class=fe-tasks>{''.join(cards)}</div>",
            fidelity,
            f"<a href='scores.json'>{bi('下载分数', 'Download scores')} · JSON</a>",
            f"<h2 id=gates>{bi('脚本检查', 'Scripted gates')}</h2>"
            "<p class=muted>" + bi("通过数 / 样本数；s1 静态、s2 动画、s3 与 mem2 为修订。", "Passed / samples. s1 is "
            "the still page, s2 the animation, s3 and mem2 the revisions.") + "</p>" + "".join(table),
            FUN_JS + _footer(repo_url, blob)]
    base.mkdir(parents=True, exist_ok=True)
    write_json(base / "scores.json", summary)
    (base / "index.html").write_text("\n".join(page), encoding="utf-8")

    # --- one page per task ---
    for task_id, task in tasks.items():
        width, height = task["width"], task["height"]
        memory = task_id == MEMORY
        ref_frames = task["frames"]
        by_time = {f["t"]: f for f in ref_frames}

        def sample_figure(model: str, kind: str, rep: int, caption: tuple[str, str]) -> tuple[str, str]:
            """A card cell and the detail section for one sample."""
            label = bie(caption)
            path = by_key.get((model, task_id, kind, rep))
            if path is None:
                # A page that passed its gates usually has no revision; only failed pages are revised by default.
                source = by_key.get((model, task_id, _PUBLISHED_SOURCE[kind], rep)) if kind in _PUBLISHED_REVISIONS else None
                text = (bi("已通过，未修订", "passed, not revised", True) if source and status[source]["status"] == "passed"
                        else bi("未采集", "not collected", True))
                return (f"<figure class=fe-cell><div class=fe-none style='aspect-ratio:{width}/{height}'>{text}</div>"
                        f"<figcaption>{label}</figcaption></figure>"), ""
            stem = path.removesuffix(".json")
            entry = status[path]
            record = json.loads(files[path])
            render = json.loads(files[f"{stem}/render.json"]) if f"{stem}/render.json" in files else None
            meta = record.get("meta") if isinstance(record.get("meta"), dict) else {}
            tokens = meta.get("tokens") if isinstance(meta.get("tokens"), dict) else {}
            facts = [_number(meta.get("seconds"), "{:.0f} s"), _number(tokens.get("output"), "{:,} tok")]
            quality = entry["fidelity"]
            if not memory:
                facts.insert(0, quality["input"])
            if quality["score"] is not None:
                facts.insert(0, f"<b>{quality['score']:.1f}</b>")
            elif quality.get("reason"):
                facts.insert(0, bi("帧不完整或时间不符", "Missing or mismatched frames"))
            mark = {"passed": "<span class=mark-ok>✓</span>", "gate failed": "<span class=mark-no>✗</span>"}.get(
                entry["status"], "<span class=muted>–</span>")
            frames = (render or {}).get("frames", [])
            first = media(frames[0]["file"], stem, "../") if frames and frames[0]["file"] else None
            loop = media(render.get("preview"), stem, "../") if render else None
            if loop:
                main = _img(loop, width, height, f"{labels[model]} {kind}", still=first)
            elif first:
                main = _img(first, width, height, f"{labels[model]} {kind}")
            elif render and render.get("failed_screenshot"):
                main = _img(media(render["failed_screenshot"], stem, "../"), width, height, "page at failure")
            else:
                text = bi("未通过", "gates failed") if entry["status"] == "gate failed" else bi("未渲染", "not rendered")
                main = f"<div class='fe-none bad' style='aspect-ratio:{width}/{height}'>{text}</div>"
            cell = (f"<figure class=fe-cell>{main}<figcaption>{mark} {label}<br>"
                    + " · ".join(f for f in facts if f) + "</figcaption></figure>")
            source_key = "script" if is_blender(kind) else "html"
            page_source = record.get(source_key) if isinstance(record.get(source_key), str) else ""
            source = write(stem, "source.txt", page_source.encode())
            detail = [f"<h4>{e(kind)} · {bie(caption)} · <a href='../{e(source, quote=True)}'>{bi('源码', 'source')}</a></h4>"]
            if entry["gates"]:
                detail.append("<p class=fe-gates>" + "<br>".join(e(g) for g in entry["gates"]) + "</p>")
            # Keyframes pair the reference (left) with the render; renders without a reference and the 3D
            # views are single tiles at the same size.
            pairs, singles = [], []
            for index, frame in enumerate(frames):
                if not frame["file"]:
                    continue
                render_img = _img(media(frame["file"], stem, "../"), width, height, "render")
                reference = by_time.get(frame["t"])
                if reference:
                    ref = _img(media(reference["file"], f"reference/{task_id}", "../"), width, height, "reference")
                    frame_caption = f"{int(reference['t'])} ms"
                    if reference.get("withheld"):
                        frame_caption += " · " + bi("隐藏帧", "withheld")
                    if index < len(quality["frames"]):
                        frame_caption += f" · {quality['frames'][index]:.1f}"
                    pairs.append(f"<figure class=fe-pair><div>{ref}{render_img}</div>"
                                 f"<figcaption>{frame_caption}</figcaption></figure>")
                else:
                    singles.append(f"<figure class=fe-pair>{render_img}<figcaption>{int(frame['t'])} ms</figcaption></figure>")
            for view in (render or {}).get("views", []):
                if view["file"] and view["view"] in VIEWS:
                    singles.append(f"<figure class=fe-pair>{_img(media(view['file'], stem, '../'), width, height, view['view'])}"
                                   f"<figcaption>{bie(VIEW_TEXT[view['view']])}</figcaption></figure>")
            if pairs:
                detail.append(f"<div class=fe-pairs>{''.join(pairs)}</div>")
            if singles:
                detail.append(f"<div class=fe-views>{''.join(singles)}</div>")
            return cell, "".join(detail)

        sections = []
        present_nav = []
        for dim, anchor, nav_label, heading, zh, en in DIMENSIONS:
            dim_stages = STAGES[dim]["mem" if memory else "gif"]
            dim_cards = []
            for model in models:
                reps = sorted({s["rep"] for s in summary["samples"]
                               if s["model"] == model and s["task"] == task_id and dimension(s["kind"]) == dim})
                for rep in reps:
                    cells, details = zip(*(sample_figure(model, f"{dim}-{stage}", rep, (czh, cen))
                                           for stage, czh, cen in dim_stages))
                    name = model_html(labels[model]) + (f" <span class=muted>r{rep}</span>" if len(reps) > 1 else "")
                    dim_cards.append(
                        f"<div class=fe-card><h3>{name}</h3><div class=fe-row style='--cols:{len(dim_stages)}'>{''.join(cells)}</div>"
                        + (f"<details><summary>{bi('关键帧、视角与源码', 'Keyframes, views, source')}</summary>"
                           f"<p class=muted>{bi('左为参考，右为渲染。帧下方为外观分。', 'Reference left, render right. Frame captions show appearance.')}</p>"
                           f"{''.join(details)}</details>" if any(details) else "") + "</div>")
            if dim_cards:
                present_nav.append((anchor, nav_label))
                sections.append(f"<h2 id={anchor}>{e(heading)}</h2><p class=muted>{bie((zh, en))}</p>"
                                f"<div class=fe-cards>{''.join(dim_cards)}</div>")
        if memory:
            reference = ("<p class=muted>" + bi("没有参考图：只给一句“凭记忆画出大笑奶龙”。", "No reference image: the "
                         "prompt only asks to draw 大笑奶龙 from memory.") + "</p>")
        else:
            strip = "".join(f"<figure>{_img(media(f['file'], f'reference/{task_id}', '../'), width, height, 'keyframe')}"
                            f"<figcaption>{int(f['t'])} ms</figcaption></figure>" for f in ref_frames if not f.get("withheld"))
            gif = media(task["gif"], f"reference/{task_id}", "../")
            reference = (f"<div class=fe-ref><figure>{_img(gif, width, height, task['title'], still=media(ref_frames[0]['file'], f'reference/{task_id}', '../'))}"
                         f"<figcaption>{bi('参考 GIF', 'reference GIF')} · {task['duration_ms']} ms · {width} × {height}</figcaption></figure>"
                         f"<div class=fe-strip>{strip}</div></div>")
        links = "".join(f"<a href='#{a}'>{e(nav)}</a>" for a, nav in present_nav) + docs
        page = [head, _header("frontend", links, True, up="../"),
                f"<p class=muted><a href='../'>← {bi('前端复刻', 'Frontend rebuild')}</a></p>"
                f"<h1>{bi('凭记忆', 'From memory') if memory else e(task_id)} <span class=muted>{e(task['title'])}</span></h1>{reference}",
                *sections, _footer(repo_url, blob)]
        write(task_id, "index.html", "\n".join(page).encode())
    return base / "index.html"
