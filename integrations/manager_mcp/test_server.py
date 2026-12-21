"""Exercise actual stdio messages against the suite's temporary Flask database."""

import os
import sys
import tempfile
import threading
import unittest
from contextlib import asynccontextmanager
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import httpx
from flask import request, request_started
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from werkzeug.serving import make_server

from integrations.manager_mcp.server import Manager, origin, headless_session

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
from test_tasks import app_module, set_permissions  # noqa: E402
from modules import invoices  # noqa: E402

ADMIN = {"username": "admin", "password": "ci-test-password-only"}
READS = {"task_catalog", "list_tasks", "get_task"}
READS.update({"list_daily_projects", "get_daily_project", "daily_group_history"})
ASSET_READS = {"asset_catalog", "list_assets", "get_asset", "list_asset_units", "list_asset_loans", "list_asset_events"}
READS.update(ASSET_READS)
READS.update(
    {
        "manager_identity",
        "get_fund_summary",
        "list_fund_records",
        "get_fund_record",
        "list_reimbursements",
        "get_reimbursement_history",
        "list_invoices",
    }
)
WRITES = {"create_task", "comment_task", "update_task_progress", "set_task_status"}
WRITES.update({"create_daily_project", "comment_daily_project", "update_daily_progress", "set_daily_status"})


