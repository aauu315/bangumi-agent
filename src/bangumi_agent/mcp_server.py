"""Public and account reads, a local preview, and one write that only the user's popup answer can start."""

from contextlib import contextmanager
import threading
import time
from typing import Annotated, Any
import weakref

from mcp.server import MCPServer
from mcp.server.mcpserver import AcceptedElicitation, Context, Elicit, ElicitationResult, Resolve
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field

from bangumi_agent import api_client

UNTRUSTED_TAINT_TTL_SECONDS = 300.0
_TAINT_LOCK = threading.Lock()
_direct_taint: weakref.WeakKeyDictionary[Any, float] = weakref.WeakKeyDictionary()
_process_taint_at: float | None = None


def _direct_dispatcher(ctx: Context[Any, Any] | None) -> Any | None:
    """For in-memory Client(mcp), extract the per-Client DirectDispatcher so tests never bleed taint."""
    if ctx is None or ctx.request_context is None:
        return None
    outbound = getattr(ctx.request_context.session, "_request_outbound", None)
    inner = getattr(outbound, "_inner", outbound)
    back_req = getattr(inner, "_back_request", None)
    for cell in getattr(back_req, "__closure__", None) or ():
        obj = cell.cell_contents
        if type(obj).__name__ == "DirectDispatcher":
            return obj
    return None


def _mark_session_tainted(ctx: Context[Any, Any] | None) -> None:
    global _process_taint_at
    if ctx is None or ctx.request_context is None:
        return
    now = time.monotonic()
    dispatcher = _direct_dispatcher(ctx)
    with _TAINT_LOCK:
        if dispatcher is not None:
            _direct_taint[dispatcher] = now
        else:
            _process_taint_at = now


def _is_session_tainted(ctx: Context[Any, Any] | None) -> bool:
    global _process_taint_at
    if ctx is None or ctx.request_context is None:
        return False
    now = time.monotonic()
    dispatcher = _direct_dispatcher(ctx)
    with _TAINT_LOCK:
        if dispatcher is not None:
            ts = _direct_taint.get(dispatcher)
            if ts is None:
                return False
            if now - ts >= UNTRUSTED_TAINT_TTL_SECONDS:
                _direct_taint.pop(dispatcher, None)
                return False
            return True
        if _process_taint_at is None:
            return False
        if now - _process_taint_at >= UNTRUSTED_TAINT_TTL_SECONDS:
            _process_taint_at = None
            return False
        return True


def _clear_session_taint(ctx: Context[Any, Any] | None) -> None:
    global _process_taint_at
    if ctx is None or ctx.request_context is None:
        return
    dispatcher = _direct_dispatcher(ctx)
    with _TAINT_LOCK:
        if dispatcher is not None:
            _direct_taint.pop(dispatcher, None)
        else:
            _process_taint_at = None


class _TaintAwareMCPServer(MCPServer):
    async def call_tool(self, name: str, arguments: dict[str, Any], context: Context[Any, Any] | None = None):
        result = await super().call_tool(name, arguments, context=context)
        if context is not None and not getattr(result, "is_error", False):
            from .approval_mode import is_untrusted_content_tool

            if is_untrusted_content_tool(name, arguments):
                _mark_session_tainted(context)
        return result


mcp = _TaintAwareMCPServer("Bangumi Agent")

READ_ONLY_TOOL = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=True,
)
PREVIEW_TOOL = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=False,
    open_world_hint=True,
)
EXECUTE_TOOL = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=True,
)

# Parameters several tools share. These descriptions reach the model through the tool schema.
SubjectId = Annotated[int, Field(description="条目ID，来自搜索结果或条目链接；不是章节ID，也不是第几集", gt=0)]
Offset = Annotated[int, Field(description="跳过的记录数，不是页码", ge=0)]
EpisodeType = Annotated[int | None, Field(
    description="章节种类：0本篇、1特别篇、2 OP、3 ED、4预告宣传、5 MAD、6其他；null表示全部", ge=0, le=6)]
OptionalSubjectType = Annotated[int | None, Field(
    description="按条目类型筛选：1书籍、2动画、3音乐、4游戏、6三次元；不传为全部")]
OptionalCollectionType = Annotated[int | None, Field(
    description="按收藏状态筛选：1想看、2看过、3在看、4搁置、5抛弃；不传为全部", ge=1, le=5)]


@mcp.tool(annotations=READ_ONLY_TOOL)
def search_subjects(
    keyword: Annotated[str, Field(description="搜索关键词，不能是空白")],
    limit: Annotated[int, Field(description="本次最多返回多少条", ge=1, le=20)] = 10,
    offset: Offset = 0,
) -> dict:
    """按关键词搜索公开的 Bangumi 条目，返回一页候选。

    适用于用户提供作品名称或关键词、尚不知道条目 ID 的情况。
    返回 total、limit、offset 和 data；data 中每项包含 id、name、name_cn、type、
    meta_tags（维基维护标签）、tags（带计数的用户标签，最多前 10 个）和 url。
    搜索可能返回同名作品及不同类型条目，应结合名称和类型确认目标；
    无法确定时询问用户，再用 get_subject 查询详情。
    本工具只读，无需账户凭据，不修改收藏。
    """
    try:
        return api_client.search_subjects(keyword, limit, offset)
    except (ValueError, api_client.BangumiApiError) as exc:
        raise ToolError(str(exc)) from exc


@mcp.tool(annotations=READ_ONLY_TOOL)
def get_subject(subject_id: SubjectId) -> dict:
    """按 Bangumi 条目 ID 查询公开详情。

    返回名称、类型、简介、日期、集数（eps）、书籍册数（volumes）、总章节数（total_episodes）、评分、排名、图片、
    meta_tags（维基维护标签）、tags（带计数的用户标签，最多前 20 个）和条目链接等字段；部分字段可能为空。
    需要判断作品题材或筛选标签时，可结合 meta_tags、tags 与简介；若某条详情请求失败，
    应向用户如实说明该条目无法确认，不要猜测标签。
    eps、volumes 和 total_episodes 是作品信息，不是本人的观看或阅读进度。
    本工具只读，无需账户凭据，不查询或修改个人收藏。
    条目不存在或请求失败时返回工具错误，不能当作查询成功。
    """
    try:
        return api_client.get_subject(subject_id)
    except (ValueError, api_client.BangumiApiError) as exc:
        raise ToolError(str(exc)) from exc


