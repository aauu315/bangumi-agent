# Bangumi 网站能力调查与覆盖矩阵（S8-01 交付物）

调查日期：2026-11-30（初步探查始于 2026-11-05）。
调查依据：
- 本地公开 API 快照 `work/bangumi-v0.yaml`（55 个 `v0` 接口，另加旧版 `GET /calendar` 共 56 个，现已接入高频 25 + 中频 19 = 44 个接口，对应 36 个 MCP 工具；详见 [v0-api-coverage.md](v0-api-coverage.md)）。
- 本地私有 API 快照 `work/bangumi-p1-openapi.json`（版本 `2026-10-31-9eea81e`，共 **165 条路径 / 216 个 HTTP 操作**，对应新网站 `https://next.bgm.tv/p1`）。

本文件对照成熟 Bangumi 客户端所需的全站能力，逐块列出**接入方式 / 是否需要登录 / 读还是写 / 是否需要 Turnstile / 风险 / 结论状态**，并映射到 2026-11-30 拍板后的任务卡。

---

## 一、总览与技术边界

### 1.1 认证与会话机制结论
- **公开 `v0`（`api.bgm.tv`）**：使用个人 Access Token（`Authorization: Bearer ...`），部分只读接口无需 Token。
- **内部 `/p1`（`next.bgm.tv/p1`）**：OpenAPI 中 204 个受保护接口同时声明 `CookiesSession` 与 `HTTPBearer`；官方注解说明可在登录 demo 后创建个人令牌。2026-11-05 实测证明个人 Access Token 可直接调用 `/p1/me`（文档仅标 Cookie 但实测 Bearer 返回 200 且与 `/v0/me` 同账号）、`/p1/collections/subjects`、`/p1/notify`、`/p1/timeline`、`/p1/friendlist`，公开社区内容多数可匿名 `GET` 200。**因此第 1～3 块均无需读取浏览器 Cookie，可直接复用本机 `.secrets/bangumi-token.txt`。**
- **人机验证分界线**：`/p1` 中共 **15 个新建公开发布接口**（另加 `POST /p1/login` 与 `GET /p1/turnstile`）强制要求 Cloudflare Turnstile 人机验证及 `allowedRedirectUris` 白名单回调；**其余全部 `/p1` 只读接口及通知、点赞、好友、绝交、隐私、举报、本人已发内容编辑删除、目录删除均无 Turnstile 限制。**

### 1.2 工程与安全隔离约定
1. **独立客户端隔离**：`/p1` 属官方无兼容性保证的内部接口，全部封装在独立模块 `src/bangumi_agent/private_client.py`（禁止读取 Cookie、禁止重定向、禁止泄露 Token），不污染 `api_client.py` / `account_client.py`。
2. **提示注入防线**：所有返回第三方/外部自由文本（短评、长评、吐槽、话题楼层、日志正文、时间线、通知、他人收藏评价）的只读工具，必须纳入 `src/bangumi_agent/approval_mode.py` 的外部不可信内容列表；在信任模式下读取过外部内容后，本轮任何写操作自动降级回人工确认。
3. **写操作安全闭环**：第 1 块与第 3 块全部写操作均走「本地 SQLite 预览草稿 → 客户端弹窗确认（或本地显式开启的信任模式 + 防注入降级）→ 执行 → 读回/状态留痕」闭环，独立 Agent `AGENT_TOOLS` 只暴露只读与预览工具。

### 1.3 六大块结论汇总

| 区块 | 范围摘要 | 结论状态 | 对应任务卡 |
|---|---|---|---|
| **第 1 块** | 公开 `v0` 尾项补齐（书籍话/卷进度修改、指定用户五类条目收藏查询） | **确定要做** | `S8-04`（`ready`） |
| **第 2 块** | `/p1` 全站社区与深度评价只读 MCP 工具集 | **确定要做** | `S8-05`、`S8-06` |
| **第 3 块** | `/p1` 免 Turnstile 个人社交、通知与自管写入 MCP 工具集 | **确定要做** | `S8-07`、`S8-08` |
| **第 4 块** | `/p1` 需 Cloudflare Turnstile 与官方白名单的 15 个新建发布接口 | **`tbd`（待确定）** | `S8-02`、`S8-03` |
| **第 5 块** | Wiki 维基历史查看、词条/章节编辑与多版本封面投票 | **`tbd`（待确定）** | `S8-09` |
| **第 6 块** | 官网未开放 API 项（站内私信 PM、全文搜帖）及客户端本地增强扩展 | **`tbd`（待确定）** | `S8-10` |

