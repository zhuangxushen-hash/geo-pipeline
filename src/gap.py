"""缺口识别：根据打分结果，按规则产出缺口任务。

触发规则（来自 config.scoring.thresholds + kpi）：
  - 连续 gap_trigger_rounds 期未提及
  - 最近一期提及但排 > rank_top_n
  - 最近一期情感为负向
  - 自家词 KPI 未达标（总分 / 提及率低于目标）
"""
from . import db


def detect_gaps(term: str, platform: str, thresholds: dict, kpi: dict = None, term_type: str = "own") -> list:
    n = thresholds.get("gap_trigger_rounds", 2)
    top_n = thresholds.get("rank_top_n", 3)
    rows = db.get_snapshots(term=term, platform=platform, limit=n + 1)
    if not rows:
        return []
    recent = list(reversed(rows))[:n]   # 按期次升序的最近 n 期
    triggers = []

    if all(float(r["mention"]) < 50 for r in recent):
        triggers.append(f"连续{len(recent)}期未提及")

    last = recent[-1]
    if float(last["mention"]) >= 50 and int(last["rank"]) > top_n:
        triggers.append(f"提及但排第{int(last['rank'])}位(>前{top_n})")

    if last["sentiment"] == "负面":
        triggers.append("情感为负向")

    # KPI 触发（场景化后：除竞品外的每个场景都是「我们要赢的场景」，均应触发 KPI 缺口）
    if term_type != "competitor" and kpi:
        if float(last["total"]) < float(kpi.get("target_total", 0)):
            triggers.append(f"KPI总分未达标(<{kpi.get('target_total')})")
        if float(last["mention"]) < float(kpi.get("target_mention_rate", 0)):
            triggers.append(f"KPI提及率未达标(<{kpi.get('target_mention_rate')}%)")

    return triggers


def record_gaps(term: str, platform: str, triggers: list):
    """去重后写入缺口任务（同一 term+platform+trigger 的 pending 不重复）。"""
    from datetime import datetime
    existing = db.list_gaps(status="pending")
    for trig in triggers:
        dup = any(g["term"] == term and g["platform"] == platform and g["trigger"] == trig for g in existing)
        if not dup:
            db.insert_gap(term, platform, trig, status="pending",
                          created_at=datetime.now().isoformat(timespec="seconds"))
