"""流水线编排（场景化版）：采集(场景问句) -> 打分(以我方品牌实体为判定目标) ->
缺口识别(KPI触发) -> 生成软文草稿+合规闸门 -> 缺口入队 -> 工单闭环 -> 演示发布+归因。

方向修正（2026-09-16，用户指出「应该提问场景，而不是竞争对手」）：
  · 提问 = 用户真实场景问句（scenarios.question），不是竞品品牌名；
    真实用户不会拿「星辰木门滨海」去问 AI，问竞品只会得到竞品答案，属无效监控。
  · 判定 = 我方品牌实体（monitor.brand.aliases）是否被 AI 在回答中提及及位次；
    旧逻辑用提问词判定（term_name in answer），问什么答什么必然高分，属方向性错误。
  · 竞品 = 只在「每条回答」里识别提到了哪些品牌，做同台对比，不作为提问输入。
"""
import json
from datetime import datetime

from . import db, config as cfgmod
from .models import ContentDraft
from .scorer import score
from .gap import detect_gaps, record_gaps
from .collectors import get_collector
from . import compliance
from .generators import generate_soft_article
from . import attribution
from . import competitor as competitor_mod


def _register_gap_tickets(round_idx, detected=None):
    """把本期新触发的 pending 缺口登记为验收工单（带基线总分，幂等去重）。借鉴 GeoLook 的工单闭环。

    detected: 本轮 run_cycle 实际触发缺口的 (platform, term, trigger, scene) 列表；
              仅登记这些缺口，避免把历史 pending 缺口一次性全建成工单（防 backlog 噪声）。
    """
    try:
        gaps = db.list_gaps(status="pending")
        existing = {t["gap_id"] for t in db.load_tickets(status="open") if t.get("gap_id")}
    except Exception:
        return
    detected_set = {(p, t, trig) for (p, t, trig, _s) in (detected or [])}
    scene_of = {(p, t, trig): s for (p, t, trig, s) in (detected or [])}
    for g in gaps:
        key = (g.get("platform"), g.get("term"), g.get("trigger"))
        if detected_set and key not in detected_set:
            continue  # 只登记本轮新触发的缺口
        gid = g.get("id")
        if gid in existing:   # 已建过工单，跳过
            continue
        term = g.get("term") or ""
        platform = g.get("platform") or "DeepSeek"
        scene = scene_of.get(key, "")
        baseline = 0
        try:
            conn = db.get_conn()
            row = conn.execute(
                "SELECT total FROM snapshots WHERE round_idx=? AND platform=? AND term=? "
                "ORDER BY id DESC LIMIT 1",
                (round_idx, platform, term),
            ).fetchone()
            conn.close()
            baseline = row["total"] if row else 0
        except Exception:
            baseline = 0
        acceptance = (g.get("acceptance")
                      or "该场景下我方品牌被 AI 提及，或总分较基线 +5")
        db.save_ticket(gid, platform, term, scene, acceptance, baseline)


