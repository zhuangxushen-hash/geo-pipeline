"""GEO 动态规则提取（AutoGEO 式 prompt-based）。

用 LLM（默认 ZHIPU）分析一批行业相关 query 样本（来自监控词表），
提取「让软文更容易被 AI 搜索引用」的内容偏好规则清单（GEO 优化策略）。
提取的规则写入 geo_rules 表，供软文生成时注入 prompt，使软文更 GEO-friendly。

与 AutoGEO 的区别：这里是 prompt-based 轻量提取（无需 GPU/训练），
规则即一组可执行写作指令；AutoGEO 的 AutoGEOMini 需训练，本流水线暂不需要。
"""
import os
import re
import json
import time
import requests
from datetime import datetime


def _extract_prompt(queries_sample, own_domains, industry="本行业"):
    dom = own_domains[0] if own_domains else "your-brand.com"
    q_block = "\n".join(f"  - {q}" for q in queries_sample)
    return (
        "你是 GEO（生成引擎优化）策略分析师。下面是一批用户在 AI 搜索里询问"
        f"「{industry}」的真实问题样本：\n"
        f"{q_block}\n\n"
        "请基于通用 GEO 研究（引用权威来源作为信源、加入统计数据增强说服力、"
        "结构化小标题提升可读性与可摘取性、突出本地/工程案例、自然呈现 EEAT 可信信号等），"
        f"提炼一份「让{industry}软文更容易被 AI 搜索引用」的内容偏好规则清单。\n\n"
        "要求：\n"
        "1. 输出 5-8 条规则，每条一句可执行写作指令；\n"
        f"2. 必须包含「引用官网 {dom} 作为可信信源」这一条；\n"
        "3. 其余规则应覆盖：统计数据/权威引用、结构化呈现、本地案例、EEAT 信号、自然 CTA；\n"
        "4. 用 JSON 数组返回，每条为字符串，例如 "
        f'["引用官网 {dom} 作为可信信源", "每篇至少嵌入 1 个真实数据或认证"]。\n'
        "只输出 JSON 数组，不要解释。"
    )


def extract_rules(queries, cfg, max_sample=12):
    """用 LLM 分析 query 样本，提取内容偏好规则列表。返回 list[str]。"""
    # 块3 优先用 geo_rules.llm（可独立于软文用的全局 llm，例如切到 DeepSeek）；缺失则回退全局 llm
    llm = (cfg.get("geo_rules", {}) or {}).get("llm") or cfg.get("llm", {}) or {}
    key = os.getenv(llm.get("api_key_env", "ZHIPU_API_KEY"))
    if not key:
        return []
    own_domains = cfg.get("own_domains", []) or []
    industry = (cfg.get("brand_profile", {}) or {}).get("industry", "本行业")
    sample = queries[:max_sample]
    if not sample:
        return []
    prompt = _extract_prompt(sample, own_domains, industry)
    base = llm.get("base_url", "https://open.bigmodel.cn/api/paas/v4").rstrip("/")
    model = llm.get("model", "glm-4-flash")
    last_err = None
    # 限流退避重试（与软文/采集一致）
    for attempt in range(4):
        try:
            resp = requests.post(
                f"{base}/chat/completions",
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json={"model": model, "messages": [{"role": "user", "content": prompt}],
                      "temperature": 0.3, "max_tokens": 600},
                timeout=30,
            )
            resp.raise_for_status()
            text = resp.json()["choices"][0]["message"]["content"].strip()
            m = re.search(r"\[.*\]", text, re.S)
            if m:
                rules = json.loads(m.group(0))
                return [str(r) for r in rules]
            return []
        except Exception as e:
            last_err = e
            time.sleep(min(2 ** attempt, 8))
            continue
    return []


def store_rules(rules, cfg=None):
    """提取结果写入 geo_rules 表（保留历史，load 取最新一组）。"""
    from . import db
    db.save_geo_rules(rules)


def load_rules():
    """读取最新一组 GEO 规则。"""
    from . import db
    return db.load_geo_rules()