---

## 二、分块能力覆盖矩阵

### 第 1 块：公开 `v0` 尾项补齐（确定要做 → `S8-04`）

此前 [v0-api-coverage.md](v0-api-coverage.md) 已接完高频 25 + 中频 19 共 44 个接口，但存在以下 2 处局部能力缺口：

| 能力项 | 接入方式（接口路径与方法） | 是否需要登录 | 读/写 | Turnstile | 风险与限制 | 结论状态 |
|---|---|---|---|---|---|---|
| **1.1 书籍条目话数/卷数进度修改** | `POST /v0/users/-/collections/{subject_id}`（`UserSubjectCollectionModifyPayload` 的 `ep_status`、`vol_status`，复用 `subject_collection.py`） | 是（Bearer Token，`write:collection`） | 写 | 否 | `v0.yaml` 明确规定仅可用于书籍条目（`type == 1`），用于动画等剧集会产生异常效果；预览层必须校验条目标类型、未传字段不覆盖并做写后读回核对 | **确定要做**（`S8-04`） |
| **1.2 指定用户五类条目收藏列表与单条目收藏评价** | `GET /v0/users/{username}/collections`（支持 `subject_type` 1/2/3/4/6/全部、`type` 1~5、`limit`/`offset`）、`GET /v0/users/{username}/collections/{subject_id}` | 否（`OptionalHTTPBearer`；有 Token 时可看有权限的私有收藏，查他人仅见公开收藏，私有/未收藏返回 404） | 读 | 否 | 返回含用户短评与标签等外部自由文本，必须纳入 `approval_mode.py` 污点列表；不与绑定本人的 `get_my_collections` 混用 | **确定要做**（`S8-04`） |

---

### 第 2 块：`/p1` 全站社区与深度评价只读 MCP 工具集（确定要做 → `S8-05`、`S8-06`）

统一接入 `https://next.bgm.tv/p1`（`private_client.py`）；多数公开内容可匿名访问，带个人视角参数（如 `my_group`、`joined`、好友动态）需 Bearer Token；全部工具均为只读、无 Turnstile，且凡包含第三方自由文本者均列入 `approval_mode.py` 污点列表。

