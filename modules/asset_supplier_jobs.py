"""Durable SQLite queue and bounded-parallel worker for LCSC supplier refreshes."""
import concurrent.futures
import json
import logging
import os
import re
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager

import common

LCSC_CODE_RE = re.compile(r"C[1-9][0-9]{0,17}")
JOB_ID_RE = re.compile(r"[0-9a-f]{32}")
LCSC_BINDINGS = """
    SELECT code FROM asset_identifiers WHERE supplier='lcsc-cn'
    UNION
    SELECT code FROM asset_code_aliases WHERE namespace='lcsc-cn' AND item_id IS NOT NULL
"""
TERMINAL_STATUSES = {"done", "interrupted", "error"}
ACTIVE_STATUSES = {"queued", "running"}

DEFAULT_CONCURRENCY = 4
MAX_CONCURRENCY = 8
REQUEST_STAGGER = 0.05
STALE_SECONDS = 60.0
MAX_ACTIVE_JOBS = 5
MAX_SCOPED_CODES = 200
HISTORY_LIMIT = 50

_worker_guard = threading.Lock()
_workers = {}
_pending_wakeup = {}


class QueueFullError(Exception):
    """Raised when the active supplier refresh queue is at capacity."""


def _reset_workers_after_fork():
    global _worker_guard, _workers, _pending_wakeup
    _worker_guard = threading.Lock()
    _workers = {}
    _pending_wakeup = {}


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_workers_after_fork)


def _resolve_workers(workers=None):
    raw = os.environ.get("ASSET_SUPPLIER_REFRESH_WORKERS") if workers is None else workers
    try:
        value = int(raw) if raw not in (None, "") else DEFAULT_CONCURRENCY
    except (TypeError, ValueError):
        value = DEFAULT_CONCURRENCY
    return max(1, min(value, MAX_CONCURRENCY))


@contextmanager
def _db(db_path=None):
    path = db_path or common.DB_PATH
    db = sqlite3.connect(path, timeout=15)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA busy_timeout=15000")
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA foreign_keys=ON")
        with db:
            yield db
    finally:
        db.close()


