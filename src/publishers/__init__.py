"""发布适配器包。

现状说明（2026-09-17）：
  - `baijiahao`：官方开放 API，可程序化发布并拿到文章地址（唯一推荐自动化）；
  - 知乎 / 小红书：**没有官方发文 API**。知乎用户协议禁止自动化访问，
    小红书开放平台仅面向有资质的企业号。这两个平台请用「导出 + 人工投放」，
    或在看板待发布队列里回填真实链接。

新增适配器时请遵守：
  1. 默认 dry_run=True，显式 --apply 才真发；
  2. 凭据只从环境变量读取，绝不写入配置文件或数据库；
  3. 发布成功后调用 db.mark_queue_published(qid, url) 回填，让归因生效。
"""
from . import baijiahao, richtext  # noqa: F401

ADAPTERS = {"baijiahao": baijiahao}

__all__ = ["baijiahao", "richtext", "ADAPTERS"]
