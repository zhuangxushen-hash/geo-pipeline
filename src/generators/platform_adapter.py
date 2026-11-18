"""多平台改写器：把一篇主稿按各平台「体裁特征」转译成适配版本。

为什么需要：
  GEO 的内容要在多个平台交叉印证，才会被 AI 采信（单一来源会被降权）。
  但各平台的体裁/字数/语气/禁忌完全不同——知乎要问答干货体且零广告腔、
  小红书要 300-600 字短图文、官网要 FAQ + 结构化数据、行业站要专业术语。
  一篇 1500 字的通用长文直接发小红书必被限流，直接发知乎会被判营销。

做法（体裁转译，不是重新创作）：
  以已生成的主稿为素材，按 platforms.yaml 里的平台画像改写——
  **事实不变**（卖点/资质/案例口径必须与主稿一致，不得新增未经证实的声称），
  只改体裁、语气、长度、结构。改完同样走 AI 声明清洗 + 合规闸门。
"""
import os
import json
from datetime import datetime

from .. import db
from ..config import BASE_DIR
from .soft_article import (
    _gen_llm, _llm_candidates, strip_ai_label,
    _build_article_schema, _write_schema,
)

# 平台画像缓存（按配置文件路径），避免每篇都读盘
_PLAT_CACHE = {}


