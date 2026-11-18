"""数据模型（轻量 dataclass，便于在内存中暂存与传递）。"""
from dataclasses import dataclass, field
from typing import Optional


@dataclass
class Term:
    name: str
    type: str = "own"   # own | competitor
    scene: str = ""


@dataclass
class Snapshot:
    """某期次、某平台、某词的采集+打分结果。"""
    id: Optional[int] = None
    round_idx: int = 0
    platform: str = ""
    term: str = ""
    term_type: str = "own"
    answer: str = ""
    citations: str = ""          # JSON 字符串：AI 返回的引用 URL 列表
    mention: float = 0.0
    rank: int = 0
    sentiment: str = "中性"
    completeness: float = 0.0
    cta: float = 0.0
    domain_cited: float = 0.0    # 我方域名是否出现在引用/回答中（1=命中,0=未命中）
    entity_accuracy: float = 0.0  # 实体信息准确度：AI 说对了多少企业主体事实（全称/厂址/品类/属性）
    total: float = 0.0
    created_at: str = ""


@dataclass
class GapTask:
    """缺口任务：触发后进入生成/确认队列。"""
    id: Optional[int] = None
    term: str = ""
    platform: str = ""
    trigger: str = ""
    status: str = "pending"   # pending | approved | rejected | published
    created_at: str = ""


@dataclass
class ContentDraft:
    """生成的内容草稿（软文/视频脚本），经合规闸门后入确认队列。"""
    id: Optional[int] = None
    term: str = ""
    platform: str = ""
    kind: str = "soft_article"   # soft_article | video_script
    content: str = ""
    compliance_status: str = "pass"   # pass | warn | block
    compliance_issues: str = ""       # JSON 字符串：问题列表
    source: str = "mock"              # real(智谱等LLM) | mock(降级)
    status: str = "pending"           # pending | approved | rejected | published
    created_at: str = ""


@dataclass
class PublishLog:
    """已发布记录（M3 由 RPA 写入；演示模式由 pipeline 模拟写入）。"""
    id: Optional[int] = None
    term: str = ""
    platform: str = ""
    url: str = ""
    domain: str = ""
    created_at: str = ""


@dataclass
class Attribution:
    """闭环归因：某次发布是否被 AI 在后续期次当信源引用。"""
    id: Optional[int] = None
    term: str = ""
    platform: str = ""
    published_url: str = ""
    cited_back: int = 0     # 1=被引用回流, 0=未回流
    round_idx: int = 0
    created_at: str = ""
