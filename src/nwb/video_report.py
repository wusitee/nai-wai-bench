"""Playable page of the clip suite (`naiwa-v2`), shared by local reports and the release site."""

from collections import defaultdict
from html import escape

from nwb import site
from nwb.config import Bench, UnderstandingItem
from nwb.lang import bi, bie
from nwb.report import model_html

PROJECTS = {
    "recut": (("剪辑师", "Film editor"), (
        "一段奶蛙短片被剪成几段、打乱顺序，还有几段被倒放。把它拼回去。",
        "A short clip was cut up and shuffled, and some pieces play backwards. Put it back together.")),
    "fried": (("包浆剪辑师", "Deep-fried editor"), (
        "同样的玩法，但画面缩到 28 像素、加噪点，再压缩三遍。第一段会告诉你。",
        "The same game after shrinking the picture to 28 pixels, adding grain, and compressing it three times. "
        "The first piece is given.")),
    "canon": (("谁先跳", "Who leads?"), (
        "同一段舞放成六格，每格比前一格晚 0.4 秒。按从早到晚写出六个格子的编号（从左到右、从上到下是 1 到 6）。每段三关，后四段是包浆画质。",
        "Six copies of one dance, each 0.4 s later than the one before. List the six positions from first to last, "
        "numbered 1 to 6 from left to right and top to bottom. Three rounds per clip; the last four clips are deep-fried.")),
}
FIELDS = {"order": ("顺序", "Order"), "reversed": ("倒放", "Reversed")}

STYLE = """
.reels{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,255px),1fr));gap:16px}
.reel{min-width:0;background:var(--card);border:1px solid var(--line-2);border-radius:14px;overflow:hidden}
.reel video{width:100%;height:240px;display:block;background:#000}
.reel h3{display:flex;justify-content:space-between;margin:0;padding:12px 14px;font:600 13px var(--mono)}
.reel details{margin:10px;border:0;padding:6px}.reel summary{cursor:pointer;font-weight:600}
.reel pre{white-space:pre-wrap;overflow-wrap:anywhere;font:12px/1.5 var(--mono);max-height:220px;overflow:auto}
.reel .hint{margin:10px 14px 0}
.reel form{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:6px;padding:12px 12px 0}
.reel label{font:12px/2 var(--mono);color:var(--muted)}.reel label.wide{grid-column:span 3}.reel label.mid{grid-column:span 2}
.reel input{width:100%;box-sizing:border-box;padding:6px;border:1px solid var(--line-2);border-radius:6px;
background:var(--elev);color:var(--fg);font:600 14px var(--mono);text-transform:uppercase}
.reel input[data-hit=true]{background:#cdedd4;color:#111}.reel input[data-hit=false]{background:#ffd7cc;color:#111}
.reel button{grid-column:span 4;padding:6px;background:var(--band);border:1px solid;border-radius:7px;cursor:pointer}
.reel output{grid-column:span 2;align-self:center;text-align:center;font-weight:700}
.seen{position:relative;height:16px;margin:6px 0;background:var(--soft);border-radius:4px;overflow:hidden}
.seen i{position:absolute;top:0;bottom:0;background:var(--yellow);opacity:.35}
.seen b{position:absolute;top:0;bottom:0;width:2px;background:var(--fg)}
.clipgrid td,.clipgrid th{text-align:center;padding:4px 6px}.clipgrid td:first-child{text-align:left;white-space:nowrap}
.clipgrid td.ok{background:#f7d34f;color:#111;font-weight:700}
"""
SCRIPT = """
document.querySelectorAll('.reel form').forEach(form=>{
  const plain=input=>{
    const letters=[...input.value.toUpperCase().replace(/[^A-Z0-9]/g,'')];
    return (input.name==='reversed'?letters.sort():letters).join('');
  };
  form.onsubmit=event=>{
    event.preventDefault();
    const inputs=[...form.querySelectorAll('input')];
    inputs.forEach(input=>{input.dataset.hit=plain(input)===input.dataset.key});
    const hits=inputs.filter(input=>input.dataset.hit==='true').length;
    form.querySelector('output').value=hits+' / '+inputs.length;
  };
  form.oninput=event=>{delete event.target.dataset.hit;form.querySelector('output').value=''};
});
// The preview shows a frame from second 1 instead of the black title card; playback still starts at 0.
document.addEventListener('play',event=>{
  if(!event.target.dataset.played){event.target.dataset.played=1;event.target.currentTime=0}
  document.querySelectorAll('.reel video').forEach(player=>{if(player!==event.target) player.pause()});
},true);
"""


def _seen(item: UnderstandingItem, views: list[dict]) -> str:
    """The clip's pieces or rounds, with a mark at every frame the model viewed."""
    length = item.spans[-1][1]
    marks = "".join(f"<i style='left:{100 * a / length:.1f}%;width:{100 * (b - a) / length:.1f}%'></i>" for a, b in item.spans)
    frames = [t for view in views for t in view["frames"]]
    marks += "".join(f"<b style='left:{100 * t / length:.1f}%'></b>" for t in frames)
    return f"<div class=seen>{marks}</div><p class=muted>{bi(f'看了 {len(frames)} / {item.frames} 帧', f'Viewed {len(frames)} of {item.frames} frames')}</p>"


