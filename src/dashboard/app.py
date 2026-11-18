"""轻量仪表盘（FastAPI）：KPI 健康卡 / 待确认缺口 / 内容草稿(合规) / 趋势(目标线) / 闭环归因。

确认网关：你在此查看待发布草稿与打分。点"审核通过"只表示**内容合格、准予投放**，
系统不内置任何平台发布能力（无平台 API、无 RPA）——稿子会进入「待发布队列」，
等你或运营在平台侧真实发布后，回填真实文章链接才写入 publish_log 并参与归因。
数据源过滤：默认 source=real —— 隐藏 Mock 采集源与 mock 降级软文，只看真实的
（DeepSeek 真采 + 智谱真生成软文）；source=all 时展示全部（含 Mock）。
"""
from datetime import datetime

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse

from .. import db, config as cfgmod, attribution

app = FastAPI(title="GEO 仪表盘")

# Mock 采集源的展示名（与 config.yaml platforms 中 mock 的 label 一致）
MOCK = "Mock演示"


def _cfg():
    return cfgmod.load_config()


def _real(platform, source):
    """source=all 时全保留；否则剔除 Mock 采集源。"""
    return source == "all" or (platform or "") != MOCK


@app.get("/api/meta")
def api_meta():
    """页面初始化用：自家域名（高亮被引用的自家链接）、Mock 展示名、品牌实体、场景问句映射。"""
    cfg = _cfg()
    return {
        "own_domains": cfg.get("own_domains", []),
        "mock_label": MOCK,
        "brand": cfgmod.get_brand(cfg).get("name", ""),
        "scenarios": cfgmod.get_scenarios(cfg),
    }


@app.get("/api/snapshots")
def api_snapshots(limit: int = 50, source: str = "real"):
    if source == "all":
        return db.get_snapshots(limit=limit)
    return db.get_snapshots(limit=limit, exclude_platform=MOCK)


@app.get("/api/gaps")
def api_gaps(source: str = "real"):
    return [r for r in db.list_gaps() if _real(r.get("platform"), source)]


@app.get("/api/tickets")
def api_tickets(source: str = "real"):
    return [r for r in db.load_tickets() if _real(r.get("platform"), source)]


def _rows_of_statuses(fn, status):
    """按逗号分隔的状态列表取行（去重、按 id 升序）；all 表示不过滤。"""
    if status == "all":
        return fn(status=None)
    sts = [s.strip() for s in (status or "").split(",") if s.strip()]
    if len(sts) == 1:
        return fn(status=sts[0])
    seen, out = set(), []
    for s in sts:
        for r in fn(status=s):
            if r["id"] in seen:
                continue
            seen.add(r["id"])
            out.append(r)
    out.sort(key=lambda x: x["id"])
    return out


@app.get("/api/drafts")
def api_drafts(source: str = "real", status: str = "pending,approved"):
    """软文草稿列表。

    source：real=真实 LLM 生成（默认）；all=含 Mock 降级占位。
    status：逗号分隔状态，**默认 pending,approved** —— 已审核通过的稿还在等你在
    平台侧投放，不能因为点过「审核通过」就从列表里消失。
    archived（重生成时归档的旧稿）/ rejected 不在默认范围内；用 all 查看全部。
    """
    rows = _rows_of_statuses(db.list_content_drafts, status)
    if source == "all":
        return rows
    return [r for r in rows if (r.get("source") or "mock") == "real"]


@app.get("/api/variants")
def api_variants(source: str = "real", status: str = "pending,approved"):
    """多平台改写稿：按「场景 topic」分组返回，便于在每条主稿下展示各平台版本。

    status 规则同 /api/drafts：默认含 approved（已审核待发布的版本）。
    """
    rows = _rows_of_statuses(db.list_content_variants, status)
    if source != "all":
        rows = [r for r in rows if (r.get("source") or "mock") == "real"]
    by_term = {}
    for r in rows:
        by_term.setdefault(r["term"], []).append(r)
    return by_term


@app.get("/api/attribution")
def api_attribution(source: str = "real"):
    return [r for r in db.get_attribution() if _real(r.get("platform"), source)]


@app.get("/api/trends")
def api_trends(source: str = "real"):
    cfg = _cfg()
    target = cfg.get("kpi", {}).get("target_total")
    terms = sorted({r["term"] for r in db.get_snapshots()})
    out = {}
    for t in terms:
        pts = [
            {"round": h["round_idx"], "total": h["total"], "platform": h["platform"]}
            for h in db.get_term_history(t)
            if _real(h["platform"], source)
        ]
        out[t] = {"points": pts, "target": target}
    return out


