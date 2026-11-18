"""发布前敏感词预检（本地词库，不依赖外部 API、不受调用额度限制）。

与 compliance.forbidden_terms 的分工：
  - compliance.forbidden_terms：项目自定义的高危词（少而精，带语境豁免）
  - 本模块：通用能力补充 —— 广告法绝对化用语、虚假承诺、引流联系方式、
    平台专属风险词，并支持**谐音变体与跳字**检测（"薇信""最 好""V*X"）。

设计要点：
  1. 本地词库，离线可跑，不上传正文（商业文案不必外发第三方接口）；
  2. 分级：block=广告法硬性违规（应改掉）；warn=平台风险（可能限流/降权）；
  3. 弹性匹配：词中间允许插入空格/标点，用来抓"最 好""最-佳"这类跳字规避；
  4. 否定语境豁免：「不是首选」「并非万能」不构成宣传，不判违规。

用法：
    from src import sensitive
    res = sensitive.scan(text)                 # 全量扫描
    res = sensitive.scan(text, platform="xiaohongshu")
    sensitive.report(res)                      # 人类可读报告
"""
import re

# ---------------------------------------------------------------- 分级与词库
BLOCK = "block"   # 广告法硬性违规：建议必改
WARN = "warn"     # 平台风险：可能限流/降权/进人工复审

# (词, 分级, 类别, 替换建议)
# 类别：absolute=绝对化用语 / promise=虚假承诺 / contact=引流联系方式 / platform=平台专属
_WORDS = [
    # ---------- 绝对化用语（《广告法》第九条及执法口径） ----------
    ("最好", BLOCK, "absolute", "更好 / 更耐用"),
    ("最佳", BLOCK, "absolute", "更优 / 更合适"),
    ("最优", BLOCK, "absolute", "更优"),
    ("最便宜", BLOCK, "absolute", "更实惠 / 价格更实在"),
    ("最低价", BLOCK, "absolute", "价格更实在"),
    ("最省", BLOCK, "absolute", "更省"),
    ("最全", BLOCK, "absolute", "覆盖较全"),
    ("最大", BLOCK, "absolute", "规模较大"),
    ("最强", BLOCK, "absolute", "表现更稳"),
    ("最高级", BLOCK, "absolute", "配置较高"),
    ("最先进", BLOCK, "absolute", "工艺较成熟"),
    ("最专业", BLOCK, "absolute", "更专注"),
    ("最权威", BLOCK, "absolute", "更具参考性"),
    ("最耐用", BLOCK, "absolute", "更耐用"),
    ("最安全", BLOCK, "absolute", "安全性更好"),
    ("最环保", BLOCK, "absolute", "更环保"),
    ("最舒适", BLOCK, "absolute", "更舒适"),
    ("最新", WARN, "absolute", "近期 / 新一代（「最新」争议较小但仍建议慎用）"),
    ("最先", WARN, "absolute", "较早 / 率先"),
    ("独一无二", BLOCK, "absolute", "少见 / 差异化"),
    ("绝无仅有", BLOCK, "absolute", "比较少见"),
    ("史无前例", BLOCK, "absolute", "此前少见"),
    ("前无古人", BLOCK, "absolute", "此前少见"),
    ("万能", BLOCK, "absolute", "适用场景广"),
    ("包治", BLOCK, "absolute", "适用多种情况"),
    ("国家级", BLOCK, "absolute", "（需提供认定文件，否则删除）"),
    ("世界级", BLOCK, "absolute", "（需提供认定文件，否则删除）"),
    ("全球领先", BLOCK, "absolute", "处于前列"),
    ("遥遥领先", BLOCK, "absolute", "保持优势"),
    ("填补空白", BLOCK, "absolute", "此前较少见"),
    ("销量第一", BLOCK, "absolute", "销量靠前（需可举证）"),
    ("行业第一", BLOCK, "absolute", "行业内较靠前"),
    ("中国第一", BLOCK, "absolute", "国内较靠前"),
    ("全网最低", BLOCK, "absolute", "价格更实在"),
    ("绝对", WARN, "absolute", "相对 / 较为"),
    ("百分百", WARN, "absolute", "绝大多数 / 全程"),
    ("永久", WARN, "absolute", "长期"),
    ("永远", WARN, "absolute", "长期"),
    ("首个", WARN, "absolute", "较早 / 率先"),
    ("独家", WARN, "absolute", "自有 / 本厂"),
    ("极致", WARN, "absolute", "更安静 / 更严（「极致静音」这类搭配属真风险）"),
    ("顶级", BLOCK, "absolute", "高端 / 高配"),
    ("首选", WARN, "absolute", "优先考虑 / 常见选择"),

    # ---------- 虚假承诺 / 无法举证的保证 ----------
    ("零风险", BLOCK, "promise", "风险较低"),
    ("无风险", BLOCK, "promise", "风险较低"),
    ("包过", BLOCK, "promise", "通过率较高"),
    ("保证通过", BLOCK, "promise", "通过率较高"),
    ("稳赚", BLOCK, "promise", "收益更稳（需说明前提）"),
    ("根治", BLOCK, "promise", "有效缓解"),
    ("无副作用", BLOCK, "promise", "未见明显副作用"),
    ("终身免费", WARN, "promise", "长期免费（需注明范围与条件）"),
    ("永不", WARN, "promise", "长期不 / 极少"),

    # ---------- 引流 / 联系方式（各平台普遍限流或判营销） ----------
    ("微信", WARN, "contact", "平台内私信 / 主页简介（站外引流易限流）"),
    ("加我", WARN, "contact", "通过平台私信联系"),
    ("加好友", WARN, "contact", "通过平台私信联系"),
    ("私聊", WARN, "contact", "平台内沟通"),
    ("私信我", WARN, "contact", "平台内沟通"),
    ("扫码", WARN, "contact", "（二维码多数平台判违规引流）"),
    ("二维码", WARN, "contact", "（二维码多数平台判违规引流）"),

    # ---------- 平台专属风险 ----------
    ("转发抽奖", WARN, "platform", "（诱导分享，多数平台禁止）"),
    ("点赞关注", WARN, "platform", "（诱导互动，小红书/抖音会降权）"),
    ("点赞收藏", WARN, "platform", "（诱导互动，小红书会降权）"),
    ("加微信", BLOCK, "contact", "（站外引流，小红书/抖音直接限流）"),
]

