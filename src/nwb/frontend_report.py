"""Local gallery for human review of the experimental frontend track (runs/<run>/frontend/gallery.html).

The gallery never runs model code: it shows the harness renders beside the reference keyframes, with the
checklist questions as review prompts, and links the page source as text."""

import html
import os
from pathlib import Path

from nwb.frontend import KINDS, MEMORY, Corpus, is_blender, render_current, rendered_images, samples
from nwb.lang import bi

STYLE = """
body{font:14px/1.45 system-ui,sans-serif;margin:24px;color:#222;background:#fafafa}
h1{font-size:22px}h2{margin-top:36px;border-bottom:1px solid #ddd}h3{margin:18px 0 6px}
table{border-collapse:collapse;margin:8px 0}td,th{border:1px solid #ddd;padding:4px 8px;text-align:left}
th{background:#f0f0f0}.num{text-align:right;font-variant-numeric:tabular-nums}
.strip{display:flex;flex-wrap:wrap;gap:8px;align-items:flex-start}
figure{margin:0;background:#fff;border:1px solid #e3e3e3;padding:4px;max-width:260px}figure.wide{max-width:none}
figure img{display:block}.pair{display:flex;gap:2px}
figcaption{font-size:12px;color:#555}.fail{color:#b00020}.ok{color:#137333}
details{font-size:12px}details ol{padding-left:18px;margin:4px 0}.note{color:#666;max-width:900px}
"""


FIDELITY_STYLE = """
.fidelity{margin:18px 0 28px}.fidelity .controls{display:flex;gap:14px;flex-wrap:wrap;margin:10px 0}
.fidelity select{margin-left:6px;background:var(--card,#fff);color:inherit;border:1px solid var(--line,#bcc3cb);
padding:6px 10px;border-radius:5px;font:inherit}.fidelity .scores{overflow-x:auto}
.fidelity table{width:100%;white-space:nowrap;font-variant-numeric:tabular-nums}
.fidelity th,.fidelity td{text-align:right;padding:8px 12px}
.fidelity tr>:first-child,.fidelity tr>:nth-child(2){text-align:left}
.fidelity td small{color:var(--muted,#657287);display:block;font-size:10px}
.fidelity tbody tr:hover{background:var(--soft,#f4f6fa)}
.fidelity .track-bar{display:inline-block;vertical-align:middle;width:70px;background:var(--soft,#dbe2ee);
border-radius:10px;margin-right:8px;overflow:hidden}.fidelity .track-bar i{display:block;height:6px;background:var(--yellow,#26716f)}
.fidelity [hidden]{display:none!important}
"""

_FILTER = """<script>
(function(){
 const box=document.currentScript.parentElement, filters=box.querySelectorAll('select');
 function filter(){
   let count=0;
   for(const row of box.querySelectorAll('tbody tr')){
     row.hidden=Array.from(filters).some(f=>f.value && row.dataset[f.name]!==f.value);
     if(!row.hidden) count++;
   }
   box.querySelector('.empty').hidden=count>0;
 }
 for(const f of filters) f.addEventListener('change', filter);
 box.querySelector('.controls').hidden=false;
 filter();
})();
</script>"""


