"""Static, bilingual (中文 / English) results site: one index.html per suite plus resized images, and for
releases a NaiWai Index overview page, ready to publish with GitHub Pages. Readers switch the language
(see `nwb.lang`)."""

import datetime
import json
import re
import shutil
import subprocess
from collections import defaultdict
from html import escape as e
from pathlib import Path
from urllib.parse import quote

from nwb import CANARY, __version__
from nwb.config import INDEX_SUITES, VIDEO_SUITE, Bench, ModelSpec, UnderstandingItem
from nwb.lang import CSS as LANG_CSS, SCRIPT as LANG_SCRIPT, SWITCH as LANG_SWITCH, bi, bie
from nwb.report import (UNCERTAINTY_NOTE, collection_profiles_text, collection_text, efficiency_section, stale_text, fmt, judge_text,
                        model_html, rank_range, score_text)
from nwb.scoring import INDEX_WEIGHTS
from nwb.util import extract_json, read_json

FAILURE_ZH = {"generic_cute": "泛泛的可爱风", "realistic_animal": "写实动物", "plain_nailong": "只是奶龙本体",
              "text_or_watermark": "带文字或水印", "multiple_subjects": "多主体或场景杂乱"}
ACCESS = {"codex": "Codex CLI", "claude": "Claude Code", "acp": "ACP agent", "openai": "API"}
CONDITION = {"described": ("文字描述", "Description"), "reference": ("参考图", "Reference image")}
IMAGE_WIDTH = 768

# Per suite: public name (zh, en) and introduction (zh, en). Suite ids stay internal; pages use the names.
SUITE_TEXT = {
    "core": {
        "name": ("识梗", "Meme ID"),
        "intro": ("AI 模型能否从图片中认出中文网络梗“大笑奶龙”（又称“奶蛙”）和它的变体，说出它属于哪个梗、"
                  "有哪些别名，并分清官方奶龙？",
                  "Can AI models recognize the Chinese meme 大笑奶龙 (Laughing Nailong, also called 奶蛙) and its "
                  "variants in images, name the meme and its aliases, and tell it apart from official Nailong?"),
    },
    "naihub-v1": {
        "name": ("看图", "Visual detail"),
        "intro": ("24 张图，同一道看图题：这是奶蛙、官方奶龙，还是别的角色？有几只？什么姿态、眼睛、嘴巴和手势？"
                  "有没有流泪？七项全部答对才算这张图答对。其中 8 张还被拿来测试：能否把同样的姿势搬到猫和青蛙身上。",
                  "24 images, one question each: is it 奶蛙, official Nailong, or someone else? How many are there? "
                  "What posture, eyes, mouth, and gesture? Any tears? An image counts only when all seven fields "
                  "are right. Eight of them also test whether image models can move the same pose onto a cat "
                  "and a frog."),
    },
}
VIDEO_NAME = ("看片", "Clips")
INDEX_NAME = ("奶蛙指数", "NaiWai Index")
FRONTEND_NAME = ("复刻", "Rebuild")
BILL_NAME = ("账单", "Bill")
# Published release layout: the index at the site root; every suite, the experimental frontend track, and
# the token bill in a subdirectory named after it.
PAGES = {"index": "", "core": "meme-id", "naihub-v1": "visual-detail", "naiwa-v2": "clips",
         "frontend": "frontend", "bill": "bill"}
# Earlier published suite paths, kept as redirects to the current pages.
REDIRECTS = {"naihub-v1": "naihub-v1"}
CATEGORY = {"anchors": ("经典锚点", "Anchors"), "pose_action": ("姿势动作", "Pose and action"),
            "appearance": ("外观造型", "Appearance"), "context": ("场景与多角色", "Context"),
            "negative_control": ("反例对照", "Negative controls")}
FIELD_ZH = {"family": "类别", "subjects": "数量", "posture": "姿态", "eyes": "眼睛", "mouth": "嘴巴",
            "gesture": "手势", "tears": "眼泪", "pose": "姿势", "state": "表情"}

CSS = """
:root{color-scheme:light;--bg:#fbf5e6;--band:#f2c744;--band-2:#e2b22c;--fg:#2a211c;--ink2:#4b3f36;--muted:#7a6d60;--dim:#9c8f80;
--line:rgba(84,58,18,.13);--line-2:rgba(84,58,18,.24);--card:#fffdf7;--elev:#f6eedb;--cell:#fffdf7;--soft:rgba(150,108,20,.07);
--yellow:#f2c744;--yellow-ink:#8a6200;--on-yellow:#2a211c;--link:#a3361f;--red:#d8362a;--mouth:#4a1a24;--blush:#f2a48c;
--green:#2f8f5b;--blue:#2f78b7;--orange:#d9792b;--purple:#7553c2;--bar:rgba(75,63,54,.32);
--good:#2f9e62;--bad:#d8362a;--good-ink:#23774a;--bad-ink:#b92e24;--heat:#d8362a;--heat-ink:#fff;
--sans:"Geist","HarmonyOS Sans SC","PingFang SC","Hiragino Sans GB","Microsoft YaHei UI","Microsoft YaHei",system-ui,sans-serif;
--serif:"Source Serif 4","Noto Serif SC","Source Han Serif SC","Songti SC","STSong",Georgia,serif;
--mono:"Geist Mono","JetBrains Mono","SF Mono",ui-monospace,Menlo,Consolas,monospace}
*{box-sizing:border-box}html{scroll-padding-top:76px;background:var(--bg)}
body{margin:0;min-height:100vh;overflow-x:clip;color:var(--fg);font:14.5px/1.6 var(--sans);background:var(--bg);-webkit-font-smoothing:antialiased}
::selection{background:rgba(242,199,68,.55)}
a{color:var(--link);text-decoration-color:rgba(163,54,31,.35);text-underline-offset:3px}a:hover{text-decoration-color:currentColor}
:focus-visible{outline:2px solid var(--fg);outline-offset:2px}
code,.mono{font:12px var(--mono)}
.top{position:sticky;top:0;z-index:20;background:var(--band);border-bottom:1.5px solid var(--fg)}
.top>div{max-width:1240px;margin:auto;padding:9px 20px;display:flex;gap:8px 22px;align-items:center;flex-wrap:wrap}
.brand{display:inline-flex;align-items:center;gap:8px;font:800 19px/1 var(--sans);letter-spacing:-.02em;color:var(--fg);text-decoration:none;white-space:nowrap}
.brand span{color:var(--mouth)}.brand svg{flex:none}
.tabs{display:flex;gap:4px;overflow-x:auto;max-width:100%}
.tabs a{padding:5px 11px;border-radius:999px;text-decoration:none;color:var(--ink2);font-size:13.5px;font-weight:700;white-space:nowrap}
.tabs a:hover{color:var(--fg);background:rgba(42,33,28,.08)}.tabs a[aria-current]{color:var(--band);background:var(--fg)}
.sections{display:flex;gap:14px;overflow-x:auto;flex:1;align-items:center}.sections a:first-child{margin-left:auto}
.sections a{font:600 11.5px var(--mono);color:var(--ink2);text-decoration:none;white-space:nowrap}
.sections a:hover{color:var(--fg);text-decoration:underline}
main{max-width:1240px;margin:auto;padding:36px 20px 72px}
h1,h2,h3{letter-spacing:-.01em;color:var(--fg)}
h1{font:600 46px/1.08 var(--serif);margin:0 0 14px}
h2{display:flex;align-items:center;gap:12px;font:600 28px/1.25 var(--serif);margin:56px 0 10px}
h2:before{content:"";flex:none;width:15px;height:15px;border:1.5px solid var(--fg);border-radius:4px;
background:radial-gradient(circle at 32% 42%,var(--fg) 1.3px,transparent 1.8px),radial-gradient(circle at 68% 42%,var(--fg) 1.3px,transparent 1.8px),var(--yellow)}
h3{font:700 15.5px/1.35 var(--sans);margin:24px 0 8px}
.en{color:var(--muted);font-weight:inherit}.muted{color:var(--muted);font-size:13px}.lede{font-size:16px;margin:0 0 16px;color:var(--ink2);max-width:780px}
.hero{display:grid;grid-template-columns:auto 1fr;gap:28px;align-items:center}
.hero.solo{grid-template-columns:1fr}.hero>img{width:136px;aspect-ratio:1;object-fit:cover;border-radius:50%;border:2px solid var(--fg);background:var(--band)}
.badge{display:inline-flex;align-items:center;gap:6px;font:600 11px var(--mono);color:var(--on-yellow);
border:1.5px solid var(--fg);background:var(--yellow);border-radius:999px;padding:2px 10px}
.badge:before{content:"";width:6px;height:6px;border-radius:50%;background:var(--mouth)}
.stamp{font:11px var(--mono);color:var(--dim);margin-left:6px}.stamp code{font-size:11px}
.kpis{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px;margin:24px 0 4px}
.kpi{background:var(--card);border:1px solid var(--line-2);border-radius:12px;padding:14px 16px}
.kpi-k{font:600 11px var(--mono);color:var(--muted);letter-spacing:.03em;margin-bottom:6px}
.kpi-v{font:600 30px/1.1 var(--serif);color:var(--fg);font-variant-numeric:tabular-nums}
.kpi-v small{font:700 13px var(--sans);color:var(--yellow-ink);margin-left:6px}
.kpi-s{font-size:12.5px;color:var(--ink2);margin-top:4px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.filter-bar{display:flex;flex-wrap:wrap;align-items:center;gap:10px;margin:12px 0 14px}
.filter-bar input{background:var(--card);border:1px solid var(--line-2);border-radius:999px;color:var(--fg);font:13px var(--sans);
padding:7px 14px;min-width:210px;outline:none}
.filter-bar input:focus{border-color:var(--fg)}
.vpills{display:flex;flex-wrap:wrap;gap:6px}
.vpill{appearance:none;border:1px solid var(--line-2);background:var(--card);color:var(--ink2);font:600 12px var(--sans);
padding:5px 12px;border-radius:999px;cursor:pointer}
.vpill:hover{color:var(--fg);border-color:var(--fg)}.vpill.on{background:var(--fg);color:var(--band);border-color:var(--fg)}
.note{border:1px solid var(--line-2);border-left:4px solid var(--yellow);background:#fff8df;border-radius:10px;
padding:12px 16px;margin:20px 0;color:var(--ink2);font-size:13.5px}
.meta-notes{margin:12px 0 0;background:var(--card);border:1px solid var(--line);border-radius:10px;padding:10px 14px}
.meta-notes summary{font:600 12.5px var(--sans);color:var(--ink2)}
.meta-notes p{margin:8px 0 0}
.panels{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,460px),1fr));gap:16px;margin-top:12px}
.panel{background:var(--card);border:1px solid var(--line-2);border-radius:12px;padding:16px 20px;min-width:0}
.panel h3{margin:0 0 4px}
table{border-collapse:collapse;width:100%}
th,td{border-bottom:1px solid var(--line);padding:9px 8px;text-align:left;vertical-align:middle;font-size:13.5px}
th{font:600 10.5px/1.4 var(--mono);text-transform:uppercase;letter-spacing:.05em;color:var(--muted);vertical-align:bottom}
th a{color:inherit}
th.sort{cursor:pointer;user-select:none}th.sort:hover{color:var(--fg)}th.sort[data-dir]:after{content:" ↓";color:var(--link)}th.sort[data-dir=asc]:after{content:" ↑"}
th.n,td.n{text-align:right;font-variant-numeric:tabular-nums}td.n{font-family:var(--mono);font-size:12.5px}
tr:last-child>td{border-bottom:0}tr:hover>td{background-color:rgba(242,199,68,.13)}.scroll{overflow-x:auto}
.card-table{background:var(--card);border:1px solid var(--line-2);border-radius:12px;padding:4px 12px;content-visibility:auto;contain-intrinsic-size:auto 320px}
.rank{font:700 12px var(--mono);color:var(--dim);font-variant-numeric:tabular-nums}
.t1{--tier:var(--band-2)}.t2{--tier:#a8916a}.t3{--tier:#bf9a77}
.t1 .rank,.t2 .rank,.t3 .rank{color:var(--fg)}
.meter{display:flex;align-items:center;gap:10px;min-width:150px}
.meter b{min-width:36px;text-align:right;font:700 12.5px var(--mono);font-variant-numeric:tabular-nums}
.track{position:relative;flex:1;min-width:52px;height:8px;background:var(--elev);border-radius:99px}
.fill{display:block;height:100%;border-radius:99px;background:var(--tier,var(--bar))}
.mini{display:flex;align-items:center;gap:7px;min-width:96px;justify-content:flex-end}
.mini .track{flex:0 0 44px;min-width:44px;height:5px}
.mini .fill.m-core{background:var(--mouth)}.mini .fill.m-nh{background:var(--band-2)}
.interval{position:absolute;top:3px;height:2px;background:rgba(42,33,28,.75)}
.interval:before,.interval:after{content:"";position:absolute;top:-4px;width:2px;height:10px;background:var(--fg);box-shadow:0 0 0 1px #fffdf7}
.interval:before{left:0}.interval:after{right:0}
.ranking{min-width:540px}.ranking td{padding:9px 8px;line-height:1.3}.ranking th:nth-child(4){white-space:nowrap}
.ranking b{font:600 14px var(--sans);color:var(--fg)}.ranking b .muted{font-size:12.5px;font-weight:400}
.ranking .meter b{font-family:var(--mono)}
.ranking .meter{flex-wrap:wrap;gap:4px 10px}.ranking .meter b{font-size:12.5px;white-space:nowrap;color:var(--muted)}
.ranking :is(.t1,.t2,.t3) b,.ranking :is(.t1,.t2,.t3) .meter b{color:var(--fg)}
.aa-table{min-width:1000px}.aa-table .meter{min-width:250px}.aa-table .meter .track{min-width:96px}
.aa-table td:nth-child(3){max-width:330px}
.prof{display:inline-block;font:600 11px var(--sans);padding:2px 9px;border-radius:999px;white-space:nowrap;border:1px solid var(--line-2);color:var(--ink2);background:var(--elev)}
.prof.p-bal{color:#1f6b43;border-color:rgba(47,143,91,.4);background:rgba(47,143,91,.1)}
.prof.p-eye{color:#235f91;border-color:rgba(47,120,183,.4);background:rgba(47,120,183,.1)}
.prof.p-lore{color:var(--yellow-ink);border-color:rgba(226,178,44,.6);background:rgba(242,199,68,.22)}
.row-meta{font:10.5px/1.4 var(--mono);margin-top:3px;color:var(--dim)}
.status{display:inline-block;white-space:nowrap;font:10px var(--mono);text-transform:uppercase;letter-spacing:.05em;color:var(--muted);
border:1px solid var(--line-2);border-radius:4px;padding:1px 5px}
.status.mixed{color:var(--bad-ink);border-color:rgba(216,54,42,.4)}
.efficiency th{max-width:155px}.efficiency td.n{white-space:nowrap}.efficiency td:first-child{min-width:150px}
.efficiency-chart{display:block;width:100%;min-width:680px;height:auto;margin-top:20px;padding:14px;background:var(--card);border:1px solid var(--line-2);border-radius:12px}
.efficiency-chart path{stroke:var(--line-2)}.efficiency-chart text{fill:var(--muted);font-family:var(--mono);font-size:12px}
.efficiency-chart circle{fill:var(--band-2);stroke:var(--fg);stroke-width:1.2}
.flag{display:inline-block;font:600 10px var(--mono);color:var(--yellow-ink);background:rgba(242,199,68,.2);
border:1px solid rgba(226,178,44,.6);border-radius:4px;padding:0 5px;margin:2px 0 0 4px}
.heat{text-align:right;font:13px var(--mono);font-variant-numeric:tabular-nums;box-shadow:inset 0 0 0 1px var(--cell)}.heat.hi{color:var(--heat-ink)}
.group{display:flex;align-items:baseline;gap:10px;margin:28px 0 10px}.group h3{margin:0}
.cases{display:grid;grid-template-columns:repeat(auto-fill,minmax(250px,1fr));gap:14px}
.case{background:var(--card);border:1px solid var(--line-2);border-radius:12px;overflow:hidden;transition:border-color .12s,transform .12s;
display:flex;flex-direction:column;scroll-margin-top:80px;content-visibility:auto;contain-intrinsic-size:auto 340px}.case:hover{border-color:var(--fg)}
.case:target{outline:3px solid var(--yellow);outline-offset:2px}
.case>a img{display:block;width:100%;aspect-ratio:4/3;object-fit:contain;background:var(--elev)}
.case>div{padding:12px 14px 14px;display:flex;flex-direction:column;gap:9px}
.case-title{font-weight:700;line-height:1.3}.case-title span{color:var(--muted);font:400 11px var(--mono)}
.chips{display:flex;flex-wrap:wrap;gap:4px}
.chip{display:inline-flex;flex-direction:column;background:var(--elev);border:1px solid var(--line);border-radius:6px;padding:2px 7px;
line-height:1.25;font:12px var(--mono)}
.chip small{font:9.5px var(--mono);text-transform:uppercase;letter-spacing:.05em;color:var(--muted)}
.verdict{display:flex;align-items:center;gap:10px;font-size:13px}.verdict b{white-space:nowrap;font-family:var(--mono)}
.segs{display:flex;gap:2px;flex:1}.seg{flex:1;height:7px;background:var(--bad);opacity:.8}.seg.ok{background:var(--good);opacity:1}
.seg:first-child{border-radius:99px 0 0 99px}.seg:last-child{border-radius:0 99px 99px 0}
.case details{background:none;border:0;padding:0;margin:0;font-size:13px}
.case summary{font:600 11px var(--mono);letter-spacing:.04em;color:var(--ink2)}
.who{list-style:none;padding:0;margin:6px 0 0}.who li{padding:4px 0;border-top:1px solid var(--line)}
.mark-ok{color:var(--good-ink);font-weight:700}.mark-no{color:var(--bad-ink);font-weight:700}
.miss{display:inline-block;margin-right:8px}.miss code{background:var(--elev);border-radius:4px;padding:0 4px}
.raw{white-space:pre-wrap;word-break:break-word;font:12px var(--mono);color:var(--ink2);
background:var(--elev);border:1px solid var(--line);border-radius:8px;padding:6px 8px;margin:4px 0 8px;max-height:220px;overflow:auto}
.gallery{table-layout:fixed;min-width:760px}.gallery td,.gallery th{text-align:center}
.gallery img{width:100%;max-width:190px;aspect-ratio:1;object-fit:contain;border-radius:8px;display:block;margin:0 auto 4px;background:var(--elev)}
.gallery td:first-child,.gallery th:first-child{text-align:left}
.score{font:600 20px var(--serif)}.tag{font-size:11.5px;color:var(--bad-ink)}
details{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:9px 13px;margin:8px 0;content-visibility:auto;contain-intrinsic-size:auto 48px}
summary{cursor:pointer;font-weight:600}.ans{white-space:pre-wrap;font-size:13px}
.refused{display:flex;align-items:center;justify-content:center;aspect-ratio:1;max-width:190px;margin:0 auto 4px;
border:1px dashed var(--line-2);border-radius:8px;color:var(--bad-ink);font-size:13px}
.state{display:grid;grid-template-columns:190px 1fr;gap:18px;background:var(--card);border:1px solid var(--line-2);
border-radius:12px;padding:16px;margin:14px 0;content-visibility:auto;contain-intrinsic-size:auto 260px}
.state figure{margin:0}.state figure img{width:100%;border-radius:8px;background:var(--elev)}
.state figcaption{font-weight:700;margin-top:6px}.state .gallery{min-width:640px}
.ava{display:inline-block;flex:none;width:30px;height:30px;border-radius:50%;object-fit:cover;object-position:50% 30%;
border:1.5px solid var(--fg);background:var(--band);vertical-align:middle}
.vdot{display:inline-block;flex:none;width:9px;height:9px;border-radius:50%;background:var(--vc,var(--dim));margin-right:2px}
footer{margin-top:64px;padding:22px 0 8px;border-top:1.5px solid var(--fg);color:var(--muted);font-size:12.5px;display:flex;gap:14px;align-items:center}
footer svg{flex:none}
@media(max-width:920px){.kpis{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media(max-width:760px){.top>div{padding:8px 14px}.sections{display:none}.brand{margin-right:auto}.tabs{order:3;width:100%}
main{padding:24px 14px 56px}.meter{min-width:90px}.hero{grid-template-columns:1fr;gap:14px}.hero>img{width:96px}
.state{grid-template-columns:1fr}.state figure img{max-width:200px}h1{font-size:32px}h2{font-size:23px;margin-top:44px}.kpis{grid-template-columns:1fr}}
"""


