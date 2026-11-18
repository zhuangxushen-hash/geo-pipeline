# GEO Pipeline

监控品牌在 AI 搜索（Perplexity / 豆包 / DeepSeek 等）中的可见性，自动定位内容缺口、生成软文草稿、做合规预检，并在人工发布后回收「是否被 AI 引用」的闭环数据。

> GEO（Generative Engine Optimization）= 让品牌在 AI 回答里被提及、被引用、被说对。
> 只看百度排名已经不够了——用户越来越多地直接问 AI，而这个回答里有没有你，是可以被量化和优化的。

## 它解决什么问题

传统 SEO 工具告诉你「关键词排第几」，但 AI 搜索的答案是一段自然语言：

- 它有没有提到你的品牌？
- 提到时排在第几位、说对了没有（地域、品类、企业属性）？
- 它引用了哪些来源，你的官网在不在里面？
- 哪些用户问法下你完全缺席？

本项目把这些问题变成可定时执行、可看趋势、可归因的流水线。

## 流水线

```
定时触发
  → 采集（多平台 × 场景问句，返回 answer + citations）
  → 打分（提及 / 位次 / 情感 / 完整性 / CTA / 实体准确度 / 域名被引）
  → 缺口（连续 N 期未提及、KPI 未达标）
  → 生成软文草稿（LLM 按品牌素材库 + 缺口词生成）
  → 合规闸门（极限词 / AI 标识 / EEAT 可信信号 / 敏感词）
  → 人工确认 → 待发布队列
  → 发布（仅百家号走官方 API，其余人工投放并回填链接）
  → 引用回流归因（发布内容是否被 AI 后续引用）
  → 趋势库 / 仪表盘
```

## 快速开始（零 API Key）

```bash
pip install -r requirements.txt
python run.py init
python run.py cycle --config config.demo.yaml
python run.py serve
```

打开 http://127.0.0.1:8000 查看仪表盘。

演示配置使用 Mock 采集器，回答是程序生成的虚构内容，只用于验证流程，**不代表真实 AI 搜索结果**。

## 接入真实数据

1. 复制 `.env.example` 为 `.env`，填入要使用的平台 Key（至少一个采集源 + 一个生成模型）。
2. 编辑 `config.yaml`：替换品牌、别名、竞品、场景问句、地域词表和自有域名。
3. 运行：

```bash
python run.py cycle --config config.yaml     # 采集 + 打分 + 触发缺口
python run.py drafts --config config.yaml    # 生成软文草稿
python run.py adapt --config config.yaml     # 按平台体裁改写
python run.py precheck                       # 发布前敏感词预检
python run.py serve                          # 仪表盘
```

## 命令

| 命令 | 作用 |
|------|------|
| `init` | 初始化 SQLite 数据库 |
| `cycle` | 跑一期采集与打分；`--mock` 强制使用 Mock 源 |
| `drafts` | 按缺口生成软文草稿，`--force` 覆盖重生成，`--topic` 指定场景 |
| `adapt` | 把主稿改写成各平台版本，`--platform` 指定平台 |
| `strip_labels` | 清理草稿中的「本文由 AI 生成」等声明 |
| `publish` | 查看 / 登记待发布队列；`--mark <id> --url <链接>` 回填真实链接 |
| `precheck` | 本地敏感词库预检，离线可跑 |
| `serve` | 启动仪表盘，`--port` 指定端口 |
| `extract_rules` | 从场景问句中提取 GEO 写作规则 |

## 评分维度

| 维度 | 权重 | 含义 |
|------|------|------|
| mention | 0.20 | 回答里是否提及我方品牌 |
| rank | 0.20 | 品牌在回答中的相对位次 |
| sentiment | 0.15 | 正面 / 中性 / 负面 |
| completeness | 0.10 | 回答信息量 |
| cta | 0.10 | 是否带引导动作 |
| entity_accuracy | 0.25 | 企业主体信息（地域/品类/属性）是否说对 |

权重、KPI、缺口触发阈值都在配置文件的 `scoring` / `kpi` 中调整。

## 配置说明

- `config.yaml`：真实采集配置（Perplexity / 豆包 / DeepSeek 等）。
- `config.demo.yaml`：零 Key 可跑的 Mock 演示配置。
- `platforms.yaml`：各平台体裁画像（字数、风格、结构、禁忌、署名要求），改写时使用。
- 品牌、竞品、城市、域名全部写在配置里，**不需要改代码**。

## 发布边界

- 仅百家号支持官方 API 发布，凭据走 `BAIJIAHAO_APP_ID` / `BAIJIAHAO_APP_TOKEN`。
- 知乎、小红书等平台没有合规的发文接口，本项目**不做逆向、不做 RPA、不做浏览器自动发帖**。
- 「审核通过」只是把稿子推进待发布队列；人工发布后回填真实链接，才计入归因。

## 项目结构

```
geo-pipeline/
  run.py                 CLI 入口
  config.yaml            主配置
  config.demo.yaml       演示配置
  platforms.yaml         平台体裁画像
  src/
    config.py            配置加载
    models.py            数据模型
    db.py                SQLite 存储
    pipeline.py          采集 → 打分 → 缺口主流程
    scorer.py            评分卡
    competitor.py        竞品同台识别
    gap.py               缺口判定
    attribution.py       引用回流归因
    compliance.py        合规闸门
    sensitive.py         敏感词库
    exporter.py          导出
    geo_rules.py         GEO 写作规则提取
    collectors/          采集适配器（perplexity / domestic / browser / mock / zhipu）
    generators/          软文生成与多平台改写
    publishers/          发布适配（百家号 / 富文本）
    dashboard/           FastAPI 仪表盘
```

## 说明

- 仓库内的品牌、城市、竞品、域名均为虚构示例（`example.com`），与真实企业无关。
- 采集行为请遵守各平台服务条款；本项目默认只读取公开回答，不绕过登录与付费墙。

## License

MIT
