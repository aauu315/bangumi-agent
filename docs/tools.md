# MCP 工具清单

设计原则：只返回模型需要的字段；长列表分页；篇幅大的内容（单集简介、短评）默认不返回，由参数打开；Token 只从本机文件读取，不进聊天。

每个参数的含义和范围写在参数自己的说明里（`Annotated[..., Field(description=...)]`），由 SDK 生成到工具表；函数说明只写什么时候用、不该用时改用哪个工具、返回什么。“不适用”只写在容易和相邻工具混淆的地方。

## 只读工具

| 工具 | 用途 | 凭据 | 主要参数 | 返回字段 |
|---|---|---|---|---|
| `search_subjects` | 按关键词找条目 ID | 否 | keyword, limit, offset | id, name, name_cn, type, meta_tags, tags(name, count，前 10 个), url |
| `get_subject` | 条目详情与标签 | 否 | subject_id | 名称、类型、简介、日期、eps、volumes(书籍册数)、total_episodes、评分、排名、图片、meta_tags、tags(name, count，前 20 个)、url |
| `browse_subjects` | 按类型/年份/月份/排序浏览条目 | 否 | subject_type=2, cat, sort(date/rank), year, month, platform, series, limit, offset | id, name, name_cn, type, date, score, rank, meta_tags, tags(前 10 个), url |
| `get_episodes` | 章节列表，把“第几集”换成章节 ID | 否 | subject_id, limit, offset, episode_type=0, include_summary=false | episode_id, episode_type, sort, ep, name, name_cn, airdate, duration；可选 summary |
| `get_episode` | 按单个章节 ID 查详情 | 否 | episode_id, include_summary=false | episode_id, subject_id, episode_type, sort, ep, name, name_cn, airdate, duration, comment_count, url；可选 summary |
| `get_calendar` | 某天放送的动画 | 否 | weekday（不传为今天） | weekday, weekday_cn；subject_id, name, name_cn, air_date, score, url（不含标签；需按标签筛选时按 subject_id 查 `get_subject`） |
| `get_subject_characters` | 角色和配音演员 | 否 | subject_id, limit, offset | character_id, name, relation, actors(person_id, name) |
| `get_subject_persons` | 制作人员 | 否 | subject_id, relation, limit, offset | person_id, name, relation, eps |
| `get_subject_relations` | 续作、前传、原作等 | 否 | subject_id | subject_id, name, name_cn, relation, type, url |
| `search_characters` | 按关键词搜角色 | 否 | keyword, limit, offset | character_id, name, name_cn(简体中文名), type, summary(简短), url |
| `get_character` | 角色详情 | 否 | character_id | character_id, name, name_cn(简体中文名), type, summary, gender, 生日, blood_type, url |
| `get_character_subjects` | 角色出场/关联作品 | 否 | character_id, limit, offset | subject_id, name, name_cn, staff, url |
| `get_character_persons` | 角色配音/关联人物 | 否 | character_id, limit, offset | person_id, name, subject_id, subject_name, subject_name_cn, staff, url |
| `search_persons` | 按关键词搜声优/制作人/公司 | 否 | keyword, career, limit, offset | person_id, name, name_cn(简体中文名), type, career, summary(简短), url |
| `get_person` | 人物/公司详情 | 否 | person_id | person_id, name, name_cn(简体中文名), type, career, summary, gender, 生日, url |
| `get_person_subjects` | 人物参与作品 | 否 | person_id, limit, offset | subject_id, name, name_cn, staff, url |
| `get_person_characters` | 人物配音/关联角色 | 否 | person_id, limit, offset | character_id, name, subject_id, subject_name, subject_name_cn, staff, url |
| `get_user` | 查询指定用户公开主页资料 | 否 | username | id, username, nickname, user_group, sign, url |
| `get_user_collections` | 查询指定用户的五类条目公开收藏列表 | 否（可选本机 Token） | username, subject_type=null(全部), collection_type=null(全部), limit, offset, include_comment=false | username, total, complete, next_offset；subject_id, subject_type, type, name, name_cn, ep_status, vol_status, updated_at, url；可选 comment, rate, tags, private |
| `get_user_collection` | 查询指定用户对单个条目的公开收藏与评价 | 否（可选本机 Token） | username, subject_id | username, subject_id, subject_type, type, name, name_cn, ep_status, vol_status, rate, comment, tags, private, updated_at, url |
| `get_user_character_collections` | 查询用户公开收藏的角色列表 | 否 | username, limit, offset | character_id, name, type, created_at, url |
| `get_user_character_collection` | 查询用户单个角色公开收藏状态 | 否 | username, character_id | character_id, name, type, created_at, url |
| `get_user_person_collections` | 查询用户公开收藏的人物列表 | 否 | username, limit, offset | person_id, name, type, career, created_at, url |
| `get_user_person_collection` | 查询用户单个人物公开收藏状态 | 否 | username, person_id | person_id, name, type, career, created_at, url |
| `get_index` | 查询目录详情 | 否 | index_id | index_id, title, desc, total, creator, created_at, updated_at, url |
| `get_index_subjects` | 查询目录中的条目列表 | 否 | index_id, subject_type, limit, offset | subject_id, type, name, comment, date, url |
| `get_my_collections` | 本人收藏列表 | 是 | collection_type=3, subject_type=2, limit, offset, include_comment=false | subject_id, name, name_cn, ep_status, vol_status, url；可选 comment, rate, tags, private |
| `get_my_collection` | 本人对某部作品的收藏记录 | 是 | subject_id | subject_id, subject_type, type, name, ep_status, vol_status, comment, rate, tags, private, url |
| `get_my_episode_states` | 本人每集观看状态 | 是 | subject_id, limit, offset, episode_type=0, include_summary=false | episode_id, type（观看状态）, episode_type（章节种类）, sort, ep, name, name_cn；可选 summary |