def _mark(size: int = 26) -> str:
    """The site mark: a laughing 奶龙 face (closed eyes, open mouth) drawn inline, so every page carries it
    without an image path."""
    return (f"<svg xmlns='http://www.w3.org/2000/svg' width='{size}' height='{size}' viewBox='0 0 32 32' aria-hidden='true'>"
            "<circle cx='16' cy='16' r='14.5' fill='#f2c744' stroke='#2a211c' stroke-width='1.6'/>"
            "<path d='M8.5 12.5q2.5-2.6 5 0M18.5 12.5q2.5-2.6 5 0' fill='none' stroke='#2a211c' stroke-width='1.7' "
            "stroke-linecap='round'/>"
            "<path d='M9 17.2q7 1.4 14 0q-.6 7.8-7 7.8t-7-7.8z' fill='#4a1a24' stroke='#2a211c' stroke-width='1.2' "
            "stroke-linejoin='round'/>"
            "<path d='M11.6 18.2q4.4.7 8.8 0' fill='none' stroke='#fff' stroke-width='1.3' stroke-linecap='round'/>"
            "<circle cx='7.6' cy='18' r='1.9' fill='#f2a48c' opacity='.8'/>"
            "<circle cx='24.4' cy='18' r='1.9' fill='#f2a48c' opacity='.8'/></svg>")


FAVICON = "data:image/svg+xml," + quote(_mark(32), safe="/:=' ")

def _record(run_dir: Path, target: str) -> dict:
    return read_json(run_dir / target)


def _copy_image(src: Path, out: Path, stem: str) -> str:
    """Copy an image into the site as out/<stem>.jpg, resized with ImageMagick when it is installed
    (otherwise copied as is); returns the path relative to the site root."""
    if shutil.which("magick"):
        rel_path = f"{stem}.jpg"
        (out / rel_path).parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["magick", str(src), "-resize", f"{IMAGE_WIDTH}x{IMAGE_WIDTH}>", "-quality", "85",
                        str(out / rel_path)], check=True)
    else:
        rel_path = f"{stem}{src.suffix}"
        (out / rel_path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, out / rel_path)
    return rel_path


def _access(spec: ModelSpec | None, meta: dict) -> str:
    """The client that ran the model (e.g. "codex-cli 0.163.0") and the model id it was given."""
    backend = (spec.backend if spec else meta.get("backend")) or "?"
    client = meta.get("client")
    head = f"API · {client}" if backend == "openai" and client else client or ACCESS.get(backend, backend)
    model = meta.get("model") or (spec.model if spec else "")
    return e(head) + (f" · <code>{e(model)}</code>" if model else "")


def _c2pa(meta: dict) -> str:
    c = meta.get("c2pa")
    if not c:
        return "–"
    gens = [g for g in c.get("generators", []) if "C2PA" not in g]  # skip signing-library entries
    return e("; ".join(gens + c.get("actions", [])) or "C2PA")


def _revision(root: Path) -> str | None:
    """Short commit of the benchmark definition the site was built from, marked when it has local changes."""
    try:
        rev = subprocess.check_output(["git", "-C", str(root), "rev-parse", "--short", "HEAD"],
                                      text=True, stderr=subprocess.DEVNULL).strip()
        dirty = subprocess.check_output(["git", "-C", str(root), "status", "--porcelain", "--", "bench", "src"],
                                        text=True, stderr=subprocess.DEVNULL).strip()
    except (OSError, subprocess.CalledProcessError):
        return None
    return rev + (" + local changes" if dirty else "")


def _suite_href(here: str, target: str) -> str:
    """Relative link between pages of the published layout; `index` is the overview page."""
    return (("../" if PAGES[here] else "") + (f"{PAGES[target]}/" if PAGES[target] else "")) or "./"


def _head(zh: str, en: str) -> str:
    """Document head for a page named `zh` / `en`; the title follows the chosen language."""
    titles = {lang: e(f"{name} · 奶蛙bench", quote=True) for lang, name in (("zh", zh), ("en", en))}
    return (f"<!doctype html><!-- {CANARY} --><html lang=zh-CN data-titlezh='{titles['zh']}' "
            f"data-titleen='{titles['en']}'><meta charset=utf-8><meta name=viewport "
            f"content='width=device-width,initial-scale=1'><meta name=theme-color content='#f2c744'>"
            f"<link rel=icon href=\"{FAVICON}\"><title>{e(zh)} · {e(en)} · 奶蛙bench</title>"
            f"<style>{CSS}{LANG_CSS}</style>{LANG_SCRIPT}")


def _header(here: str, links: str, tabs: bool, up: str = "") -> str:
    """Page header; `up` prefixes the tab links of pages below a section's directory."""
    names = {"index": INDEX_NAME, VIDEO_SUITE: VIDEO_NAME, "frontend": FRONTEND_NAME, "bill": BILL_NAME,
             **{s: SUITE_TEXT[s]["name"] for s in INDEX_SUITES}}
    tab_html = ("<div class=tabs>" + "".join(
        f"<a href='{up}{_suite_href(here, page)}'{' aria-current=page' if page == here else ''}>"
        f"{bie(names[page])}</a>" for page in PAGES) + "</div>" if tabs else "")
    home = up + _suite_href(here, "index") if tabs else "#"
    return (f"<header class=top><div><a class=brand href='{home}'>{_mark()}奶蛙<span>BENCH</span></a>{tab_html}"
            f"<nav class=sections>{links}</nav>{LANG_SWITCH}</div></header><main>")


def _footer(repo_url: str | None, blob: str | None) -> str:
    repo = f" · <a href='{e(repo_url, quote=True)}'>{bi('源代码', 'Source')}</a>" if repo_url else ""
    sources = (f"<a href='{e(blob, quote=True)}/bench/reference/SOURCE.md'>SOURCE.md</a>" if blob
               else "bench/reference/SOURCE.md")
    return (f"<footer>{_mark(30)}<div>奶蛙bench · nai-wai-bench{repo} · <span class=zh>参考图、表情包、二创与官方形象图的出处见 "
            f"{sources}，仅供非商业研究使用。</span><span class=en> Sources of the reference image, stickers, remixes, "
            f"and official artwork are listed in {sources}. For non-commercial research use.</span></div></footer></main></html>")


def _rank_cells(row: dict) -> tuple[str, str]:
    """A ranking row's class (the top three ranks get their own color) and its zero-padded rank cell."""
    rank = row["rank"]
    if rank is None:
        return "", "<td>–</td>"
    tier = f" class=t{rank}" if rank <= 3 else ""
    return tier, f"<td><span class=rank>{rank:02d}</span></td>"


def _annotator_flags(bench: Bench, models: dict[str, ModelSpec]) -> dict[str, str]:
    """Effort-specific entries can point to the same model as an annotation pass."""
    names = set(bench.annotators)
    names.update(name for name, spec in models.items() if spec.model in bench.annotators)
    return {name: f"<br><span class=flag>{bi('答案键标注者', 'Key annotator')}</span>" for name in names}


def _annotation_note(bench: Bench) -> str:
    if not bench.annotators:
        return ""
    names = e(", ".join(bench.annotators))
    return bi(f"看图答案键标注者（最近一次在前）为 {names}。标注尚未经过人工验证，这些模型的得分包含与自身标注的一致性。",
              f"Visual detail key annotators (latest first) include {names}. Human validation is pending. "
              "These models’ scores include agreement with their own labels.")


def _ranking(rows: list[dict], label, flags: dict[str, str], judge_label, judged: bool = True,
             avatar=None, vc=None) -> str:
    """Ranking table; `avatar` (row → sticker HTML) and `vc` (model → maker color) dress the model cells."""
    if not rows:
        return f"<p class=muted>{bi('本次运行没有这一题组的结果。', 'No results for this panel in this run.')}</p>"
    out = [f"<div class=scroll><table class=ranking><tr><th>{bi('名次', 'Rank', True)}</th><th>{bi('模型', 'Model')}</th>"
           f"<th>{bi('得分', 'Score')}<br>{bi('95% 区间', '95% interval')}</th>"
           f"<th>{bi('名次范围', 'Rank range', True)}</th><th class=n>{bi('已计分', 'Scored', True)}</th></tr>"]
    lead_lo = _lead_lo(rows)
    for row in rows:
        tier, rank = _rank_cells(row)
        interval = ""
        if row.get("score_interval"):
            lo, hi = row["score_interval"]
            interval = f"<span class=interval style='left:{lo:.3f}%;width:{hi - lo:.3f}%'></span>"
        paint = f";background:{vc(row['model'])}" if vc else ""
        meter = (f"<div class=meter><span class=track><span class=fill style='width:{row['score']:.1f}%{paint}'></span>"
                 f"{interval}</span><b>{score_text(row)}</b></div>" if row["score"] is not None else "–")
        chips = []
        if row["status"] != "complete":
            title = "; ".join(row.get("conditions", []))
            if row["status"] == "mixed conditions":
                title += "; diagnostic score " + fmt(row.get("diagnostic_score"), 1)
            chips.append(f"<span class='status{' mixed' if row['status'] == 'mixed conditions' else ''}' "
                         f"title='{e(title, quote=True)}'>{e(row['status'])}</span>")
        if row.get("settings_status") == "settings unrecorded":
            chips.append("<span class=status>settings unrecorded</span>")
        chips.extend(f"<span class=status>{e(p)}</span>" for p in row.get("collection_profiles", []))
        meta = f"<div class=row-meta>{' '.join(chips)}</div>" if chips else ""
        if judged:
            meta += f"<div class=row-meta>{bi('评审', 'Judges')}: {e(judge_text(row, judge_label))}</div>"
        cell = f"<b>{model_html(label(row['model']))}</b>{flags.get(row['model'], '')}{meta}"
        if avatar:
            cell = f"<div class=who-cell>{avatar(row) if row['rank'] else ''}<div>{cell}</div></div>"
        hover = _hover_attrs(row, label, lead_lo) if vc else ""
        # A panel with an unanswered cell has no repetition count that covers every cell.
        reps = f" <span class=muted title='每格重复次数 · repetitions per cell'>×{row['repetitions']}</span>" \
            if row["repetitions"] else ""
        out.append(f"<tr{tier}{hover}>{rank}<td>{cell}</td>"
                   f"<td>{meter}</td><td>{rank_range(row)}</td><td class=n>{row['completed']}/{row['required']}{reps}</td></tr>")
    return "\n".join(out) + "</table></div>"


def _heat(value: float | None, note: str = "") -> str:
    """A 0–100 score cell shaded by its shortfall: the cell surface at 100, one warm hue at full strength at 0."""
    if value is None:
        return "<td class=heat>–</td>"
    miss = max(0.0, min(100.0, 100 - value))
    style = f"background:color-mix(in oklab,var(--heat) {miss:.0f}%,var(--cell))"
    return f"<td class='heat{' hi' if miss >= 75 else ''}' style='{style}'>{fmt(value)}{note}</td>"


HEAT_NOTE = bi("颜色越浓，分数越低。", "Stronger color marks lower scores.")


def _image_cell(s: dict | None, image: str | None, alt: str, scored: bool = True, meta: dict | None = None) -> str:
    """A gallery cell: the image (or the provider's refusal), its score when scored, its prompt audit, and
    a label when the record notes another route than the model's usual client (meta.fill_note)."""
    if not s:
        return "<td>–</td>"
    audit = {True: bi("原样传递", "Verbatim"), False: bi("提示词有改动", "Prompt changed"),
             None: bi("未核实", "Unverified")}[s["verbatim"]]
    score = f"<span class=score>{fmt(s['overall'])}</span>" if scored else ""
    if not image:
        return (f"<td><div class=refused>{bi('服务商拒绝生成', 'Refused by provider', True)}</div>{score}"
                f"<div class=muted>{audit}</div></td>")
    why = " | ".join(f"{j}: {r}" for j, r in s["rationales"].items())
    tags = "".join(f"<div class=tag>{bi(e(FAILURE_ZH[f]), e(f.replace('_', ' ')))}</div>" if f in FAILURE_ZH
                   else f"<div class=tag>{e(f)}</div>" for f in s["failure_modes"])
    if (meta or {}).get("fill_note"):
        tags += (f"<div class=muted title='{e(meta['fill_note'], quote=True)} · {e(meta.get('model', ''), quote=True)}'>"
                 f"{bi('补图', 'Filled')} · via {e(meta.get('client', '?'))}</div>")
    return (f"<td title='{e(why, quote=True)}'><a href='{e(image)}'><img loading=lazy decoding=async src='{e(image)}' alt='{e(alt)}'></a>"
            f"{score}{tags}<div class=muted>{audit}</div></td>")


def _summary_table(usum: dict, label) -> str:
    """Understanding diagnostics per model; columns without any value in this run are left out."""
    optional = [
        (("文字", "Text"), lambda s: s.get("text"), 0),
        (("中文", "Text ZH"), lambda s: s.get("languages", {}).get("zh"), 0),
        (("英文", "Text EN"), lambda s: s.get("languages", {}).get("en"), 0),
        (("视觉核对", "Grounding"), lambda s: s.get("grounding"), 0), (("无图", "No image"), lambda s: s.get("blind"), 0),
        (("视觉增益", "Visual gain"), lambda s: s.get("visual_gain"), 0),
        (("每答幻觉", "Halluc./answer"), lambda s: s.get("hallucinations_per_answer"), 1),
    ]
    # Grounding repeats the vision mean when every image item is answer-keyed.
    if all(s.get("grounding") == s.get("vision") for s in usum.values()):
        optional = [c for c in optional if c[0][1] != "Grounding"]
    shown = ([(("看图", "Vision"), lambda s: s.get("vision"), 0)]
             + [c for c in optional if any(c[1](s) is not None for s in usum.values())])
    out = [f"<div class='scroll card-table'><table><tr><th>{bi('模型', 'Model')}</th>"
           + "".join(f"<th class=n>{bie(h, True)}</th>" for h, _, _ in shown)
           + f"<th class=n>{bi('用了工具', 'Used tools', True)}</th></tr>"]
    for m, s in sorted(usum.items(), key=lambda kv: (-(kv[1].get("vision") or 0), kv[0])):
        out.append(f"<tr><td>{e(label(m))}</td>" + "".join(f"<td class=n>{fmt(f(s), d)}</td>" for _, f, d in shown)
                   + f"<td class=n>{s['contaminated']}</td></tr>")
    out.append("</table></div><p class=muted><span class=zh>视觉增益 = 有图得分 − 无图得分（按题目和重复配对，单位为百分点）。"
               "用了工具：违反要求调用了工具的回答，不计分。</span><span class=en> Visual gain is the matched with-image minus "
               "no-image score, in percentage points. Used tools: answers that called a tool despite instructions; "
               "they are excluded.</span></p>")
    return "\n".join(out)