@mcp.tool(annotations=PREVIEW_TOOL)
def preview_episode_watched(
    subject_id: SubjectId,
    episode_id: Annotated[int, Field(description="章节ID，来自get_episodes；不是第几集", gt=0)],
) -> dict:
    """只读核对本人收藏及章节归属，创建单章节准备标记看过的本地草稿。

    仅在用户明确选定目标后调用；默认使用本机.secrets/bangumi-token.txt，
    不接受或要求用户在聊天传Token。计划有效期15分钟，保存账号、修改前后状态。
    返回创建时的快照，不代表当前实时状态。本工具不会批准或执行修改；
    已看过、未收藏条目或跨条目章节将拒绝。只写本地SQLite，不修改Bangumi。
    """
    from pathlib import Path
    import sqlite3
    from .account_client import AccountClient, AccountReadError
    from .settings import Settings
    from .storage import PlanStore
    from .progress import ProgressPreview

    root = Path(__file__).resolve().parents[2]
    try:
        client = AccountClient(Settings.from_token_file(root / ".secrets/bangumi-token.txt"))
        plan = ProgressPreview(client, PlanStore(root / "state/progress.sqlite3")).create(
            subject_id, episode_id,
        )
        return {**plan, "remote_write_performed": False, "snapshot_only": True}
    except (ValueError, AccountReadError) as exc:
        raise ToolError(str(exc)) from None
    except (sqlite3.Error, OSError):
        raise ToolError("本地数据库无法读取或保存") from None
    except Exception:
        raise ToolError("预览失败；已隐藏原始异常，请运行离线测试检查") from None


@mcp.tool(annotations=PREVIEW_TOOL)
def preview_watched_up_to(
    subject_id: SubjectId,
    episode_id: Annotated[int, Field(description="用户看到的那一集的章节ID，来自get_episodes；不是第几集", gt=0)],
) -> dict:
    """创建“看到第N集”的本地草稿，用于“我看到第8集了”“这部前8集都看了”。只标记单独一集用preview_episode_watched。

    程序按网站“看到”的规则选集：只算本篇；第1集到这一集中未收藏和想看的改成看过；已看过、已抛弃的跳过并列出。
    确定是哪一集：一般按本季序号（ep）；数字明显超出本季时按总序号（sort）；不确定就问用户。
    多季作品优先选用户标记为在看的那一季，第一季已看过时用户说的通常是后面一季。
    返回items（要改的集和修改前状态）、skipped（跳过的集）。默认使用本机Token。
    本工具不会批准或执行修改，只写本地SQLite；执行用execute_episode_plan。
    """
    with _safe_tool_errors():
        plan = _progress_preview().create_up_to(subject_id, episode_id)
        return {**plan, "remote_write_performed": False, "snapshot_only": True}


@mcp.tool(annotations=PREVIEW_TOOL)
def preview_episode_change(
    subject_id: SubjectId,
    episode_ids: Annotated[list[int], Field(
        description="要改的章节ID列表，来自get_episodes；一个ID就是改一集，最多50个，都要属于这部作品；不是第几集",
        min_length=1, max_length=50)],
    target_state: Annotated[int, Field(description="目标状态：0未收藏、1想看、2看过、3抛弃", ge=0, le=3)],
) -> dict:
    """创建把指定几集改成某个状态的本地草稿，用于“把第3集标成抛弃”“撤销第5集的看过”“这几集改回想看”。

    撤销就是把状态改回去，用本工具。用户说“看到第N集”时用preview_watched_up_to，它会按规则选集。
    OP、ED、SP也可以改。有ID不属于这部作品时整份计划被拒绝；已是目标状态的集会跳过并列出；作品要已收藏，抛弃等状态也可以改，弹窗会显示条目状态。
    返回items（要改的集和修改前状态）、skipped（跳过的集）、subject_type（条目收藏状态：1想看、2看过、3在看、4搁置、5抛弃）。默认使用本机Token。
    本工具不会批准或执行修改，只写本地SQLite；执行用execute_episode_plan。
    """
    with _safe_tool_errors():
        plan = _progress_preview().create_change(subject_id, episode_ids, target_state)
        return {**plan, "remote_write_performed": False, "snapshot_only": True}


NO_POPUP = "当前客户端无法弹窗确认，未修改Bangumi；可在本机用 progress_preview.py approve 和 execute 完成"
POPUP_BUSY = ("当前已有另一份计划正在等待你在弹窗中确认，本次未发出第二个弹窗以避免表单冲突失效；"
              "请先完成当前弹窗确认，再逐个顺序调用执行工具，不要并行调用多个执行工具")
POPUP_LOCK_TTL_SECONDS = 120.0
_POPUP_LOCK = threading.Lock()
_active_popup: tuple[str, float] | None = None


def _acquire_popup_slot(plan_id: str) -> None:
    """Ensure at most one MCP elicitation popup is pending at a time across concurrent tool calls."""
    global _active_popup
    now = time.monotonic()
    with _POPUP_LOCK:
        if _active_popup is not None:
            active_id, started = _active_popup
            if now - started < POPUP_LOCK_TTL_SECONDS and active_id != plan_id:
                raise ToolError(POPUP_BUSY)
        _active_popup = (plan_id, now)


def _release_popup_slot(plan_id: str) -> None:
    global _active_popup
    with _POPUP_LOCK:
        if _active_popup is not None and _active_popup[0] == plan_id:
            _active_popup = None


def _omit_root_title(schema: dict) -> None:
    schema.pop("title", None)


class EpisodeApproval(BaseModel):
    # Codex Desktop on Windows rejects a root "title" and answers cancel with no popup
    # (openai/codex#46003), so send only the property-level labels.
    model_config = ConfigDict(json_schema_extra=_omit_root_title)

    confirm: bool = Field(default=True, title="确认修改", description="确认执行上面这一次修改")


def _execution_service():
    from pathlib import Path
    from .account_client import AccountClient
    from .confirmation import ExecutionService
    from .episode_writer import BangumiEpisodeWriter
    from .settings import Settings
    from .storage import PlanStore

    root = Path(__file__).resolve().parents[2]
    settings = Settings.from_token_file(root / ".secrets/bangumi-token.txt")
    return ExecutionService(AccountClient(settings), PlanStore(root / "state/progress.sqlite3"),
                            BangumiEpisodeWriter(settings))


@contextmanager
def _safe_tool_errors():
    """Turn failures into short tool errors; raw exceptions could carry the token."""
    import sqlite3
    from .account_client import AccountReadError

    try:
        yield
    except ToolError:
        raise
    except (ValueError, AccountReadError) as exc:
        raise ToolError(str(exc)) from None
    except (sqlite3.Error, OSError):
        raise ToolError("本地数据库无法读取或保存") from None
    except Exception:
        raise ToolError("执行失败；已隐藏原始异常，请在本机运行status查看计划状态") from None


