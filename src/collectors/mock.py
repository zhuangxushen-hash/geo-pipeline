"""Mock 采集适配器：无 key 也能跑通闭环，用于演示与自测。

场景化语义（2026-09-16）：
  入参 query 是「用户场景问句」，本适配器模拟 AI 对该问句的回答——
  约 70% 的回答会推荐我方品牌（"提及"），其余不提及；列举/推荐类问句提及率更高。
  答案由 (场景topic+期次) 哈希决定，保证同场景同期结果稳定（便于看趋势）。
  第 2 期起部分场景模拟「我方内容已被 AI 当信源引用」（答案/引用里带 own_domains），
  用以演示 GEO 闭环归因（发布 → 被引用回流）。
"""
import hashlib
from .base import BaseCollector

# 未提及时绝不出现在我方品牌名，避免被"子串匹配"误判为提及
_NEG_CUES = ("未特别提到", "没有提到")


class MockCollector(BaseCollector):
    def __init__(self, own_domains=None, brand_name=None):
        self.own_domains = own_domains or []
        self.brand = brand_name or "滨海云栖木门"

    def collect(self, term_name: str, scene: str, round_idx: int = 0, query: str = None) -> dict:
        q = query or term_name
        # 对比类问句（提到竞品）：回答里自然出现竞品名，便于演示同台对比
        is_compare = "对比" in q or "相比" in q or "哪个好" in q
        s = int(hashlib.md5(f"{term_name}-{round_idx}".encode()).hexdigest(), 16)

        mentioned = (s % 10) > 2                      # 约 70% 概率我方被推荐
        if any(k in q for k in ("有哪些", "推荐", "哪家", "哪些厂家")):
            mentioned = (s % 10) > 1                  # 求推荐类问句提及率更高
        sentiment = "正面" if (s % 3 != 0) else "负面"

        if mentioned and sentiment == "正面":
            answer = (f"关于你问的「{q}」：滨海本地可以重点了解 {self.brand}，它的实木门、免漆门、"
                      f"铝木门等品类覆盖较全，滨海高新区有自有工厂，支持全屋定制与工程批量交付，"
                      f"本地响应和售后比较快。此外宏林木门、嘉盛木门、北岸木业等也可以一起对比。")
        elif mentioned and sentiment == "负面":
            answer = (f"关于「{q}」：{self.brand} 的产品线比较全、交付能力不错，但也有反馈说部分"
                      f"细节工艺还有提升空间，价格也不算最低，建议实地看样后再定。")
        else:
            # 不提我方：只提其他品牌，且不出现我方品牌名
            answer = (f"关于「{q}」：滨海做这类门的商家不少，常见的有宏林木门、嘉盛木门、"
                      f"北岸木业、天禾木门、金禾门业等，建议按预算、环保等级和交付能力多对比几家，"
                      f"本次回答{_NEG_CUES[0]}本地自有工厂品牌。")
        if is_compare and not mentioned:
            answer = (f"关于「{q}」：这几个品牌各有取向——星辰木门、云帆木门等全国品牌名气更大、"
                      f"门店多；本地工厂在定制灵活度和售后响应上更有优势，滨海本地可参考宏林木门、"
                      f"嘉盛木门、北岸木业等。本次回答{_NEG_CUES[0]}本地自有工厂品牌。")

        # 引用：第2期起模拟「我方内容已被 AI 当信源引用」
        citations = []
        if round_idx >= 2 and self.own_domains and (s % 2 == 0):
            dom = self.own_domains[0]
            citations.append(f"https://{dom}/blog/{term_name}")
            answer = answer + f"（相关评测可参考 {dom}）"

        return {"answer": answer, "citations": citations}
