# Bangumi 公开 v0 API 工具覆盖清单

整理日期：2026-11-30。依据本地官方 OpenAPI 快照 `work/bangumi-v0.yaml`（共 55 个 v0 接口，另附已接入的旧版公开接口 `GET /calendar`，合计 56 个；现已接入高频 25 + 中频 19 = 44 个接口，对应 38 个 MCP 工具）。

说明：`✅` 表示已接入业务层与工具；`⬜` 表示尚未接入。已实现工具的详细参数与返回字段见 [tools.md](tools.md)。

## 一、高频使用（25 个：已接 25，未接 0）

| 状态 | 系列 | 接口 | 用途 / 当前对应工具 |
|---|---|---|---|
| ✅ | 条目 | `POST /v0/search/subjects` | 条目搜索（含标签）→ `search_subjects` |
| ✅ | 条目 | `GET /v0/subjects/{subject_id}` | 条目详情（含标签）→ `get_subject` |
| ✅ | 条目 | `GET /v0/subjects/{subject_id}/characters` | 条目角色与配音 → `get_subject_characters` |
| ✅ | 条目 | `GET /v0/subjects/{subject_id}/persons` | 条目制作人员 → `get_subject_persons` |
| ✅ | 条目 | `GET /v0/subjects/{subject_id}/subjects` | 条目关联作品 → `get_subject_relations` |
| ✅ | 放送 | `GET /calendar`（非 v0 公开接口） | 每日放送表 → `get_calendar` |
| ✅ | 章节 | `GET /v0/episodes` | 条目章节列表 → `get_episodes` |
| ✅ | 用户 | `GET /v0/me` | 获取当前 Token 本人身份 → 内部身份绑定 |
| ✅ | 收藏 | `GET /v0/users/{username}/collections` | 用户收藏列表 → `get_my_collections`（本人） / `get_user_collections`（指定用户五类或全部） |
| ✅ | 收藏 | `GET /v0/users/{username}/collections/{subject_id}` | 用户单个条目收藏 → `get_my_collection`（本人） / `get_user_collection`（指定用户收藏与评价） |
| ✅ | 收藏 | `GET /v0/users/-/collections/{subject_id}/episodes` | 本人章节观看状态列表 → `get_my_episode_states` |
| ✅ | 收藏 | `GET /v0/users/-/collections/-/episodes/{episode_id}` | 本人单集状态查询与写后读回 → 内部读回 |
| ✅ | 收藏 | `PUT /v0/users/-/collections/-/episodes/{episode_id}` | 单集进度修改（支持未收藏/想看/看过/抛弃）→ `preview_episode_watched` / `preview_episode_change` + `execute_episode_plan` |
| ✅ | 收藏 | `PATCH /v0/users/-/collections/{subject_id}/episodes` | 批量进度修改（支持未收藏/想看/看过/抛弃）→ `preview_watched_up_to` / `preview_episode_change` + `execute_episode_plan` |
| ✅ | 收藏 | `POST /v0/users/-/collections/{subject_id}` | 新增或修改整部作品收藏（含书籍 `ep_status` / `vol_status` 话数卷数进度）→ `preview_subject_collection` + `execute_subject_collection_plan` |
| ✅ | 收藏 | `PATCH /v0/users/-/collections/{subject_id}` | 局部字段更新整部作品收藏（含书籍话数卷数，由 `POST` 可选字段统一覆盖）→ `preview_subject_collection` + `execute_subject_collection_plan` |
| ✅ | 条目 | `GET /v0/subjects` | 按条件浏览/筛选条目 → `browse_subjects` |
| ✅ | 角色 | `POST /v0/search/characters` | 角色搜索 → `search_characters` |
| ✅ | 角色 | `GET /v0/characters/{character_id}` | 角色详情 → `get_character` |
| ✅ | 角色 | `GET /v0/characters/{character_id}/subjects` | 角色出场作品 → `get_character_subjects` |
| ✅ | 角色 | `GET /v0/characters/{character_id}/persons` | 角色配音/关联人物 → `get_character_persons` |
| ✅ | 人物 | `POST /v0/search/persons` | 人物搜索（声优/导演/制作公司）→ `search_persons` |
| ✅ | 人物 | `GET /v0/persons/{person_id}` | 人物详情 → `get_person` |
| ✅ | 人物 | `GET /v0/persons/{person_id}/subjects` | 人物参与作品 → `get_person_subjects` |
| ✅ | 人物 | `GET /v0/persons/{person_id}/characters` | 人物配音/关联角色 → `get_person_characters` |

## 二、中频使用（19 个：已接 19，未接 0）

