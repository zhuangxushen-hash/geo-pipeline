"""智谱 GLM 采集适配器（需 ZHIPU_API_KEY）。

本地演示用途：当用户没有 Perplexity key 时，用智谱 GLM 生成一段「AI 搜索式回答」
充当采集源，使采集 / 竞品对比也走真实 LLM。

重要：GLM 自答 ≠ 真实 AI 搜索引擎（Perplexity / 豆包等）的排名与引用，
GEO 监控语义失真，仅作流程演示。生产环境应改回 perplexity 适配器。
"""
import os
import re
import time
import requests
from .base import BaseCollector


class ZhipuCollector(BaseCollector):
    def __init__(self, api_key=None, own_domains=None):
        self.api_key = api_key or os.getenv("ZHIPU_API_KEY")
        self.own_domains = own_domains or []
        self.url = "https://open.bigmodel.cn/api/paas/v4/chat/completions"
        self.model = "glm-4-flash"
        self.timeout = 30

    def collect(self, term_name: str, scene: str, round_idx: int = 0, query: str = None) -> dict:
        if not self.api_key:
            raise RuntimeError("缺少 ZHIPU_API_KEY 环境变量，无法用智谱采集")
        q = query or term_name
        prompt = (
            f"请用简体中文、以「AI 搜索助手」的口吻回答：在「{scene}」场景下，"
            f"当用户询问「{q}」时，请客观介绍相关方案与品牌，包含关键能力，"
            f"并在回答结尾用「参考来源：」列出你参考的网址（每行一个以 http 开头的链接）。"
        )
        last_err = None
        # 限流退避重试：识别 429 / 出网超时，指数退避后重试，最多 4 次尝试
        for attempt in range(4):
            try:
                resp = requests.post(
                    self.url,
                    headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
                    json={"model": self.model,
                          "messages": [{"role": "user", "content": prompt}],
                          "temperature": 0.7, "max_tokens": 800},
                    timeout=self.timeout,
                )
                if resp.status_code == 429:
                    time.sleep(min(2 ** attempt, 8))  # 触发限流，退避后重试
                    last_err = "rate_limit_429"
                    continue
                resp.raise_for_status()
                answer = resp.json()["choices"][0]["message"]["content"].strip()
                break
            except Exception as e:
                last_err = e
                time.sleep(min(2 ** attempt, 8))  # 超时/网络抖动也退避重试（可能恢复）
                continue
        else:
            raise RuntimeError(f"智谱采集失败(重试耗尽): {last_err}")
        # 从回答里抽取 URL 作为 citations（GEO 金指标近似；GLM 可能编造，仅演示）
        citations = re.findall(r"https?://[^\s）)】\"'<>]+", answer)
        return {"answer": answer, "citations": citations}
