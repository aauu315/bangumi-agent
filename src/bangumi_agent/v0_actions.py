"""S3-10 mid-frequency v0 write actions: character/person/index collect and index management.

Every preview resolves human-readable Chinese/original names from Bangumi before saving a draft so
the user never sees a bare numeric ID in a confirmation popup. Entity collection supports 1-20 IDs
in a single plan so multi-item requests need only one confirmation popup.
"""
from __future__ import annotations

import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any, Callable, Protocol
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener
from uuid import uuid4

from .account_client import AccountReadError, _NoRedirect, _http_error, _positive
from .api_client import (
    BASE_URL,
    TIMEOUT_SECONDS,
    USER_AGENT,
    BangumiApiError,
    get_character,
    get_index,
    get_person,
    get_subject,
)
from .confirmation import WriteRejected, WriteUncertain
from .settings import Settings
from .storage import PlanError

DEFAULT_TTL_SECONDS = 900
ACTION_STATUSES = (
    "draft", "approved", "cancelled", "expired",
    "executing", "verified", "failed", "unknown", "partial",
)
ACTION_TRANSITIONS = {
    "draft": {"approved", "cancelled", "expired"},
    "approved": {"cancelled", "expired", "executing"},
    "executing": {"verified", "failed", "unknown", "partial"},
    "unknown": {"verified", "failed", "partial"},
}
ENTITY_LABELS = {"character": "角色", "person": "人物", "index": "目录"}
INDEX_ACTIONS = ("create_index", "edit_index", "add_subject", "edit_subject", "remove_subject")

TABLE_SQL = f"""
CREATE TABLE IF NOT EXISTS v0_action_plans (
    plan_id TEXT PRIMARY KEY,
    account_id INTEGER NOT NULL CHECK(account_id > 0),
    action_type TEXT NOT NULL,
    operation_kind TEXT NOT NULL CHECK(operation_kind IN ('progress_write', 'content_publish')),
    summary TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL CHECK(expires_at > created_at),
    status TEXT NOT NULL CHECK(status IN ({", ".join(f"'{s}'" for s in ACTION_STATUSES)})),
    updated_at INTEGER NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    result_json TEXT NOT NULL DEFAULT '{{}}'
);
"""


def _migrate_v0_action_plans_if_needed(conn: sqlite3.Connection) -> None:
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'v0_action_plans'"
    ).fetchone()
    if row is None:
        conn.execute(TABLE_SQL)
        return
    if "'partial'" not in (row[0] or ""):
        conn.executescript(f"""
        BEGIN;
        ALTER TABLE v0_action_plans RENAME TO v0_action_plans_old;
        {TABLE_SQL}
        INSERT INTO v0_action_plans SELECT * FROM v0_action_plans_old;
        DROP TABLE v0_action_plans_old;
        COMMIT;
        """)


def format_bilingual_name(name_cn: str | None, name: str | None, fallback: str) -> str:
    cn = (name_cn or "").strip()
    orig = (name or "").strip()
    if cn and orig and cn != orig:
        return f"{cn}（{orig}）"
    return cn or orig or fallback


def _default_entity_lookup(entity_type: str, entity_id: int) -> str:
    try:
        if entity_type == "character":
            info = get_character(entity_id)
            return format_bilingual_name(info.get("name_cn"), info.get("name"), f"角色 {entity_id}")
        if entity_type == "person":
            info = get_person(entity_id)
            return format_bilingual_name(info.get("name_cn"), info.get("name"), f"人物 {entity_id}")
        if entity_type == "index":
            info = get_index(entity_id)
            title = (info.get("title") or "").strip()
            return f"《{title}》" if title else f"目录 {entity_id}"
    except BangumiApiError as exc:
        raise AccountReadError(f"无法核实{ENTITY_LABELS.get(entity_type, '对象')} {entity_id}：{exc}") from None
    raise ValueError(f"不支持的对象类型：{entity_type}")


def _default_index_lookup(index_id: int) -> dict[str, Any]:
    try:
        return get_index(index_id)
    except BangumiApiError as exc:
        raise AccountReadError(f"无法核实目录 {index_id}：{exc}") from None


