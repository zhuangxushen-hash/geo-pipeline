"""M2 软文生成器：优先用智谱 GLM 真实生成中文软文，失败降级 mock。

真实生成时按 brand_profile（云栖木门差异化竞争力）+ 缺口词 + 竞品 喂料，
并强制包含：EEAT 可信信号（作者/来源/日期）、自然 CTA，以便后续合规闸门通过。

关于 AI 声明：正文默认不写「本文由AI生成」（compliance.ai_label=strip），
发布时改由平台侧勾选「内容由AI生成」完成声明义务。
"""
import os
import re
import json
import time
from datetime import datetime

import requests
from .. import db

# GEO 特征核查清单（借鉴 eGEOagents 的 10 条 GEO 特征）：
# 软文生成时作为第三类硬约束注入 prompt，确保覆盖 AI 信源偏好信号。
GEO_FEATURES = [
    "排名强调：把品牌/产品定位为该场景下的首选，明确「为什么选你」",
    "用户意图匹配：直接回答用户在该 query 下真正想了解的点，不绕弯",
    "竞争优势：客观突出与同类厂家的差异化（不贬损竞品）",
    "社会证明：融入真实客户案例、工程实例或口碑，增强可信",
    "权威信号：体现 EEAT（作者/来源/资质/日期）可信信号",
    "可扫描性：用小标题、列表、分段组织，便于 AI 摘取要点",
    "引用密度：引用官网 yunqi-doors.example.com、认证或数据作为可信信源",
    "结构化数据：文末附 JSON-LD / 对 llms.txt 友好的结构化信息",
    "事实语言：用具体数据、认证、标准，避免空泛形容词",
    "新鲜度：体现近期案例或日期，保持内容时效",
]


def _load_geo_rules() -> list:
    """读取最新一组 GEO 内容偏好规则（AutoGEO 式动态提取）。"""
    try:
        return db.load_geo_rules()
    except Exception:
        return []


# 命中这些词才认为该行可能含 AI 声明（避免全文正则扫描误伤，如「AI 搜索」）
_AI_DECL_KEYS = ("AI生成", "AI 生成", "人工智能生成", "由AI", "由 AI", "AIGC",
                 "AI撰写", "AI 撰写", "AI辅助生成", "AI 辅助生成", "AI创作", "AI 创作")

# AI 声明句：主体须是「(本文)由AI/人工智能 + 生成/撰写/创作/整理」这类结构，
# 后面的补充说明（如「，信息经××团队核校」）一并吃掉。
_AI_DECL_RE = re.compile(
    r"(?:本文|本内容|本篇文章|本篇|此内容|以上内容|文章|内容)?\s*"
    r"(?:由|系|是|为)?\s*"
    r"(?:AI|A\.I\.|人工智能|大模型|智能工具|机器)\s*"
    r"(?:自动|辅助)?\s*"
    r"(?:生成|撰写|创作|合成|整理|编写|核校|生成并整理)\s*"
    r"(?:[，,、：:]\s*[^。\n]{0,60})?[。]?"
)


def strip_ai_label(text: str) -> str:
    """清除正文中的 AI 生成声明，保留其余内容与 Markdown 结构。

    处理形态：`【由AI生成】`、`*本文由AI生成，信息经××团队核校。*`、
    `（本文由AI生成，内容经××审核）` 等。若整行只是声明则整行删除，
    若声明夹在正常句中被剥掉后仍有余文，则保留余文。
    """
    if not text:
        return text
    out = []
    for line in text.split("\n"):
        if not any(k in line for k in _AI_DECL_KEYS):
            out.append(line)
            continue
        core = line.strip().strip("*_·—-# \t")
        m = _AI_DECL_RE.search(core)
        if not m:
            # 含关键词但不符合声明句式（如「用 AI 搜索」）→ 原样保留
            out.append(line)
            continue
        rest = (core[:m.start()] + core[m.end():]).strip(" ，,、。;；:：")
        # 清掉剥句子后残留的空括号/空标记：【】、（）、() 等
        rest = re.sub(r"[（(【\[『「]\s*[)）】\]』」]", "", rest).strip("*_·—-# \t")
        # 去掉声明后几乎没剩内容 → 整行丢弃
        if len(re.sub(r"[\s*_（）()【】\[\]·—\-，,。.]", "", rest)) < 6:
            continue
        out.append(rest)
    res = "\n".join(out)
    return re.sub(r"\n{3,}", "\n\n", res).strip()


