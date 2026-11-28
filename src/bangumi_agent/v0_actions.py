"""S3-10 mid-frequency v0 write actions: character/person/index collect and index management.

Covers 11 public v0 write endpoints through one safe local-plan state machine:
- POST/DELETE /v0/characters/{character_id}/collect
- POST/DELETE /v0/persons/{person_id}/collect
- POST/DELETE /v0/indices/{index_id}/collect
- POST /v0/indices (+ optional PUT /v0/indices/{id} when title/description supplied)
- PUT /v0/indices/{index_id}
- POST /v0/indices/{index_id}/subjects
- PUT /v0/indices/{index_id}/subjects/{subject_id}
- DELETE /v0/indices/{index_id}/subjects/{subject_id}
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
from .api_client import BASE_URL, TIMEOUT_SECONDS, USER_AGENT
from .confirmation import WriteRejected, WriteUncertain
from .settings import Settings
from .storage import PlanError

DEFAULT_TTL_SECONDS = 900
ACTION_STATUSES = (
    "draft", "approved", "cancelled", "expired",
    "executing", "verified", "failed", "unknown",
)
ACTION_TRANSITIONS = {
    "draft": {"approved", "cancelled", "expired"},
    "approved": {"cancelled", "expired", "executing"},
    "executing": {"verified", "failed", "unknown"},
    "unknown": {"verified", "failed"},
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
        conn.execute(TABLE_SQL)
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
    def __init__(self, reader: IdentityReader, store: V0ActionStore, clock: Callable[[], float] = time.time):
        self.reader = reader
        self.store = store
        self.clock = clock

    def create_entity_collect(
        self,
        entity_type: str,
        entity_id: int,
        collect: bool,
        ttl_seconds: int = DEFAULT_TTL_SECONDS,
    ) -> dict[str, Any]:
        if entity_type not in ENTITY_LABELS:
            raise ValueError("entity_type 必须是 character、person 或 index")
        _positive(entity_id, "entity_id")
        if type(collect) is not bool:
            raise ValueError("collect 必须是布尔值")
        if type(ttl_seconds) is not int or not 60 <= ttl_seconds <= 3600:
            raise ValueError("ttl_seconds 必须是 60 到 3600 的整数")

        account_id = self.reader.get_me()["id"]
        verb = "收藏" if collect else "取消收藏"
        summary = f"{verb}{ENTITY_LABELS[entity_type]}（ID：{entity_id}）"
        now = int(self.clock())
        plan_id = self.store.create(
            account_id=account_id,
            action_type="entity_collect",
            operation_kind="progress_write",
            summary=summary,
            payload={"entity_type": entity_type, "entity_id": entity_id, "collect": collect},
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
            summary = f"新建目录：{payload.get('title', '（未命名，创建后可编辑）')}"
        elif action == "edit_index":
            _positive(index_id, "index_id")
            payload["index_id"] = index_id
            if title is None and description is None:
                raise ValueError("edit_index 至少需要提供 title 或 description")
            if title is not None:
                if not isinstance(title, str) or not title.strip():
                    raise ValueError("title 不能为空白")
                payload["title"] = title.strip()
            if description is not None:
                if not isinstance(description, str):
                    raise ValueError("description 必须是字符串")
                payload["description"] = description
            summary = f"编辑目录（ID：{index_id}）：{payload.get('title', '更新说明')}"
        elif action in ("add_subject", "edit_subject"):
            _positive(index_id, "index_id")
            _positive(subject_id, "subject_id")
            payload["index_id"] = index_id
            payload["subject_id"] = subject_id
            if sort is not None:
                if type(sort) is not int or sort < 0:
                    raise ValueError("sort 必须是非负整数")
                payload["sort"] = sort
            if comment is not None:
                if not isinstance(comment, str):
                    raise ValueError("comment 必须是字符串")
                payload["comment"] = comment
            verb = "往目录添加条目" if action == "add_subject" else "修改目录条目说明/排序"
            summary = f"{verb}：目录 {index_id} / 条目 {subject_id}"
        else:  # remove_subject
            _positive(index_id, "index_id")
            _positive(subject_id, "subject_id")
            payload["index_id"] = index_id
            payload["subject_id"] = subject_id
            summary = f"从目录移除条目：目录 {index_id} / 条目 {subject_id}"

        account_id = self.reader.get_me()["id"]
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
            et, eid = payload["entity_type"], payload["entity_id"]
            plural = {"character": "characters", "person": "persons", "index": "indices"}[et]
            method = "POST" if payload["collect"] else "DELETE"
            self._send(method, f"/v0/{plural}/{eid}/collect")
            return {"entity_type": et, "entity_id": eid, "collected": payload["collect"]}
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
        self.store.transition(plan_id, account_id=account_id, from_status="executing",
                              to_status="verified", now=int(self.clock()),
                              detail="服务器回复成功", result=res)
        return self.store.get_plan(plan_id, account_id=account_id)
