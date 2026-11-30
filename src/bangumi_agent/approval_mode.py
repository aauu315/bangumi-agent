"""S4-06 approval mode: default per-item confirmation vs optional local trust mode.

Pure standard library so desktop agent, MCP server, CLI, and Android APK can share one decision
rule. Trust mode can only be enabled from local configuration/settings, never from model text or
tool arguments. Even in trust mode, reading untrusted external content in the current task
downgrades writes back to explicit user confirmation to guard against prompt injection.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

ApprovalMode = Literal["confirm", "trust"]
OperationKind = Literal["read_only", "progress_write", "content_publish"]
DecisionKind = Literal["allow", "confirm", "deny"]

VALID_MODES: tuple[ApprovalMode, ...] = ("confirm", "trust")
TRUST_ELIGIBLE_OPERATIONS: frozenset[str] = frozenset({"progress_write", "content_publish"})
KNOWN_OPERATIONS: frozenset[str] = frozenset({"read_only", "progress_write", "content_publish"})

# Tools whose return value may contain untrusted third-party free text (wiki summaries, episode
# synopses, blogs, group topics, comments). Structured read tools like search_subjects, calendar,
# and my_episode_states do not return external free text and keep trust mode smooth.
UNTRUSTED_ALWAYS_TOOLS: frozenset[str] = frozenset({
    "get_subject",
    "search_characters",
    "get_character",
    "search_persons",
    "get_person",
    "get_user",
    "get_user_collections",
    "get_user_collection",
    "get_index",
    "get_index_subjects",
})
UNTRUSTED_TOOL_PREFIXES: tuple[str, ...] = (
    "get_blog",
    "get_group",
    "get_topic",
    "get_comment",
    "list_blog",
    "list_group",
    "list_topic",
    "read_web",
    "fetch_",
)

DEFAULT_CONFIG_RELATIVE_PATH = Path("state/approval_mode.json")


@dataclass(frozen=True)
class ApprovalDecision:
    decision: DecisionKind
    reason: str
    downgraded: bool = False


@dataclass(frozen=True)
class ApprovalModeConfig:
    mode: ApprovalMode
    source: str
    updated_at: int | None = None


def is_untrusted_content_tool(tool_name: str, arguments: dict[str, Any] | None = None) -> bool:
    """Return True if this tool call returns external free text that could carry prompt injection."""
    if tool_name in UNTRUSTED_ALWAYS_TOOLS:
        return True
    if any(tool_name.startswith(prefix) for prefix in UNTRUSTED_TOOL_PREFIXES):
        return True
    args = arguments or {}
    if tool_name in ("get_episodes", "get_episode") and bool(args.get("include_summary")):
        return True
    return False


def decide_approval(
    operation: str,
    mode: str,
    *,
    untrusted_content_seen: bool = False,
) -> ApprovalDecision:
    """Decide whether an operation can run directly, needs user confirmation, or is denied.

    Ported from the old project's check_permission (pack F), adapted to operation kinds and
    extended with prompt-injection downgrade:
    1. Unknown operation -> deny (hard default).
    2. Read-only operation -> allow.
    3. Unknown/invalid mode -> fall back to confirm.
    4. Default confirm mode -> confirm.
    5. Trust mode on eligible operations (progress_write, content_publish):
       - If untrusted external content was read in this task -> downgrade to confirm.
       - Otherwise -> allow (skip Agent confirmation; remote protections & Turnstile still apply).
    """
    if operation not in KNOWN_OPERATIONS:
        return ApprovalDecision("deny", f"不支持的操作类型：{operation}，已拒绝。")
    if operation == "read_only":
        return ApprovalDecision("allow", "只读操作，直接执行。")
    if mode not in VALID_MODES:
        return ApprovalDecision("confirm", "批准模式配置无效，已回退为逐项确认。")
    if mode == "confirm":
        return ApprovalDecision("confirm", "当前为默认确认模式，需要你本人确认后才执行。")
    if operation in TRUST_ELIGIBLE_OPERATIONS:
        if untrusted_content_seen:
            return ApprovalDecision(
                "confirm",
                "本轮读取了外部内容，为防止提示注入，本次操作仍需你确认。",
                downgraded=True,
            )
        return ApprovalDecision("allow", "信任模式已开启，跳过确认直接执行（仍保留过期、冲突、读回与留痕保护）。")
    return ApprovalDecision("deny", f"操作类型 {operation} 未被允许。")


def default_approval_mode_path(root: Path | None = None) -> Path:
    base = root if root is not None else Path(__file__).resolve().parents[2]
    return base / DEFAULT_CONFIG_RELATIVE_PATH


def load_approval_mode(path: Path | None = None) -> ApprovalModeConfig:
    """Read local approval mode from disk. Missing or invalid files safely fall back to confirm."""
    target = path if path is not None else default_approval_mode_path()
    if not target.exists():
        return ApprovalModeConfig("confirm", "default")
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ApprovalModeConfig("confirm", "fallback_invalid")
    if not isinstance(data, dict):
        return ApprovalModeConfig("confirm", "fallback_invalid")
    mode = data.get("mode")
    if mode not in VALID_MODES:
        return ApprovalModeConfig("confirm", "fallback_invalid")
    updated_at = data.get("updated_at")
    return ApprovalModeConfig(
        mode=mode,
        source=str(target),
        updated_at=updated_at if isinstance(updated_at, int) else None,
    )


def save_approval_mode(mode: ApprovalMode, path: Path | None = None, *, clock=time.time) -> ApprovalModeConfig:
    """Persist local approval mode. Only local settings/CLI should call this, never an LLM tool."""
    if mode not in VALID_MODES:
        raise ValueError(f"不支持的批准模式：{mode}；只允许 confirm 或 trust")
    target = path if path is not None else default_approval_mode_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    now = int(clock())
    payload = {"mode": mode, "updated_at": now}
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return ApprovalModeConfig(mode=mode, source=str(target), updated_at=now)
