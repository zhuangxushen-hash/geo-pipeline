"""本地导出：把库里的主稿与各平台改写稿落成文件，便于人工复制到对应平台发布。

设计原则：
- 导出物是「分隔线以下可直接复制粘贴」的干净正文，元信息与正文严格分开；
- 按平台分目录、按场景名命名文件，方便整包拿走逐一投放；
- **导出 ≠ 发布**：本模块只读库，不动 publish_queue、不写 publish_log、不算归因。
"""
import csv
import re
from datetime import datetime
from pathlib import Path

from . import db, config as cfgmod

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_OUT_ROOT = BASE_DIR / "exports"

# 文件名非法字符（Windows）
_BAD = re.compile(r'[\\/:*?"<>|\r\n]+')


def _safe(s):
    s = _BAD.sub("_", (s or "").strip())
    return s[:80] or "untitled"


def _platform_dirname(idx, platform_label, platform):
    """目录名：`01_知乎` 形式，便于按平台顺序浏览。"""
    return f"{idx:02d}_{_safe(platform_label or platform)}"


def _queue_hint(q):
    if not q:
        return ""
    if q["status"] == "queued":
        return f"待发布队列 #{q['id']}（尚未投放）"
    if q["status"] == "published":
        return f"已登记发布 #{q['id']} → {q.get('target_url') or ''}"
    return f"队列 #{q['id']} 状态：{q['status']}"


def _render_md(it, scene, stamp):
    """单篇 Markdown：元信息区 + 分隔线 + 正文。"""
    t = it["term"]
    q = it.get("queue") or {}
    qhint = _queue_hint(q)
    lines = [
        f"# {t}｜{it['platform_label']}",
        "",
        "> **下方 `---` 分隔线之后即为发布正文**，直接复制粘贴到目标平台即可；"
        "本段元信息不用复制。",
        f"> 目标平台：{it['platform_label']}　|　字数：{it['char_count']}　|　"
        f"合规：{it['compliance_status']}　|　状态：{it['status']}",
    ]
    if scene.get("intent"):
        lines.append(f"> 用户意图：{scene['intent']}")
    if scene.get("question"):
        lines.append(f"> 代表问法：{scene['question']}")
    if qhint:
        lines.append(f"> 投放状态：{qhint}")
    lines += [
        f"> 导出时间：{stamp}",
        "",
        "---",
        "",
        (it["content"] or "").strip(),
        "",
    ]
    return "\n".join(lines)