def _field_heatmap(usum: dict, label) -> str:
    """Answer-key diagnostics for suites with family labels: joint accuracies and per-field means."""
    rows = {m: s for m, s in usum.items() if s.get("fields")}
    if not any(s.get("family_classes") for s in rows.values()):
        return ""
    fields = list(dict.fromkeys(f for s in rows.values() for f in s["fields"]))
    full = max(n for s in rows.values() for n in s["field_items"].values())
    labels = max(len(s["family_classes"]) for s in rows.values())
    order = sorted(rows, key=lambda m: (-(rows[m]["joint"] or 0), m))
    out = [f"<h3>{bi('逐项诊断', 'Answer-key diagnostics')}</h3><div class='scroll card-table'><table>"
           f"<tr><th>{bi('模型', 'Model')}</th><th class=n>{bi('全对', 'Joint', True)}</th>"
           f"<th class=n>{bi('视觉全对', 'Visual joint', True)}</th><th class=n>{bi('类别宏平均', 'Family macro', True)}</th>"
           f"<th>{bi('重复一致性', 'Repetition consistency')}<br>{bi('（图片数）', '(images)')}</th>"
           + "".join(f"<th class=n>{bi(e(FIELD_ZH.get(f, f)), e(f), True)}</th>" for f in fields) + "</tr>"]
    for m in order:
        s = rows[m]
        classes = f" <small>({len(s['family_classes'])})</small>" if len(s["family_classes"]) < labels else ""
        out.append(f"<tr><td>{e(label(m))}</td>{_heat(s['joint'])}{_heat(s['visual_joint'])}"
                   f"{_heat(s['family_macro'], note=classes)}"
                   f"<td>{fmt(s.get('repetition_consistency'), 1)} ({s.get('repetition_consistency_images', 0)})</td>"
                   + "".join(_heat(s["fields"].get(f), note=f" <small>({s['field_items'][f]})</small>"
                                   if s["field_items"].get(f, 0) < full else "") for f in fields) + "</tr>")
    out.append(f"</table></div><p class=muted><span class=zh>0–100，每张图权重相同。全对：七项全部正确；视觉全对：除类别外全部正确；"
               f"类别宏平均：各类别召回率的等权平均；括号内为不足 {full} 张图或 {labels} 个类别时的实际覆盖。</span>"
               "<span class=en> 0–100, equal weight per image. Joint: every field correct; visual joint: every field "
               "except family; family macro: equal-weight recall over the expected family labels. Parentheses show "
               f"item or label coverage when below {full} items or {labels} labels.</span> {HEAT_NOTE}</p>")
    categories = sorted({c for s in rows.values() for c in s.get("categories", {})}, key=_category_order)
    if categories:
        out.append(f"<div class='scroll card-table'><table><tr><th>{bi('模型', 'Model')}</th>"
                   + "".join(f"<th class=n>{bie(CATEGORY.get(c, (c, c)), True)}</th>" for c in categories) + "</tr>")
        for m in order:
            out.append(f"<tr><td>{e(label(m))}</td>"
                       + "".join(_heat(rows[m]["categories"].get(c)) for c in categories) + "</tr>")
        out.append("</table></div><p class=muted>" + bi("按图片类别的部分得分均值（每项字段等分）。",
                                                         "Partial-credit means by slice (equal credit per field).") + "</p>")
    return "\n".join(out)


def _category_order(category: str) -> tuple[int, str]:
    return (list(CATEGORY).index(category) if category in CATEGORY else len(CATEGORY), category)


def _reply(answer: str) -> dict:
    try:
        return extract_json(answer)
    except ValueError:
        return {}


def _casebook(items: list[UnderstandingItem], samples: list[dict], order: list[str], label, asset) -> str:
    """One card per answer-keyed image: the image, its key, a verdict strip, and each model's misses."""
    first = {}  # (item, model) -> the first repetition, as in the galleries
    for s in sorted(samples, key=lambda s: s["rep"]):
        first.setdefault((s["item"], s["model"]), s)
    rank = {m: i for i, m in enumerate(order)}
    groups = defaultdict(list)
    for item in items:
        groups[item.category].append(item)
    out = []
    for group in sorted(groups, key=_category_order):
        n = len(groups[group])
        out.append((f"<div class=group><h3>{bie(CATEGORY.get(group, (group, group)))}</h3>"
                    f"<span class=muted>{bi(f'{n} 张图', f'{n} images')}</span></div>" if group else "")
                   + "<div class=cases>" + "".join(_case(item, first, rank, label, asset) for item in groups[group])
                   + "</div>")
    return "\n".join(out)


def _case(item: UnderstandingItem, first: dict, rank: dict, label, asset) -> str:
    """A casebook card; `first` maps (item id, model) to the sample shown for that model."""
    models = sorted({m for (i, m) in first if i == item.id}, key=lambda m: (rank.get(m, len(rank)), m))
    image = asset(item.images[0])
    case = item.id.split(".", 1)[1]
    title = item.title or case
    chips = "".join(f"<span class=chip><small>{bi(e(FIELD_ZH.get(f, f)), e(f))}</small>{e(v)}</span>"
                    for f, v in item.answers.items())
    segs, who, raw, n_ok = [], [], [], 0
    for m in models:
        s = first[(item.id, m)]
        reply = _reply(s["answer"])
        right = sum(v == 100 for v in s["fields"].values())
        ok = right == len(s["fields"])
        n_ok += ok
        segs.append(f"<i class='seg{' ok' if ok else ''}' title='{e(label(m))}: {right}/{len(s['fields'])}'></i>")
        if ok:
            misses = ""
        elif not reply:
            misses = f"<span class=miss>{bi('无法解析', 'unparseable')}</span>"
        else:
            misses = "".join(f"<span class=miss>{e(f)} <code>{e(str(reply.get(f, '–')))}</code></span>"
                             for f, v in s["fields"].items() if v != 100)
        mark = "<span class=mark-ok>✓</span>" if ok else "<span class=mark-no>✗</span>"
        who.append(f"<li>{mark} <b>{e(label(m))}</b> <span class=muted>{right}/{len(s['fields'])}</span><br>{misses}</li>")
        blind = first.get((f"{item.id}.blind", m))
        raw.append(f"<b>{e(label(m))}</b><div class=raw>{e(s['answer'])}</div>"
                   + (f"<span class=muted>{bi('无图对照', 'No image')}</span><div class=raw>{e(blind['answer'])}</div>"
                      if blind else ""))
    # Models that only answered the no-image control (text-only models, failed visual cells) get no verdict,
    # but their replies still count toward the No image score, so show them.
    for m in sorted({m for (i, m) in first if i == f"{item.id}.blind"} - set(models),
                    key=lambda m: (rank.get(m, len(rank)), m)):
        raw.append(f"<b>{e(label(m))}</b> <span class=muted>{bi('无图对照', 'No image')}</span>"
                   f"<div class=raw>{e(first[(f'{item.id}.blind', m)]['answer'])}</div>")
    note = f"<p class=muted>{e(item.image_note)}</p>" if item.image_note else ""
    return (
        f"<article class=case id='case-{e(case)}'><a href='{e(image)}'><img loading=lazy decoding=async src='{e(image)}' "
        f"alt='{e(title)}'></a><div><div class=case-title>{e(title)} <span>{e(case)}</span></div>"
        f"<div class=chips>{chips}</div><div class=verdict><span class=segs>{''.join(segs)}</span>"
        f"<b>{n_ok}/{len(models)}</b><span class=muted>{bi('全对', 'all correct')}</span></div>"
        f"<details><summary>{bi('逐模型', 'Per model')}</summary>{note}<ul class=who>{''.join(who)}</ul>"
        f"<details><summary>{bi('原始回答', 'Raw replies')}</summary>{''.join(raw)}</details></details></div></article>")