# 谐音 / 变形映射：变体 -> 标准词。检测时按标准词的类别与建议处理，
# 报告中会标注「命中变体」，便于定位。
_ALIAS = {
    # 注：不收「威信」——它是合法常用词（树立威信），且会从「权威信号」里跨词误匹配
    "薇信": "微信", "徽信": "微信", "微欣": "微信", "微️信": "微信",
    "vx": "微信", "wx": "微信", "v信": "微信", "＋v": "微信", "+v": "微信",
    "＋V": "微信", "+V": "微信", "v:x": "微信", "weixin": "微信",
    # 注：不收单字「薇」——范围过宽，会误伤人名/品牌名
    "扣扣": "QQ", "qq号": "QQ", "q号": "QQ",
    "加v": "加微信", "加V": "加微信",
    "百分百": "百分百",
}
# 单独处理：QQ 号 / 手机号 / 座机号（正则命中即判引流）
_PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d[\s\-]?\d{4}[\s\-]?\d{4}(?!\d)")
_QQ_RE = re.compile(r"(?:QQ|qq|Q群|q群)[\s:：]*\d{5,}")
# 跳字规避：删除词中的分隔后再匹配（"最 好" / "最-佳" / "最*好"）
_SEP_RE = re.compile(r"[\s\-\*\.·、_/|\\~～]+")

# 否定语境：极限词被否定时不构成宣传。
# 近邻版（"不是首选"）与短距版（"不是找最便宜的"）各一条，中间最多隔 4 个字。
_NEG_TEMPLATE = (r"(?:不是|并非|而非|不算|不叫|谈不上|绝不是|绝不会|不宜|"
                 r"未必是|未必|远不是|远非|并不|没有|无|非|避免|别|不要|拒绝)\s*%s")
_NEG_NEAR_TEMPLATE = (r"(?:不是|并非|而非|不算|绝不是|未必|并不|不等于|不在于|别|不要)"
                      r"[^。；;\n]{0,4}%s")

# 绝对化词的「非宣传用法」豁免：
# 广告法第九条针对的是**对自家商品/服务的绝对化宣传**，下面这些是描述性、建议性、
# 澄清性用法，不属于宣传，不应判违规。实测误报：
#   "工程单和家装单最大的区别在落地"   —— 描述差异程度
#   "问工厂要案例，最好是本地的"       —— 消费建议（最好选/最好是）
#   "判断一家厂专不专业最省成本的方式" —— 描述性搭配（最省成本/最省事）
_EXEMPT = {
    "最好": re.compile(r"最好(?:是|选|能|一|先|只|就|去|把|找|用|让|看|问|挑|留|在|从|也|还|再)"),
    "最大": re.compile(r"最大(?:的)?(?:区别|差别|差异|不同|问题|难点|挑战|风险|变量|变化|"
                       r"程度|限度|可能|损失|隐患|原因|因素|短板|价值|意义|感受|困扰|"
                       r"误区|代价|不确定|痛点|变数)"),
    "最省": re.compile(r"最省(?:成本|事|心|力|时间|麻烦)"),
    "最便宜": re.compile(r"最便宜(?:的)?(?:门|价格|工厂|厂家)?(?:未必|不一定|不等于)"),
    "最低价": re.compile(r"最低价(?:未必|不一定|不等于)"),
    "最强": re.compile(r"最强(?:的)?(?:对比|反差|差异)"),
    "最新": re.compile(r"最新(?:的)?(?:消息|动态|情况|进展|通知|政策|标准|规范)"),
    # 比较句/描述句里的「永远」「最先」不是宣传承诺
    "永远": re.compile(r"永远(?:比|不如|没有|不会|都|也|在|的)"),
    "最先": re.compile(r"最先(?:问|遇到|想到|接触|考虑|注意|发现|要|面对|碰到|出现|需要)"),
}

