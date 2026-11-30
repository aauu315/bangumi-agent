"""S3-09 / S8-04 subject-level collection modifications: preview, SQLite store, writer, and execution.

Modifies a whole subject's collection status (wish/collect/doing/on_hold/dropped), rating (0-10),
comment, personal tags, private flag, and (for book subjects type==1 only) ep_status / vol_status
via POST /v0/users/-/collections/{subject_id}.
Follows the same safety state machine as episode plans: preview -> explicit confirmation (or local
trust mode with untrusted-content downgrade) -> conflict check -> single write -> read-back verify.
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
from .api_client import BASE_URL, TIMEOUT_SECONDS, USER_AGENT, BangumiApiError, get_subject
from .confirmation import SUBJECT_STATES, WriteRejected, WriteUncertain
from .settings import Settings
from .storage import PlanError

DEFAULT_TTL_SECONDS = 900
COLLECTION_STATUSES = (
    "draft", "approved", "cancelled", "expired", "rejected",
    "executing", "verified", "failed", "unknown",
)
COLLECTION_TRANSITIONS = {
    "draft": {"approved", "cancelled", "expired"},
    "approved": {"cancelled", "expired", "rejected", "executing"},
    "executing": {"verified", "failed", "unknown"},
    "unknown": {"verified", "failed"},
}

TABLE_SQL = f"""
CREATE TABLE IF NOT EXISTS subject_collection_plans (
    plan_id TEXT PRIMARY KEY,
    account_id INTEGER NOT NULL CHECK(account_id > 0),
    subject_id INTEGER NOT NULL CHECK(subject_id > 0),
    subject_name TEXT NOT NULL,
    before_json TEXT NOT NULL,
    changes_json TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL CHECK(expires_at > created_at),
    status TEXT NOT NULL CHECK(status IN ({", ".join(f"'{s}'" for s in COLLECTION_STATUSES)})),
    updated_at INTEGER NOT NULL,
    detail TEXT NOT NULL DEFAULT ''
);
"""


class CollectionReader(Protocol):
    def get_me(self) -> dict[str, Any]: ...
    def get_my_collection(self, subject_id: int) -> dict[str, Any]: ...


class CollectionWriter(Protocol):
    def upsert_subject_collection(self, subject_id: int, payload: dict[str, Any]) -> None: ...


def _validate_changes(
    *,
    collection_type: int | None = None,
    rate: int | None = None,
    comment: str | None = None,
    tags: list[str] | None = None,
    private: bool | None = None,
    ep_status: int | None = None,
    vol_status: int | None = None,
) -> dict[str, Any]:
    changes: dict[str, Any] = {}
    if collection_type is not None:
        if type(collection_type) is not int or collection_type not in (1, 2, 3, 4, 5):
            raise ValueError("collection_type 必须是 1想看、2看过、3在看、4搁置、5抛弃之一")
        changes["type"] = collection_type
    if rate is not None:
        if type(rate) is not int or not 0 <= rate <= 10:
            raise ValueError("rate 必须是 0 到 10 的整数（0 表示清除评分）")
        changes["rate"] = rate
    if comment is not None:
        if not isinstance(comment, str):
            raise ValueError("comment 必须是字符串")
        changes["comment"] = comment
    if tags is not None:
        if not isinstance(tags, list):
            raise ValueError("tags 必须是字符串列表")
        cleaned: list[str] = []
        for item in tags:
            if not isinstance(item, str) or not item or any(ch.isspace() for ch in item):
                raise ValueError("tags 中的每个标签必须是非空字符串，且不能包含空白字符")
            if item not in cleaned:
                cleaned.append(item)
        changes["tags"] = cleaned
    if private is not None:
        if type(private) is not bool:
            raise ValueError("private 必须是布尔值")
        changes["private"] = private
    if ep_status is not None:
        if type(ep_status) is not int or ep_status < 0:
            raise ValueError("ep_status 必须是非负整数（仅用于书籍话数进度）")
        changes["ep_status"] = ep_status
    if vol_status is not None:
        if type(vol_status) is not int or vol_status < 0:
            raise ValueError("vol_status 必须是非负整数（仅用于书籍卷数进度）")
        changes["vol_status"] = vol_status
    if not changes:
        raise ValueError(
            "至少需要提供一项要修改的内容（collection_type、rate、comment、tags、private、ep_status 或 vol_status）"
        )
    return changes


def _snapshot_collection(raw: dict[str, Any] | None) -> dict[str, Any] | None:
    if raw is None:
        return None
    tags_raw = raw.get("tags")
    tags = [t for t in tags_raw if isinstance(t, str)] if isinstance(tags_raw, list) else []
    return {
        "type": raw.get("type"),
        "rate": raw.get("rate") if type(raw.get("rate")) is int else 0,
        "comment": raw.get("comment") or "",
        "tags": tags,
        "private": bool(raw.get("private", False)),
        "ep_status": raw.get("ep_status") if type(raw.get("ep_status")) is int else 0,
        "vol_status": raw.get("vol_status") if type(raw.get("vol_status")) is int else 0,
    }


def _same_snapshot(current: dict[str, Any] | None, before: dict[str, Any] | None) -> bool:
    if current is None or before is None:
        return current is before
    return all(current.get(key) == value for key, value in before.items())


def _matches_changes(current: dict[str, Any] | None, changes: dict[str, Any]) -> bool:
    if current is None:
        return False
    for key, expected in changes.items():
        if key == "tags":
            if list(current.get("tags") or []) != list(expected):
                return False
        elif key == "comment":
            if (current.get("comment") or "") != expected:
                return False
        elif key == "private":
            if bool(current.get("private", False)) != bool(expected):
                return False
        elif key in ("ep_status", "vol_status"):
            val = current.get(key)
            if (val if type(val) is int else 0) != expected:
                return False
        else:
            if current.get(key) != expected:
                return False
    return True


def collection_approval_message(plan: dict[str, Any]) -> str:
    """Human-readable confirmation summary built strictly from SQLite plan data."""
    before = plan["before"]
    changes = plan["changes"]
    lines = [
        "确认修改 Bangumi 条目收藏？",
        f"条目：{plan['subject_name']}（{plan['subject_id']}）",
    ]
    if before is None:
        lines.append("当前状态：未收藏（将新增收藏）")
    field_labels = {
        "type": lambda v: SUBJECT_STATES.get(v, "未收藏") if v is not None else "未收藏",
        "rate": lambda v: "未评分" if not v else f"{v}分",
        "comment": lambda v: "（空）" if not v else repr(v),
        "tags": lambda v: "（无）" if not v else "、".join(v),
        "private": lambda v: "仅自己可见" if v else "公开",
        "ep_status": lambda v: f"{0 if v is None else v}话",
        "vol_status": lambda v: f"{0 if v is None else v}卷",
    }
    names = {
        "type": "收藏状态",
        "rate": "评分",
        "comment": "短评",
        "tags": "个人标签",
        "private": "可见性",
        "ep_status": "话数进度",
        "vol_status": "卷数进度",
    }
    for key, after_val in changes.items():
        before_val = None if before is None else before.get(key)
        fmt = field_labels[key]
        lines.append(f"{names[key]}：{fmt(before_val)} → {fmt(after_val)}")
    return "\n".join(lines)


class SubjectCollectionStore:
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
        subject_id: int,
        subject_name: str,
        before: dict[str, Any] | None,
        changes: dict[str, Any],
        created_at: int,
        expires_at: int,
    ) -> str:
        plan_id = uuid4().hex
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """
                    INSERT INTO subject_collection_plans
                        (plan_id, account_id, subject_id, subject_name, before_json, changes_json,
                         created_at, expires_at, status, updated_at, detail)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'draft', ?, '')
                    """,
                    (
                        plan_id, account_id, subject_id, subject_name,
                        json.dumps(before, ensure_ascii=False),
                        json.dumps(changes, ensure_ascii=False),
                        created_at, expires_at, created_at,
                    ),
                )
        return plan_id

    def get_plan(self, plan_id: str, *, account_id: int) -> dict[str, Any]:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT * FROM subject_collection_plans WHERE plan_id = ?", (plan_id,)
            ).fetchone()
        if row is None:
            raise PlanError("未找到该条目收藏计划")
        if row["account_id"] != account_id:
            raise PlanError("该计划不属于当前登录账号")
        return {
            "plan_id": row["plan_id"],
            "account_id": row["account_id"],
            "subject_id": row["subject_id"],
            "subject_name": row["subject_name"],
            "before": json.loads(row["before_json"]),
            "changes": json.loads(row["changes_json"]),
            "created_at": row["created_at"],
            "expires_at": row["expires_at"],
            "status": row["status"],
            "updated_at": row["updated_at"],
            "detail": row["detail"],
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
    ) -> bool:
        if to_status not in COLLECTION_TRANSITIONS.get(from_status, set()):
            raise PlanError(f"不允许从 {from_status} 转换到 {to_status}")
        with closing(self._connect()) as conn:
            with conn:
                cursor = conn.execute(
                    """
                    UPDATE subject_collection_plans
                    SET status = ?, updated_at = ?, detail = ?
                    WHERE plan_id = ? AND account_id = ? AND status = ?
                    """,
                    (to_status, now, detail, plan_id, account_id, from_status),
                )
                return cursor.rowcount == 1


class SubjectCollectionPreview:
    def __init__(
        self,
        reader: CollectionReader,
        store: SubjectCollectionStore,
        clock: Callable[[], float] = time.time,
        subject_lookup: Callable[[int], dict[str, Any]] = get_subject,
    ):
        self.reader = reader
        self.store = store
        self.clock = clock
        self.subject_lookup = subject_lookup

    def create(
        self,
        subject_id: int,
        *,
        collection_type: int | None = None,
        rate: int | None = None,
        comment: str | None = None,
        tags: list[str] | None = None,
        private: bool | None = None,
        ep_status: int | None = None,
        vol_status: int | None = None,
        ttl_seconds: int = DEFAULT_TTL_SECONDS,
    ) -> dict[str, Any]:
        _positive(subject_id, "subject_id")
        if type(ttl_seconds) is not int or not 60 <= ttl_seconds <= 3600:
            raise ValueError("ttl_seconds 必须是 60 到 3600 的整数")
        changes = _validate_changes(
            collection_type=collection_type,
            rate=rate,
            comment=comment,
            tags=tags,
            private=private,
            ep_status=ep_status,
            vol_status=vol_status,
        )
        account_id = self.reader.get_me()["id"]
        current_raw: dict[str, Any] | None = None
        try:
            current_raw = self.reader.get_my_collection(subject_id)
        except AccountReadError as exc:
            if exc.status != 404:
                raise

        fetched_subject: dict[str, Any] | None = None
        if "ep_status" in changes or "vol_status" in changes:
            subject_type = current_raw.get("subject_type") if current_raw is not None else None
            if type(subject_type) is not int:
                try:
                    fetched_subject = self.subject_lookup(subject_id)
                except BangumiApiError as exc:
                    raise AccountReadError(f"无法核实条目 {subject_id}：{exc}") from None
                subject_type = fetched_subject.get("type")
            if subject_type != 1:
                raise ValueError(
                    "ep_status 和 vol_status 仅可用于书籍条目（type=1）；动画、三次元等剧集进度请使用章节进度工具"
                )

        before = _snapshot_collection(current_raw)
        if before is not None:
            subject_name = current_raw.get("name_cn") or current_raw.get("name") or f"条目 {subject_id}"  # type: ignore[union-attr]
        else:
            if fetched_subject is None:
                try:
                    fetched_subject = self.subject_lookup(subject_id)
                except BangumiApiError as exc:
                    raise AccountReadError(f"无法核实条目 {subject_id}：{exc}") from None
            subject_name = fetched_subject.get("name_cn") or fetched_subject.get("name") or f"条目 {subject_id}"

        if _matches_changes(before, changes):
            raise ValueError("该条目的收藏信息已经是目标状态，无需修改")

        now = int(self.clock())
        plan_id = self.store.create(
            account_id=account_id,
            subject_id=subject_id,
            subject_name=str(subject_name),
            before=before,
            changes=changes,
            created_at=now,
            expires_at=now + ttl_seconds,
        )
        return self.store.get_plan(plan_id, account_id=account_id)


class BangumiCollectionWriter:
    def __init__(self, settings: Settings):
        self.__token = settings.require_token()

    def upsert_subject_collection(self, subject_id: int, payload: dict[str, Any]) -> None:
        _positive(subject_id, "subject_id")
        if not payload:
            raise ValueError("修改内容不能为空")
        request = Request(
            BASE_URL + f"/v0/users/-/collections/{subject_id}",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            method="POST",
            headers={
                "Authorization": "Bearer " + self.__token,
                "User-Agent": USER_AGENT,
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
        )
        try:
            with build_opener(_NoRedirect()).open(request, timeout=TIMEOUT_SECONDS) as response:
                status = response.status
        except HTTPError as exc:
            status = exc.code
            exc.close()
            if 400 <= status < 500:
                raise WriteRejected(f"{_http_error(status)}（未修改）") from None
            raise WriteUncertain(f"Bangumi HTTP {status}：服务器错误，是否已修改未知") from None
        except AccountReadError:
            raise WriteUncertain("写入请求被重定向，是否已修改未知") from None
        except (URLError, TimeoutError, OSError):
            raise WriteUncertain("连接中断或超时，是否已修改未知") from None
        if status not in (200, 204):
            raise WriteUncertain(f"Bangumi HTTP {status}：非预期回复，是否已修改未知")


class SimulatedCollectionWriter:
    """Offline stand-in for BangumiCollectionWriter; tests only."""

    def __init__(self, outcome: str = "success", on_write: Callable[[int, dict[str, Any]], None] | None = None):
        self.outcome = outcome
        self.on_write = on_write
        self.calls = 0
        self.payloads: list[tuple[int, dict[str, Any]]] = []

    def upsert_subject_collection(self, subject_id: int, payload: dict[str, Any]) -> None:
        self.calls += 1
        self.payloads.append((subject_id, dict(payload)))
        if self.outcome == "rejected":
            raise WriteRejected("模拟：服务器拒绝（4xx）")
        if self.outcome == "server_error":
            raise WriteUncertain("模拟：服务器错误（5xx），是否已修改未知")
        if self.on_write:
            self.on_write(subject_id, dict(payload))
        if self.outcome == "lost_response":
            raise WriteUncertain("模拟：修改已生效但回复丢失")


class SubjectCollectionExecutionService:
    def __init__(
        self,
        reader: CollectionReader,
        store: SubjectCollectionStore,
        writer: CollectionWriter,
        clock: Callable[[], float] = time.time,
    ):
        self.reader = reader
        self.store = store
        self.writer = writer
        self.clock = clock

    def _load(self, plan_id: str) -> tuple[int, dict[str, Any], int]:
        account_id = self.reader.get_me()["id"]
        return account_id, self.store.get_plan(plan_id, account_id=account_id), int(self.clock())

    def _read_current(self, subject_id: int) -> dict[str, Any] | None:
        try:
            return _snapshot_collection(self.reader.get_my_collection(subject_id))
        except AccountReadError as exc:
            if exc.status == 404:
                return None
            raise

    def _expire_if_due(self, plan: dict[str, Any], account_id: int, now: int) -> None:
        if now >= plan["expires_at"]:
            self.store.transition(
                plan["plan_id"], account_id=account_id,
                from_status=plan["status"], to_status="expired", now=now, detail="到期未执行",
            )
            raise PlanError("计划已过期；请重新读取网站状态并创建新草稿")

    def get(self, plan_id: str) -> dict[str, Any]:
        """Return stored plan regardless of status (satisfies AgentSession PlanService)."""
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

        # Re-read before writing to catch conflicts.
        current = self._read_current(plan["subject_id"])
        if not _same_snapshot(current, plan["before"]):
            self.store.transition(plan_id, account_id=account_id, from_status="approved",
                                  to_status="rejected", now=now, detail="网站收藏状态已改变，未执行")
            return self.store.get_plan(plan_id, account_id=account_id)

        if not self.store.transition(plan_id, account_id=account_id, from_status="approved",
                                     to_status="executing", now=now):
            raise PlanError("计划已被其他操作消费，不会重复执行")

        try:
            self.writer.upsert_subject_collection(plan["subject_id"], plan["changes"])
        except WriteRejected as exc:
            self.store.transition(plan_id, account_id=account_id, from_status="executing",
                                  to_status="failed", now=int(self.clock()), detail=str(exc))
            return self.store.get_plan(plan_id, account_id=account_id)
        except WriteUncertain as exc:
            self.store.transition(plan_id, account_id=account_id, from_status="executing",
                                  to_status="unknown", now=int(self.clock()), detail=str(exc))
            return self.store.get_plan(plan_id, account_id=account_id)

        try:
            after = self._read_current(plan["subject_id"])
        except AccountReadError as exc:
            self.store.transition(plan_id, account_id=account_id, from_status="executing",
                                  to_status="unknown", now=int(self.clock()),
                                  detail=f"写入后读回失败：{exc}")
            return self.store.get_plan(plan_id, account_id=account_id)

        if _matches_changes(after, plan["changes"]):
            self.store.transition(plan_id, account_id=account_id, from_status="executing",
                                  to_status="verified", now=int(self.clock()),
                                  detail="服务器回复成功；条目收藏读回一致")
        else:
            self.store.transition(plan_id, account_id=account_id, from_status="executing",
                                  to_status="failed", now=int(self.clock()),
                                  detail="服务器回复成功，但读回状态与目标不一致")
        return self.store.get_plan(plan_id, account_id=account_id)

    def check(self, plan_id: str) -> dict[str, Any]:
        """Read-only reconciliation for unknown or interrupted plans."""
        account_id, plan, now = self._load(plan_id)
        if plan["status"] not in ("unknown", "executing"):
            raise PlanError(f"只有结果未知或执行中断的计划需要核对，当前状态：{plan['status']}")
        after = self._read_current(plan["subject_id"])
        if _matches_changes(after, plan["changes"]):
            self.store.transition(plan_id, account_id=account_id, from_status=plan["status"],
                                  to_status="verified", now=now, detail="只读核对一致")
        else:
            self.store.transition(plan_id, account_id=account_id, from_status=plan["status"],
                                  to_status="failed", now=now, detail="只读核对未生效")
        return self.store.get_plan(plan_id, account_id=account_id)
