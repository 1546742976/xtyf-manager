"""Durable, bounded-parallel LCSC supplier refresh background job tests."""
import json
import sqlite3
import tempfile
import threading
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from modules import asset_supplier_jobs as supplier_jobs
from modules.assets import migrate_assets
from test_tasks import app_module


class AssetSupplierJobsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="xtyf-supplier-jobs-")
        self.addCleanup(folder.cleanup)
        self.path = str(Path(folder.name) / "data.db")
        source = sqlite3.connect(app_module.DB_PATH)
        target = sqlite3.connect(self.path)
        source.backup(target)
        source.close()
        target.close()
        for name in ("common.DB_PATH", "app.DB_PATH", "modules.security.DB_PATH"):
            patched = patch(name, self.path)
            patched.start()
            self.addCleanup(patched.stop)
        self.addCleanup(lambda: supplier_jobs.wait_for_worker(self.path, timeout=10.0))

        with app_module.app.app_context():
            db = app_module.get_db()
            self.admin_id = self._insert_member(db, "供应商管理员", "admin")
            self.manager_id = self._insert_member(db, "供应商项管", "manager")
            self.delegated_id = self._insert_member(db, "授权成员", "member")
            self.member_id = self._insert_member(db, "普通成员", "member")
            db.execute(
                "INSERT INTO member_permissions(member_id,permission,granted_by,granted_at) VALUES(?,?,?,?)",
                (self.delegated_id, "assets.manage", self.admin_id, "2026-11-30 12:00:00"),
            )
            db.commit()

        self.admin = self._client(self.admin_id)
        self.manager = self._client(self.manager_id)
        self.delegated = self._client(self.delegated_id)
        self.member = self._client(self.member_id)
        self.campus = self._post(self.admin, "/api/assets/catalog/campuses", {"name": "后台刷新校区"})["id"]

    def _insert_member(self, db, name, role):
        return db.execute(
            "INSERT INTO members(name,username,password_hash,role,created_at) VALUES(?,?,?,?,?)",
            (name, uuid4().hex, "unused", role, "2026-11-30"),
        ).lastrowid

    def _client(self, identity):
        client = app_module.app.test_client()
        with client.session_transaction() as session:
            session.update(uid=identity, session_version=0)
        return client

    def _post(self, client, url, data, status=200):
        response = client.post(url, json={"request_id": uuid4().hex, **data})
        self.assertEqual(response.status_code, status, response.get_json())
        return response.get_json()

    def _create_part(self, name, code):
        return self._post(self.admin, "/api/assets/catalog/items", {
            "name": name, "specification": f"spec-{code}", "unit": "个",
            "kind": "consumable", "consumable_mode": "quantity", "supplier_code": code,
        })["id"]

    def _product(self, code):
        return {
            "code": code,
            "name": f"商品 {code}",
            "model": f"MPN-{code}",
            "manufacturer": "LCSC Test",
            "package": "0603",
            "description": f"desc {code}",
            "parameters": {"阻值": "10kΩ"},
            "fetched_at": "2026-11-30T10:00:00.000000+00:00",
        }

    def test_permissions_and_empty_catalog(self):
        self.assertEqual(self.member.post("/api/assets/supplier/refresh", json={}).status_code, 403)
        self.assertEqual(self.member.get("/api/assets/supplier/refresh").status_code, 403)
        self.assertEqual(self.member.get("/api/assets/supplier/refresh/" + ("a" * 32)).status_code, 403)

        # Empty catalog returns empty=True without inserting a job row.
        empty = self.admin.post("/api/assets/supplier/refresh", json={})
        self.assertEqual(empty.status_code, 200, empty.get_json())
        self.assertTrue(empty.get_json()["empty"])
        self.assertIsNone(empty.get_json()["job"])
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM asset_supplier_jobs").fetchone()[0], 0)

        # Both manager role and explicit assets.manage grant can access status & start endpoints.
        for client in (self.manager, self.delegated):
            status_resp = client.get("/api/assets/supplier/refresh")
            self.assertEqual(status_resp.status_code, 200)
            self.assertIsNone(status_resp.get_json()["job"])
            empty_resp = client.post("/api/assets/supplier/refresh", json={})
            self.assertEqual(empty_resp.status_code, 200)
            self.assertTrue(empty_resp.get_json()["empty"])

    def test_scoped_validation_and_parallel_execution_preserves_catalog_and_stock(self):
        codes = [f"C9000{i}" for i in range(1, 7)]
        item_ids = [self._create_part(f"并联测试元件{i}", code) for i, code in enumerate(codes, start=1)]
        self._post(self.admin, "/api/assets/operations", {
            "action": "receive", "item_id": item_ids[0], "campus_id": self.campus,
            "quantity": 42, "reason": "初始入库",
        })
        before_detail = self.member.get(f"/api/assets/items/{item_ids[0]}").get_json()

        # Validation errors (400 / 404).
        self.assertEqual(self.admin.post("/api/assets/supplier/refresh", json={"codes": []}).status_code, 400)
        self.assertEqual(self.admin.post("/api/assets/supplier/refresh", json={"codes": ["BAD"]}).status_code, 400)
        self.assertEqual(self.admin.post("/api/assets/supplier/refresh", json={"extra": 1}).status_code, 400)
        self.assertEqual(self.admin.post("/api/assets/supplier/refresh", json={"codes": ["C9999999"]}).status_code, 404)
        self.assertEqual(self.admin.get("/api/assets/supplier/refresh/not-a-job").status_code, 404)

        active = 0
        max_concurrent = 0
        lock = threading.Lock()
        barrier = threading.Barrier(2, timeout=3.0)

        def parallel_fetch(code):
            nonlocal active, max_concurrent
            with lock:
                active += 1
                max_concurrent = max(max_concurrent, active)
            try:
                if code in ("C90001", "C90002"):
                    barrier.wait()
                time.sleep(0.02)
                return {"status": "found", "product": self._product(code)}
            finally:
                with lock:
                    active -= 1

        with patch("modules.assets.fetch_lcsc_detail", side_effect=parallel_fetch), \
             patch.object(supplier_jobs, "REQUEST_STAGGER", 0.0):
            started = self.delegated.post("/api/assets/supplier/refresh", json={})
            self.assertEqual(started.status_code, 200, started.get_json())
            job_id = started.get_json()["job"]["id"]
            self.assertTrue(supplier_jobs.wait_for_worker(self.path, timeout=10.0))

        self.assertGreaterEqual(max_concurrent, 2, "expected concurrent LCSC fetches")
        finished = self.admin.get(f"/api/assets/supplier/refresh/{job_id}").get_json()["job"]
        self.assertEqual(finished["status"], "done")
        self.assertEqual((finished["processed"], finished["updated"], finished["failed"]), (6, 6, 0))

        after_detail = self.member.get(f"/api/assets/items/{item_ids[0]}").get_json()
        self.assertEqual(after_detail["item"].pop("supplier_products"), [self._product("C90001")])
        before_detail["item"].pop("supplier_products")
        self.assertEqual(after_detail["item"], before_detail["item"])
        self.assertEqual(after_detail["campuses"], before_detail["campuses"])

    def test_deduplication_and_fifo_queueing(self):
        self._create_part("队列元件1", "C81001")
        self._create_part("队列元件2", "C81002")
        release = threading.Event()
        entered = threading.Event()
        calls = []

        def blocked_fetch(code):
            calls.append(code)
            entered.set()
            release.wait(timeout=5.0)
            return {"status": "found", "product": self._product(code)}

        with patch("modules.assets.fetch_lcsc_detail", side_effect=blocked_fetch), \
             patch.object(supplier_jobs, "REQUEST_STAGGER", 0.0):
            first = self.admin.post("/api/assets/supplier/refresh", json={}).get_json()
            self.assertFalse(first["reused"])
            self.assertTrue(entered.wait(timeout=3.0))

            # Duplicate 'all' reuses existing active job.
            dup_all = self.manager.post("/api/assets/supplier/refresh", json={}).get_json()
            self.assertTrue(dup_all["reused"])
            self.assertEqual(dup_all["job"]["id"], first["job"]["id"])

            # Distinct scoped job queues behind the running job, and duplicate scoped reuses it.
            scoped_one = self.admin.post("/api/assets/supplier/refresh", json={"codes": ["C81001"]}).get_json()
            self.assertFalse(scoped_one["reused"])
            self.assertEqual(scoped_one["job"]["status"], "queued")

            scoped_dup = self.manager.post("/api/assets/supplier/refresh", json={"codes": ["C81001"]}).get_json()
            self.assertTrue(scoped_dup["reused"])
            self.assertEqual(scoped_dup["job"]["id"], scoped_one["job"]["id"])

            scoped_two = self.admin.post("/api/assets/supplier/refresh", json={"codes": ["C81002"]}).get_json()
            self.assertFalse(scoped_two["reused"])

            # Catalog exposes active job to managers only.
            admin_cat = self.admin.get("/api/assets/catalog").get_json()
            member_cat = self.member.get("/api/assets/catalog").get_json()
            self.assertEqual(admin_cat["supplier_refresh"]["id"], first["job"]["id"])
            self.assertIsNone(member_cat["supplier_refresh"])

            release.set()
            self.assertTrue(supplier_jobs.wait_for_worker(self.path, timeout=10.0))

        self.assertEqual(self.admin.get(f"/api/assets/supplier/refresh/{first['job']['id']}").get_json()["job"]["status"], "done")
        self.assertEqual(self.admin.get(f"/api/assets/supplier/refresh/{scoped_one['job']['id']}").get_json()["job"]["status"], "done")
        self.assertEqual(self.admin.get(f"/api/assets/supplier/refresh/{scoped_two['job']['id']}").get_json()["job"]["status"], "done")
        self.assertIsNone(self.admin.get("/api/assets/catalog").get_json()["supplier_refresh"])

    def test_circuit_breaker_on_limited_and_consecutive_unavailable(self):
        codes = [f"C7100{i}" for i in range(1, 7)]
        for i, code in enumerate(codes, start=1):
            self._create_part(f"熔断元件{i}", code)

        # Case 1: 'limited' stops submission and preserves already-found products.
        def limited_fetch(code):
            if code == "C71001":
                return {"status": "found", "product": self._product(code)}
            return {"status": "limited", "message": "商城暂时限制查询，请稍后重试"}

        with patch("modules.assets.fetch_lcsc_detail", side_effect=limited_fetch), \
             patch.object(supplier_jobs, "REQUEST_STAGGER", 0.0):
            job_id = self.admin.post("/api/assets/supplier/refresh", json={}).get_json()["job"]["id"]
            self.assertTrue(supplier_jobs.wait_for_worker(self.path, timeout=10.0))

        limited_job = self.admin.get(f"/api/assets/supplier/refresh/{job_id}").get_json()["job"]
        self.assertEqual(limited_job["status"], "interrupted")
        self.assertIn("刷新中止：", limited_job["message"])
        with closing(sqlite3.connect(self.path)) as db:
            saved = [r[0] for r in db.execute("SELECT code FROM asset_supplier_products ORDER BY code")]
            self.assertIn("C71001", saved)

        # Case 2: 3 consecutive 'unavailable' responses stop further submissions.
        seen_codes = []

        def unavailable_fetch(code):
            seen_codes.append(code)
            return {"status": "unavailable", "message": "无法连接商城接口或查询超时"}

        with patch("modules.assets.fetch_lcsc_detail", side_effect=unavailable_fetch), \
             patch.object(supplier_jobs, "REQUEST_STAGGER", 0.0), \
             patch.dict("os.environ", {"ASSET_SUPPLIER_REFRESH_WORKERS": "1"}):
            job2_id = self.admin.post("/api/assets/supplier/refresh", json={"codes": codes}).get_json()["job"]["id"]
            self.assertTrue(supplier_jobs.wait_for_worker(self.path, timeout=10.0))

        job2 = self.admin.get(f"/api/assets/supplier/refresh/{job2_id}").get_json()["job"]
        self.assertEqual(job2["status"], "interrupted")
        self.assertEqual(len(seen_codes), 3)
        self.assertEqual(job2["failed"], 3)

    def test_revoked_actor_aborts_queued_job(self):
        self._create_part("权限撤回测试", "C61001")
        user = {"id": self.delegated_id, "name": "授权成员", "session_version": 0}
        job, reused = supplier_jobs.enqueue("codes", ["C61001"], user, db_path=self.path)
        self.assertFalse(reused)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE members SET session_version=1 WHERE id=?", (self.delegated_id,))

        with patch("modules.assets.fetch_lcsc_detail") as mocked_fetch:
            supplier_jobs.start_supplier_refresh_worker(self.path)
            self.assertTrue(supplier_jobs.wait_for_worker(self.path, timeout=10.0))
            mocked_fetch.assert_not_called()

        done = self.admin.get(f"/api/assets/supplier/refresh/{job['id']}").get_json()["job"]
        self.assertEqual(done["status"], "error")
        self.assertIn("权限已变更", done["message"])

    def test_stale_running_row_is_recovered(self):
        self._create_part("卡死恢复测试", "C51001")
        stale_id = uuid4().hex
        old_ts = time.time() - supplier_jobs.STALE_SECONDS - 10
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                "INSERT INTO asset_supplier_jobs("
                "id,scope,codes,actor_id,actor_name,session_version,status,total,processed,updated,failed,"
                "current_code,errors,message,worker_pid,created_at,started_at,updated_at"
                ") VALUES(?,?,?,?,?,?,'running',1,0,0,0,'C51001','[]','running',0,?,?,?)",
                (stale_id, "all", json.dumps(["C51001"]), self.admin_id, "管理员", 0, old_ts, old_ts, old_ts),
            )

        with patch("modules.assets.fetch_lcsc_detail", return_value={"status": "found", "product": self._product("C51001")}):
            new_job = self.admin.post("/api/assets/supplier/refresh", json={}).get_json()["job"]
            self.assertNotEqual(new_job["id"], stale_id)
            self.assertTrue(supplier_jobs.wait_for_worker(self.path, timeout=10.0))

        stale_row = self.admin.get(f"/api/assets/supplier/refresh/{stale_id}").get_json()["job"]
        self.assertEqual(stale_row["status"], "interrupted")
        fresh_row = self.admin.get(f"/api/assets/supplier/refresh/{new_job['id']}").get_json()["job"]
        self.assertEqual(fresh_row["status"], "done")

    def test_migrate_assets_is_idempotent_with_supplier_jobs(self):
        with closing(sqlite3.connect(self.path)) as db:
            migrate_assets(db)
            migrate_assets(db)
            indexes = {r[1] for r in db.execute("PRAGMA index_list(asset_supplier_jobs)")}
            self.assertIn("idx_asset_supplier_jobs_queue", indexes)
            self.assertIn("idx_asset_supplier_jobs_running", indexes)
