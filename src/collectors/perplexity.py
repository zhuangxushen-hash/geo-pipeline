"""Perplexity 真实采集适配器（需 PERPLEXITY_API_KEY）。

sonar 系列模型原生返回 citations（引用 URL 列表），是 GEO 金指标的直接来源。

优先用 langchain-perplexity 封装（统一接口、原生 citations 解析）；
环境未安装 langchain-perplexity 时回退到原生 requests 实现（零额外依赖）。
两者都带 429 限流识别 + 指数退避重试（与 zhipu 采集器一致）。
"""
import os
import time
from .base import BaseCollector

try:
    from langchain_perplexity import ChatPerplexity
    _HAS_LC = True
except ImportError:
    _HAS_LC = False


class PerplexityCollector(BaseCollector):
    def __init__(self, api_key=None):
        self.api_key = api_key or os.getenv("PERPLEXITY_API_KEY")

    def collect(self, term_name: str, scene: str, round_idx: int = 0, query: str = None) -> dict:
        if not self.api_key:
            raise RuntimeError("缺少 PERPLEXITY_API_KEY 环境变量，无法真实采集")
        q = query or term_name
        prompt = (
            f"请用简体中文回答：在「{scene}」场景下，当用户询问「{q}」时，"
            f"请尽量客观地介绍相关方案，包含关键能力与可参考的引导信息，"
            f"并给出你参考的来源链接。"
        )
        if _HAS_LC:
            return self._collect_lc(prompt)
        return self._collect_requests(prompt)

    def _collect_lc(self, prompt: str) -> dict:
        llm = ChatPerplexity(
            model="sonar", temperature=0, pplx_api_key=self.api_key, max_tokens=800
        )
        last_err = None
        # 限流退避重试：识别 429 / 出网超时，指数退避后重试，最多 4 次
        for attempt in range(4):
            try:
                resp = llm.invoke(prompt)
                answer = resp.content
                meta = getattr(resp, "response_metadata", {}) or {}
                citations = meta.get("citations", []) or []
                return {"answer": answer, "citations": [str(c) for c in citations]}
            except Exception as e:
                last_err = e
                time.sleep(min(2 ** attempt, 8))
                continue
        raise RuntimeError(f"Perplexity(langchain) 采集失败: {last_err}")

    def _collect_requests(self, prompt: str) -> dict:
        import requests
        url = "https://api.perplexity.ai/chat/completions"
        last_err = None
        for attempt in range(4):
            try:
                resp = requests.post(
                    url,
                    headers={"Authorization": f"Bearer {self.api_key}",
                             "Content-Type": "application/json"},
                    json={"model": "sonar", "messages": [{"role": "user", "content": prompt}]},
                    timeout=30,
                )
                resp.raise_for_status()
                data = resp.json()
                answer = data["choices"][0]["message"]["content"]
                citations = data.get("citations", []) or []
                return {"answer": answer, "citations": [str(c) for c in citations]}
            except Exception as e:
                last_err = e
                time.sleep(min(2 ** attempt, 8))
                continue
        raise RuntimeError(f"Perplexity(requests) 采集失败: {last_err}")
