"""S4-02 event contract: what the interface is told while a task runs.

Every event has one line an ordinary user can read (summary) and a few facts (data). Short facts
such as the round or a plan ID can be shown directly; function names and arguments are detail the
interface may fold away. An event describes what the program did or saw, never what the model
claims: a write's outcome is only ever reported by plan_result, built from the plan record.
"""
import json
from dataclasses import dataclass, field
from typing import Any, Callable, Literal

EventType = Literal[
    "model_request",      # a request is about to be sent; data: round
    "thinking",           # the reply carried reasoning; data: text
    "tool_call",          # a tool is about to run; data: call name, arguments
    "tool_result",        # it finished; data: name, is_error, size, error (only on failure)
    "approval_required",  # a preview made a plan the user must confirm; data: plan_id, message
    "plan_result",        # what really happened to a plan; data: plan_id, status, action, detail
    "mode_changed",       # local approval mode was switched by the user; data: mode
    "context_compressed", # older messages were summarized to save context; data: summarized, kept, estimated_tokens
    "completed",          # the task ended on its own; data: status, rounds, text
    "cancelled",          # the user cancelled; data: rounds, text
    "error",              # the task could not go on; data: kind
]


@dataclass(frozen=True)
class Event:
    type: EventType
    summary: str
    data: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"type": self.type, "summary": self.summary, "data": self.data}

    def to_json(self) -> str:
        """One line of JSON, for handing events to the phone interface."""
        return json.dumps(self.to_dict(), ensure_ascii=False)


Emit = Callable[[Event], None]

# What each tool is doing, in words an ordinary user would use. {keyword} is taken from the arguments.
TOOL_LABELS = {
    "search_subjects": "搜索“{keyword}”",
    "get_subject": "查看条目详情",
    "browse_subjects": "按条件浏览条目",
    "get_episodes": "查看章节列表",
    "get_episode": "查看单集详情",
    "get_calendar": "查看每日放送",
    "get_subject_characters": "查看角色",
    "get_subject_persons": "查看制作人员",
    "get_subject_relations": "查看关联条目",
    "search_characters": "搜索角色“{keyword}”",
    "get_character": "查看角色详情",
    "get_character_subjects": "查看角色出场作品",
    "get_character_persons": "查看角色配音与关联人物",
    "search_persons": "搜索人物“{keyword}”",
    "get_person": "查看人物详情",
    "get_person_subjects": "查看人物参与作品",
    "get_person_characters": "查看人物配音角色",
    "get_user": "查看用户公开资料",
    "get_user_collections": "查看用户的条目收藏",
    "get_user_collection": "查看用户对这部作品的收藏评价",
    "get_user_character_collections": "查看用户收藏的角色",
    "get_user_character_collection": "查看用户角色收藏状态",
    "get_user_person_collections": "查看用户收藏的人物",
    "get_user_person_collection": "查看用户人物收藏状态",
    "get_index": "查看目录详情",
    "get_index_subjects": "查看目录条目列表",
    "get_my_collections": "查看我的收藏",
    "get_my_collection": "查看我对这部作品的收藏",
    "get_my_episode_states": "查看我的观看进度",
    "preview_episode_watched": "准备把一集标为看过（要你确认后才会修改）",
    "preview_watched_up_to": "准备标记看到第几集（要你确认后才会修改）",
    "preview_episode_change": "准备修改章节状态（要你确认后才会修改）",
    "preview_subject_collection": "准备修改整部作品收藏（要你确认后才会修改）",
    "preview_entity_collect": "准备收藏或取消收藏对象（要你确认后才会修改）",
    "preview_index_change": "准备修改目录（要你确认后才会修改）",
}

PLAN_STATUS_TEXT = {
    "draft": "还是草稿，没有执行",
    "approved": "已批准，暂未执行",
    "cancelled": "已作废",
    "expired": "已过期",
    "rejected": "网站状态发生改变，未执行",
    "executing": "正在执行",
    "verified": "已修改并核对",
    "failed": "失败",
    "unknown": "结果未知，请稍后核对，不要重复操作",
    "partial": "部分完成",
}


def tool_label(name: str, arguments: dict[str, Any]) -> str:
    template = TOOL_LABELS.get(name, "使用工具")
    try:
        return template.format(**{key: str(value)[:40] for key, value in arguments.items()})
    except (KeyError, IndexError):
        return template.replace("“{keyword}”", "")
