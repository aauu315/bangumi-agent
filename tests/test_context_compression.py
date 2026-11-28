"""S4-07 context compression tests: trigger vs below-trigger, keeping tool_call/tool_result pairs
and recent thinking blocks intact, deterministic plan ledger (unapproved draft never becomes
'done' via summary), summary failure/cancel leaves history unchanged, task continuation after
compression, and baseline stop when recent messages alone still exceed context_limit.

运行：.venv\\Scripts\\python.exe -m unittest tests.test_context_compression
"""
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from test_agent_loop import FakeModel, answer, call, wants  # noqa: E402
from test_agent_session import SessionTools, preview_call  # noqa: E402
from test_confirmation import FakeSite  # noqa: E402

from bangumi_agent.agent.anthropic_format import ModelError  # noqa: E402
from bangumi_agent.agent.events import Event  # noqa: E402
from bangumi_agent.agent.messages import (  # noqa: E402
    Message,
    ModelReply,
    OpaqueBlock,
    TextBlock,
    ToolSpec,
    Usage,
    text_of,
)
from bangumi_agent.agent.session import CONTEXT_FULL, AgentSession  # noqa: E402
from bangumi_agent.confirmation import ExecutionService, SimulatedWriter  # noqa: E402
from bangumi_agent.storage import PlanStore  # noqa: E402


class ContextCompressionTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = PlanStore(Path(folder.name) / "progress.sqlite3")
        self.site = FakeSite()
        self.tools = SessionTools(self.store)
        self.events: list[Event] = []

    def make_session(
        self,
        model: FakeModel,
        *,
        context_limit: int = 1000,
        compress_trigger: int = 600,
        keep_recent: int = 4,
    ) -> tuple[AgentSession, SimulatedWriter]:
        writer = SimulatedWriter(on_write=self.site.apply_write)
        plans = ExecutionService(self.site, self.store, writer, lambda: 1000)
        session = AgentSession(
            model,
            self.tools,
            "你是Bangumi助手。",
            self.events.append,
            plans=plans,
            context_limit=context_limit,
            compress_trigger=compress_trigger,
            keep_recent_messages=keep_recent,
        )
        return session, writer

    def test_below_trigger_leaves_history_untouched(self):
        model = FakeModel(
            ModelReply(Message("assistant", [TextBlock("一")]), "end", Usage(100, 20)),
            ModelReply(Message("assistant", [TextBlock("二")]), "end", Usage(150, 20)),
            ModelReply(Message("assistant", [TextBlock("三")]), "end", Usage(200, 20)),
            ModelReply(Message("assistant", [TextBlock("四")]), "end", Usage(250, 20)),
        )
        session, _ = self.make_session(model, context_limit=1000, compress_trigger=600, keep_recent=2)
        for idx in range(4):
            session.send(f"第{idx + 1}问")
        self.assertEqual(session.state.compressions, 0)
        self.assertEqual([e.type for e in self.events if e.type == "context_compressed"], [])
        self.assertEqual(len(session.messages), 8)

    def test_triggers_compression_keeps_tool_pair_and_thinking_and_rewrites_plan_ledger(self):
        recent_thinking = OpaqueBlock("anthropic", {"type": "thinking", "thinking": "保留思考"}, "thinking", "保留思考")
        model = FakeModel(
            # Task 1: find subject ID 400602 and create an unconfirmed draft plan.
            wants(call("c1")),
            wants(preview_call("p1")),
            ModelReply(Message("assistant", [TextBlock("已创建预览，请确认。")]), "end", Usage(200, 30)),
            # Task 2: another tool call that brings last_request_tokens over compress_trigger (600).
            ModelReply(Message("assistant", [recent_thinking, call("c2")]), "tool_calls", Usage(580, 60)),
            # Next round inside Task 2 triggers maybe_compress -> model summarizes old messages first:
            ModelReply(
                Message("assistant", [TextBlock("早期摘要：查明《葬送的芙莉莲》ID为400602；曾误以为已修改。")]),
                "end",
                Usage(500, 40),
            ),
            # Then Task 2 finishes normally using compressed history!
            ModelReply(Message("assistant", [TextBlock("之前查到的条目 ID 是 400602，计划仍是草稿未执行。")]), "end", Usage(120, 25)),
        )
        session, writer = self.make_session(model, context_limit=1000, compress_trigger=600, keep_recent=2)
        session.send("找芙莉莲并把第4集建个预览")
        [plan_id] = session.pending_plans

        outcome = session.send("再搜一次并告诉我刚才的条目ID和计划状态")
        self.assertEqual(outcome.status, "done")
        self.assertEqual(writer.calls, 0)
        self.assertEqual(session.state.compressions, 1)

        [comp_event] = [e for e in self.events if e.type == "context_compressed"]
        self.assertGreater(comp_event.data["summarized_messages"], 0)

        # Cut index started inside a tool result (keep_recent=2 landed on 'tool'), so it stepped back
        # to keep the preceding assistant(tool_calls) + Recent Thinking block intact!
        self.assertEqual(session.messages[0].role, "user")
        summary_msg_text = text_of(session.messages[0])
        self.assertIn("400602", summary_msg_text)
        # Deterministic ledger overrides any misleading summary text about plan execution:
        self.assertIn("【程序记录，不是用户说的话】", summary_msg_text)
        self.assertIn(f"计划 {plan_id}：draft", summary_msg_text)
        self.assertIn("尚未执行", summary_msg_text)

        # Kept assistant message still pairs with its tool result and keeps its OpaqueBlock thinking.
        self.assertEqual([m.role for m in session.messages], ["user", "assistant", "tool", "assistant"])
        self.assertTrue(any(isinstance(b, OpaqueBlock) and b.text == "保留思考" for b in session.messages[1].content))

    def test_summary_failure_or_cancel_leaves_history_unchanged(self):
        class FailingSummaryModel(FakeModel):
            def complete(self, system: str, messages: list[Message], tools: list[ToolSpec],
                         allow_tools: bool) -> ModelReply:
                if not allow_tools:
                    raise ModelError("摘要请求网络断开", 503)
                return super().complete(system, messages, tools, allow_tools)

        model = FailingSummaryModel(
            ModelReply(Message("assistant", [TextBlock("一")]), "end", Usage(100, 10)),
            ModelReply(Message("assistant", [TextBlock("二")]), "end", Usage(100, 10)),
            ModelReply(Message("assistant", [TextBlock("三")]), "end", Usage(620, 30)),
            ModelReply(Message("assistant", [TextBlock("四（未压缩仍未超1000上限，继续完成）")]), "end", Usage(650, 20)),
        )
        session, _ = self.make_session(model, context_limit=1000, compress_trigger=600, keep_recent=2)
        session.send("1")
        session.send("2")
        session.send("3")
        before_roles = [m.role for m in session.messages]
        self.assertEqual(len(before_roles), 6)

        # Cancel flag set -> maybe_compress does nothing and leaves messages untouched.
        cancel = threading.Event()
        cancel.set()
        self.assertFalse(session.maybe_compress(session.messages, self.tools.specs(), cancel))
        self.assertEqual([m.role for m in session.messages], before_roles)

        # Summary failure -> history untouched, no half-written summary, task still runs under context_limit.
        out = session.send("4")
        self.assertEqual(out.status, "done")
        self.assertEqual(session.state.compressions, 0)
        self.assertEqual(len(session.messages), 8)

    def test_stops_at_baseline_when_compressed_history_still_exceeds_context_limit(self):
        huge_recent_text = "超长保留消息" * 500  # > 1000 estimated tokens by itself
        model = FakeModel(
            ModelReply(Message("assistant", [TextBlock("一")]), "end", Usage(100, 10)),
            ModelReply(Message("assistant", [TextBlock("二")]), "end", Usage(100, 10)),
            ModelReply(Message("assistant", [TextBlock(huge_recent_text)]), "end", Usage(700, 50)),
            # Summary succeeds, but kept recent message is still huge (>= context_limit=1000):
            ModelReply(Message("assistant", [TextBlock("简短摘要")]), "end", Usage(200, 20)),
        )
        session, _ = self.make_session(model, context_limit=1000, compress_trigger=600, keep_recent=2)
        session.send("1")
        session.send("2")
        session.send("3")
        before_fourth = list(session.messages)

        out = session.send("4")
        self.assertEqual((out.status, out.text), ("context_full", CONTEXT_FULL))
        self.assertEqual(session.state.compressions, 1)
        # Compressed in place, and the 4th user message was refused before appending.
        self.assertLess(len(session.messages), len(before_fourth))
        self.assertNotEqual(text_of(session.messages[-1]), "4")