def build(bench: Bench, models: dict[str, ModelSpec], run_dir: Path, scores: dict, out: Path,
          repo_url: str | None = None, suite_tabs: bool = False, bundle_url: str | None = None) -> Path:
    if bench.suite == VIDEO_SUITE:
        from nwb import video_report

        (out / "media").mkdir(parents=True, exist_ok=True)

        def clip(path: Path) -> str:
            shutil.copyfile(path, out / "media" / path.name)
            return f"media/{path.name}"

        page = video_report.render(bench, run_dir.name, scores, clip, repo_url=repo_url, bundle_url=bundle_url,
                                   suite_tabs=suite_tabs)
        (out / "index.html").write_text(page, encoding="utf-8")
        return out / "index.html"

    (out / "images").mkdir(parents=True, exist_ok=True)
    text = SUITE_TEXT[bench.suite]
    copied: dict[Path, str] = {}

    def asset(src: Path) -> str:
        """Copy a benchmark image once per build, keyed by its path below bench/ so names never collide."""
        if src not in copied:
            stem = src.relative_to(bench.root / "bench").with_suffix("").as_posix()
            copied[src] = _copy_image(src, out, f"images/bench/{stem}")
        return copied[src]

    def generated(s: dict) -> str | None:
        if not s["images"]:
            return None
        stem = "images/" + Path(s["target"]).with_suffix("").as_posix().removeprefix("imagegen/")
        return _copy_image(run_dir / s["images"][0], out, stem)

    img_samples = scores["samples"]["imagegen"]
    und_samples = scores["samples"]["understanding"]
    meta_of = {s["target"]: _record(run_dir, s["target"]).get("meta", {}) for s in img_samples + und_samples}

    def label(m: str) -> str:
        return scores.get("labels", {}).get(m, models[m].label if m in models else m)

    boards = scores.get("leaderboards", {})
    vision_order = [r["model"] for r in boards.get("visual_understanding", [])]
    # An image item is shown when it or its no-image control has a sample.
    sampled = {s.get("control_for") or s["item"] for s in und_samples}
    keyed = [i for i in bench.items if i.modality == "vision" and i.answers and i.id in sampled]
    state_keyed = [i for i in bench.state_items if i.modality == "vision" and i.id in sampled]
    core_tiers = [t for t in bench.tiers.values() if any(t.id == s["tier"] for s in img_samples)]
    state_samples = [s for s in img_samples if s["state"]]
    # Image generation and state transfer are experimental side tracks, kept after the understanding results.
    sections = ["rankings", "casebook", "understanding", "efficiency", "gallery", "states", "models", "judges"]
    present = {"rankings": True, "casebook": bool(keyed), "gallery": bool(core_tiers), "states": bool(state_samples),
               "understanding": bool(und_samples), "efficiency": True, "models": True, "judges": bool(scores.get("judge_health"))}
    nav_text = {"rankings": ("排名", "Ranking"), "casebook": ("图鉴", "Casebook"), "gallery": ("图像生成", "Image gen"),
                "states": ("姿势迁移", "Transfer"), "understanding": ("理解", "Understanding"), "models": ("模型", "Models"),
                "judges": ("评审", "Judges"), "efficiency": ("效率", "Efficiency")}

    revision = _revision(bench.root)
    # Link the documentation of the exact commit the results were built from.
    blob = f"{repo_url}/blob/{revision.split()[0]}" if repo_url and revision else None
    html = [_head(*text["name"]) + f"<style>{FUN_CSS}</style>"]
    links = "".join(f"<a href='#{s}'>{bie(nav_text[s])}</a>" for s in sections if present[s])
    links += f"<a href='{e(blob, quote=True)}/docs/methodology.md'>{bi('方法', 'Methodology')}</a>" if blob else ""
    if bundle_url:
        links += f"<a href='{e(bundle_url, quote=True)}'>{bi('下载原始结果', 'Download raw results')}</a>"
    html.append(_header(bench.suite, links, suite_tabs))

    # --- hero ---
    stamp = (e(collection_text(scores)) + f" · suite <code>{e(bench.suite)}</code> · run <code>{e(run_dir.name)}</code>"
             f" · {datetime.date.today().isoformat()}")
    stamp += f" · revision <code>{e(revision)}</code>" if revision else ""
    flags = _annotator_flags(bench, models)
    faces = _faces(bench.root, asset)
    vc = _vendor_color(models)
    ranked = [r for r in boards.get("visual_understanding", []) if r["rank"] is not None and r["score"] is not None]
    nemesis = _nemeses(bench, scores, asset) if keyed else {}
    avatar = _avatars(ranked, faces, nemesis, vc)
    champ = _champ(ranked, len(boards.get("visual_understanding", [])) - 1, label, faces, text["name"])
    html.append(f"<div class=nl-hero><div><h1>{bie(text['name'], True)}</h1><p class=lede>{bie(text['intro'], True)}</p>"
                f"<span class=badge>{e(__version__)} {bi('首个版本', 'First release')}</span> <span class=stamp>{stamp}</span>"
                f"</div>{champ}</div>")
    shown = [st for st in _stickers(bench, bench.suite, asset) if st[1] != "#understanding" or und_samples]
    quiz = _quiz_items(bench, scores, asset, label, vc) if keyed else []
    html.append(_belt(shown, bi(f"本页考题 · {len(shown)} 张，点一张看谁栽了",
                                f"This page's test images · {len(shown)}. Click one to see who missed it"),
                      _danmaku(ranked, label, {}, set(flags), quiz, 0)))
    counts = (f"共 {len(img_samples)} 个生成样本、{len(und_samples)} 条回答。" if img_samples
              else f"共 {len(und_samples)} 条回答。")
    counts_en = (f"{len(img_samples)} generation samples and {len(und_samples)} answers. " if img_samples
                 else f"{len(und_samples)} answers. ")
    html.append(
        f"<div class=note><span class=zh>0.1.0 版结果：{counts}"
        "自由回答与标准图像生成优先采用其他厂商的 LLM 评审；没有独立评审时使用现有评审。看图核对题按答案键本地计分。"
        "方括号是 95% 自助法区间，名次范围表示重抽样时名次的波动；区间大幅重叠的模型不宜硬分高下。"
        "只有在同一设置下完整跑完固定题组的模型才有名次。</span><span class=en><br>"
        f"Release 0.1.0 results: {counts_en}"
        "Free-form answers and standard generation prefer LLM judges from other vendors, falling back to available judges; "
        "answer-keyed checks are scored locally. "
        "Brackets show 95% bootstrap intervals, and the rank range shows how a rank moves under resampling; "
        "models whose intervals largely overlap are not clearly ordered. "
        "Only models that complete the fixed panel under one setting are ranked.</span>"
        f" {_annotation_note(bench)}</div>")
    profiles = collection_profiles_text(scores)
    if profiles:
        html.append(f"<p class=note>{e(profiles)}</p>")

    body = {"efficiency": efficiency_section(scores, label)}
    # --- rankings ---
    panel_animals = bench.select_animals("default")
    vision_items = [i for i in bench.items if i.modality == "vision"]
    grounding = sum(1 for i in vision_items if i.answers)
    joint = (bi("七项全部答对才得分。", "All seven fields must be correct for a sample to score.")
             if bench.suite == "naihub-v1" else "")
    judge_label = lambda m: models[m].label if m in models else m
    total = sum(INDEX_WEIGHTS.values())
    weight = (f"<span class=zh>计入奶蛙指数，权重 {INDEX_WEIGHTS[bench.suite]}/{total}。</span>"
              f"<span class=en>Weight {INDEX_WEIGHTS[bench.suite]}/{total} in the "
              f"<a href='{_suite_href(bench.suite, 'index')}'>NaiWai Index</a>. </span>" if suite_tabs else "")
    body["rankings"] = (
        f"<h2 id=rankings>{bi(e(text['name'][0]) + '排名', e(text['name'][1]) + ' ranking')}</h2>"
        + _forest(ranked, label, vc, faces) + "<div class=panel>"
        f"<p class=muted><span class=zh>固定题组：{len(vision_items)} 道看图题（{len(vision_items) - grounding} 道自由回答识别、"
        f"{grounding} 道按答案键计分的视觉核对）。文字知识与无图对照只作诊断。</span>{joint}<span class=en><br>Fixed panel: "
        f"{len(vision_items)} image-input tasks ({len(vision_items) - grounding} free-form recognition, {grounding} "
        "answer-keyed grounding checks). Text knowledge and no-image controls are diagnostics.</span></p>"
        + _ranking(boards.get("visual_understanding", []), label, flags, judge_label, len(vision_items) > grounding,
                   avatar, vc)
        + f"</div><p class=muted>{weight}<span class=zh>有缺失、失败、未评分或不合格格子的模型不参与排名；×N 为每格重复次数。</span>"
        "<span class=en>Missing, failed, unjudged, or ineligible cells leave a model unranked; ×N is "
        "repetitions per cell.</span></p>"
        + f"<p class=muted>{UNCERTAINTY_NOTE}</p>"
        + f"<p class=muted>{e(stale_text(scores))}Collection revisions: "
          f"{e(', '.join(scores.get('collection', {}).get('revisions', [])) or 'unrecorded')}.</p>")

    # --- casebook ---
    if keyed:
        body["casebook"] = (
            f"<h2 id=casebook>{bi('图鉴', 'Casebook')}</h2>"
            "<p><span class=zh>每张图都问同一个问题，要求按固定标签返回 JSON，再在本地与答案键逐项比对。色条每格代表一个模型"
            "（按视觉理解排名排序）：绿色为全部答对，红色为至少错一项。展开卡片可看每个模型错在哪里，以及原始回答。</span>"
            "<span class=en><br>Every image gets the same question, answered as JSON with fixed labels and compared "
            "field by field with a local key. Each strip segment is one model, in visual-ranking order: green means "
            "every field is right, red means at least one miss. Open a card for each model's misses and raw "
            "replies.</span></p>" + _casebook(keyed, und_samples, vision_order, label, asset))

    # --- image generation ---
    summary = scores["imagegen"]
    by_cell = {(s["model"], s["animal"], s["tier"]): s for s in sorted(img_samples, key=lambda s: -s["rep"])}
    img_models = sorted({s["model"] for s in img_samples}, key=lambda m: (-(summary.get(m, {}).get("overall") or 0), m))
    if core_tiers:
        part = [f"<h2 id=gallery>{bi('图像生成（实验）', 'Experimental · image generation')}</h2>"
                "<p><span class=zh>让模型画“⟨动物⟩版的大笑奶龙”，提示词分五档。评审对照原图，按 9 项加权视觉特征打分，"
                "再乘以能否认出目标动物（0–100）。这是实验项目，不计入奶蛙指数。</span><span class=en><br>Models draw an "
                "animal version of the meme from five prompt tiers. Judges compare each image with the reference on "
                "nine weighted visual traits, scaled by whether the target animal is recognizable (0–100). This "
                "experimental track does not enter the NaiWai Index.</span></p>",
                f"<h3>{bi('图像生成排名', 'Image generation ranking')}</h3>"
                f"<p class=muted><span class=zh>固定题组：{len(panel_animals)} 种动物 × {len(bench.tiers)} 档提示词；"
                "只计入核实为原样传递的提示词，服务商拒绝生成记 0 分。</span><span class=en><br>Fixed panel: "
                f"{len(panel_animals)} animals × {len(bench.tiers)} prompt tiers; verified verbatim prompts only. "
                "Provider refusals score 0.</span></p>"
                + _ranking(boards.get("imagegen", []), label, {}, judge_label),
                f"<details><summary>{bi('提示词', 'Prompts')}</summary><table><tr><th>{bi('档位', 'Tier')}</th>"
                f"<th>{bi('提示词（以猫为例）', 'Prompt (cat)')}</th></tr>"]
        cat = bench.animals.get("cat") or next(iter(bench.animals.values()))
        for t in core_tiers:
            extra = bi("（附原图）", "(+ reference image)") if t.reference else ""
            part.append(f"<tr><td><b>{bi(e(t.title_zh), e(t.title_en))}</b><br><span class=muted>{e(t.id)}</span></td>"
                        f"<td class=ans>{e(t.render(cat))}{extra}</td></tr>")
        part.append("</table></details>")
        for a in [a for a in bench.animals if any(s["animal"] == a and not s["state"] for s in img_samples)]:
            animal = bench.animals[a]
            part.append(f"<h3>{bi(e(animal.zh), e(animal.en))}</h3><div class='scroll card-table'>"
                        "<table class=gallery><tr><th style='width:150px'></th>"
                        + "".join(f"<th>{bi(e(t.title_zh), e(t.title_en), True)}</th>" for t in core_tiers)
                        + "</tr>")
            for m in img_models:
                cells = []
                for t in core_tiers:
                    s = by_cell.get((m, a, t.id))
                    cells.append(_image_cell(s, s and generated(s), f"{label(m)} {t.id} {a}",
                                             meta=s and meta_of[s["target"]]))
                part.append(f"<tr><td><b>{e(label(m))}</b></td>{''.join(cells)}</tr>")
            part.append("</table></div>")
        part.append(f"<h3>{bi('诊断汇总', 'Diagnostics')}</h3><div class='scroll card-table'><table><tr><th>{bi('模型', 'Model')}</th>"
                    f"<th class=n>{bi('已有格子均分', 'Available-cell mean', True)}</th>"
                    + "".join(f"<th class=n>{bi(e(t.title_zh), e(t.title_en))}</th>" for t in core_tiers)
                    + f"<th class=n>{bi('知识比率', 'Knowledge ratio', True)}</th></tr>")
        for m in img_models:
            if m not in summary:
                continue
            s = summary[m]
            part.append(f"<tr><td>{e(label(m))}</td>{_heat(s['overall'])}"
                        + "".join(_heat(s["tiers"].get(t.id, {}).get("overall")) for t in core_tiers)
                        + f"<td class=n>{fmt(s['knowledge_ratio'], 2)}</td></tr>")
        part.append("</table></div><p class=muted><span class=zh>知识比率 = 两个“只给梗名”档的均分 ÷ “详细描述”档的均分，只比较三档都有结果的相同动物；"
                    "它反映对提示词详细程度的敏感度，不是“认识这个梗”的概率。诊断均分可能与固定排名题组不同。</span>"
                    "<span class=en> Knowledge ratio = mean of both name tiers ÷ detailed-description tier, on "
                    "matched animals only. It is prompt sensitivity, not a calibrated probability of knowledge. "
                    "Diagnostic means may differ from the fixed ranking panel.</span> " + HEAT_NOTE + "</p>")
        body["gallery"] = "\n".join(part)

    # --- optional state transfer ---
    if state_samples:
        part = [f"<h2 id=states>{bi('姿势迁移（可选，不计分）', 'Optional state transfer · unscored')}</h2>"
                "<p><span class=zh>把奶蛙源图的可见表情、动作和姿势迁移到别的动物身上。每张源图有两种条件："
                "只给固定的文字描述，或附上源图。这部分不由 LLM 评分，也不计入排名，请对照源图分别查看表情、动作、"
                "动物辨识度和渲染风格。</span><span class=en><br>Visible expressions, gestures, and postures from 奶蛙 source "
                "images are transferred to other animals, either from a fixed text description or from the attached "
                "source image. These images receive no LLM grades and do not enter either ranking; compare expression, "
                "gesture, animal identity, and render style with the source by eye.</span></p>"]
        state_tiers = defaultdict(dict)
        for t in bench.state_tiers.values():
            if any(s["tier"] == t.id for s in state_samples):
                state_tiers[t.state]["reference" if t.reference else "described"] = t
        state_animals = [a for a in bench.animals if any(s["animal"] == a for s in state_samples)]
        state_models = sorted({s["model"] for s in state_samples})
        cat = bench.animals.get("cat") or next(iter(bench.animals.values()))
        for state, conditions in state_tiers.items():
            any_tier = next(iter(conditions.values()))
            source = asset(any_tier.reference_image)
            title_zh, title_en = any_tier.title_zh.split(" · ")[0], any_tier.title_en.split(" · ")[0]
            columns = [(a, c, conditions[c]) for a in state_animals for c in CONDITION if c in conditions]
            rows = []
            for m in state_models:
                cells = []
                for a, _, t in columns:
                    s = by_cell.get((m, a, t.id))
                    cells.append(_image_cell(s, s and generated(s), f"{label(m)} {t.id} {a}", scored=False,
                                             meta=s and meta_of[s["target"]]))
                rows.append(f"<tr><td><b>{e(label(m))}</b></td>{''.join(cells)}</tr>")
            prompts = "".join(f"<tr><td style='width:120px'><b>{bie(CONDITION[c])}</b></td>"
                              f"<td class=ans>{e(t.render(cat))}</td></tr>"
                              for c, t in conditions.items())
            part.append(
                f"<div class=state id='state-{e(state)}'><figure><a href='{e(source)}'><img loading=lazy decoding=async src='{e(source)}' "
                f"alt='Source: {e(state)}'></a><figcaption>{bi(e(title_zh), e(title_en))}"
                f"</figcaption><span class=muted>{bi('源图', 'Source')}</span></figure><div style='min-width:0'>"
                "<div class=scroll><table class=gallery><tr><th style='width:130px'></th>"
                + "".join(f"<th>{bi(f'{e(bench.animals[a].zh)} · {CONDITION[c][0]}', f'{e(bench.animals[a].en)} · {CONDITION[c][1]}', True)}</th>"
                          for a, c, _ in columns)
                + f"</tr>{''.join(rows)}</table></div><details><summary>{bi('提示词', 'Prompts')}</summary><table>{prompts}"
                "</table></details></div></div>")
        body["states"] = "\n".join(part)

    # --- understanding ---
    if und_samples:
        part = [f"<h2 id=understanding>{bi('理解诊断', 'Understanding diagnostics')}</h2>"
                "<p><span class=zh>不允许联网或使用工具。自由回答的识别题和文字题对照有出处的事实，由评审团打分，每条言之凿凿的幻觉扣 10 分；"
                "视觉核对题按答案键在本地计分。</span><span class=en><br>No web or tools. Recognition and text answers are "
                "scored by the judge panel against sourced facts, with 10 points off per confident hallucination; "
                "structured checks use local answer keys.</span></p>"]
        for states in (False, True):
            selected = [s for s in und_samples if bool(s.get("state")) == states]
            if not selected:
                continue
            usum = scores.get("state_understanding" if states else "understanding", {})
            if states:
                part.append(f"<h3>{bi('表情状态提取（可选，按答案键计分）', 'Optional state extraction · answer-keyed')}"
                            "</h3><p class=muted><span class=zh>同一提问分别在有图和无图时作答，按所选题组的类别与可见特征答案键计分；"
                            "不影响任何排名。</span><span class=en> The same question with and without the source image, "
                            "scored against the selected suite's answer keys. Not part of either "
                            "ranking.</span></p>")
            part.append(_summary_table(usum, label))
            part.append(_field_heatmap(usum, label))
            if states:
                part.append("<div style='margin-top:14px'></div>"
                            + _casebook(state_keyed, selected, vision_order, label, asset))
                continue
            by_item = defaultdict(list)
            for s in selected:
                by_item[s["item"]].append(s)
            free = [i for i in bench.items if i.id in by_item and not i.answers]
            if free:
                part.append(f"<h3>{bi('自由回答', 'Free-form answers')}</h3>")
            for item in free:
                shown = "".join(f"<img loading=lazy decoding=async src='{e(asset(p))}' style='max-width:140px;border-radius:8px' alt=''>"
                                for p in item.images)
                # Prompts keep their own language whichever page language is chosen.
                lang = "zh-CN" if item.lang == "zh" else "en"
                part.append(f"<details><summary>{e(item.id)} · <span lang={lang}>{e(item.prompt[:60])}</span></summary>"
                            f"{shown}<p class=muted lang={lang}>{e(item.prompt)}</p><table>")
                for s in sorted(by_item[item.id], key=lambda s: (-(s["score"] or 0), s["model"])):
                    bad = "".join(f"<div class=tag>✗ {e(h)}</div>" for h in s["hallucinations"][:3])
                    part.append(f"<tr><td style='width:150px'><b>{e(label(s['model']))}</b><br><span class=score>"
                                f"{fmt(s['score'])}</span></td><td class=ans>{e(s['answer'])}{bad}</td></tr>")
                part.append("</table></details>")
        body["understanding"] = "\n".join(part)

    # --- models ---
    roles = defaultdict(set)
    for s in img_samples:
        roles[s["model"]].add(("图像生成", "Image generation"))
    for s in und_samples:
        roles[s["model"]].add(("理解", "Understanding"))
    for j in scores["judges"]:
        roles[j].add(("评审", "Judge"))
    for name in roles.keys() & flags.keys():
        roles[name].add(("答案键标注", "Key annotator"))
    first_meta = {}
    for s in img_samples + und_samples:
        first_meta.setdefault(s["model"], meta_of[s["target"]])
    part = [f"<h2 id=models>{bi('参测模型', 'Models')}</h2><div class='scroll card-table'><table><tr><th>{bi('模型', 'Model')}</th>"
            f"<th>{bi('角色', 'Role')}</th><th>{bi('调用方式', 'Access')}</th><th>{bi('图像来源凭证', 'C2PA provenance')}</th></tr>"]
    for m in sorted(roles, key=lambda m: (min(roles[m]), m)):
        meta = first_meta.get(m, {})
        c2pa = _c2pa(meta) if any(r[1] == "Image generation" for r in roles[m]) else "–"
        part.append(f"<tr><td><b>{e(label(m))}</b><br><span class=muted>{e(m)}</span></td>"
                    f"<td>{'<br>'.join(bie(r) for r in sorted(roles[m]))}</td><td>{_access(models.get(m), meta)}</td><td>{c2pa}</td></tr>")
    part.append("</table></div><p class=muted><span class=zh>图片内嵌的 C2PA 内容凭证声明的生成器：OpenAI 标注为 "
                "<code>ChatGPT · gpt-image</code>，Google 只标注“由 Google 生成式 AI 创建”并加有 SynthID 水印，"
                "两家都未公开更细的版本号。图像生成由 Agent 中转：上表“调用方式”中的模型负责把提示词原样交给图像工具，"
                "内容凭证仅供参考，未验证签名；逐字核对的结果列于图片下方。</span><span class=en><br>Vendor-declared generators are read from each image's C2PA "
                "content credentials, which name only “ChatGPT · gpt-image” (OpenAI) and “Created by Google Generative AI” "
                "(Google); neither exposes a more specific image model version. Signatures are not verified. "
                "The listed relay model forwards prompts to the image tool; audit results appear under each image.</span></p>")
    body["models"] = "\n".join(part)

    # --- judges ---
    if present["judges"]:
        part = [f"<h2 id=judges>{bi('评审', 'Judges')}</h2><p><span class=zh>每个样本由其他厂商的评审打分后取平均；没有独立评审时使用现有评审。"
                "下表是评审的健康度：分数离散度太低说明评审分不出好坏，与其他评审差距太大说明意见不一致。</span>"
                "<span class=en><br>Each sample is averaged over judges from other vendors, falling back to the available "
                "panel when none are independent. Spread: how much a judge's scores vary; distance: how far it sits "
                "from the other judges.</span></p><div class='scroll card-table'><table>"
                f"<tr><th>{bi('评审', 'Judge')}</th><th>{bi('部分', 'Track')}</th><th class=n>{bi('样本', 'Samples')}</th>"
                f"<th class=n>{bi('离散度', 'Spread')}</th><th class=n>{bi('与其他评审差距', 'Distance')}</th></tr>"]
        for j, tracks in scores["judge_health"].items():
            for track, h in tracks.items():
                part.append(f"<tr><td>{e(label(j))}</td><td>{e(track)}</td><td class=n>{h['n']}</td>"
                            f"<td class=n>{fmt(h['spread'], 1)}</td><td class=n>{fmt(h['deviation'], 1)}</td></tr>")
        part.append("</table></div>")
        body["judges"] = "\n".join(part)

    html += [body[s] for s in sections if s in body]
    html.append(_peeker(faces) + FUN_JS + _footer(repo_url, blob))
    index = out / "index.html"
    index.write_text("\n".join(html), encoding="utf-8")
    return index


def _capability_profile(core_score: float | None, nh_score: float | None, idx_score: float | None) -> tuple[str, str]:
    """Short capability profile pill derived strictly from component scores."""
    if core_score is None or nh_score is None or idx_score is None:
        return bi("部分数据", "Partial"), ""
    if core_score >= 45 and nh_score >= 85:
        return bi("全能均衡", "Balanced"), "p-bal"
    if core_score >= 45 and nh_score < 85:
        return bi("识梗突出", "Meme-savvy"), "p-lore"
    if nh_score >= 80 and core_score < 45:
        return bi("看图强 · 识梗弱", "Eyes > Lore"), "p-eye"
    if idx_score >= 65:
        return bi("中坚档", "Solid"), ""
    return bi("基础档", "Entry"), ""


def _vendor_info(vendor: str) -> tuple[str, str]:
    """Return (filter_key, bilingual_html_label) for a model vendor."""
    names = {
        "openai": ("openai", "OpenAI"),
        "anthropic": ("anthropic", "Anthropic"),
        "google": ("google", "Google"),
        "alibaba": ("alibaba", "Qwen"),
        "moonshot": ("moonshot", "Kimi"),
        "deepseek": ("deepseek", "DeepSeek"),
        "zhipu": ("zhipu", "GLM"),
        "undisclosed": ("other", bi("其他", "Other")),
    }
    return names.get(vendor, (vendor or "other", e(vendor) if vendor else bi("其他", "Other")))


# Model makers' colors for data marks: distinct hues kept clear of the 奶龙 yellow that the page chrome uses.
VENDOR_COLOR = {"openai": "#2a211c", "anthropic": "#c8643f", "google": "#2e8b57", "alibaba": "#6a4bd6",
                "moonshot": "#138a8a", "deepseek": "#3456d1", "zhipu": "#9a5a8c", "other": "#9c8f80"}
# 奶龙 stickers from the benchmark's own stimuli, used as rank badges; image, crop, and hover text.
FACES = {"laugh": "reference/nailong_laugh.png", "smug": "stimuli/naiwa_smug.jpg",
         "facepalm": "stimuli/naiwa_facepalm.jpg", "glance": "stimuli/naiwa_glance.png",
         "folded": "stimuli/naiwa_folded_arms.jpg"}
MOOD_TITLE = {"laugh": "榜首：笑看所有对手 · #1, laughing at everyone else",
              "smug": "有答案键的看图题一张没栽，得意 · Missed no answer-keyed image, smug about it",
              "facepalm": "垫底：捂脸 · Last place, facepalming",
              "glance": "惊鸿一瞥 · A quick glance", "folded": "抱臂旁观 · Arms folded"}
SPREAD_TITLE = "名次范围较宽：区间大幅重叠，别硬比 · Wide rank range: intervals overlap, not clearly ordered"