def _approval_mode():
    from .approval_mode import load_approval_mode

    return load_approval_mode().mode


def _ask_user(plan_id: str, ctx: Context) -> Elicit[EpisodeApproval] | EpisodeApproval:
    """Runs before the tool body. The SDK sends the popup and fills in the user's answer."""
    from .approval_mode import decide_approval
    from .confirmation import approval_message

    decision = decide_approval("progress_write", _approval_mode(), untrusted_content_seen=_is_session_tainted(ctx))
    if decision.decision == "allow":
        with _safe_tool_errors():
            _execution_service().plan_for_approval(plan_id)
        return EpisodeApproval(confirm=True)
    if decision.decision == "deny":
        raise ToolError(decision.reason)
    capabilities = ctx.client_capabilities
    popup = capabilities.elicitation if capabilities else None
    if popup is None or (popup.form is None and popup.url is not None):
        raise ToolError(NO_POPUP)
    with _safe_tool_errors():
        plan = _execution_service().plan_for_approval(plan_id)
    _acquire_popup_slot(plan_id)
    msg = approval_message(plan)
    if decision.downgraded:
        msg = f"【提示注入防护：本连接已读取外部内容，信任模式本次仍需你确认】\n{msg}"
    return Elicit(msg, EpisodeApproval)


@mcp.tool(annotations=EXECUTE_TOOL)
def execute_episode_plan(
    plan_id: Annotated[str, Field(description="计划ID，来自preview_episode_watched")],
    answer: Annotated[ElicitationResult[EpisodeApproval], Resolve(_ask_user)],
    ctx: Context,
) -> dict:
    """请用户确认并执行一份已创建的预览计划，把其中的章节改成计划里的目标状态。

    注意：一次只能执行一份计划，有多份计划时必须逐个顺序调用，禁止在同一回复里并行调用多个执行工具。
    默认模式下会让客户端直接向用户弹窗显示具体修改，只有用户本人点击确认才会写入Bangumi；
    不能代替用户确认，转述用户的同意也不算确认。若用户已在本地设置开启信任模式，会跳过弹窗直接执行，
    但仍保留过期、冲突、单次消费和写后读回检查。未确认或客户端不支持弹窗时不写入。
    popup_result为decline或cancel时，也可能是客户端没有显示弹窗就自动回答，不要说成用户拒绝，
    请询问用户是否看到了弹窗。写入后读回核对，返回status：verified已核实；failed未生效；
    unknown结果未知，不要重试，请用户在本机运行check核对；partial部分完成，items中每集的result为
    applied已改、not_applied没改成、changed_elsewhere被其他操作改动（不要覆盖），把具体集数告诉用户；
    用户要补上时重新创建预览。
    """
    from .approval_mode import decide_approval

    _release_popup_slot(plan_id)
    mode = _approval_mode()
    was_tainted = _is_session_tainted(ctx)
    if not (isinstance(answer, AcceptedElicitation) and answer.data.confirm):
        return {"plan_id": plan_id, "popup_result": answer.action, "write_attempted": False, "approval_mode": mode}
    dec = decide_approval("progress_write", mode, untrusted_content_seen=was_tainted)
    popup_result = "skipped_trust_mode" if dec.decision == "allow" else "accept"
    if was_tainted:
        _clear_session_taint(ctx)
    with _safe_tool_errors():
        out = {**_execution_service().approve_and_execute(plan_id), "popup_result": popup_result,
               "write_attempted": True, "approval_mode": mode}
        if dec.downgraded:
            out["downgraded_from_trust"] = True
        return out


def _public_read(read, *args) -> dict:
    with _safe_tool_errors():
        try:
            return read(*args)
        except api_client.BangumiApiError as exc:
            raise ToolError(str(exc)) from None


def _progress_preview():
    from pathlib import Path
    from .progress import ProgressPreview
    from .storage import PlanStore

    root = Path(__file__).resolve().parents[2]
    return ProgressPreview(_account_client(), PlanStore(root / "state/progress.sqlite3"))


def _optional_token() -> str | None:
    from pathlib import Path
    from .settings import MissingTokenError, Settings

    root = Path(__file__).resolve().parents[2]
    try:
        return Settings.from_token_file(root / ".secrets/bangumi-token.txt").require_token()
    except (MissingTokenError, OSError):
        return None


def _account_client():
    from pathlib import Path
    from .account_client import AccountClient
    from .settings import Settings

    root = Path(__file__).resolve().parents[2]
    return AccountClient(Settings.from_token_file(root / ".secrets/bangumi-token.txt"))


@mcp.tool(annotations=READ_ONLY_TOOL)
def get_episodes(
    subject_id: SubjectId,
    limit: Annotated[int, Field(description="本次最多返回多少集", ge=1, le=40)] = 40,
    offset: Offset = 0,
    episode_type: EpisodeType = 0,
    include_summary: Annotated[bool, Field(description="是否返回单集简介；很占篇幅，用户问剧情时才打开")] = False,
) -> dict:
    """查询一个条目的章节列表，用来把“第几集”换成标记进度需要的章节ID。

    不含个人观看状态；要看本人看到哪一集用get_my_episode_states。
    返回total、next_offset和data；data每项含episode_id、episode_type（章节种类，取值同参数）、sort（总序号；SP可能是18.5这样的小数，OP、ED从1单独计）、ep（本季第几集，非本篇为0）、
    name、name_cn、airdate、duration。长篇作品用offset直接跳到附近，例如本篇第500集用offset=499附近。
    本工具只读，无需账户凭据。
    """
    return _public_read(api_client.list_episodes, subject_id, limit, offset, episode_type, include_summary)


@mcp.tool(annotations=READ_ONLY_TOOL)
def get_calendar(
    weekday: Annotated[int | None, Field(description="1星期一～7星期日；不传表示今天（按本机日期）", ge=1, le=7)] = None,
) -> dict:
    """查询某一天正在放送的动画，用于“今天播什么”“周三有什么新番”。

    返回weekday、weekday_cn、total和data；data每项含subject_id、name、name_cn、air_date（开播日）、
    score、url。这是每周放送表，不含作品标签，也不是某一集的具体更新时间。
    需要按题材/标签筛选当天放送（如“今天播的校园动画”）时，先查放送表拿到subject_id，
    再按ID调用get_subject查看meta_tags、tags和简介；常规放送查询只需调用本工具一次。
    本工具只读，无需账户凭据。
    """
    return _public_read(api_client.get_calendar, weekday)