def run_cycle(cfg=None, mock_only: bool = False, round_idx: int = None) -> dict:
    cfg = cfg or cfgmod.load_config()
    if round_idx is None:
        round_idx = db.latest_round() + 1

    weights = cfg["scoring"]["weights"]
    thresholds = cfg["scoring"]["thresholds"]
    kpi = cfg.get("kpi", {})
    own_domains = cfg.get("own_domains", []) or []
    geo_context = cfg.get("monitor", {}).get("geo_context", []) or []
    geo_exclude = cfg.get("monitor", {}).get("geo_exclude", []) or []   # 异地同名前缀（排除误判用）
    platforms = cfgmod.get_platforms(cfg)
    scenarios = cfgmod.get_scenarios(cfg)
    brand = cfgmod.get_brand(cfg)
    brand_name = brand.get("name") or "云栖木门"
    brand_aliases = brand.get("aliases") or [brand_name]
    competitors = cfgmod.get_competitors(cfg)
    comp_cfg = cfg.get("monitor", {}).get("competitor_scan", {}) or {}
    comp_enabled = bool(comp_cfg.get("enabled", True))

    summary = []
    gap_topics = []            # 本期触发缺口的场景 topic（去重，循环后统一生成软文）
    gap_topic_meta = {}        # topic -> (intent, question)
    detected_this_round = []   # (platform, topic, trigger, intent)，用于工单登记过滤
    brand_hit_cnt = 0          # 我方品牌被 AI 提及的回答数
    scanned_cnt = 0            # 做了品牌识别的回答数

    for p in platforms:
        if mock_only:
            # 演示模式：只跑 Mock（无视 enabled，方便随时演示）
            if p.get("adapter") != "mock":
                continue
        elif not p.get("enabled", True):
            continue
        try:
            col = get_collector(p, cfg)
        except Exception as e:
            summary.append(f"[跳过]{p.get('label')}: 采集器初始化失败 {e}")
            continue
        label = p["label"]
        for sc in scenarios:
            topic = sc["topic"]
            intent = sc["intent"]
            question = sc["question"] or topic

            # 用「用户场景问句」采集（不再是关键词/竞品名拼模板）
            try:
                r = col.collect(topic, intent, round_idx, query=question)
            except Exception as e:
                summary.append(f"[采集失败]{label}/{topic}({question[:18]}…): {e}")
                continue

            answer = (r or {}).get("answer", "") or ""
            citations = (r or {}).get("citations", []) or []

            # 回答内品牌识别（含我方）：得出我方位次 + 同台品牌行
            brand_rank = None
            if comp_enabled and answer:
                try:
                    rows = competitor_mod.scan(answer, [brand_name], competitors,
                                               query=question, round_idx=round_idx,
                                               platform=label)
                except Exception:
                    rows = []
                if rows:
                    scanned_cnt += 1
                    own_rows = [x for x in rows if x["brand_type"] == "own" and x["mentioned"]]
                    if own_rows:
                        brand_rank = min(x["rank"] for x in own_rows)
                        brand_hit_cnt += 1
                    keep = [x for x in rows if x["mentioned"] or x["brand_type"] == "own"]
                    if keep:
                        db.insert_competitor_compare(keep)

            # 打分：判定对象是我方品牌实体，不是提问词
            snap = score(topic, intent, answer, weights, thresholds, round_idx,
                         citations=citations, own_domains=own_domains, geo_context=geo_context,
                         geo_exclude=geo_exclude,
                         real_rank=p.get("real_rank", True),
                         source_multiplier=float(p.get("score_multiplier", 1.0)),
                         brand_aliases=brand_aliases, brand_rank=brand_rank)
            snap.platform = label
            db.insert_snapshot(snap)

            triggers = detect_gaps(topic, label, thresholds, kpi=kpi, term_type=intent)
            if triggers:
                record_gaps(topic, label, triggers)
                for trig in triggers:
                    detected_this_round.append((label, topic, trig, intent))
                if topic not in gap_topic_meta:
                    gap_topics.append(topic)
                    gap_topic_meta[topic] = (intent, question)
                summary.append(f"[缺口]{label}/{topic} 触发={len(triggers)} "
                               f"提及={int(snap.mention)} 位次={snap.rank}")
            else:
                summary.append(f"[OK]{label}/{topic} 总分={snap.total} "
                               f"提及={int(snap.mention)} 位次={snap.rank} 域引={int(snap.domain_cited)}")

    # 缺口软文生成（每期每场景一篇，去重，避免重复调用 LLM）
    for topic in gap_topics:
        pending = db.list_content_drafts(status="pending")
        if any(d["term"] == topic for d in pending):
            continue
        intent, question = gap_topic_meta.get(topic, ("", topic))
        scene_desc = f"{intent}｜用户真实问法：{question}"
        article = generate_soft_article(topic, scene_desc,
                                        competitors[0] if competitors else None, cfg)
        chk = compliance.check(article["content"], topic, cfg)
        db.insert_content_draft(ContentDraft(
            term=topic, platform="multi", kind="soft_article", content=article["content"],
            compliance_status=chk["status"],
            compliance_issues=json.dumps(chk["issues"], ensure_ascii=False),
            source=article["source"],
            status="pending", created_at=datetime.now().isoformat(timespec="seconds")))
        summary.append(f"[生成]{topic} 软文草稿(来源={article['source']},合规={chk['status']})")

    # 演示发布 + 闭环归因（仅演示；默认关闭）
    # 注意：开启后写入的 publish_log 是**拼接出来的虚构链接**，并非真实发布，
    # 会让「发布 -> 被引用」归因指标出现假阳性。正式使用请保持 demo_publish=false，
    # 走「审核通过 -> 待发布队列 -> 平台侧真实发布 -> 回填真实链接」的正规链路。
    if cfg.get("publish", {}).get("demo_publish") and round_idx >= 2 and own_domains:
        dom = own_domains[0]
        for sc in scenarios:
            t = sc["topic"]
            if not db.list_publish_logs(term=t):
                db.insert_publish_log(t, "official_blog",
                                      f"https://{dom}/blog/{t}", dom,
                                      created_at=datetime.now().isoformat(timespec="seconds"))
        attribution.compute_and_store(round_idx)
        summary.append("[归因] 已计算 发布->被引用 回流（演示数据，非真实发布）")

    # 缺口工单 + 复采验收闭环（借鉴 GeoLook）
    _register_gap_tickets(round_idx, detected_this_round)
    closed, still = db.verify_tickets(round_idx)
    summary.append(f"[工单] 登记+验收完成；本轮关闭 {closed} 个，未达标 {still} 个")
    summary.append(f"[品牌] 场景 {len(scenarios)} 个 × 平台；品牌识别 {scanned_cnt} 条回答，"
                   f"我方被提及 {brand_hit_cnt} 次")

    return {"round": round_idx, "summary": summary}


