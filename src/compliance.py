"""合规与内容质量闸门：生成内容后、人工确认前自动校验。

校验项：
  - forbidden_terms：极限词/违禁词命中 -> block（高风险，禁止自动发布）
  - AI 生成标识策略（compliance.ai_label）：
      "require" —— 正文必须含 AI 标识，缺失则 warn
      "strip"   —— 正文不应出现 AI 声明，残留则 warn（默认。发布时改由平台侧
                   勾选"内容由AI生成"声明，见《人工智能生成合成内容标识办法》第十条）
  - eeat_hint：是否含作者/来源/时间等可信信号 -> 缺失则 warn（降权提示）
  - 事实核验：预留接口 verify_facts()，MVP 不强制（可接搜索核对关键声称）

status 优先级：block > warn > pass
M2 生成软文/视频脚本后调用本模块，结果写入 content_drafts.compliance_*。
"""
import json
import re

# 易歧义词的「语境豁免」：部分词既是广告法极限词，又是普通汉语用词，
# 不加区分会大量误报。实测：知乎改写稿里「第一，工厂在哪」「第一步」被判极限词 block。
# 规则：命中豁免搭配视为正常表达；只有豁免搭配之外仍出现该词才算违规。
#
# "第一" 的三种情形：
#   ① 后接量词/序数语（第一步、第一点、第一时间）→ 序数用法，放行
#   ② 位于句首/列表位且后接顿号逗号（"第一，工厂在哪"）→ 列举，放行
#   ③ 前接名词主体（行业第一、滨海第一、销量第一）→ 排名宣传，拦截
_ORDINAL_FOLLOW = re.compile(
    r"第[一1](?:步|点|个|项|条|道|批|关|类|次|种|阶段|部分|时间|件事|招|层|轮|重|"
    r"选择|要看|优先|印象|感觉|眼|观感|直觉|反应|现场|是|要|得|"
    # 名词性序数搭配：「放在第一位」「第一决策要素」「第一原则」——说的是排序，不是排名宣传
    r"位|决策|要素|原则|考虑|要务|诉求|需求|目标|任务|环节|梯队|线|口|站|年|季度|月|"
    r"反应链|门槛|关隘|优先级|负责人|对接人)"
)
_ORDINAL_HEAD = re.compile(
    r"(?:^|[\n。；;：:!！?？]\s*|\*\*|\-\s*|【\s*|（\s*)第[一1](?=\s*[、，,:：])"
)
# 其它易歧义词的客观/让步语境豁免（非宣传用法）：
#   "唯一标准/依据/来源" —— 客观描述
#   "极致低价/便宜/性价比" —— 让步语境（说的是"别只图便宜"，不是自夸极致）
_EXEMPT_RE = {
    "唯一": re.compile(r"唯一(?:标准|依据|来源|凭证|标识|识别|可以|途径|办法)"),
    "极致": re.compile(r"极致(?:低价|便宜|性价比|省钱|压缩|低)"),
}
# 否定语境：极限词前面紧邻否定词时，整句是在「否定/排除」而非自夸，不算违规。
# 实测误报：「砸墙改洞是最后选项，不是首选」被判「首选」违禁。
# 用法：_NEG_TEMPLATE % re.escape(词)
_NEG_TEMPLATE = (r"(?:不是|并非|而非|不算|不叫|谈不上|绝不是|绝不会|不宜|"
                 r"未必是|未必|远不是|远非|并不|非)\s*%s")


def _forbidden_hits(text: str, forbidden: list) -> list:
    """极限词命中检测（带语境豁免），降低序数词等正常用词被误判的概率。"""
    text = text or ""
    hits = []
    for w in forbidden:
        if not w or w not in text:
            continue
        # 否定语境豁免：「砸墙是最后选项，不是首选」「并非唯一」——否定用法不构成宣传
        cur = re.sub(_NEG_TEMPLATE % re.escape(w),
                     lambda m: "＊" * len(m.group(0)), text)
        if w not in cur:
            continue
        if w == "第一":
            stripped = _ORDINAL_FOLLOW.sub("＊", cur)
            stripped = _ORDINAL_HEAD.sub("＊", stripped)
            if "第一" in stripped:
                hits.append(w)
            continue
        ex = _EXEMPT_RE.get(w)
        if ex:
            # 抹掉豁免搭配后，若该词仍存在，才算真正违规
            stripped = ex.sub(lambda m: "＊" * len(m.group(0)), cur)
            if w in stripped:
                hits.append(w)
        else:
            hits.append(w)
    return hits


