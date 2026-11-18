"""采集器抽象基类。"""
from abc import ABC, abstractmethod


class BaseCollector(ABC):
    @abstractmethod
    def collect(self, term_name: str, scene: str, round_idx: int = 0, query: str = None) -> dict:
        """返回 dict: {"answer": 回答原文, "citations": 引用 URL 列表}。

        query 为实际提问文本（由问法模板展开），缺省等于 term_name。
        citations 是 GEO 金指标——AI 是否把我们当信源引用。
        """
        raise NotImplementedError