def export_content(cfg=None, outdir=None, statuses=("pending", "approved"),
                   source="real", terms=None, platforms=None,
                   include_archived=False, merged=True):
    """导出内容为本地文件。

    返回 dict：{outdir, files:[...], index_md, index_csv, merged_txt, stats}
    """
    cfg = cfg or cfgmod.load_config()
    scenes = {s["topic"]: s for s in cfgmod.get_scenarios(cfg)}
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    st_stamp = datetime.now().strftime("%Y%m%d-%H%M%S")

    out = Path(outdir) if outdir else DEFAULT_OUT_ROOT / st_stamp

    # ---- 收集主稿 ----
    if include_archived:
        drafts = db.list_content_drafts()
    else:
        seen, drafts = set(), []
        for st in (statuses or ("pending", "approved")):
            for d in db.list_content_drafts(status=st):
                if d["id"] in seen:
                    continue
                seen.add(d["id"])
                drafts.append(d)
        drafts.sort(key=lambda x: x["id"])
    if source != "all":
        drafts = [d for d in drafts if (d.get("source") or "mock") == source]
    if terms:
        drafts = [d for d in drafts if d["term"] in terms]

    # ---- 收集平台改写稿 ----
    variants = db.list_content_variants()
    if platforms:
        variants = [v for v in variants if v["platform"] in platforms]
    if terms:
        variants = [v for v in variants if v["term"] in terms]
    variants.sort(key=lambda x: (x["term"], x["id"]))

    # ---- 队列状态（导出不改队列，仅提示）----
    qmap_d, qmap_v = {}, {}
    for q in db.list_publish_queue():
        if q.get("variant_id"):
            qmap_v.setdefault(q["variant_id"], q)
        elif q.get("draft_id"):
            qmap_d.setdefault(q["draft_id"], q)

    items = []
    for d in drafts:
        items.append({
            "kind": "draft", "id": d["id"], "term": d["term"],
            "platform": d.get("platform") or "multi", "platform_label": "主稿·通用体",
            "content": d.get("content") or "", "char_count": len((d.get("content") or "").strip()),
            "compliance_status": d.get("compliance_status") or "-",
            "status": d.get("status") or "-", "queue": qmap_d.get(d["id"]),
        })
    for v in variants:
        items.append({
            "kind": "variant", "id": v["id"], "term": v["term"],
            "platform": v.get("platform") or "", "platform_label": v.get("platform_label") or v.get("platform") or "",
            "content": v.get("content") or "", "char_count": v.get("char_count") or 0,
            "compliance_status": v.get("compliance_status") or "-",
            "status": v.get("status") or "-", "queue": qmap_v.get(v["id"]),
        })

    if not items:
        return {"outdir": str(out), "files": [], "index_md": "", "index_csv": "",
                "merged_txt": "", "stats": {"drafts": 0, "variants": 0, "files": 0}}

    # ---- 平台目录编号：主稿固定 00，其余按出现顺序 ----
    dir_of, idx = {"multi": 0}, 1
    for it in items:
        p = it["platform"] or "multi"
        if p == "multi":
            continue
        if p not in dir_of:
            dir_of[p] = idx
            idx += 1

    out.mkdir(parents=True, exist_ok=True)
    files = []
    for it in items:
        p_cnt = dir_of.get(it["platform"] or "multi", 0)
        sub = out / _platform_dirname(p_cnt, it["platform_label"], it["platform"])
        sub.mkdir(parents=True, exist_ok=True)
        path = sub / f"{_safe(it['term'])}.md"
        if path.exists():  # 同场景同平台重名时加 id 后缀
            path = sub / f"{_safe(it['term'])}_{it['kind']}{it['id']}.md"
        path.write_text(_render_md(it, scenes.get(it["term"], {}), stamp),
                        encoding="utf-8")
        rel = path.relative_to(out)
        files.append({**{k: it[k] for k in ("kind", "id", "term", "platform",
                                            "platform_label", "char_count",
                                            "compliance_status", "status")},
                      "path": str(path), "relpath": str(rel).replace("\\", "/")})

    # ---- 索引 index.md ----
    by_dir = {}
    for f in files:
        by_dir.setdefault(f["relpath"].split("/")[0], []).append(f)

    md = [
        f"# GEO 内容导出清单（{stamp}）",
        "",
        f"共 **{len(files)}** 篇：主稿 {sum(1 for f in files if f['kind'] == 'draft')} 篇、"
        f"平台改写稿 {sum(1 for f in files if f['kind'] == 'variant')} 篇。",
        "",
        "怎么用：打开对应平台目录下的 md 文件，`---` 分隔线**之后**就是发布正文，"
        "全选复制到目标平台即可；顶部元信息不需要复制。",
        "发布完成后回到仪表盘「待发布队列」粘贴真实文章链接，系统会登记发布记录并开始归因。",
        "**注意：导出文件不等于已发布**，导出本身不会改动任何发布状态。",
        "",
    ]
    for dname in sorted(by_dir):
        rows = by_dir[dname]
        md += [f"## {dname}（{len(rows)} 篇）", "",
               "| 文件 | 场景 | 字数 | 合规 | 状态 | 投放情况 |",
               "|---|---|---:|---|---|---|"]
        for f in rows:
            q = qmap_d.get(f["id"]) if f["kind"] == "draft" else qmap_v.get(f["id"])
            hint = _queue_hint(q) or "未在队列"
            md.append(f"| {f['relpath'].split('/')[-1]} | {f['term']} | {f['char_count']} | "
                      f"{f['compliance_status']} | {f['status']} | {hint} |")
        md.append("")
    index_md = out / "index.md"
    index_md.write_text("\n".join(md), encoding="utf-8")

    # ---- 机器可读清单 index.csv ----
    index_csv = out / "index.csv"
    with index_csv.open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["type", "id", "term", "platform", "platform_label",
                    "chars", "compliance", "status", "queued", "file"])
        for f in files:
            q = qmap_d.get(f["id"]) if f["kind"] == "draft" else qmap_v.get(f["id"])
            w.writerow([f["kind"], f["id"], f["term"], f["platform"], f["platform_label"],
                        f["char_count"], f["compliance_status"], f["status"],
                        (q["status"] if q else ""), f["relpath"]])

    # ---- 合并纯文本（一次性通读 / 批量搬运）----
    merged_txt = None
    if merged:
        merged_txt = out / "99_全部正文合并.txt"
        buf = [f"GEO 内容导出合并文件（{stamp}）",
               "每个条目用分隔线隔开，`=====` 之后的正文可直接复制。", ""]
        _byid = {}
        for it in items:
            _byid[(it["kind"], it["id"])] = it
        for f in files:
            it = _byid[(f["kind"], f["id"])]
            buf += ["=" * 60,
                    f"【{f['term']}｜{f['platform_label']}｜{f['char_count']}字】",
                    "=" * 60, "", (it["content"] or "").strip(), ""]
        merged_txt.write_text("\n".join(buf), encoding="utf-8")

    return {
        "outdir": str(out),
        "files": files,
        "index_md": str(index_md),
        "index_csv": str(index_csv),
        "merged_txt": str(merged_txt) if merged_txt else "",
        "stats": {
            "drafts": sum(1 for f in files if f["kind"] == "draft"),
            "variants": sum(1 for f in files if f["kind"] == "variant"),
            "files": len(files),
        },
    }