@app.get("/api/kpi")
def api_kpi(source: str = "real"):
    cfg = _cfg()
    kpi = cfg.get("kpi", {})
    # 场景化后：KPI 覆盖所有「提问场景」（不再只统计品牌词）
    own_terms = [s["topic"] for s in cfgmod.get_scenarios(cfg)]
    rows, ok, dom_ok = [], 0, 0
    for term in own_terms:
        if source == "all":
            snaps = db.get_snapshots(term=term, limit=1)
        else:
            snaps = db.get_snapshots(term=term, limit=1, exclude_platform=MOCK)
        if not snaps:
            continue
        s = snaps[0]
        total_ok = float(s["total"]) >= float(kpi.get("target_total", 0))
        dom_ok_flag = int(s.get("domain_cited", 0)) >= int(kpi.get("target_domain_hits", 1))
        if total_ok:
            ok += 1
        if dom_ok_flag:
            dom_ok += 1
        rows.append({
            "term": term, "total": s["total"], "mention": s["mention"],
            "domain_cited": int(s.get("domain_cited", 0)),
            "total_ok": total_ok, "dom_ok": dom_ok_flag,
        })
    n = len(own_terms) or 1
    return {
        "target_total": kpi.get("target_total"),
        "target_mention_rate": kpi.get("target_mention_rate"),
        "target_domain_hits": kpi.get("target_domain_hits"),
        "health_rate": round(ok / n * 100),
        "domain_hit_rate": round(dom_ok / n * 100),
        "terms": rows,
    }


@app.get("/api/competitor_compare")
def api_competitor_compare(source: str = "real"):
    """竞品识别按采集源过滤：source=real 时剔除 Mock 造出来的"品牌提及"，只看真实 AI 回答。"""
    exclude = None if source == "all" else MOCK
    all_rows = db.get_competitor_compare(exclude_platform=exclude)
    rounds = sorted({r["round_idx"] for r in all_rows})
    latest = rounds[-1] if rounds else None
    by_query = {}
    for r in all_rows:
        if r["round_idx"] == latest:
            by_query.setdefault(r["query"], []).append(r)
    own_trend = {}
    for r in all_rows:
        if r["brand_type"] == "own":
            own_trend.setdefault(r["brand"], []).append(
                {"round": r["round_idx"], "rank": r["rank"], "share": r["share"]})
    return {"latest_round": latest, "by_query": by_query, "own_trend": own_trend, "rounds": rounds}


@app.post("/api/gaps/{gid}/confirm")
def confirm(gid: int):
    db.update_gap_status(gid, "approved")
    return {"ok": True}


@app.post("/api/gaps/{gid}/reject")
def reject(gid: int):
    db.update_gap_status(gid, "rejected")
    return {"ok": True}


@app.post("/api/drafts/{did}/approve")
def approve_draft(did: int):
    """审核通过主稿：标记 approved，并推进「待发布队列」。

    与旧行为的区别：不再把拼接出来的假链接写进 publish_log。
    「审核通过」只代表内容合格准予投放，不等于已经发布到平台。
    """
    db.update_content_draft_status(did, "approved")
    d = next((x for x in db.list_content_drafts() if x["id"] == did), None)
    qid = None
    if d:
        qid = db.enqueue_publish(
            d["term"], d["platform"], platform_label="主稿·通用体", draft_id=did,
            note="审核通过，等待在平台侧真实发布",
            created_at=datetime.now().isoformat(timespec="seconds"))
    return {"ok": True, "queued": qid, "published": False}


@app.post("/api/drafts/{did}/reject")
def reject_draft(did: int):
    db.update_content_draft_status(did, "rejected")
    return {"ok": True}


def _variant_by_id(vid: int):
    return next((x for x in db.list_content_variants() if x["id"] == vid), None)


@app.post("/api/variants/{vid}/approve")
def approve_variant(vid: int):
    """审核通过某个平台改写稿：标记 approved 并推进待发布队列（不等于已发布）。"""
    db.update_content_variant_status(vid, "approved")
    v = _variant_by_id(vid)
    qid = None
    if v:
        qid = db.enqueue_publish(
            v["term"], v["platform"], platform_label=v.get("platform_label") or "",
            draft_id=v.get("draft_id"), variant_id=vid,
            note="审核通过，等待在平台侧真实发布",
            created_at=datetime.now().isoformat(timespec="seconds"))
    return {"ok": True, "queued": qid, "published": False}


@app.post("/api/variants/{vid}/reject")
def reject_variant(vid: int):
    db.update_content_variant_status(vid, "rejected")
    return {"ok": True}


@app.get("/api/queue")
def api_queue(source: str = "real", status: str = "queued"):
    """待发布队列：已审核通过、尚未真实投放的稿子。"""
    return db.list_publish_queue(status=None if status == "all" else status)


