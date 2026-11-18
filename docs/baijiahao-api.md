# 百家号官方 API 接入指南

> 适用项目：GEO Pipeline（程序化发布通道）

## 为什么只做百家号

| 平台 | 官方发文 API | 本项目做法 |
|---|---|---|
| **百家号** | ✅ 有开放接口 | **程序化发布 + 自动回填链接** |
| 知乎 | ❌ 无（用户协议 8.1 条禁止自动化访问） | 导出后人工投放 |
| 小红书 | ❌ 仅面向有 ICP 备案和行业资质的企业号 | 导出后人工投放 |
| 官网博客 | 自有站点，无限制 | 自有流程 |

百家号值得单独做的第二个理由：**它是文心一言的第一信源**，而文心一言是你点名的目标 GEO 引擎之一。走官方 API 既合规又能自动拿到文章 URL，回填后立刻进入归因统计。

---

## 一、接口信息

来源：百家号开发者文档
<https://baijiahao.baidu.com/builder/author/openauth/openauthProtection>

```
POST https://baijiahao.baidu.com/builderinner/open/resource/article/publish
Content-Type: application/json
```

| 参数 | 必填 | 说明 |
|---|---|---|
| `app_id` | 是 | 作者帐号 ID |
| `app_token` | 是 | 授权密钥 |
| `title` | 是 | 标题，**8-40 个中英文字符** |
| `content` | 是 | 正文，**富文本 HTML**，≤20000 字符 |
| `origin_url` | 是 | 原文地址 |
| `cover_images` | 否 | 封面图 JSON，0-3 张，尺寸 ≥218×146 |
| `is_original` | 否 | 1=原创，0=非原创 |

返回：`{errno, errmsg, data}`，`errno=0` 为成功，`data` 里含 `article_id`。

**⚠ 三条官方限制，务必先看：**

1. **没有封面图的内容会进入草稿箱**，不会直接发布。想直接发布必须配 1-3 张图。
2. 相同文章**禁止重复提交**（有去重策略）。
3. 发布篇数受**账号每日可发文篇数**统一限制，且只有**审核通过状态**的账号能发。

---

## 二、获取 app_id / app_token

1. 登录百家号后台 <https://baijiahao.baidu.com/>
2. 进入账号**设置**相关页面，找「开发设置 / 内容同步 / 开发者」一类入口
   （后台改版频繁，菜单名可能不同；可在后台页面内搜索「开发者」或「API」）
3. 同意《开发者使用规范》后即可看到 `app_id` 与 `app_token`

> 若找不到入口，通常是账号尚未通过主体认证或未开通内容接口权限，
> 需先在「我的权益」里确认账号状态正常。

拿到后**不要写进配置文件**，用环境变量注入：

```bash
# Windows PowerShell
$env:BAIJIAHAO_APP_ID = "你的app_id"
$env:BAIJIAHAO_APP_TOKEN = "你的app_token"

# Linux / macOS / Git Bash
export BAIJIAHAO_APP_ID=你的app_id
export BAIJIAHAO_APP_TOKEN=你的app_token
```

---

## 三、origin_url 的正确用法（对 GEO 有额外价值）

`origin_url` 是接口必填的「原文地址」。官方说明：百家号**会对其他平台的推广信息进行屏蔽**。

推荐做法：**先在官网发一版，再拿官网真实文章地址作为 origin_url**。好处是：

- 满足接口要求，避免被判定为搬运内容
- 形成「官网原文 → 百家号」的引用链，给自家域名增加一个高质量外链
- 官网内容更容易被 AI 引擎抓取，与百家号形成双信源

在 `config.yaml` 里改：

```yaml
publish:
  baijiahao:
    origin_url: "https://www.yunqi-doors.example.com/"
    cover_images: []        # 填 1-3 张 http(s) 图片地址才会直接发布
    title_suffix: "｜滨海云栖木门源头工厂"
    is_original: 1
```

---

## 四、使用命令

```bash
# 1) 预检：不发起任何写请求，只看能不能发 + 正文 HTML 预览
python run.py publish --to baijiahao

# 2) 只预检某几篇
python run.py publish --to baijiahao --queue-id 197 --queue-id 201

# 3) 确认无误后真实发布（会自动回填链接、写入 publish_log、重算归因）
python run.py publish --to baijiahao --apply

# 4) 小批量试水
python run.py publish --to baijiahao --limit 3 --apply
```

**默认不加 `--apply` 就是 dry-run**，只做校验和预览，绝不真发。这是刻意的：
防止手滑把 28 篇一次性推上去。

---

## 五、发布前敏感词预检（独立于百家号，所有平台通用）

```bash
python run.py precheck                       # 全量扫描
python run.py precheck --platform xiaohongshu  # 只扫某个平台
python run.py precheck --topic 滨海定制木门价格   # 只扫某个场景
```

本地词库（`src/sensitive.py`），离线可跑、不上传正文，覆盖：

- **广告法绝对化用语**：最好 / 最大 / 顶级 / 遥遥领先 / 独一无二 …
- **虚假承诺**：零风险 / 包过 / 根治 / 终身免费 …
- **引流联系方式**：微信（含薇信、VX、v:x 等变体）、手机号、QQ 群、二维码
- **平台专属风险**：诱导互动、诱导分享（小红书/抖音会降权）
- **跳字规避检测**：`最 好`、`最-佳` 这类插入分隔符也抓得到

分级：`block`=必改（广告法违规）／`warn`=风险（可能限流）。

### 词库的语境豁免（不是所有"最"都违规）

广告法管的是**对自家商品的绝对化宣传**，下面这些是正常表达，已做豁免：

| 用法 | 示例 | 判定 |
|---|---|---|
| 描述程度 | 「工程单和家装单**最大的区别**在落地」 | 放行 |
| 消费建议 | 「问工厂要案例，**最好是**本地的」 | 放行 |
| 描述搭配 | 「**最省成本**的方式」 | 放行 |
| 澄清纠偏 | 「**误区二**：工厂直供就是最低价」 | 放行 |
| 否定用法 | 「核心**不是找最便宜的**门」 | 放行 |
| **自夸宣传** | 「我们的门质量**最好**」 | **拦截** |

回归用例见 `test_sensitive.py`（23 项）。

---

## 六、风险提示

1. **别拿主品牌账号跑自动化**——百家号走的是官方 API，合规；但知乎/小红书
   若改用浏览器自动化（`social-auto-upload` 之类），属于与平台风控军备竞赛，
   被限流/封号的代价远大于省下的复制粘贴时间。
2. **封面图**：不配图 = 全部进草稿箱，还得人工去点发布。建议先准备 3-5 张
   工厂实拍/工地巡检图（≥218×146），放进 `cover_images`。
3. **去重**：改过再发同一篇会被拒（errno 220014 一类）。失败不会写发布记录，
   队列项保持 `queued`，可重试。
4. **密钥**：`app_token` 等同账号密码，一旦泄露他人可替你发文。别提交到 git、
   别写进配置。本项目只从环境变量读取。
