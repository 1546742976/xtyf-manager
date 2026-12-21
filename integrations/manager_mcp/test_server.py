"""Exercise actual stdio messages against the suite's temporary Flask database."""

import os
import sys
import threading
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

import httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from werkzeug.serving import make_server

from integrations.manager_mcp.server import Manager, origin

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
from test_tasks import app_module  # noqa: E402

ADMIN = {"username": "admin", "password": "ci-test-password-only"}
READS = {"task_catalog", "list_tasks", "get_task"}
WRITES = {"create_task", "comment_task", "update_task_progress", "set_task_status"}


class ManagerTest(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.admin = app_module.app.test_client()
        if not cls.admin.post("/login", json=ADMIN).get_json()["ok"]:
            raise RuntimeError("临时管理员登录失败")
        http = make_server("127.0.0.1", 0, app_module.app)
        cls.url = f"http://127.0.0.1:{http.server_port}"
        thread = threading.Thread(target=http.serve_forever, daemon=True)
        thread.start()
        cls.addClassCleanup(http.server_close)
        cls.addClassCleanup(thread.join)
        cls.addClassCleanup(http.shutdown)

    @asynccontextmanager
    async def session(self, credentials=ADMIN, writable=True):
        params = StdioServerParameters(
            command=os.getenv("MCP_TEST_PYTHON", sys.executable),
            args=["-X", "utf8", str(Path(__file__).with_name("server.py"))],
            env={
                "XTYF_URL": self.url,
                "XTYF_USERNAME": credentials["username"],
                "XTYF_PASSWORD": credentials["password"],
                "XTYF_ALLOW_WRITE": "1" if writable else "0",
            },
        )
        async with stdio_client(params) as streams, ClientSession(*streams) as client:
            await client.initialize()
            yield client

    async def call(self, client, name, error=None, **args):
        result = await client.call_tool(name, args)
        if error:
            self.assertTrue(result.isError)
            self.assertIn(error, result.content[0].text)
        else:
            self.assertFalse(result.isError, result.content)
            return result.structuredContent

    async def test_round_trip(self):
        async with self.session() as client:
            tools = (await client.list_tools()).tools
            self.assertEqual({t.name for t in tools}, READS | WRITES)
            self.assertEqual({t.name for t in tools if t.annotations.readOnlyHint}, READS)
            catalog = await self.call(client, "task_catalog")
            self.assertNotIn("username", str(catalog))
            owner = catalog["me"]["id"]
            title = "MCP 测试 " + uuid4().hex
            created = await self.call(client, "create_task", title=title, owner_id=owner)
            args = {"task_id": created["id"], "version": created["version"]}
            page = await self.call(client, "list_tasks", keyword=title, member_id=owner, status="未开始")
            self.assertEqual(page["tasks"][0]["id"], created["id"])
            blocked = await self.call(
                client,
                "set_task_status",
                **args,
                status="阻塞",
                blocker_reason="等材料",
                blocker_next_action="联系仓库",
            )
            await self.call(client, "comment_task", "409", **args, comment="旧版本")
            args["version"] = blocked["version"]
            active = await self.call(client, "set_task_status", **args, status="进行中", blocker_result="已拿到")
            args["version"] = active["version"]
            await self.call(client, "update_task_progress", **args, progress=101, error="100")
            updated = await self.call(client, "update_task_progress", **args, progress=65, note="装配")
            args["version"] = updated["version"]
            await self.call(client, "comment_task", **args, comment="  ", error="评论不能为空")
            await self.call(client, "comment_task", **args, comment="准备测试")
            detail = await self.call(client, "get_task", task_id=created["id"])
            self.assertEqual(detail["logs"][0]["note"], "准备测试")
            self.assertNotIn("旧版本", str(detail))
            self.assertEqual(detail["task"]["progress"], 65)
            self.assertEqual(detail["task"]["version"], args["version"])
            done = await self.call(client, "update_task_progress", **args, progress=100)
            self.assertEqual(done["status"], "已完成")

    async def test_read_only(self):
        async with self.session(writable=False) as client:
            self.assertEqual({t.name for t in (await client.list_tools()).tools}, READS)
            self.assertFalse((await self.call(client, "task_catalog"))["writable"])
            self.assertTrue((await client.call_tool("create_task", {"title": "禁止创建"})).isError)

    async def test_member(self):
        account = {"username": "mcp_" + uuid4().hex[:10], "password": "Mcp-test-only-987"}
        self.assertTrue(self.admin.post("/api/member", json=dict(account, name="测试队员")).get_json()["ok"])
        task = self.admin.post("/api/task", json={"title": "其他人的任务"}).get_json()
        async with self.session(account) as client:
            await self.call(client, "list_tasks", "初始密码")
            self.assertTrue(app_module.app.test_client().post("/login", json=account).get_json()["ok"])
            await self.call(
                client, "set_task_status", "403", task_id=task["id"], version=task["version"], status="已完成"
            )

    def test_address(self):
        for value in ["http://example.org", "https://user:pass@example.org", "https://example.org/api"]:
            with self.assertRaises(ValueError):
                origin(value)
        self.assertEqual(origin("https://example.org").host, "example.org")

    async def test_uncertain_write_is_not_replayed(self):
        calls = []

        def respond(request):
            calls.append(request.url.path)
            if request.method == "GET":
                return httpx.Response(200, json={"ok": True, "csrf_token": "test", "authenticated": True})
            raise httpx.ReadTimeout("response lost")

        async with httpx.AsyncClient(base_url=self.url, transport=httpx.MockTransport(respond)) as client:
            api = Manager(client, "example", "example", True)
            with self.assertRaisesRegex(RuntimeError, "避免重复提交"):
                await api.call("/api/task", json={"title": "测试"})
            self.assertEqual(calls, ["/api/client/bootstrap", "/api/task"])

    async def test_missing_credentials(self):
        async with self.session({"username": "", "password": ""}) as client:
            await self.call(client, "list_tasks", "XTYF_USERNAME")