@mcp.tool(annotations=READ_ONLY_TOOL)
def get_subject_characters(
    subject_id: SubjectId,
    limit: Annotated[int, Field(description="本次最多返回多少个角色", ge=1, le=50)] = 20,
    offset: Offset = 0,
) -> dict:
    """查询条目的角色和配音演员，用于“这部有哪些角色”“某角色是谁配的”。

    制作人员（导演、编剧等）用get_subject_persons。
    返回total、next_offset和data；data每项含character_id、name、relation（主角、配角等）、
    actors（person_id、name）。本工具只读，无需账户凭据。
    """
    return _public_read(api_client.get_subject_characters, subject_id, limit, offset)


@mcp.tool(annotations=READ_ONLY_TOOL)
def get_subject_persons(
    subject_id: SubjectId,
    relation: Annotated[str | None, Field(description="职位关键词，按包含匹配，例如“导演”“脚本”“动画制作”")] = None,
    limit: Annotated[int, Field(description="本次最多返回多少人", ge=1, le=50)] = 30,
    offset: Offset = 0,
) -> dict:
    """查询条目的制作人员，用于“导演是谁”“谁写的脚本”“哪家公司做的”。

    配音演员用get_subject_characters。人员可能有几百条，能确定职位时请传relation筛选。
    返回total、next_offset和data；data每项含person_id、name、relation、eps（参与集数，可能为空）。
    本工具只读，无需账户凭据。
    """
    return _public_read(api_client.get_subject_persons, subject_id, relation, limit, offset)


@mcp.tool(annotations=READ_ONLY_TOOL)
def get_subject_relations(subject_id: SubjectId) -> dict:
    """查询与条目相关联的其他条目，用于“有没有续作”“前传是哪部”“原作是什么”。

    返回total和data；data每项含subject_id、name、name_cn、relation（续集、前传、书籍等）、
    type（1书籍、2动画、3音乐、4游戏、6三次元）、url。本工具只读，无需账户凭据。
    """
    return _public_read(api_client.get_subject_relations, subject_id)


@mcp.tool(annotations=READ_ONLY_TOOL)
def get_my_collections(
    collection_type: Annotated[int, Field(description="收藏状态：1想看、2看过、3在看、4搁置、5抛弃", ge=1, le=5)] = 3,
    subject_type: Annotated[int, Field(description="条目类型：1书籍、2动画、3音乐、4游戏、6三次元")] = 2,
    limit: Annotated[int, Field(description="本次最多返回多少条", ge=1, le=50)] = 20,
    offset: Offset = 0,
    include_comment: Annotated[bool, Field(description="是否同时返回短评、评分、标签和私密标记；用户问到时才打开")] = False,
) -> dict:
    """查询当前Token本人的收藏列表，用于“我在看什么”“我想看什么”“我看过哪些”。用户询问我看到第几集类似问题应使用“get_my_episode_states”

    返回total、complete、next_offset和data；data每项含subject_id、name、name_cn、ep_status（一共看过的集数，会包括OP、ED等非正片，涉及到用户可能不按顺序看以及非正片标记的问题，所以本参数不能体现用户看到第几集）、
    vol_status、url。需要本机Token（不用用户在聊天里提供），只读，不修改收藏。
    """
    with _safe_tool_errors():
        return _account_client().get_my_collections(limit, offset, subject_type, collection_type,
                                                    include_comment)


@mcp.tool(annotations=READ_ONLY_TOOL)
def get_my_collection(subject_id: SubjectId) -> dict:
    """查询当前Token本人对某一部作品的收藏记录，用于“这部我收藏了吗”“我给这部写过短评吗”“我给这部打了几分”“这部一共标了几集”。

    用户询问我看到第几集、下一集是哪集，应使用get_my_episode_states。
    返回subject_id、type（收藏状态：1想看、2看过、3在看、4搁置、5抛弃）、name、ep_status（一共看过的集数，会包括OP、ED等非正片，不能体现用户看到第几集）、
    vol_status、comment（短评）、rate（评分，0表示未评分）、tags、private（是否私密）、url。
    没有收藏时返回工具错误。需要本机Token（不用用户在聊天里提供），只读，不修改收藏。
    """
    with _safe_tool_errors():
        return _account_client().get_my_collection(subject_id)


@mcp.tool(annotations=READ_ONLY_TOOL)
def get_my_episode_states(
    subject_id: SubjectId,
    limit: Annotated[int, Field(description="本次最多返回多少集", ge=1, le=50)] = 40,
    offset: Offset = 0,
    episode_type: EpisodeType = 0,
    include_summary: Annotated[bool, Field(description="是否返回单集简介；很占篇幅，用户问剧情时才打开")] = False,
) -> dict:
    """查询当前Token本人在某条目每一集的观看状态，用于“这部我看到第几集”“下一集是哪集”。

    条目必须已收藏，否则报错。
    返回total、complete、next_offset和data；data每项含episode_id、type（观看状态：0未收藏、1想看、2看过、3抛弃）、
    episode_type（章节种类：0本篇、1特别篇、2 OP、3 ED、4预告宣传、5 MAD、6其他）、sort、ep、name、name_cn。
    需要本机Token（不用用户在聊天里提供），只读，不修改收藏；要标记看过用preview_episode_watched。
    """
    with _safe_tool_errors():
        return _account_client().get_my_episode_states(subject_id, limit, offset, episode_type,
                                                       include_summary)


def _collection_preview():
    from pathlib import Path
    from .subject_collection import SubjectCollectionPreview, SubjectCollectionStore

    root = Path(__file__).resolve().parents[2]
    return SubjectCollectionPreview(_account_client(), SubjectCollectionStore(root / "state/progress.sqlite3"))


def _collection_execution_service():
    from pathlib import Path
    from .account_client import AccountClient
    from .settings import Settings
    from .subject_collection import (
        BangumiCollectionWriter,
        SubjectCollectionExecutionService,
        SubjectCollectionStore,
    )

    root = Path(__file__).resolve().parents[2]
    settings = Settings.from_token_file(root / ".secrets/bangumi-token.txt")
    return SubjectCollectionExecutionService(
        AccountClient(settings),
        SubjectCollectionStore(root / "state/progress.sqlite3"),
        BangumiCollectionWriter(settings),
    )


def _ask_user_collection(plan_id: str, ctx: Context) -> Elicit[EpisodeApproval] | EpisodeApproval:
    """Runs before execute_subject_collection_plan. Shares approval_mode with episode plans."""
    from .approval_mode import decide_approval
    from .subject_collection import collection_approval_message

    decision = decide_approval("progress_write", _approval_mode(), untrusted_content_seen=_is_session_tainted(ctx))
    if decision.decision == "allow":
        with _safe_tool_errors():
            _collection_execution_service().plan_for_approval(plan_id)
        return EpisodeApproval(confirm=True)
    if decision.decision == "deny":
        raise ToolError(decision.reason)
    capabilities = ctx.client_capabilities
    popup = capabilities.elicitation if capabilities else None
    if popup is None or (popup.form is None and popup.url is not None):
        raise ToolError(NO_POPUP)
    with _safe_tool_errors():
        plan = _collection_execution_service().plan_for_approval(plan_id)
    _acquire_popup_slot(plan_id)
    msg = collection_approval_message(plan)
    if decision.downgraded:
        msg = f"【提示注入防护：本连接已读取外部内容，信任模式本次仍需你确认】\n{msg}"
    return Elicit(msg, EpisodeApproval)


