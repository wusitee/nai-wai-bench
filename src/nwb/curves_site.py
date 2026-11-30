"""Interactive Performance vs Output Tokens & API Cost scatter charts for the NaiWai Index overview page.

Plots every model configuration in the release index alongside optional complete saved effort sweeps under
results/ (e.g., Gemini 4 Carbon / Hydrogen / Neon, GPT-6.2, Qwen4-Max, Fable 5.1 / 5.2), clearly
distinguishing release rows from archived/preview sweeps. Zero external dependencies: works offline."""

from html import escape as e
import json
import re
from pathlib import Path

from nwb.config import ModelSpec
from nwb.lang import bi
from nwb.scoring import token_cost
from nwb.util import read_json

EFFORT_ORDER = {"off": 0, "none": 0, "minimal": 1, "low": 2, "medium": 3, "high": 4, "xhigh": 5, "max": 6, "ultra": 7}
_EFFORT_RE = re.compile(r" \((none|off|minimal|low|medium|high|xhigh|max|ultra)\)$")

CSS = """
.curves-bar{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:10px 14px;margin:14px 0 12px}
.curves-pills{display:flex;flex-wrap:wrap;gap:6px}
.cpill{appearance:none;border:1px solid var(--line);background:var(--card);color:var(--ink2);font:600 12px/1.2 var(--sans);
padding:6px 12px;border-radius:999px;cursor:pointer;transition:border-color .12s,color .12s,background .12s}
.cpill:hover{color:var(--fg);border-color:rgba(255,255,255,.22)}
.cpill.active{background:var(--yellow);color:#0b0e14;border-color:var(--yellow)}
.curves-legend{display:flex;flex-wrap:wrap;gap:8px 14px;font:11.5px var(--mono);color:var(--muted)}
.curves-legend span{display:inline-flex;align-items:center;gap:5px}
.curves-legend i{display:inline-block;flex:none}
.c-dot{width:9px;height:9px;border-radius:50%}
.c-line{width:14px;height:3px;border-radius:2px}
.curves-grid{display:grid;grid-template-columns:1fr;gap:16px}
.curve-card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:16px 18px}
.curve-head{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:baseline;gap:4px 12px;margin-bottom:8px}
.curve-head h3{margin:0;font-size:15px}
.curve-svg{display:block;width:100%;height:auto;overflow:visible}
.curve-svg .grid{stroke:rgba(255,255,255,.07);stroke-width:1;stroke-dasharray:2 3}
.curve-svg .axis{stroke:rgba(255,255,255,.16);stroke-width:1.2}
.curve-svg .tick{fill:var(--muted);font:10.5px var(--mono)}
.curve-svg .ax-t{fill:var(--muted);font:600 11px var(--sans)}
.curve-svg .pareto{fill:none;stroke:rgba(255,255,255,.35);stroke-width:1.4;stroke-dasharray:5 4}
.curve-svg .plab{font:600 10.5px var(--sans);paint-order:stroke;stroke:#121722;stroke-width:3.5px;stroke-linejoin:round;pointer-events:none}
.curve-svg .plab.gem{font-weight:700}
.curve-svg .plab.dim{opacity:.18}
.curve-tip{position:fixed;pointer-events:none;z-index:80;background:#181f2e;color:var(--fg);border:1px solid rgba(255,255,255,.16);
border-radius:8px;padding:8px 11px;font:12px/1.5 var(--sans);box-shadow:0 10px 28px rgba(0,0,0,.45);display:none;max-width:290px}
.curve-tip b{color:var(--fg)}.curve-tip .mono{font:11.5px var(--mono);color:var(--ink2)}
"""


def _strip_effort(label: str) -> tuple[str, str]:
    m = _EFFORT_RE.search(label)
    if m:
        return label[:m.start()], m.group(1)
    return label, "default"


def _short_name(model_id: str, label: str) -> str:
    base, eff = _strip_effort(label)
    for junk in (" (pi, Token Plan)", " (Antigravity)", " (Codex)", " (pi)", " (pi, TokenRhythm)"):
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


