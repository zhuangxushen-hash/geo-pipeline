"""GEO 流水线命令行入口。

用法：
  python run.py init           初始化数据库
  python run.py cycle          跑一期（真实采集需配置 API Key）
  python run.py cycle --mock   跑一期（仅 Mock 演示，无需 key）
  python run.py cycle --config config.demo.yaml    用指定配置跑一期（零 Key 演示版）
  python run.py serve          启动仪表盘（默认 127.0.0.1:8000）
  python run.py drafts         按场景生成软文草稿（--force 覆盖重生成）
  python run.py adapt          把主稿按各平台体裁特征改写成多平台版本
  python run.py strip_labels   清洗已生成草稿里的「本文由AI生成」等声明
  python run.py publish        查看待发布队列（--mark <id> --url <链接> 登记真实发布）
  python run.py precheck       发布前敏感词预检（本地词库，覆盖广告法/引流/平台风险词）

平台发布（仅百家号走官方 API；知乎/小红书无官方发文接口，维持人工投放）：
  python run.py publish --to baijiahao               预检 + payload 预览，不真发
  python run.py publish --to baijiahao --apply       真实发布并自动回填链接
  凭据走环境变量：BAIJIAHAO_APP_ID / BAIJIAHAO_APP_TOKEN（不写配置文件）

注意：除百家号官方 API 外，本工具不内置其它平台的自动发布能力（无 RPA、无逆向接口）。
「审核通过」只把稿子推进待发布队列；人工投放后用 --mark 回填真实链接，
才会写入 publish_log 并参与闭环归因。
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from src import db, pipeline, attribution, config as cfgmod


def main():
    ap = argparse.ArgumentParser(description="GEO 全自动流程 M1")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("init")
    pc = sub.add_parser("cycle")
    pc.add_argument("--mock", action="store_true")
    pc.add_argument("--config", default=None,
                    help="指定配置文件，例如 config.demo.yaml（默认 config.yaml）")
    ps = sub.add_parser("serve")
    ps.add_argument("--port", type=int, default=8000)
    pe = sub.add_parser("extract_rules")
    pe.add_argument("--config", default=None,
                    help="指定配置文件（默认 config.yaml）")
    pd = sub.add_parser("drafts")
    pd.add_argument("--config", default=None,
                    help="指定配置文件（默认 config.yaml）")
    pd.add_argument("--force", action="store_true",
                    help="先归档同场景旧草稿再重新生成（把 Mock 占位替换为真稿）")
    pd.add_argument("--topic", action="append", default=None,
                    help="只生成指定场景 topic（可重复）；默认全部场景")
    pl = sub.add_parser("strip_labels")
    pl.add_argument("--config", default=None,
                    help="指定配置文件（默认 config.yaml）")
    pa = sub.add_parser("adapt")
    pa.add_argument("--config", default=None,
                    help="指定配置文件（默认 config.yaml）")
    pa.add_argument("--force", action="store_true",
                    help="先删除同「场景×平台」旧改写稿再重新生成")
    pa.add_argument("--topic", action="append", default=None,
                    help="只改写指定场景 topic（可重复）；默认全部有主稿的场景")
    pa.add_argument("--platform", action="append", default=None,
                    help="平台 id（可重复），如 zhihu / xiaohongshu；默认取配置 default_platforms")
    pp = sub.add_parser("publish")
    pp.add_argument("--config", default=None, help="指定配置文件（默认 config.yaml）")
    pp.add_argument("--source", default="real",
                    help="real=真实生成稿（默认）；all=含 Mock 占位稿，配合 --enqueue-all 用")
    pp.add_argument("--list", action="store_true", help="列出待发布队列（默认行为）")
    pp.add_argument("--status", default="queued",
                    help="--list 的状态过滤：queued（默认）/ published / skipped / all")
    pp.add_argument("--mark", type=int, default=None,
                    help="队列 id：标记为已发布，需同时给 --url（平台侧真实发布后的链接）")
    pp.add_argument("--url", default=None, help="--mark 时必填：真实文章链接")
    pp.add_argument("--skip", type=int, default=None, help="队列 id：跳过（未投放）")
    pp.add_argument("--enqueue-all", action="store_true",
                    help="把所有待确认稿批量推进待发布队列（等同逐一点审核通过，仍不发到平台）")
    pp.add_argument("--include-archived", action="store_true",
                    help="配合 --enqueue-all：把归档的历史稿也一并入队")
    pp.add_argument("--to", default=None, choices=["baijiahao"],
                    help="通过平台适配器发布（目前仅百家号有官方 API）")
    pp.add_argument("--queue-id", action="append", type=int, default=None,
                    help="配合 --to：指定队列 id（可重复）；默认取该平台全部待投放项")
    pp.add_argument("--apply", action="store_true",
                    help="配合 --to：真实提交。不加则只预检与预览，绝不真发")
    pp.add_argument("--limit", type=int, default=None, help="配合 --to：最多处理几条")
    pr = sub.add_parser("precheck")
    pr.add_argument("--config", default=None, help="指定配置文件（默认 config.yaml）")
    pr.add_argument("--topic", action="append", default=None, help="只预检指定场景（可重复）")
    pr.add_argument("--platform", action="append", default=None,
                    help="只预检指定平台 id（可重复）")
    pr.add_argument("--source", default="real", help="real（默认）/ all")
    pr.add_argument("--detail", type=int, default=15, help="最多打印几条明细（默认 15）")
    px = sub.add_parser("export")
    px.add_argument("--config", default=None, help="指定配置文件（默认 config.yaml）")
    px.add_argument("--outdir", default=None,
                    help="导出目录（默认 exports/<时间戳>）")
    px.add_argument("--platform", action="append", default=None,
                    help="只导出指定平台 id（可重复），如 zhihu / xiaohongshu")
    px.add_argument("--topic", action="append", default=None,
                    help="只导出指定场景 topic（可重复）")
    px.add_argument("--status", default="pending,approved",
                    help="草稿状态过滤（逗号分隔）；all 表示含归档/驳回")
    px.add_argument("--source", default="real",
                    help="real=真实生成稿（默认）；all=含 Mock 占位稿")
    px.add_argument("--no-merged", action="store_true", help="不生成合并的纯文本总文件")

    args = ap.parse_args()
    cmd = args.cmd or "init"

    if cmd == "init":
        db.init_db()
        print("数据库已初始化：geo.db")

    elif cmd == "extract_rules":
        db.init_db()
        cfg = cfgmod.load_config(args.config) if args.config else cfgmod.load_config()
        from src import geo_rules
        terms = [s["topic"] for s in cfgmod.get_scenarios(cfg)]
        rules = geo_rules.extract_rules(terms, cfg)
        geo_rules.store_rules(rules, cfg)
        print(f"提取到 GEO 规则 {len(rules)} 条：")
        for r in rules:
            print("  -", r)

    elif cmd == "cycle":
        db.init_db()
        cfg = cfgmod.load_config(args.config) if args.config else None
        res = pipeline.run_cycle(cfg=cfg, mock_only=args.mock)
        print(f"=== 第 {res['round']} 期完成 ===")
        for line in res["summary"]:
            print(line)

    elif cmd == "drafts":
        db.init_db()
        cfg = cfgmod.load_config(args.config) if args.config else None
        res = pipeline.generate_drafts(cfg=cfg, topics=args.topic, force=args.force)
        print(f"=== 软文草稿生成：{len(res)} 个场景 ===")
        for topic, msg in res:
            print(f"  [{topic}] {msg}")

    elif cmd == "strip_labels":
        db.init_db()
        cfg = cfgmod.load_config(args.config) if args.config else None
        res = pipeline.strip_draft_labels(cfg=cfg)
        changed = sum(1 for _, _, m in res if m.startswith("已清洗"))
        print(f"=== 清洗 AI 声明：检查 {len(res)} 篇，清洗 {changed} 篇 ===")
        for did, topic, msg in res:
            print(f"  #{did} [{topic}] {msg}")

    elif cmd == "adapt":
        db.init_db()
        cfg = cfgmod.load_config(args.config) if args.config else None
        res = pipeline.adapt_drafts(cfg=cfg, topics=args.topic,
                                    platforms=args.platform, force=args.force)
        done = sum(1 for _, _, m in res if not m.startswith("跳过"))
        print(f"=== 多平台改写：{len(res)} 条任务，生成 {done} 篇 ===")
        for term, plabel, msg in res:
            print(f"  [{term} → {plabel}] {msg}")

    elif cmd == "publish":
        from datetime import datetime
        db.init_db()
        if args.enqueue_all:
            cfg = cfgmod.load_config(args.config) if args.config else cfgmod.load_config()
            res = pipeline.enqueue_pending(
                cfg=cfg, source=args.source,
                include_archived=args.include_archived)
            print(f"=== 批量入队完成：主稿 {res['drafts']} 篇 · 平台改写稿 {res['variants']} 篇"
                  f" · 已在队列中跳过 {res['skipped']} 篇 ===")
            print(f"    队列现有 {res['queued']} 条待投放")
            print("说明：入队 ≠ 已发布。仍需人工到各平台投放，"
                  "再用 publish --mark <id> --url <链接> 或看板回填真实链接。")
            return
        if args.to:
            res = pipeline.publish_to_baijiahao(
                cfg=cfgmod.load_config(args.config) if args.config else None,
                queue_ids=args.queue_id, apply=args.apply, limit=args.limit)
            mode = "真实发布" if args.apply else "预检（dry-run，未提交）"
            print(f"=== 百家号 {mode}：{len(res)} 条 ===")
            for r in res:
                flag = {"published": "✔已发布", "dry-run": "○可发布", "error": "✖未通过"}.get(
                    r["level"], r["level"])
                print(f"  #{r['qid']} [{flag}] {r['term']}")
                print(f"      标题：{r['title']}（{len(r['title'])} 字）")
                if r["msg"]:
                    print(f"      {r['msg']}")
                for lv, m in r["issues"]:
                    mark = "✖" if lv == "error" else "⚠"
                    print(f"      {mark} {m}")
                if r["url"]:
                    print(f"      链接：{r['url']}")
                if not args.apply and r.get("preview"):
                    print(f"      正文HTML预览：{r['preview']} …")
            n_ok = sum(1 for r in res if r["ok"])
            print(f"小计：{n_ok}/{len(res)} 条通过预检")
            if not args.apply:
                print("提示：确认无误后加 --apply 才会真实提交（需先设置 BAIJIAHAO_APP_ID / "
                      "BAIJIAHAO_APP_TOKEN 环境变量）")
            return
        if args.mark:
            if not args.url:
                print("缺少 --url：请填写平台侧真实发布后的文章链接（本工具不代发）")
                return
            item = db.mark_queue_published(
                args.mark, args.url,
                published_at=datetime.now().isoformat(timespec="seconds"))
            if not item:
                print(f"队列 #{args.mark} 不存在")
                return
            attribution.compute_and_store(db.latest_round())
            print(f"已登记真实发布：#{args.mark} {item['term']} @ {item['platform']} -> {args.url}")
            print("已重算闭环归因——该条从此刻起才计入「发布记录」")
        elif args.skip:
            db.update_queue_status(args.skip, "skipped", note="人工跳过，未投放")
            print(f"已跳过队列 #{args.skip}（未投放，不写发布记录）")
        else:
            status = None if args.status == "all" else args.status
            rows = db.list_publish_queue(status=status)
            print(f"=== 待发布队列（status={args.status}）：{len(rows)} 条 ===")
            print("说明：审核通过 ≠ 已发布。请自行到平台投放，发布后用 "
                  "publish --mark <id> --url <真实链接> 登记。")
            for r in rows:
                print(f"  #{r['id']} [{r['status']}] {r['term']} @ "
                      f"{r['platform_label'] or r['platform']}"
                      + (f" -> {r['target_url']}" if r.get('target_url') else ""))

    elif cmd == "precheck":
        db.init_db()
        cfg = cfgmod.load_config(args.config) if args.config else cfgmod.load_config()
        rows, stats = pipeline.precheck_content(
            cfg=cfg, terms=args.topic, platforms=args.platform, source=args.source)
        print(f"=== 发布前敏感词预检：扫描 {stats['total']} 篇 ===")
        print(f"    必改(block) {stats['block']} 篇 · 风险(warn) {stats['warn']} 篇 · "
              f"干净 {stats['clean']} 篇")
        if not rows:
            print("全部通过——未发现广告法绝对化用语、虚假承诺、引流或平台风险词。")
            return
        print()
        for r in rows[:args.detail]:
            print(f"  [{r['level'].upper():5}] {r['kind']} #{r['id']} {r['term']} "
                  f"@ {r['platform_label']}")
            for h in r["hits"][:6]:
                v = f"（变体：{h['variant']}）" if h.get("variant") else ""
                print(f"        {h['term']}{v} @{h['pos']}字 → {h['suggestion']}")
        if len(rows) > args.detail:
            print(f"  ... 另有 {len(rows)-args.detail} 篇（--detail 调整显示条数）")

    elif cmd == "export":
        db.init_db()
        cfg = cfgmod.load_config(args.config) if args.config else cfgmod.load_config()
        from src import exporter
        include_archived = args.status.strip() == "all"
        statuses = None if include_archived else [
            s.strip() for s in (args.status or "").split(",") if s.strip()]
        res = exporter.export_content(
            cfg=cfg, outdir=args.outdir, statuses=statuses or ("pending", "approved"),
            source=args.source, terms=args.topic, platforms=args.platform,
            include_archived=include_archived, merged=not args.no_merged)
        if not res["files"]:
            print("没有符合条件的内容可导出")
            return
        print(f"=== 导出完成：{res['outdir']} ===")
        print(f"    主稿 {res['stats']['drafts']} 篇 · 平台改写稿 {res['stats']['variants']} 篇 "
              f"· 共 {res['stats']['files']} 个文件")
        print(f"    清单索引：{res['index_md']}")
        if res["merged_txt"]:
            print(f"    合并正文：{res['merged_txt']}")
        print("说明：导出不等于发布。发布后请到仪表盘「待发布队列」回填真实链接，才开始归因。")

    elif cmd == "serve":
        db.init_db()
        import uvicorn
        from src.dashboard.app import app
        print("仪表盘启动： http://127.0.0.1:%d" % args.port)
        uvicorn.run(app, host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