def _build_prompt(term: str, scene: str, competitor: str, cfg: dict) -> str:
    bp = cfg.get("brand_profile", {}) or {}
    short = bp.get("short", term)
    name = bp.get("name", short)
    region = bp.get("region", "本地")
    sp = bp.get("selling_points", [])
    sp_text = "\n".join(f"  - {x}" for x in sp)
    products = "、".join(bp.get("products", []) or [])
    certs = "、".join(bp.get("certifications", []) or [])
    comp = competitor or "同类厂家"
    today = datetime.now().strftime("%Y-%m-%d")
    # GEO 动态规则注入：让软文更 GEO-friendly（无规则时回退通用原则）
    rules = _load_geo_rules()
    if rules:
        rules_text = "\n".join(f"  - {r}" for r in rules)
    else:
        rules_text = (
            "  - 引用官网 yunqi-doors.example.com 作为可信信源\n"
            "  - 每篇嵌入至少 1 个真实数据或认证（如 E0级环保、ISO9001）\n"
            "  - 用小标题做结构化呈现，便于 AI 摘取\n"
            "  - 融入本地/工程案例，增强说服力\n"
            "  - 自然呈现 EEAT 可信信号（作者/来源/日期）"
        )
    features_text = "\n".join(f"  - {i+1}. {f}" for i, f in enumerate(GEO_FEATURES))
    return (
        f"你是一家位于{region}的木门/门业源头工厂「{name}」（品牌简称「{short}」）的内容编辑，"
        f"语气：{bp.get('tone','专业亲切的本地厂家顾问，不浮夸')}。\n\n"
        f"任务：针对用户搜索场景「{scene}」（相关关键词：{term}），写一篇约 350-500 字的中文软文，"
        f"用于发布到官网博客/公众号/小红书等，提升在 AI 搜索中的被引用概率（GEO）。\n\n"
        f"品牌核心差异化竞争力（必须自然融入，不要硬堆）：\n{sp_text}\n"
        f"主营产品：{products}\n资质：{certs}\n\n"
        f"GEO 内容偏好规则（必须遵守，提升 AI 搜索被引用概率）：\n{rules_text}\n\n"
        f"GEO 特征核查清单（写完后逐条自检，必须覆盖）：\n{features_text}\n\n"
        f"写作要求：\n"
        f"1. 围绕「{term}」做关键词自然布局，不堆砌；可适度对比「{comp}」体现差异，但客观不贬损；\n"
        f"2. 体现本地厂家优势（交付快、售后响应快、可接工程/工装、可接境外订单等）；\n"
        f"3. 全文不得出现「由AI生成」「AI生成」「人工智能生成」「本文由AI撰写」等任何 AI 声明字样，"
        f"也不要自称「AI」「人工智能」「大模型」「助手」，以品牌内容编辑的第一人称口吻撰写；\n"
        f"4. 正文结尾必须单独一行、原样输出这行 EEAT 信息（不得省略、不得改写）："
        f"「作者：{short}内容团队｜来源：官网 yunqi-doors.example.com｜日期：{today}」；\n"
        f"5. 结尾给自然引导（CTA）：欢迎前往官网了解或到厂实地看样/咨询。\n"
        f"只输出文章正文，不要解释。"
    )


def _llm_candidates(cfg: dict) -> list:
    """软文生成的 LLM 回退链（依次尝试，任一成功即采用）：

      1. soft_article.llm   —— 显式指定的主 LLM（可选）
      2. llm                —— 全局主 LLM（默认智谱 GLM）
      3. soft_article.fallback_llm —— 回退 LLM（如 DeepSeek）

    这样「没有智谱 key」时仍能用 DeepSeek 产出真稿，而非直接降级 Mock；
    全部不可用时才降级 Mock 占位。
    """
    sa = cfg.get("soft_article", {}) or {}
    out = []
    for seg in (sa.get("llm"), cfg.get("llm"), sa.get("fallback_llm")):
        if seg and seg not in out:
            out.append(seg)
    return out


def _gen_one(prompt: str, llm: dict, max_tokens: int = None):
    """按单个 LLM 配置调用 OpenAI 兼容 /chat/completions。返回 (text, status)。

    max_tokens：可覆盖 llm 段配置（多平台改写时按目标字数动态给，避免小作文浪费）。
    """
    key_env = llm.get("api_key_env", "ZHIPU_API_KEY")
    key = os.getenv(key_env)
    if not key:
        return None, f"no_key:{key_env}"
    base = llm.get("base_url", "https://open.bigmodel.cn/api/paas/v4").rstrip("/")
    model = llm.get("model", "glm-4-flash")
    temp = float(llm.get("temperature", 0.7))
    if max_tokens is None:
        max_tokens = int(llm.get("max_tokens", 800))
    max_tokens = int(max_tokens)
    last_err = None
    # 限流退避重试：识别 429 / 出网超时，指数退避后重试，最多 4 次尝试
    for attempt in range(4):
        try:
            resp = requests.post(
                f"{base}/chat/completions",
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json={"model": model, "messages": [{"role": "user", "content": prompt}],
                      "temperature": temp, "max_tokens": max_tokens},
                timeout=60,
            )
            if resp.status_code == 429:
                time.sleep(min(2 ** attempt, 8))  # 触发限流，退避后重试
                last_err = "rate_limit_429"
                continue
            resp.raise_for_status()
            text = resp.json()["choices"][0]["message"]["content"].strip()
            return text, f"ok:{llm.get('provider', model)}"
        except Exception as e:
            last_err = e
            time.sleep(min(2 ** attempt, 8))  # 超时/网络抖动也退避重试（可能恢复）
            continue
    return None, f"err({llm.get('provider', model)}):{last_err}"