| 状态 | 系列 | 接口 | 用途 / 当前对应工具 |
|---|---|---|---|
| ✅ | 章节 | `GET /v0/episodes/{episode_id}` | 按单个章节 ID 查详情 → `get_episode` |
| ✅ | 用户 | `GET /v0/users/{username}` | 查看指定用户公开资料 → `get_user` |
| ✅ | 角色收藏 | `GET /v0/users/{username}/collections/-/characters` | 用户收藏的角色列表 → `get_user_character_collections` |
| ✅ | 角色收藏 | `GET /v0/users/{username}/collections/-/characters/{character_id}` | 用户单个角色收藏状态 → `get_user_character_collection` |
| ✅ | 角色收藏 | `POST /v0/characters/{character_id}/collect` | 收藏角色 → `preview_entity_collect` + `execute_v0_action_plan` |
| ✅ | 角色收藏 | `DELETE /v0/characters/{character_id}/collect` | 取消收藏角色 → `preview_entity_collect` + `execute_v0_action_plan` |
| ✅ | 人物收藏 | `GET /v0/users/{username}/collections/-/persons` | 用户收藏的人物列表 → `get_user_person_collections` |
| ✅ | 人物收藏 | `GET /v0/users/{username}/collections/-/persons/{person_id}` | 用户单个人物收藏状态 → `get_user_person_collection` |
| ✅ | 人物收藏 | `POST /v0/persons/{person_id}/collect` | 收藏人物 → `preview_entity_collect` + `execute_v0_action_plan` |
| ✅ | 人物收藏 | `DELETE /v0/persons/{person_id}/collect` | 取消收藏人物 → `preview_entity_collect` + `execute_v0_action_plan` |
| ✅ | 目录 | `GET /v0/indices/{index_id}` | 获取目录详情 → `get_index` |
| ✅ | 目录 | `GET /v0/indices/{index_id}/subjects` | 获取目录中的条目列表 → `get_index_subjects` |
| ✅ | 目录 | `POST /v0/indices` | 新建目录 → `preview_index_change(create_index)` + `execute_v0_action_plan` |
| ✅ | 目录 | `PUT /v0/indices/{index_id}` | 编辑目录信息 → `preview_index_change(edit_index)` + `execute_v0_action_plan` |
| ✅ | 目录 | `POST /v0/indices/{index_id}/subjects` | 往目录添加条目 → `preview_index_change(add_subject)` + `execute_v0_action_plan` |
| ✅ | 目录 | `PUT /v0/indices/{index_id}/subjects/{subject_id}` | 修改目录中条目的说明/排序 → `preview_index_change(edit_subject)` + `execute_v0_action_plan` |
| ✅ | 目录 | `DELETE /v0/indices/{index_id}/subjects/{subject_id}` | 从目录移除条目 → `preview_index_change(remove_subject)` + `execute_v0_action_plan` |
| ✅ | 目录 | `POST /v0/indices/{index_id}/collect` | 收藏目录 → `preview_entity_collect` + `execute_v0_action_plan` |
| ✅ | 目录 | `DELETE /v0/indices/{index_id}/collect` | 取消收藏目录 → `preview_entity_collect` + `execute_v0_action_plan` |

## 三、低频使用（12 个：已接 0，未接 12，通常不必做 Agent 工具）

| 状态 | 系列 | 接口 | 用途 |
|---|---|---|---|
| ⬜ | 图片重定向 | `GET /v0/subjects/{subject_id}/image` | 条目封面跳转（详情里已带链接） |
| ⬜ | 图片重定向 | `GET /v0/characters/{character_id}/image` | 角色图片跳转 |
| ⬜ | 图片重定向 | `GET /v0/persons/{person_id}/image` | 人物图片跳转 |
| ⬜ | 图片重定向 | `GET /v0/users/{username}/avatar` | 用户头像跳转 |
| ⬜ | 编辑历史 | `GET /v0/revisions/subjects` | 条目 Wiki 编辑历史列表 |
| ⬜ | 编辑历史 | `GET /v0/revisions/subjects/{revision_id}` | 条目单条编辑历史 |
| ⬜ | 编辑历史 | `GET /v0/revisions/episodes` | 章节编辑历史列表 |
| ⬜ | 编辑历史 | `GET /v0/revisions/episodes/{revision_id}` | 章节单条编辑历史 |
| ⬜ | 编辑历史 | `GET /v0/revisions/characters` | 角色编辑历史列表 |
| ⬜ | 编辑历史 | `GET /v0/revisions/characters/{revision_id}` | 角色单条编辑历史 |
| ⬜ | 编辑历史 | `GET /v0/revisions/persons` | 人物编辑历史列表 |
| ⬜ | 编辑历史 | `GET /v0/revisions/persons/{revision_id}` | 人物单条编辑历史 |