def generate_drafts(cfg=None, topics=None, force=False):
    """只生成软文草稿（不采集）：按场景问句驱动 LLM → 合规校验 → 入库 pending。

    topics: 指定场景 topic 列表；默认全部场景。
    force:  True 时先把同场景的旧 pending 草稿归档，再重新生成
            （用于把 Mock 占位稿替换成真稿）。
    返回 [(topic, 结果描述)]。
    """
    cfg = cfg or cfgmod.load_config()
    db.init_db()
    scenarios = cfgmod.get_scenarios(cfg)
    competitors = cfgmod.get_competitors(cfg)
    scen_map = {s["topic"]: s for s in scenarios}
    targets = [scen_map[t] for t in topics if t in scen_map] if topics else scenarios

    out = []
    for sc in targets:
        topic = sc["topic"]
        if force:
            for d in db.list_content_drafts(status="pending"):
                if d["term"] == topic:
                    db.update_content_draft_status(d["id"], "archived")
        if any(d["term"] == topic for d in db.list_content_drafts(status="pending")):
            out.append((topic, "跳过：已有待确认草稿（加 --force 可覆盖重生成）"))
            continue
        scene_desc = f"{sc['intent']}｜用户真实问法：{sc['question']}"
        article = generate_soft_article(topic, scene_desc,
                                        competitors[0] if competitors else None, cfg)
        chk = compliance.check(article["content"], topic, cfg)
        db.insert_content_draft(ContentDraft(
            term=topic, platform="multi", kind="soft_article", content=article["content"],
            compliance_status=chk["status"],
            compliance_issues=json.dumps(chk["issues"], ensure_ascii=False),
            source=article["source"],
            status="pending", created_at=datetime.now().isoformat(timespec="seconds")))
        out.append((topic, f"生成 来源={article['source']} 合规={chk['status']} "
                           f"字数={len(article['content'])} [{article.get('llm_status','')}]"))
    return out


def strip_draft_labels(cfg=None, statuses=("pending", "approved")):
    """清洗已生成草稿里的 AI 声明（正文 + schema 文件），并重跑合规校验。

    用于「已按旧规则生成带 AI 标识的草稿，之后决定正文不写声明」的场景：
    不重新调用 LLM，就地清洗，省时省钱。返回 [(id, topic, 说明)]。
    """
    from .generators.soft_article import strip_ai_label, _build_article_schema, _write_schema
    cfg = cfg or cfgmod.load_config()
    db.init_db()
    out = []
    for st in statuses:
        for d in db.list_content_drafts(status=st):
            old = d.get("content") or ""
            new = strip_ai_label(old)
            chk = compliance.check(new, d.get("term", ""), cfg)
            issues = json.dumps(chk["issues"], ensure_ascii=False)
            db.update_content_draft_content(d["id"], new, chk["status"], issues)
            if new != old:
                schema = _build_article_schema(new, d["term"], cfg)
                path = _write_schema(schema, d["term"])
                out.append((d["id"], d["term"],
                            f"已清洗 字数 {len(old)}→{len(new)} 合规={chk['status']} schema={path}"))
            else:
                out.append((d["id"], d["term"], f"未发现 AI 声明 合规={chk['status']}"))
    return out