def _whole_run_metrics(scores: dict, model: str, spec: ModelSpec | None) -> tuple[int | None, float | None, float | None]:
    """Return (output_tokens, estimated_cost_usd, total_seconds) for one suite's understanding track."""
    wr = (scores.get("efficiency", {}).get("whole_run", {}).get(model) or {}).get("understanding") or {}
    totals = wr.get("token_totals") or {}
    out_tok = totals.get("output")
    cost = wr.get("estimated_cost_usd")
    price = spec.options.get("price") if spec else None
    if cost is None and price and totals and wr.get("token_tasks"):
        cost = token_cost(totals, price)
    secs = wr.get("total_seconds")
    return out_tok, cost, secs


def collect_points(suites: dict, index: dict, models: dict[str, ModelSpec], root: Path | None = None) -> dict:
    """Gather all release models + optional complete saved effort sweeps under results/ for the charts."""
    core_scores = suites["core"][1]
    nh_scores = suites["naihub-v1"][1]
    labels = {m: lab for _, sc in suites.values() for m, lab in sc.get("labels", {}).items()}
    points: dict[str, dict] = {}

    # 1. Release models from the pinned suites
    for row in index["rows"]:
        m = row["model"]
        if row["score"] is None:
            continue
        spec = models.get(m)
        lab = labels.get(m, spec.label if spec else m)
        c_out, c_cost, c_sec = _whole_run_metrics(core_scores, m, spec)
        n_out, n_cost, n_sec = _whole_run_metrics(nh_scores, m, spec)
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
            "score": round(row["score"], 2), "rank": row["rank"],
            "core": round(c_score, 1) if c_score is not None else None,
            "nh": round(n_score, 1) if n_score is not None else None,
            "out": out_tok, "cost": round(cost, 2) if cost is not None else None,
            "seconds": round(secs, 1) if secs is not None else None,
            "release": True,
        }

    # 2. Additional complete saved (core + naihub-v1) model runs under results/ (archived sweeps / previews)
    if root and (root / "results/core").is_dir() and (root / "results/naihub-v1").is_dir():
        def scan(suite_name: str) -> dict[str, tuple[dict, dict]]:
            found: dict[str, tuple[dict, dict]] = {}
            for d in sorted((root / "results" / suite_name).iterdir()):
                sc_path = d / "scores.json"
                if not sc_path.is_file():
                    continue
                try:
                    sc = read_json(sc_path)
                except Exception:
                    continue
                for r in sc.get("leaderboards", {}).get("visual_understanding", []):
                    if r.get("status") == "complete" and r.get("score") is not None:
                        found.setdefault(r["model"], (sc, r))
            return found

        loc_c, loc_n = scan("core"), scan("naihub-v1")
        for m in sorted(set(loc_c) & set(loc_n)):
            if m in points:
                continue
            cs, cr = loc_c[m]
            ns, nr = loc_n[m]
            spec = models.get(m)
            lab = cs.get("labels", {}).get(m, spec.label if spec else m)
            c_out, c_cost, c_sec = _whole_run_metrics(cs, m, spec)
            n_out, n_cost, n_sec = _whole_run_metrics(ns, m, spec)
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
                "score": round(idx_score, 2), "rank": None,
                "core": round(cr["score"], 1), "nh": round(nr["score"], 1),
                "out": out_tok, "cost": round(cost, 2) if cost is not None else None,
                "seconds": round(secs, 1) if secs is not None else None,
                "release": False,
            }

    # Build multi-effort curves automatically by family key
    by_fam: dict[str, list[dict]] = {}
    for p in points.values():
        by_fam.setdefault(p["family"], []).append(p)
    curves = []
    for fam, members in sorted(by_fam.items()):
        if len(members) < 2:
            continue
        # Sort left-to-right by output tokens (with effort order as tiebreaker) so curves never zigzag backward
        members.sort(key=lambda x: (x["out"] if x["out"] is not None else 0, x["effort_ord"]))
        seen_eff = set()
        ordered_ids = []
        for x in members:
            if x["effort"] not in seen_eff:
                seen_eff.add(x["effort"])
                ordered_ids.append(x["id"])
        if len(ordered_ids) >= 2:
            grp = members[0]["group"]
            curves.append({
                "family": fam,
                "group": grp,
                "gemini": grp in ("carbon", "hydrogen", "neon"),
                "ids": ordered_ids,
            })

    return {"models": list(points.values()), "curves": curves}