def fidelity_table(summary: dict, *, bilingual: bool = False) -> str:
    """The same task and input filters on the local gallery and the bilingual release."""
    def label(zh, en):
        return bi(zh, en) if bilingual else en

    data = summary.get("fidelity", {})
    rows = data.get("rows", [])
    if not rows:
        return ""
    controls = []
    fields = [("task", label("题目", "Task"), "default"),
              ("kind", label("阶段", "Stage"), "2d-s2"), ("input", label("输入", "Input"), "")]
    if "harness" in rows[0]:
        fields.append(("harness", "Harness", ""))
    shown = rows
    for field, title, initial in fields:
        values = sorted({r[field] for r in rows})
        matches = [r for r in shown if r[field] == initial]
        if matches:
            shown = matches
        options = ['<option value="">*</option>']
        for v in values:
            selected = " selected" if v == initial and matches else ""
            options.append(f'<option{selected}>{html.escape(v)}</option>')
        controls.append(f"<label>{title}<select name={field}>{''.join(options)}</select></label>")
    names = [label("模型", "Model"), label("阶段", "Stage"), label("输入", "Input"), label("题目", "Task"),
             label("次数", "Reps"), label("外观", "Appearance"), label("运动", "Motion")]
    metrics = ["appearance", "motion"]
    if any(r["withheld"] is not None for r in rows):
        names.append(label("隐藏帧外观", "Withheld appearance"))
        metrics.append("withheld")
    names.append(label("复刻分", "Fidelity"))
    head = "".join(f"<th scope=col>{name}</th>" for name in names)
    body = []
    for row in sorted(rows, key=lambda r: (r["task"], r["kind"], r["input"], r["score"] is None, -(r["score"] or 0), r["model"])):
        name = html.escape(row.get("label", summary.get("labels", {}).get(row["model"], row["model"])))
        settings = html.escape(row["settings_id"] or "–")
        if "run" in row:
            settings = f'{html.escape(row["run"])} · {settings} · {html.escape(row["harness"])}'
        cells = "".join(f"<td>{row[key]:.1f}</td>" if row[key] is not None else "<td>–</td>" for key in metrics)
        score = row["score"]
        attrs = " ".join(f'data-{k}="{html.escape(row[k])}"' for k, _, _ in fields)
        bar = ("–" if score is None else
               f'<span class="track-bar"><i style="width:{score:.2f}%"></i></span><b>{score:.1f}</b>')
        body.append(f'<tr {attrs}><td>{name}<small>{settings}</small></td>'
                    f'<td>{html.escape(row["kind"])}</td><td>{row["input"]}</td>'
                    f'<td>{html.escape(row["task"])}</td><td>{row["reps"]}</td>{cells}<td>{bar}</td></tr>')
    note = label("仅比较同题、同阶段、同输入的分数。未通过检查得 0 分，缺失项记为 –。默认组为三题等权平均。",
                 "Compare the same task, stage and input. Gate failures score 0. Missing or inapplicable values "
                 "show as –. The default panel weights three tasks equally.")
    return (f'<section class=fidelity><h2 id=fidelity>{label("复刻分", "Render fidelity")}</h2>'
            f'<p class=muted>{note} <code>{data["metric"]} · {data["source"]} · {", ".join(data["panel"])}</code></p>'
            f'<div class=controls hidden>{"".join(controls)}</div><div class=scores><table>'
            f'<thead><tr>{head}</tr></thead><tbody>{"".join(body)}</tbody></table></div>'
            f'<p class=empty hidden>{label("无匹配记录，请切换筛选条件。", "No matching entries. Try another filter.")}</p>'
            f'{_FILTER}</section>')


def scorecard(summaries: dict[str, dict]) -> str:
    """Combine precomputed rows for inspection, never pooling scores across runs."""
    data = next(iter(summaries.values()))["fidelity"]
    rows = []
    for run, summary in summaries.items():
        for row in summary["fidelity"]["rows"]:
            harness = "harness_blender" if is_blender(row["kind"]) else "harness"
            label = summary.get("labels", {}).get(row["model"], row["model"])
            rows.append({**row, "run": run, "label": label, "harness": summary.get(harness, "local")})
    table = fidelity_table({"fidelity": {**data, "rows": rows}})
    return ('<!doctype html><html lang=en><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">'
            f'<title>NaiWai · Frontend scores</title><style>{STYLE}{FIDELITY_STYLE}'
            'body{margin:4vw auto;padding:0 4vw;max-width:1300px;color:#132c38;background:#f8fafb}'
            'h1{font-size:30px}h2{border:0}td,th{border-width:0 0 1px;background:#fff}'
            '.muted,.note{color:#536574}.fidelity th{background:#e2ebee}.fidelity td small{font-family:monospace}'
            '.fidelity tr:hover td{background:#f1f8f7}</style>'
            f'<h1>NaiWai · Frontend reconstruction</h1><p class=note>{len(summaries)} runs · '
            'Experimental 0–100 scores outside the NaiWai Index. Stills use appearance. Animations use the '
            'geometric mean of appearance and motion. Compare matching harnesses. The second line identifies '
            'the run, settings and renderer. Saved media may have compression artifacts.</p>'
            + (table or '<p>No reference tasks to score.</p>') + '</html>')


def _link(path: Path, base: Path) -> str:
    return html.escape(os.path.relpath(path, base).replace(os.sep, "/"))


def _questions(questions) -> str:
    if not questions:
        return ""
    items = "".join(f"<li>{html.escape(q)}</li>" for q in questions)
    return f"<details><summary>checklist</summary><ol>{items}</ol></details>"


