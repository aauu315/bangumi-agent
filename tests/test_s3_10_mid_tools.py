"""S3-10 tests: mid-frequency public v0 read tools (single episode, user profile, user char/person
collections, index reads, infobox name_cn), readable bilingual confirmation popups, batch entity
collect, and server-side concurrent popup mutex.

运行：.venv\\Scripts\\python.exe -m unittest tests.test_s3_10_mid_tools
"""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from mcp import Client
from mcp.types import ElicitResult, TextContent

from bangumi_agent import api_client
from bangumi_agent.agent.tool_registry import AGENT_TOOLS
from bangumi_agent.approval_mode import is_untrusted_content_tool
from bangumi_agent.mcp_server import POPUP_BUSY, execute_v0_action_plan, mcp
from bangumi_agent.storage import PlanError
from bangumi_agent.v0_actions import (
    SimulatedV0ActionWriter,
    V0ActionExecutionService,
    V0ActionPreview,
    V0ActionStore,
    v0_action_approval_message,
)


class MidFreqReadToolsTest(unittest.TestCase):
    def test_infobox_chinese_name_extraction_on_character_and_person(self):
        with patch("bangumi_agent.api_client._request_json", return_value={
            "id": 4895,
            "name": "早見沙織",
            "type": 1,
            "career": ["seiyu"],
            "infobox": [{"key": "简体中文名", "value": "早见沙织"}],
        }):
            person = api_client.get_person(4895)
            self.assertEqual((person["name"], person["name_cn"]), ("早見沙織", "早见沙织"))

        with patch("bangumi_agent.api_client._request_json", return_value={
            "id": 10,
            "name": "フリーレン",
            "type": 1,
            "infobox": [{"key": "中文名", "value": [{"v": "芙莉莲"}]}],
        }):
            char = api_client.get_character(10)
            self.assertEqual((char["name"], char["name_cn"]), ("フリーレン", "芙莉莲"))

    def test_episode_user_collections_and_index_reads(self):
        with patch("bangumi_agent.api_client._request_json", return_value={
            "id": 9001, "subject_id": 100, "type": 0, "sort": 1, "ep": 1,
            "name": "第1话", "name_cn": "第一话", "desc": "单集简介",
        }):
            ep = api_client.get_episode(9001)
            self.assertNotIn("summary", ep)
            ep_full = api_client.get_episode(9001, include_summary=True)
            self.assertEqual(ep_full["summary"], "单集简介")

        with patch("bangumi_agent.api_client._request_json", return_value={
            "id": 42, "username": "sai", "nickname": "Sai", "user_group": 1, "sign": "hello",
        }):
            user = api_client.get_user("sai")
            self.assertEqual((user["id"], user["username"]), (42, "sai"))

        with patch("bangumi_agent.api_client._request_json", return_value={
            "data": [{"id": 10, "name": "芙莉莲", "type": 1, "created_at": 1700000000}],
        }):
            chars = api_client.get_user_character_collections("sai")
            self.assertEqual(chars["data"][0]["character_id"], 10)

        with patch("bangumi_agent.api_client._request_json", return_value={
            "id": 10, "name": "芙莉莲", "type": 1, "created_at": 1700000000,
        }):
            self.assertEqual(api_client.get_user_character_collection("sai", 10)["character_id"], 10)

        with patch("bangumi_agent.api_client._request_json", return_value={
            "data": [{"id": 77, "name": "种崎敦美", "type": 1, "career": ["seiyu"]}],
        }):
            persons = api_client.get_user_person_collections("sai")
            self.assertEqual(persons["data"][0]["person_id"], 77)

        with patch("bangumi_agent.api_client._request_json", return_value={
            "id": 77, "name": "种崎敦美", "type": 1, "career": ["seiyu"],
        }):
            self.assertEqual(api_client.get_user_person_collection("sai", 77)["person_id"], 77)

        with patch("bangumi_agent.api_client._request_json", return_value={
            "id": 500, "title": "我的奇幻目录", "desc": "推荐列表", "total": 2,
            "creator": {"username": "sai", "nickname": "Sai"},
        }):
            idx = api_client.get_index(500)
            self.assertEqual((idx["index_id"], idx["title"]), (500, "我的奇幻目录"))

        with patch("bangumi_agent.api_client._request_json", return_value={
            "total": 1, "data": [{"id": 400602, "type": 2, "name": "芙莉莲", "comment": "必看"}],
        }):
            idx_sub = api_client.get_index_subjects(500, subject_type=2)
            self.assertEqual(idx_sub["data"][0]["subject_id"], 400602)

    def test_untrusted_taint_and_agent_boundary(self):
        self.assertTrue(is_untrusted_content_tool("get_user", {}))
        self.assertTrue(is_untrusted_content_tool("get_index", {}))
        self.assertTrue(is_untrusted_content_tool("get_index_subjects", {}))
        self.assertTrue(is_untrusted_content_tool("get_episode", {"include_summary": True}))
        self.assertFalse(is_untrusted_content_tool("get_episode", {"include_summary": False}))
        self.assertNotIn("execute_v0_action_plan", AGENT_TOOLS)
        self.assertIn("preview_entity_collect", AGENT_TOOLS)
        self.assertIn("preview_index_change", AGENT_TOOLS)