def adapt_drafts(cfg=None, topics=None, platforms=None, force=False):
    """多平台改写：把已生成的主稿按各平台体裁特征改写成适配版本。

    与 generate_drafts 的区别：这里不重新创作，而是以主稿为「事实素材」做体裁转译
    （知乎→问答干货体、小红书→短图文、官网→FAQ+结构化数据、行业站→专业采购视角），
    避免一篇通用长文直接投各平台导致限流或判违规。

    topics:    指定场景 topic（默认全部有主稿的场景）
    platforms: 指定平台 id 列表（默认读配置 repurpose.default_platforms）
    force:     True 时先删除同「场景×平台」旧改写稿再重生成
    返回 [(topic, platform_label, 结果描述)]
    """
    from .generators import platform_adapter as pa

    cfg = cfg or cfgmod.load_config()
    db.init_db()
    scen_map = {s["topic"]: s for s in cfgmod.get_scenarios(cfg)}

    # 目标平台
    if platforms:
        plats = []
        for pid in platforms:
            p = pa.get_platform(cfg, pid)
            if p:
                plats.append(p)
            else:
                plats.append({"id": pid, "label": pid, "chars": "800-1500"})
    else:
        plats = [p for p in (pa.get_platform(cfg, i) for i in pa.default_platform_ids(cfg)) if p]

    # 主稿：每个场景取最新一条待确认稿（优先真稿）
    drafts = db.list_content_drafts(status="pending")
    by_term = {}
    for d in drafts:
        t = d["term"]
        if topics and t not in topics:
            continue
        cur = by_term.get(t)
        # real 优先，其次取更新的
        if cur is None or (d.get("source") == "real" and cur.get("source") != "real"):
            by_term[t] = d
    targets = [by_term[t] for t in (topics or list(by_term.keys())) if t in by_term]

    out = []
    for d in targets:
        term = d["term"]
        sc = scen_map.get(term, {})
        question = sc.get("question") or term
        main_text = d.get("content") or ""
        for plat in plats:
            pid, plabel = plat.get("id"), plat.get("label", plat.get("id"))
            if force:
                db.delete_content_variants(term=term, platform=pid)
            elif db.list_content_variants(term=term, platform=pid, status="pending"):
                out.append((term, plabel, "跳过：已有待确认改写稿（加 --force 可覆盖）"))
                continue
            art = pa.adapt_for_platform(main_text, term, question, plat, cfg)
            # 平台属性不适合署名时（eeat=none，如小红书/头条）跳过 EEAT 检查
            chk = compliance.check(art["content"], term, cfg,
                                   eeat_required=(plat.get("eeat", "soft") != "none"),
                                   platform=pid)
            db.insert_content_variant({
                "draft_id": d["id"], "term": term,
                "platform": pid, "platform_label": plabel,
                "content": art["content"], "char_count": art["char_count"],
                "compliance_status": chk["status"],
                "compliance_issues": json.dumps(chk["issues"], ensure_ascii=False),
                "source": art["source"], "llm_status": art["llm_status"],
                "schema_path": art.get("schema_path", ""),
                "status": "pending",
                "created_at": datetime.now().isoformat(timespec="seconds"),
            })
            lo, hi = pa._parse_chars(plat.get("chars", ""))
            # 留 6% 容差，轻微超出不告警（与 _enforce_chars 的压缩阈值一致）
            in_range = lo * 0.94 <= art["char_count"] <= hi * 1.06
            over = "" if in_range else f" ⚠字数偏离区间({lo}-{hi})"
            out.append((term, plabel,
                        f"{art['char_count']}字 合规={chk['status']} 来源={art['source']}"
                        f"{over} [{art['llm_status']}]"))
    return out


