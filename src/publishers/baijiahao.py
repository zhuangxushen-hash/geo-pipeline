"""百家号「发布图文」官方 API 适配器。

为什么单独做百家号：
  - 它有**官方开放接口**，不需要浏览器自动化（知乎/小红书没有，逆向方案违反用户协议）；
  - 百家号是**文心一言的第一信源**，本项目 GEO 目标引擎之一，发布价值最高；
  - 官方接口能返回文章地址，可自动回填 publish_log 与归因。

接口（来源：百家号开发者文档 https://baijiahao.baidu.com/builder/author/openauth/openauthProtection）
  URL: https://baijiahao.baidu.com/builderinner/open/resource/article/publish
  参数: app_id(作者帐号ID) / app_token(授权密钥) / title(8-40字符) /
        content(富文本HTML, ≤20000字符) / origin_url(原文地址) /
        cover_images(json, 0-3张, ≥218*146) / is_original(1原创/0非原创)
  返回: {errno, errmsg, data}
  ⚠ 官方说明：没有封面图的内容将会**进入草稿**，不会直接发布。

安全约束：
  - 凭据只从环境变量 BAIJIAHAO_APP_ID / BAIJIAHAO_APP_TOKEN 读取，不落盘、不写配置；
  - dry_run 默认为 True —— 不显式 --apply 就只做预检和 payload 预览，绝不真发。
"""
import json
import os

import requests

from . import richtext

API_PUBLISH = "https://baijiahao.baidu.com/builderinner/open/resource/article/publish"
API_STATUS = "https://baijiahao.baidu.com/builderinner/open/resource/query/status"
ARTICLE_URL_TPL = "https://baijiahao.baidu.com/s?id={article_id}"

TITLE_MIN, TITLE_MAX = 8, 40
CONTENT_MAX = 20000


class BaijiahaoError(Exception):
    pass


def get_credentials() -> tuple:
    """从环境变量读取凭据。返回 (app_id, app_token)，缺失则为空串。"""
    return (os.environ.get("BAIJIAHAO_APP_ID", "").strip(),
            os.environ.get("BAIJIAHAO_APP_TOKEN", "").strip())


def extract_title(md: str, fallback: str = "") -> str:
    """从 Markdown 正文里提取标题：优先首个 #/## 标题，否则取首个非空行，再否则用 fallback。"""
    for line in (md or "").splitlines():
        s = line.strip()
        if not s:
            continue
        if s.startswith("#"):
            t = s.lstrip("#").strip()
            if t:
                return t
        # 非标题开头：正文以普通段落起手时，整段做标题通常过长，改用 fallback
        break
    return fallback or richtext.strip_md(md or "")[:TITLE_MAX]


def normalize_title(title: str, suffix: str = "",
                    tmin: int = TITLE_MIN, tmax: int = TITLE_MAX) -> str:
    """把标题规范到接口要求的 8-40 字区间。

    实测问题：部分场景名只有 7 字（如「云栖木门怎么样」），低于接口下限会直接被拒。
    处理：不足下限时补后缀（如「｜滨海云栖木门」），超过上限则截断。
    """
    t = (title or "").strip()
    if len(t) < tmin and suffix:
        t = f"{t}{suffix}"
    if len(t) > tmax:
        t = t[:tmax]
    return t


def validate(article: dict) -> list:
    """发布前校验。返回问题列表（空列表=通过）。level: error=不能发；warn=可发但有风险。"""
    issues = []
    title = article.get("title") or ""
    n = len(title)
    if n < TITLE_MIN:
        issues.append(("error", f"标题 {n} 字，少于 {TITLE_MIN} 字下限"))
    elif n > TITLE_MAX:
        issues.append(("error", f"标题 {n} 字，超过 {TITLE_MAX} 字上限"))
    if len(article.get("content") or "") > CONTENT_MAX:
        issues.append(("error", f"正文超 {CONTENT_MAX} 字上限"))
    if not (article.get("origin_url") or "").startswith(("http://", "https://")):
        issues.append(("error", "origin_url 缺失或不是 http(s) 地址（接口必填）"))
    covers = article.get("cover_images") or []
    if not covers:
        issues.append(("warn", "无封面图 —— 官方说明：这类内容会进入草稿箱，不会直接发布"))
    elif len(covers) > 3:
        issues.append(("error", f"封面图 {len(covers)} 张，超过 3 张上限"))
    for c in covers:
        if not str(c).startswith(("http://", "https://")):
            issues.append(("error", f"封面图地址需为 http(s)：{c}"))
    return issues


def build_payload(article: dict, app_id: str, app_token: str) -> dict:
    """组装接口请求体。content 必须是富文本 HTML。"""
    covers = article.get("cover_images") or []
    content = article.get("content") or ""
    # 已是 HTML（含 <p>/<h1> 等标签）就不再转换
    if "<p>" not in content and "<h1>" not in content and "<h2>" not in content:
        content = richtext.md_to_html(content)
    return {
        "app_id": app_id,
        "app_token": app_token,
        "title": article["title"],
        "content": content,
        "origin_url": article.get("origin_url") or "",
        "cover_images": json.dumps(covers, ensure_ascii=False) if covers else "",
        "is_original": int(article.get("is_original", 1)),
    }


def publish(article: dict, app_id: str = "", app_token: str = "",
            dry_run: bool = True, timeout: int = 20) -> dict:
    """发布一篇图文。

    :param dry_run: True 时只做校验 + 返回 payload，不发起网络请求（默认！）
    :return: {"ok", "dry_run", "errno", "errmsg", "article_id", "url", "payload", "issues"}
    """
    if not app_id or not app_token:
        app_id, app_token = get_credentials()
    issues = validate(article)
    payload = build_payload(article, app_id, app_token)
    result = {"ok": False, "dry_run": dry_run, "errno": None, "errmsg": "",
              "article_id": "", "url": "", "payload": payload, "issues": issues,
              "title": article.get("title", "")}

    errors = [m for lv, m in issues if lv == "error"]
    if errors:
        result["errmsg"] = "预检未通过：" + "；".join(errors)
        return result
    if not app_id or not app_token:
        result["errmsg"] = ("缺少凭据：请设置环境变量 BAIJIAHAO_APP_ID / BAIJIAHAO_APP_TOKEN"
                            "（不写入配置文件，避免泄露）")
        return result
    if dry_run:
        result["ok"] = True
        result["errmsg"] = "dry-run：预检通过，未真实提交"
        return result

    try:
        resp = requests.post(API_PUBLISH, json=payload, timeout=timeout)
        data = resp.json()
    except Exception as e:
        result["errmsg"] = f"请求失败：{e}"
        return result

    result["errno"] = data.get("errno")
    result["errmsg"] = data.get("errmsg", "")
    if data.get("errno") == 0:
        d = data.get("data") or {}
        if isinstance(d, list):
            d = d[0] if d else {}
        aid = str(d.get("article_id") or d.get("id") or "")
        result["article_id"] = aid
        result["url"] = d.get("url") or (ARTICLE_URL_TPL.format(article_id=aid) if aid else "")
        result["ok"] = True
    return result


def query_status(article_id: str, app_id: str = "", app_token: str = "",
                 timeout: int = 20) -> dict:
    """查询文章状态（素材异步处理可能失败/超时，用它定位问题）。"""
    if not app_id or not app_token:
        app_id, app_token = get_credentials()
    payload = {"app_id": app_id, "app_token": app_token, "article_id": article_id}
    try:
        resp = requests.post(API_STATUS, json=payload, timeout=timeout)
        return resp.json()
    except Exception as e:
        return {"errno": -1, "errmsg": f"请求失败：{e}"}