def section(suites: dict, index: dict, models: dict[str, ModelSpec], root: Path | None = None) -> str:
    """Render the interactive Tokens & Cost vs NaiWai Index section for index.html."""
    payload = collect_points(suites, index, models, root=root)
    tok_count = sum(1 for m in payload["models"] if m["out"] and m["out"] > 0)
    cost_count = sum(1 for m in payload["models"] if m["cost"] and m["cost"] > 0)
    if tok_count < 2 and cost_count < 2:
        return ""
    has_extra = any(not m["release"] for m in payload["models"])
    has_gemini = any(c["gemini"] for c in payload["curves"])
    no_tok = [m["short"] for m in payload["models"] if not m["out"]]
    no_price = sorted({m["family"] for m in payload["models"] if m["out"] and m["cost"] is None})

    data_json = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
    pills = [f"<button type=button class='cpill active' data-cmode='all'>{bi(f'全部模型 ({tok_count})', f'All models ({tok_count})')}</button>"]
    if has_extra:
        rel_n = sum(1 for m in payload["models"] if m["release"] and m["out"])
        pills.append(f"<button type=button class='cpill' data-cmode='release'>{bi(f'仅 0.1.0 正式榜 ({rel_n})', f'0.1.0 release ({rel_n})')}</button>")
    if has_gemini:
        pills.append(f"<button type=button class='cpill' data-cmode='gemini'>{bi('高亮 Gemini 4 曲线', 'Highlight Gemini 4')}</button>")
    if payload["curves"]:
        pills.append(f"<button type=button class='cpill' data-cmode='curves'>{bi('仅多档推理曲线', 'Effort curves only')}</button>")

    no_tok_html = (
        " " + bi(f"无 token 记录未绘入：{e(', '.join(no_tok))}。",
                 f"Omitted (no token counts): {e(', '.join(no_tok))}.")
        if no_tok else ""
    )
    no_price_html = (
        " " + bi(f"无公开 API 标价仅绘于 Token 图：{e(', '.join(no_price))}。",
                 f"Omitted here (no public API list price): {e(', '.join(no_price))}.")
        if no_price else ""
    )

    return f"""<section id=curves>
<h2>{bi('效率与推理曲线', 'Performance vs Tokens &amp; Cost')}</h2>
<p class=muted>{bi(
    '横轴为对数刻度，左上角代表“又省又强”；虚线为帕累托前沿，连线为同一模型不同推理强度的变化轨迹。悬停圆点查看各项得分与消耗。',
    'Log X-axis; top-left is stronger and cheaper. Dashed line marks the Pareto frontier; connected paths trace reasoning-effort ladders. Hover any dot for details.'
)}</p>
<div class=curves-bar>
  <div class=curves-pills id=curvePills>{''.join(pills)}</div>
  <div class=curves-legend>
    <span><i class=c-line style='background:#f87171'></i>Carbon</span>
    <span><i class=c-line style='background:#2dd4bf'></i>Hydrogen</span>
    <span><i class=c-line style='background:#a78bfa'></i>Neon</span>
    <span><i class=c-dot style='background:#facc15'></i>Qwen</span>
    <span><i class=c-dot style='background:#38bdf8'></i>OpenAI</span>
    <span><i class=c-dot style='background:#fb923c'></i>Claude</span>
    <span><i class=c-dot style='background:#a3e635'></i>Kimi</span>
    <span><i class=c-dot style='background:#94a3b8'></i>{bi('其他', 'Other')}</span>
  </div>
</div>
<div class=curves-grid>
  <div class=curve-card>
    <div class=curve-head>
      <h3>{bi('① 输出 Token vs 奶蛙指数', '1. Output Tokens vs NaiWai Index')}</h3>
      <span class=muted>{bi('Core (27) + Nai-hub v1 (144) 总输出含思考 · 对数刻度', 'Core (27) + Nai-hub v1 (144) total output incl. thinking · log scale')}</span>
    </div>
    <svg id=nwbTokChart class=curve-svg viewBox='0 0 1060 400' role=img aria-label='Output tokens vs NaiWai Index'></svg>
    <p class=muted style='margin:8px 0 0;font-size:12px'>{bi(
        '实心大点为多档推理曲线，小点为单档配置；未入 0.1.0 正式榜的存档/预览曲线已标注。',
        'Larger dots belong to multi-effort curves; smaller dots are single-effort runs. Saved preview sweeps outside 0.1.0 are tagged in tooltips.'
    )}{no_tok_html}</p>
  </div>
  <div class=curve-card>
    <div class=curve-head>
      <h3>{bi('② 估算 API 费用 (USD) vs 奶蛙指数', '2. Est. API Cost (USD) vs NaiWai Index')}</h3>
      <span class=muted>{bi('按 models.toml 公开标价估算（非订阅账单）· 对数刻度', 'Estimated from models.toml public list prices (not subscription bills) · log scale')}</span>
    </div>
    <svg id=nwbCostChart class=curve-svg viewBox='0 0 1060 390' role=img aria-label='Estimated API cost vs NaiWai Index'></svg>
    <p class=muted style='margin:8px 0 0;font-size:12px'>{bi(
        '免费预览 ($0.00) 不绘入对数费用轴。',
        'Free preview tiers ($0.00) are omitted from the log cost axis.'
    )}{no_price_html}</p>
  </div>
</div>
<div id=nwbCurveTip class=curve-tip></div>
<script>
(()=>{{
const DATA={data_json};
const BY_ID=Object.fromEntries(DATA.models.map(m=>[m.id,m]));
const NS="http://www.w3.org/2000/svg";
const COLORS={{carbon:"#f87171",hydrogen:"#2dd4bf",neon:"#a78bfa",qwen:"#facc15",openai:"#38bdf8",anthropic:"#fb923c",kimi:"#a3e635",other:"#94a3b8"}};
const GEM=new Set(["carbon","hydrogen","neon"]);
const IN_CURVE=new Set(DATA.curves.flatMap(c=>c.ids));
const tip=document.getElementById("nwbCurveTip");
const isEn=()=>document.documentElement.dataset.lang==="en";
const mk=(tag,a={{}},txt)=>{{const n=document.createElementNS(NS,tag);for(const[k,v]of Object.entries(a))n.setAttribute(k,String(v));if(txt!==undefined)n.textContent=txt;return n;}};
const el=(tag,cls,txt)=>{{const n=document.createElement(tag);if(cls)n.className=cls;if(txt!==undefined)n.textContent=txt;return n;}};
function showTip(ev,m){{
  const en=isEn();
  const out=m.out!=null?m.out.toLocaleString("en-US")+" tok":"N/A";
  const cost=m.cost!=null?"$"+m.cost.toFixed(2):(en?"No public list price":"无公开标价");
  const badge=m.release?(en?"0.1.0 release":"0.1.0 正式榜"):(en?"Effort sweep":"扩展推理曲线");
  tip.textContent="";
  const h=el("div");h.append(el("b","",m.short)," ",el("span","status",badge));
  const r1=el("div");r1.append(en?"NaiWai Index: ":"奶蛙指数：",el("span","mono",m.score.toFixed(1)),
    en?` (Meme ID ${{m.core??"—"}} · Visual ${{m.nh??"—"}})`:`（识梗 ${{m.core??"—"}} · 看图 ${{m.nh??"—"}}）`);
  const r2=el("div");r2.append(en?"Output: ":"总输出：",el("span","mono",out));
  const r3=el("div");r3.append(en?"Est. cost: ":"估算费用：",el("span","mono",cost));
  tip.append(h,r1,r2,r3);
  tip.style.display="block";moveTip(ev);
}}
function moveTip(ev){{
  tip.style.left=Math.min(window.innerWidth-300,ev.clientX+14)+"px";
  tip.style.top=Math.max(10,ev.clientY-18)+"px";
}}
function pareto(pts,xk){{
  const s=[...pts].sort((a,b)=>a[xk]-b[xk]),f=[];let best=-1e9;
  for(const p of s)if(p.score>best){{f.push(p);best=p.score;}}
  return f;
}}
function draw(id,cfg,mode){{
  const svg=document.getElementById(id);if(!svg)return;svg.innerHTML="";
  const en=isEn();
  const W=1060,H=cfg.H,pad={{l:54,r:28,t:22,b:44}},pw=W-pad.l-pad.r,ph=H-pad.t-pad.b;
  let pts=DATA.models.filter(m=>cfg.ok(m));
  if(mode==="release")pts=pts.filter(m=>m.release);
  if(mode==="curves")pts=pts.filter(m=>IN_CURVE.has(m.id));
  if(!pts.length){{svg.appendChild(mk("text",{{x:W/2,y:H/2,"text-anchor":"middle",class:"tick"}},en?"No data for current filter":"当前筛选无数据"));return;}}
  const xs=pts.map(p=>p[cfg.xk]),ys=pts.map(p=>p.score);
  const lx0=Math.log10(Math.min(...xs)*0.78),lx1=Math.log10(Math.max(...xs)*1.32);
  const yMin=Math.max(0,Math.floor((Math.min(...ys)-3)/5)*5),yMax=Math.min(100,Math.ceil((Math.max(...ys)+3)/5)*5);
  const sx=v=>pad.l+pw*(Math.log10(v)-lx0)/Math.max(0.2,lx1-lx0);
  const sy=v=>pad.t+ph*(1-(v-yMin)/Math.max(5,yMax-yMin));

  for(let y=yMin;y<=yMax;y+=5){{
    const yy=sy(y);
    svg.appendChild(mk("line",{{x1:pad.l,x2:W-pad.r,y1:yy,y2:yy,class:y===yMin?"axis":"grid"}}));
    svg.appendChild(mk("text",{{x:pad.l-9,y:yy+3.5,"text-anchor":"end",class:"tick"}},String(y)));
  }}
  for(const[xt,lab]of cfg.ticks){{
    if(Math.log10(xt)<lx0||Math.log10(xt)>lx1)continue;
    const xx=sx(xt);
    svg.appendChild(mk("line",{{x1:xx,x2:xx,y1:pad.t,y2:H-pad.b,class:"grid"}}));
    svg.appendChild(mk("text",{{x:xx,y:H-pad.b+17,"text-anchor":"middle",class:"tick"}},lab));
  }}
  svg.appendChild(mk("text",{{x:pad.l+pw/2,y:H-6,"text-anchor":"middle",class:"ax-t"}},en?cfg.xTitleEn:cfg.xTitleZh));
  svg.appendChild(mk("text",{{x:15,y:pad.t+ph/2,"text-anchor":"middle",class:"ax-t",transform:`rotate(-90 15 ${{pad.t+ph/2}})`}},en?"NaiWai Index":"奶蛙指数"));

  if(mode==="all"||mode==="release"){{
    const pf=pareto(pts,cfg.xk);
    if(pf.length>1)svg.appendChild(mk("path",{{d:pf.map((p,i)=>`${{i?"L":"M"}}${{sx(p[cfg.xk]).toFixed(1)}} ${{sy(p.score).toFixed(1)}}`).join(" "),class:"pareto"}}));
  }}

  const allowed=new Set(pts.map(p=>p.id));
  for(const c of DATA.curves){{
    const cp=c.ids.filter(i=>allowed.has(i)).map(i=>BY_ID[i]);
    if(cp.length<2)continue;
    const dim=mode==="gemini"&&!c.gemini;
    svg.appendChild(mk("path",{{
      d:cp.map((p,i)=>`${{i?"L":"M"}}${{sx(p[cfg.xk]).toFixed(1)}} ${{sy(p.score).toFixed(1)}}`).join(" "),
      fill:"none",stroke:COLORS[c.group]||"#94a3b8",
      "stroke-width":c.gemini?2.8:1.8,"stroke-dasharray":c.gemini?"":"5 4",
      "stroke-linecap":"round","stroke-linejoin":"round",opacity:dim?.14:(c.gemini?.95:.72)
    }}));
  }}

  const ordered=[...pts].sort((a,b)=>(GEM.has(a.group)?1:0)-(GEM.has(b.group)?1:0));
  const placed=[],dots=ordered.map(m=>[sx(m[cfg.xk]),sy(m.score)]);
  ordered.forEach((m,idx)=>{{
    const [cx,cy]=dots[idx],isGem=GEM.has(m.group),dim=mode==="gemini"&&!isGem;
    const c=mk("circle",{{cx,cy,r:isGem?5.2:(IN_CURVE.has(m.id)?4.2:3.8),fill:COLORS[m.group]||"#94a3b8",
      stroke:"#121722","stroke-width":isGem?1.7:1.2,opacity:dim?.18:.95}});
    c.style.cursor="pointer";
    c.addEventListener("mouseenter",ev=>showTip(ev,m));
    c.addEventListener("mousemove",moveTip);
    c.addEventListener("mouseleave",()=>{{tip.style.display="none";}});
    svg.appendChild(c);
  }});

  const pfIds=new Set(pareto(pts,cfg.xk).map(p=>p.id));
  const labelOrder=ordered.map((m,i)=>({{m,i,pri:(GEM.has(m.group)?30:0)+(pfIds.has(m.id)?20:0)+(m.release?5:0)+m.score/20}}))
    .sort((a,b)=>b.pri-a.pri);
  const offsets=[[8,-6,"start"],[-8,-6,"end"],[0,-11,"middle"],[8,14,"start"],[-8,14,"end"],[0,16,"middle"],[10,3,"start"],[-10,3,"end"],[0,-22,"middle"],[0,26,"middle"]];
  for(const {{m,i}} of labelOrder){{
    const isGem=GEM.has(m.group),dim=mode==="gemini"&&!isGem;
    if(mode==="gemini"&&!isGem)continue;
    const [cx,cy]=dots[i],txt=m.short,w=txt.length*6.6+8,h=13;
    let best=null,bestCost=1e9;
    for(const[dx,dy,anc]of offsets){{
      const x=cx+dx,y=cy+dy;
      const x0=anc==="end"?x-w:(anc==="middle"?x-w/2:x),x1=x0+w,y0=y-h+2,y1=y+2;
      if(x0<pad.l||x1>W-pad.r||y0<pad.t||y1>H-pad.b)continue;
      let cost=Math.hypot(dx,dy)*0.05;
      for(const b of placed)if(x0<b[2]&&x1>b[0]&&y0<b[3]&&y1>b[1])cost+=100;
      for(let j=0;j<dots.length;j++){{const[px,py]=dots[j];if(px>x0-5&&px<x1+5&&py>y0-5&&py<y1+5)cost+=25;}}
      if(cost<bestCost){{bestCost=cost;best=[x,y,anc,x0,y0,x1,y1];}}
      if(cost<2)break;
    }}
    if(!best||(bestCost>=100&&!isGem&&!pfIds.has(m.id)))continue;
    placed.push([best[3],best[4],best[5],best[6]]);
    svg.appendChild(mk("text",{{x:best[0],y:best[1],"text-anchor":best[2],class:"plab"+(isGem?" gem":"")+(dim?" dim":""),
      fill:isGem?COLORS[m.group]:"#e2e8f0"}},txt));
  }}
}}

let mode="all";
function render(){{
  draw("nwbTokChart",{{H:400,xk:"out",ok:m=>m.out!=null&&m.out>0,
    ticks:[[10000,"10k"],[30000,"30k"],[100000,"100k"],[300000,"300k"],[1000000,"1M"],[2000000,"2M"]],
    xTitleZh:"总输出 Token（Core + Nai-hub v1，含思考，对数刻度）",
    xTitleEn:"Total Output Tokens (Core + Nai-hub v1, incl. thinking, log scale)"}},mode);
  draw("nwbCostChart",{{H:390,xk:"cost",ok:m=>m.cost!=null&&m.cost>0,
    ticks:[[0.1,"$0.10"],[0.3,"$0.30"],[1,"$1"],[3,"$3"],[10,"$10"],[30,"$30"]],
    xTitleZh:"估算 API 费用 USD（Core + Nai-hub v1，对数刻度）",
    xTitleEn:"Estimated API Cost USD (Core + Nai-hub v1, log scale)"}},mode);
}}
document.querySelectorAll("#curvePills .cpill").forEach(b=>b.addEventListener("click",()=>{{
  mode=b.dataset.cmode;
  document.querySelectorAll("#curvePills .cpill").forEach(x=>x.classList.toggle("active",x===b));
  render();
}}));
document.addEventListener("click",ev=>{{if(ev.target.closest&&ev.target.closest(".lang button"))setTimeout(render,0);}});
render();
}})();
</script>
</section>"""