class FakeIdentity:
    def get_me(self):
        return {"id": 42, "username": "u42", "nickname": "测试"}


FAKE_NAMES = {
    ("person", 4895): "早见沙织（早見沙織）",
    ("person", 64474): "波多野翔",
    ("character", 10): "芙莉莲（フリーレン）",
    ("index", 500): "《奇幻佳作》",
}


class V0ActionPlanTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = V0ActionStore(Path(self.temp.name) / "progress.sqlite3")
        self.now = 1000
        self.preview = V0ActionPreview(
            FakeIdentity(),
            self.store,
            lambda: self.now,
            entity_lookup=lambda et, eid: FAKE_NAMES.get((et, eid), f"{et}-{eid}"),
            index_lookup=lambda iid: {"index_id": iid, "title": "2026新番推荐", "desc": "原说明"},
            subject_lookup=lambda sid: {"id": sid, "name": "葬送のフリーレン", "name_cn": "葬送的芙莉莲"},
        )

    def executor(self, outcome: str = "success") -> tuple[V0ActionExecutionService, SimulatedV0ActionWriter]:
        writer = SimulatedV0ActionWriter(outcome)
        return V0ActionExecutionService(FakeIdentity(), self.store, writer, lambda: self.now), writer

    def test_batch_entity_collect_and_readable_index_popups(self):
        # Mixed character_ids + person_ids in ONE plan and ONE readable confirmation message.
        mixed_plan = self.preview.create_entity_collect(
            collect=True, character_ids=[10], person_ids=[4895, 64474]
        )
        mixed_msg = v0_action_approval_message(mixed_plan)
        self.assertIn("收藏角色/人物/目录（共 3 项）", mixed_msg)
        self.assertIn("[角色] 芙莉莲（フリーレン）（ID：10）", mixed_msg)
        self.assertIn("[人物] 早见沙织（早見沙織）（ID：4895）", mixed_msg)
        svc_mix, writer_mix = self.executor()
        done_mix = svc_mix.approve_and_execute(mixed_plan["plan_id"])
        self.assertEqual((done_mix["status"], writer_mix.calls), ("verified", 1))

        # Batch two voice actors into ONE plan and ONE readable confirmation message.
        batch_plan = self.preview.create_entity_collect("person", [4895, 64474], True)
        msg = v0_action_approval_message(batch_plan)
        self.assertIn("收藏人物（共 2 项）", msg)
        self.assertIn("早见沙织（早見沙織）（ID：4895）", msg)
        self.assertIn("波多野翔（ID：64474）", msg)

        svc, writer = self.executor()
        done1 = svc.approve_and_execute(batch_plan["plan_id"])
        self.assertEqual((done1["status"], writer.calls), ("verified", 1))
        self.assertEqual(len(done1["result"]["items"]), 2)

        # Partial outcome on batch entity collect settles to 'partial'.
        batch_partial = self.preview.create_entity_collect("person", [4895, 64474], True)
        svc_part, _ = self.executor("partial")
        part_res = svc_part.approve_and_execute(batch_partial["plan_id"])
        self.assertEqual(part_res["status"], "partial")

        # Re-executing the same plan is refused (single consumption).
        with self.assertRaises(PlanError):
            svc.approve_and_execute(batch_plan["plan_id"])

        # Index create / edit / add / edit_subject / remove all carry human-readable titles & Chinese names.
        p2 = self.preview.create_index_change("create_index", title="2026新番", description="自用")
        done2 = svc.approve_and_execute(p2["plan_id"])
        self.assertEqual((done2["status"], done2["result"]["index_id"]), ("verified", 99001))

        cases: tuple[tuple[str, dict[str, Any], tuple[str, ...]], ...] = (
            ("edit_index", {"index_id": 99001, "title": "新标题"}, ("2026新番推荐", "2026新番推荐 → 新标题")),
            ("add_subject", {"index_id": 99001, "subject_id": 400602, "sort": 1, "comment": "好看"},
             ("《2026新番推荐》", "《葬送的芙莉莲（葬送のフリーレン）》", "好看")),
            ("edit_subject", {"index_id": 99001, "subject_id": 400602, "comment": "神作"},
             ("《2026新番推荐》", "《葬送的芙莉莲（葬送のフリーレン）》", "神作")),
            ("remove_subject", {"index_id": 99001, "subject_id": 400602},
             ("《2026新番推荐》", "《葬送的芙莉莲（葬送のフリーレン）》")),
        )
        for action, kwargs, expected_texts in cases:
            with self.subTest(action=action):
                plan = self.preview.create_index_change(action, **kwargs)
                popup_text = v0_action_approval_message(plan)
                for text in expected_texts:
                    self.assertIn(text, popup_text)
                res = svc.approve_and_execute(plan["plan_id"])
                self.assertEqual(res["status"], "verified")

    def test_expiry_and_uncertain_outcome(self):
        plan = self.preview.create_entity_collect("index", [500], False)
        self.now = 2000
        svc, writer = self.executor()
        with self.assertRaises(PlanError):
            svc.approve_and_execute(plan["plan_id"])
        self.assertEqual(writer.calls, 0)

        self.now = 1000
        plan2 = self.preview.create_entity_collect("person", [4895], True)
        svc_u, writer_u = self.executor("lost_response")
        res = svc_u.approve_and_execute(plan2["plan_id"])
        self.assertEqual((res["status"], writer_u.calls), ("unknown", 1))

    def test_mcp_popup_mutex_blocks_concurrent_popups_and_trust_mode_skips_popup(self):
        p_first = self.preview.create_entity_collect("character", [10], True)
        p_second = self.preview.create_entity_collect("person", [4895], True)
        svc, writer = self.executor()
        first_popup_opened = asyncio.Event()
        allow_first_to_finish = asyncio.Event()

        async def slow_popup(context, params):
            self.assertIn("芙莉莲（フリーレン）", params.message)
            first_popup_opened.set()
            await allow_first_to_finish.wait()
            return ElicitResult(action="accept", content={"confirm": True})

        async def run_concurrent():
            with (
                patch("bangumi_agent.mcp_server._v0_action_execution_service", return_value=svc),
                patch("bangumi_agent.mcp_server._approval_mode", return_value="confirm"),
            ):
                async with Client(mcp, elicitation_callback=slow_popup) as client:
                    task1 = asyncio.create_task(
                        client.call_tool(execute_v0_action_plan.__name__, {"plan_id": p_first["plan_id"]})
                    )
                    await first_popup_opened.wait()
                    # Concurrent second call while first popup is open -> blocked immediately!
                    res2 = await client.call_tool(execute_v0_action_plan.__name__, {"plan_id": p_second["plan_id"]})
                    allow_first_to_finish.set()
                    res1 = await task1
                    return res1, res2

        res1, res2 = asyncio.run(run_concurrent())
        self.assertFalse(res1.is_error)
        self.assertTrue(res2.is_error)
        err_block = res2.content[0]
        assert isinstance(err_block, TextContent)
        self.assertIn(POPUP_BUSY[:12], err_block.text)
        # First plan succeeded; second plan stayed untouched as draft and can now run sequentially!
        self.assertEqual(writer.calls, 1)
        self.assertEqual(self.store.get_plan(p_second["plan_id"], account_id=42)["status"], "draft")

        async def run_trust():
            with (
                patch("bangumi_agent.mcp_server._v0_action_execution_service", return_value=svc),
                patch("bangumi_agent.mcp_server._approval_mode", return_value="trust"),
            ):
                async with Client(mcp, elicitation_callback=None) as client:
                    return await client.call_tool(execute_v0_action_plan.__name__, {"plan_id": p_second["plan_id"]})

        trusted = asyncio.run(run_trust())
        self.assertFalse(trusted.is_error)
        content = trusted.content[0]
        assert isinstance(content, TextContent)
        payload = json.loads(content.text)
        self.assertEqual((payload["status"], payload["popup_result"], writer.calls), ("verified", "skipped_trust_mode", 2))

        # Replaying an already-verified plan via MCP returns idempotently with 0 new writes and no error!
        replayed = asyncio.run(run_trust())
        self.assertFalse(replayed.is_error)
        rep_content = replayed.content[0]
        assert isinstance(rep_content, TextContent)
        rep_payload = json.loads(rep_content.text)
        self.assertEqual((rep_payload["status"], rep_payload["write_attempted"], writer.calls), ("verified", False, 2))

    def test_mcp_multi_plan_ids_merge_into_single_popup(self):
        p1 = self.preview.create_entity_collect(collect=True, character_ids=[10])
        p2 = self.preview.create_index_change("create_index", title="2026必看")
        svc, writer = self.executor()
        popups_seen: list[str] = []

        async def accept_once(context, params):
            popups_seen.append(params.message)
            return ElicitResult(action="accept", content={"confirm": True})

        async def run_merged():
            with (
                patch("bangumi_agent.mcp_server._v0_action_execution_service", return_value=svc),
                patch("bangumi_agent.mcp_server._approval_mode", return_value="confirm"),
            ):
                async with Client(mcp, elicitation_callback=accept_once) as client:
                    return await client.call_tool(
                        execute_v0_action_plan.__name__,
                        {"plan_ids": [p1["plan_id"], p2["plan_id"]]},
                    )

        merged = asyncio.run(run_merged())
        self.assertFalse(merged.is_error)
        self.assertEqual(len(popups_seen), 1)
        self.assertIn("芙莉莲（フリーレン）", popups_seen[0])
        self.assertIn("2026必看", popups_seen[0])
        self.assertEqual(writer.calls, 2)
        content = merged.content[0]
        assert isinstance(content, TextContent)
        data = json.loads(content.text)
        self.assertEqual([item["status"] for item in data["plans"]], ["verified", "verified"])


if __name__ == "__main__":
    unittest.main()