`get_calendar` 用的 `/calendar` 不在官方 v0 文档里，2026-11-05 实测可用，稳定性没有文档保证。

## 本地与写入工具

| 工具 | 用途 | 凭据 | 说明 |
|---|---|---|---|
| `preview_episode_watched` | 建单集标记看过的本地草稿 | 是 | 只写本地 SQLite，不改 Bangumi |
| `preview_watched_up_to` | 建“看到第 N 集”的本地草稿 | 是 | 程序按规则选集：只算本篇，未收藏和想看改成看过，已看过、已抛弃跳过；只写本地 SQLite |
| `preview_episode_change` | 建把指定几集改成某状态的本地草稿，撤销也用它 | 是 | episode_ids 为 1～50 个章节 ID（可含 OP、SP），target_state 为 0～3；不属于该作品则整份拒绝，已是目标状态的跳过；作品要已收藏，抛弃等状态也可以改；只写本地 SQLite |
| `execute_episode_plan` | 确认后执行草稿 | 是 | 只接收 plan_id；默认由客户端弹窗让用户本人确认后才写入；若用户在本地显式开启信任模式（`progress_preview.py trust-mode on`），跳过弹窗直接执行，仍保留过期、冲突、单次消费与写后读回检查；弹窗显示条目收藏状态（旧计划显示未记录）；Claude 桌面版 Code 页默认不弹窗 |
| `preview_subject_collection` | 建整部作品收藏修改草稿（含书籍话/卷进度） | 是 | 支持修改或新增 collection_type（1～5）、rate（0～10）、comment、tags、private，以及书籍条目（`type == 1`）的 `ep_status`（话数）和 `vol_status`（卷数）；非书籍条目传入话数/卷数会被拒绝；未传字段保持原样；只写本地 SQLite，不改 Bangumi |
| `execute_subject_collection_plan` | 确认后执行整部作品收藏修改草稿 | 是 | 只接收 plan_id；共用默认弹窗确认与本地信任模式（读取外部内容后自动降级确认），执行 `POST /v0/users/-/collections/{subject_id}` 并读回核对 |
| `preview_entity_collect` | 建收藏/取消收藏角色、人物或目录草稿 | 是 | 支持在同一调用同时传入 `character_ids`、`person_ids`、`index_ids`（共 1～20 项，跨类型合并成 1 份计划、只弹 1 个确认框），自动查出中文名与标题写入弹窗；只写本地 SQLite |
| `preview_index_change` | 建新建/编辑目录或增删改目录条目草稿 | 是 | action（create_index/edit_index/add_subject/edit_subject/remove_subject）及对应参数；自动查出目录标题与条目中文名写入弹窗；只写本地 SQLite |
| `execute_v0_action_plan` | 确认后执行一份或多份角色/人物/目录操作草稿 | 是 | 支持 `plan_id` 或 `plan_ids`（多份草稿合并为单个确认弹窗），已完成计划重发请求幂等返回，共用并发弹窗互斥锁与本地信任模式 |

**时间线动态规则（已核对 Bangumi 官方 `bangumi/server` Go 源码）**：
- **章节进度修改**：会在本人时间线留下动态（2026-11-05 实测确认；服务端代码显示改回未收藏时不写）。
- **整部作品收藏修改**（`POST /v0/users/-/collections/{subject_id}`）：非私密收藏且传入 `collection_type`（收藏状态）时会生成时间线动态；仅修改评分/短评不传 `collection_type` 或设为私密时不写时间线。
- **人物/角色收藏**（`POST /v0/{persons|characters}/{id}/collect`）：官方 v0 Go 后端仅写入收藏表，未调用 `timeline` 服务（与旧站 PHP 网页端不同，2026-11-28 实测并核对 `web/handler/person/collect.go` 与 `internal/timeline/domain.go` 确认）。

## 公开 API 覆盖清单

全部 55 个公开 v0 接口（+ `/calendar`）的覆盖状态见 [v0-api-coverage.md](v0-api-coverage.md)。高频 25 个与中频 19 个接口（含书籍话数/卷数进度修改与指定用户五类条目收藏查询）已全部接入，共 38 个 MCP 工具。
