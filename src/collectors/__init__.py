"""采集适配器注册表。"""
from .base import BaseCollector
from .perplexity import PerplexityCollector
from .mock import MockCollector
from .zhipu import ZhipuCollector
from .domestic import DomesticCollector
from .browser import BrowserCollector

_REGISTRY = {
    "perplexity": PerplexityCollector,
    "mock": MockCollector,
    "zhipu": ZhipuCollector,
    "domestic": DomesticCollector,
    "browser": BrowserCollector,
}


def get_collector(platform_cfg, cfg=None):
    """根据平台配置返回采集器实例。"""
    import os
    adapter = platform_cfg.get("adapter", "mock")
    cls = _REGISTRY.get(adapter, MockCollector)
    if adapter in ("perplexity", "zhipu"):
        key_env = platform_cfg.get("api_key_env")
        return cls(os.getenv(key_env) if key_env else None)
    if adapter == "domestic":
        key_env = platform_cfg.get("api_key_env")
        return cls(
            api_key=os.getenv(key_env) if key_env else None,
            base_url=platform_cfg.get("base_url"),
            model=platform_cfg.get("model"),
        )
    if adapter == "browser":
        # 驱动 LLM 默认复用 cfg.llm（智谱等 OpenAI 兼容），可被平台级 driver_* 覆盖
        llm = (cfg or {}).get("llm", {}) or {}
        key_env = platform_cfg.get("driver_key_env") or llm.get("api_key_env")
        return cls(
            web_url=platform_cfg.get("web_url"),
            driver_key=os.getenv(key_env) if key_env else None,
            driver_base_url=platform_cfg.get("driver_base_url") or llm.get("base_url"),
            driver_model=platform_cfg.get("driver_model") or llm.get("model"),
        )
    if adapter == "mock":
        # Mock 需要知道「我方品牌名」，才能在回答里模拟「AI 提到/没提到我们」
        brand = ((cfg or {}).get("monitor", {}) or {}).get("brand", {}) or {}
        return cls(own_domains=(cfg or {}).get("own_domains", []),
                   brand_name=brand.get("name") or "")
    own = (cfg or {}).get("own_domains", [])
    return cls(own_domains=own)