FUN_CSS = """
.nl-hero{display:grid;grid-template-columns:minmax(0,1.3fr) minmax(320px,1fr);gap:28px;align-items:center}
.nl-hero h1{font-size:68px;line-height:1.02;margin:0 0 16px}.nl-hero h1 .en{display:block;font-size:.42em;margin-top:6px;color:var(--ink2)}
html[data-lang=en] .nl-hero h1 .en{font-size:1em;margin:0;color:var(--fg)}
.champ{position:relative;display:grid;grid-template-columns:148px minmax(0,1fr);gap:18px;align-items:center;background:var(--band);
border:1.5px solid var(--fg);border-radius:20px;padding:20px;box-shadow:5px 5px 0 var(--fg)}
.champ-face{all:unset;cursor:pointer;display:block;border-radius:50%}
.champ-face:focus-visible{outline:2px solid var(--fg);outline-offset:3px}
.champ img{display:block;width:148px;aspect-ratio:1;object-fit:cover;object-position:50% 18%;border-radius:50%;border:2px solid var(--fg);
background:#fff;transform-origin:50% 92%}
.bubble{position:absolute;top:-14px;left:96px;background:#fff;border:1.5px solid var(--fg);border-radius:14px;padding:1px 11px;
font:800 14px var(--sans);transform:rotate(-7deg);white-space:nowrap}
.champ-k{font:600 11px var(--mono);letter-spacing:.06em;color:var(--ink2);text-transform:uppercase}
.champ-m{font:700 17px/1.3 var(--sans);margin-top:2px}.champ-m .muted{color:var(--ink2)}
.champ-v{font:600 52px/1.05 var(--serif);margin:4px 0 2px;font-variant-numeric:tabular-nums}
.champ-v small{font:500 13px var(--mono);color:var(--ink2);margin-left:8px;letter-spacing:0}
.champ-s{font-size:12.5px;color:var(--ink2);line-height:1.45;margin-top:4px}.champ-s b{font-weight:600;color:var(--mouth)}
.ha{position:fixed;z-index:90;pointer-events:none;font:900 22px var(--sans);color:var(--mouth);-webkit-text-stroke:.5px #fff}
.cards{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px;margin:34px 0 0}
.mcard{background:var(--card);border:1px solid var(--line-2);border-radius:12px;padding:14px 16px 12px;min-width:0}
.mcard h3{display:flex;align-items:center;gap:8px;margin:0;font:600 18px var(--serif)}.mcard h3 a{color:inherit;text-decoration:none}
.mcard h3 a:hover{text-decoration:underline}
.mcard h3 i{flex:none;width:12px;height:12px;border:1.5px solid var(--fg);border-radius:3px;background:var(--sq)}
.mcard .hint{font:11px var(--mono);color:var(--muted);margin:3px 0 10px}
.hb{padding:4px 0 5px}
.hb span{display:flex;align-items:center;gap:6px;font-size:12.5px;line-height:1.3}
.hb em{flex:1;min-width:0;font-style:normal;overflow:hidden;white-space:nowrap;text-overflow:ellipsis}
.hb b{font:600 12px var(--mono);font-variant-numeric:tabular-nums}
.hb u{display:block;height:6px;margin-top:4px;border-radius:99px;background:var(--elev)}
.hb u i{display:block;height:100%;border-radius:99px;background:var(--vc)}
.ava.sm{width:20px;height:20px;border-width:1px}.hb .vdot{margin:0 5px}
.who-cell{display:flex;align-items:center;gap:10px}.who-cell>.vdot{margin:0 10px 0 10px}
.ava.laughing{transform-origin:50% 90%}
td.rr{font:12.5px var(--mono);color:var(--muted);white-space:nowrap}
.shrug{display:inline-block;font:600 10px var(--sans);color:var(--bad-ink);border:1px solid rgba(216,54,42,.35);border-radius:4px;padding:0 4px;margin-left:4px}
.chart-card{margin:14px 0 18px;background:var(--card);border:1px solid var(--line-2);border-radius:12px;padding:16px 18px}
.chart-card h3{margin:0;font:600 19px var(--serif)}.chart-card .hint{font-size:12.5px;color:var(--muted);margin:3px 0 8px}
.forest{display:block;width:100%;min-width:640px;height:auto}
.forest text{font:12px var(--sans);fill:var(--ink2)}.forest .fr{font:600 11px var(--mono);fill:var(--muted)}
.forest .fv{font:600 11.5px var(--mono);fill:var(--fg)}.forest .ft{font:11px var(--mono);fill:var(--muted)}
.forest .fg{stroke:var(--line);stroke-width:1}.forest .tie{fill:rgba(242,199,68,.2)}
.forest .flo{stroke:var(--mouth);stroke-width:1.2;stroke-dasharray:4 3}
.legend-row{display:flex;flex-wrap:wrap;gap:6px 16px;font-size:12px;color:var(--muted);margin-top:8px}
.legend-row span{display:inline-flex;align-items:center;gap:6px}
.sw-tie{display:inline-block;width:18px;height:11px;background:rgba(242,199,68,.45);border-radius:2px}
.sw-lo{display:inline-block;width:18px;border-top:1.5px dashed var(--mouth)}
.belt{margin:30px calc(50% - 50vw) 0;padding:14px 0 16px;background:var(--fg);overflow:hidden;position:relative}
.belt-stage{position:relative}
.belt-tag{margin:0 0 10px;padding:0 max(20px,calc(50vw - 600px));font:600 12px var(--mono);color:var(--band);letter-spacing:.04em}
.belt-track{display:flex;width:max-content}.belt-track.rev{margin-top:10px}
.belt-track>div{display:flex;gap:12px;padding-right:12px}
.belt a{display:block;flex:none;width:74px;height:74px;border-radius:12px;border:2px solid var(--band);background:#fff;overflow:hidden;
transform:rotate(var(--r));transition:transform .18s}
.belt a:hover,.belt a:focus-visible{transform:rotate(0) scale(1.35);position:relative;z-index:2;outline:none}
.belt img{display:block;width:100%;height:100%;object-fit:cover}
.ava.nem{border-radius:9px;object-position:50% 40%}
.ha.pic{width:56px;height:56px;border-radius:10px;border:2px solid var(--fg);object-fit:cover;background:#fff}
.roasts{display:flex;flex-wrap:wrap;gap:3px 5px;margin-top:4px}
.roast{display:inline-block;font:700 10.5px/1.5 var(--sans);color:var(--mouth);background:#ffe9a8;border:1px solid var(--fg);
border-radius:6px;padding:0 6px;transform:rotate(-2deg);cursor:help;white-space:nowrap}.roast:nth-child(2n){transform:rotate(1.5deg)}
.ava{transition:transform .15s}tr:hover .ava:not(.laughing){transform:rotate(-10deg) scale(1.18)}
.nores{display:flex;align-items:center;gap:14px;margin:14px 6px 4px;font-weight:600;color:var(--ink2)}
.nores[hidden],.quiz-res[hidden]{display:none}
.nores img{width:64px;height:64px;border-radius:50%;object-fit:cover;object-position:50% 25%;border:2px solid var(--fg)}
.peek{all:unset;position:fixed;right:22px;bottom:-14px;z-index:60;cursor:pointer;transform:translateY(115%);
transition:transform .35s cubic-bezier(.3,1.5,.5,1)}.peek.on{transform:none}
.peek:focus-visible img{outline:2px solid var(--fg);outline-offset:3px}
.peek img{display:block;width:86px;height:86px;border-radius:50%;object-fit:cover;object-position:50% 18%;border:2px solid var(--fg);
background:var(--band);box-shadow:3px 3px 0 var(--fg);transform-origin:50% 92%}
.peek-b{position:absolute;right:74px;bottom:70px;width:max-content;max-width:250px;background:#fff;border:1.5px solid var(--fg);
border-radius:14px 14px 3px 14px;padding:5px 11px;font:700 13px/1.4 var(--sans);color:var(--fg);box-shadow:2px 2px 0 var(--fg)}
.peek-b:empty{display:none}
.belt-tag{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:6px 14px}
.dm-ctl{display:inline-flex;align-items:center;gap:8px;font:12px var(--sans)}
.dm-tog,.dm-send button{appearance:none;border:1.5px solid var(--band);background:transparent;color:var(--band);font:700 12px var(--sans);
padding:3px 11px;border-radius:999px;cursor:pointer}.dm-tog[aria-pressed=true]{background:var(--band);color:var(--fg)}
.dm-send{display:inline-flex;gap:5px}.dm-send input{width:170px;background:rgba(255,255,255,.1);border:1.5px solid rgba(242,199,68,.6);color:#fff;
border-radius:999px;padding:3px 12px;font:12.5px var(--sans);outline:none}.dm-send input::placeholder{color:rgba(255,255,255,.55)}
.dm{position:absolute;inset:0;overflow:hidden;pointer-events:none;z-index:3}
.dm-i{position:absolute;left:0;white-space:nowrap;font:800 18px/1.3 var(--sans);color:#fff;will-change:transform;
text-shadow:0 0 2px #000,1px 1px 0 #000,-1px -1px 0 #000,1px -1px 0 #000,-1px 1px 0 #000}
.dm-i.hot{color:var(--band)}.dm-i.mine{border:2px solid var(--band);border-radius:8px;padding:0 8px;background:rgba(42,33,28,.55)}
.quiz{display:grid;grid-template-columns:minmax(220px,300px) minmax(0,1fr);gap:26px;align-items:center;margin:34px 0 0;
background:var(--band);border:1.5px solid var(--fg);border-radius:20px;padding:22px 26px;box-shadow:5px 5px 0 var(--fg)}
.quiz-pic{position:relative;perspective:900px}.quiz-pic a{display:block}
.quiz-pic img{display:block;width:100%;aspect-ratio:1;object-fit:contain;background:#fff;border:2px solid var(--fg);border-radius:16px;transform-origin:50% 50%}
.quiz-tag{position:absolute;top:-12px;left:-10px;background:var(--mouth);color:#fff;font:800 13px var(--sans);padding:3px 11px;border-radius:999px;
border:1.5px solid var(--fg);transform:rotate(-8deg)}.quiz-tag:empty{display:none}
.quiz-h{margin:0 0 6px}.quiz-h:before{display:none}
.quiz-q{font:600 17px/1.45 var(--sans);margin:0 0 12px}
.quiz-opts{display:flex;flex-wrap:wrap;gap:8px}
.quiz-opts button{appearance:none;border:1.5px solid var(--fg);background:var(--card);color:var(--fg);font:800 16px var(--sans);padding:9px 18px;
border-radius:14px;cursor:pointer;box-shadow:3px 3px 0 var(--fg);transition:transform .1s,box-shadow .1s}
.quiz-opts button:hover{transform:translate(-1px,-1px);box-shadow:4px 4px 0 var(--fg)}.quiz-opts button:active{transform:translate(2px,2px);box-shadow:1px 1px 0 var(--fg)}
.quiz-opts button.pick{background:var(--fg);color:var(--band)}.quiz-opts button.ans{outline:3px solid var(--red);outline-offset:2px}
.quiz-res{margin-top:14px;display:grid;grid-template-columns:76px minmax(0,1fr);gap:4px 14px;align-items:center}
.quiz-res>img{grid-row:span 2;width:76px;height:76px;border-radius:50%;object-fit:cover;object-position:50% 20%;border:2px solid var(--fg);background:#fff}
.quiz-big{font:600 30px/1.1 var(--serif)}.quiz-big small{font:700 14px var(--sans);color:var(--mouth);margin-left:8px}
.quiz-who{grid-column:1/-1;display:flex;flex-wrap:wrap;gap:4px 6px;margin-top:8px;font-size:12px}
.quiz-who b{font:700 11px var(--mono);color:var(--ink2);margin-right:2px;align-self:center}
.quiz-who span{display:inline-flex;align-items:center;gap:4px;background:var(--card);border:1px solid var(--line-2);border-radius:999px;padding:1px 8px}
.quiz-who span i{width:7px;height:7px;border-radius:50%}.quiz-who.no span{opacity:.75;text-decoration:line-through;text-decoration-color:var(--red)}
.quiz-foot{display:flex;flex-wrap:wrap;align-items:center;gap:8px 12px;margin:14px 0 0;font-size:12px}
@media(max-width:700px){.quiz{grid-template-columns:1fr;padding:18px}.quiz-pic{max-width:240px}.dm-send input{width:120px}}
@media print{.peek{display:none}}
@media(prefers-reduced-motion:reduce){.peek{transition:none}.ava{transition:none}.belt-stage{overflow-x:auto}.belt-track>div[aria-hidden=true]{display:none}}
@media(max-width:1080px){.cards{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media(max-width:860px){.nl-hero{grid-template-columns:1fr}.nl-hero h1{font-size:46px}}
@media(max-width:560px){.cards{grid-template-columns:1fr}.champ{grid-template-columns:96px minmax(0,1fr);gap:14px;padding:16px}
.champ img{width:96px}.champ-v{font-size:40px}.bubble{left:60px}
.peek{right:12px}.peek img{width:62px;height:62px}.peek-b{right:52px;bottom:52px;max-width:200px;font-size:12px}}
"""

# The page's jokes, all idle until used: clicking the laughing leader (or the corner 奶龙) bursts 哈 and test
# images; the corner 奶龙 appears once the hero scrolls away and mocks whichever model row is hovered (honestly:
# it hushes when the row's interval overlaps the leader's); five quick clicks on the logo rain every test image;
# and the tab title calls out (keeping the page's name) when the page is hidden. Motion is skipped under prefers-reduced-motion.
FUN_JS = """<script>(()=>{
const calm=matchMedia('(prefers-reduced-motion: reduce)'),zh=()=>document.documentElement.dataset.lang!=='en';
const pics=()=>[...document.querySelectorAll('.belt-track>div:first-child img')].map(x=>x.currentSrc||x.src);
const can=()=>!calm.matches&&!!document.body.animate;
// Looping motion (the laughing faces, the image belt) runs on Web Animations, not CSS animations, and only
// plays while its element is on screen.
function onScreen(el,anim){if(!('IntersectionObserver' in window))return;anim.pause();
new IntersectionObserver(es=>{es[es.length-1].isIntersecting?anim.play():anim.pause();}).observe(el);}
if(can()){document.querySelectorAll('.laughing,.peek img').forEach(el=>onScreen(el,el.animate(
[{transform:'rotate(-4deg) translateY(1px)'},{transform:'rotate(4deg) translateY(-2px)'}],
{duration:440,iterations:Infinity,direction:'alternate',easing:'ease-in-out'})));
document.querySelectorAll('.belt').forEach(belt=>{let seen=true,over=false,anims=[];
const sync=()=>anims.forEach(a=>seen&&!over?a.play():a.pause());
const start=()=>{anims.forEach(a=>a.cancel());anims=[...belt.querySelectorAll('.belt-track')].map(t=>{
const first=t.firstElementChild,w=first?first.offsetWidth:0;if(!w)return null;
const need=Math.max(2,Math.ceil(belt.clientWidth/w)+1);
while(t.children.length<need){const c=first.cloneNode(true);c.setAttribute('aria-hidden','true');
c.querySelectorAll('a').forEach(a=>a.tabIndex=-1);t.appendChild(c);}
const n=t.children.length;return t.animate([{transform:'translateX(0)'},{transform:`translateX(-${100/n}%)`}],
{duration:Math.max(40000,Math.round(w*90)),iterations:Infinity,easing:'linear',
direction:t.classList.contains('rev')?'reverse':'normal'});}).filter(Boolean);sync();};
start();let bw=belt.clientWidth;
addEventListener('resize',()=>{if(Math.abs(belt.clientWidth-bw)>40){bw=belt.clientWidth;start();}},{passive:true});
belt.addEventListener('mouseenter',()=>{over=true;sync();});belt.addEventListener('mouseleave',()=>{over=false;sync();});
if('IntersectionObserver' in window)new IntersectionObserver(es=>{seen=es[es.length-1].isIntersecting;sync();}).observe(belt);});}
function burst(el){if(!can())return;const r=el.getBoundingClientRect(),p=pics();
for(let i=0;i<18;i++){let h;if(p.length&&i%3===0){h=document.createElement('img');h.className='ha pic';h.alt='';
h.src=p[Math.floor(Math.random()*p.length)];}else{h=document.createElement('span');h.className='ha';h.textContent=i%5?'哈':'HA';}
h.style.left=(r.left+r.width/2)+'px';h.style.top=(r.top+r.height/3)+'px';document.body.appendChild(h);
const a=Math.random()*Math.PI*2,d=90+Math.random()*160;
h.animate([{transform:'translate(-50%,-50%) scale(.4)',opacity:1},{transform:`translate(calc(-50% + ${Math.cos(a)*d}px),calc(-50% + ${Math.sin(a)*d-60}px)) rotate(${(Math.random()-.5)*80}deg) scale(1.3)`,opacity:0}],
{duration:900+Math.random()*500,easing:'cubic-bezier(.2,.7,.3,1)'}).onfinish=()=>h.remove();}}
function rain(){if(!can())return;const p=pics();if(!p.length)return;
for(let i=0;i<Math.max(40,p.length);i++){const h=document.createElement('img');h.className='ha pic';h.alt='';h.src=p[i%p.length];
h.style.left=(Math.random()*96)+'vw';h.style.top='-80px';document.body.appendChild(h);
h.animate([{transform:'translateY(0) rotate(0)'},{transform:`translateY(${innerHeight+160}px) rotate(${(Math.random()-.5)*720}deg)`}],
{duration:1800+Math.random()*1800,delay:Math.random()*1200,easing:'cubic-bezier(.45,0,.85,.55)'}).onfinish=()=>h.remove();}}
function laughOut(){try{if(!('speechSynthesis' in window))return;speechSynthesis.cancel();
const u=new SpeechSynthesisUtterance(zh()?'哈哈哈哈哈哈哈哈':'ha ha ha ha ha ha');u.lang=zh()?'zh-CN':'en-US';u.rate=1.4;u.pitch=1.9;speechSynthesis.speak(u);}catch(_e){}}
const champ=document.getElementById('nwbLaugh');if(champ)champ.addEventListener('click',()=>{burst(champ);laughOut();});
const pk=document.getElementById('nwbPeek');
if(pk){const say=pk.querySelector('.peek-b');let idle=0;
const set=(t,ms)=>{say.textContent=t;clearTimeout(idle);if(ms)idle=setTimeout(()=>{say.textContent='';},ms);};
const hero=document.querySelector('.champ');
if(hero&&'IntersectionObserver' in window)new IntersectionObserver(es=>pk.classList.toggle('on',!es[es.length-1].isIntersecting)).observe(hero);
else pk.classList.add('on');
pk.addEventListener('click',()=>{burst(pk);laughOut();const l=zh()?['哈哈哈哈哈','笑死我了','还往下翻？','别点了，笑不动了','哈哈，谁也甩不开谁']:['HAHAHAHA','I can’t breathe','Still scrolling?','Stop, I can’t laugh any harder','HAHA, nobody pulls clear'];
set(l[Math.floor(Math.random()*l.length)],2600);});
let last=null;document.addEventListener('mouseover',ev=>{const r=ev.target.closest&&ev.target.closest('[data-roast]');
if(!r||r===last||!pk.classList.contains('on'))return;last=r;const n=r.dataset.label,v=r.dataset.s;
set(r.dataset.rank==='1'?(zh()?`看，${n}，是我！哈哈哈`:`Look, ${n}. That’s me! HAHA`)
:r.dataset.tie==='1'?(zh()?`${n} 才 ${v}，哈哈……等等，它的区间够到我了，嘘`:`${n}, only ${v}. HA… wait, its interval reaches mine. Shh`)
:(zh()?`${n} 才 ${v}，哈哈哈哈哈`:`${n}, only ${v}. HAHAHAHA`),3200);});
addEventListener('scroll',()=>{if(innerHeight+scrollY>=document.documentElement.scrollHeight-6)set(zh()?'到底了。笑累了，歇会儿':'The end. Laughed myself out',3200);},{passive:true});}
const brand=document.querySelector('.brand');let n=0,t0=0;
if(brand)brand.addEventListener('click',ev=>{if(new URL(brand.href,location.href).pathname!==location.pathname)return;
ev.preventDefault();scrollTo({top:0,behavior:calm.matches?'auto':'smooth'});const now=Date.now();n=now-t0<1500?n+1:1;t0=now;if(n>=5){n=0;rain();}});
let saved='';document.addEventListener('visibilitychange',()=>{if(document.hidden){saved=document.title;
document.title=(zh()?'奶龙：别走！· ':'Nailong: come back! · ')+saved;}else if(saved){document.title=saved;saved='';}});
document.querySelectorAll('.belt').forEach(belt=>{const src=belt.querySelector('.dm-data'),layer=belt.querySelector('.dm');if(!src||!layer)return;
const lines=JSON.parse(src.textContent),tog=belt.querySelector('.dm-tog'),form=belt.querySelector('.dm-send');
let on=!calm.matches,seen=true,k=0;try{on=on&&localStorage.getItem('nwb-dm')!=='off';}catch(_e){}const lanes=[0,0,0,0,0];
const label=()=>{tog.setAttribute('aria-pressed',String(on));tog.textContent=zh()?(on?'弹幕 开':'弹幕 关'):(on?'Comments on':'Comments off');};
function fly(text,cls){if(!layer.animate||calm.matches)return;const s=document.createElement('span');s.className='dm-i'+(cls?' '+cls:'');s.textContent=text;layer.appendChild(s);
const h=layer.clientHeight,use=lanes.slice(0,Math.max(1,Math.min(lanes.length,Math.floor(h/26)))),now=performance.now();
const free=use.findIndex(t=>t<=now),lane=free>=0?free:use.indexOf(Math.min(...use));
s.style.top=(use.length>1?lane*(h-26)/(use.length-1):Math.max(0,(h-26)/2))+'px';
const w=layer.clientWidth,sw=s.offsetWidth,speed=120+Math.random()*60,dur=(w+sw)/speed*1000;lanes[lane]=now+(sw+70)/speed*1000;
s.animate([{transform:`translateX(${w}px)`},{transform:`translateX(${-sw-10}px)`}],{duration:dur,easing:'linear'}).onfinish=()=>s.remove();}
function tick(){if(on&&seen&&!document.hidden){const l=lines[k++%lines.length];fly(zh()?l[0]:l[1],l[2]);}setTimeout(tick,900+Math.random()*900);}
if('IntersectionObserver' in window)new IntersectionObserver(es=>{seen=es[es.length-1].isIntersecting;}).observe(belt);
if(tog){label();tog.addEventListener('click',()=>{on=!on;try{localStorage.setItem('nwb-dm',on?'on':'off');}catch(_e){}label();if(!on)layer.textContent='';});
document.addEventListener('click',ev=>{if(ev.target.closest&&ev.target.closest('.lang button'))setTimeout(label,0);});}
if(form)form.addEventListener('submit',ev=>{ev.preventDefault();const i=form.querySelector('input'),t=(i.value||'').trim();if(!t)return;
if(!on){on=true;label();}fly(t,'mine');i.value='';});
setTimeout(tick,400);});
const qd=document.getElementById('nwbQuizData');
if(qd){const Q=JSON.parse(qd.textContent),img=document.getElementById('nwbQuizImg'),link=document.getElementById('nwbQuizLink'),tag=document.getElementById('nwbQuizTag'),
qq=document.getElementById('nwbQuizQ'),opts=document.getElementById('nwbQuizOpts'),res=document.getElementById('nwbQuizRes');
let cur=null,last=-1;
function ask(){let i=Math.floor(Math.random()*Q.q.length);if(Q.q.length>1&&i===last)i=(i+1)%Q.q.length;last=i;cur=Q.q[i];
const n=cur.right.length+cur.wrong.length,cut=[0,Math.round(n/4),Math.round(n/2),Math.round(3*n/4),n];
const bins=[[0,cut[1]],[cut[1]+1,cut[2]],[cut[2]+1,cut[3]],[cut[3]+1,n]].filter(b=>b[0]<=b[1]);
img.src=cur.img;link.href=cur.href;tag.textContent=zh()?cur.zh:cur.en;res.hidden=true;res.textContent='';
if(!calm.matches&&img.animate)img.animate([{transform:'rotateY(90deg) scale(.9)'},{transform:'rotateY(0) scale(1)'}],{duration:420,easing:'cubic-bezier(.2,.9,.3,1.2)'});
qq.textContent=zh()?`这道题，${n} 个模型里有几个全答对了？`:`How many of ${n} models got this one fully right?`;
opts.textContent='';bins.forEach(b=>{const x=document.createElement('button');x.type='button';x.textContent=b[0]===b[1]?String(b[0]):`${b[0]}–${b[1]}`;
x.onclick=()=>reveal(b,x,bins);opts.append(x);});}
function reveal(b,btn,bins){const n=cur.right.length+cur.wrong.length,k=cur.right.length,ok=k>=b[0]&&k<=b[1],rate=k/n;
opts.querySelectorAll('button').forEach((x,i)=>{x.disabled=true;x.classList.toggle('pick',x===btn);x.classList.toggle('ans',k>=bins[i][0]&&k<=bins[i][1]);});
const lvl=rate<=.25?(zh()?'地狱题':'Hell mode'):rate<=.6?(zh()?'有点难':'Tricky'):rate<.9?(zh()?'正常题':'Fair'):(zh()?'送分题':'Free points');
const face=ok?Q.smug:(rate<=.25?Q.facepalm:Q.laugh);
const say=ok?(zh()?'猜对了！奶龙表示不服':'Right! Nailong is not amused'):(zh()?'猜错了，哈哈哈哈哈哈':'Wrong! HAHAHAHAHA');
res.textContent='';const f=document.createElement('img');f.src=face;f.alt='';
const big=document.createElement('div');big.className='quiz-big';big.textContent=`${k} / ${n}`;const sm=document.createElement('small');sm.textContent=lvl;big.append(sm);
const s2=document.createElement('div');s2.style.fontWeight='700';s2.textContent=say;
const who=(arr,cls,head)=>{const d=document.createElement('div');d.className='quiz-who'+(cls?' '+cls:'');const h=document.createElement('b');h.textContent=head;d.append(h);
arr.forEach(([nm,c])=>{const s=document.createElement('span'),i=document.createElement('i');i.style.background=c;s.append(i,nm);d.append(s);});
if(!arr.length){const s=document.createElement('span');s.textContent=zh()?'没有':'nobody';d.append(s);}return d;};
res.append(f,big,s2,who(cur.right,'',zh()?'全对：':'Right:'),who(cur.wrong,'no',zh()?'栽了：':'Missed:'));res.hidden=false;
if(!ok)burst(f);
else if(!calm.matches&&f.animate)f.animate([{transform:'scale(.4) rotate(-20deg)'},{transform:'scale(1) rotate(0)'}],{duration:380,easing:'cubic-bezier(.2,.9,.3,1.4)'});}
document.getElementById('nwbQuizNext').onclick=ask;ask();}
console.log('%c奶蛙bench%c 哈哈哈哈。连点左上角 logo 五下试试 · Click the logo five times','background:#f2c744;color:#2a211c;font:700 14px sans-serif;padding:2px 6px;border:1px solid #2a211c','color:#4a1a24;font:600 12px sans-serif');
})();</script>"""