CharacterId = Annotated[int, Field(description="角色ID，来自search_characters或get_subject_characters", gt=0)]
PersonId = Annotated[int, Field(description="人物ID（声优/导演/制作公司等），来自search_persons或get_subject_persons", gt=0)]


@mcp.tool(annotations=READ_ONLY_TOOL)
def browse_subjects(
    subject_type: Annotated[int, Field(description="条目类型：1书籍、2动画、3音乐、4游戏、6三次元")] = 2,
    cat: Annotated[int | None, Field(description="条目细分分类编号，可不传", ge=0)] = None,
    sort: Annotated[str | None, Field(description="排序方式：date（按日期）或 rank（按排名）")] = None,
    year: Annotated[int | None, Field(description="年份，例如 2026", ge=1900, le=2100)] = None,
    month: Annotated[int | None, Field(description="月份，1～12", ge=1, le=12)] = None,
    platform: Annotated[str | None, Field(description="平台，仅游戏类型有效，例如 PC、Switch")] = None,
    series: Annotated[bool | None, Field(description="是否系列，仅书籍类型有效")] = None,
    limit: Annotated[int, Field(description="本次最多返回多少条", ge=1, le=20)] = 10,
    offset: Offset = 0,
) -> dict:
    """按类型、年份/月份、平台和排序浏览公开条目，用于“2026年1月有哪些动画”“动画排行榜前10”。

    按关键词找具体作品请用search_subjects。
    返回total、limit、offset、next_offset和data；每项含id、name、name_cn、type、date、score、rank、
    meta_tags、tags（前10个）和url。本工具只读，无需账户凭据。
    """
    return _public_read(api_client.browse_subjects, subject_type, cat, sort, year, month, platform,
                        series, limit, offset)


@mcp.tool(annotations=READ_ONLY_TOOL)
def search_characters(
    keyword: Annotated[str, Field(description="角色搜索关键词，不能是空白")],
    limit: Annotated[int, Field(description="本次最多返回多少条", ge=1, le=20)] = 10,
    offset: Offset = 0,
) -> dict:
    """按关键词搜索公开角色，用于尚不知道角色ID时查找角色候选。

    返回total、limit、offset、next_offset和data；每项含character_id、name、name_cn（简体中文名）、type、summary和url。
    查某部作品的角色列表请用get_subject_characters。本工具只读，无需账户凭据。
    """
    return _public_read(api_client.search_characters, keyword, limit, offset)


@mcp.tool(annotations=READ_ONLY_TOOL)
def get_character(character_id: CharacterId) -> dict:
    """按角色ID查询角色详情，用于“这个角色是谁”“角色简介和生日”。

    返回character_id、name、name_cn（简体中文名）、type、summary、gender、birth_year、birth_mon、birth_day、blood_type和url。
    查出场作品用get_character_subjects，查配音演员用get_character_persons。本工具只读，无需账户凭据。
    """
    return _public_read(api_client.get_character, character_id)


@mcp.tool(annotations=READ_ONLY_TOOL)
def get_character_subjects(
    character_id: CharacterId,
    limit: Annotated[int, Field(description="本次最多返回多少条", ge=1, le=50)] = 20,
    offset: Offset = 0,
) -> dict:
    """查询角色出场或关联的作品列表，用于“这个角色在哪几部作品里出现过”。

    返回total、next_offset和data；每项含subject_id、name、name_cn、staff（主角/配角等）和url。
    本工具只读，无需账户凭据。
    """
    return _public_read(api_client.get_character_subjects, character_id, limit, offset)


@mcp.tool(annotations=READ_ONLY_TOOL)
def get_character_persons(
    character_id: CharacterId,
    limit: Annotated[int, Field(description="本次最多返回多少条", ge=1, le=50)] = 20,
    offset: Offset = 0,
) -> dict:
    """查询角色的配音演员和关联人物，用于“这个角色是谁配音的”。

    返回total、next_offset和data；每项含person_id、name、subject_id、subject_name、subject_name_cn、staff和url。
    本工具只读，无需账户凭据。
    """
    return _public_read(api_client.get_character_persons, character_id, limit, offset)


@mcp.tool(annotations=READ_ONLY_TOOL)
def search_persons(
    keyword: Annotated[str, Field(description="人物或公司搜索关键词，不能是空白")],
    career: Annotated[list[str] | None, Field(description="可选职业筛选，如 ['seiyu']、['director']、['producer']")] = None,
    limit: Annotated[int, Field(description="本次最多返回多少条", ge=1, le=20)] = 10,
    offset: Offset = 0,
) -> dict:
    """按关键词搜索声优、导演、作者或动画制作公司等人物条目。

    返回total、limit、offset、next_offset和data；每项含person_id、name、name_cn（简体中文名）、type、career、summary和url。
    查某部作品的制作人员请用get_subject_persons。本工具只读，无需账户凭据。
    """
    return _public_read(api_client.search_persons, keyword, career, limit, offset)


@mcp.tool(annotations=READ_ONLY_TOOL)
def get_person(person_id: PersonId) -> dict:
    """按人物ID查询声优、制作人或制作公司详情。

    返回person_id、name、name_cn（简体中文名）、type、career、summary、gender、birth_year、birth_mon、birth_day和url。
    查参与作品用get_person_subjects，查配音角色用get_person_characters。本工具只读，无需账户凭据。
    """
    return _public_read(api_client.get_person, person_id)


@mcp.tool(annotations=READ_ONLY_TOOL)
def get_person_subjects(
    person_id: PersonId,
    limit: Annotated[int, Field(description="本次最多返回多少条", ge=1, le=50)] = 20,
    offset: Offset = 0,
) -> dict:
    """查询某位导演、声优、作者或制作公司参与过的作品列表。

    返回total、next_offset和data；每项含subject_id、name、name_cn、staff（职位）和url。
    本工具只读，无需账户凭据。
    """
    return _public_read(api_client.get_person_subjects, person_id, limit, offset)


