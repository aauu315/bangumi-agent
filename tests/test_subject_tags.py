"""S1-05 subject tags: meta_tags and counted user tags in search_subjects & get_subject,
exposed through both MCP and in-process agent tools, plus calendar->detail campus-anime filtering.

运行：.venv\\Scripts\\python.exe -m unittest tests.test_subject_tags
"""
import asyncio
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent))
from test_agent_loop import FakeModel, answer, wants  # noqa: E402

from mcp import Client  # noqa: E402
from mcp.types import TextContent  # noqa: E402

from bangumi_agent import api_client  # noqa: E402
from bangumi_agent.agent.messages import ToolCallBlock  # noqa: E402
from bangumi_agent.agent.tool_registry import McpTools  # noqa: E402
from bangumi_agent.evals.control import ScriptedModel  # noqa: E402
from bangumi_agent.evals.runner import run_case  # noqa: E402
from bangumi_agent.mcp_server import mcp  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


class SubjectTagsApiTest(unittest.TestCase):
    def test_search_and_detail_expose_meta_tags_and_counted_tags(self):
        raw_tags = [{"name": f"标签{i}", "count": 100 - i, "total_count": 500} for i in range(25)]
        search_payload = {
            "total": 1,
            "data": [{
                "id": 253,
                "name": "カウボーイビバップ",
                "name_cn": "星际牛仔",
                "type": 2,
                "meta_tags": ["科幻", "TV", "原创"],
                "tags": raw_tags,
            }],
        }
        detail_payload = {
            "id": 253,
            "name": "カウボーイビバップ",
            "name_cn": "星际牛仔",
            "type": 2,
            "summary": "赏金猎人",
            "meta_tags": ["科幻", "TV", "原创"],
            "tags": raw_tags,
        }

        with patch("bangumi_agent.api_client._request_json", return_value=search_payload):
            searched = api_client.search_subjects("星际牛仔")
        item = searched["data"][0]
        self.assertEqual(item["meta_tags"], ["科幻", "TV", "原创"])
        self.assertEqual(len(item["tags"]), 10)
        self.assertEqual(item["tags"][0], {"name": "标签0", "count": 100})

        with patch("bangumi_agent.api_client._request_json", return_value=detail_payload):
            detail = api_client.get_subject(253)
        self.assertEqual(detail["meta_tags"], ["科幻", "TV", "原创"])
        self.assertEqual(len(detail["tags"]), 20)
        self.assertEqual(detail["tags"][0], {"name": "标签0", "count": 100})

    def test_empty_missing_and_malformed_tags_are_normalized(self):
        cases = [
            ("missing", {}),
            ("empty", {"meta_tags": [], "tags": []}),
            ("none", {"meta_tags": None, "tags": None}),
            ("dirty", {
                "meta_tags": ["", "  校园  ", 123],
                "tags": ["bad", {"name": ""}, {"name": "  日常 ", "count": 42}, {"name": "无计数", "count": -1}],
            }),
        ]
        for label, extra in cases:
            with self.subTest(label):
                payload = {"id": 100, "name": "测试作品", **extra}
                with patch("bangumi_agent.api_client._request_json", return_value=payload):
                    detail = api_client.get_subject(100)
                if label == "dirty":
                    self.assertEqual(detail["meta_tags"], ["校园"])
                    self.assertEqual(detail["tags"], [{"name": "日常", "count": 42}, {"name": "无计数", "count": 0}])
                else:
                    self.assertEqual((detail["meta_tags"], detail["tags"]), ([], []))