def load_platforms(cfg) -> list:
    """读取平台画像库：优先 repurpose.platforms（内联），否则读 platforms_file。"""
    rp = (cfg or {}).get("repurpose", {}) or {}
    inline = rp.get("platforms")
    if inline:
        return inline
    fname = rp.get("platforms_file") or "platforms.yaml"
    path = str(fname)
    if not os.path.isabs(path):
        path = os.path.join(str(BASE_DIR), fname)
    if path in _PLAT_CACHE:
        return _PLAT_CACHE[path]
    try:
        import yaml
        with open(path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        plats = data.get("platforms") or []
    except Exception:
        plats = []
    _PLAT_CACHE[path] = plats
    return plats


def get_platform(cfg, pid: str):
    """按 id 取单个平台画像；找不到返回 None。"""
    for p in load_platforms(cfg):
        if p.get("id") == pid:
            return p
    return None


def default_platform_ids(cfg) -> list:
    rp = (cfg or {}).get("repurpose", {}) or {}
    ids = rp.get("default_platforms")
    if ids:
        return list(ids)
    return [p["id"] for p in load_platforms(cfg)]


def _parse_chars(chars: str):
    """'1200-1800' -> (1200, 1800)；异常时给宽区间。"""
    try:
        a, b = str(chars).replace("～", "-").replace("—", "-").split("-")
        return int(a.strip()), int(b.strip())
    except Exception:
        return 800, 1500


def _eeat_clause(level: str, short: str, today: str, domain: str = "example.com") -> str:
    """按平台属性给出不同的 EEAT 署名要求（署名强度不是越高越好）。"""
    if level == "full":
        return (f"6. 正文末尾必须单独一行、原样输出这行署名（不得省略、不得改写）："
                f"「作者：{short}内容团队｜来源：官网 {domain}｜日期：{today}」")
    if level == "soft":
        return (f"6. 可以在结尾自然提一句品牌与官网 {domain} 作为信息来源，"
                "但不要写「作者／来源／日期」式的署名行——那会被平台判为广告")
    return ("6. 不要出现任何署名行、官网地址或联系方式；品牌名最多自然出现 1-2 次，"
            "不得出现明显的推销话术")


def _build_rewrite_prompt(main_text: str, term: str, question: str,
                          plat: dict, cfg: dict) -> str:
    bp = cfg.get("brand_profile", {}) or {}
    short = bp.get("short", term)
    name = bp.get("name", short)
    region = bp.get("region", "本地")
    industry = bp.get("industry", "本地源头工厂")
    certs = "、".join(bp.get("certifications") or []) or "相关资质"
    domain = (cfg.get("own_domains") or ["example.com"])[0]
    lo, hi = _parse_chars(plat.get("chars", "800-1500"))
    today = datetime.now().strftime("%Y-%m-%d")

    must = plat.get("must") or []
    avoid = plat.get("avoid") or []
    must_text = "\n".join(f"  - {m}" for m in must) or "  - （无特别要求）"
    avoid_text = "\n".join(f"  - {a}" for a in avoid) or "  - （无特别要求）"

    return (
        f"你是资深中文内容编辑，擅长把同一份题材「转译」成不同平台各自需要的体裁。\n\n"
        f"【品牌背景】\n"
        f"「{name}」（品牌简称「{short}」），位于{region}，{industry}。\n\n"
        f"【原始材料：已写好的主稿（作为事实素材，不是要你照抄）】\n"
        f"<主稿>\n{main_text}\n</主稿>\n\n"
        f"【用户搜索场景】\n"
        f"用户会这样问：{question}\n场景短名：{term}\n\n"
        f"【目标平台】{plat.get('label', plat.get('id'))}\n"
        f"- 受众：{plat.get('audience','')}\n"
        f"- 体裁风格：{plat.get('style','')}\n"
        f"- 结构要求：{plat.get('structure','')}\n"
        f"- 必须做到：\n{must_text}\n"
        f"- 严格禁止：\n{avoid_text}\n"
        f"- 目标字数：{plat.get('chars')} 字"
        f"（必须落在 {lo}-{hi} 字区间内，超出必须删减到区间内）\n\n"
        f"【改写硬约束】\n"
        f"1. 事实不得变：品牌卖点、资质（{certs}）、"
        f"产品线、地域与服务优势必须与主稿口径一致；不得新增主稿里没有的数字、客户名或承诺；\n"
        f"2. 不得贬损竞品；不得使用极限词（第一/最佳/唯一/首选/100%/顶级等）；\n"
        f"3. 不得出现「由AI生成」「AI生成」「人工智能生成」等任何 AI 声明字样，"
        f"也不要自称「AI」「人工智能」「大模型」「助手」；\n"
        f"4. 这是「体裁转译」不是「缩写」：要按目标平台的表达习惯重新组织语言，"
        f"而不是把主稿删几段。目标平台读者不应看出这是从别处搬来的；\n"
        f"5. 字数严格控制在 {lo}-{hi} 字（这是硬指标）；\n"
        f"{_eeat_clause(plat.get('eeat', 'soft'), short, today, domain)}。\n\n"
        f"只输出改写后的正文（可用 Markdown 的标题/列表），不要任何解释、不要写"
        f"「以下是改写」之类的话。"
    )


def _enforce_chars(text: str, plat: dict, cfg: dict, main_text: str) -> tuple:
    """字数超限则再压一次（只压一次，避免反复调用）。

    返回 (text, extra_status)。
    """
    lo, hi = _parse_chars(plat.get("chars", "800-1500"))
    # 留 6% 余量：轻微超出不折腾（再压一次可能损伤表达），明显超出才压缩
    if len(text) <= int(hi * 1.06):
        return text, ""
    prompt = (
        f"下面这篇面向「{plat.get('label')}」的文章超字数了，"
        f"当前 {len(text)} 字，要求 {lo}-{hi} 字。\n"
        f"请在不丢失关键事实（品牌资质、产品线、地域服务优势）的前提下精简到 {lo}-{hi} 字，"
        f"保持原有的平台体裁与结构（{plat.get('structure','')}），不要新增内容。\n"
        f"仍须遵守：不用极限词、不贬损竞品、不出现 AI 声明字样。\n\n"
        f"<原文>\n{text}\n</原文>\n\n只输出精简后的正文。"
    )
    t2, st = _gen_llm(prompt, cfg, max_tokens=int(hi * 1.5) + 200)
    if t2 and len(t2) < len(text):
        return t2, f"｜压缩:{st}"
    return text, "｜压缩失败保留原稿"


def adapt_for_platform(main_text: str, term: str, question: str,
                       plat: dict, cfg: dict) -> dict:
    """把主稿改写成目标平台版本。

    返回 {content, source, platform, platform_label, char_count, llm_status, schema_path}
      source=real（LLM 成功）/ mock（LLM 不可用时的降级占位）
    """
    cfg = cfg or {}
    lo, hi = _parse_chars(plat.get("chars", "800-1500"))
    prompt = _build_rewrite_prompt(main_text, term, question, plat, cfg)
    # max_tokens 按目标字数上限估算（中文约 1 字≈1.6 token），留足余量
    text, status = _gen_llm(prompt, cfg, max_tokens=int(hi * 1.6) + 200)

    if text:
        text, extra = _enforce_chars(text, plat, cfg, main_text)
        # 模型偶尔自作主张写 AI 声明：按合规策略清除
        if ((cfg.get("compliance", {}) or {}).get("ai_label") or "strip").lower() == "strip":
            text = strip_ai_label(text)
        schema_path = ""
        if plat.get("eeat") == "full":
            schema = _build_article_schema(text, term, cfg)
            schema_path = _write_schema(schema, f"{term}_{plat.get('id')}")
        return {"content": text, "source": "real", "platform": plat.get("id"),
                "platform_label": plat.get("label"), "char_count": len(text),
                "llm_status": status + extra, "schema_path": schema_path}

    # 降级占位：明确标注未改写成功，便于看板识别，不冒充真稿
    bp = cfg.get("brand_profile", {}) or {}
    short = bp.get("short", term)
    mock = (
        f"【演示占位·未接入LLM】本应为「{plat.get('label')}」生成 {plat.get('chars')} 字的改写稿，"
        f"场景：{term}。{short}｜{bp.get('region','')}。"
    )
    return {"content": mock, "source": "mock", "platform": plat.get("id"),
            "platform_label": plat.get("label"), "char_count": len(mock),
            "llm_status": status, "schema_path": ""}