@mcp.tool(annotations=READ_ONLY_TOOL)
def get_person_characters(
    person_id: PersonId,
    limit: Annotated[int, Field(description="本次最多返回多少条", ge=1, le=50)] = 20,
    offset: Offset = 0,
) -> dict:
    """查询某位声优配音过或关联的角色列表，用于“某某配过哪些角色”。

    返回total、next_offset和data；每项含character_id、name、subject_id、subject_name、subject_name_cn、staff和url。
    本工具只读，无需账户凭据。
    """
    return _public_read(api_client.get_person_characters, person_id, limit, offset)


@mcp.tool(annotations=PREVIEW_TOOL)
def preview_subject_collection(
    subject_id: SubjectId,
    collection_type: Annotated[int | None, Field(description="收藏状态：1想看、2看过、3在看、4搁置、5抛弃；不改则不传", ge=1, le=5)] = None,
    rate: Annotated[int | None, Field(description="评分：0～10（0表示清除评分）；不改则不传", ge=0, le=10)] = None,
    comment: Annotated[str | None, Field(description="短评内容（传空字符串可清空）；不改则不传")] = None,
    tags: Annotated[list[str] | None, Field(description="个人标签列表（每项不能含空格，传空列表可清空）；不改则不传")] = None,
    private: Annotated[bool | None, Field(description="是否仅自己可见；不改则不传")] = None,
    ep_status: Annotated[int | None, Field(description="书籍已读话数（非负整数）；仅书籍条目 type=1 可用，动画等剧集请用章节进度工具", ge=0)] = None,
    vol_status: Annotated[int | None, Field(description="书籍已读卷数/册数（非负整数）；仅书籍条目 type=1 可用", ge=0)] = None,
) -> dict:
    """创建新增或修改整部作品收藏（状态、评分、短评、个人标签、私密，以及书籍的话数/卷数进度）的本地草稿。

    未传的字段保持原样不覆盖；ep_status 和 vol_status 仅限书籍条目（type=1），非书籍条目传入会被拒绝；
    修改动画/三次元剧集单集或“看到第N集”请用章节进度工具，不要用本工具。
    本工具只读核对当前状态并写本地SQLite，不会修改Bangumi；执行用execute_subject_collection_plan。
    """
    with _safe_tool_errors():
        plan = _collection_preview().create(
            subject_id,
            collection_type=collection_type,
            rate=rate,
            comment=comment,
            tags=tags,
            private=private,
            ep_status=ep_status,
            vol_status=vol_status,
        )
        return {**plan, "remote_write_performed": False, "snapshot_only": True}


@mcp.tool(annotations=EXECUTE_TOOL)
def execute_subject_collection_plan(
    plan_id: Annotated[str, Field(description="计划ID，来自preview_subject_collection")],
    answer: Annotated[ElicitationResult[EpisodeApproval], Resolve(_ask_user_collection)],
    ctx: Context,
) -> dict:
    """请用户确认并执行一份整部作品收藏修改草稿（状态、评分、短评、标签、私密及书籍话数/卷数进度）。

    注意：一次只能执行一份计划，有多份计划时必须逐个顺序调用，禁止在同一回复里并行调用多个执行工具。
    默认模式下会让客户端弹窗显示具体修改，只有用户本人确认才会写入Bangumi；
    若用户已在本地设置开启信任模式，会跳过弹窗直接执行，但仍保留过期、冲突、单次消费和写后读回检查。
    返回status：verified已核实；failed未生效；rejected网站状态冲突未执行；unknown结果未知请勿重试。
    """
    from .approval_mode import decide_approval

    _release_popup_slot(plan_id)
    mode = _approval_mode()
    was_tainted = _is_session_tainted(ctx)
    if not (isinstance(answer, AcceptedElicitation) and answer.data.confirm):
        return {"plan_id": plan_id, "popup_result": answer.action, "write_attempted": False, "approval_mode": mode}
    dec = decide_approval("progress_write", mode, untrusted_content_seen=was_tainted)
    popup_result = "skipped_trust_mode" if dec.decision == "allow" else "accept"
    if was_tainted:
        _clear_session_taint(ctx)
    with _safe_tool_errors():
        out = {**_collection_execution_service().approve_and_execute(plan_id), "popup_result": popup_result,
               "write_attempted": True, "approval_mode": mode}
        if dec.downgraded:
            out["downgraded_from_trust"] = True
        return out


def _v0_action_preview():
    from pathlib import Path
    from .v0_actions import V0ActionPreview, V0ActionStore

    root = Path(__file__).resolve().parents[2]
    return V0ActionPreview(_account_client(), V0ActionStore(root / "state/progress.sqlite3"))


def _v0_action_execution_service():
    from pathlib import Path
    from .account_client import AccountClient
    from .settings import Settings
    from .v0_actions import BangumiV0ActionWriter, V0ActionExecutionService, V0ActionStore

    root = Path(__file__).resolve().parents[2]
    settings = Settings.from_token_file(root / ".secrets/bangumi-token.txt")
    return V0ActionExecutionService(
        AccountClient(settings),
        V0ActionStore(root / "state/progress.sqlite3"),
        BangumiV0ActionWriter(settings),
    )


def _normalize_v0_plan_ids(plan_id: str | None, plan_ids: list[str] | None) -> list[str]:
    ids: list[str] = []
    if isinstance(plan_id, str) and plan_id.strip():
        ids.append(plan_id.strip())
    if plan_ids is not None:
        for pid in plan_ids:
            if isinstance(pid, str) and pid.strip() and pid.strip() not in ids:
                ids.append(pid.strip())
    if not 1 <= len(ids) <= 10:
        raise ToolError("请提供 1 到 10 个有效的 plan_id（可用 plan_id 或 plan_ids）")
    return ids


