"""配置加载与便捷访问。"""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = BASE_DIR / "config.yaml"


def load_config(path=CONFIG_PATH):
    import yaml
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def get_platforms(cfg):
    """返回已启用的平台配置列表。"""
    return [p for p in cfg.get("monitor", {}).get("platforms", []) if p.get("enabled", True)]


def get_terms(cfg):
    """兼容旧配置：monitor.terms（新配置请用 get_scenarios）。"""
    return cfg.get("monitor", {}).get("terms", [])


def get_brand(cfg):
    """我方品牌实体（打分的判定目标）：返回 {name, aliases}。

    GEO 的判定对象是品牌本身——用户用场景问句提问，我们看 AI 回答里
    有没有推荐我们；因此 mention/rank 都以品牌别名为准，而非提问词。
    """
    m = cfg.get("monitor", {}) or {}
    b = m.get("brand") or {}
    prof = cfg.get("brand_profile", {}) or {}
    name = b.get("name") or prof.get("short") or prof.get("name") or ""
    aliases = [a for a in (b.get("aliases") or []) if a]
    if name and name not in aliases:
        aliases.insert(0, name)
    return {"name": name, "aliases": aliases}


def get_competitors(cfg):
    """竞品品牌实体：仅用于在 AI 回答里识别品牌，不作为提问 query。"""
    return [c for c in ((cfg.get("monitor", {}) or {}).get("competitors") or []) if c]


def get_scenarios(cfg):
    """提问场景库：每项 {intent, topic, question}；旧 terms 结构可降级兼容。"""
    m = cfg.get("monitor", {}) or {}
    sc = m.get("scenarios")
    if sc:
        return [{
            "intent": s.get("intent", ""),
            "topic": s.get("topic") or s.get("question", ""),
            "question": s.get("question") or s.get("topic", ""),
        } for s in sc]
    out = []
    for t in m.get("terms", []):
        out.append({
            "intent": t.get("type", ""),
            "topic": t.get("name", ""),
            "question": t.get("scene") or t.get("name", ""),
        })
    return out