def _peeker(faces: dict[str, str]) -> str:
    """The corner 奶龙 that peeks in once the leader card scrolls away (see FUN_JS)."""
    if "laugh" not in faces:
        return ""
    return (f"<button type=button class=peek id=nwbPeek aria-label='哈哈哈 · HAHAHA' title='{e(MOOD_TITLE['laugh'], quote=True)}'>"
            f"<span class=peek-b aria-live=polite></span><img src='{e(faces['laugh'])}' alt='' decoding=async></button>")


def _hover_attrs(row: dict, label, lead_lo: float | None) -> str:
    """Row attributes the corner 奶龙 reads when the row is hovered: name, score, rank, and whether the row's
    interval reaches the leader's lower bound."""
    if row.get("rank") is None or row.get("score") is None:
        return ""
    tie = int(row["rank"] != 1 and lead_lo is not None and bool(row.get("score_interval"))
              and row["score_interval"][1] >= lead_lo)
    return (f" data-roast data-label='{e(label(row['model']), quote=True)}' data-s='{row['score']:.1f}' "
            f"data-rank='{row['rank']}' data-tie='{tie}'")


def _lead_lo(rows: list[dict]) -> float | None:
    top = next((r for r in rows if r.get("rank") == 1 and r.get("score_interval")), None)
    return top["score_interval"][0] if top else None


def _roasts(ranked: list[dict], metrics: dict[str, tuple[float | None, float | None]], annotators: set[str],
            panel_n: int) -> dict[str, list[str]]:
    """奶龙's one-line verdicts, each a plain fact from the table (its hover text gives the number): who
    annotated its own answer keys, whose two component ranks disagree most, whose rank is least certain, and
    the priciest, cheapest, wordiest and tersest runs. At most three per model."""
    out: dict[str, list[str]] = defaultdict(list)

    def add(m: str, zh: str, en: str, why: str) -> None:
        if len(out[m]) < 3:
            out[m].append(f"<span class=roast title='{e(why, quote=True)}'>{bi(zh, en)}</span>")
    models = {r["model"] for r in ranked}
    for m in sorted(annotators & models):
        add(m, "自己出题自己考", "Grades own homework", "看图答案键由它标注 · It annotated the Visual detail answer keys")
    both = [r for r in ranked if all(r["components"].get(c, {}).get("score") is not None for c in ("core", "naihub-v1"))]
    pos = {c: {r["model"]: i + 1 for i, r in enumerate(sorted(both, key=lambda r: -r["components"][c]["score"]))}
           for c in ("core", "naihub-v1")}
    for r in both:
        m, c, v = r["model"], pos["core"][r["model"]], pos["naihub-v1"][r["model"]]
        if c - v >= 6:
            add(m, "眼尖但不懂梗", "Sharp eyes, no lore", f"看图第 {v}，识梗第 {c} · Visual detail #{v}, Meme ID #{c}")
        elif v - c >= 6:
            add(m, "懂梗但眼花", "Gets it, misses details", f"识梗第 {c}，看图第 {v} · Meme ID #{c}, Visual detail #{v}")
    spread = {r["model"]: r["rank_range"][1] - r["rank_range"][0] for r in ranked if r.get("rank_range")}
    if spread:
        m = max(spread, key=lambda k: (spread[k], k))
        rr = next(r for r in ranked if r["model"] == m)["rank_range"]
        add(m, "名次薛定谔", "Schrödinger’s rank", f"名次范围 {rr[0]}–{rr[1]}，全榜最宽 · Widest rank range, {rr[0]}–{rr[1]}")
    cost = {m: metrics[m][1] for m in models if metrics.get(m) and metrics[m][1]}
    toks = {m: metrics[m][0] for m in models if metrics.get(m) and metrics[m][0]}
    if len(cost) > 1:
        hi, lo = max(cost, key=cost.get), min(cost, key=cost.get)
        add(hi, "最烧钱", "Big spender", f"单轮 {panel_n} 题估算 ${cost[hi]:.2f}，全榜最贵 · ${cost[hi]:.2f} per pass, the priciest")
        add(lo, "最抠门", "Penny-pincher", f"单轮 {panel_n} 题估算 ${cost[lo]:.2f}，全榜最便宜 · ${cost[lo]:.2f} per pass, the cheapest")
    if len(toks) > 1:
        hi, lo = max(toks, key=toks.get), min(toks, key=toks.get)
        add(hi, "话痨", "Chatterbox", f"单轮输出 {toks[hi] / 1000:.1f}k token，全榜最多 · {toks[hi] / 1000:.1f}k output tokens per pass, the most")
        add(lo, "惜字如金", "Says little", f"单轮输出 {toks[lo] / 1000:.1f}k token，全榜最少 · {toks[lo] / 1000:.1f}k output tokens per pass, the fewest")
    return out