def _default_subject_lookup(subject_id: int) -> dict[str, Any]:
    try:
        return get_subject(subject_id)
    except BangumiApiError as exc:
        raise AccountReadError(f"无法核实条目 {subject_id}：{exc}") from None


class IdentityReader(Protocol):
    def get_me(self) -> dict[str, Any]: ...


class V0ActionWriter(Protocol):
    def execute_action(self, action_type: str, payload: dict[str, Any]) -> dict[str, Any]: ...


def v0_action_approval_message(plan: dict[str, Any]) -> str:
    return f"确认执行以下 Bangumi 操作？\n{plan['summary']}"


class V0ActionStore:
    def __init__(self, path: Path | str):
        self.path = Path(path)

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        _migrate_v0_action_plans_if_needed(conn)
        return conn

    def create(
        self,
        *,
        account_id: int,
        action_type: str,
        operation_kind: str,
        summary: str,
        payload: dict[str, Any],
        created_at: int,
        expires_at: int,
    ) -> str:
        plan_id = uuid4().hex
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """
                    INSERT INTO v0_action_plans
                        (plan_id, account_id, action_type, operation_kind, summary, payload_json,
                         created_at, expires_at, status, updated_at, detail, result_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'draft', ?, '', '{}')
                    """,
                    (
                        plan_id, account_id, action_type, operation_kind, summary,
                        json.dumps(payload, ensure_ascii=False),
                        created_at, expires_at, created_at,
                    ),
                )
        return plan_id

    def get_plan(self, plan_id: str, *, account_id: int) -> dict[str, Any]:
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM v0_action_plans WHERE plan_id = ?", (plan_id,)).fetchone()
        if row is None:
            raise PlanError("未找到该操作计划")
        if row["account_id"] != account_id:
            raise PlanError("该计划不属于当前登录账号")
        return {
            "plan_id": row["plan_id"],
            "account_id": row["account_id"],
            "action_type": row["action_type"],
            "operation_kind": row["operation_kind"],
            "summary": row["summary"],
            "payload": json.loads(row["payload_json"]),
            "created_at": row["created_at"],
            "expires_at": row["expires_at"],
            "status": row["status"],
            "updated_at": row["updated_at"],
            "detail": row["detail"],
            "result": json.loads(row["result_json"]),
        }

    def transition(
        self,
        plan_id: str,
        *,
        account_id: int,
        from_status: str,
        to_status: str,
        now: int,
        detail: str = "",
        result: dict[str, Any] | None = None,
    ) -> bool:
        if to_status not in ACTION_TRANSITIONS.get(from_status, set()):
            raise PlanError(f"不允许从 {from_status} 转换到 {to_status}")
        result_json = json.dumps(result or {}, ensure_ascii=False)
        with closing(self._connect()) as conn:
            with conn:
                cursor = conn.execute(
                    """
                    UPDATE v0_action_plans
                    SET status = ?, updated_at = ?, detail = ?, result_json = ?
                    WHERE plan_id = ? AND account_id = ? AND status = ?
                    """,
                    (to_status, now, detail, result_json, plan_id, account_id, from_status),
                )
                return cursor.rowcount == 1