| 能力项 | 接入方式（`/p1` 接口路径与方法） | 是否需要登录 | 读/写 | Turnstile | 风险与限制 | 结论状态 |
|---|---|---|---|---|---|---|
| **2.1 超展开聚合流** | `GET /p1/rakuen/topics`（`type`: `all`/`group`/`my_group`/`subject`/`episode`/`character`/`person`，`limit`） | 否（`type=my_group` 需 Bearer Token，未登录返回空） | 读 | 否 | 私有接口无兼容保证；聚合多类标题与作者名，需加防注入污点 | **确定要做**（`S8-05`） |
| **2.2 单集章节吐槽楼** | `GET /p1/episodes/{episodeID}/comments`（可辅以 `GET /p1/episodes/{episodeID}`） | 否（可选 Bearer） | 读 | 否 | **无后端分页参数**，热门单集可能返回海量主楼+子回复树；工具层必须截断/分窗返回，防上下文溢出与提示注入 | **确定要做**（`S8-05`） |
| **2.3 条目吐槽箱短评** | `GET /p1/subjects/{subjectID}/comments`（支持 `type`、`limit`、`offset`） | 否（可选 Bearer） | 读 | 否 | 含用户短评自由文本，须分页限长并加防注入污点 | **确定要做**（`S8-05`） |
| **2.4 条目长评日志列表** | `GET /p1/subjects/{subjectID}/reviews`（`limit`、`offset`，含长评摘要与 `entry.id`；全文再调 `/p1/blogs/{entryID}`） | 否（可选 Bearer） | 读 | 否 | 含长评标题/摘要外部文本，须加防注入污点 | **确定要做**（`S8-05`） |
| **2.5 条目讨论版与帖子楼层详情** | `GET /p1/subjects/{subjectID}/topics`、`GET /p1/subjects/-/topics`、`GET /p1/subjects/-/topics/{topicID}`、`GET /p1/subjects/-/posts/{postID}` | 否（可选 Bearer） | 读 | 否 | 帖子正文含 BBCode 与多层回复，须做楼层窗口/正文长度上限与防注入污点 | **确定要做**（`S8-05`） |
| **2.6 条目评分分布、相似推荐与关联目录（含首页聚合）** | `GET /p1/subjects/{subjectID}`（`rating.count` 1~10 分人数分布）、`GET /p1/subjects/{subjectID}/home`、`GET /p1/subjects/{subjectID}/recs`、`GET /p1/subjects/{subjectID}/indexes`、`GET /p1/subjects/{subjectID}/collects` | 否（可选 Bearer，登录后 `/home` 附带本人收藏状态） | 读 | 否 | **OpenAPI 核实**：`SubjectRating` 仅含 `rank`/`count`/`score`/`total`，当前未暴露 VIB 评分字段，工具如实返回 1~10 分分布不臆造 VIB；`/home` 返回体积大，须按需裁剪区块 | **确定要做**（`S8-05`） |
| **2.7 小组浏览、成员、话题与帖子全文** | `GET /p1/groups`、`GET /p1/groups/{groupName}`、`GET /p1/groups/{groupName}/members`、`GET /p1/groups/{groupName}/topics`、`GET /p1/groups/-/topics`、`GET /p1/groups/-/topics/{topicID}`、`GET /p1/groups/-/posts/{postID}`、`GET /p1/users/{username}/groups` | 否（`mode=joined`/`managed`/`created`/`replied` 需 Bearer Token） | 读 | 否 | 私密/不可访问小组受 `accessible` 控制；话题全文与楼层含 BBCode，须限页、限楼层、加污点 | **确定要做**（`S8-06`） |
| **2.8 频道与用户日志及全文/评论** | `GET /p1/channels/{type}/blogs`、`GET /p1/users/{username}/blogs`、`GET /p1/blogs/{entryID}`、`GET /p1/blogs/{entryID}/comments`、`GET /p1/blogs/{entryID}/photos`、`GET /p1/blogs/{entryID}/subjects` | 否（仅好友可见日志需 Bearer Token 权限） | 读 | 否 | 日志正文与评论长文本较多，须裁剪控制长度并加污点 | **确定要做**（`S8-06`） |
| **2.9 全站、好友与个人时间线动态与回复** | `GET /p1/timeline`（`mode`、`limit`、`until`）、`GET /p1/users/{username}/timeline`、`GET /p1/timeline/{timelineID}/replies` | 否（好友时间线 `mode` 需 Bearer Token） | 读 | 否 | `GET /p1/timeline/-/events` 为 SSE 长连接流，不适合单次工具调用，不接入；动态吐槽与回复含外部文本，须加污点 | **确定要做**（`S8-06`） |
| **2.10 热议趋势与频道热门标签** | `GET /p1/trending/subjects`、`GET /p1/trending/subjects/topics`、`GET /p1/channels/{type}/tags`、`GET /p1/channels/{type}/topics` | 否（可选 Bearer） | 读 | 否 | 话题与标签含外部文本，热门话题须加污点 | **确定要做**（`S8-06`） |
| **2.11 目录广场列表与评论** | `GET /p1/indexes`（`order`/`type`/`limit`/`offset`）、`GET /p1/indexes/{indexID}/comments`、`GET /p1/indexes/{indexID}/related` | 否（可选 Bearer） | 读 | 否 | 目录标题/简介/评论含外部文本，须加污点 | **确定要做**（`S8-06`） |
| **2.12 角色与人物吐槽楼、关系与相册** | `GET /p1/characters/{characterID}/{comments,relations,indexes,photos}`、`GET /p1/characters/{characterID}/photos/{photoID}` 及 `/comments`；`GET /p1/persons/{personID}/{comments,relations,indexes,photos}`、`GET /p1/persons/{personID}/photos/{photoID}` 及 `/comments` | 否（可选 Bearer） | 读 | 否 | 吐槽楼无常规分页且含自由文本，须做条数上限/窗口截断并加污点 | **确定要做**（`S8-06`） |

---

### 第 3 块：`/p1` 免 Turnstile 个人社交、通知与自管写入 MCP 工具集（确定要做 → `S8-07`、`S8-08`）

全部使用个人 Bearer Token，无需读取浏览器 Cookie，无需 Cloudflare Turnstile。**全部写操作必须走本地 SQLite 预览草稿 → 弹窗确认（或信任模式 + 读取外部内容后强制降级确认）→ 执行 → 读回/留痕闭环。**