# 澄清/纠偏语境：「误区二：工厂直供就是最低价」「别以为…最好」——
# 整句在否定这个说法，不构成宣传。窗口取命中位置前 40 字。
_CLARIFY_RE = re.compile(r"(?:误区|谣言|传言|误解|别以为|不要以为|错误认知|常见错误|"
                         r"很多人以为|有一种说法|听说)")


def _neg_mask(text: str, word: str) -> str:
    """把否定用法整段抹掉，剩下的命中才算违规。"""
    out = re.sub(_NEG_TEMPLATE % re.escape(word),
                 lambda m: "＊" * len(m.group(0)), text)
    out = re.sub(_NEG_NEAR_TEMPLATE % re.escape(word),
                 lambda m: "＊" * len(m.group(0)), out)
    return out


def _exempt_mask(text: str, word: str) -> str:
    """抹掉「描述性/建议性」豁免搭配。"""
    ex = _EXEMPT.get(word)
    if not ex:
        return text
    return ex.sub(lambda m: "＊" * len(m.group(0)), text)


def _in_clarify_context(text: str, pos: int, window: int = 40) -> bool:
    """命中位置前方是否处于「澄清/纠偏」语境。"""
    head = text[max(0, pos - window):pos]
    return bool(_CLARIFY_RE.search(head))


def _elastic_find(text: str, word: str):
    """弹性匹配：允许词中插入空格/标点（跳字规避）。返回首个命中位置，未命中返回 -1。"""
    if word in text:
        return text.index(word)
    # 构造弹性正则：词中每个字符间允许分隔符
    pat = r"[\s\-\*\.·、_/|\\~～]*".join(re.escape(c) for c in word)
    m = re.search(pat, text)
    return m.start() if m else -1


def scan(text: str, platform: str = "", exclude: list = None) -> list:
    """扫描正文，返回命中列表。

    :param platform: 平台 id（xiaohongshu/zhihu/baijiahao/...），用于平台专属词过滤
    :param exclude:  需要跳过的词（通常传 compliance.forbidden_terms，避免重复计分）
    :return: [{"term","level","category","suggestion","pos","variant"}]
    """
    text = text or ""
    if not text:
        return []
    exclude = set(exclude or [])
    # 归一化副本：全角/大小写/常见变体统一，用于变体检测
    lowered = text.lower()
    hits = []
    seen = set()

    def add(term, level, cat, sug, pos, variant=""):
        key = (term, variant, pos // 20)   # 相邻 20 字内同一词只报一次
        if key in seen:
            return
        seen.add(key)
        hits.append({"term": term, "level": level, "category": cat,
                     "suggestion": sug, "pos": pos, "variant": variant})

    # 1) 主词库
    for word, level, cat, sug in _WORDS:
        if word in exclude:
            continue
        if cat == "platform" and platform and platform not in ("xiaohongshu", "douyin", "kuaishou"):
            continue
        masked = _exempt_mask(_neg_mask(text, word), word)
        pos = _elastic_find(masked, word)
        if pos < 0:
            continue
        # 澄清/纠偏语境（"误区二：…就是最低价"）整个说法是在被否定，不判违规
        if _in_clarify_context(text, pos):
            continue
        add(word, level, cat, sug, pos)

    # 2) 谐音变体 -> 映射回标准词
    std_map = {w: (lv, ct, sg) for w, lv, ct, sg in _WORDS}
    for variant, std in _ALIAS.items():
        if std in exclude:
            continue
        if variant not in lowered:
            continue
        lv, ct, sg = std_map.get(std, (WARN, "contact", "改用平台内沟通"))
        pos = lowered.index(variant)
        add(std, lv, ct, sg, pos, variant=variant)

    # 3) 联系方式正则（手机号 / QQ 群）
    for m in _PHONE_RE.finditer(text):
        add("手机号", WARN, "contact", "删除或用平台内联系方式", m.start(), m.group(0))
    for m in _QQ_RE.finditer(lowered):
        add("QQ号", WARN, "contact", "删除或用平台内联系方式", m.start(), m.group(0))

    hits.sort(key=lambda x: (x["level"] != BLOCK, x["pos"]))
    return hits


def worst_level(hits: list) -> str:
    """命中的最高风险等级：block > warn > pass"""
    if any(h["level"] == BLOCK for h in hits):
        return BLOCK
    if hits:
        return WARN
    return "pass"


def report(hits: list, limit: int = 20) -> str:
    """人类可读的预检报告（供 CLI / 看板使用）。"""
    if not hits:
        return "  未命中敏感词"
    out = []
    for h in hits[:limit]:
        v = f"（变体：{h['variant']}）" if h.get("variant") else ""
        out.append(f"  [{h['level'].upper():5}] {h['term']}{v} @{h['pos']}字 → 建议：{h['suggestion']}")
    if len(hits) > limit:
        out.append(f"  ... 另有 {len(hits)-limit} 处")
    return "\n".join(out)
