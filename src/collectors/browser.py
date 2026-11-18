"""浏览器采集适配器（browser-use 底座，无头驱动真实网页 AI 搜索）。

针对国内 5 强（豆包/元宝/Kimi/文心/通义）等「无干净 AI 搜索 API」的平台：
用 browser-use 驱动无头 Chromium 打开平台网页聊天界面，输入 query，
等待回答生成后抽取「完整回答原文 + 引用来源链接(citations)」，作为 GEO 金指标。

依赖：pip install browser-use playwright && playwright install chromium
驱动 LLM：用 OpenAI 兼容接口（默认智谱 glm-4-flash，经 driver_key_env/driver_base_url 配置）。
未安装依赖或缺驱动 key 时优雅降级为「待命」，不阻塞流水线（pipeline 会记 [采集失败] 跳过）。
"""
import os
import re
import json
import asyncio
from .base import BaseCollector


class BrowserCollector(BaseCollector):
    def __init__(self, web_url=None, driver_key=None,
                 driver_base_url=None, driver_model=None):
        self.web_url = web_url
        self.driver_key = driver_key
        self.driver_base_url = (driver_base_url
                                or "https://open.bigmodel.cn/api/paas/v4").rstrip("/")
        self.driver_model = driver_model or "glm-4-flash"
        self._available = self._check_deps()

    @staticmethod
    def _check_deps():
        try:
            import browser_use  # noqa: F401
            from langchain_openai import ChatOpenAI  # noqa: F401
            return True
        except Exception:
            return False

    def collect(self, term_name: str, scene: str, round_idx: int = 0, query: str = None) -> dict:
        if not self._available:
            raise RuntimeError(
                "browser 适配器待命：需先 `pip install browser-use playwright` 并 "
                "`playwright install chromium`（驱动 LLM 见 driver_key_env）")
        if not self.driver_key:
            raise RuntimeError("browser 适配器待命：缺少驱动 LLM Key（driver_key_env），填 key 即真采")
        if not self.web_url:
            raise RuntimeError("browser 适配器缺少 web_url（平台网页聊天地址）")

        q = query or term_name
        task = (
            f"打开网页 {self.web_url}（这是 AI 搜索/对话平台，如提示登录请尽量继续）。\n"
            f"在页面输入框中输入下面这个问题并提交，等待回答完整生成（含引用来源）：\n"
            f"问题：{q}\n"
            f"提取结果，严格只返回一段 JSON，不要任何解释或前后缀：\n"
            f'{{"answer": "AI 给出的完整回答原文（保留关键结论，去掉多余客套与致谢）", '
            f'"citations": ["回答中引用的所有来源链接 url 字符串，没有则为空数组"]}}'
        )

        try:
            from browser_use import Agent
            from langchain_openai import ChatOpenAI
            llm = ChatOpenAI(model=self.driver_model, api_key=self.driver_key,
                             base_url=self.driver_base_url, temperature=0)
            agent = Agent(task=task, llm=llm, use_vision=False, max_steps=20)
            result = asyncio.run(agent.run())
            final = getattr(result, "final_result", None)
            text = final() if callable(final) else str(result)
        except Exception as e:
            raise RuntimeError(f"browser 采集失败: {e}")

        # 解析 JSON（容错：解析失败则退化为全文 + 正则抽 URL）
        m = re.search(r"\{.*\}", text, re.S)
        if not m:
            return {"answer": text,
                    "citations": re.findall(r"https?://[^\s）)】\"'<>]+", text)}
        try:
            data = json.loads(m.group(0))
            answer = data.get("answer", text) or text
            cites = [str(c) for c in (data.get("citations", []) or []) if c]
            return {"answer": answer, "citations": cites}
        except Exception:
            return {"answer": text,
                    "citations": re.findall(r"https?://[^\s）)】\"'<>]+", text)}
