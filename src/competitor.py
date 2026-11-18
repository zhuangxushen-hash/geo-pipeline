"""竞品同屏对比：在「同一条综合对比 query」的回答里，同时扫我方 + 所有竞品的出现与相对位次，
算出「同台声量占比 share」。这是 GEO 的核心实战指标——在同一条 AI 回答里，我方相对竞品排第几、占多少坑。
"""
from datetime import datetime


def _first_idx(answer: str, brand: str):
    try:
        return answer.index(brand)
    except ValueError:
        return -1


def scan(answer: str, own_words: list, competitor_words: list, query: str = "",
         round_idx: int = 0, platform: str = ""):
    """返回每品牌 {brand, type, mentioned, rank, share} 列表，并附带可入库的行。

    platform：产生这条回答的采集平台（如 DeepSeek / Mock演示）。必须入库，
    否则无法区分"品牌是真实 AI 推荐还是 Mock 造出来的"——这是竞品数据可信度的前提。
    """
    brands = [("own", w) for w in own_words] + [("competitor", w) for w in competitor_words]
    mentioned_idx = []
    for typ, w in brands:
        idx = _first_idx(answer, w)
        if idx >= 0:
            mentioned_idx.append((typ, w, idx))

    # 按首次出现位置升序赋相对位次（同 query 内的排位）
    mentioned_idx.sort(key=lambda x: x[2])
    rank_map = {}
    for i, (typ, w, idx) in enumerate(mentioned_idx, start=1):
        rank_map[w] = i

    total_mentioned = len(mentioned_idx)
    own_mentioned = sum(1 for typ, w, _ in mentioned_idx if typ == "own")
    share = round(own_mentioned / total_mentioned, 2) if total_mentioned else 0.0

    now = datetime.now().isoformat(timespec="seconds")
    rows = []
    for typ, w in brands:
        mentioned = w in rank_map
        rec = {
            "brand": w, "brand_type": typ,
            "mentioned": 1 if mentioned else 0,
            "rank": rank_map.get(w, 0),
            "share": share,
        }
        rows.append({
            "round_idx": round_idx, "platform": platform, "query": query,
            "brand": w, "brand_type": typ,
            "mentioned": 1 if mentioned else 0,
            "rank": rank_map.get(w, 0),
            "share": share, "created_at": now,
        })
    return rows


def summarize(rows):
    """从某期某 query 的对比行里，提炼「我方最好位次 + 声量占比」。"""
    own = [r for r in rows if r["brand_type"] == "own" and r["mentioned"]]
    if not own:
        return {"own_rank": 0, "share": 0.0, "own_mentioned": False}
    best_rank = min(r["rank"] for r in own)
    return {"own_rank": best_rank, "share": own[0]["share"], "own_mentioned": True}
