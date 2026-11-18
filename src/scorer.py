"""复合打分卡：提及率 / 排序位次 / 情感 / 完整性 / CTA -> 0-100。

M1 用启发式（关键词/长度）实现，无需调用大模型即可跑通；
后续可替换为 LLM 评分（同一函数签名即可热插拔）。

本次补强：新增 domain_cited（我方域名是否被 AI 在引用/回答中当信源引用），
这是比"排第几"更硬的 GEO 金指标，单独成字段、不混入原 0-100 总分。
"""
import json
from datetime import datetime
from .models import Snapshot

_NEG_WORDS = ["差", "不好", "不足", "问题", "缺点", "负面", "弱", "贵", "慢", "缺失"]
_POS_WORDS = ["好", "优秀", "领先", "推荐", "强", "快", "性价比", "稳定", "值得"]
_CTA_WORDS = ["官网", "了解", "咨询", "试用", "体验", "联系", "点击"]

# 否定线索：若品牌名前方紧邻这些短语，说明回答是「没提到我们」，不算提及
_NEG_CUES = ("未提到", "未特别提到", "没提到", "没有提到", "未提及",
             "没有推荐", "不推荐", "未推荐")


def _mentions(answer: str, alias: str) -> bool:
    """品牌提及判定：扫描品牌名的**每一处**出现，只要有一处其前 14 字窗口不含否定线索
    （如「本次回答未特别提到 云栖木门」），即算提及。

    原实现只看第一处出现——若首处恰好在否定表述里，后面的正常提及会被整条漏掉。"""
    start = 0
    while True:
        idx = answer.find(alias, start)
        if idx < 0:
            return False
        window = answer[max(0, idx - 14):idx]
        if not any(c in window for c in _NEG_CUES):
            return True
        start = idx + len(alias)


def _foreign_prefix(answer: str, alias: str, exclude_words: list) -> bool:
    """同名干扰判定：若品牌名出现处的前 10 字窗口含「异地地名」（如"外省某市"），
    视为同名品牌，不计我方提及。exclude_words 为空时不做此判定。"""
    if not exclude_words:
        return False
    idx = answer.find(alias)
    if idx < 0:
        return False
    window = answer[max(0, idx - 10):idx]
    return any(w in window for w in exclude_words)


def _sentiment_of(text: str) -> str:
    has_neg = any(w in text for w in _NEG_WORDS)
    has_pos = any(w in text for w in _POS_WORDS)
    if has_neg and not has_pos:
        return "负面"
    if has_pos:
        return "正面"
    return "中性"


def _rank_of(term_name: str, text: str) -> int:
    if term_name not in text:
        return 0
    if "未特别提到" in text or "未重点" in text:
        return 5
    idx = text.find(term_name)
    ratio = idx / max(len(text), 1)
    if ratio < 0.2:
        return 1
    if ratio < 0.5:
        return 2
    return 3


def _completeness_of(text: str) -> float:
    # 启发式：回答越长视为信息越完整（上限 100）
    return min(100.0, len(text) / 4.0)


def _cta_of(text: str) -> float:
    return 100.0 if any(w in text for w in _CTA_WORDS) else 0.0


def _domain_cited_of(term_name: str, answer: str, citations: list, own_domains: list) -> float:
    if not own_domains:
        return 0.0
    haystack = (answer or "") + " " + " ".join(citations or [])
    for d in own_domains:
        if d and d in haystack:
            return 1.0
    return 0.0


# ===== 实体信息准确度（entity_accuracy）=====
# 你要求「企业主体信息 AI 识别一字不能删减」：除了"有没有被提到"，还要看
# "提的是不是对的我们"。分三类事实：地域 / 品类 / 企业属性。
_ENTITY_REGION = ["滨海", "滨海高新区", "云栖产业园", "城东", "城西", "港区", "北郊", "南郊", "本省", "周边区域"]
_ENTITY_CATEGORY = ["门", "木门", "铝木", "入户", "防盗", "防火", "极简", "隐形", "护墙板", "门业", "门窗"]
_ENTITY_NATURE = ["工厂", "厂家", "源头", "生产", "制造", "定制", "直营", "有限公司", "企业"]
# 明显错行业的强特征词：窗口内完全没有「门」类词却出现这些，判为认错主体
_WRONG_INDUSTRY = ["科技", "软件", "网络技术", "陶瓷", "卫浴", "地板", "涂料",
                   "照明", "电缆", "食品", "医药", "服装", "物流", "化工"]