def _sample_html(corpus: Corpus, path: Path, record: dict, base: Path, quality: dict) -> str:
    render_dir = path.with_suffix("")
    render = render_current(record, render_dir)
    gates = record["static_gates"] + (render["gates"] if render else [])
    status = (f"<span class=fail>gates failed: {html.escape('; '.join(gates))}</span>" if gates
              else "<span class=ok>gates passed</span>" if render else "not rendered yet")
    meta = record.get("meta", {})
    seconds = meta.get("seconds")
    tokens = (meta.get("tokens") or {}).get("output")
    agent = meta.get("blender_agent") if isinstance(meta.get("blender_agent"), dict) else None
    previews = agent.get("previews") if agent else None
    detail = " · ".join(x for x in (
        f"{quality['input']} input" if quality and record["task"] != MEMORY else "",
        f"fidelity {quality['score']:.1f}" if quality.get("score") is not None else quality.get("reason"),
        f"motion {quality['motion']:.1f}" if quality.get("motion") is not None else "",
        f"{seconds:.0f}s" if seconds else "",
        f"{tokens} output tokens" if tokens else "",
        f"{previews} previews" if previews is not None else "",
        f"mode {render.get('mode')}" if render and render.get("mode") else "",
    ) if x)
    tiles = []
    task = corpus.task(record["task"])
    width = min(record["width"], 240)
    if render and render.get("preview"):
        reference = (f'<img src="{_link(task.gif, base)}" width="{width}">' if task.gif else "")
        tiles.append(f'<figure class=wide><div class=pair>{reference}<img src="{_link(render_dir / render["preview"], base)}" '
                     f'width="{width}"></div><figcaption>reference · rendered loop</figcaption></figure>')
    if render:
        for i, (name, image, frame, questions) in enumerate(rendered_images(task, record, render_dir)):
            if not image.is_file():
                continue
            half = width // 2 if frame and frame.image else width
            reference = f'<img src="{_link(frame.image, base)}" width="{half}">' if frame and frame.image else ""
            caption = f"{name} · {frame.timestamp_ms} ms" if frame and task.gif else name
            if frame in task.inbetweens:
                caption += " · withheld"
            if i < len(quality.get("frames", [])):
                caption += f" · {quality['frames'][i]:.1f}"
            tiles.append(f'<figure><div class=pair>{reference}<img src="{_link(image, base)}" width="{half}"></div>'
                         f"<figcaption>{html.escape(caption)}</figcaption>{_questions(questions)}</figure>")
        if render.get("failed_screenshot"):
            tiles.append(f'<figure><img src="{_link(render_dir / render["failed_screenshot"], base)}" width="240">'
                         "<figcaption>page at failure</figcaption></figure>")
    if is_blender(record["kind"]):
        source = render_dir / "source.py.txt"
        if isinstance(record.get("script"), str):
            source.parent.mkdir(parents=True, exist_ok=True)
            source.write_text(record["script"], encoding="utf-8")
    else:
        source = render_dir / "source.html.txt"
        if record.get("html") is not None:
            source.parent.mkdir(parents=True, exist_ok=True)
            source.write_text(record["html"], encoding="utf-8")
    links = f' · <a href="{_link(source, base)}">source</a>' if source.is_file() else ""
    return (f"<h3>{html.escape(record['model'])} · {record['kind']} · r{record['rep']}</h3>"
            f"<p>{status}{' · ' + html.escape(detail) if detail else ''}{links}</p>"
            f"<div class=strip>{''.join(tiles)}</div>")


def gallery(corpus: Corpus, run_dir: Path, summary: dict) -> Path:
    base = run_dir / "frontend"
    out = base / "gallery.html"
    found = samples(run_dir)
    scores = {s["sample"]: s.get("fidelity", {}) for s in summary["samples"]}
    parts = [f"<h1>Frontend reconstruction · {html.escape(run_dir.name)}</h1>",
             "<p class=note>Fidelity measures visual similarity to the reference on a 0–100 scale. Stills use "
             "appearance. Animations use the geometric mean of appearance and motion. Inspect each pair "
             "(reference left, render right) for details the metric misses. Memory and novel views have no "
             "reference. This experimental track stays outside the NaiWai Index.</p>",
             fidelity_table(summary),
             "<h2>Gates</h2><table><tr><th>model</th><th>kind</th><th>passed</th><th>samples</th></tr>"]
    for row in summary["rows"]:
        parts.append(f"<tr><td>{html.escape(row['model'])}</td><td>{row['kind']}</td>"
                     f"<td class=num>{row['passed']}</td><td class=num>{row['samples']}</td></tr>")
    parts.append("</table>")
    for task_id in sorted({r["task"] for _, r in found}, key=lambda t: (t == MEMORY, t)):
        task = corpus.task(task_id)
        parts.append(f"<h2>{html.escape(task_id)} · {html.escape(task.title)}</h2>")
        if task.gif is not None:
            frames = "".join(f'<figure><img src="{_link(f.image, base)}" width="120"><figcaption>{f.timestamp_ms} ms'
                             "</figcaption></figure>" for f in task.frames)
            parts.append(f'<div class=strip><figure><img src="{_link(task.gif, base)}" width="{task.width}">'
                         f"<figcaption>reference GIF · {task.duration_ms} ms</figcaption></figure>{frames}</div>")
        else:
            parts.append(f"<div class=strip><figure><figcaption>From memory, no reference image.</figcaption>"
                         f"{_questions(task.frames[0].questions)}</figure></div>")
        for kind in KINDS:
            for path, record in found:
                if record["task"] == task_id and record["kind"] == kind:
                    parts.append(_sample_html(corpus, path, record, base, scores[path.relative_to(run_dir).as_posix()]))
    out.write_text('<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">'
                   f"<title>Frontend gallery · {html.escape(run_dir.name)}</title>"
                   f"<style>{STYLE}{FIDELITY_STYLE}</style>" + "\n".join(parts), encoding="utf-8")
    return out