class V0ActionPreview:
    def __init__(
        self,
        reader: IdentityReader,
        store: V0ActionStore,
        clock: Callable[[], float] = time.time,
        *,
        entity_lookup: Callable[[str, int], str] = _default_entity_lookup,
        index_lookup: Callable[[int], dict[str, Any]] = _default_index_lookup,
        subject_lookup: Callable[[int], dict[str, Any]] = _default_subject_lookup,
    ):
        self.reader = reader
        self.store = store
        self.clock = clock
        self.entity_lookup = entity_lookup
        self.index_lookup = index_lookup
        self.subject_lookup = subject_lookup

    def create_entity_collect(
        self,
        entity_type: str | None = None,
        entity_ids: list[int] | int | None = None,
        collect: bool = True,
        ttl_seconds: int = DEFAULT_TTL_SECONDS,
        *,
        character_ids: list[int] | None = None,
        person_ids: list[int] | None = None,
        index_ids: list[int] | None = None,
    ) -> dict[str, Any]:
        if type(collect) is not bool:
            raise ValueError("collect 必须是布尔值")
        if type(ttl_seconds) is not int or not 60 <= ttl_seconds <= 3600:
            raise ValueError("ttl_seconds 必须是 60 到 3600 的整数")

        pairs: list[tuple[str, int]] = []
        if entity_type is not None or entity_ids is not None:
            if entity_type not in ENTITY_LABELS:
                raise ValueError("entity_type 必须是 character、person 或 index")
            ids = [entity_ids] if type(entity_ids) is int else entity_ids
            if not isinstance(ids, list) or not ids:
                raise ValueError("entity_ids 必须是非空正整数列表")
            for eid in ids:
                _positive(eid, "entity_id")
                if (entity_type, eid) not in pairs:
                    pairs.append((entity_type, eid))

        for et, group in (("character", character_ids), ("person", person_ids), ("index", index_ids)):
            if group is None:
                continue
            if not isinstance(group, list):
                raise ValueError(f"{et}_ids 必须是正整数列表")
            for eid in group:
                _positive(eid, f"{et}_id")
                if (et, eid) not in pairs:
                    pairs.append((et, eid))

        if not 1 <= len(pairs) <= 20:
            raise ValueError("单次收藏/取消收藏的对象总数必须在 1 到 20 之间")

        account_id = self.reader.get_me()["id"]
        items = [
            {"entity_type": et, "id": eid, "name": self.entity_lookup(et, eid)}
            for et, eid in pairs
        ]
        verb = "收藏" if collect else "取消收藏"
        distinct_types = {it["entity_type"] for it in items}
        if len(items) == 1:
            label = ENTITY_LABELS[items[0]["entity_type"]]
            summary = f"操作：{verb}{label}\n目标：{items[0]['name']}（ID：{items[0]['id']}）"
        elif len(distinct_types) == 1:
            only_type = next(iter(distinct_types))
            lines = [f"操作：{verb}{ENTITY_LABELS[only_type]}（共 {len(items)} 项）"]
            for it in items:
                lines.append(f"- {it['name']}（ID：{it['id']}）")
            summary = "\n".join(lines)
        else:
            lines = [f"操作：{verb}角色/人物/目录（共 {len(items)} 项）"]
            for it in items:
                lines.append(f"- [{ENTITY_LABELS[it['entity_type']]}] {it['name']}（ID：{it['id']}）")
            summary = "\n".join(lines)

        top_type = next(iter(distinct_types)) if len(distinct_types) == 1 else "mixed"
        now = int(self.clock())
        plan_id = self.store.create(
            account_id=account_id,
            action_type="entity_collect",
            operation_kind="progress_write",
            summary=summary,
            payload={"entity_type": top_type, "items": items, "collect": collect},
            created_at=now,
            expires_at=now + ttl_seconds,
        )
        return self.store.get_plan(plan_id, account_id=account_id)

    def create_index_change(
        self,
        action: str,
        *,
        index_id: int | None = None,
        title: str | None = None,
        description: str | None = None,
        subject_id: int | None = None,
        sort: int | None = None,
        comment: str | None = None,
        ttl_seconds: int = DEFAULT_TTL_SECONDS,
    ) -> dict[str, Any]:
        if action not in INDEX_ACTIONS:
            raise ValueError(f"action 必须是 {', '.join(INDEX_ACTIONS)} 之一")
        if type(ttl_seconds) is not int or not 60 <= ttl_seconds <= 3600:
            raise ValueError("ttl_seconds 必须是 60 到 3600 的整数")

        account_id = self.reader.get_me()["id"]
        payload: dict[str, Any] = {"action": action}
        if action == "create_index":
            if title is not None:
                if not isinstance(title, str) or not title.strip():
                    raise ValueError("title 不能为空白")
                payload["title"] = title.strip()
            if description is not None:
                if not isinstance(description, str):
                    raise ValueError("description 必须是字符串")
                payload["description"] = description
            shown_title = payload.get("title", "（未命名，创建后可编辑）")
            lines = ["操作：新建目录", f"标题：{shown_title}"]
            if "description" in payload:
                lines.append(f"简介：{payload['description'] or '（空）'}")
            summary = "\n".join(lines)
        elif action == "edit_index":
            _positive(index_id, "index_id")
            assert isinstance(index_id, int)
            payload["index_id"] = index_id
            if title is None and description is None:
                raise ValueError("edit_index 至少需要提供 title 或 description")
            current_idx = self.index_lookup(index_id)
            old_title = (current_idx.get("title") or "").strip() or f"目录 {index_id}"
            old_desc = current_idx.get("desc") or ""
            lines = ["操作：编辑目录", f"目录：《{old_title}》（ID：{index_id}）"]
            if title is not None:
                if not isinstance(title, str) or not title.strip():
                    raise ValueError("title 不能为空白")
                payload["title"] = title.strip()
                lines.append(f"标题：{old_title} → {payload['title']}")
            if description is not None:
                if not isinstance(description, str):
                    raise ValueError("description 必须是字符串")
                payload["description"] = description
                lines.append(f"简介：{old_desc or '（空）'} → {description or '（空）'}")
            summary = "\n".join(lines)
        elif action in ("add_subject", "edit_subject", "remove_subject"):
            _positive(index_id, "index_id")
            _positive(subject_id, "subject_id")
            assert isinstance(index_id, int) and isinstance(subject_id, int)
            payload["index_id"] = index_id
            payload["subject_id"] = subject_id
            idx_info = self.index_lookup(index_id)
            sbj_info = self.subject_lookup(subject_id)
            idx_title = (idx_info.get("title") or "").strip() or f"目录 {index_id}"
            sbj_name = format_bilingual_name(sbj_info.get("name_cn"), sbj_info.get("name"), f"条目 {subject_id}")
            verb_map = {
                "add_subject": "往目录添加条目",
                "edit_subject": "修改目录中条目的说明/排序",
                "remove_subject": "从目录移除条目",
            }
            lines = [
                f"操作：{verb_map[action]}",
                f"目录：《{idx_title}》（ID：{index_id}）",
                f"条目：《{sbj_name}》（ID：{subject_id}）",
            ]
            if action in ("add_subject", "edit_subject"):
                if sort is not None:
                    if type(sort) is not int or sort < 0:
                        raise ValueError("sort 必须是非负整数")
                    payload["sort"] = sort
                    lines.append(f"排序权重：{sort}")
                if comment is not None:
                    if not isinstance(comment, str):
                        raise ValueError("comment 必须是字符串")
                    payload["comment"] = comment
                    lines.append(f"目录评价：{comment or '（空）'}")
            summary = "\n".join(lines)
        else:
            raise ValueError(f"不支持的目录操作：{action}")

        now = int(self.clock())
        plan_id = self.store.create(
            account_id=account_id,
            action_type=action,
            operation_kind="content_publish",
            summary=summary,
            payload=payload,
            created_at=now,
            expires_at=now + ttl_seconds,
        )
        return self.store.get_plan(plan_id, account_id=account_id)


