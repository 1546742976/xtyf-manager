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
READS.update({"list_daily_projects", "get_daily_project", "daily_group_history"})
WRITES = {"create_task", "comment_task", "update_task_progress", "set_task_status"}
WRITES.update({"create_daily_project", "comment_daily_project", "update_daily_progress", "set_daily_status"})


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

    async def test_daily_lifecycle(self):
        async with self.session() as client:

            async def run(tool, **args):
                return await self.call(client, tool, **args)

            owner = (await run("task_catalog"))["me"]["id"]
            title = "日常 & # " + uuid4().hex
            project = await run(
                "create_daily_project",
                title=title,
                detail="保留计划",
                groups={"mechanical": [owner], "vision": [owner]},
            )
            pid = project["id"]
            args = {"project_id": pid, "version": project["version"]}
            page = await run("list_daily_projects", keyword=title, member_id=owner, status="未开始")
            self.assertEqual([p["id"] for p in page["projects"]], [pid])
            self.assertEqual((await run("list_daily_projects", keyword=title, mine=True))["total"], 1)
            self.assertEqual((await run("list_daily_projects", keyword=title, member_id=owner + 99999))["total"], 0)
            blocked = await run(
                "set_daily_status", **args, status="阻塞", blocker_reason="待采购", blocker_next_action="下单"
            )
            await run("comment_daily_project", **args, comment="过期评论", error="409")
            args["version"] = blocked["version"]
            active = await run("set_daily_status", **args, status="进行中", blocker_result="已到货")
            args["version"] = active["version"]
            await run("comment_daily_project", **args, comment="已清点")
            group = {"stage": "mechanical", "group_version": active["group_versions"]["mechanical"]}
            partial = await run("update_daily_progress", **args, **group, progress=60, note="装配中")
            self.assertEqual(partial["progress"], 30)
            self.assertEqual(partial["version"], active["version"])
            await run("update_daily_progress", **args, **group, progress=90, error="409")
            await run("set_daily_status", **args, status="已完成", group_versions=active["group_versions"], error="409")
            await run("set_daily_status", **args, status="已完成", error="group_versions")
            history = await run("daily_group_history", project_id=pid, stage="mechanical")
            self.assertEqual(history["updates"][0]["note"], "装配中")
            info = await run("get_daily_project", project_id=pid)
            self.assertEqual(info["logs"][0]["note"], "已清点")
            self.assertNotIn("before_json", str(info))
            self.assertEqual(info["project"]["detail"], "保留计划")
            done = await run("set_daily_status", **args, status="已完成", group_versions=partial["group_versions"])
            self.assertEqual(done["progress"], 100)
            args["version"] = done["version"]
            await run("comment_daily_project", **args, comment="拒绝", error="409")
            reopened = await run(
                "set_daily_status",
                **args,
                status="进行中",
                note="返工",
                group_versions=done["group_versions"],
                reopen_progress={"vision": 80},
            )
            self.assertEqual(reopened["progress"], 90)
            args["version"] = reopened["version"]
            cancelled = await run("set_daily_status", **args, status="已取消", note="调整计划")
            self.assertEqual(cancelled["status"], "已取消")

    async def test_daily_catalog_group(self):
        name = "硬件" + uuid4().hex[:8]
        gid = self.admin.post("/api/groups", json={"name": name}).get_json()["id"]
        stage = f"group-{gid}"
        async with self.session() as client:
            catalog = await self.call(client, "task_catalog")
            self.assertEqual(catalog["daily_stages"][stage], name)
            owner = catalog["me"]["id"]
            detail = "标记" + uuid4().hex
            p = await self.call(
                client, "create_daily_project", title="分组测试", detail=detail, groups={stage: [owner]}
            )
            pid = p["id"]
            new_name = "测试" + uuid4().hex[:8]
            self.assertEqual(self.admin.post(f"/api/groups/{gid}", json={"name": new_name}).status_code, 200)
            page = await self.call(client, "list_daily_projects", keyword=detail)
            self.assertEqual(page["projects"][0]["groups"][0]["name"], new_name)
            result = await self.call(
                client,
                "update_daily_progress",
                project_id=pid,
                version=p["version"],
                stage=stage,
                group_version=p["group_versions"][stage],
                progress=100,
            )
            self.assertEqual(result["status"], "已完成")

    async def test_daily_owner_boundaries(self):
        account = {"username": "daily_" + uuid4().hex[:10], "password": "Mcp-test-only-987"}
        uid = self.admin.post("/api/member", json=dict(account, name="组负责人")).get_json()["id"]
        self.assertTrue(app_module.app.test_client().post("/login", json=account).get_json()["ok"])
        admin_id = self.admin.get("/api/data").get_json()["me"]["id"]
        async with self.session(account) as client:
            p = await self.call(
                client, "create_daily_project", title="按组授权", groups={"mechanical": [uid], "electrical": [admin_id]}
            )
            args = {"project_id": p["id"], "version": p["version"]}
            await self.call(client, "comment_daily_project", **args, comment="开始")
            await self.call(
                client,
                "update_daily_progress",
                "403",
                **args,
                stage="electrical",
                group_version=p["group_versions"]["electrical"],
                progress=100,
            )
            await self.call(
                client, "set_daily_status", "403", **args, status="已完成", group_versions=p["group_versions"]
            )
            updated = await self.call(
                client,
                "update_daily_progress",
                **args,
                stage="mechanical",
                group_version=p["group_versions"]["mechanical"],
                progress=100,
            )
            self.assertEqual(updated["status"], "进行中")
            self.assertEqual(updated["progress"], 50)

    async def test_read_only(self):
        async with self.session(writable=False) as client:
            self.assertEqual({t.name for t in (await client.list_tools()).tools}, READS)
            self.assertFalse((await self.call(client, "task_catalog"))["writable"])
            self.assertTrue((await client.call_tool("create_task", {"title": "禁止创建"})).isError)
            self.assertTrue((await client.call_tool("create_daily_project", {"title": "禁止", "groups": {}})).isError)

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