def _entity_accuracy_of(answer: str, hit_alias: str, full_name: str = "", window: int = 120,
                        regions: list = None) -> float:
    """实体信息准确度（0-100）：AI 提到我方品牌时，企业主体事实说对了多少。

    未提及直接 0 —— 信息根本没传达到，谈不上准确。
    判定窗口取品牌名出现处 ±120 字，并**剔除别名自身**：否则「滨海云栖木门」
    这种自带地名的别名会让地域事实虚高。

    分档：
      100 / 90 / 80 = 公司全称出现 + 命中 3 / 1 / 0 类事实
       80 / 70 / 60 = 仅简称出现  + 命中 3 / 1 / 0 类事实
       30           = 认错主体（窗口无门业词，却出现其他行业强特征词）
        0           = 未被提及
    """
    if not hit_alias:
        return 0.0
    idx = answer.find(hit_alias)
    if idx < 0:
        return 0.0
    ctx = answer[max(0, idx - window): idx + len(hit_alias) + window]
    rest = ctx.replace(hit_alias, "")
    has_cat = any(w in rest for w in _ENTITY_CATEGORY)
    if not has_cat and any(w in rest for w in _WRONG_INDUSTRY):
        return 30.0
    facts = ((1 if any(w in rest for w in (regions or _ENTITY_REGION)) else 0)
             + (1 if any(w in rest for w in _ENTITY_CATEGORY) else 0)
             + (1 if any(w in rest for w in _ENTITY_NATURE) else 0))
    base = 100.0 if (full_name and full_name in answer) else 80.0
    if facts >= 2:
        return base
    if facts == 1:
        return base - 10.0
    return base - 20.0


def score(term_name: str, term_type: str, answer: str, weights: dict, thresholds: dict,
          round_idx: int, citations: list = None, own_domains: list = None,
          geo_context: list = None, real_rank: bool = True,
          source_multiplier: float = 1.0, brand_aliases: list = None,
          brand_rank: int = None, geo_exclude: list = None) -> Snapshot:
    """判定对象是「我方品牌实体」(brand_aliases)：用户用场景问句提问，我们看 AI 回答里
    有没有推荐我们。旧逻辑用「提问词」判定（term_name in answer），问什么答什么，
    必然高分，属方向性错误，故改为品牌实体判定。

    brand_rank：若回答内品牌序列（competitor.scan）已算出我方位次，优先采用。
    real_rank=False：源非AI搜索、无真实引用/排名，剔除位次维度（其余4维权重归一化）。
    source_multiplier：源级权重下调（弱信号源如 DeepSeek 取 0.5）。均向后兼容。
    geo_exclude：异地同名前缀（如"外省某市"），命中处紧邻这些词则视为同名他企、不计提及。"""
    geo_context = geo_context or []
    geo_exclude = geo_exclude or []
    aliases = [a for a in (brand_aliases or []) if a] or [term_name]
    hit_alias = next((a for a in aliases if _mentions(answer, a)), None)
    raw_mention = hit_alias is not None
    # 同名干扰降噪：仅当命中处紧邻「异地地名」前缀时才排除（如"外省某市云栖木门"）。
    # 旧逻辑要求整篇必须出现本地地域词（如"滨海"）才算提及——但场景问句的回答常不复述城市名，
    # 会把「云栖木门和星辰木门相比…」这类客观提及整条误杀，故改为只排异地前缀。
    if raw_mention and _foreign_prefix(answer, hit_alias, geo_exclude):
        mentioned = False
    else:
        mentioned = raw_mention
    if not mentioned:
        rank = 0
    elif brand_rank:
        rank = brand_rank
    else:
        rank = _rank_of(hit_alias, answer)
    sentiment = _sentiment_of(answer)
    completeness = _completeness_of(answer)
    cta = _cta_of(answer)
    domain_cited = _domain_cited_of(term_name, answer, citations or [], own_domains or [])
    # 实体信息准确度：未提及 -> 0（信息没传达到）；提了才看说对多少
    full_name = max(aliases, key=len) if aliases else term_name
    entity_accuracy = _entity_accuracy_of(
        answer, hit_alias if mentioned else None, full_name, regions=geo_context)

    mention_s = 100.0 if mentioned else 0.0
    rank_s = {1: 100, 2: 80, 3: 60, 4: 40, 5: 20}.get(rank, 0)
    sent_s = {"正面": 100.0, "中性": 60.0, "负面": 0.0}.get(sentiment, 60.0)

    w = weights
    # 向后兼容：配置里没有 entity_accuracy 时按 0 处理，不影响既有打分
    w_ea = float(w.get("entity_accuracy") or 0.0)
    if real_rank:
        # 真实 AI 搜索源：6 维加权，位次维度有效
        total = (
            w["mention"] * mention_s
            + w["rank"] * rank_s
            + w["sentiment"] * sent_s
            + w["completeness"] * completeness
            + w["cta"] * cta
            + w_ea * entity_accuracy
        )
    else:
        # 非 AI 搜索源（如 DeepSeek 自答）：无真实位次，剔除该维度，
        # 其余 5 维权重归一化（和为1）后算总分，再乘源级降权系数。
        rank = 0
        rem_sum = w["mention"] + w["sentiment"] + w["completeness"] + w["cta"] + w_ea
        total = (
            w["mention"] * mention_s
            + w["sentiment"] * sent_s
            + w["completeness"] * completeness
            + w["cta"] * cta
            + w_ea * entity_accuracy
        ) / rem_sum
    total = round(total * source_multiplier, 1)
    return Snapshot(
        round_idx=round_idx,
        platform="",
        term=term_name,
        term_type=term_type,
        answer=answer,
        citations=json.dumps(citations or [], ensure_ascii=False),
        mention=mention_s,
        rank=rank,
        sentiment=sentiment,
        completeness=round(completeness, 1),
        cta=cta,
        domain_cited=domain_cited,
        entity_accuracy=round(entity_accuracy, 1),
        total=round(total, 1),
        created_at=datetime.now().isoformat(timespec="seconds"),
    )