@app.post("/api/queue/{qid}/publish")
async def mark_queue_published(qid: int, request: Request):
    """回填真实文章链接 —— 唯一会写 publish_log 的入口，必须在平台已发布后调用。

    本接口不向任何平台发起请求，只登记「这次真实发布」的结果并重算归因。
    """
    body = {}
    try:
        body = await request.json()
    except Exception:
        body = {}
    url = (body.get("url") or "").strip()
    if not url.startswith("http://") and not url.startswith("https://"):
        return JSONResponse({"ok": False, "error": "请填写真实文章链接（http/https）"},
                            status_code=400)
    if not db.get_queue_item(qid):
        return JSONResponse({"ok": False, "error": "队列项不存在"}, status_code=404)
    item = db.mark_queue_published(
        qid, url, published_at=datetime.now().isoformat(timespec="seconds"))
    attribution.compute_and_store(db.latest_round())
    return {"ok": True, "url": item["target_url"] if item else url}


@app.post("/api/queue/{qid}/skip")
def skip_queue(qid: int):
    db.update_queue_status(qid, "skipped", note="人工跳过，未投放")
    return {"ok": True}


HTML = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>GEO 仪表盘</title>
<style>
  body{font-family:-apple-system,Segoe UI,Roboto,'PingFang SC','Microsoft YaHei',sans-serif;
       background:#f5f6f8;color:#1f2329;margin:0;padding:24px;}
  h1{font-size:20px;margin:0 0 4px}
  .sub{color:#888;font-size:13px;margin-bottom:14px}
  .filters{display:flex;gap:8px;align-items:center;margin-bottom:16px}
  .chip{cursor:pointer;border:1px solid #dfe3e8;background:#fff;color:#555;border-radius:20px;
        padding:6px 14px;font-size:13px}
  .chip.active{background:#1f6feb;border-color:#1f6feb;color:#fff}
  .filters .hint{color:#9aa0a6;font-size:12px;margin-left:6px}
  .kpis{display:flex;gap:12px;margin-bottom:16px}
  .kpi{background:#fff;border:1px solid #eaecef;border-radius:12px;padding:12px 16px;flex:1}
  .kpi .v{font-size:24px;font-weight:600}
  .kpi .l{font-size:12px;color:#888;margin-top:2px}
  .grid{display:grid;grid-template-columns:1.1fr 1fr;gap:20px}
  .card{background:#fff;border:1px solid #eaecef;border-radius:12px;padding:16px;margin-bottom:16px}
  .card h2{font-size:15px;margin:0 0 12px}
  .gap{border:1px solid #f0e0c8;background:#fffaf2;border-radius:10px;padding:12px;margin-bottom:10px}
  .gap .meta{font-size:13px;color:#444}
  .gap .trig{display:inline-block;background:#f0883e;color:#fff;border-radius:6px;padding:1px 8px;font-size:12px;margin-left:6px}
  .draft{border:1px solid #e3eaf6;background:#f7faff;border-radius:10px;padding:12px;margin-bottom:10px}
  .draft .meta{font-size:13px;color:#444}
  .draft .body{white-space:pre-wrap;font-size:13px;color:#2b2f36;line-height:1.7;
       background:#fff;border:1px solid #eef0f2;border-radius:8px;padding:10px 12px;
       margin:6px 0;max-height:280px;overflow:auto}
  .badge{display:inline-block;border-radius:6px;padding:1px 8px;font-size:12px;margin-left:6px}
  .pass{background:#e6f7ee;color:#18a058}.warn{background:#fff4e0;color:#ba7517}.block{background:#fdeaea;color:#e24b4a}
  button{cursor:pointer;border:none;border-radius:8px;padding:6px 14px;font-size:13px;margin-right:8px}
  .ok{background:#18a058;color:#fff}.no{background:#e24b4a;color:#fff}.ai{background:#3b6fe0;color:#fff}
  table{width:100%;border-collapse:collapse;font-size:13px}
  th,td{text-align:left;padding:6px 8px;border-bottom:1px solid #f0f0f0}
  th{color:#888;font-weight:500}
  .pill{display:inline-block;border-radius:6px;padding:1px 8px;font-size:12px}
  .pos{background:#e6f7ee;color:#18a058}.neg{background:#fdeaea;color:#e24b4a}.neu{background:#eef0f2;color:#666}
  .trend-row{display:flex;align-items:center;gap:10px;margin-bottom:8px}
  .trend-row .name{width:140px;font-size:13px}
  svg{width:100%;height:44px}
  .attr{font-size:13px;color:#444;margin-bottom:6px}
  .hit{color:#18a058}.miss{color:#e24b4a}
  .snap{border:1px solid #eaecef;border-radius:10px;margin-bottom:8px;background:#fff}
  .snap>summary{cursor:pointer;padding:8px 10px;font-size:13px;display:flex;gap:8px;
       align-items:center;list-style:none;flex-wrap:wrap}
  .snap>summary::-webkit-details-marker{display:none}
  .snap>summary::before{content:'▸';color:#9aa0a6;font-size:11px}
  .snap[open]>summary::before{content:'▾'}
  .snap[open]>summary{border-bottom:1px solid #f2f3f5}
  .snap .score{margin-left:auto;font-weight:700;font-size:14px}
  .snap .ask{margin:8px 10px 0;font-size:12px;color:#3b6fe0;background:#f2f7ff;
       border-left:3px solid #9dc0ff;border-radius:0 6px 6px 0;padding:6px 10px;line-height:1.6}
  .snap .dims{padding:8px 10px 0;font-size:12px;color:#666}
  .answer{white-space:pre-wrap;font-size:13px;line-height:1.75;color:#2b2f36;background:#fbfcfd;
       border:1px solid #eef0f2;border-radius:8px;padding:10px 12px;margin:10px;
       max-height:380px;overflow:auto}
  .cites{margin:0 10px 10px;font-size:12px;color:#666;line-height:2}
  .cites a{color:#3b6fe0;text-decoration:none;margin-right:8px}
  .cites a.own{background:#eef4ff;border:1px solid #cfe0ff;border-radius:4px;padding:1px 6px;font-weight:600}
  /* 多平台改写版本 */
  .vars{margin-top:12px;border-top:1px dashed #d8dbe0;padding-top:10px}
  .vtitle{font-size:12px;color:#666;margin-bottom:6px}
  .vtabs{display:flex;flex-wrap:wrap;gap:6px;margin-bottom:8px}
  .vtab{cursor:pointer;border:1px solid #d0d4da;background:#fff;color:#333;border-radius:14px;
        padding:4px 10px;font-size:12px;line-height:1.4}
  .vtab:hover{border-color:#1f6feb;color:#1f6feb}
  .vtab.on{background:#1f6feb;border-color:#1f6feb;color:#fff}
  .vbox{border:1px solid #e6e8eb;border-radius:8px;padding:10px;background:#fafbfc}
  .vbox .body{max-height:340px}
  /* 待发布队列 */
  .qnote{font-size:12px;color:#8a6d3b;background:#fffaf2;border:1px solid #f0e0c8;
       border-radius:8px;padding:8px 10px;line-height:1.6;margin-bottom:10px}
  .qitem{border:1px solid #e6e8eb;border-radius:10px;padding:10px;margin-bottom:8px;background:#fff}
  .qitem .meta{font-size:13px;color:#444}
  .qitem input{border:1px solid #d0d4da;border-radius:6px;padding:5px 8px;font-size:12px;
       width:calc(100% - 190px);margin-right:6px}
  .qitem.done{background:#f6fdf9;border-color:#cdeeda}
  .qitem.drop{background:#fafafa;border-color:#eaecef;color:#999}
  .linkbtn{background:none;border:none;color:#3b6fe0;text-decoration:underline;
       padding:0 2px;font-size:12px;margin:0}
</style></head>
<body>
<h1>GEO 全自动流程 · 仪表盘</h1>
<div class="sub">提问＝用户场景问句 · 判定＝我方品牌是否被 AI 提及/排第几 · KPI 健康卡 / 缺口 / 草稿（含各平台改写版本） / 趋势 / 归因</div>

<div class="filters">
  <button id="f-real" class="chip active" onclick="setSource('real')">只看真实（DeepSeek + 智谱真软文）</button>
  <button id="f-all" class="chip" onclick="setSource('all')">全部（含 Mock）</button>
  <span class="hint" id="srcHint">当前：已隐藏 Mock 采集源与 mock 降级软文</span>
</div>

<div class="kpis" id="kpis"><div class="kpi">加载中…</div></div>

<div class="grid">
  <div>
    <div class="card"><h2>待确认缺口队列</h2><div id="gaps">加载中…</div></div>
    <div class="card"><h2>验收工单（缺口→复采验收闭环）</h2><div id="tickets">加载中…</div></div>
    <div class="card"><h2>内容草稿（生成+合规闸门）</h2><div id="drafts">加载中…</div></div>
  </div>
  <div>
    <div class="card"><h2>最近快照（打分 · 点开看 AI 原文与引用）</h2><div id="snaps">加载中…</div></div>
    <div class="card"><h2>各词 GEO 得分趋势（含目标线）</h2><div id="trends">加载中…</div></div>
    <div class="card"><h2>AI 回答中的品牌同台（每个提问场景里 AI 推荐了谁）</h2><div id="comp">加载中…</div></div>
    <div class="card">
      <h2>待发布队列（系统不代发，需在平台侧真实投放）</h2>
      <div class="qnote">审核通过只代表内容合格。请自行到对应平台发布，发布完成后把真实文章链接回填到这里，
        该条才会进入下方的发布记录与归因统计。</div>
      <div id="queue">加载中…</div>
    </div>
    <div class="card"><h2>闭环归因（真实发布→被引用回流）</h2><div id="attr">加载中…</div></div>
  </div>
</div>
<script>
let SOURCE='real';
let OWN_DOMAINS=[];
let QSHOW=20;          // 待发布队列默认展示条数（0 = 全部）
let TOPIC_Q={};        // topic -> {intent, question}（场景问句映射）
let BRAND='云栖木门';   // 我方品牌实体（判定目标）
function parseCites(raw){
  if(!raw) return [];
  try{ const a=JSON.parse(raw); return Array.isArray(a)? a.filter(Boolean):[]; }catch(e){ return []; }
}
function isOwn(u){ return OWN_DOMAINS.some(d=>d && u.indexOf(d)>=0); }
function shortUrl(u){
  const s=u.replace('https://','').replace('http://','');
  return s.length>52? s.slice(0,52)+'…': s;
}
function setSource(s){
  SOURCE=s;
  document.getElementById('f-real').className='chip'+(s==='real'?' active':'');
  document.getElementById('f-all').className='chip'+(s==='all'?' active':'');
  document.getElementById('srcHint').textContent = s==='real'
    ? '当前：已隐藏 Mock 采集源与 mock 降级软文'
    : '当前：显示全部（含 Mock）';
  load();
}
function esc(t){return (t==null?'':String(t)).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');}
async function load(){
  const q='?source='+SOURCE;

  try{
    const meta=await (await fetch('/api/meta')).json();
    OWN_DOMAINS=meta.own_domains||[];
    if(meta.brand) BRAND=meta.brand;
    TOPIC_Q={};
    (meta.scenarios||[]).forEach(s=>{TOPIC_Q[s.topic]={intent:s.intent,question:s.question};});
  }catch(e){}

  const kpi=await (await fetch('/api/kpi'+q)).json();
  document.getElementById('kpis').innerHTML=
    `<div class="kpi"><div class="v">${kpi.health_rate}%</div><div class="l">核心词达标率(目标总分${kpi.target_total})</div></div>`+
    `<div class="kpi"><div class="v">${kpi.domain_hit_rate}%</div><div class="l">域名被引率(目标≥${kpi.target_domain_hits})</div></div>`+
    `<div class="kpi"><div class="v">${kpi.target_mention_rate}%</div><div class="l">目标提及率</div></div>`;

  const gaps=await (await fetch('/api/gaps'+q)).json();
  const g=document.getElementById('gaps');
  if(!gaps.length){g.innerHTML='<div class="meta">暂无缺口任务，闭环健康 ✅</div>';}
  else g.innerHTML=gaps.map(x=>`
    <div class="gap">
      <div class="meta"><b>${esc(x.term)}</b> @ ${esc(x.platform)}
        <span class="trig">${esc(x.trigger)}</span> · ${esc(x.status)}</div>
      <div style="margin-top:8px">
        ${x.status==='pending'?
          `<button class="ok" onclick="act('gaps',${x.id},'confirm')">采纳为选题</button>
           <button class="no" onclick="act('gaps',${x.id},'reject')">驳回</button>`:'(已处理)'}
      </div>
    </div>`).join('');

  const tickets=await (await fetch('/api/tickets'+q)).json();
  const tk=document.getElementById('tickets');
  if(!tickets.length){tk.innerHTML='<div class="meta">暂无工单，闭环健康 ✅</div>';}
  else tk.innerHTML=tickets.map(x=>`
    <div class="gap">
      <div class="meta"><b>${esc(x.term)}</b> @ ${esc(x.platform)}
        <span class="trig">${x.status==='open'?'未达标':'已闭环'}</span> · 基线 ${x.baseline_total}</div>
      <div class="meta">验收: ${esc(x.acceptance||'')} · 轮次 ${x.last_verified_round || '-'}</div>
    </div>`).join('');

  const drafts=await (await fetch('/api/drafts'+q)).json();
  const variants=await (await fetch('/api/variants'+q)).json();
  const d=document.getElementById('drafts');
  if(!drafts.length){d.innerHTML='<div class="meta">暂无生成草稿</div>';}
  else d.innerHTML=drafts.map(x=>{
    const bs=(x.compliance_status==='pass')?'pass':((x.compliance_status==='warn')?'warn':'block');
    const issues=esc((x.compliance_issues||'').replace(/[\\[\\]"]/g,''));
    const isReal=(x.source||'mock')==='real';
    const vs=variants[x.term]||[];
    const vHtml = vs.length ? `<div class="vars">
      <div class="vtitle">📱 平台改写版本 ${vs.length} 个 · 点标签切换（同一事实，按各平台体裁转译）</div>
      <div class="vtabs">${vs.map((v,i)=>
        `<button class="vtab${i===0?' on':''}" onclick="showVar(this,'v${x.id}_${v.id}')">${esc(v.platform_label)} · ${v.char_count}字</button>`
      ).join('')}</div>
      ${vs.map((v,i)=>{
        const vbs=(v.compliance_status==='pass')?'pass':((v.compliance_status==='warn')?'warn':'block');
        return `<div class="vbox" id="v${x.id}_${v.id}" style="display:${i===0?'block':'none'}">
          <div class="meta"><span class="badge ${vbs}">合规:${esc(v.compliance_status)}</span>
            <span class="badge neu">${esc(v.platform_label)}版本</span>
            <span style="color:#888">· 目标体裁 ${esc(v.platform_label)} · ${v.char_count} 字</span></div>
          <div class="body">${esc(v.content)}</div>
          <div style="margin-top:8px">
            ${v.status==='pending'?
              `<button class="ai" onclick="act('variants',${v.id},'approve')">审核通过（待发布到${esc(v.platform_label)}）</button>
               <button class="no" onclick="act('variants',${v.id},'reject')">驳回</button>`
              :`<span class="badge neu">${v.status==='approved'?'已审核 · 见右侧待发布队列':'已驳回'}</span>`}
          </div>
        </div>`;}).join('')}
    </div>` : '';
    return `<div class="draft">
      <div class="meta"><b>${esc(x.term)}</b> @ ${esc(x.platform)}
        <span class="badge ${bs}">合规:${esc(x.compliance_status)}</span> · ${esc(x.status)}
        <span class="badge ${isReal?'pass':'neu'}">${isReal?'真实·AI生成':'Mock占位'}</span>
        <span class="badge neu">主稿·通用体</span></div>
      <div class="body">${esc(x.content)}</div>
      ${issues?`<div class="meta" style="color:#ba7517">⚠ ${issues}</div>`:''}
      <div style="margin-top:8px">
        ${x.status==='pending'?
          `<button class="ai" onclick="act('drafts',${x.id},'approve')">审核通过（进待发布队列）</button>
           <button class="no" onclick="act('drafts',${x.id},'reject')">驳回</button>`
          :`<span class="badge neu">${x.status==='approved'?'已审核 · 见右侧待发布队列':'已驳回'}</span>`}
      </div>
      ${vHtml}
    </div>`;}).join('');

  const snaps=await (await fetch('/api/snapshots?limit=60&source='+SOURCE)).json();
  const sn=document.getElementById('snaps');
  sn.innerHTML = snaps.length? snaps.map(s=>{
    const sc=s.sentiment==='正面'?'pos':(s.sentiment==='负面'?'neg':'neu');
    const cites=parseCites(s.citations);
    const ans=s.answer||'';
    const anyOwn=cites.some(isOwn);
    const citeHtml = cites.length
      ? `<div class="cites"><b>AI 引用来源 ${cites.length} 条</b>${anyOwn?' <span class="hit">（含我方域名 ✅）</span>':''}：<br>`+
        cites.map(u=>{
          const own=isOwn(u);
          return `<a href="${esc(u)}" target="_blank" rel="noopener" class="${own?'own':''}">${esc(shortUrl(u))}${own?' ←我方':''}</a>`;
        }).join('')+`</div>`
      : `<div class="cites">该条无引用来源</div>`;
    const qmeta=TOPIC_Q[s.term]||{};
    const hitMe=Number(s.mention)>=50;
    // 实体信息准确度（第2期起才有值，旧快照为 null）
    const ea=(s.entity_accuracy===null||s.entity_accuracy===undefined)?null:Number(s.entity_accuracy);
    const eaCls=ea===null?'neu':(ea>=80?'pos':(ea>=60?'neu':'neg'));
    const eaTxt=ea===null?'旧期无':ea;
    return `<details class="snap">
      <summary>
        <span class="pill neu">第${s.round_idx}期</span>
        <b>${esc(s.term)}</b>
        ${qmeta.intent?`<span class="pill neu">${esc(qmeta.intent)}</span>`:''}
        <span style="color:#888">@ ${esc(s.platform)}</span>
        <span class="pill ${hitMe?'pos':'neg'}">${hitMe?'提及我方':'未提及'}</span>
        <span style="color:#888">原文 ${ans.length} 字</span>
        <span class="score">${s.total}</span>
      </summary>
      ${qmeta.question?`<div class="ask">用户问法：${esc(qmeta.question)}</div>`:''}
      <div class="dims">判定品牌：<b>${esc(BRAND)}</b> · 提及 ${s.mention} · 位次 ${s.rank||'-'} · 情感 <span class="pill ${sc}">${esc(s.sentiment)}</span> · 完整度 ${s.completeness} · CTA ${s.cta} · 实体准确度 <span class="pill ${eaCls}">${eaTxt}</span> · 域名被引 ${s.domain_cited? '<b class="hit">是</b>':'否'} · 采集于 ${esc((s.created_at||'').replace('T',' '))}</div>
      <div class="answer">${esc(ans)||'（该条无原文）'}</div>
      ${citeHtml}
    </details>`;
  }).join('') : '<div class="meta">暂无快照</div>';

  const tr=await (await fetch('/api/trends'+q)).json();
  document.getElementById('trends').innerHTML=Object.keys(tr).map(name=>{
    const pts=tr[name].points; if(!pts.length) return '';
    const target=tr[name].target;
    const max=100, w=240, h=36;
    const step=pts.length>1?w/(pts.length-1):0;
    const d=pts.map((p,i)=>`${i*step},${h-(p.total/max)*h}`).join(' ');
    const ty=target?`${h-(target/max)*h}`:0;
    const tl=target?`<line x1="0" y1="${ty}" x2="${w}" y2="${ty}" stroke="#e24b4a" stroke-width="1" stroke-dasharray="4 3"/>`:'';
    return `<div class="trend-row"><div class="name">${esc(name)}</div>
      <svg viewBox="0 0 ${w} ${h}" preserveAspectRatio="none">
        ${tl}<polyline points="${d}" fill="none" stroke="#3b6fe0" stroke-width="2"/></svg></div>`;
  }).join('');

  const cc=await (await fetch('/api/competitor_compare'+q)).json();
  const c=document.getElementById('comp');
  if(!cc.rounds.length){c.innerHTML='<div class="meta">暂无竞品对比数据（运行含 competitor_scan 的周期后显示）</div>';}
  else {
    let html='';
    for(const k of Object.keys(cc.by_query)){
      const rs=cc.by_query[k].slice().sort((a,b)=> (b.mentioned-a.mentioned)|| (a.rank-b.rank));
      const ownHit=cc.by_query[k].some(r=>r.brand_type==='own'&&r.mentioned);
      const short=k.length>44? k.slice(0,44)+'…':k;
      html+=`<div style="margin-bottom:10px"><div class="meta" style="font-weight:600">${esc(short)}
        ${ownHit?'<span class="pill pos">AI 已提及我方</span>':'<span class="pill neg">未提及我方</span>'}</div><table>`+
        `<tr><th>品牌</th><th>类型</th><th>提及</th><th>位次</th><th>声量占比</th></tr>`+
        rs.map(r=>{
          const isOwn=r.brand_type==='own';
          const cls=isOwn?'style="background:#eef4ff;font-weight:600"':'';
          const men=r.mentioned?'✓':'·';
          const rk=r.mentioned?('#'+r.rank):'-';
          return `<tr ${cls}><td>${esc(r.brand)}</td><td>${r.brand_type==='own'?'我方':'竞品'}</td>`+
            `<td>${men}</td><td>${rk}</td><td>${r.mentioned? Math.round(r.share*100)+'%':'-'}</td></tr>`;
        }).join('')+`</table></div>`;
    }
    c.innerHTML=html;
  }

  const que=await (await fetch('/api/queue?status=all&source='+SOURCE)).json();
  const qe=document.getElementById('queue');
  const queued=que.filter(x=>x.status==='queued');
  const published=que.filter(x=>x.status==='published');
  const others=que.filter(x=>x.status!=='queued'&&x.status!=='published');
  if(!que.length){
    qe.innerHTML='<div class="meta">队列为空 —— 在上方草稿或平台版本点「审核通过」即进入队列。</div>';
  } else {
    const shown=QSHOW? queued.slice(0,QSHOW): queued;
    let qh=`<div class="meta" style="margin-bottom:8px">待投放 <b>${queued.length}</b> 条 · 已回填链接 <b>${published.length}</b> 条`
      +(others.length?` · 跳过 ${others.length} 条`:'')+`</div>`;
    qh+=shown.map(x=>`
      <div class="qitem">
        <div class="meta"><b>${esc(x.term)}</b> @ <span class="badge neu">${esc(x.platform_label||x.platform)}</span>
          <span class="pill neu">待投放</span></div>
        <div class="meta" style="color:#888;font-size:12px;margin:4px 0">${esc(x.note||'')} · 入队 ${esc((x.created_at||'').replace('T',' '))}</div>
        <div style="margin-top:6px">
          <input id="qu${x.id}" placeholder="平台侧发布完成后，粘贴真实文章链接 https://...">
          <button class="ok" onclick="markPublished(${x.id})">标记已发布</button>
          <button class="no" onclick="skipQueue(${x.id})">跳过</button>
        </div>
      </div>`).join('');
    qh+=published.map(x=>`
      <div class="qitem done">
        <div class="meta"><b>${esc(x.term)}</b> @ <span class="badge neu">${esc(x.platform_label||x.platform)}</span>
          <span class="pill pos">已发布</span></div>
        <div class="meta" style="font-size:12px;margin-top:4px">
          <a href="${esc(x.target_url)}" target="_blank" rel="noopener">${esc(shortUrl(x.target_url||''))}</a>
          · 回填于 ${esc((x.published_at||'').replace('T',' '))}</div>
      </div>`).join('');
    qh+=others.map(x=>`
      <div class="qitem drop"><div class="meta">${esc(x.term)} @ ${esc(x.platform_label||x.platform)}
        <span class="badge neu">${esc(x.status)}</span>
        <span style="font-size:12px">· ${esc(x.note||'')}</span></div></div>`).join('');
    if(queued.length>shown.length){
      qh+=`<div class="meta" style="margin-top:6px">还有 <b>${queued.length-shown.length}</b> 条待投放未显示
        <button class="linkbtn" onclick="queueShowMore()">展开全部 ${queued.length} 条</button></div>`;
    } else if(queued.length>20){
      qh+=`<div class="meta" style="margin-top:6px">
        <button class="linkbtn" onclick="queueCollapse()">收起为前 20 条</button></div>`;
    }
    qe.innerHTML=qh;
  }

  const at=await (await fetch('/api/attribution'+q)).json();
  const a=document.getElementById('attr');
  if(!at.length){a.innerHTML='<div class="meta">暂无真实发布记录 —— 在待发布队列回填真实链接后，这里才有归因数据。</div>';}
  else a.innerHTML=at.map(x=>{
    const cls=x.cited_back?'hit':'miss';
    const txt=x.cited_back?'✓ 已被 AI 当信源引用':'· 尚未回流';
    return `<div class="attr"><b>${esc(x.term)}</b> @ ${esc(x.platform)} → <span class="${cls}">${txt}</span><br>
      <span style="font-size:12px;color:#888">${esc(shortUrl(x.published_url||''))}</span></div>`;
  }).join('');
}
function showVar(btn,boxId){
  const wrap=btn.closest('.vars');
  if(!wrap) return;
  wrap.querySelectorAll('.vtab').forEach(b=>b.classList.remove('on'));
  btn.classList.add('on');
  wrap.querySelectorAll('.vbox').forEach(b=>b.style.display='none');
  const t=document.getElementById(boxId);
  if(t) t.style.display='block';
}
async function act(kind,id,op){
  const r=await fetch(`/api/${kind}/${id}/${op}`,{method:'POST',body:JSON.stringify({source:SOURCE})});
  let j={}; try{ j=await r.json(); }catch(e){}
  if(op==='approve' && j.queued){
    alert('已审核通过，进入「待发布队列」（第 '+j.queued+' 号）。\n\n'
      +'注意：系统不会自动发到任何平台。请自行到对应平台发布，'
      +'发布完成后回到待发布队列粘贴真实文章链接，才会计入发布记录与归因。');
  }
  load();
}
async function markPublished(qid){
  const el=document.getElementById('qu'+qid);
  const url=((el&&el.value)||'').trim();
  if(!/^https?:[/]{2}/.test(url)){
    alert('请填写真实文章链接（http/https 开头）。\n本系统不会代你发布，链接必须来自平台侧真实发布结果。');
    return;
  }
  const r=await fetch(`/api/queue/${qid}/publish`,{method:'POST',
    headers:{'Content-Type':'application/json'},body:JSON.stringify({url})});
  const j=await r.json();
  if(!j.ok){ alert(j.error||'回填失败'); return; }
  load();
}
async function skipQueue(qid){
  await fetch(`/api/queue/${qid}/skip`,{method:'POST'});
  load();
}
function queueShowMore(){ QSHOW=0; load(); }
function queueCollapse(){ QSHOW=20; load(); }
load(); setInterval(load, 15000);
</script>
</body></html>"""


@app.get("/", response_class=HTMLResponse)
def index():
    return HTML