def check(text: str, term: str, cfg: dict, eeat_required: bool = True,
          platform: str = "") -> dict:
    """eeat_required=False 时跳过 EEAT 署名检查——用于平台属性不适合署名的场景
    （如小红书/今日头条，硬塞「作者/来源/日期」反被判为广告）。

    platform=平台 id（zhihu/xiaohongshu/baijiahao/...），用于启用平台专属风险词检测。
    """
    comp = (cfg or {}).get("compliance", {}) or {}
    forbidden = comp.get("forbidden_terms", []) or []
    ai_hints = comp.get("ai_label_hint", []) or []
    ai_policy = (comp.get("ai_label") or "strip").lower()
    eeat_hints = comp.get("eeat_hint", []) or []
    # EEAT 信号除词面提示外，也算上自家域名——正文出现 own_domains 中的域名即属有效来源信号
    # （实测：改写稿只写域名不写「官网」二字，被旧口径误判为缺少可信信号）
    eeat_hints = list(eeat_hints) + list((cfg or {}).get("own_domains", []) or [])

    issues = []
    status = "pass"

    # 1) 极限词/违禁词 -> block（带语境豁免，避免"第一步"这类误报）
    hits = _forbidden_hits(text, forbidden)
    if hits:
        issues.append("极限词命中: " + "、".join(hits))
        status = "block"

    # 2) AI 生成标识策略：require=必须有；strip=必须清干净
    if ai_hints and ai_policy == "require":
        if not any(h in (text or "") for h in ai_hints):
            issues.append("缺少 AI 生成内容标识（应明示）")
            status = "warn" if status != "block" else status
    elif ai_hints and ai_policy == "strip":
        left = [h for h in ai_hints if h in (text or "")]
        if left:
            issues.append("正文残留 AI 声明（已设 strip，需清除）: " + "、".join(left))
            status = "warn" if status != "block" else status

    # 3) EEAT 可信信号 -> warn（平台属性不适合署名时跳过，如小红书/头条）
    if eeat_required and eeat_hints and not any(h in (text or "") for h in eeat_hints):
        issues.append("缺少可信信号（建议补充作者/来源/日期）")
        status = "warn" if status != "block" else status

    # 4) 发布前敏感词预检（本地词库 sensitive.py）
    #    覆盖广告法绝对化用语、虚假承诺、引流联系方式、平台专属风险词，
    #    并检测谐音变体与跳字规避（"薇信""最 好"）。exclude 掉 forbidden 已覆盖的词，避免重复计分。
    sconf = comp.get("sensitive", {}) or {}
    if sconf.get("enabled", True):
        from . import sensitive
        hits = sensitive.scan(text or "", platform=platform,
                              exclude=list(forbidden) + list(sconf.get("skip_terms") or []))
        if hits:
            blocks = sorted({h["term"] + (f"(变体{h['variant']})" if h.get("variant") else "")
                             for h in hits if h["level"] == "block"})
            warns = sorted({h["term"] + (f"(变体{h['variant']})" if h.get("variant") else "")
                            for h in hits if h["level"] == "warn"})
            if blocks:
                issues.append("敏感词·必改: " + "、".join(blocks))
                status = "block"
            if warns:
                issues.append("敏感词·风险: " + "、".join(warns))
                if status != "block":
                    status = "warn"

    return {"status": status, "issues": issues}


def verify_facts(text: str, term: str) -> list:
    """事实核验接口占位（MVP 不强制）。可后续接入搜索核对关键数字/声称。"""
    # TODO: 调用搜索/知识库核对 text 中关于 term 的关键事实性声称
    return []