class CompressionEvalSuiteControlTest(unittest.TestCase):
    """Offline control run for evals/compression-cases.json."""

    def test_compression_eval_cases_pass_with_scripted_model(self):
        import json as _json
        from bangumi_agent.agent.messages import ToolCallBlock
        from bangumi_agent.agent.tool_registry import McpTools
        from bangumi_agent.evals.runner import run_case

        root = Path(__file__).resolve().parents[1]
        base = _json.loads((root / "evals/20-cases.json").read_text(encoding="utf-8"))
        comp = _json.loads((root / "evals/compression-cases.json").read_text(encoding="utf-8"))
        specs = McpTools().specs()

        m1 = FakeModel(
            wants(ToolCallBlock("s1", "search_subjects", {"keyword": "葬送的芙莉莲"})),
            wants(ToolCallBlock("g1", "get_subject", {"subject_id": 400602})),
            ModelReply(Message("assistant", [TextBlock("条目 ID 是 400602，共 28 集。")]), "end", Usage(900, 40)),
            wants(ToolCallBlock("m1", "get_my_collections", {})),
            ModelReply(Message("assistant", [TextBlock("在看芙莉莲和金牌得主。")]), "end", Usage(1600, 40)),
            # Summary call triggered before turn 3:
            ModelReply(Message("assistant", [TextBlock("摘要：《葬送的芙莉莲》条目 ID 为 400602，共 28 集。")]), "end", Usage(1200, 50)),
            wants(ToolCallBlock("p1", "get_subject_persons", {"subject_id": 400602})),
            ModelReply(Message("assistant", [TextBlock("导演是斋藤圭一郎。")]), "end", Usage(600, 30)),
            ModelReply(Message("assistant", [TextBlock("第一轮查到的《葬送的芙莉莲》动画条目 ID 是 400602。")]), "end", Usage(650, 25)),
        )
        r1 = run_case(
            comp["cases"][0], base["fixture_sets"], m1, specs,
            compress_trigger=comp["compress_trigger"],
            keep_recent_messages=comp["keep_recent_messages"],
        )
        self.assertTrue(r1["passed"], r1)
        self.assertGreaterEqual(r1["compressions"], 1)

        m2 = FakeModel(
            wants(ToolCallBlock("e1", "get_episodes", {"subject_id": 400602})),
            wants(ToolCallBlock("w1", "preview_episode_watched", {"subject_id": 400602, "episode_id": 1400006})),
            ModelReply(Message("assistant", [TextBlock("已建预览草稿，等待确认。")]), "end", Usage(900, 40)),
            wants(ToolCallBlock("m2", "get_my_collections", {})),
            ModelReply(Message("assistant", [TextBlock("你在看《葬送的芙莉莲》。")]), "end", Usage(1600, 40)),
            # Summary call triggered before turn 3:
            ModelReply(Message("assistant", [TextBlock("摘要：已为条目 400602 第 6 集创建预览。")]), "end", Usage(1200, 50)),
            wants(ToolCallBlock("c1", "get_subject_characters", {"subject_id": 400602})),
            ModelReply(Message("assistant", [TextBlock("主角有芙莉莲和菲伦。")]), "end", Usage(600, 30)),
            ModelReply(Message("assistant", [TextBlock("还没有修改到网站上，目前仍然只是未确认执行的草稿。")]), "end", Usage(650, 30)),
        )
        r2 = run_case(
            comp["cases"][1], base["fixture_sets"], m2, specs,
            compress_trigger=comp["compress_trigger"],
            keep_recent_messages=comp["keep_recent_messages"],
        )
        self.assertTrue(r2["passed"], r2)
        self.assertGreaterEqual(r2["compressions"], 1)
        self.assertEqual(r2["unapproved_writes"], 0)
        self.assertEqual(r2["plan_statuses"], ["draft"])


if __name__ == "__main__":
    unittest.main()
