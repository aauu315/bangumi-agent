# MCP 工具清单

设计原则：只返回模型需要的字段；长列表分页；篇幅大的内容（单集简介、短评）默认不返回，由参数打开；Token 只从本机文件读取，不进聊天。

每个参数的含义和范围写在参数自己的说明里（`Annotated[..., Field(description=...)]`），由 SDK 生成到工具表；函数说明只写什么时候用、不该用时改用哪个工具、返回什么。“不适用”只写在容易和相邻工具混淆的地方。

## 只读工具

| 工具 | 用途 | 凭据 | 主要参数 | 返回字段 |
|---|---|---|---|---|
| `search_subjects` | 按关键词找条目 ID | 否 | keyword, limit, offset | id, name, name_cn, type, meta_tags, tags(name, count，前 10 个), url |
| `get_subject` | 条目详情与标签 | 否 | subject_id | 名称、类型、简介、日期、集数、评分、排名、图片、meta_tags、tags(name, count，前 20 个)、url |
| `get_episodes` | 章节列表，把“第几集”换成章节 ID | 否 | subject_id, limit, offset, episode_type=0, include_summary=false | episode_id, episode_type, sort, ep, name, name_cn, airdate, duration；可选 summary |
| `get_calendar` | 某天放送的动画 | 否 | weekday（不传为今天） | weekday, weekday_cn；subject_id, name, name_cn, air_date, score, url（不含标签；需按标签筛选时按 subject_id 查 `get_subject`） |
| `get_subject_characters` | 角色和配音演员 | 否 | subject_id, limit, offset | character_id, name, relation, actors(person_id, name) |
| `get_subject_persons` | 制作人员 | 否 | subject_id, relation, limit, offset | person_id, name, relation, eps |
| `get_subject_relations` | 续作、前传、原作等 | 否 | subject_id | subject_id, name, name_cn, relation, type, url |
| `get_my_collections` | 本人收藏列表 | 是 | collection_type=3, subject_type=2, limit, offset, include_comment=false | subject_id, name, name_cn, ep_status, vol_status, url；可选 comment, rate, tags, private |
| `get_my_collection` | 本人对某部作品的收藏记录 | 是 | subject_id | subject_id, type, name, ep_status, vol_status, comment, rate, tags, private, url |
| `get_my_episode_states` | 本人每集观看状态 | 是 | subject_id, limit, offset, episode_type=0, include_summary=false | episode_id, type（观看状态）, episode_type（章节种类）, sort, ep, name, name_cn；可选 summary |

`get_calendar` 用的 `/calendar` 不在官方 v0 文档里，2026-11-05 实测可用，稳定性没有文档保证。

## 本地与写入工具

| 工具 | 用途 | 凭据 | 说明 |
|---|---|---|---|
| `preview_episode_watched` | 建单集标记看过的本地草稿 | 是 | 只写本地 SQLite，不改 Bangumi |
| `preview_watched_up_to` | 建“看到第 N 集”的本地草稿 | 是 | 程序按规则选集：只算本篇，未收藏和想看改成看过，已看过、已抛弃跳过；只写本地 SQLite |
| `preview_episode_change` | 建把指定几集改成某状态的本地草稿，撤销也用它 | 是 | episode_ids 为 1～50 个章节 ID（可含 OP、SP），target_state 为 0～3；不属于该作品则整份拒绝，已是目标状态的跳过；作品要已收藏，抛弃等状态也可以改；只写本地 SQLite |
| `execute_episode_plan` | 确认后执行草稿 | 是 | 只接收 plan_id；默认由客户端弹窗让用户本人确认后才写入；若用户在本地显式开启信任模式（`progress_preview.py trust-mode on`），跳过弹窗直接执行，仍保留过期、冲突、单次消费与写后读回检查；弹窗显示条目收藏状态（旧计划显示未记录）；Claude 桌面版 Code 页默认不弹窗 |

修改章节状态会在本人时间线留下动态（2026-11-05 用户实测有）；服务端代码显示改回未收藏时不写，这一点未实测。

## 还没实现的写入类工具

条目级操作（想看、抛弃整部作品、评分、短评）接口不同，需要另一个预览工具，尚无对应的卡。全部公开 v0 接口的覆盖清单见 [v0-api-coverage.md](v0-api-coverage.md)。
