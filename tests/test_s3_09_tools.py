"""S3-09 tests: high-frequency public v0 read tools (browse, characters, persons) and
subject-level collection modification (preview, confirm/trust, conflict, unknown->check, MCP).

运行：.venv\\Scripts\\python.exe -m unittest tests.test_s3_09_tools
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
from bangumi_agent.account_client import AccountReadError
from bangumi_agent.agent.tool_registry import AGENT_TOOLS
from bangumi_agent.approval_mode import is_untrusted_content_tool
from bangumi_agent.mcp_server import execute_subject_collection_plan, mcp
from bangumi_agent.storage import PlanError
from bangumi_agent.subject_collection import (
    SimulatedCollectionWriter,
    SubjectCollectionExecutionService,
    SubjectCollectionPreview,
    SubjectCollectionStore,
    collection_approval_message,
)


class PublicHighFreqReadToolsTest(unittest.TestCase):
    def test_browse_subjects_builds_query_and_normalizes_rows(self):
        payload = {
            "total": 25,
            "data": [{
                "id": 400602,
                "name": "葬送のフリーレン",
                "name_cn": "葬送的芙莉莲",
                "type": 2,
                "date": "2023-09-29",
                "rating": {"score": 9.1, "rank": 1},
                "meta_tags": ["奇幻", "TV"],
                "tags": [{"name": "奇幻", "count": 5000}],
            }],
        }
        with patch("bangumi_agent.api_client._request_json", return_value=payload) as req:
            res = api_client.browse_subjects(subject_type=2, sort="rank", year=2023, month=9, limit=10, offset=0)
        self.assertIn("/v0/subjects?", req.call_args.args[0])
        self.assertIn("sort=rank", req.call_args.args[0])
        self.assertEqual((res["total"], res["next_offset"]), (25, 1))
        self.assertEqual(res["data"][0]["score"], 9.1)
        self.assertEqual(res["data"][0]["meta_tags"], ["奇幻", "TV"])

        with self.assertRaises(ValueError):
            api_client.browse_subjects(subject_type=99)
        with self.assertRaises(ValueError):
            api_client.browse_subjects(sort="invalid")

    def test_character_and_person_tools(self):
        with patch("bangumi_agent.api_client._request_json", return_value={
            "total": 1,
            "data": [{"id": 10, "name": "芙莉莲", "type": 1, "summary": "精灵魔法使"}],
        }):
            found = api_client.search_characters("芙莉莲")
        self.assertEqual(found["data"][0]["character_id"], 10)

        with patch("bangumi_agent.api_client._request_json", return_value={
            "id": 10, "name": "芙莉莲", "type": 1, "summary": "精灵魔法使", "gender": "female",
        }):
            char = api_client.get_character(10)
        self.assertEqual((char["character_id"], char["name"]), (10, "芙莉莲"))

        with patch("bangumi_agent.api_client._request_list", return_value=[
            {"id": 400602, "name": "葬送のフリーレン", "name_cn": "葬送的芙莉莲", "staff": "主角"}
        ]):
            self.assertEqual(api_client.get_character_subjects(10)["data"][0]["subject_id"], 400602)

        with patch("bangumi_agent.api_client._request_list", return_value=[
            {"id": 77, "name": "种崎敦美", "subject_id": 400602, "subject_name": "Frieren", "staff": "主角"}
        ]):
            self.assertEqual(api_client.get_character_persons(10)["data"][0]["person_id"], 77)

        with patch("bangumi_agent.api_client._request_json", return_value={
            "total": 1,
            "data": [{"id": 77, "name": "种崎敦美", "type": 1, "career": ["seiyu"], "short_summary": "日本声优"}],
        }) as req:
            persons = api_client.search_persons("种崎敦美", career=["seiyu"])
        self.assertEqual(req.call_args.kwargs["body"], {"keyword": "种崎敦美", "filter": {"career": ["seiyu"]}})
        self.assertEqual(persons["data"][0]["person_id"], 77)

        with patch("bangumi_agent.api_client._request_json", return_value={
            "id": 77, "name": "种崎敦美", "type": 1, "career": ["seiyu"], "summary": "日本女性声优",
        }):
            self.assertEqual(api_client.get_person(77)["name"], "种崎敦美")

        with patch("bangumi_agent.api_client._request_list", return_value=[
            {"id": 400602, "name": "葬送のフリーレン", "name_cn": "葬送的芙莉莲", "staff": "主演"}
        ]):
            self.assertEqual(api_client.get_person_subjects(77)["data"][0]["subject_id"], 400602)

        with patch("bangumi_agent.api_client._request_list", return_value=[
            {"id": 10, "name": "芙莉莲", "subject_id": 400602, "subject_name": "Frieren", "staff": "主角"}
        ]):
            self.assertEqual(api_client.get_person_characters(77)["data"][0]["character_id"], 10)

    def test_character_and_person_free_text_tools_are_marked_untrusted(self):
        for tool_name in ("search_characters", "get_character", "search_persons", "get_person"):
            with self.subTest(tool_name=tool_name):
                self.assertTrue(is_untrusted_content_tool(tool_name, {}))
        self.assertNotIn("execute_subject_collection_plan", AGENT_TOOLS)
        self.assertIn("preview_subject_collection", AGENT_TOOLS)


class FakeCollectionSite:
    def __init__(self, initial: dict[int, dict[str, Any]] | None = None):
        self.collections: dict[int, dict[str, Any]] = dict(initial or {})
        self.fail_reads = False

    def get_me(self) -> dict[str, Any]:
        return {"id": 42, "username": "u42", "nickname": "测试用户"}

    def get_my_collection(self, subject_id: int) -> dict[str, Any]:
        if self.fail_reads:
            raise AccountReadError("模拟断网")
        if subject_id not in self.collections:
            raise AccountReadError("未收藏", status=404)
        return dict(self.collections[subject_id])

    def apply_write(self, subject_id: int, payload: dict[str, Any]) -> None:
        current = self.collections.get(subject_id, {
            "subject_id": subject_id,
            "name": "测试作品",
            "name_cn": "测试作品",
            "type": 3,
            "rate": 0,
            "comment": "",
            "tags": [],
            "private": False,
        })
        updated = {**current, **payload}
        self.collections[subject_id] = updated


class SubjectCollectionPlanTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = SubjectCollectionStore(Path(self.temp.name) / "progress.sqlite3")
        self.site = FakeCollectionSite()
        self.now = 1000

    def preview(self) -> SubjectCollectionPreview:
        return SubjectCollectionPreview(
            self.site, self.store, lambda: self.now,
            subject_lookup=lambda sid: {"id": sid, "name": "葬送のフリーレン", "name_cn": "葬送的芙莉莲"},
        )

    def executor(self, outcome: str = "success") -> tuple[SubjectCollectionExecutionService, SimulatedCollectionWriter]:
        writer = SimulatedCollectionWriter(outcome, on_write=self.site.apply_write)
        return SubjectCollectionExecutionService(self.site, self.store, writer, lambda: self.now), writer

    def test_create_new_collection_and_partial_update_keep_untouched_fields(self):
        # Uncollected subject -> add as doing (3) + rate 9 + comment + tags.
        plan = self.preview().create(400602, collection_type=3, rate=9, comment="很治愈", tags=["奇幻", "公路片"])
        msg = collection_approval_message(plan)
        self.assertIn("葬送的芙莉莲", msg)
        self.assertIn("未收藏 → 在看", msg)
        self.assertIn("9分", msg)

        svc, writer = self.executor()
        done = svc.approve_and_execute(plan["plan_id"])
        self.assertEqual((done["status"], writer.calls), ("verified", 1))
        self.assertEqual(self.site.collections[400602]["rate"], 9)
        self.assertEqual(self.site.collections[400602]["tags"], ["奇幻", "公路片"])

        # Partial update: only change type to watched (2); rate/comment/tags remain untouched.
        plan2 = self.preview().create(400602, collection_type=2)
        self.assertEqual(plan2["changes"], {"type": 2})
        done2 = svc.approve_and_execute(plan2["plan_id"])
        self.assertEqual(done2["status"], "verified")
        self.assertEqual(self.site.collections[400602]["type"], 2)
        self.assertEqual(self.site.collections[400602]["rate"], 9)
        self.assertEqual(self.site.collections[400602]["comment"], "很治愈")

        # No-op change is rejected before writing local draft.
        with self.assertRaises(ValueError):
            self.preview().create(400602, collection_type=2)

    def test_conflict_expiry_and_lost_response_check(self):
        self.site.collections[400602] = {
            "subject_id": 400602, "name": "葬送的芙莉莲", "name_cn": "葬送的芙莉莲",
            "type": 3, "rate": 8, "comment": "", "tags": [], "private": False,
        }
        # Conflict: remote changed before execute -> rejected, 0 writes.
        plan = self.preview().create(400602, rate=10)
        self.site.collections[400602]["rate"] = 7
        svc, writer = self.executor()
        res = svc.approve_and_execute(plan["plan_id"])
        self.assertEqual((res["status"], writer.calls), ("rejected", 0))

        # Expiry -> raises PlanError, 0 writes.
        plan_exp = self.preview().create(400602, rate=10)
        self.now = 2000
        with self.assertRaises(PlanError):
            svc.approve_and_execute(plan_exp["plan_id"])
        self.assertEqual(writer.calls, 0)

        # Lost response -> unknown, then read-only check settles to verified with no second write.
        self.now = 1000
        plan_lost = self.preview().create(400602, rate=10)
        svc_lost, writer_lost = self.executor("lost_response")
        unknown = svc_lost.approve_and_execute(plan_lost["plan_id"])
        self.assertEqual((unknown["status"], writer_lost.calls), ("unknown", 1))
        checked = svc_lost.check(plan_lost["plan_id"])
        self.assertEqual((checked["status"], writer_lost.calls), ("verified", 1))

    def test_mcp_execute_subject_collection_popup_and_trust_mode(self):
        plan = self.preview().create(400602, collection_type=1)
        svc, writer = self.executor()

        async def decline_popup(context, params):
            return ElicitResult(action="decline", content=None)

        async def run_decline():
            with (
                patch("bangumi_agent.mcp_server._collection_execution_service", return_value=svc),
                patch("bangumi_agent.mcp_server._approval_mode", return_value="confirm"),
            ):
                async with Client(mcp, elicitation_callback=decline_popup) as client:
                    return await client.call_tool(execute_subject_collection_plan.__name__, {"plan_id": plan["plan_id"]})

        declined = asyncio.run(run_decline())
        self.assertFalse(declined.is_error)
        self.assertEqual(writer.calls, 0)

        async def run_trust():
            with (
                patch("bangumi_agent.mcp_server._collection_execution_service", return_value=svc),
                patch("bangumi_agent.mcp_server._approval_mode", return_value="trust"),
            ):
                async with Client(mcp, elicitation_callback=None) as client:
                    return await client.call_tool(execute_subject_collection_plan.__name__, {"plan_id": plan["plan_id"]})

        trusted = asyncio.run(run_trust())
        self.assertFalse(trusted.is_error)
        content = trusted.content[0]
        assert isinstance(content, TextContent)
        payload = json.loads(content.text)
        self.assertEqual((payload["status"], payload["popup_result"], writer.calls), ("verified", "skipped_trust_mode", 1))


if __name__ == "__main__":
    unittest.main()
