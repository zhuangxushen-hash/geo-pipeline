"""闭环归因：判断「我们发布的内容是否被 AI 在后续期次当信源引用」。

这是验证 GEO 是否真正起效的关键一环——如果发了内容 AI 却不引用，系统等于空转。
逻辑：读 publish_log（M3 由 RPA 真实写入；演示模式由 pipeline 模拟写入），
对每条发布记录，检查对应 term 的近期快照是否在回答/citations 中命中其域名 -> cited_back。
"""
from datetime import datetime

from . import db


def compute_and_store(round_idx: int):
    """重算全部发布的引用回流，结果写入 attribution 表（每期覆盖最新）。"""
    conn = db.get_conn()
    conn.execute("DELETE FROM attribution")
    conn.commit()
    conn.close()

    pubs = db.list_publish_logs()
    for pub in pubs:
        cited = 0
        snaps = db.get_snapshots(term=pub["term"], limit=10)
        for s in snaps:
            if pub["domain"] and (pub["domain"] in (s["answer"] or "")
                                  or pub["domain"] in (s["citations"] or "")):
                cited = 1
                break
        db.insert_attribution(
            pub["term"], pub["platform"], pub["url"], cited, round_idx,
            created_at=datetime.now().isoformat(timespec="seconds"),
        )
    return len(pubs)