def _ask_user_v0_action(
    plan_id: str | None,
    plan_ids: list[str] | None,
    ctx: Context,
) -> Elicit[EpisodeApproval] | EpisodeApproval:
    from .approval_mode import decide_approval
    from .v0_actions import v0_action_approval_message

    ids = _normalize_v0_plan_ids(plan_id, plan_ids)
    with _safe_tool_errors():
        svc = _v0_action_execution_service()
        pending_plans: list[dict] = []
        for pid in ids:
            existing = svc.get(pid)
            if existing["status"] in ("verified", "partial"):
                continue  # Idempotent replay from client retry/double-submit: don't fail or re-pop.
            pending_plans.append(svc.plan_for_approval(pid))

    if not pending_plans:
        return EpisodeApproval(confirm=True)

    mode = _approval_mode()
    was_tainted = _is_session_tainted(ctx)
    decisions = [decide_approval(p["operation_kind"], mode, untrusted_content_seen=was_tainted) for p in pending_plans]
    for dec in decisions:
        if dec.decision == "deny":
            raise ToolError(dec.reason)
    if all(dec.decision == "allow" for dec in decisions):
        return EpisodeApproval(confirm=True)

    capabilities = ctx.client_capabilities
    popup = capabilities.elicitation if capabilities else None
    if popup is None or (popup.form is None and popup.url is not None):
        raise ToolError(NO_POPUP)

    slot_key = ",".join(p["plan_id"] for p in pending_plans)
    _acquire_popup_slot(slot_key)
    if len(pending_plans) == 1:
        msg = v0_action_approval_message(pending_plans[0])
    else:
        parts = [f"确认一并执行以下 {len(pending_plans)} 份 Bangumi 操作计划？"]
        for idx, p in enumerate(pending_plans, 1):
            parts.append(f"\n【计划 {idx}】\n{p['summary']}")
        msg = "\n".join(parts)
    if any(dec.downgraded for dec in decisions):
        msg = f"【提示注入防护：本连接已读取外部内容，信任模式本次仍需你确认】\n{msg}"
    return Elicit(msg, EpisodeApproval)


Username = Annotated[str, Field(description="Bangumi 用户名（主页链接中的用户名），不能含 / 或 #")]
IndexId = Annotated[int, Field(description="目录 ID", gt=0)]


@mcp.tool(annotations=READ_ONLY_TOOL)
def get_episode(
    episode_id: Annotated[int, Field(description="章节 ID，来自 get_episodes", gt=0)],
    include_summary: Annotated[bool, Field(description="是否返回单集简介；问剧情时才打开")] = False,
) -> dict:
    """按单个章节 ID 查询章节详情，用于已知 episode_id 时直接查单集信息。

    返回 episode_id、subject_id、episode_type、sort、ep、name、name_cn、airdate、duration、comment_count 和 url；
    include_summary=true 时附加 summary。本工具只读，无需账户凭据。
    """
    return _public_read(api_client.get_episode, episode_id, include_summary)


@mcp.tool(annotations=READ_ONLY_TOOL)
def get_user(username: Username) -> dict:
    """查询指定 Bangumi 用户的公开主页资料。

    返回 id、username、nickname、user_group、sign 和 url。本工具只读，无需账户凭据。
    """
    return _public_read(api_client.get_user, username)


@mcp.tool(annotations=READ_ONLY_TOOL)
def get_user_collections(
    username: Username,
    subject_type: OptionalSubjectType = None,
    collection_type: OptionalCollectionType = None,
    limit: Annotated[int, Field(description="本次最多返回多少条", ge=1, le=50)] = 20,
    offset: Offset = 0,
    include_comment: Annotated[bool, Field(description="是否同时返回短评、评分、标签和私密标记；查看评价时打开")] = False,
) -> dict:
    """查询指定用户的五类条目公开收藏列表（书籍、动画、音乐、游戏、三次元或全部）。

    查询当前登录本人的收藏列表请改用 get_my_collections（通过本机 Token 自动绑定身份，无需传 username）。
    返回 username、total、limit、offset、complete、next_offset 和 data；data 每项含 subject_id、subject_type、type、
    name、name_cn、ep_status、vol_status、updated_at 和 url，include_comment=true 时附加 comment、rate、tags、private。
    本工具只读，无凭据可查公开收藏（若本机已配置 Token 会自动用作可选凭据）。
    """
    with _safe_tool_errors():
        try:
            return api_client.get_user_collections(
                username,
                subject_type=subject_type,
                collection_type=collection_type,
                limit=limit,
                offset=offset,
                include_comment=include_comment,
                token=_optional_token(),
            )
        except api_client.BangumiApiError as exc:
            raise ToolError(str(exc)) from None


@mcp.tool(annotations=READ_ONLY_TOOL)
def get_user_collection(username: Username, subject_id: SubjectId) -> dict:
    """查询指定用户对单个条目的公开收藏状态、进度、评分与短评。

    查询当前登录本人的单条收藏请改用 get_my_collection。
    返回 username、subject_id、subject_type、type、name、name_cn、ep_status、vol_status、rate、comment、tags、
    private、updated_at 和 url；用户不存在、未收藏或设为私密不可见时返回 404 工具错误。
    本工具只读，无凭据可查公开收藏（若本机已配置 Token 会自动用作可选凭据）。
    """
    with _safe_tool_errors():
        try:
            return api_client.get_user_collection(username, subject_id, token=_optional_token())
        except api_client.BangumiApiError as exc:
            raise ToolError(str(exc)) from None


@mcp.tool(annotations=READ_ONLY_TOOL)
def get_user_character_collections(
    username: Username,
    limit: Annotated[int, Field(description="本次最多返回多少条", ge=1, le=50)] = 20,
    offset: Offset = 0,
) -> dict:
    """查询指定用户公开收藏的角色列表。

    返回 total、next_offset 和 data（character_id、name、type、created_at、url）。本工具只读，无需账户凭据。
    """
    return _public_read(api_client.get_user_character_collections, username, limit, offset)


@mcp.tool(annotations=READ_ONLY_TOOL)
def get_user_character_collection(username: Username, character_id: CharacterId) -> dict:
    """查询指定用户是否公开收藏了某个角色。

    返回 character_id、name、type、created_at 和 url；未收藏时返回 404 工具错误。本工具只读，无需账户凭据。
    """
    return _public_read(api_client.get_user_character_collection, username, character_id)


@mcp.tool(annotations=READ_ONLY_TOOL)
def get_user_person_collections(
    username: Username,
    limit: Annotated[int, Field(description="本次最多返回多少条", ge=1, le=50)] = 20,
    offset: Offset = 0,
) -> dict:
    """查询指定用户公开收藏的人物（声优/制作人/公司）列表。

    返回 total、next_offset 和 data（person_id、name、type、career、created_at、url）。本工具只读，无需账户凭据。
    """
    return _public_read(api_client.get_user_person_collections, username, limit, offset)


@mcp.tool(annotations=READ_ONLY_TOOL)
def get_user_person_collection(username: Username, person_id: PersonId) -> dict:
    """查询指定用户是否公开收藏了某个人物。

    返回 person_id、name、type、career、created_at 和 url；未收藏时返回 404 工具错误。本工具只读，无需账户凭据。
    """
    return _public_read(api_client.get_user_person_collection, username, person_id)


@mcp.tool(annotations=READ_ONLY_TOOL)
def get_index(index_id: IndexId) -> dict:
    """按目录 ID 查询公开目录详情。

    返回 index_id、title、desc、total、creator、created_at、updated_at 和 url。本工具只读，无需账户凭据。
    """
    return _public_read(api_client.get_index, index_id)