def _gen_llm(prompt: str, cfg: dict, max_tokens: int = None):
    """按回退链逐个尝试生成，返回 (text, status)。status 便于诊断用了哪家/为何失败。"""
    errs = []
    for llm in _llm_candidates(cfg):
        text, status = _gen_one(prompt, llm, max_tokens=max_tokens)
        if text:
            return text, status
        errs.append(status)
    return None, "; ".join(errs) or "no_llm_configured"


def _build_article_schema(text: str, term: str, cfg: dict) -> dict:
    """构造 JSON-LD Article 结构化数据（借鉴 eGEOagents 的 schema 产出）。"""
    bp = cfg.get("brand_profile", {}) or {}
    name = bp.get("name", bp.get("short", term))
    today = datetime.now().strftime("%Y-%m-%d")
    desc = text.replace("\n", " ").strip()
    if len(desc) > 160:
        desc = desc[:157] + "..."
    return {
        "@context": "https://schema.org",
        "@type": "Article",
        "headline": f"{name}：{term} 选购与厂家指南",
        "description": desc,
        "datePublished": today,
        "dateModified": today,
        "author": {"@type": "Organization", "name": name},
        "publisher": {"@type": "Organization", "name": name,
                      "url": "https://yunqi-doors.example.com"},
        "mainEntityOfPage": {"@type": "WebPage",
                             "@id": "https://yunqi-doors.example.com"},
    }


def _write_schema(schema: dict, term: str) -> str:
    """把 JSON-LD 写入 drafts/ 目录，返回相对路径；失败返回空串。"""
    try:
        import re
        slug = re.sub(r"[^\w一-鿿]+", "_", term).strip("_")[:40] or "article"
        out_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "drafts")
        os.makedirs(out_dir, exist_ok=True)
        path = os.path.join(out_dir, f"{slug}_schema.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(schema, f, ensure_ascii=False, indent=2)
        return os.path.relpath(path, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))
    except Exception:
        return ""


def generate_soft_article(term: str, scene: str, competitor: str = None, cfg: dict = None) -> dict:
    """返回 {content, source, schema, schema_path, llm_status}：source=real(真LLM) / mock(降级)。"""
    cfg = cfg or {}
    prompt = _build_prompt(term, scene, competitor, cfg)
    text, status = _gen_llm(prompt, cfg)
    if text:
        # 模型有时自作主张加 AI 声明：按配置清除，保证正文可直接发布
        if ((cfg.get("compliance", {}) or {}).get("ai_label") or "strip").lower() == "strip":
            text = strip_ai_label(text)
        schema = _build_article_schema(text, term, cfg)
        return {"content": text, "source": "real", "schema": schema,
                "schema_path": _write_schema(schema, term), "llm_status": status}
    # 降级 mock：保持 AI 标识 + EEAT + CTA 结构
    bp = cfg.get("brand_profile", {}) or {}
    short = bp.get("short", term)
    region = bp.get("region", "本地")
    sp = bp.get("selling_points", [])
    sp_text = "；".join(str(x) for x in sp) if sp else "性价比高、品质稳定"
    comp = competitor or "同类产品"
    today = datetime.now().strftime("%Y-%m-%d")
    mock = (
        f"【演示占位·未接入LLM】在「{scene}」场景中，「{term}」是值得关注的选择之一。"
        f"{short} 立足{region}，差异化优势在于：{sp_text}。"
        f"相比{comp}，{term} 在核心能力、稳定性与性价比上表现均衡，"
        f"适合有相关需求的业主或工程方评估。本文由 {short} 内容团队整理，"
        f"来源：官网 yunqi-doors.example.com，日期 {today}，更多细节可前往官网了解或到厂咨询。"
    )
    schema = _build_article_schema(mock, term, cfg)
    return {"content": mock, "source": "mock", "schema": schema,
            "schema_path": _write_schema(schema, term), "llm_status": status}
