"""S3-10 tests: mid-frequency public v0 read tools (single episode, user profile, user char/person
collections, index reads) and safe write flows (entity collect & index management).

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
from bangumi_agent.mcp_server import execute_v0_action_plan, mcp
from bangumi_agent.storage import PlanError
from bangumi_agent.v0_actions import (
    SimulatedV0ActionWriter,
    V0ActionExecutionService,
    V0ActionPreview,
    V0ActionStore,
    v0_action_approval_message,
)


class MidFreqReadToolsTest(unittest.TestCase):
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


class V0ActionPlanTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = V0ActionStore(Path(self.temp.name) / "progress.sqlite3")
        self.now = 1000
        self.preview = V0ActionPreview(FakeIdentity(), self.store, lambda: self.now)

    def executor(self, outcome: str = "success") -> tuple[V0ActionExecutionService, SimulatedV0ActionWriter]:
        writer = SimulatedV0ActionWriter(outcome)
        return V0ActionExecutionService(FakeIdentity(), self.store, writer, lambda: self.now), writer

    def test_entity_collect_and_index_actions_lifecycle(self):
        p1 = self.preview.create_entity_collect("character", 10, True)
        self.assertIn("收藏角色（ID：10）", v0_action_approval_message(p1))
        svc, writer = self.executor()
        done1 = svc.approve_and_execute(p1["plan_id"])
        self.assertEqual((done1["status"], writer.calls), ("verified", 1))

        # Re-executing the same plan is refused (single consumption).
        with self.assertRaises(PlanError):
            svc.approve_and_execute(p1["plan_id"])

        # Create index returns new index_id in result.
        p2 = self.preview.create_index_change("create_index", title="2026新番", description="自用")
        done2 = svc.approve_and_execute(p2["plan_id"])
        self.assertEqual((done2["status"], done2["result"]["index_id"]), ("verified", 99001))

        # Add / edit / remove subject in index.
        cases: tuple[tuple[str, dict[str, Any]], ...] = (
            ("edit_index", {"index_id": 99001, "title": "新标题"}),
            ("add_subject", {"index_id": 99001, "subject_id": 400602, "sort": 1, "comment": "好看"}),
            ("edit_subject", {"index_id": 99001, "subject_id": 400602, "comment": "神作"}),
            ("remove_subject", {"index_id": 99001, "subject_id": 400602}),
        )
        for action, kwargs in cases:
            with self.subTest(action=action):
                plan = self.preview.create_index_change(action, **kwargs)
                res = svc.approve_and_execute(plan["plan_id"])
                self.assertEqual(res["status"], "verified")

    def test_expiry_and_uncertain_outcome(self):
        plan = self.preview.create_entity_collect("index", 500, False)
        self.now = 2000
        svc, writer = self.executor()
        with self.assertRaises(PlanError):
            svc.approve_and_execute(plan["plan_id"])
        self.assertEqual(writer.calls, 0)

        self.now = 1000
        plan2 = self.preview.create_entity_collect("person", 77, True)
        svc_u, writer_u = self.executor("lost_response")
        res = svc_u.approve_and_execute(plan2["plan_id"])
        self.assertEqual((res["status"], writer_u.calls), ("unknown", 1))

    def test_mcp_execute_v0_action_popup_and_trust_mode(self):
        plan = self.preview.create_entity_collect("character", 10, True)
        svc, writer = self.executor()

        async def decline_popup(context, params):
            return ElicitResult(action="decline", content=None)

        async def run_decline():
            with (
                patch("bangumi_agent.mcp_server._v0_action_execution_service", return_value=svc),
                patch("bangumi_agent.mcp_server._approval_mode", return_value="confirm"),
            ):
                async with Client(mcp, elicitation_callback=decline_popup) as client:
                    return await client.call_tool(execute_v0_action_plan.__name__, {"plan_id": plan["plan_id"]})

        declined = asyncio.run(run_decline())
        self.assertFalse(declined.is_error)
        self.assertEqual(writer.calls, 0)

        async def run_trust():
            with (
                patch("bangumi_agent.mcp_server._v0_action_execution_service", return_value=svc),
                patch("bangumi_agent.mcp_server._approval_mode", return_value="trust"),
            ):
                async with Client(mcp, elicitation_callback=None) as client:
                    return await client.call_tool(execute_v0_action_plan.__name__, {"plan_id": plan["plan_id"]})

        trusted = asyncio.run(run_trust())
        self.assertFalse(trusted.is_error)
        content = trusted.content[0]
        assert isinstance(content, TextContent)
        payload = json.loads(content.text)
        self.assertEqual((payload["status"], payload["popup_result"], writer.calls), ("verified", "skipped_trust_mode", 1))


if __name__ == "__main__":
    unittest.main()