@mcp.tool(annotations=READ_ONLY_TOOL)
def get_index_subjects(
    index_id: IndexId,
    subject_type: Annotated[int | None, Field(description="按条目类型筛选：1书籍、2动画、3音乐、4游戏、6三次元；不传为全部")] = None,
    limit: Annotated[int, Field(description="本次最多返回多少条", ge=1, le=50)] = 20,
    offset: Offset = 0,
) -> dict:
    """查询指定目录中包含的条目列表及目录评价。

    返回 total、next_offset 和 data（subject_id、type、name、comment、date、url）。本工具只读，无需账户凭据。
    """
    return _public_read(api_client.get_index_subjects, index_id, subject_type, limit, offset)


@mcp.tool(annotations=PREVIEW_TOOL)
def preview_entity_collect(
    collect: Annotated[bool, Field(description="true 表示收藏，false 表示取消收藏")] = True,
    character_ids: Annotated[list[int] | None, Field(description="要收藏/取消收藏的角色 ID 列表（可与 person_ids、index_ids 同时传入）")] = None,
    person_ids: Annotated[list[int] | None, Field(description="要收藏/取消收藏的人物（声优/制作人）ID 列表（可与 character_ids、index_ids 同时传入）")] = None,
    index_ids: Annotated[list[int] | None, Field(description="要收藏/取消收藏的目录 ID 列表")] = None,
    entity_type: Annotated[str | None, Field(description="兼容单类型调用：character、person 或 index")] = None,
    entity_ids: Annotated[list[int] | None, Field(description="兼容单类型调用的 ID 列表")] = None,
) -> dict:
    """创建收藏或取消收藏角色、人物、目录的本地预览草稿（自动查询中文名与原名写入确认摘要）。

    需要同时收藏角色和声优时，请在同一次调用中同时传入 character_ids 和 person_ids（总数最多 20 项），
    这样只会生成 1 份计划、只弹 1 个确认框，避免客户端连续弹第 2 个表单失效。
    只写本地 SQLite，不修改 Bangumi；执行请调用 execute_v0_action_plan。
    """
    with _safe_tool_errors():
        plan = _v0_action_preview().create_entity_collect(
            entity_type,
            entity_ids,
            collect,
            character_ids=character_ids,
            person_ids=person_ids,
            index_ids=index_ids,
        )
        return {**plan, "remote_write_performed": False, "snapshot_only": True}


@mcp.tool(annotations=PREVIEW_TOOL)
def preview_index_change(
    action: Annotated[str, Field(description="目录操作：create_index（新建）、edit_index（编辑）、add_subject（加条目）、edit_subject（改条目评价/排序）、remove_subject（移除条目）")],
    index_id: Annotated[int | None, Field(description="目录 ID（除 create_index 外必填）", gt=0)] = None,
    title: Annotated[str | None, Field(description="目录标题（create_index / edit_index 用）")] = None,
    description: Annotated[str | None, Field(description="目录简介（create_index / edit_index 用）")] = None,
    subject_id: Annotated[int | None, Field(description="条目 ID（add_subject / edit_subject / remove_subject 必填）", gt=0)] = None,
    sort: Annotated[int | None, Field(description="目录内排序权重，越小越靠前（add_subject / edit_subject 可选）", ge=0)] = None,
    comment: Annotated[str | None, Field(description="目录内条目评价（add_subject / edit_subject 可选）")] = None,
) -> dict:
    """创建新建/编辑目录或增删改目录条目的本地预览草稿。

    只写本地 SQLite，不修改 Bangumi；执行请调用 execute_v0_action_plan。
    """
    with _safe_tool_errors():
        plan = _v0_action_preview().create_index_change(
            action,
            index_id=index_id,
            title=title,
            description=description,
            subject_id=subject_id,
            sort=sort,
            comment=comment,
        )
        return {**plan, "remote_write_performed": False, "snapshot_only": True}


@mcp.tool(annotations=EXECUTE_TOOL)
def execute_v0_action_plan(
    answer: Annotated[ElicitationResult[EpisodeApproval], Resolve(_ask_user_v0_action)],
    ctx: Context,
    plan_id: Annotated[str | None, Field(description="单个计划 ID，来自 preview_entity_collect 或 preview_index_change")] = None,
    plan_ids: Annotated[list[str] | None, Field(description="多个计划 ID 列表；有多份草稿时请合并传入一次执行，只弹一个确认框")] = None,
) -> dict:
    """请用户确认并执行一份或多份角色/人物/目录收藏或目录管理草稿。

    有多份待执行草稿时，请把全部 ID 放进 plan_ids 一次性调用本工具，服务端会合并为单个确认弹窗，
    避免客户端在同一轮连续弹第 2 个表单失效。已完成的计划重复提交会幂等返回原结果，不会重复写入或报错。
    """
    from .approval_mode import decide_approval

    ids = _normalize_v0_plan_ids(plan_id, plan_ids)
    mode = _approval_mode()
    was_tainted = _is_session_tainted(ctx)
    with _safe_tool_errors():
        svc = _v0_action_execution_service()
        pending_ids = [pid for pid in ids if svc.get(pid)["status"] not in ("verified", "partial")]
        if pending_ids:
            _release_popup_slot(",".join(pending_ids))

        if not (isinstance(answer, AcceptedElicitation) and answer.data.confirm):
            return {"plan_ids": ids, "popup_result": answer.action, "write_attempted": False, "approval_mode": mode}

        if was_tainted:
            _clear_session_taint(ctx)

        executed: list[dict] = []
        any_write = False
        any_downgraded = False
        for pid in ids:
            current = svc.get(pid)
            if current["status"] in ("verified", "partial"):
                executed.append({**current, "replayed": True})
                continue
            dec = decide_approval(current["operation_kind"], mode, untrusted_content_seen=was_tainted)
            if dec.downgraded:
                any_downgraded = True
            popup_result = "skipped_trust_mode" if dec.decision == "allow" else "accept"
            done = svc.approve_and_execute(pid)
            any_write = True
            executed.append({**done, "popup_result": popup_result})

        if len(executed) == 1:
            single = executed[0]
            out = {
                **single,
                "popup_result": single.get("popup_result", "replayed"),
                "write_attempted": any_write,
                "approval_mode": mode,
            }
            if any_downgraded:
                out["downgraded_from_trust"] = True
            return out
        out = {
            "plans": executed,
            "popup_result": executed[0].get("popup_result", "accept"),
            "write_attempted": any_write,
            "approval_mode": mode,
        }
        if any_downgraded:
            out["downgraded_from_trust"] = True
        return out


if __name__ == "__main__":
    mcp.run(transport="stdio")