| 能力项 | 接入方式（`/p1` 接口路径与方法） | 是否需要登录 | 读/写 | Turnstile | 风险与限制 | 结论状态 |
|---|---|---|---|---|---|---|
| **3.1 电波提醒未读通知查询与一键已读** | 读：`GET /p1/notify`（`limit`, `unread`）<br>写：`POST /p1/clear-notify`（可传 `id` 数组，或不传清空全部未读） | 是（Bearer Token） | 读 + 写 | 否 | `GET /p1/notify` 含他人标题/昵称须进污点列表；不传 `id` 清空全部未读影响全局提醒状态，须预览确认清零范围 | **确定要做**（`S8-07`） |
| **3.2 贴贴 / 点赞与取消点赞** | `PUT/DELETE /p1/timeline/{timelineID}/like`<br>`PUT/DELETE /p1/episodes/-/comments/{commentID}/like`<br>`PUT/DELETE /p1/subjects/-/comments/{commentID}/like`<br>`PUT/DELETE /p1/subjects/-/collects/{collectID}/like`<br>`PUT/DELETE /p1/groups/-/posts/{postID}/like`<br>`PUT/DELETE /p1/subjects/-/posts/{postID}/like` | 是（Bearer Token） | 写 | 否 | 需在预览展示目标类型、作者/片段摘要及表情 `value`；存在受外部内容提示注入诱导乱点赞风险，须严格触发污点降级 | **确定要做**（`S8-07`） |
| **3.3 好友、关注者、好友近期在看与加/删好友** | 读：`GET /p1/friends`、`GET /p1/friendlist`、`GET /p1/followers`、`GET /p1/me/friends/subject-collections`、`GET /p1/users/{username}/friends`、`GET /p1/users/{username}/followers`<br>写：`PUT /p1/friends/{username}`、`DELETE /p1/friends/{username}` | 读：部分公开/部分需登录；<br>写：是（Bearer Token） | 读 + 写 | 否 | 加减好友改变用户公开社交关系，预览须查明对方昵称/UID；防提示注入诱导误删好友 | **确定要做**（`S8-07`） |
| **3.4 绝交黑名单、隐私设置与报告疑虑** | 读：`GET /p1/blocklist`、`GET /p1/privacy`<br>写：`PUT/DELETE /p1/blocklist/{username}`、`PATCH /p1/privacy`、`POST /p1/report` | 是（Bearer Token） | 读 + 写 | 否 | **高敏感操作**：`PATCH /p1/privacy` 改写私信/NSFW 可见性，`POST /p1/report` 向平台提交举报；须在预览中完整显示变更前后或举报对象/类型/理由并受污点降级保护 | **确定要做**（`S8-07`） |
| **3.5 编辑本人日志与话题** | `PATCH /p1/blogs/{entryID}`（`title`/`content`/`tags`/`public`/`subjectIDs`）<br>`PUT /p1/groups/-/topics/{topicID}`<br>`PUT /p1/subjects/-/topics/{topicID}` | 是（Bearer Token） | 写 | 否 | 公开内容改写影响范围大，预览须先读取原内容生成修改对比；**OpenAPI 核实**：无删除整篇日志或整个话题的接口 | **确定要做**（`S8-08`） |
| **3.6 编辑与删除本人回复与吐槽** | `PUT/DELETE /p1/groups/-/posts/{postID}`<br>`PUT/DELETE /p1/subjects/-/posts/{postID}`<br>`PUT/DELETE /p1/subjects/-/comments/{commentID}`<br>`PUT/DELETE /p1/episodes/-/comments/{commentID}`<br>`PUT/DELETE /p1/characters/-/comments/{commentID}`<br>`PUT/DELETE /p1/persons/-/comments/{commentID}`<br>`PUT/DELETE /p1/indexes/-/comments/{commentID}`<br>`PUT/DELETE /p1/blogs/-/comments/{commentID}` | 是（Bearer Token） | 写 | 否 | 删除回复/吐槽不可逆（其中 `DELETE /p1/subjects/-/comments/{commentID}` 仅清空吐槽文本而保留收藏）；预览须拉取原文核验归属并展示全文摘要，删除工具标记 `destructiveHint=True` | **确定要做**（`S8-08`） |
| **3.7 删除本人时间线动态与删除本人目录** | `DELETE /p1/timeline/{timelineID}`<br>`DELETE /p1/indexes/{indexID}` | 是（Bearer Token） | 写 | 否 | **不可逆删除**：删除目录会连带清空目录关联条目；预览须查明目录标题/条目数或时间线内容，确认标记 `destructiveHint=True` | **确定要做**（`S8-08`） |

