"""国内大模型采集适配器（OpenAI 兼容接口，待命：填 key 即真采）。

对接豆包(火山方舟) / 元宝(混元) / Kimi(月之暗面) / 文心一言(千帆) / 通义千问( DashScope)
等国产模型。各厂商 base_url 与 model 在 config.yaml 的 platforms 里按平台填写。

注意：国产模型大多不返回原生 citations（与 Perplexity sonar 不同），
这里对回答文本做稀疏 URL 抽取作为近似 GEO 金指标；真实金指标仍以 Perplexity 为准。
"""
import os
import re
import time
import requests
from .base import BaseCollector


class DomesticCollector(BaseCollector):
    def __init__(self, api_key=None, base_url=None, model=None):
        self.api_key = api_key
        self.base_url = (base_url or "https://api.openai.com/v1").rstrip("/")
        self.model = model or "gpt-3.5-turbo"

    def collect(self, term_name: str, scene: str, round_idx: int = 0, query: str = None) -> dict:
        if not self.api_key:
            raise RuntimeError("缺少对应国产模型 API Key，domestic 适配器待命（填 key 即真采）")
        q = query or term_name
        prompt = (
            f"请用简体中文回答：在「{scene}」场景下，当用户询问「{q}」时，"
            f"请尽量客观地介绍相关方案，包含关键能力与可参考的引导信息，"
            f"并给出你参考的来源链接。"
        )
        url = f"{self.base_url}/chat/completions"
        last_err = None
        # 限流退避重试：识别 429 / 出网超时，指数退避后重试，最多 4 次
        for attempt in range(4):
            try:
                resp = requests.post(
                    url,
                    headers={"Authorization": f"Bearer {self.api_key}",
                             "Content-Type": "application/json"},
                    json={"model": self.model,
                          "messages": [{"role": "user", "content": prompt}],
                          "temperature": 0.7, "max_tokens": 800},
                    timeout=30,
                )
                resp.raise_for_status()
                data = resp.json()
                answer = data["choices"][0]["message"]["content"]
                # 国产模型稀疏引用近似：从回答里抽 URL
                citations = re.findall(r"https?://[^\s）)】\"'<>]+", answer)
                return {"answer": answer, "citations": citations}
            except Exception as e:
                last_err = e
                time.sleep(min(2 ** attempt, 8))
                continue
        raise RuntimeError(f"domestic 采集失败: {last_err}")