class BangumiV0ActionWriter:
    def __init__(self, settings: Settings):
        self.__token = settings.require_token()

    def _send(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers = {
            "Authorization": "Bearer " + self.__token,
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        }
        if data is not None:
            headers["Content-Type"] = "application/json"
        request = Request(BASE_URL + path, data=data, method=method, headers=headers)
        try:
            with build_opener(_NoRedirect()).open(request, timeout=TIMEOUT_SECONDS) as response:
                status = response.status
                raw = response.read()
        except HTTPError as exc:
            status = exc.code
            exc.close()
            if 400 <= status < 500:
                raise WriteRejected(f"{_http_error(status)}（未修改）") from None
            raise WriteUncertain(f"Bangumi HTTP {status}：服务器错误，是否已生效未知") from None
        except AccountReadError:
            raise WriteUncertain("写入请求被重定向，是否已生效未知") from None
        except (URLError, TimeoutError, OSError):
            raise WriteUncertain("连接中断或超时，是否已生效未知") from None
        if status not in (200, 201, 204):
            raise WriteUncertain(f"Bangumi HTTP {status}：非预期回复，是否已生效未知")
        if raw:
            try:
                parsed = json.loads(raw.decode("utf-8"))
                if isinstance(parsed, dict):
                    return parsed
            except (UnicodeError, ValueError):
                pass
        return {}

    def execute_action(self, action_type: str, payload: dict[str, Any]) -> dict[str, Any]:
        if action_type == "entity_collect":
            default_et = payload.get("entity_type", "person")
            plural_map = {"character": "characters", "person": "persons", "index": "indices"}
            method = "POST" if payload["collect"] else "DELETE"
            raw_items = payload.get("items")
            if not isinstance(raw_items, list):
                raw_items = [{"entity_type": default_et, "id": payload["entity_id"], "name": str(payload["entity_id"])}]
            results: list[dict[str, Any]] = []
            applied = 0
            uncertain = 0
            for item in raw_items:
                eid = item["id"]
                item_et = item.get("entity_type") or default_et
                plural = plural_map[item_et]
                try:
                    self._send(method, f"/v0/{plural}/{eid}/collect")
                    results.append({"entity_type": item_et, "id": eid, "name": item.get("name"), "result": "applied"})
                    applied += 1
                except WriteRejected as exc:
                    results.append({"entity_type": item_et, "id": eid, "name": item.get("name"), "result": "rejected", "error": str(exc)})
                except WriteUncertain as exc:
                    results.append({"entity_type": item_et, "id": eid, "name": item.get("name"), "result": "unknown", "error": str(exc)})
                    uncertain += 1
            if applied == 0 and uncertain == 0:
                raise WriteRejected("所有目标对象均被服务器拒绝")
            if applied == 0 and uncertain > 0:
                raise WriteUncertain("请求连接中断或服务器错误，是否已生效未知")
            return {
                "entity_type": default_et,
                "collected": payload["collect"],
                "items": results,
                "partial": applied < len(raw_items),
            }
        if action_type == "create_index":
            created = self._send("POST", "/v0/indices")
            new_id = created.get("id")
            if isinstance(new_id, int) and ("title" in payload or "description" in payload):
                edit_body = {k: payload[k] for k in ("title", "description") if k in payload}
                self._send("PUT", f"/v0/indices/{new_id}", edit_body)
            return {"index_id": new_id}
        if action_type == "edit_index":
            edit_body = {k: payload[k] for k in ("title", "description") if k in payload}
            self._send("PUT", f"/v0/indices/{payload['index_id']}", edit_body)
            return {"index_id": payload["index_id"]}
        if action_type == "add_subject":
            body: dict[str, Any] = {"subject_id": payload["subject_id"]}
            for k in ("sort", "comment"):
                if k in payload:
                    body[k] = payload[k]
            self._send("POST", f"/v0/indices/{payload['index_id']}/subjects", body)
            return {"index_id": payload["index_id"], "subject_id": payload["subject_id"]}
        if action_type == "edit_subject":
            body = {k: payload[k] for k in ("sort", "comment") if k in payload}
            self._send("PUT", f"/v0/indices/{payload['index_id']}/subjects/{payload['subject_id']}", body)
            return {"index_id": payload["index_id"], "subject_id": payload["subject_id"]}
        if action_type == "remove_subject":
            self._send("DELETE", f"/v0/indices/{payload['index_id']}/subjects/{payload['subject_id']}")
            return {"index_id": payload["index_id"], "subject_id": payload["subject_id"]}
        raise WriteRejected(f"不支持的操作类型：{action_type}")


class SimulatedV0ActionWriter:
    def __init__(self, outcome: str = "success"):
        self.outcome = outcome
        self.calls = 0
        self.actions: list[tuple[str, dict[str, Any]]] = []

    def execute_action(self, action_type: str, payload: dict[str, Any]) -> dict[str, Any]:
        self.calls += 1
        self.actions.append((action_type, dict(payload)))
        if self.outcome == "rejected":
            raise WriteRejected("模拟：服务器拒绝（4xx）")
        if self.outcome in ("server_error", "lost_response"):
            raise WriteUncertain("模拟：服务器错误或回复丢失，是否已生效未知")
        if action_type == "create_index":
            return {"index_id": 99001}
        if action_type == "entity_collect":
            items = payload.get("items", [])
            if self.outcome == "partial" and len(items) > 1:
                return {
                    "entity_type": payload["entity_type"],
                    "collected": payload["collect"],
                    "items": [
                        {"id": items[0]["id"], "name": items[0]["name"], "result": "applied"},
                        *[{"id": it["id"], "name": it["name"], "result": "rejected"} for it in items[1:]],
                    ],
                    "partial": True,
                }
            return {
                "entity_type": payload["entity_type"],
                "collected": payload["collect"],
                "items": [{"id": it["id"], "name": it["name"], "result": "applied"} for it in items],
                "partial": False,
            }
        return dict(payload)


class V0ActionExecutionService:
    def __init__(
        self,
        reader: IdentityReader,
        store: V0ActionStore,
        writer: V0ActionWriter,
        clock: Callable[[], float] = time.time,
    ):
        self.reader = reader
        self.store = store
        self.writer = writer
        self.clock = clock

    def _load(self, plan_id: str) -> tuple[int, dict[str, Any], int]:
        account_id = self.reader.get_me()["id"]
        return account_id, self.store.get_plan(plan_id, account_id=account_id), int(self.clock())

    def _expire_if_due(self, plan: dict[str, Any], account_id: int, now: int) -> None:
        if now >= plan["expires_at"]:
            self.store.transition(
                plan["plan_id"], account_id=account_id,
                from_status=plan["status"], to_status="expired", now=now, detail="到期未执行",
            )
            raise PlanError("计划已过期；请重新创建草稿")

    def get(self, plan_id: str) -> dict[str, Any]:
        return self._load(plan_id)[1]

    def plan_for_approval(self, plan_id: str) -> dict[str, Any]:
        account_id, plan, now = self._load(plan_id)
        if plan["status"] not in ("draft", "approved"):
            raise PlanError(f"该计划不能再执行，当前状态：{plan['status']}")
        self._expire_if_due(plan, account_id, now)
        return plan

    def approve(self, plan_id: str) -> dict[str, Any]:
        account_id, plan, now = self._load(plan_id)
        if plan["status"] != "draft":
            raise PlanError(f"只有草稿可以批准，当前状态：{plan['status']}")
        self._expire_if_due(plan, account_id, now)
        if not self.store.transition(plan_id, account_id=account_id, from_status="draft", to_status="approved", now=now):
            raise PlanError("计划状态已被其他操作改变，请重新查看")
        return self.store.get_plan(plan_id, account_id=account_id)

    def cancel(self, plan_id: str) -> dict[str, Any]:
        account_id, plan, now = self._load(plan_id)
        if plan["status"] not in ("draft", "approved"):
            raise PlanError(f"已开始执行或已结束的计划不能取消，当前状态：{plan['status']}")
        if not self.store.transition(plan_id, account_id=account_id, from_status=plan["status"],
                                     to_status="cancelled", now=now, detail="用户取消"):
            raise PlanError("计划状态已被其他操作改变，请重新查看")
        return self.store.get_plan(plan_id, account_id=account_id)

    def approve_and_execute(self, plan_id: str) -> dict[str, Any]:
        if self.plan_for_approval(plan_id)["status"] == "draft":
            self.approve(plan_id)
        return self.execute(plan_id)

    def execute(self, plan_id: str) -> dict[str, Any]:
        account_id, plan, now = self._load(plan_id)
        if plan["status"] != "approved":
            raise PlanError(f"只有已批准的计划可以执行，当前状态：{plan['status']}")
        self._expire_if_due(plan, account_id, now)
        if not self.store.transition(plan_id, account_id=account_id, from_status="approved",
                                     to_status="executing", now=now):
            raise PlanError("计划已被其他操作消费，不会重复执行")
        try:
            res = self.writer.execute_action(plan["action_type"], plan["payload"])
        except WriteRejected as exc:
            self.store.transition(plan_id, account_id=account_id, from_status="executing",
                                  to_status="failed", now=int(self.clock()), detail=str(exc))
            return self.store.get_plan(plan_id, account_id=account_id)
        except WriteUncertain as exc:
            self.store.transition(plan_id, account_id=account_id, from_status="executing",
                                  to_status="unknown", now=int(self.clock()), detail=str(exc))
            return self.store.get_plan(plan_id, account_id=account_id)
        final_status = "partial" if res.get("partial") else "verified"
        detail = "部分对象执行成功，请查看逐项结果" if final_status == "partial" else "服务器回复成功"
        self.store.transition(plan_id, account_id=account_id, from_status="executing",
                              to_status=final_status, now=int(self.clock()),
                              detail=detail, result=res)
        return self.store.get_plan(plan_id, account_id=account_id)