---

### 第 4 块：需 Cloudflare Turnstile 人机验证的新建发布接口（状态：`tbd` 待确定 → `S8-02`、`S8-03`）

`work/bangumi-p1-openapi.json` 中以下 **15 个新建发布接口**均标注或服务端强制 `requireTurnstileToken`，需配合 `GET /p1/turnstile?redirect_uri=...` 跳转浏览器完成人机验证：

| 能力项 | 接入方式（`/p1` 接口路径与方法） | 是否需要登录 | 读/写 | Turnstile | 风险与限制 | 结论状态 |
|---|---|---|---|---|---|---|
| **4.1 发时间线吐槽与回复** | `POST /p1/timeline`、`POST /p1/timeline/{timelineID}/replies` | 是 | 写 | **是** | 需申请官方 `allowedRedirectUris` 白名单（向 `bangumi/server-private` 提 PR）；验证令牌 300 秒单次有效；不能由 Agent 代过验证，防重复发帖与垃圾内容风险高 | **`tbd`（待确定）**（`S8-02`/`S8-03`） |
| **4.2 发布新日志与日志评论** | `POST /p1/blogs`、`POST /p1/blogs/{entryID}/comments` | 是 | 写 | **是** | 同上；长文在聊天上下文反复起草/修改令牌与上下文成本高 | **`tbd`（待确定）**（`S8-02`/`S8-03`） |
| **4.3 发小组话题与回复** | `POST /p1/groups/{groupName}/topics`、`POST /p1/groups/-/topics/{topicID}/replies` | 是 | 写 | **是** | 同上；公开发帖/回帖涉及社区规范与误发风险 | **`tbd`（待确定）**（`S8-02`/`S8-03`） |
| **4.4 发条目讨论与回复** | `POST /p1/subjects/{subjectID}/topics`、`POST /p1/subjects/-/topics/{topicID}/replies` | 是 | 写 | **是** | 同上 | **`tbd`（待确定）**（`S8-02`/`S8-03`） |
| **4.5 发表条目/单集/角色/人物/目录/相册吐槽评论** | `POST /p1/subjects/{subjectID}/comments`<br>`POST /p1/episodes/{episodeID}/comments`<br>`POST /p1/characters/{characterID}/comments`<br>`POST /p1/characters/{characterID}/photos/{photoID}/comments`<br>`POST /p1/persons/{personID}/comments`<br>`POST /p1/persons/{personID}/photos/{photoID}/comments`<br>`POST /p1/indexes/{indexID}/comments` | 是 | 写 | **是** | 同上（注：发布条目吐槽 `POST /p1/subjects/{subjectID}/comments` 若只是本人修改收藏附带短评且不走 `/p1` 发帖流，可通过公开 `v0` 的 `POST /v0/users/-/collections/{subject_id}` 走 `S3-09` 完成；其余 6 类吐槽/评论只能走 `/p1` + Turnstile） | **`tbd`（待确定）**（`S8-02`/`S8-03`） |

---

### 第 5 块：Wiki 维基历史、编辑与封面投票（状态：`tbd` 待确定 → `S8-09`）

| 能力项 | 接入方式（接口路径与方法） | 是否需要登录 | 读/写 | Turnstile | 风险与限制 | 结论状态 |
|---|---|---|---|---|---|---|
| **5.1 Wiki 历史版本与用户贡献查看** | `v0` 低频 8 项：`GET /v0/revisions/{subjects,episodes,characters,persons}` 及 `/{revision_id}`；<br>`p1`：`GET /p1/wiki/recent/*`、`GET /p1/wiki/*/history-summary`、`GET /p1/wiki/*/revisions/{revisionID}`、`GET /p1/wiki/users/{username}/contributions/*`、`GET /p1/wiki/subjects/{subjectID}/covers` | 否（部分个人视角或未公开记录除外） | 读 | 否 | 面向维基协作者的低频数据，对普通追番用户与成熟 MCP 优先级较低 | **`tbd`（待确定）**（`S8-09`） |
| **5.2 词条/章节/角色/人物创建与编辑、封面上传投票与锁条目** | `POST/PUT/PATCH /p1/wiki/subjects...`、`POST/PATCH /p1/wiki/ep...`、`POST/PATCH /p1/wiki/characters...`、`POST/PATCH /p1/wiki/persons...`、`POST/DELETE /p1/wiki/subjects/{subjectID}/covers...`、`POST /p1/wiki/{lock,unlock}/subjects`（`p1` 共 49 个 `/p1/wiki/*` 操作） | 是（需登录，部分操作需站内维基人/管理员权限） | 写 | 否（OpenAPI 未标） | 直接改动全站公共维基库，错误编辑会影响所有用户并可能触发维基权限处罚；涉及 multipart 上传图片与复杂 Wiki infobox 语法，AI 自动改动风险高 | **`tbd`（待确定）**（`S8-09`） |