def enqueue_pending(cfg=None, topics=None, platforms=None, source="real",
                    include_archived=False, limit=None):
    """把所有待确认稿批量推进「待发布队列」（等同于逐一点「审核通过」）。

    用于「稿子已全部就绪、准备逐一投放到各平台」的场景，省得在看板上点几十次。
    仍在的老队列项不会被重复创建。返回 dict 统计。
    """
    db.init_db()
    stamp = datetime.now().isoformat(timespec="seconds")
    note = "批量审核通过，等待在平台侧真实发布"

    # ---- 主稿 ----
    drafts = db.list_content_drafts()
    if source != "all":
        drafts = [d for d in drafts if (d.get("source") or "mock") == source]
    if topics:
        drafts = [d for d in drafts if d["term"] in topics]

    # ---- 平台改写稿 ----
    variants = db.list_content_variants()
    if topics:
        variants = [v for v in variants if v["term"] in topics]
    if platforms:
        variants = [v for v in variants if v["platform"] in platforms]

    # 已在队列里的（按 draft_id / variant_id 去重）
    # 注意：变体队列项也带 draft_id（指向主稿），所以「主稿型」必须排除有 variant_id 的行，
    # 否则变体入队会把主稿误判成已入队而跳过。
    all_q = db.list_publish_queue()
    queued_drafts = {q["draft_id"] for q in all_q
                     if q.get("draft_id") and not q.get("variant_id")}
    queued_vars = {q["variant_id"] for q in all_q if q.get("variant_id")}

    d_cnt = v_cnt = skipped = 0
    for d in drafts:
        if d["status"] != "pending":
            if not (include_archived and d["status"] == "archived"):
                continue
        if d["id"] in queued_drafts:
            skipped += 1
            continue
        db.update_content_draft_status(d["id"], "approved")
        db.enqueue_publish(d["term"], d.get("platform") or "multi",
                           platform_label="主稿·通用体", draft_id=d["id"],
                           note=note, created_at=stamp)
        d_cnt += 1
        if limit and d_cnt + v_cnt >= limit:
            break

    for v in variants:
        if v.get("status") != "pending":
            continue
        if source != "all" and (v.get("source") or "mock") != source:
            continue
        if v["id"] in queued_vars:
            skipped += 1
            continue
        db.update_content_variant_status(v["id"], "approved")
        db.enqueue_publish(v["term"], v.get("platform") or "",
                           platform_label=v.get("platform_label") or "",
                           draft_id=v.get("draft_id"), variant_id=v["id"],
                           note=note, created_at=stamp)
        v_cnt += 1
        if limit and d_cnt + v_cnt >= limit:
            break

    return {"drafts": d_cnt, "variants": v_cnt, "skipped": skipped,
            "queued": len(db.list_publish_queue())}


def precheck_content(cfg=None, terms=None, platforms=None, source="real",
                     statuses=("pending", "approved")):
    """对现有主稿 + 平台改写稿跑**发布前敏感词预检**（src/sensitive.py，本地词库）。

    与生成时的 compliance.check 的区别：
      - compliance.check 用的是项目自定义的 forbidden_terms（十几个词）；
      - 本函数额外覆盖广告法绝对化用语、虚假承诺、引流联系方式、平台专属风险词，
        并检测谐音变体（薇信）与跳字规避（最 好）。
    两者已打通：生成时也会调用 sensitive，这里用于对**存量内容**做一次全量复检。

    :return: (rows, stats)
             rows: [{kind,id,term,platform,platform_label,level,hits,char_count}]
             stats: {total, block, warn, clean}
    """
    from . import sensitive
    cfg = cfg or cfgmod.load_config()
    fb = (cfg.get("compliance", {}) or {}).get("forbidden_terms", []) or []
    skip = ((cfg.get("compliance", {}) or {}).get("sensitive", {}) or {}).get("skip_terms") or []

    drafts = [x for x in db.list_content_drafts() if x.get("status") in statuses]
    variants = [x for x in db.list_content_variants() if x.get("status") in statuses]
    if source != "all":
        drafts = [x for x in drafts if (x.get("source") or "mock") == source]
        variants = [x for x in variants if (x.get("source") or "mock") == source]
    if terms:
        drafts = [x for x in drafts if x.get("term") in terms]
        variants = [x for x in variants if x.get("term") in terms]
    if platforms:
        variants = [x for x in variants if x.get("platform") in platforms]

    rows = []
    for kind, items in (("主稿", drafts), ("改写稿", variants)):
        for x in items:
            hits = sensitive.scan(x.get("content") or "",
                                  platform=x.get("platform") or "",
                                  exclude=list(fb) + list(skip))
            if not hits:
                continue
            rows.append({
                "kind": kind, "id": x["id"], "term": x.get("term", ""),
                "platform": x.get("platform", ""),
                "platform_label": x.get("platform_label") or kind,
                "level": sensitive.worst_level(hits),
                "hits": hits, "char_count": x.get("char_count") or len(x.get("content") or ""),
            })
    rows.sort(key=lambda r: (r["level"] != "block", r["kind"], r["id"]))
    stats = {
        "total": len(drafts) + len(variants),
        "block": sum(1 for r in rows if r["level"] == "block"),
        "warn": sum(1 for r in rows if r["level"] == "warn"),
    }
    stats["clean"] = stats["total"] - len(rows)
    return rows, stats