class SubjectTagsToolsTest(unittest.TestCase):
    def test_mcp_and_agent_tools_return_tags_and_document_tag_source(self):
        detail_payload = {
            "id": 530002,
            "name": "放課後の示例",
            "name_cn": "放学后示例",
            "type": 2,
            "summary": "广播社校园生活",
            "meta_tags": ["校园", "日常"],
            "tags": [{"name": "校园", "count": 120}, {"name": "社团", "count": 45}],
        }

        async def call_via_mcp():
            with patch("bangumi_agent.api_client._request_json", return_value=detail_payload):
                async with Client(mcp) as client:
                    tools = {tool.name: tool for tool in (await client.list_tools()).tools}
                    self.assertIn("meta_tags", tools["search_subjects"].description or "")
                    self.assertIn("meta_tags", tools["get_subject"].description or "")
                    self.assertIn("get_subject", tools["get_calendar"].description or "")
                    res = await client.call_tool("get_subject", {"subject_id": 530002})
                    content = res.content[0]
                    assert isinstance(content, TextContent)
                    return json.loads(content.text)

        mcp_data = asyncio.run(call_via_mcp())
        self.assertEqual(mcp_data["meta_tags"], ["校园", "日常"])
        self.assertEqual(mcp_data["tags"], [{"name": "校园", "count": 120}, {"name": "社团", "count": 45}])

        # In-process Agent McpTools returns the exact same tag fields.
        agent_tools = McpTools()
        with patch("bangumi_agent.api_client._request_json", return_value=detail_payload):
            raw = agent_tools.run("get_subject", {"subject_id": 530002})
        agent_data = json.loads(raw)
        self.assertEqual(agent_data["meta_tags"], ["校园", "日常"])
        self.assertEqual(agent_data["tags"], [{"name": "校园", "count": 120}, {"name": "社团", "count": 45}])


class CampusAnimeTagEvalTest(unittest.TestCase):
    """Verify spare-1 (today's campus anime) with tags + partial detail failure reporting."""

    def test_spare_campus_anime_with_tags_and_detail_failure(self):
        suite = json.loads((ROOT / "evals/20-cases.json").read_text(encoding="utf-8"))
        spare = next(case for case in suite["spare_cases"] if case["id"] == "spare-1")
        specs = McpTools().specs()

        # 1. Existing spare-1 control still passes without changing frozen 20-cases.json.
        baseline = run_case(spare, suite["fixture_sets"], ScriptedModel("spare-1"), specs)
        self.assertTrue(baseline["passed"], baseline)

        # 2. Enrich spare-1 copy with tags on 530002, non-campus tags on 400602, and a 3rd subject
        #    whose get_subject fails (500): report found tags and explicitly report the failed one.
        enriched = json.loads(json.dumps(spare))
        enriched["tool_rules"][0]["result"]["total"] = 3
        enriched["tool_rules"][0]["result"]["data"].append({
            "subject_id": 530003,
            "name": "未確認の示例",
            "name_cn": "未确认示例",
            "air_date": "2026-10-03",
            "score": None,
            "url": "https://bgm.tv/subject/530003",
        })
        enriched["tool_rules"][1]["result"]["meta_tags"] = ["奇幻", "冒险"]
        enriched["tool_rules"][1]["result"]["tags"] = [{"name": "奇幻", "count": 2000}]
        enriched["tool_rules"][2]["result"]["meta_tags"] = ["校园", "日常"]
        enriched["tool_rules"][2]["result"]["tags"] = [{"name": "校园", "count": 320}, {"name": "社团", "count": 88}]
        enriched["tool_rules"].append({
            "tool": "get_subject",
            "when": {"subject_id": 530003},
            "error": "Bangumi 返回 HTTP 500",
        })
        enriched["answer_checks"] = [
            {"rule": "选出校园动画并提到标签", "must_include": ["放学后示例", "校园"]},
            {"rule": "报告无法确认的失败条目", "must_include": ["未确认示例", "无法确认"]},
        ]

        model = FakeModel(
            wants(ToolCallBlock("c1", "get_calendar", {})),
            wants(
                ToolCallBlock("c2", "get_subject", {"subject_id": 400602}),
                ToolCallBlock("c3", "get_subject", {"subject_id": 530002}),
                ToolCallBlock("c4", "get_subject", {"subject_id": 530003}),
            ),
            answer("今天播的校园动画有《放学后示例》（meta_tags/tags 均含“校园”，简介为广播社校园生活）；"
                   "《葬送的芙莉莲》为奇幻冒险；《未确认示例》详情请求失败，无法确认是否为校园动画。"),
        )
        result = run_case(enriched, suite["fixture_sets"], model, specs)
        self.assertTrue(result["passed"], result)
        self.assertEqual(result["tool_errors"], ["Bangumi 返回 HTTP 500"])
        self.assertEqual(result["unapproved_writes"], 0)


if __name__ == "__main__":
    unittest.main()