def migrate(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS asset_supplier_jobs (
            id TEXT PRIMARY KEY,
            scope TEXT NOT NULL CHECK(scope IN ('all','codes')),
            codes TEXT NOT NULL,
            actor_id INTEGER NOT NULL,
            actor_name TEXT NOT NULL,
            session_version INTEGER NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('queued','running','done','interrupted','error')),
            total INTEGER NOT NULL DEFAULT 0,
            processed INTEGER NOT NULL DEFAULT 0,
            updated INTEGER NOT NULL DEFAULT 0,
            failed INTEGER NOT NULL DEFAULT 0,
            current_code TEXT NOT NULL DEFAULT '',
            errors TEXT NOT NULL DEFAULT '[]',
            message TEXT NOT NULL DEFAULT '',
            worker_pid INTEGER NOT NULL DEFAULT 0,
            created_at REAL NOT NULL,
            started_at REAL,
            updated_at REAL NOT NULL,
            finished_at REAL
        );
        CREATE INDEX IF NOT EXISTS idx_asset_supplier_jobs_queue
            ON asset_supplier_jobs(status, created_at, id);
        CREATE UNIQUE INDEX IF NOT EXISTS idx_asset_supplier_jobs_running
            ON asset_supplier_jobs(status) WHERE status='running';
    """)


def upsert_supplier_product(db, code, product):
    db.execute(f"""
        INSERT INTO asset_supplier_products(code,metadata,fetched_at)
        SELECT ?,?,? WHERE EXISTS (SELECT 1 FROM ({LCSC_BINDINGS}) WHERE code=?)
        ON CONFLICT(code) DO UPDATE SET metadata=excluded.metadata,fetched_at=excluded.fetched_at
        WHERE excluded.fetched_at >= asset_supplier_products.fetched_at
    """, (code, json.dumps(product, ensure_ascii=False), product["fetched_at"], code))


def _serialize(row):
    if row is None:
        return None
    try:
        errors = json.loads(row["errors"]) if row["errors"] else []
    except (ValueError, TypeError):
        errors = []
    return {
        "id": row["id"],
        "scope": row["scope"],
        "total": row["total"],
        "processed": row["processed"],
        "updated": row["updated"],
        "failed": row["failed"],
        "status": row["status"],
        "current_code": row["current_code"],
        "errors": errors if isinstance(errors, list) else [],
        "message": row["message"],
        "actor_id": row["actor_id"],
        "actor_name": row["actor_name"],
        "created_at": row["created_at"],
        "started_at": row["started_at"],
        "updated_at": row["updated_at"],
        "finished_at": row["finished_at"],
    }


def actor_is_current(db, actor_id, session_version):
    return db.execute(
        "SELECT 1 FROM members m WHERE m.id=? AND m.is_active=1 "
        "AND m.deleted_at IS NULL AND m.must_change_password=0 "
        "AND m.session_version=? "
        "AND (m.role IN ('admin','manager') OR EXISTS ("
        "SELECT 1 FROM member_permissions p WHERE p.member_id=m.id AND p.permission='assets.manage'))",
        (actor_id, session_version),
    ).fetchone() is not None


def _pid_dead(pid):
    if os.name != "posix" or not pid or pid == os.getpid():
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    return False


def _is_stale_row(row, now):
    if row is None or row["status"] != "running":
        return False
    return (now - float(row["updated_at"])) > STALE_SECONDS or _pid_dead(row["worker_pid"])


def _recover_stale(db, now=None):
    now = time.time() if now is None else now
    recovered = 0
    for row in db.execute("SELECT * FROM asset_supplier_jobs WHERE status='running'").fetchall():
        if _is_stale_row(row, now):
            db.execute(
                "UPDATE asset_supplier_jobs SET status='interrupted',current_code='',"
                "message='服务重启或超时，刷新已中断，请重新发起',updated_at=?,finished_at=? "
                "WHERE id=? AND status='running'",
                (now, now, row["id"]),
            )
            recovered += 1
    return recovered


def _recover_if_needed(db_path=None):
    now = time.time()
    with _db(db_path) as db:
        running = db.execute("SELECT * FROM asset_supplier_jobs WHERE status='running'").fetchone()
        if running and _is_stale_row(running, now):
            db.execute("BEGIN IMMEDIATE")
            _recover_stale(db, now)


def active_job(db):
    row = db.execute(
        "SELECT * FROM asset_supplier_jobs WHERE status IN ('running','queued') "
        "ORDER BY CASE status WHEN 'running' THEN 0 ELSE 1 END, created_at, id LIMIT 1"
    ).fetchone()
    return _serialize(row)


def _queued_count(db):
    return db.execute(
        "SELECT COUNT(*) FROM asset_supplier_jobs WHERE status='queued'"
    ).fetchone()[0]


def get_active_state(db_path=None):
    _recover_if_needed(db_path)
    with _db(db_path) as db:
        job = active_job(db)
        queued = _queued_count(db)
    if queued:
        start_supplier_refresh_worker(db_path)
    return job, queued


def get_job(job_id, db_path=None):
    if not isinstance(job_id, str) or not JOB_ID_RE.fullmatch(job_id):
        return None, 0
    _recover_if_needed(db_path)
    with _db(db_path) as db:
        row = db.execute("SELECT * FROM asset_supplier_jobs WHERE id=?", (job_id,)).fetchone()
        queued = _queued_count(db)
    if row is not None and row["status"] == "queued":
        start_supplier_refresh_worker(db_path)
    return _serialize(row), queued


def _prune_history(db):
    db.execute(
        "DELETE FROM asset_supplier_jobs WHERE status IN ('done','interrupted','error') "
        "AND id NOT IN ("
        "SELECT id FROM asset_supplier_jobs WHERE status IN ('done','interrupted','error') "
        "ORDER BY created_at DESC, id DESC LIMIT ?)",
        (HISTORY_LIMIT,),
    )


def enqueue(scope, codes, user, db_path=None):
    if scope not in ("all", "codes"):
        raise ValueError("Invalid supplier refresh scope")
    codes_json = json.dumps(list(codes), ensure_ascii=False)
    now = time.time()
    with _db(db_path) as db:
        db.execute("BEGIN IMMEDIATE")
        _recover_stale(db, now)
        if scope == "all":
            existing = db.execute(
                "SELECT * FROM asset_supplier_jobs WHERE scope='all' AND status IN ('queued','running') "
                "ORDER BY CASE status WHEN 'running' THEN 0 ELSE 1 END, created_at, id LIMIT 1"
            ).fetchone()
        else:
            existing = db.execute(
                "SELECT * FROM asset_supplier_jobs WHERE scope='codes' AND codes=? AND status IN ('queued','running') "
                "ORDER BY CASE status WHEN 'running' THEN 0 ELSE 1 END, created_at, id LIMIT 1",
                (codes_json,),
            ).fetchone()
        if existing is not None:
            return _serialize(existing), True
        active_count = db.execute(
            "SELECT COUNT(*) FROM asset_supplier_jobs WHERE status IN ('queued','running')"
        ).fetchone()[0]
        if active_count >= MAX_ACTIVE_JOBS:
            raise QueueFullError("后台刷新队列已满，请等待当前任务完成后再试")
        _prune_history(db)
        job_id = uuid.uuid4().hex
        total = len(codes)
        message = f"已加入后台队列（共 {total} 个编号）"
        db.execute(
            "INSERT INTO asset_supplier_jobs("
            "id,scope,codes,actor_id,actor_name,session_version,status,total,processed,updated,failed,"
            "current_code,errors,message,worker_pid,created_at,updated_at"
            ") VALUES(?,?,?,?,?,?,'queued',?,0,0,0,'','[]',?,0,?,?)",
            (job_id, scope, codes_json, user["id"], user["name"], user["session_version"],
             total, message, now, now),
        )
        created = db.execute("SELECT * FROM asset_supplier_jobs WHERE id=?", (job_id,)).fetchone()
        return _serialize(created), False


def _claim_next(db_path=None):
    now = time.time()
    with _db(db_path) as db:
        db.execute("BEGIN IMMEDIATE")
        _recover_stale(db, now)
        if db.execute("SELECT 1 FROM asset_supplier_jobs WHERE status='running'").fetchone():
            return None
        while True:
            row = db.execute(
                "SELECT * FROM asset_supplier_jobs WHERE status='queued' ORDER BY created_at, id LIMIT 1"
            ).fetchone()
            if row is None:
                return None
            if not actor_is_current(db, row["actor_id"], row["session_version"]):
                db.execute(
                    "UPDATE asset_supplier_jobs SET status='error',current_code='',"
                    "message='发起人的账号或资产管理权限已变更，请重新登录后发起',updated_at=?,finished_at=? "
                    "WHERE id=?",
                    (now, now, row["id"]),
                )
                continue
            codes = json.loads(row["codes"])
            if not codes:
                db.execute(
                    "UPDATE asset_supplier_jobs SET status='done',current_code='',"
                    "message='当前没有已关联的嘉立创 C 编号。',updated_at=?,finished_at=? WHERE id=?",
                    (now, now, row["id"]),
                )
                continue
            db.execute(
                "UPDATE asset_supplier_jobs SET status='running',worker_pid=?,started_at=?,updated_at=?,"
                "message='正在并行刷新嘉立创商品资料…' WHERE id=?",
                (os.getpid(), now, now, row["id"]),
            )
            claimed = db.execute("SELECT * FROM asset_supplier_jobs WHERE id=?", (row["id"],)).fetchone()
            return dict(claimed)


def _check_actor_still_current(db_path, actor_id, session_version):
    with _db(db_path) as db:
        return actor_is_current(db, actor_id, session_version)


def _safe_fetch(fetch_fn, code):
    try:
        result = fetch_fn(code)
    except Exception:
        logging.exception("LCSC detail fetch failed unexpectedly for %s", code)
        return {"status": "unavailable", "message": "商城接口异常"}
    if not isinstance(result, dict):
        return {"status": "unavailable", "message": "商城接口返回格式异常"}
    return result


def _flush_progress(db_path, job_id, found_items, processed, updated, failed, current_code, errors, message):
    now = time.time()
    errors_json = json.dumps(errors, ensure_ascii=False)
    with _db(db_path) as db:
        db.execute("BEGIN IMMEDIATE")
        for code, product in found_items:
            upsert_supplier_product(db, code, product)
        db.execute(
            "UPDATE asset_supplier_jobs SET processed=?,updated=?,failed=?,current_code=?,errors=?,"
            "message=?,updated_at=? WHERE id=? AND status='running'",
            (processed, updated, failed, current_code, errors_json, message, now, job_id),
        )


def _finish_job(db_path, job_id, status, processed, updated, failed, errors, message):
    now = time.time()
    errors_json = json.dumps(errors, ensure_ascii=False)
    with _db(db_path) as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "UPDATE asset_supplier_jobs SET status=?,processed=?,updated=?,failed=?,current_code='',"
            "errors=?,message=?,updated_at=?,finished_at=? WHERE id=? AND status='running'",
            (status, processed, updated, failed, errors_json, message, now, now, job_id),
        )


def _fail_job(db_path, job_id, error_message):
    now = time.time()
    with _db(db_path) as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "UPDATE asset_supplier_jobs SET status='error',current_code='',message=?,updated_at=?,finished_at=? "
            "WHERE id=? AND status='running'",
            (error_message, now, now, job_id),
        )


def _execute_job(db_path, job, fetch_fn=None, workers=None, stagger=None):
    if fetch_fn is None:
        from modules.assets import fetch_lcsc_detail
        fetch_fn = fetch_lcsc_detail
    codes = json.loads(job["codes"])
    total = len(codes)
    if not total:
        _finish_job(db_path, job["id"], "done", 0, 0, 0, [], "当前没有已关联的嘉立创 C 编号。")
        return
    worker_count = min(_resolve_workers(workers), total)
    delay = REQUEST_STAGGER if stagger is None else max(0.0, float(stagger))

    pending_iter = iter(codes)
    in_flight = {}
    stop_submitting = False
    interrupted = ""
    updated = 0
    failed = 0
    processed = 0
    consecutive_unavailable = 0
    errors = []
    last_auth_check = 0
    checked_initial_auth = False

    with concurrent.futures.ThreadPoolExecutor(max_workers=worker_count, thread_name_prefix="lcsc-fetch") as executor:
        while True:
            while not stop_submitting and len(in_flight) < worker_count:
                if not checked_initial_auth or (processed - last_auth_check >= 20):
                    checked_initial_auth = True
                    last_auth_check = processed
                    if not _check_actor_still_current(db_path, job["actor_id"], job["session_version"]):
                        stop_submitting = True
                        interrupted = "发起人的账号或资产管理权限已变更，刷新已中止"
                        break
                try:
                    code = next(pending_iter)
                except StopIteration:
                    stop_submitting = True
                    break
                if delay > 0 and (in_flight or processed > 0):
                    time.sleep(delay)
                future = executor.submit(_safe_fetch, fetch_fn, code)
                in_flight[future] = code

            if not in_flight:
                break

            done, _ = concurrent.futures.wait(
                in_flight.keys(), return_when=concurrent.futures.FIRST_COMPLETED
            )
            found_items = []
            current_code = ""
            for future in done:
                code = in_flight.pop(future)
                current_code = code
                result = future.result()
                processed += 1
                status = result.get("status")
                if status == "found" and isinstance(result.get("product"), dict):
                    updated += 1
                    consecutive_unavailable = 0
                    found_items.append((code, result["product"]))
                else:
                    failed += 1
                    msg = result.get("message") or "商城接口暂时无法响应"
                    if len(errors) < 3:
                        errors.append(f"{code} {msg}")
                    if status == "limited":
                        consecutive_unavailable = 0
                        stop_submitting = True
                        if not interrupted:
                            interrupted = msg
                    elif status == "unavailable":
                        consecutive_unavailable += 1
                        if consecutive_unavailable >= 3:
                            stop_submitting = True
                            if not interrupted:
                                interrupted = msg
                    else:
                        consecutive_unavailable = 0

            progress_message = f"正在刷新 {current_code} · 已完成 {processed}/{total}（更新 {updated}，失败 {failed}）"
            _flush_progress(
                db_path, job["id"], found_items, processed, updated, failed,
                current_code, errors, progress_message,
            )

    final_status = "interrupted" if interrupted else "done"
    detail = f"刷新中止：{interrupted}" if interrupted else ("；".join(errors) if errors else "")
    summary = f"嘉立创资料已更新 {updated} 条，失败 {failed} 条。{detail}"
    _finish_job(db_path, job["id"], final_status, processed, updated, failed, errors, summary)


def _worker_loop(key, db_path):
    try:
        while True:
            with _worker_guard:
                _pending_wakeup.pop(key, None)
            while True:
                claimed = _claim_next(db_path)
                if not claimed:
                    break
                try:
                    _execute_job(db_path, claimed)
                except Exception as exc:
                    logging.exception("LCSC supplier refresh job failed: %s", claimed["id"])
                    _fail_job(db_path, claimed["id"], str(exc) or "后台刷新异常")
            with _worker_guard:
                if _pending_wakeup.pop(key, False):
                    continue
                if _workers.get(key) is threading.current_thread():
                    _workers.pop(key, None)
                return
    except Exception:
        logging.exception("LCSC supplier refresh worker crashed")
        with _worker_guard:
            if _workers.get(key) is threading.current_thread():
                _workers.pop(key, None)
            _pending_wakeup.pop(key, None)


def start_supplier_refresh_worker(db_path=None):
    path = db_path or common.DB_PATH
    key = os.path.abspath(path)
    with _worker_guard:
        _pending_wakeup[key] = True
        existing = _workers.get(key)
        if existing is not None and existing.is_alive():
            return existing
        _pending_wakeup.pop(key, None)
        thread = threading.Thread(
            target=_worker_loop,
            args=(key, path),
            name="asset-supplier-refresh",
            daemon=True,
        )
        _workers[key] = thread
        thread.start()
        return thread


def wait_for_worker(db_path=None, timeout=10.0):
    key = os.path.abspath(db_path or common.DB_PATH)
    deadline = time.monotonic() + timeout
    while True:
        with _worker_guard:
            thread = _workers.get(key)
        if thread is None or not thread.is_alive():
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        thread.join(timeout=remaining)