def _queue_content(item: dict):
    """按队列项取回正文：优先改写稿，其次主稿。返回 (content, term)，取不到返回 (None, None)。"""
    vid, did = item.get("variant_id"), item.get("draft_id")
    if vid:
        for v in db.list_content_variants():
            if v["id"] == vid:
                return v.get("content") or "", v.get("term") or ""
    if did:
        for d in db.list_content_drafts():
            if d["id"] == did:
                return d.get("content") or "", d.get("term") or ""
    return None, None


def publish_to_baijiahao(cfg=None, queue_ids=None, apply=False, limit=None,
                         platform_filter="baijiahao"):
    """把队列里的百家号稿通过**官方 API** 发布。

    安全设计：
      - apply=False（默认）只做预检与 payload 预览，不发起任何写请求；
      - 凭据只从环境变量 BAIJIAHAO_APP_ID / BAIJIAHAO_APP_TOKEN 读取；
      - 只有真实发布成功并拿到文章 URL，才 mark_queue_published 写 publish_log + 归因。

    :return: [{"qid","term","title","ok","level","msg","url","issues"}]
    """
    from .publishers import baijiahao as bjh
    cfg = cfg or cfgmod.load_config()
    bcfg = (cfg.get("publish", {}) or {}).get("baijiahao", {}) or {}

    queues = db.list_publish_queue(status="queued")
    if queue_ids:
        targets = [q for q in queues if q["id"] in set(queue_ids)]
    else:
        targets = [q for q in queues if q.get("platform") == platform_filter]
    if limit:
        targets = targets[:limit]

    results = []
    for q in targets:
        content, term = _queue_content(q)
        rec = {"qid": q["id"], "term": term or q.get("term", ""), "title": "",
               "ok": False, "level": "error", "msg": "", "url": "", "issues": []}
        if not content:
            rec["msg"] = "取不到正文（队列项关联的稿不存在）"
            results.append(rec)
            continue

        title = bjh.normalize_title(
            bjh.extract_title(content, fallback=term or q.get("term", "")),
            suffix=bcfg.get("title_suffix") or "")
        article = {
            "title": title,
            "content": content,
            "origin_url": bcfg.get("origin_url") or "",
            "cover_images": bcfg.get("cover_images") or [],
            "is_original": bcfg.get("is_original", 1),
        }
        rec["title"] = title
        res = bjh.publish(article, dry_run=not apply)
        rec["issues"] = res["issues"]
        rec["msg"] = res["errmsg"]
        # 富文本预览：接口收的是 HTML，这里给出前 220 字符便于人工核对转换是否正确
        rec["preview"] = (res["payload"].get("content") or "")[:220]

        if res["ok"] and apply and res.get("url"):
            db.mark_queue_published(q["id"], res["url"],
                                    published_at=datetime.now().isoformat(timespec="seconds"))
            attribution.compute_and_store(db.latest_round())
            rec["ok"] = True
            rec["level"] = "published"
            rec["url"] = res["url"]
        elif res["ok"]:
            rec["ok"] = True
            rec["level"] = "dry-run"
        else:
            rec["level"] = "error"
        results.append(rec)
    return results