def _forest(rows: list[dict], label, vc, faces: dict[str, str]) -> str:
    """Forest plot of the ranked index: each model's score and 95% interval, rows whose interval reaches the
    leader's lower bound shaded, the leader drawn as the laughing 奶龙 and the last place facepalming."""
    rows = [r for r in rows if r.get("score_interval")]
    if not rows:
        return ""
    width, left, right, row_h, top = 1000, 318, 70, 30, 30
    lo_all = min(r["score_interval"][0] for r in rows)
    hi_all = max(r["score_interval"][1] for r in rows)
    x0, x1 = max(0, int(lo_all // 10) * 10), min(100, -int(-hi_all // 10) * 10)
    x = lambda v: left + (v - x0) / ((x1 - x0) or 1) * (width - left - right)
    height = top + len(rows) * row_h + 8
    lead_lo = rows[0]["score_interval"][0]
    out = [f"<svg class=forest viewBox='0 0 {width} {height}' role=img aria-label='95% intervals of the NaiWai Index'>"]
    for i, r in enumerate(rows):
        if r["score_interval"][1] >= lead_lo:
            out.append(f"<rect class=tie x=0 y='{top + i * row_h}' width='{width}' height='{row_h}' rx=4 />")
    for t in range(x0, x1 + 1, 10):
        out.append(f"<line class=fg x1='{x(t):.1f}' x2='{x(t):.1f}' y1='{top - 6}' y2='{height - 4}'/>"
                   f"<text class=ft x='{x(t):.1f}' y='{top - 12}' text-anchor=middle>{t}</text>")
    out.append(f"<line class=flo x1='{x(lead_lo):.1f}' x2='{x(lead_lo):.1f}' y1='{top - 4}' y2='{height - 4}'/>")
    last = rows[-1]["model"] if len(rows) > 3 else None
    for i, r in enumerate(rows):
        y = top + i * row_h + row_h / 2
        lo, hi = r["score_interval"]
        name = label(r["model"])
        short = name if len(name) <= 40 else name[:39] + "…"
        color = vc(r["model"])
        out.append(f"<g{_hover_attrs(r, label, lead_lo)}><title>{e(name)}: {r['score']:.1f} [{lo:.1f}–{hi:.1f}] · rank {e(rank_range(r))}</title>"
                   f"<text class=fr x=8 y='{y + 4:.1f}'>{r['rank']:02d}</text>"
                   f"<text x=40 y='{y + 4:.1f}'>{e(short)}</text>"
                   f"<line x1='{x(lo):.1f}' x2='{x(hi):.1f}' y1='{y:.1f}' y2='{y:.1f}' stroke='{color}' stroke-width=2.6 stroke-linecap=round />")
        face = "laugh" if i == 0 else "facepalm" if r["model"] == last else None
        if face and face in faces:
            out.append(f"<clipPath id=ff{i}><circle cx='{x(r['score']):.1f}' cy='{y:.1f}' r=11 /></clipPath>"
                       f"<image href='{e(faces[face])}' x='{x(r['score']) - 11:.1f}' y='{y - 11:.1f}' width=22 height=22 "
                       f"preserveAspectRatio='xMidYMin slice' clip-path='url(#ff{i})'/>"
                       f"<circle cx='{x(r['score']):.1f}' cy='{y:.1f}' r=11 fill=none stroke='#2a211c' stroke-width=1.4 />")
        else:
            out.append(f"<circle cx='{x(r['score']):.1f}' cy='{y:.1f}' r=5.2 fill='{color}' stroke='#fffdf7' stroke-width=1.6 />")
        out.append(f"<text class=fv x='{x(hi) + 8:.1f}' y='{y + 4:.1f}'>{r['score']:.1f}</text></g>")
    ties = sum(1 for r in rows[1:] if r["score_interval"][1] >= lead_lo)
    return (
        f"<figure class=chart-card id=forest><h3>{bi('谁真的领先？', 'Who is really ahead?')}</h3>"
        f"<p class=hint>{bi(f'每条线是 95% 区间，点是分数。黄底的 <b class=ties-n>{ties}</b> 个模型区间够到了榜首的下界，和榜首在统计上分不开。', f'Each line is a 95% interval and each dot a score. The <b class=ties-n>{ties}</b> shaded models reach the leader’s lower bound: they are not clearly behind it.')}</p>"
        f"<div class=scroll>{''.join(out)}</svg></div>"
        f"<figcaption class=legend-row><span><i class=sw-tie></i>{bi('与榜首区间重叠', 'Overlaps the leader')}</span>"
        f"<span><i class=sw-lo></i>{bi(f'榜首区间下界 {lead_lo:.1f}', f'Leader’s lower bound {lead_lo:.1f}')}</span>"
        f"<span>{bi('颜色 = 厂商', 'Color = maker')}</span></figcaption></figure>")


def _case_no(item_id: str) -> str:
    """A readable item number for captions: the trailing digits of the id without leading zeros
    (`naihub_v1_024` → `24`), or "" when the id has none (`grounding.laugh`)."""
    digits = re.search(r"(\d+)$", item_id.split(".", 1)[-1])
    return str(int(digits.group(1))) if digits else ""


def _case_name(item_id: str, suite: str) -> tuple[str, str]:
    """Caption name of an item, (zh, en): 「看图第 24 题」 when its id ends in a number, else just 「识梗题」."""
    zh, en = SUITE_TEXT[suite]["name"]
    no = _case_no(item_id)
    return (f"{zh}第 {no} 题", f"{en} item {no}") if no else (f"{zh}题", f"a {en} item")


def _nemeses(bench: Bench, scores: dict, asset) -> dict[str, tuple[str, str]]:
    """Per model, the answer-keyed Visual detail image it got wrong that the most other models got right (its
    most embarrassing miss): (image path in the site, hover text)."""
    items = {i.id: i for i in bench.items if i.modality == "vision" and i.answers and i.images}
    first: dict[tuple[str, str], dict] = {}
    for smp in sorted(scores["samples"]["understanding"], key=lambda smp: smp["rep"]):
        if smp["item"] in items and smp.get("fields"):
            first.setdefault((smp["item"], smp["model"]), smp)
    right = {k: all(v == 100 for v in smp["fields"].values()) for k, smp in first.items()}
    solved = defaultdict(int)
    for (item, _), ok in right.items():
        solved[item] += ok
    models = {m for _, m in first}
    out = {}
    for m in models:
        misses = [item for (item, mm), ok in right.items() if mm == m and not ok]
        if not misses:
            continue
        worst = max(misses, key=lambda i: (solved[i], i))
        total = sum(1 for (i, _) in first if i == worst)
        zh, en = _case_name(worst, bench.suite)
        out[m] = (asset(items[worst].images[0]),
                  f"栽在{zh}：{total} 个模型里 {solved[worst]} 个答对了 · "
                  f"Missed {en}, which {solved[worst]} of {total} models got right")
    return out


def _quiz_items(bench: Bench, scores: dict, asset, label, vc) -> list[dict]:
    """Per answer-keyed image: who got every field right on its first repetition and who did not, for the
    「奶龙考你」 guessing card."""
    items = {i.id: i for i in bench.items if i.modality == "vision" and i.answers and i.images}
    first: dict[tuple[str, str], dict] = {}
    for smp in sorted(scores["samples"]["understanding"], key=lambda smp: smp["rep"]):
        if smp["item"] in items and smp.get("fields"):
            first.setdefault((smp["item"], smp["model"]), smp)
    out = []
    for iid, item in items.items():
        res = {m: all(v == 100 for v in smp["fields"].values()) for (i, m), smp in first.items() if i == iid}
        if not res:
            continue
        case = iid.split(".", 1)[-1]
        zh, en = _case_name(iid, bench.suite)
        who = lambda ok: sorted(([label(m), vc(m)] for m, r in res.items() if r == ok), key=lambda x: x[0])
        out.append({"img": asset(item.images[0]), "zh": zh, "en": en[0].upper() + en[1:],
                    "href": _suite_href("index", bench.suite) + f"#case-{case}", "right": who(True), "wrong": who(False)})
    return out


def _quiz_html(quiz: list[dict], faces: dict[str, str]) -> str:
    """「奶龙考你」: a random answer-keyed test image; the reader guesses how many models got it fully right,
    then the card flips to the answer, with who got it and who did not (see FUN_JS)."""
    if not quiz or "laugh" not in faces:
        return ""
    data = json.dumps({"q": quiz, "laugh": faces["laugh"], "smug": faces.get("smug", faces["laugh"]),
                       "facepalm": faces.get("facepalm", faces["laugh"])}, ensure_ascii=False).replace("</", "<\\/")
    return (f"<section class=quiz id=quiz aria-label='奶龙考你 · Quiz'><div class=quiz-pic><a id=nwbQuizLink href='#'>"
            f"<img id=nwbQuizImg alt='' decoding=async></a><span class=quiz-tag id=nwbQuizTag></span></div>"
            f"<div class=quiz-side><h2 class=quiz-h>{bi('奶龙考你', 'Nailong quiz')}</h2>"
            f"<p class=quiz-q id=nwbQuizQ></p><div class=quiz-opts id=nwbQuizOpts></div>"
            f"<div class=quiz-res id=nwbQuizRes hidden></div>"
            f"<p class=quiz-foot><button type=button class=st-btn id=nwbQuizNext>{bi('换一题 ↻', 'Another ↻')}</button>"
            f"<span class=muted>{bi('只按第一轮作答计：七项（看图）或答案键全部对上才算对。', 'First repetition only: right means every answer-keyed field matched.')}</span></p></div>"
            f"<script type=application/json id=nwbQuizData>{data}</script></section>")


def _sticker_src(ranked: list[dict], faces: dict[str, str], nemesis: dict[str, tuple[str, str]]) -> dict[str, list[str]]:
    """Model → [sticker image, hover text] for the ranking chart's bars: the image the model most embarrassingly
    missed, or the smug face when it missed none. The chart itself gives the laughing and facepalm faces to
    whichever bars come first and last under the metric shown, so they are not stored per model here."""
    out = {}
    for r in ranked:
        m = r["model"]
        if m in nemesis:
            out[m] = list(nemesis[m])
        elif nemesis and "smug" in faces:
            out[m] = [faces["smug"], MOOD_TITLE["smug"]]
    return out


DANMAKU_FILLER = [("哈哈哈哈哈哈哈", "HAHAHAHAHA"), ("前方高能", "Incoming!"), ("奶龙：我不是奶蛙", "Nailong: I'm not a frog"),
                  ("2333333", "lmaooo"), ("这就是 AI？", "This is AI?"), ("笑死，根本停不下来", "Can't stop laughing"),
                  ("考题比模型可爱", "The test images are cuter than the models"), ("弹幕护体", "Comment shield on"),
                  ("建议改名：奶龙看图大赛", "Rename it: Nailong Spotting Championship"), ("这图我也认不出", "I couldn't tell either")]


def _danmaku(ranked: list[dict], label, metrics: dict, annotators: set[str], quiz: list[dict], panel_n: int) -> list[list[str]]:
    """Scrolling comments for the test-image band: every hot line restates a number from the page; the rest
    are filler. Each entry is [zh, en, class]."""
    hot: list[list[str]] = []
    add = lambda zh, en: hot.append([zh, en, "hot"])
    if ranked:
        top = ranked[0]
        add(f"{label(top['model'])} 第一！{top['score']:.1f} 分，奶龙笑到打嗝", f"{label(top['model'])} is #1 at {top['score']:.1f}, Nailong is hiccuping")
        lo = (top.get("score_interval") or [top["score"]])[0]
        ties = sum(1 for r in ranked[1:] if r.get("score_interval") and r["score_interval"][1] >= lo)
        if ties:
            add(f"有 {ties} 个模型的区间够到榜首，第一名先别笑太早", f"{ties} models reach the leader's interval. Don't laugh yet, #1")
        if len(ranked) > 3:
            last = ranked[-1]
            add(f"{label(last['model'])} 垫底 {last['score']:.1f} 分，奶龙捂脸", f"{label(last['model'])} is last at {last['score']:.1f}. Facepalm")
    for m in sorted(annotators & {r["model"] for r in ranked}):
        add(f"{label(m)} 自己出的看图答案自己考，懂了", f"{label(m)} wrote the answer keys it's graded on. Got it")
    cost = {r["model"]: metrics[r["model"]][1] for r in ranked if metrics.get(r["model"]) and metrics[r["model"]][1]}
    toks = {r["model"]: metrics[r["model"]][0] for r in ranked if metrics.get(r["model"]) and metrics[r["model"]][0]}
    score = {r["model"]: r["score"] for r in ranked}
    if len(cost) > 1:
        hi, lo = max(cost, key=cost.get), min(cost, key=cost.get)
        add(f"{label(hi)} 跑一轮 {panel_n} 题要 ${cost[hi]:.2f}，钱包在哭", f"{label(hi)} costs ${cost[hi]:.2f} a pass. Wallet crying")
        add(f"{label(lo)} 一轮只要 ${cost[lo]:.2f}，抠门之王", f"{label(lo)}: ${cost[lo]:.2f} a pass. King of thrift")
    if len(toks) > 1:
        hi = max(toks, key=toks.get)
        add(f"{label(hi)} 一轮输出 {toks[hi] / 1000:.0f}k token，话痨实锤，才 {score[hi]:.1f} 分", f"{label(hi)} writes {toks[hi] / 1000:.0f}k tokens a pass for {score[hi]:.1f}")
    both = [r for r in ranked if all(r.get("components", {}).get(c, {}).get("score") is not None for c in ("core", "naihub-v1"))]
    pos = {c: {r["model"]: i + 1 for i, r in enumerate(sorted(both, key=lambda r: -r["components"][c]["score"]))} for c in ("core", "naihub-v1")}
    for r in both:
        c, v = pos["core"][r["model"]], pos["naihub-v1"][r["model"]]
        if c - v >= 6:
            add(f"{label(r['model'])} 看图第 {v}、识梗第 {c}：眼神好，梗是一点不懂", f"{label(r['model'])}: Visual #{v}, Meme ID #{c}. Sharp eyes, zero lore")
        elif v - c >= 6:
            add(f"{label(r['model'])} 识梗第 {c}、看图第 {v}：懂梗，但眼花", f"{label(r['model'])}: Meme ID #{c}, Visual #{v}. Gets the joke, misses the details")
    spread = [r for r in ranked if r.get("rank_range")]
    if spread:
        w = max(spread, key=lambda r: (r["rank_range"][1] - r["rank_range"][0], r["model"]))
        add(f"{label(w['model'])} 名次 {w['rank_range'][0]}–{w['rank_range'][1]}，薛定谔的排名", f"{label(w['model'])} ranks {w['rank_range'][0]}–{w['rank_range'][1]}. Schrödinger's rank")
    if quiz:
        n = lambda q: len(q["right"]) + len(q["wrong"])
        hard = min(quiz, key=lambda q: (len(q["right"]) / n(q), q["zh"]))
        easy = max(quiz, key=lambda q: (len(q["right"]) / n(q), q["zh"]))
        add(f"{hard['zh']}：{n(hard)} 个模型只有 {len(hard['right'])} 个全对，地狱题", f"{hard['en']}: only {len(hard['right'])} of {n(hard)} models got it. Hell mode")
        add(f"{easy['zh']}：{len(easy['right'])}/{n(easy)} 全对，送分题", f"{easy['en']}: {len(easy['right'])}/{n(easy)} right. Free points")
    out: list[list[str]] = []
    filler = [[zh, en, ""] for zh, en in DANMAKU_FILLER]
    for i, line in enumerate(hot):
        out.append(line)
        if i % 2:
            out.append(filler[(i // 2) % len(filler)])
    return out + filler[len(hot) // 2:]


def _stickers(bench: Bench, here: str, asset) -> list[tuple[str, str, str]]:
    """(image, link, hover text) for every test image of a suite, linking to its casebook card from page `here`."""
    out, seen = [], set()
    for item in bench.items:
        if item.modality != "vision" or not item.images or item.images[0] in seen:
            continue
        seen.add(item.images[0])
        case = item.id.split(".", 1)[-1]
        page = "" if here == bench.suite else _suite_href(here, bench.suite)
        href = page + (f"#case-{case}" if item.answers else "#understanding" if here == bench.suite else "")
        out.append((asset(item.images[0]), href or "#", f"{SUITE_TEXT[bench.suite]['name'][0]} · {item.title or case}"))
    return out


def _belt(stickers: list[tuple[str, str, str]], tag: str, danmaku: list[list[str]] | None = None) -> str:
    """Two rows of test-image stickers drifting across the page (paused on hover, still for reduced motion),
    with scrolling comments over them when `danmaku` is given (see FUN_JS)."""
    if not stickers:
        return ""

    def row(items: list, reverse: bool) -> str:
        cells = "".join(
            f"<a href='{e(href, quote=True)}' title='{e(name, quote=True)}' style='--r:{((k * 37) % 13 - 6) * 0.9:.1f}deg'>"
            f"<img src='{e(src)}' alt='' loading=lazy decoding=async></a>" for k, (src, href, name) in enumerate(items))
        dup = cells.replace("<a ", "<a tabindex=-1 ")
        return f"<div class='belt-track{' rev' if reverse else ''}'><div>{cells}</div><div aria-hidden=true>{dup}</div></div>"
    rows = [stickers[0::2], stickers[1::2]] if len(stickers) > 12 else [stickers]
    dm = ""
    if danmaku:
        data = json.dumps(danmaku, ensure_ascii=False).replace("</", "<\\/")
        dm = (f"<span class=dm-ctl><button type=button class=dm-tog aria-pressed=true>{bi('弹幕 开', 'Comments on')}</button>"
              f"<form class=dm-send><input maxlength=30 placeholder='发条弹幕… / Say something…' aria-label='Send a comment'>"
              f"<button>{bi('发送', 'Send')}</button></form></span>")
        dm_layer = "<div class=dm aria-hidden=true></div>"
        dm_data = f"<script type=application/json class=dm-data>{data}</script>"
    else:
        dm_layer = dm_data = ""
    return (f"<section class=belt aria-label='{len(stickers)} test images'><div class=belt-tag><span>{tag}</span>{dm}</div>"
            f"<div class=belt-stage>{''.join(row(r, i % 2 == 1) for i, r in enumerate(rows))}{dm_layer}</div>"
            f"{dm_data}</section>")


def _vendor_color(models: dict[str, ModelSpec]):
    """Model → its maker's chart color."""
    def color(m: str) -> str:
        spec = models.get(m)
        return VENDOR_COLOR.get(_vendor_info(spec.vendor if spec else "other")[0], VENDOR_COLOR["other"])
    return color


def _faces(root: Path, asset) -> dict[str, str]:
    return {kind: asset(root / "bench" / rel) for kind, rel in FACES.items() if (root / "bench" / rel).is_file()}


def _avatars(ranked: list[dict], faces: dict[str, str], nemesis: dict[str, tuple[str, str]], vc):
    """Sticker beside a ranked model: the leader laughs and the last facepalms; everyone else wears the test
    image it got wrong that the most other models got right, or a smug face when it missed none. Without
    answer-keyed misses (an empty `nemesis`) the others get their maker's dot instead."""
    last = ranked[-1]["model"] if len(ranked) > 3 else None

    def avatar(row: dict, cls: str = "ava") -> str:
        m = row["model"]
        if row.get("rank") == 1 and "laugh" in faces:
            src, title, extra = faces["laugh"], MOOD_TITLE["laugh"], " laughing"
        elif m == last and "facepalm" in faces:
            src, title, extra = faces["facepalm"], MOOD_TITLE["facepalm"], ""
        elif m in nemesis:
            src, title, extra = nemesis[m][0], nemesis[m][1], " nem"
        elif nemesis and "smug" in faces and row.get("rank"):
            src, title, extra = faces["smug"], MOOD_TITLE["smug"], ""
        else:
            return f"<i class=vdot style='--vc:{vc(m)}'></i>"
        return (f"<img class='{cls}{extra}' src='{e(src)}' alt='' loading=lazy decoding=async "
                f"title='{e(title, quote=True)}'>")
    return avatar


def _mascot(src: str, bubble: str, head: str, body: str) -> str:
    """A 奶龙 sticker card for pages without a ranking: the image, a speech bubble, and a line or two."""
    return (f"<aside class='champ mascot'><img src='{e(src)}' alt='' decoding=async>"
            f"<span class=bubble aria-hidden=true>{bubble}</span><div><div class=champ-k>{head}</div>"
            f"<div class=champ-s>{body}</div></div></aside>")


def _champ(ranked: list[dict], n_others: int, label, faces: dict[str, str], board: tuple[str, str]) -> str:
    """The leader's card: the laughing 奶龙 (click it), its score and interval, and how many rivals it cannot
    actually be told apart from."""
    if not ranked or "laugh" not in faces:
        return ""
    top = ranked[0]
    lo, hi = top.get("score_interval") or (top["score"], top["score"])
    tied = [r for r in ranked[1:] if r.get("score_interval") and r["score_interval"][1] >= lo]
    rr = rank_range(top)
    return (
        f"<aside class=champ aria-label='{e(board[1], quote=True)} #1'>"
        f"<button type=button class=champ-face id=nwbLaugh title='{e(MOOD_TITLE['laugh'], quote=True)}'>"
        f"<img class=laughing src='{e(faces['laugh'])}' alt='大笑奶龙' decoding=async></button>"
        f"<span class=bubble aria-hidden=true>{bi('哈哈哈哈', 'HAHAHA')}</span>"
        f"<div><div class=champ-k>{bi(f'{e(board[0])}榜首', f'{e(board[1])} #1')}</div>"
        f"<div class=champ-m>{model_html(label(top['model']))}</div>"
        f"<div class=champ-v>{top['score']:.1f}<small>[{lo:.1f}–{hi:.1f}]</small></div>"
        f"<div class=champ-s>{bi(f'正在笑看其余 {n_others} 个模型', f'Laughing at the other {n_others} models')}</div>"
        + (f"<div class=champ-s><b>{bi(f'但它和 {len(tied)} 个模型的区间重叠，名次可能是 {rr}，笑得有点早。', f'Yet its interval overlaps {len(tied)} others and its rank could be {rr}: it may be laughing too soon.')}</b></div>"
           if tied else "")
        + "</div></aside>")

def build_index(suites: dict[str, tuple[Bench, dict]], index: dict, models: dict[str, ModelSpec], out: Path,
                repo_url: str | None = None, bill: tuple[dict, dict] | None = None,
                frontend_tasks: set[str] | frozenset[str] = frozenset()) -> Path:
    """Release overview page: KPI highlights, sortable/filterable capability leaderboard,
    interactive Tokens & Cost vs Index curves, component rankings, and token bill summary.
    `frontend_tasks` names the frontend tasks this release publishes pages for; only those join the image belt."""
    from nwb import bill_site, curves_site  # imported here: both build on this module's page chrome
    (out / "images").mkdir(parents=True, exist_ok=True)
    root = next(iter(suites.values()))[0].root
    copied: dict[Path, str] = {}

    def asset(src: Path) -> str:
        if src not in copied:
            copied[src] = _copy_image(src, out, "images/bench/" + src.relative_to(root / "bench").with_suffix("").as_posix())
        return copied[src]

    faces = _faces(root, asset)
    nemesis = _nemeses(suites["naihub-v1"][0], suites["naihub-v1"][1], asset)
    stickers = _stickers(suites["naihub-v1"][0], "index", asset) + _stickers(suites["core"][0], "index", asset)
    stickers += [(asset(f), f"{_suite_href('index', 'frontend')}{f.parent.name}/", f"{FRONTEND_NAME[0]} · {f.parent.name}")
                 for f in sorted((root / "bench" / "frontend-v1" / "assets").glob("*/frame_00.png"))
                 if f.parent.name in frontend_tasks]
    if "relay" in frontend_tasks:
        stickers.append((asset(root / "bench/frontend-relay-v1/frame_00.png"),
                         f"{_suite_href('index', 'frontend')}relay/", f"{FRONTEND_NAME[0]} · relay"))
    labels = {m: label for _, scores in suites.values() for m, label in scores.get("labels", {}).items()}
    label = lambda m: labels.get(m, models[m].label if m in models else m)
    judge_label = lambda m: models[m].label if m in models else m
    revision = _revision(root)
    blob = f"{repo_url}/blob/{revision.split()[0]}" if repo_url and revision else None
    total = sum(index["weights"].values())

    # Pre-compute 1-pass normalized output tokens & estimated API cost across the ranked visual panel
    # (13 Meme ID + 24 Visual detail tasks) so runs with different repetition counts compare equally.
    core_bench, core_sc = suites["core"]
    nh_bench, nh_sc = suites["naihub-v1"]
    annotator_flags = _annotator_flags(nh_bench, models)
    annotators = set(annotator_flags)
    core_n = curves_site._panel_size("core", core_bench)
    nh_n = curves_site._panel_size("naihub-v1", nh_bench)
    panel_n = core_n + nh_n
    row_metrics: dict[str, tuple[float | None, float | None]] = {}
    for row in index["rows"]:
        m = row["model"]
        spec = models.get(m)
        co, cc, _ = curves_site._panel_metrics(core_sc, m, spec, core_n)
        no, nc, _ = curves_site._panel_metrics(nh_sc, m, spec, nh_n)
        row_metrics[m] = (
            (co + no) if (co is not None and no is not None) else None,
            (cc + nc) if (cc is not None and nc is not None) else None,
        )

    idx_ranked = [r for r in index["rows"] if r["rank"] is not None and r["score"] is not None]
    vc = _vendor_color(models)
    quiz = [q for suite in ("naihub-v1", "core") for q in _quiz_items(*suites[suite], asset, label, vc)]
    belt = _belt(stickers, bi(f"本榜全部考题 · {len(stickers)} 张，点一张看谁栽了",
                              f"Every test image · {len(stickers)}. Click one to see who missed it"),
                 _danmaku(idx_ranked, label, row_metrics, annotators, quiz, panel_n))
    studio = curves_site.parts(suites, index, models, root=root, faces=faces,
                               stickers=_sticker_src(idx_ranked, faces, nemesis))
    curves_html = studio["curves"]
    links = f"<a href='#index'>{bi('总榜', 'Leaderboard')}</a>"
    links += f"<a href='#curves'>{bi('效率曲线', 'Curves')}</a>" if curves_html else ""
    links += f"<a href='#components'>{bi('组成排名', 'Components')}</a>"
    links += f"<a href='#bill'>{bie(BILL_NAME)}</a>" if bill else ""
    links += f"<a href='{e(blob, quote=True)}/docs/methodology.md#naiwai-index'>{bi('方法', 'Methodology')}</a>" if blob else ""
    extra_css = (f"<style>{bill_site.CSS}</style>" if bill else "") + f"<style>{curves_site.CSS}</style>" + f"<style>{FUN_CSS}</style>"
    html = [_head(*INDEX_NAME) + extra_css, _header("index", links, True)]
    weights_zh = "、".join(f"{SUITE_TEXT[s]['name'][0]} {w}/{total}" for s, w in index["weights"].items())
    weights_en = ", ".join(f"{SUITE_TEXT[s]['name'][1]} {w}/{total}" for s, w in index["weights"].items())
    ranked_rows = [r for r in index["rows"] if r["rank"] is not None and r["score"] is not None]
    vendor_of = {}
    for row in index["rows"]:
        spec = models.get(row["model"])
        vendor_of[row["model"]] = _vendor_info(spec.vendor if spec else "other")[0]
    vc = _vendor_color(models)
    avatar = _avatars(ranked_rows, faces, nemesis, vc)
    champ = _champ(ranked_rows, len(index["rows"]) - 1, label, faces, INDEX_NAME)
    html.append(
        "<div class=nl-hero><div>"
        f"<h1>{bie(INDEX_NAME, True)}</h1>"
        "<p class=lede><span class=zh>AI 模型对中文网络梗“大笑奶龙”（又称“奶蛙”）看得有多懂？奶蛙指数合并「识梗」与「看图细节」两项独立看图评测，"
        "并同屏对比输出 token 与估算 API 成本。</span>"
        "<span class=en><br>How well do AI models understand images of the Chinese meme 大笑奶龙 (Laughing Nailong, "
        "also called 奶蛙)? The NaiWai Index combines two independent visual rankings — Meme ID and Visual detail — "
        "alongside output tokens and estimated API cost.</span></p>"
        f"<span class=badge>{e(__version__)} {bi('首个版本', 'First release')}</span> "
        + (bill_site.chip(bill[0], "#bill") + " " if bill else "") + f"<span class=stamp>index v{index['version']}"
        f" · {datetime.date.today().isoformat()}" + (f" · revision <code>{e(revision)}</code>" if revision else "")
        + "</span></div>" + champ + "</div>" + belt)

    # --- four chart cards: the index, both components, and the cheapest strong models ---
    if ranked_rows:
        dot = lambda r: f"<i class=vdot style='--vc:{vc(r['model'])}'></i>"

        def bars(rows: list[tuple[dict, float, str]], scale: float, faces_on: bool = False) -> str:
            return "".join(
                f"<div class=hb title='{e(label(r['model']), quote=True)}'><span>"
                f"{avatar(r, 'ava sm') if faces_on else dot(r)}"
                f"<em>{e(label(r['model']))}</em><b>{text}</b></span><u><i style='--vc:{vc(r['model'])};width:{max(2.0, 100 * v / scale):.1f}%'></i></u></div>"
                for r, v, text in rows)

        def component(suite: str) -> list[tuple[dict, float, str]]:
            # A model ranked in one suite belongs on its card even when the other suite is incomplete.
            rows = [r for r in index["rows"] if r["components"].get(suite, {}).get("rank") is not None]
            rows.sort(key=lambda r: -r["components"][suite]["score"])
            return [(r, r["components"][suite]["score"], fmt(r["components"][suite]["score"], 1)) for r in rows[:6]]

        priced = [r for r in ranked_rows if (row_metrics[r["model"]][1] or 0) > 0 and r["score"] >= 70]
        priced.sort(key=lambda r: row_metrics[r["model"]][1])
        cheap = [(r, row_metrics[r["model"]][1], f"${row_metrics[r['model']][1]:.2f}") for r in priced[:6]]
        cards = [
            ("var(--yellow)", bie(INDEX_NAME), bi("越高越好 · 加权平均", "Higher is better · weighted mean"),
             bars([(r, r["score"], f"{r['score']:.1f}") for r in ranked_rows[:6]], 100, True), "#index"),
            ("var(--mouth)", bie(SUITE_TEXT["core"]["name"]), bi(f"越高越好 · {core_n} 道识梗题", f"Higher is better · {core_n} tasks"),
             bars(component("core"), 100), _suite_href("index", "core")),
            ("var(--band-2)", bie(SUITE_TEXT["naihub-v1"]["name"]), bi(f"越高越好 · {nh_n} 图七项全对", f"Higher is better · {nh_n} images, all 7 fields"),
             bars(component("naihub-v1"), 100), _suite_href("index", "naihub-v1")),
            ("var(--blush)", bi("最省钱的强者", "Cheapest strong models"),
             bi(f"越低越好 · 指数 ≥70，单轮 {panel_n} 题估算", f"Lower is better · index ≥70, 1-pass {panel_n} tasks"),
             bars(cheap, max((v for _, v, _ in cheap), default=1)) if cheap else f"<p class=muted>–</p>", "#curves"),
        ]
        html.append("<div class=cards>" + "".join(
            f"<section class=mcard><h3><i style='--sq:{sq}'></i><a href='{href}'>{title}</a></h3><div class=hint>{hint}</div>{body}</section>"
            for sq, title, hint, body, href in cards) + "</div>")
    html.append(_quiz_html(quiz, faces))

    # --- forest plot: who is really ahead? ---
    forest = _forest(ranked_rows, label, vc, faces) if ranked_rows else ""

    # --- Unified sortable & filterable leaderboard ---
    out_rows = [
        "<div class=filter-bar>"
        "<input id=nwbSearch type=search placeholder='搜索模型 / Search models…' aria-label='Search models'>"
        f"<span class=muted style='font-size:12.5px'>{bi('表格也跟着上方「选模型」走。', 'The table follows the model picker above too.')}</span></div>"
        "<div class=scroll><table class='ranking aa-table' id=nwbIndexTable><thead><tr>"
        f"<th class=sort data-col=rank data-dir=asc>#</th>"
        f"<th>{bi('名次范围', 'Rank range')}</th>"
        f"<th>{bi('模型', 'Model')}</th>"
        f"<th class=sort data-col=score>{bie(INDEX_NAME)}<br><span class=muted style='font-weight:400'>{bi('分数与 95% 区间', 'score & 95% interval')}</span></th>"
        f"<th class='n sort' data-col=core><a href='{_suite_href('index', 'core')}'>{bie(SUITE_TEXT['core']['name'])}</a> ×{index['weights']['core']}</th>"
        f"<th class='n sort' data-col=nh><a href='{_suite_href('index', 'naihub-v1')}'>{bie(SUITE_TEXT['naihub-v1']['name'])}</a> ×{index['weights']['naihub-v1']}</th>"
        f"<th>{bi('能力画像', 'Profile')}</th>"
        f"<th class='n sort' data-col=out>{bi('单轮输出', '1-pass tok')}</th>"
        f"<th class='n sort' data-col=cost>{bi('单轮费用', '1-pass USD')}</th>"
        "</tr></thead><tbody>"
    ]
    roasts = _roasts(ranked_rows, row_metrics, annotators, panel_n)
    lead_lo = _lead_lo(ranked_rows)
    for row in index["rows"]:
        tier, rank_td = _rank_cells(row)
        rr = rank_range(row)
        spread = (row["rank_range"][1] - row["rank_range"][0]) if row.get("rank_range") else 0
        rr_td = f"<td class=rr title='{e(SPREAD_TITLE if spread >= 3 else '', quote=True)}'>{e(rr)}</td>"
        vkey = vendor_of[row["model"]]
        interval = ""
        if row["score_interval"]:
            lo, hi = row["score_interval"]
            interval = f"<span class=interval style='left:{lo:.3f}%;width:{hi - lo:.3f}%'></span>"
        meter = (f"<div class=meter><span class=track><span class=fill style='width:{row['score']:.1f}%;background:{vc(row['model'])}'></span>"
                 f"{interval}</span><b>{score_text(row)}</b></div>" if row["score"] is not None else "–")
        meta = ("<div class=row-meta><span class=status>partial</span></div>" if row["status"] != "complete" else "")
        flag = annotator_flags.get(row["model"], "")
        c_s = row["components"].get("core", {}).get("score")
        n_s = row["components"].get("naihub-v1", {}).get("score")
        c_cell = (f"<div class=mini><span class=track><span class='fill m-core' style='width:{c_s:.1f}%'></span></span>"
                  f"<span>{fmt(c_s, 1)}</span></div>" if c_s is not None else "–")
        n_cell = (f"<div class=mini><span class=track><span class='fill m-nh' style='width:{n_s:.1f}%'></span></span>"
                  f"<span>{fmt(n_s, 1)}</span></div>" if n_s is not None else "–")
        prof_txt, prof_cls = _capability_profile(c_s, n_s, row["score"])
        out_tok, cost = row_metrics[row["model"]]
        out_str = f"{out_tok / 1000:.1f}k" if out_tok is not None and out_tok < 1_000_000 else (
            f"{out_tok / 1_000_000:.2f}M" if out_tok is not None else "—")
        cost_str = f"${cost:.2f}" if cost is not None else "—"
        rank_v = row["rank"] if row["rank"] is not None else 9999
        attrs = (f"data-name='{e(label(row['model']).lower(), quote=True)}' data-vendor='{e(vkey, quote=True)}' "
                 f"data-m='{e(row['model'], quote=True)}' "
                 f"data-rank='{rank_v}' data-score='{row['score'] if row['score'] is not None else -1}' "
                 f"data-core='{c_s if c_s is not None else -1}' data-nh='{n_s if n_s is not None else -1}' "
                 f"data-out='{out_tok if out_tok is not None else -1}' data-cost='{cost if cost is not None else -1}'")
        out_rows.append(
            f"<tr{tier} {attrs}{_hover_attrs(row, label, lead_lo)}>{rank_td}{rr_td}<td><div class=who-cell>{avatar(row) if row['rank'] else ''}"
            f"<div><b>{model_html(label(row['model']))}</b>{flag}{meta}"
            + (f"<div class=roasts>{''.join(roasts[row['model']])}</div>" if roasts.get(row['model']) else "")
            + "</div></div></td>"
            f"<td>{meter}</td><td class=n>{c_cell}</td><td class=n>{n_cell}</td>"
            f"<td><span class='prof {prof_cls}'>{prof_txt}</span></td>"
            f"<td class=n>{out_str}</td><td class=n>{cost_str}</td></tr>")


    table_js = """<script>(()=>{
const tb=document.querySelector('#nwbIndexTable tbody'),q=document.getElementById('nwbSearch');
if(!tb)return;
const rows=[...tb.rows],none=document.getElementById('nwbNone');let sel=null,known=null;
function apply(){
  const s=(q.value||'').trim().toLowerCase();
  // Rows the model picker cannot select (partial or unranked models) always show.
  rows.forEach(r=>{r.style.display=(!sel||!known||!known.has(r.dataset.m)||sel.has(r.dataset.m))&&(!s||r.dataset.name.includes(s))?'':'none';});
  if(none)none.hidden=rows.some(r=>r.style.display!=='none');
}
q.addEventListener('input',apply);
document.addEventListener('nwb:sel',ev=>{sel=ev.detail.sel;known=ev.detail.known;apply();});
document.querySelectorAll('#nwbIndexTable th.sort').forEach(th=>th.addEventListener('click',ev=>{
  if(ev.target.closest&&ev.target.closest('a'))return;
  const col=th.dataset.col,defAsc=col==='rank'||col==='cost'||col==='out';
  const asc=th.dataset.dir?th.dataset.dir==='desc':defAsc;
  document.querySelectorAll('#nwbIndexTable th.sort').forEach(x=>delete x.dataset.dir);
  th.dataset.dir=asc?'asc':'desc';
  rows.sort((a,b)=>{
    const av=+a.dataset[col],bv=+b.dataset[col];
    if(av<0&&bv<0)return 0;if(av<0)return 1;if(bv<0)return -1;
    return asc?av-bv:bv-av;
  }).forEach(r=>tb.appendChild(r));
}));
})();</script>"""

    html.append(
        f"<h2 id=index>{bi(e(INDEX_NAME[0]) + '总览', e(INDEX_NAME[1]) + ' Leaderboard')}</h2>"
        + studio["top"] + forest + "<div class=panel>" + "\n".join(out_rows) + "</tbody></table></div>"
        + (f"<p class=nores id=nwbNone hidden><img src='{e(faces['facepalm'])}' alt=''>"
           f"{bi('搜不到这个模型。奶龙捂脸。', 'No model matches. Nailong facepalms.')}</p>" if "facepalm" in faces else "")
        + "</div>" + table_js
        + f"<details class=meta-notes><summary>{bi('评分口径与统计说明', 'Methodology, intervals &amp; caveats')}</summary>"
        f"<p class=muted><span class=zh>指数 = 两个排名得分的加权平均（{weights_zh}）。看图是答案键本地计分的较大题组，权重加倍；"
        "识梗包含 LLM 评审的自由回答。两项都完整排名的模型才有指数名次。两个分数的尺度不同：识梗是逐项部分得分，"
        "看图要求七项全对，所以指数只用于排序，不是正确率。</span><span class=en> Index = weighted mean of the two ranking "
        f"scores ({weights_en}). Visual detail is the larger panel, scored locally against answer keys, and counts "
        "double; Meme ID includes LLM-judged free-form answers. Only models ranked in both components receive an "
        "index rank. The scales differ (Meme ID awards partial credit; Visual detail requires all seven fields), so "
        "the index orders models and is not an accuracy.</span></p>"
        "<p class=muted><span class=zh>区间与名次范围来自两个题组各自独立的 2,000 次聚类自助重抽样，按序号配对后加权。</span>"
        "<span class=en> Intervals and rank ranges pair each component's independent 2,000 cluster-bootstrap draws "
        "by draw number before weighting.</span> " + UNCERTAINTY_NOTE + "</p>"
        f"<p class=muted><span class=zh>表中的单轮输出与单轮费用均按 {panel_n} 道计分看图题（识梗 {core_n} 题 + 看图 {nh_n} 题）"
        "除以各自重复轮次归一，且仅在所有计分调用均具备完整 token 统计时显示。</span>"
        f"<span class=en> 1-pass output tokens and cost normalize the {panel_n} ranked visual tasks ({core_n} Meme ID + "
        f"{nh_n} Visual detail) by each run's repetition count, and appear only when every ranked call has complete telemetry.</span></p>"
        + f"<p class=muted>{_annotation_note(nh_bench)}</p>"
        + "</details>")

    if curves_html:
        html.append(curves_html)
    html.append(studio["script"])

    panels = []
    for suite in index["weights"]:
        bench, scores = suites[suite]
        name = SUITE_TEXT[suite]["name"]
        vision_items = [i for i in bench.items if i.modality == "vision"]
        flags = _annotator_flags(bench, models)
        board = scores["leaderboards"].get("visual_understanding", [])
        panels.append(
            f"<div class=panel><h3><a href='{_suite_href('index', suite)}'>"
            f"{bi(e(name[0]) + '排名', e(name[1]) + ' ranking')}</a></h3>"
            f"<p class=muted>{bi(f'{len(vision_items)} 道看图题', f'{len(vision_items)} image tasks')} · suite "
            f"<code>{e(suite)}</code></p>"
            + _ranking(board, label, flags, judge_label, any(not i.answers for i in vision_items),
                       _avatars([r for r in board if r["rank"]], faces, nemesis if suite == "naihub-v1" else {}, vc),
                       vc) + "</div>")
    imagegen = bool(suites["core"][1]["samples"]["imagegen"])
    html.append(
        f"<h2 id=components>{bi('组成排名', 'Component rankings')}</h2><div class=panels>"
        + "".join(panels) + "</div>"
        + ("<p class=muted><span class=zh>图像生成是实验项目，不计入指数，见"
           f"<a href='{_suite_href('index', 'core')}#gallery'>识梗页的图像生成部分</a>。</span><span class=en> Image "
           f"generation is an experimental track outside the index; see the <a href='{_suite_href('index', 'core')}#gallery'>"
           "Meme ID page</a>.</span></p>" if imagegen else "")
        + "<p class=muted><span class=zh>前端复刻（用代码复刻奶蛙动图）也是实验项目，不计入指数，见"
        f"<a href='{_suite_href('index', 'frontend')}'>复刻页</a>。</span><span class=en> The "
        f"<a href='{_suite_href('index', 'frontend')}'>frontend rebuild track</a> (recreating 奶蛙 GIFs in code) "
        "is experimental and outside the index too.</span></p>")
    if bill:
        html.append(bill_site.index_section(*bill))
    html.append(_peeker(faces) + FUN_JS + _footer(repo_url, blob))
    page = out / "index.html"
    page.write_text("\n".join(html), encoding="utf-8")
    return page


def write_redirects(out: Path) -> None:
    """Small pages at earlier published suite paths that forward to the current suite pages."""
    for suite, old in REDIRECTS.items():
        target = f"../{PAGES[suite]}/"
        (out / old).mkdir(parents=True, exist_ok=True)
        (out / old / "index.html").write_text(
            f"<!doctype html><meta charset=utf-8><title>Moved</title><meta http-equiv=refresh content='0; url={target}'>"
            f"<link rel=canonical href='{target}'><p><a href='{target}'>{e(SUITE_TEXT[suite]['name'][1])}</a></p>",
            encoding="utf-8")