---

### 第 6 块：官网未开放 API 项与客户端本地增强扩展（状态：`tbd` 待确定 → `S8-10`）

| 能力项 | 接入方式（可行路径） | 是否需要登录 | 读/写 | Turnstile | 风险与限制 | 结论状态 |
|---|---|---|---|---|---|---|
| **6.1 站内私信（PM）** | `v0` 与 `/p1` OpenAPI 均未提供；仅旧站网页 HTML 表单与 Cookie 会话适配 | 是（必须登录浏览器 Cookie 会话） | 读 + 写 | 网页风控未测 | 必须管理敏感浏览器 Cookie，没有官方兼容性保证；发私信与批量抓信易触发反爬风控与账号安全风险 | **`tbd`（待确定）**（`S8-10`） |
| **6.2 全文搜帖（小组话题/日志/吐槽搜索）** | `v0` 与 `/p1` OpenAPI 均仅提供条目/角色/人物搜索，无帖子全文检索接口；需网页检索爬取或外部索引 | 否 / 视站点策略 | 读 | 视搜索入口风控 | 非官方接口稳定性差、受站点限流与反爬约束 | **`tbd`（待确定）**（`S8-10`） |
| **6.3 客户端本地增强扩展（防剧透过滤、播放源跳转、Anitabi 圣地巡礼）** | 非 Bangumi 官方接口：防剧透/屏蔽词为本地纯过滤层；正版播放源依赖本地映射/外部公开源；圣地巡礼依赖 Anitabi 第三方 API | 否（本地或第三方公开接口） | 读 / 本地过滤 | 否 | 属客户端体验增强与第三方服务联动，依赖外部站点可用性与协议变化；更适合在 MCP 主线或后续 APK 阶段按需评估 | **`tbd`（待确定）**（`S8-10`） |

---

## 三、已覆盖/暂不重复接入的其余接口盘点（核对无遗漏）

为确保 `work/bangumi-v0.yaml`（56 项）与 `work/bangumi-p1-openapi.json`（216 项）盘点闭合，其余未单列工具的接口归属如下：
1. **已在公开 `v0` 接入的 `/p1` 重叠接口**：`/p1/calendar`、`/p1/search/{subjects,characters,persons}`、`/p1/subjects/{subjectID}/{characters,episodes,relations,staffs/*}`、`/p1/subjects`（列表）、`/p1/characters/{characterID}/{casts,collects}`、`/p1/persons/{personID}/{casts,collects,works}`、`/p1/users/{username}` 及其收藏列表、`/p1/collections/*`、`/p1/indexes`（创建/更新/关联条目的 CRUD 已走 `v0`，唯独 `DELETE /p1/indexes/{indexID}` 由第 3 块补齐）。其中 `GET /p1/me` 可按需在 `private_client.py` 用于绑定/校验 `/p1` 令牌身份。
2. **明确不适合或无需做成 MCP 工具的接口**：
   - `GET /v0/subjects/{subject_id}/image`、`GET /v0/characters/{character_id}/image`、`GET /v0/persons/{person_id}/image`、`GET /v0/users/{username}/avatar`（仅 302 图片跳转，详情接口已带图片 URL）；
   - `GET /p1/timeline/-/events`（SSE 长连接事件流，与一次性请求/响应的 MCP 工具不匹配）；
   - `GET /p1/debug`、`POST /p1/login`、`POST /p1/logout`、`POST /p1/passkey/login/{options,verify}`、`GET /p1/turnstile`（调试路由与浏览器登录/验证基础设施）。