class ManagerTest(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.admin = app_module.app.test_client()
        if not cls.admin.post("/login", json=ADMIN).get_json()["ok"]:
            raise RuntimeError("临时管理员登录失败")
        # Chromium may hold speculative idle connections during parallel logins.
        http = make_server("127.0.0.1", 0, app_module.app, threaded=True)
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

    async def test_asset_reads_never_write(self):
        # Only the fixture client seeds records, before starting MCP.
        def seed(path, **body):
            response = self.admin.post("/api/assets/" + path, json={"request_id": uuid4().hex, **body})
            self.assertEqual(response.status_code, 200, response.get_json())
            return response.get_json()

        campus = seed("catalog/campuses", name="联调校区" + uuid4().hex[:8])["id"]
        name = "MCP & 电机#" + uuid4().hex[:8]
        item = seed("catalog/items", name=name, unit="台", kind="returnable")["id"]
        screw = seed("catalog/items", name="测试螺丝", unit="颗", kind="consumable")["id"]
        supply = seed("catalog/items", name="测试胶带", unit="卷", kind="consumable", consumable_mode="status")["id"]
        ids = seed("units/receive", item_id=item, campus_id=campus, quantity=2, reason="测试入库")["unit_ids"]
        seed("units/operate", action="borrow", units=[{"id": i, "version": 1} for i in ids], reason="测试借用")
        seed(
            "units/operate",
            action="return",
            units=[{"id": ids[0], "version": 2}],
            campus_id=campus,
            health="fault",
            reason="故障归还",
        )

        def quantity(action, count, **params):
            return seed(
                "operations",
                action=action,
                item_id=screw,
                campus_id=campus,
                quantity=count,
                reason="临时测试",
                **params,
            )

        quantity("receive", 12)
        original = quantity("consume", 4)
        quantity("correct", 4, event_id=original["event_id"])
        quantity("consume", 2)
        seen = set()

        def observe(sender, **kwargs):
            if request.path.startswith("/api/assets/"):
                seen.add((request.method, request.path))

        with request_started.connected_to(observe, app_module.app):
            async with self.session(writable=True) as client:

                async def run(tool, **args):
                    return await self.call(client, tool, **args)

                catalog = await run("asset_catalog")
                self.assertFalse(catalog["writable"])
                self.assertIn(campus, [c["id"] for c in catalog["campuses"]])
                page = await run("list_assets", keyword=name, campus_id=campus, view="equipment")
                self.assertEqual(page["total"], 1)
                self.assertEqual(page["items"][0]["lendable"], 0)
                self.assertEqual(page["items"][0]["borrowed"], 1)
                detail = await run("get_asset", item_id=screw)
                stock = next(c for c in detail["campuses"] if c["id"] == campus)
                self.assertEqual((stock["available"], stock["consumed"]), (10, 2))
                supply_info = await run("get_asset", item_id=supply)
                self.assertEqual(supply_info["campuses"][0]["supply_status"], "low")
                self.assertNotIn("available", supply_info["campuses"][0])
                units = await run("list_asset_units", item_id=item)
                self.assertEqual(units["total"], 2)
                loans = await run("list_asset_loans", item_id=item)
                self.assertEqual([u["id"] for u in loans["units"]["items"]], [ids[1]])
                self.assertTrue(loans["units"]["items"][0]["opened_at"])
                self.assertEqual(loans["quantity_loans"]["total"], 0)
                borrowed = await run("list_asset_events", activity="borrow", item_id=item, mine=True)
                self.assertEqual(borrowed["total"], 2)
                returned = await run("list_asset_events", activity="return", unit_id=ids[0], mine=True)
                self.assertEqual(returned["total"], 1)
                self.assertEqual(returned["events"][0]["member_id"], catalog["member_id"])
                consumed = await run("list_asset_events", activity="consume", item_id=screw)
                self.assertEqual([e["corrected"] for e in consumed["events"]], [False, True])
                self.assertEqual(consumed["events"][0]["item_unit"], "颗")
                self.assertNotIn("details", str(consumed))
                self.assertTrue((await client.call_tool("borrow_asset", {"item_id": item})).isError)
        self.assertEqual({method for method, _ in seen}, {"GET"})
        self.assertEqual(len(seen), 7)

    async def test_reserve_role(self):
        account = {"username": "reserve_" + uuid4().hex[:10], "password": "Mcp-test-only-987"}
        created = self.admin.post("/api/member", json=dict(account, name="梯队测试", role="reserve"))
        self.assertTrue(created.get_json()["ok"])
        self.assertTrue(app_module.app.test_client().post("/login", json=account).get_json()["ok"])
        async with self.session(account, writable=False) as client:
            for tool in ("asset_catalog", "list_assets", "list_asset_units", "list_asset_loans", "list_asset_events"):
                await self.call(client, tool, "403")
            await self.call(client, "get_asset", "403", item_id=1)
            for tool in ("get_fund_summary", "list_fund_records", "list_reimbursements", "list_invoices"):
                await self.call(client, tool, "403")
            for tool in ("get_fund_record", "get_reimbursement_history"):
                await self.call(client, tool, "403", record_id=1)

    def finance_user(self, role="member"):
        account = {"username": "finance_" + uuid4().hex[:10], "password": "Mcp-test-only-987"}
        result = self.admin.post("/api/member", json=dict(account, name="同名财务测试", role=role)).get_json()
        self.assertTrue(result["ok"], result)
        client = app_module.app.test_client()
        self.assertTrue(client.post("/login", json=account).get_json()["ok"])
        return account, result["id"], client

    def seed_invoice(self, owner, amount):
        token = uuid4().hex
        upload = self.admin.post(
            "/invoices/api/upload",
            data={
                "file": (BytesIO(b"%PDF-1.4\n% " + token.encode() + b"\n%%EOF"), "test.pdf"),
            },
        ).get_json()
        response = self.admin.post(
            "/invoices/api/upload/confirm",
            json={
                "tmp_path": upload["tmp_path"],
                "month": "2026.11",
                "date": "2026-11-23",
                "amount": amount,
                "submitter_id": owner,
                "status": "未报销",
                "invoice_number": token[:16],
            },
        )
        self.assertEqual(response.status_code, 200, response.get_json())
        return response.get_json()["rel_path"], token[:16]

    async def test_finance(self):
        first, uid, owner = self.finance_user()
        other, other_id, second = self.finance_user()
        reviewer, reviewer_id, finance = self.finance_user("manager")
        self.assertEqual(set_permissions(self.admin, reviewer_id, ["invoices.manage", "funds.review"]).status_code, 200)
        self.enterContext(patch.dict(os.environ, {"FUNDS_PERSONAL_REVIEWER_ID": str(reviewer_id)}))
        selected, number = self.seed_invoice(uid, "18.09")
        _, hidden_number = self.seed_invoice(other_id, "9.99")
        marker = "材料&" + uuid4().hex[:8]

        def submit(client, amount, links):
            response = client.post(
                "/funds/api/records",
                json={
                    "request_id": uuid4().hex,
                    "record_type": "出",
                    "self_funded": True,
                    "amount": amount,
                    "source_dest": marker,
                    "record_date": "2026-11-23",
                    "invoice_ids": links,
                },
            )
            self.assertEqual(response.status_code, 200, response.get_json())
            return response.get_json()["id"]

        paid = submit(owner, "18.09", [selected])
        pending = submit(owner, "2.05", [])
        submit(second, "9.99", [])
        path = f"/funds/api/records/{paid}"
        self.assertEqual(finance.post(path + "/review", json={"version": 1}).status_code, 200)
        choices = finance.get(path + "/personal-invoices").get_json()
        self.assertEqual(
            finance.post(
                path + "/personal-reimbursement",
                json={
                    "version": choices["version"],
                    "generation": choices["generation"],
                    "invoice_ids": [selected],
                },
            ).status_code,
            200,
        )
        files = [
            Path(p)
            for p in (invoices.META_FILE, invoices.CACHE_FILE, invoices.SNAPSHOT_FILE, invoices.SNAPSHOT_STATE_FILE)
        ]
        before = {f: f.read_bytes() for f in files}
        seen = []

        def observe(sender, **kwargs):
            if request.path.startswith(("/funds/", "/invoices/")):
                seen.append((request.method, request.path))

        with request_started.connected_to(observe, app_module.app):
            async with self.session(first, writable=True) as client, self.session(other, writable=False) as peer:

                async def run(name, **args):
                    return await self.call(client, name, **args)

                self.assertEqual((await run("manager_identity"))["user"]["id"], uid)
                self.assertEqual((await self.call(peer, "manager_identity"))["user"]["id"], other_id)
                self.assertIn("balance", await run("get_fund_summary"))
                ledger = await run("list_fund_records", keyword=marker, record_type="出", per_page=1)
                self.assertEqual((ledger["total"], len(ledger["records"])), (3, 1))
                filtered = await run("list_fund_records", keyword=marker, amount_min="18.08", date_to="2026-11-23")
                self.assertEqual(filtered["records"][0]["amount"], "18.09")
                await run("list_fund_records", date_from="bad", error="400")
                detail = await run("get_fund_record", record_id=paid)
                self.assertEqual(detail["record"]["personal_status"], "已个人报销")
                self.assertTrue(detail["record"]["personal_paid_at"])
                await run("get_fund_record", record_id=99999999, error="404")
                mine = await run("list_reimbursements", status="待补票")
                self.assertEqual([r["id"] for r in mine["records"]], [pending])
                self.assertEqual(mine["records"][0]["invoice_difference"], "2.05")
                await run("get_reimbursement_history", record_id=paid, error="403")
                own = await run("list_invoices", keyword=number, status="已个人报销")
                self.assertEqual(own["snapshot_state"], "current")
                invoice = own["invoices"][0]
                self.assertEqual(invoice["amount"], "18.09")
                self.assertEqual(invoice["archive_status"], "未报销")
                self.assertEqual(invoice["personal_progress"], "已个人报销")
                self.assertNotIn(selected, str(own))
                self.assertNotIn("personal_invoice_key", str(own))
                self.assertEqual((await run("list_invoices", mine=False, submitter_id=other_id))["total"], 0)
                self.assertEqual((await self.call(peer, "list_invoices", mine=False, keyword=number))["total"], 0)
                self.assertEqual((await self.call(peer, "list_invoices", keyword=hidden_number))["total"], 1)
                self.assertEqual((await run("manager_identity"))["user"]["id"], uid)
            async with self.session(reviewer, writable=True) as client:
                self.assertTrue((await self.call(client, "manager_identity"))["view_payment_history"])
                history = await self.call(client, "get_reimbursement_history", record_id=paid)
                self.assertEqual(history["events"][0]["operation"], "confirm")
                self.assertNotIn(selected, str(history))
                view = await self.call(client, "list_invoices", mine=False, keyword=number, status="未报销")
                self.assertEqual(view["total"], 1)
                self.assertEqual(set_permissions(self.admin, reviewer_id, []).status_code, 200)
                self.assertFalse((await self.call(client, "manager_identity"))["view_all_invoices"])
                self.assertEqual((await self.call(client, "list_invoices", mine=False, keyword=number))["total"], 0)
                await self.call(client, "get_reimbursement_history", "403", record_id=paid)
        self.assertEqual({method for method, _ in seen}, {"GET"})
        self.assertEqual({f: f.read_bytes() for f in files}, before)

    async def test_browser_identity(self):
        account, uid, _ = self.finance_user()
        url = origin(self.url)
        logins = []

        def observe(sender, **kwargs):
            if request.method == "POST":
                logins.append(request.path)

        with tempfile.TemporaryDirectory() as private, request_started.connected_to(observe, app_module.app):
            async with headless_session(url, private, uid) as browser:
                api = Manager(browser, **account, writable=False, member_id=uid)
                self.assertEqual((await api.identity())["user"]["id"], uid)
            async with headless_session(url, private, uid) as browser:
                reused = Manager(browser, None, None, False, uid)
                self.assertEqual((await reused.identity())["user"]["id"], uid)
                different = Manager(browser, None, None, True, uid + 1)
                with self.assertRaisesRegex(RuntimeError, "登录身份"):
                    await different.call("/api/task", json={"title": "拒绝跨账号"})
        self.assertEqual(logins, ["/login"])

    async def test_write_guard(self):
        api = Manager(None, "test", "test", True)
        for path in ("operations", "units/operate", "catalog/items"):
            with self.assertRaisesRegex(RuntimeError, "仅支持查询"):
                await api.call("/api/assets/" + path, json={"action": "borrow"})
        for path in (
            "/funds/api/records",
            "/funds/api/records/1/review",
            "/invoices/api/invoice/update",
            "/invoices/api/upload",
            "/invoices/api/refresh",
            "/api/task/1/../../funds",
        ):
            with self.assertRaisesRegex(RuntimeError, "仅支持查询"):
                await api.call(path, json={})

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
                return httpx.Response(
                    200, json={"ok": True, "csrf_token": "test", "authenticated": True, "user": {"id": 1}}
                )
            raise httpx.ReadTimeout("response lost")

        async with httpx.AsyncClient(base_url=self.url, transport=httpx.MockTransport(respond)) as client:
            api = Manager(client, "example", "example", True)
            api.member_id = 1
            with self.assertRaisesRegex(RuntimeError, "避免重复提交"):
                await api.call("/api/task", json={"title": "测试"})
            self.assertEqual(calls, ["/api/client/bootstrap", "/api/task"])

    async def test_missing_credentials(self):
        async with self.session({"username": "", "password": ""}) as client:
            await self.call(client, "list_tasks", "XTYF_USERNAME")