def _card(item: UnderstandingItem, url: str, samples: list[dict], label) -> str:
    wide = " class=wide" if "order" in item.answers else " class=mid"
    fields = "".join(
        f"<label{wide}>{bie(FIELDS[k]) if k in FIELDS else k}"
        f"<input name='{k}' required autocomplete=off data-key='{escape(v)}'></label>" for k, v in item.answers.items())
    key = " · ".join(f"{bie(FIELDS[k]) if k in FIELDS else k} <code>{escape(v)}</code>" for k, v in item.answers.items())
    first = f"<b>{escape(item.answers['order'][0])}</b>" if item.category == "fried" else ""
    hint = f"<p class=hint>{bi(f'第一段是 {first}', f'{first} comes first')}</p>" if first else ""
    replies = "".join(
        f"<details><summary>{'✓' if s['joint'] == 100 else '✗'} {model_html(label(s['model']))}</summary>"
        f"{_seen(item, s['views'])}<pre>{escape(s['answer'])}</pre></details>"
        for s in sorted(samples, key=lambda s: (-s["joint"], -s["score"], label(s["model"]))))
    return (f"<article class=reel id='{escape(item.id)}'><h3>{escape(item.id)}</h3>"
            f"<video controls muted playsinline preload=metadata src='{escape(url)}#t=1'></video>"
            f"{hint}<form>{fields}<button>{bi('核对', 'Check')}</button><output></output></form>"
            f"<details><summary>{bi('答案与模型回答', 'Key and replies')}</summary><p>{key}</p>{replies}</details></article>")


def _grid(bench: Bench, rows: list[dict], samples: dict, label) -> str:
    """Models by clips: a tick for a solved clip, otherwise how many key fields were right."""
    head = "".join(f"<th colspan=8>{bie(name)}</th>" for name, _ in PROJECTS.values())
    numbers = "".join(f"<th><a href='#{i.id}'>{i.media.stem.lstrip('0')}</a></th>" for i in bench.items)
    out = [f"<div class=scroll><table class=clipgrid><tr><th></th>{head}</tr><tr><th></th>{numbers}</tr>"]
    for row in rows:
        cells = []
        for item in bench.items:
            tries = samples.get((row["model"], item.id), [])
            solved = sum(s["joint"] == 100 for s in tries)
            right = sum(v == 100 for s in tries for v in s["fields"].values())
            cells.append("<td>–</td>" if not tries else "<td class=ok>✓</td>" if solved == len(tries) else
                         f"<td>{right}/{len(tries) * len(item.answers)}</td>")
        out.append(f"<tr><td>{model_html(label(row['model']))}</td>{''.join(cells)}</tr>")
    return "\n".join(out) + "</table></div>"


def render(bench: Bench, run: str, scores: dict, asset, *, repo_url=None, bundle_url=None, suite_tabs=False) -> str:
    label = lambda m: scores["labels"].get(m, m)
    links = "".join(f"<a href='#{key}'>{bie(name)}</a>" for key, (name, _) in PROJECTS.items())
    if bundle_url:
        links += f"<a href='{escape(bundle_url)}'>{bi('下载', 'Bundle')}</a>"
    out = [site._head(*site.VIDEO_NAME), f"<style>{STYLE}</style>", site._header(bench.suite, links, suite_tabs),
           f"<h1>{bie(site.VIDEO_NAME, True)}</h1><p class=lede>" + bi(
               "24 段无声奶蛙短片，三种玩法。答案由剪辑决定，不需要评审。每个模型都用同一个看帧工具，"
               "而且一共只能看很少几帧，平均每一小段两帧。先自己试试，再展开答案。",
               "24 silent clips and three games. The edit itself fixes every answer, so no judge is needed. Every "
               "model uses the same frame viewer with a small total budget, two frames per piece or round on average. "
               "Try it before you open the key."),
           f"</p><span class=badge>v2</span> <code>{escape(run)}</code> · "
           + bi("独立排名，不计入奶蛙指数。", "Ranked separately from the NaiWai Index.")]
    by_item, by_cell = defaultdict(list), defaultdict(list)
    for sample in scores["samples"]["understanding"]:
        by_item[sample["item"]].append(sample)
        by_cell[sample["model"], sample["item"]].append(sample)
    if rows := scores["leaderboards"]["video_understanding"]:
        out += [f"<h2 id=rankings>{bi('排名', 'Ranking')}</h2>", site._ranking(rows, label, {}, label, judged=False),
                "<p class=muted>" + bi(
                    "得分是完全答对的短片比例。跑齐 24 段才有名次。题目少，名次接近的模型不必当真分出高下。"
                    "下表中 ✓ 为全对，分数为答对的项数。",
                    "The score is the share of clips solved completely. A rank requires all 24. The panel is small, so "
                    "close ranks are not real differences. Below, ✓ marks a solved clip; fractions count correct "
                    "fields.") + "</p>",
                _grid(bench, rows, by_cell, label)]
    for project, (name, text) in PROJECTS.items():
        cards = "".join(_card(i, asset(i.media), by_item[i.id], label) for i in bench.items if i.category == project)
        out.append(f"<h2 id={project}>{bie(name)}</h2><p>{bie(text)}</p><div class=reels>{cards}</div>")
    out += [f"<script>{SCRIPT}</script>", site._footer(repo_url, None)]
    return "\n".join(out)
