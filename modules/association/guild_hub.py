"""Unified internal workspace hub for managing Adventurers Association quests, external users, rewards, and mail."""
import base64
import json
import secrets
import smtplib
import sqlite3
import time
from contextlib import closing
from email.headerregistry import Address

from flask import Blueprint, current_app, jsonify, render_template, request

from common import ROLE_NAMES, current_user, error_response, get_db, login_required
from modules.security import has_permission
from modules import mail_service
from . import manager_bridge, promotion_storage, registration, rewards, server, web_push

bp = Blueprint("guild_hub", __name__)


def _connect():
    db = sqlite3.connect(current_app.config["ASSOCIATION_DB"], timeout=15)
    db.row_factory = sqlite3.Row
    return db


@bp.errorhandler(server.Problem)
def _problem(exc):
    return jsonify(ok=False, error=str(exc)), exc.status


def _json_body():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise server.Problem(400, "请求必须是 JSON 对象")
    return body


@bp.before_request
@login_required
def require_guild_manager():
    if not has_permission("guild.manage"):
        return error_response(403, "需要内部协会管理权限")


def _begin_management_write(db):
    # Account permissions can change while this request waits for the guild
    # writer or for interrupted promotions to finish. Audit the current actor.
    promotion_storage.begin_write(db)
    actor = current_user()
    if not actor:
        raise server.Problem(401, "登录状态已变化，请重新登录")
    if not has_permission("guild.manage", actor):
        raise server.Problem(403, "需要内部协会管理权限")
    return actor


def _quest_snapshot(row):
    data = {
        "name": row["name"],
        "detail": row["detail"],
        "mark": row["mark"],
        "coins": row["coins"],
        "capacity": row["capacity"],
        "status": row["status"],
    }
    if row["status"] == "withdrawn" and row["withdrawn_reason"]:
        data["withdrawn_reason"] = row["withdrawn_reason"]
    return data


def _validate_quest_payload(body, *, partial_require_capacity=True):
    name = server.field(body, "name", 80)
    detail = server.field(body, "detail", 1200)
    mark = body.get("mark")
    coins = body.get("coins")
    capacity = body.get("capacity", 1 if not partial_require_capacity else None)
    if mark not in list("视机控宣硬"):
        raise server.Problem(400, "请选择有效分类（视/机/控/宣/硬）")
    if type(coins) is not int or not 0 <= coins <= 100000:
        raise server.Problem(400, "报酬必须为 0 至 100000 的整数")
    if type(capacity) is not int or not 1 <= capacity <= 9007199254740991:
        raise server.Problem(400, "领取人数上限必须是正整数")
    return name, detail, mark, coins, capacity


def _check_email_available_everywhere(db, email, *, exclude_user=None):
    existing = db.execute(
        "SELECT name FROM users WHERE lower(email)=lower(?)",
        (email,),
    ).fetchone()
    if existing and existing["name"] != exclude_user:
        raise server.Problem(409, "该邮箱已被其他外部账号绑定")
    if manager_bridge.manager_email_taken(email):
        raise server.Problem(409, "该邮箱已绑定内部账号")


@bp.get("/guild")
def index():
    return render_template("guild.html", me=current_user(), page="guild", role_names=ROLE_NAMES)


def _audit_logs(db, is_admin, limit, *, category="", query="", before=None):
    conditions = []
    args = []
    if not is_admin:
        conditions.append("action!='promote'")
    if category:
        conditions.append("category=?")
        args.append(category)
    if query:
        conditions.append("instr(lower(actor_name || ' ' || action || ' ' || target || ' ' || details_json), lower(?))>0")
        args.append(query)
    if before is not None:
        conditions.append("id<?")
        args.append(before)
    where = " WHERE " + " AND ".join(conditions) if conditions else ""
    logs = []
    for row in db.execute("SELECT * FROM guild_audit_logs" + where + " ORDER BY id DESC LIMIT ?", (*args, limit)):
        entry = dict(row)
        try:
            entry["details"] = json.loads(entry.pop("details_json") or "{}")
        except ValueError:
            entry["details"] = {}
        logs.append(entry)
    return logs


@bp.get("/api/guild-hub/logs")
def audit_logs():
    before = request.args.get("before")
    if before is not None:
        before = request.args.get("before", type=int)
        if before is None or not 0 < before < 2**63:
            raise server.Problem(400, "日志分页位置无效")
    page_size = 30
    with closing(_connect()) as db:
        rows = _audit_logs(db, current_user()["role"] == "admin", page_size + 1,
                           category=request.args.get("category", ""), query=request.args.get("q", "").strip(),
                           before=before)
    return jsonify(items=rows[:page_size], next_before=rows[page_size-1]["id"] if len(rows)>page_size else None)


DELIVERY_QUERY = """
SELECT s.id AS submission, p.quest AS quest_id, q.name AS quest_name,
       q.mark AS quest_mark, COALESCE(p.awarded_coins,q.coins) AS coins, q.status AS quest_status,
       f.username AS user_name, COALESCE(NULLIF(pr.nickname,''), f.username) AS display_name,
       COALESCE(u.email,'') AS user_email, u.real_name, u.student_id,
       p.status AS progress_status, p.updated,
       s.note, s.submitted_at, s.review_status, s.review_note,
       s.reviewed_by_name, s.reviewed_at, f.id AS file_id,
       s.id || '/' || s.revision || '/' || q.revision || '/' || coalesce(u.revision,0) AS revision
FROM submissions s
JOIN progress p ON p.quest=s.quest AND p.file_id=s.file_id
JOIN quests q ON q.id = s.quest
JOIN guild_files f ON f.id=s.file_id
LEFT JOIN profiles pr ON pr.name=f.username
LEFT JOIN users u ON u.name=f.username"""


@bp.get("/api/guild-hub/overview")
def overview():
    user = current_user()
    is_admin = user["role"] == "admin"
    with closing(_connect()) as db, db:
        db.execute("BEGIN")
        quests_rows = db.execute("SELECT * FROM quests ORDER BY id DESC").fetchall()
        claim_rows = db.execute(
            f"""SELECT p.quest, p.file_id, f.username AS name, COALESCE(NULLIF(pr.nickname,''), f.username) AS display_name,
                      p.status, p.updated, s.id AS submission, s.note,
                      s.review_status,
                      COALESCE(s.review_note,'') AS review_note, {promotion_storage.CLAIM_STATE}
               {promotion_storage.CLAIM_FROM}
               LEFT JOIN profiles pr ON pr.name=f.username
               ORDER BY p.updated DESC"""
        ).fetchall()
        claims_by_quest = {}
        for row in claim_rows:
            claim = dict(row)
            claim["cancellable"] = promotion_storage.can_cancel(row)
            claims_by_quest.setdefault(row["quest"], []).append(claim)

        quests = []
        active_count = 0
        withdrawn_count = 0
        pending_reviews_count = 0
        approved_deliveries_count = 0
        for row in quests_rows:
            item = dict(row)
            claims = claims_by_quest.get(row["id"], [])
            item["claims"] = claims
            item["claimed"] = len(claims)
            item["pending_count"] = sum(1 for c in claims if c["status"] == "submitted")
            item["done_count"] = sum(1 for c in claims if c["status"] == "done")
            item["taken_count"] = item["claimed"] - item["done_count"] - item["pending_count"]
            pending_reviews_count += item["pending_count"]
            approved_deliveries_count += item["done_count"]
            quests.append(item)
            if row["status"] == "withdrawn":
                withdrawn_count += 1
            else:
                active_count += 1

        deliveries = [dict(r) for r in db.execute(DELIVERY_QUERY + """
            ORDER BY CASE WHEN p.status='submitted' THEN 0 ELSE 1 END,
                     COALESCE(NULLIF(s.submitted_at,0), p.updated) DESC, s.id DESC""")]

        logs = _audit_logs(db, is_admin, 120)

        ext_count_row = db.execute(
            """SELECT COUNT(*) AS total, COALESCE(SUM(is_banned), 0) AS banned
               FROM users WHERE name NOT IN (SELECT owner FROM guild_promotions) AND name NOT IN (SELECT owner FROM manager_identities)"""
        ).fetchone()
        active_rewards_count = db.execute("SELECT COUNT(*) FROM rewards WHERE active=1").fetchone()[0]

        payload = {
            "ok": True,
            "permissions": {
                "manage_quests": True,
                "manage_users": True,
                "manage_rewards": True,
                "manage_mail": True,
                "promote": is_admin,
            },
            "stats": {
                "active_quests": active_count,
                "withdrawn_quests": withdrawn_count,
                "total_claims": len(claim_rows),
                "pending_reviews": pending_reviews_count,
                "total_deliveries": approved_deliveries_count,
                "external_users": ext_count_row["total"],
                "banned_users": ext_count_row["banned"],
                "active_rewards": active_rewards_count,
            },
            "quests": quests,
            "deliveries": deliveries,
            "logs": logs,
        }

        user_rows = db.execute(
            """SELECT f.id AS file_id, u.name, u.role, u.revision, COALESCE(u.email,'') AS email, u.real_name, u.student_id,
                      u.is_banned, u.banned_reason, u.banned_at, u.created_at, u.updated_at,
                      COALESCE(pr.nickname,'') AS nickname, COALESCE(pr.bio,'') AS bio,
                      (SELECT COUNT(*) FROM progress p WHERE p.file_id=f.id) AS claimed_count,
                      (SELECT COUNT(*) FROM progress p WHERE p.file_id=f.id AND p.status='done') AS done_count,
                      (SELECT COUNT(*) FROM redemptions d WHERE d.file_id=f.id) AS redemption_count
               FROM users u JOIN guild_files f ON f.username=u.name
               LEFT JOIN profiles pr ON pr.name = u.name
               WHERE u.name NOT IN (SELECT owner FROM guild_promotions) AND u.name NOT IN (SELECT owner FROM manager_identities)
               ORDER BY u.is_banned ASC, u.created_at DESC, u.name ASC"""
        ).fetchall()
        payload["users"] = [
            dict(r, revision=server.user_revision(r["file_id"], r["revision"]),
                 is_banned=bool(r["is_banned"]), balance=rewards.balance(db, r["file_id"]))
            for r in user_rows
        ]
        payload["rewards"] = [
            dict(r) for r in db.execute("""SELECT r.id, r.title, r.price, r.stock, r.active, r.revision, r.photo_revision,
                EXISTS(SELECT 1 FROM redemptions d WHERE d.reward=r.id) AS has_redemptions
                FROM rewards r ORDER BY r.active DESC, r.id DESC""")
        ]
        payload["redemptions"] = [
            dict(r)
            for r in db.execute(
                """SELECT d.id, f.username AS member, r.title, d.cost, d.created, d.mail
                   FROM redemptions d JOIN rewards r ON r.id=d.reward JOIN guild_files f ON f.id=d.file_id
                   ORDER BY d.id DESC LIMIT 100"""
            )
        ]
        mgr_mail = current_app.config.get("MAIL_SETTINGS") or {}
        dev_bypass = bool(current_app.config.get("DEV_AUTH_BYPASS"))
        cfg_row = db.execute("SELECT * FROM mail_config WHERE id=1").fetchone()
        effective = rewards.effective_mail_config(db, mgr_mail, dev_bypass=dev_bypass)
        payload["mail"] = {
            "effective_source": effective["source"] if effective else "off",
            "manager_mode": mgr_mail.get("mode", "off"),
            "manager_configured": mail_service.configured(),
            "manager_sender": mgr_mail.get("sender", ""),
            "dev_auth_bypass": dev_bypass,
            "use_override": bool(cfg_row["use_override"]) if cfg_row else False,
            "recipient": cfg_row["recipient"] if cfg_row else "",
            "override": (
                {
                    "host": cfg_row["host"],
                    "port": cfg_row["port"] or 465,
                    "mode": cfg_row["mode"] or "ssl",
                    "sender": cfg_row["sender"],
                    "username": cfg_row["username"],
                    "has_password": bool(cfg_row["password"]),
                }
                if cfg_row
                else None
            ),
        }
    return jsonify(**payload)


@bp.post("/api/guild-hub/quests")
def create_quest():
    body = _json_body()
    name, detail, mark, coins, capacity = _validate_quest_payload(body, partial_require_capacity=False)
    now = int(time.time())
    with closing(_connect()) as db, db:
        actor = _begin_management_write(db)
        qid = db.execute(
            """INSERT INTO quests(name,detail,mark,coins,capacity,status,created_by_id,created_by_name,created_at,updated_by_id,updated_by_name,updated_at)
               VALUES(?,?,?,?,?,'active',?,?,?,?,?,?)""",
            (name, detail, mark, coins, capacity, actor["id"], actor["name"], now, actor["id"], actor["name"], now),
        ).lastrowid
        after_obj = {"name": name, "detail": detail, "mark": mark, "coins": coins, "capacity": capacity, "status": "active"}
        server.record_quest_history(db, qid, "publish", actor["id"], actor["name"], f"发布委托「{name}」", {}, after_obj)
        server.record_audit(db, "quests", "publish", f"#{qid} {name}", actor["id"], actor["name"], after_obj)
        web_push.enqueue(db, "quest")
    return jsonify(ok=True, id=qid)


@bp.post("/api/guild-hub/quests/<int:qid>/edit")
def edit_quest(qid):
    body = _json_body()
    name, detail, mark, coins, capacity = _validate_quest_payload(body)
    now = int(time.time())
    with closing(_connect()) as db, db:
        actor = _begin_management_write(db)
        row = db.execute("SELECT * FROM quests WHERE id=?", (qid,)).fetchone()
        if not row:
            raise server.Problem(404, "委托不存在")
        server.check_quest_revision(row, body)
        claimed = db.execute("SELECT COUNT(*) FROM progress WHERE quest=?", (qid,)).fetchone()[0]
        if capacity < claimed:
            raise server.Problem(409, f"人数上限不能低于已领取人数（当前 {claimed} 人）")
        before_obj = _quest_snapshot(row)
        db.execute(
            """UPDATE quests SET name=?, detail=?, mark=?, coins=?, capacity=?,
               updated_by_id=?, updated_by_name=?, updated_at=? WHERE id=?""",
            (name, detail, mark, coins, capacity, actor["id"], actor["name"], now, qid),
        )
        updated = db.execute("SELECT * FROM quests WHERE id=?", (qid,)).fetchone()
        after_obj = _quest_snapshot(updated)
        changed_fields = [k for k in ("name", "detail", "mark", "coins", "capacity") if before_obj.get(k) != after_obj.get(k)]
        summary = f"修改委托字段：{', '.join(changed_fields)}" if changed_fields else "保存委托（无字段变化）"
        server.record_quest_history(db, qid, "edit", actor["id"], actor["name"], summary, before_obj, after_obj)
        server.record_audit(db, "quests", "edit", f"#{qid} {name}", actor["id"], actor["name"], {"changed": changed_fields})
    return jsonify(ok=True)


@bp.post("/api/guild-hub/quests/<int:qid>/withdraw")
def withdraw_quest(qid):
    body = _json_body()
    raw_reason = body.get("reason", "")
    if not isinstance(raw_reason, str) or len(raw_reason.strip()) > 300:
        raise server.Problem(400, "撤回原因最多 300 字")
    reason = raw_reason.strip()
    now = int(time.time())
    with closing(_connect()) as db, db:
        actor = _begin_management_write(db)
        row = db.execute("SELECT * FROM quests WHERE id=?", (qid,)).fetchone()
        if not row:
            raise server.Problem(404, "委托不存在")
        server.check_quest_revision(row, body)
        if row["status"] == "withdrawn":
            raise server.Problem(409, "该委托已处于撤回状态")
        before_obj = _quest_snapshot(row)
        db.execute(
            """UPDATE quests SET status='withdrawn', withdrawn_by_id=?, withdrawn_by_name=?,
               withdrawn_at=?, withdrawn_reason=?, updated_by_id=?, updated_by_name=?, updated_at=?
               WHERE id=?""",
            (actor["id"], actor["name"], now, reason, actor["id"], actor["name"], now, qid),
        )
        updated = db.execute("SELECT * FROM quests WHERE id=?", (qid,)).fetchone()
        after_obj = _quest_snapshot(updated)
        summary = f"撤回委托（原因：{reason}）" if reason else "撤回委托"
        server.record_quest_history(db, qid, "withdraw", actor["id"], actor["name"], summary, before_obj, after_obj)
        server.record_audit(db, "quests", "withdraw", f"#{qid} {row['name']}", actor["id"], actor["name"], {"reason": reason})
    return jsonify(ok=True)


@bp.post("/api/guild-hub/quests/<int:qid>/restore")
def restore_quest(qid):
    body = _json_body()
    now = int(time.time())
    with closing(_connect()) as db, db:
        actor = _begin_management_write(db)
        row = db.execute("SELECT * FROM quests WHERE id=?", (qid,)).fetchone()
        if not row:
            raise server.Problem(404, "委托不存在")
        server.check_quest_revision(row, body)
        if row["status"] == "active":
            raise server.Problem(409, "该委托当前处于发布中")
        before_obj = _quest_snapshot(row)
        db.execute(
            """UPDATE quests SET status='active', withdrawn_by_id=NULL, withdrawn_by_name='',
               withdrawn_at=NULL, withdrawn_reason='', updated_by_id=?, updated_by_name=?, updated_at=?
               WHERE id=?""",
            (actor["id"], actor["name"], now, qid),
        )
        updated = db.execute("SELECT * FROM quests WHERE id=?", (qid,)).fetchone()
        after_obj = _quest_snapshot(updated)
        server.record_quest_history(db, qid, "restore", actor["id"], actor["name"], f"恢复发布委托「{row['name']}」", before_obj, after_obj)
        server.record_audit(db, "quests", "restore", f"#{qid} {row['name']}", actor["id"], actor["name"], {})
        web_push.enqueue(db, "quest")
    return jsonify(ok=True)


@bp.get("/api/guild-hub/quests/<int:qid>/history")
def quest_history(qid):
    with closing(_connect()) as db:
        quest = db.execute("SELECT id, name, status FROM quests WHERE id=?", (qid,)).fetchone()
        if not quest:
            raise server.Problem(404, "委托不存在")
        entries = []
        for row in db.execute("SELECT * FROM quest_history WHERE quest_id=? ORDER BY id DESC", (qid,)):
            item = dict(row)
            try:
                item["before"] = json.loads(item.pop("before_json") or "{}")
            except ValueError:
                item["before"] = {}
            try:
                item["after"] = json.loads(item.pop("after_json") or "{}")
            except ValueError:
                item["after"] = {}
            entries.append(item)
    return jsonify(ok=True, quest=dict(quest), history=entries)


@bp.get("/api/guild-hub/submissions/<int:sid>")
def submission_image(sid):
    with closing(_connect()) as db, db:
        db.execute("BEGIN")
        delivery = db.execute(DELIVERY_QUERY + " WHERE s.id=?", (sid,)).fetchone()
        if not delivery:
            raise server.Problem(404, "找不到交付图片")
        record = db.execute("SELECT mime, image FROM submissions WHERE id=?", (sid,)).fetchone()
        data_url = "data:" + record["mime"] + ";base64," + base64.b64encode(record["image"]).decode("ascii")
    return jsonify(ok=True, image=data_url, delivery=dict(delivery))


def _resolve_submitter_email(db, file_id):
    mgr_link = db.execute("""SELECT member_id FROM guild_promotions WHERE file_id=?
                            UNION ALL SELECT i.member_id FROM manager_identities i
                            JOIN guild_files f ON f.username=i.owner WHERE f.id=?""",
                          (file_id, file_id)).fetchone()
    if not mgr_link:
        ext = db.execute("SELECT u.email FROM guild_files f JOIN users u ON u.name=f.username WHERE f.id=?",
                         (file_id,)).fetchone()
        return ext["email"].strip() if ext and ext["email"] else ""
    row = get_db().execute(
        "SELECT address FROM member_email WHERE member_id=? AND verified=1",
        (mgr_link["member_id"],),
    ).fetchone()
    return row["address"].strip() if row and row["address"] else ""


def _pending_delivery(db, sid, body):
    # Read the exact same version that the list and the image dialog display.
    row = db.execute(DELIVERY_QUERY + " WHERE s.id=?", (sid,)).fetchone()
    if not row:
        raise server.Problem(404, "交付记录不存在")
    if row["progress_status"] != "submitted" or row["review_status"] != "pending":
        raise server.Problem(409, "该交付当前不在待审核状态，请刷新后重新核对")
    if row["revision"] != body.get("revision"):
        raise server.Problem(409, "交付材料或委托已变化，请刷新后重新核对材料及赏金")
    return row


@bp.post("/api/guild-hub/deliveries/<int:sid>/approve")
def approve_delivery(sid):
    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict):
        raise server.Problem(400, "请求必须是 JSON 对象")
    raw_note = body.get("note", "")
    if not isinstance(raw_note, str) or len(raw_note.strip()) > 300:
        raise server.Problem(400, "审核备注最多 300 字")
    review_note = raw_note.strip()
    now = int(time.time())
    with closing(_connect()) as db, db:
        actor = _begin_management_write(db)
        row = _pending_delivery(db, sid, body)
        db.execute("UPDATE progress SET status='done', updated=?, awarded_coins=? WHERE file_id=? AND quest=?",
                   (now, row["coins"], row["file_id"], row["quest_id"]))
        db.execute(
            """UPDATE submissions SET review_status='approved', review_note=?,
               reviewed_by_id=?, reviewed_by_name=?, reviewed_at=? WHERE id=?""",
            (review_note, actor["id"], actor["name"], now, sid),
        )
        server.record_quest_history(
            db,
            row["quest_id"],
            "approve",
            actor["id"],
            actor["name"],
            f"审核通过「{row['display_name']}」的交付，发放 {row['coins']} 铜币",
            {"status": "submitted", "submitter": row["user_name"], "file_id": row["file_id"]},
            {"status": "done", "coins": row["coins"], "review_note": review_note},
        )
        server.record_audit(
            db,
            "deliveries",
            "approve",
            f"#{row['quest_id']} {row['quest_name']} · {row['user_name']}",
            actor["id"],
            actor["name"],
            {"coins": row["coins"], "note": review_note, "file_id": row["file_id"]},
        )
        web_push.enqueue(db, "review", owner=row["user_name"])
    return jsonify(ok=True, status="done", coins=row["coins"])


@bp.post("/api/guild-hub/deliveries/<int:sid>/reject")
def reject_delivery(sid):
    body = _json_body()
    reason = server.field(body, "reason", 300)
    now = int(time.time())
    with closing(_connect()) as db, db:
        actor = _begin_management_write(db)
        row = _pending_delivery(db, sid, body)
        db.execute("UPDATE progress SET status='taken', updated=? WHERE file_id=? AND quest=?",
                   (now, row["file_id"], row["quest_id"]))
        db.execute(
            """UPDATE submissions SET review_status='rejected', review_note=?,
               reviewed_by_id=?, reviewed_by_name=?, reviewed_at=? WHERE id=?""",
            (reason, actor["id"], actor["name"], now, sid),
        )
        recipient_email = _resolve_submitter_email(db, row["file_id"])
        server.record_quest_history(
            db,
            row["quest_id"],
            "reject",
            actor["id"],
            actor["name"],
            f"打回「{row['display_name']}」的交付，退回待完成（原因：{reason}）",
            {"status": "submitted", "submitter": row["user_name"], "file_id": row["file_id"]},
            {"status": "taken", "reason": reason},
        )
        server.record_audit(
            db,
            "deliveries",
            "reject",
            f"#{row['quest_id']} {row['quest_name']} · {row['user_name']}",
            actor["id"],
            actor["name"],
            {"reason": reason, "email": recipient_email, "file_id": row["file_id"]},
        )
        web_push.enqueue(db, "review", owner=row["user_name"])

    mgr_mail = current_app.config.get("MAIL_SETTINGS")
    dev_bypass = bool(current_app.config.get("DEV_AUTH_BYPASS"))
    with closing(_connect()) as db:
        config = rewards.effective_mail_config(db, mgr_mail, dev_bypass=dev_bypass)
    mail_sent = False
    mail_note = ""
    if not recipient_email:
        mail_note = "该账号未绑定邮箱，未发送打回邮件"
    elif not config:
        mail_note = "邮件服务未配置，未发送打回邮件"
    else:
        try:
            rewards.send_rejection_notice(
                config,
                recipient_email,
                display_name=row["display_name"],
                quest_name=row["quest_name"],
                coins=row["coins"],
                reason=reason,
                reviewer_name=actor["name"],
            )
            mail_sent = True
            mail_note = f"已发送打回通知邮件至 {recipient_email}"
        except (OSError, smtplib.SMTPException, ValueError):
            mail_note = f"打回已生效，但发送邮件至 {recipient_email} 失败"

    return jsonify(ok=True, status="taken", mail_sent=mail_sent, mail_to=recipient_email, mail_note=mail_note)


@bp.get("/api/guild-hub/claims")
@bp.get("/api/guild-hub/users/<int:file_id>/claims")
def member_claims(file_id=None):
    with closing(_connect()) as db, db:
        db.execute("BEGIN")
        if file_id is not None:
            user = server.external_user(db, file_id)
        else:
            # Internal and promoted participants are absent from the external user list.
            owner_id = request.args.get("file_id", type=int)
            if owner_id is not None and not 0 < owner_id < 2**63:
                raise server.Problem(404, "接取记录已变化，请刷新名单")
            user = db.execute("""SELECT f.username AS name,f.id FROM guild_files f
                                 WHERE (f.id=? OR (? IS NULL AND f.username=?))
                                   AND EXISTS(SELECT 1 FROM progress p WHERE p.file_id=f.id)""",
                              (owner_id, owner_id, request.args.get("owner"))).fetchone()
            if not user:
                raise server.Problem(404, "接取记录已变化，请刷新名单")
        tasks, closed = promotion_storage.claim_history(db, user)
        if file_id is None:
            for task in tasks:
                task["cancellable"] = False
    return jsonify(name=user["name"], tasks=tasks, closed=closed)


@bp.post("/api/guild-hub/users/<int:file_id>/claims/<int:quest>/cancel")
def cancel_external_claim(file_id, quest):
    body = _json_body()
    if quest > 2**63 - 1:
        raise server.Problem(404, "委托不存在")
    reason = server.field(body, "reason", 300)
    with closing(_connect()) as db, db:
        actor = _begin_management_write(db)
        user = server.external_user(db, file_id)
        if user["name"] != body.get("name"):
            raise server.Problem(409, "账号已更名，请刷新后重新选择")
        promotion_storage.close_claim(db, user, quest, actor, reason, body.get("state"))
    return jsonify(ok=True)


@bp.post("/api/guild-hub/users")
def create_external_user():
    body = _json_body()
    username = server.validate_username(body.get("username") if body.get("username") is not None else body.get("name"))
    role = body.get("role", "member")
    if role not in server.ROLES:
        raise server.Problem(400, "无效权限")
    raw_password = body.get("password")
    generated_password = None
    if raw_password is None or (isinstance(raw_password, str) and not raw_password):
        password = secrets.token_urlsafe(12)
        generated_password = password
    else:
        registration.validate_password(raw_password, server.Problem)
        password = raw_password
    raw_email = body.get("email", "")
    email = ""
    if isinstance(raw_email, str) and raw_email.strip():
        email = registration.normalize_email(raw_email, server.Problem)
    elif raw_email not in ("", None):
        raise server.Problem(400, "请输入有效的邮箱地址")
    raw_nick = body.get("nickname", "")
    nickname = raw_nick.strip() if isinstance(raw_nick, str) and raw_nick.strip() else username
    if len(nickname) > 48:
        raise server.Problem(400, "昵称最多 48 个字符")
    real_name = registration.validate_real_name(body.get("real_name", ""), server.Problem)
    student_id = registration.validate_student_id(body.get("student_id", ""), server.Problem)
    with closing(_connect()) as db, db:
        actor = _begin_management_write(db)
        if manager_bridge.manager_identifier(username):
            raise server.Problem(409, "该用户名已被内部成员占用")
        if db.execute("SELECT 1 FROM manager_identities WHERE owner=?", (username,)).fetchone():
            raise server.Problem(409, "该用户名为系统保留账号")
        if email:
            _check_email_available_everywhere(db, email)
        server.new_user(
            db, username, password, role,
            email=email, real_name=real_name, student_id=student_id, nickname=nickname,
        )
        server.record_audit(db, "users", "create", username, actor["id"], actor["name"], {"role": role, "email": email, "student_id": student_id})
    result = {"ok": True, "username": username}
    if generated_password:
        result["generated_password"] = generated_password
    return jsonify(**result)


@bp.post("/api/guild-hub/users/<int:file_id>/ban")
def ban_external_user(file_id):
    body = _json_body()
    banned = body.get("banned")
    if type(banned) is not bool:
        raise server.Problem(400, "封禁状态必须为布尔值")
    raw_reason = body.get("reason", "")
    if not isinstance(raw_reason, str) or len(raw_reason.strip()) > 200:
        raise server.Problem(400, "封禁原因最多 200 字")
    reason = raw_reason.strip() if banned else ""
    now = int(time.time())
    with closing(_connect()) as db, db:
        actor = _begin_management_write(db)
        username = server.checked_external_user(db, file_id, body)["name"]
        db.execute(
            """UPDATE users SET is_banned=?, banned_reason=?, banned_at=?, updated_at=?
               WHERE name=?""",
            (1 if banned else 0, reason, now if banned else None, now, username),
        )
        if banned:
            db.execute("DELETE FROM sessions WHERE name=?", (username,))
        server.record_audit(
            db, "users", "ban" if banned else "unban", username, actor["id"], actor["name"], {"reason": reason}
        )
    return jsonify(ok=True, banned=banned)


@bp.post("/api/guild-hub/users/<int:file_id>/reset-password")
def reset_external_password(file_id):
    body = _json_body()
    raw_password = body.get("password")
    generated_password = None
    if raw_password is None or (isinstance(raw_password, str) and not raw_password):
        password = secrets.token_urlsafe(12)
        generated_password = password
    else:
        registration.validate_password(raw_password, server.Problem)
        password = raw_password
    salt = secrets.token_hex(16)
    now = int(time.time())
    with closing(_connect()) as db, db:
        actor = _begin_management_write(db)
        username = server.checked_external_user(db, file_id, body)["name"]
        db.execute(
            "UPDATE users SET salt=?, hash=?, updated_at=? WHERE name=?",
            (salt, server.password_hash(password, salt), now, username),
        )
        db.execute("DELETE FROM sessions WHERE name=?", (username,))
        db.execute("DELETE FROM password_reset_codes WHERE username=?", (username,))
        server.record_audit(db, "users", "reset_password", username, actor["id"], actor["name"], {})
    result = {"ok": True}
    if generated_password:
        result["generated_password"] = generated_password
    return jsonify(**result)


@bp.post("/api/guild-hub/users/<int:file_id>/email")
def update_external_email(file_id):
    body = _json_body()
    raw_email = body.get("email", "")
    if not isinstance(raw_email, str):
        raise server.Problem(400, "请输入有效的邮箱地址")
    email = registration.normalize_email(raw_email, server.Problem) if raw_email.strip() else None
    now = int(time.time())
    with closing(_connect()) as db, db:
        actor = _begin_management_write(db)
        row = server.checked_external_user(db, file_id, body)
        username = row["name"]
        old_email = row["email"] or ""
        if email:
            _check_email_available_everywhere(db, email, exclude_user=username)
        db.execute("UPDATE users SET email=?, email_verified=CASE WHEN email=? THEN email_verified ELSE 0 END, updated_at=? WHERE name=?",
                   (email, email, now, username))
        db.execute("DELETE FROM password_reset_codes WHERE username=? OR email=?", (username, old_email))
        db.execute("DELETE FROM email_change_codes WHERE username=? OR email=?", (username, old_email))
        if email:
            db.execute("DELETE FROM registration_codes WHERE email=?", (email,))
            db.execute("DELETE FROM email_change_codes WHERE email=?", (email,))
        server.record_audit(
            db, "users", "update_email", username, actor["id"], actor["name"], {"old": old_email, "new": email or ""}
        )
    return jsonify(ok=True, email=email or "")


@bp.post("/api/guild-hub/users/<int:file_id>/rename")
def rename_external_user(file_id):
    body = _json_body()
    new_name = server.validate_username(body.get("new_name"))
    now = int(time.time())
    with closing(_connect()) as db, db:
        actor = _begin_management_write(db)
        username = server.checked_external_user(db, file_id, body)["name"]
        if new_name == username:
            raise server.Problem(400, "新用户名与当前用户名相同")
        if manager_bridge.manager_identifier(new_name):
            raise server.Problem(409, "该用户名已被内部成员占用")
        if db.execute(
            "SELECT 1 FROM users WHERE name=? UNION ALL SELECT 1 FROM manager_identities WHERE owner=?",
            (new_name, new_name),
        ).fetchone():
            raise server.Problem(409, "目标用户名已存在")
        db.execute("UPDATE users SET name=?, updated_at=? WHERE name=?", (new_name, now, username))
        db.execute("UPDATE profiles SET name=? WHERE name=?", (new_name, username))
        db.execute("UPDATE registration_codes SET username=? WHERE username=?", (new_name, username))
        db.execute("UPDATE password_reset_codes SET username=? WHERE username=?", (new_name, username))
        db.execute("UPDATE email_change_codes SET username=? WHERE username=?", (new_name, username))
        db.execute("DELETE FROM sessions WHERE name=?", (username,))
        server.record_audit(
            db, "users", "rename", f"{username} -> {new_name}", actor["id"], actor["name"],
            {"old_name": username, "new_name": new_name, "file_id": file_id},
        )
    return jsonify(ok=True, new_name=new_name)


@bp.post("/api/guild-hub/users/<int:file_id>/role")
def update_external_role(file_id):
    body = _json_body()
    new_role = body.get("role")
    if new_role not in server.ROLES:
        raise server.Problem(400, "无效权限")
    now = int(time.time())
    with closing(_connect()) as db, db:
        actor = _begin_management_write(db)
        row = server.checked_external_user(db, file_id, body)
        username = row["name"]
        db.execute("UPDATE users SET role=?, updated_at=? WHERE name=?", (new_role, now, username))
        server.record_audit(
            db, "users", "role", username, actor["id"], actor["name"], {"old": row["role"], "new": new_role}
        )
    return jsonify(ok=True, role=new_role)


@bp.post("/api/guild-hub/users/<int:file_id>/delete")
def delete_external_user(file_id):
    body = _json_body()
    with closing(_connect()) as db, db:
        actor = _begin_management_write(db)
        row = server.checked_external_user(db, file_id, body)
        username = row["name"]
        if body.get("confirm_name") != username:
            raise server.Problem(400, "请输入完整的目标用户名以确认彻底删除")
        email = row["email"] or ""
        deleted_sessions = db.execute("DELETE FROM sessions WHERE name=?", (username,)).rowcount
        deleted_submissions = db.execute("DELETE FROM submissions WHERE file_id=?", (file_id,)).rowcount
        deleted_progress = db.execute("DELETE FROM progress WHERE file_id=?", (file_id,)).rowcount
        for pending in db.execute("""SELECT reward, COUNT(*) AS quantity FROM redemptions
                                     WHERE file_id=? AND status='pending' GROUP BY reward""", (file_id,)).fetchall():
            rewards.return_stock(db, pending["reward"], pending["quantity"], server.Problem)
        deleted_redemptions = db.execute("DELETE FROM redemptions WHERE file_id=?", (file_id,)).rowcount
        db.execute("DELETE FROM profiles WHERE name=?", (username,))
        db.execute("DELETE FROM registration_codes WHERE username=? OR email=?", (username, email))
        db.execute("DELETE FROM password_reset_codes WHERE username=? OR email=?", (username, email))
        db.execute("DELETE FROM email_change_codes WHERE username=? OR email=?", (username, email))
        if email:
            db.execute("DELETE FROM registration_sends WHERE email=?", (email,))
        db.execute("DELETE FROM users WHERE name=?", (username,))
        summary = {
            "sessions": deleted_sessions,
            "submissions": deleted_submissions,
            "progress": deleted_progress,
            "redemptions": deleted_redemptions,
        }
        server.record_audit(db, "users", "hard_delete", username, actor["id"], actor["name"], summary)
    return jsonify(ok=True, deleted=summary)


@bp.post("/api/guild-hub/rewards")
def add_reward():
    body = _json_body()
    with closing(_connect()) as db, db:
        actor = _begin_management_write(db)
        rewards.dispatch(db, "/api/rewards/add", body, None, "admin", server.field, server.read_image, server.Problem)
        server.record_audit(db, "rewards", "add", body.get("title", ""), actor["id"], actor["name"], {"price": body.get("price"), "stock": body.get("stock", 1)})
    return jsonify(ok=True)


@bp.post("/api/guild-hub/rewards/<int:rid>/stock")
def update_reward_stock(rid):
    body = _json_body()
    payload = dict(body, id=rid)
    with closing(_connect()) as db, db:
        actor = _begin_management_write(db)
        rewards.dispatch(db, "/api/rewards/stock", payload, None, "admin", server.field, server.read_image, server.Problem)
        server.record_audit(db, "rewards", "stock", f"#{rid}", actor["id"], actor["name"], {"stock": body.get("stock")})
    return jsonify(ok=True)


@bp.post("/api/guild-hub/rewards/<int:rid>/edit")
def edit_reward(rid):
    body = _json_body()
    revision = body.get("revision")
    if type(revision) is not int or not 0 <= revision <= 2**53-1:
        raise server.Problem(400, "请刷新奖赏后再修改")
    price = rewards.validate_price(body.get("price"), server.Problem)
    stock = rewards.validate_stock(body.get("stock"), server.Problem)
    image = server.read_image(body) if "image" in body else None
    with closing(_connect()) as db, db:
        actor = _begin_management_write(db)
        rewards.update_details(db, rid, revision, price, stock, image, server.Problem)
        server.record_audit(db, "rewards", "edit", f"#{rid}", actor["id"], actor["name"],
                            {"price": price, "stock": stock, "photo_changed": image is not None})
    return jsonify(ok=True)


@bp.post("/api/guild-hub/rewards/<int:rid>/remove")
def remove_reward(rid):
    with closing(_connect()) as db, db:
        actor = _begin_management_write(db)
        rewards.dispatch(db, "/api/rewards/remove", {"id": rid}, None, "admin", server.field, server.read_image, server.Problem)
        server.record_audit(db, "rewards", "remove", f"#{rid}", actor["id"], actor["name"], {})
    return jsonify(ok=True)


@bp.post("/api/guild-hub/rewards/<int:rid>/relist")
def relist_reward(rid):
    with closing(_connect()) as db, db:
        actor = _begin_management_write(db)
        row = db.execute("SELECT active FROM rewards WHERE id=?", (str(rid),)).fetchone()
        if row is None:
            raise server.Problem(404, "奖赏不存在或已删除")
        if not row["active"]:
            db.execute("UPDATE rewards SET active=1, revision=revision+1 WHERE id=?", (str(rid),))
            server.record_audit(db, "rewards", "relist", f"#{rid}", actor["id"], actor["name"], {})
    return jsonify(ok=True)


@bp.post("/api/guild-hub/rewards/<int:rid>/delete")
def delete_reward(rid):
    with closing(_connect()) as db, db:
        actor = _begin_management_write(db)
        title = rewards.delete_unused(db, rid, server.Problem)
        server.record_audit(db, "rewards", "delete", f"#{rid}", actor["id"], actor["name"], {"title": title})
    return jsonify(ok=True)


@bp.get("/api/guild-hub/rewards/<int:rid>/photo")
def reward_photo(rid):
    with closing(_connect()) as db:
        mime, data = rewards.photo(db, rid, server.Problem, include_inactive=True)
    if request.args.get("raw") == "1":
        return manager_bridge.reward_photo_response(mime, data)
    return jsonify(ok=True, image=rewards.photo_data_url(mime, data))


@bp.get("/api/guild-hub/redemptions")
def list_redemptions():
    status = request.args.get("status", "")
    if status and status not in rewards.REDEMPTION_STATES:
        raise server.Problem(400, "兑换状态不合法")
    search = request.args.get("q", "").strip().removeprefix("#")[:100]
    page = max(1, request.args.get("page", 1, type=int))
    limit = 25
    filters = """FROM redemptions d JOIN rewards r ON r.id=d.reward JOIN guild_files f ON f.id=d.file_id
                 LEFT JOIN profiles p ON p.name=f.username
                 WHERE (?='' OR d.status=?) AND (?='' OR CAST(d.id AS TEXT)=?
                     OR instr(lower(f.username),lower(?)) OR instr(lower(p.nickname),lower(?)) OR instr(lower(r.title),lower(?)))"""
    params = (status, status, search, search, search, search, search)
    with closing(_connect()) as db:
        db.execute("BEGIN")
        total = db.execute("SELECT COUNT(*) " + filters, params).fetchone()[0]
        pages = max(1, (total + limit - 1) // limit)
        page = min(page, pages)
        rows = db.execute("""SELECT d.id,d.file_id,f.username AS member,d.reward,d.cost,d.status,d.revision,d.cancel_reason,
                             d.created,d.mail,r.title,COALESCE(NULLIF(p.nickname,''),f.username) AS display_name """ + filters +
                          " ORDER BY (d.status='pending') DESC,d.id DESC LIMIT ? OFFSET ?",
                          (*params, limit, (page - 1) * limit)).fetchall()
        config = rewards.effective_mail_config(db, current_app.config.get("MAIL_SETTINGS"),
                                               dev_bypass=bool(current_app.config.get("DEV_AUTH_BYPASS")))
        items = [dict(row, can_notify=bool(config and row["status"] != "cancelled" and
                                          _resolve_submitter_email(db, row["file_id"]))) for row in rows]
    return jsonify(ok=True, items=items, page=page, pages=pages, total=total)


@bp.get("/api/guild-hub/redemptions/<int:oid>/history")
def redemption_history(oid):
    with closing(_connect()) as db:
        rows = db.execute("""SELECT action,actor_name,created_at,details_json FROM guild_audit_logs
                             WHERE category='redemptions' AND target=? ORDER BY id DESC""", (f"#{oid}",))
        return jsonify(ok=True, history=[{
            "action": row["action"], "actor_name": row["actor_name"], "created_at": row["created_at"],
            "details": json.loads(row["details_json"]),
        } for row in rows])


@bp.post("/api/guild-hub/redemptions/<int:oid>/<any(approve,edit,cancel):action>")
def manage_redemption(oid, action):
    body = _json_body()
    revision = body.get("revision")
    if type(revision) is not int or not 0 <= revision <= 2**53-1:
        raise server.Problem(400, "请刷新兑换记录后再操作")
    reason = server.field(body, "reason", 300) if action != "approve" else ""
    notify = body.get("notify", False)
    if action == "cancel" and type(notify) is not bool:
        raise server.Problem(400, "邮件通知选项不合法")
    recipient = ""
    with closing(_connect()) as db, db:
        actor = _begin_management_write(db)
        order = db.execute("""SELECT d.*,f.username AS member,r.title FROM redemptions d
                              JOIN rewards r ON r.id=d.reward JOIN guild_files f ON f.id=d.file_id
                              WHERE d.id=?""", (str(oid),)).fetchone()
        if not order:
            raise server.Problem(404, "兑换记录不存在")
        if order["revision"] != revision or order["status"] == "cancelled":
            raise server.Problem(409, "兑换记录已变化，请刷新后再操作")
        before = {key: order[key] for key in ("reward", "title", "cost", "status")}
        after = dict(before)
        if action == "approve":
            if order["status"] != "pending":
                raise server.Problem(409, "这笔兑换已审核")
            db.execute("UPDATE redemptions SET status='approved', revision=revision+1 WHERE id=?", (oid,))
            after["status"] = "approved"
        elif action == "edit":
            item = body.get("reward")
            cost = rewards.validate_price(body.get("cost"), server.Problem)
            if type(item) is not int or not 0 < item <= 2**63-1:
                raise server.Problem(400, "请选择奖赏")
            if item == order["reward"] and cost == order["cost"]:
                raise server.Problem(400, "请修改奖赏或成交价")
            rewards.edit_redemption(db, order, item, cost, server.Problem)
            title = db.execute("SELECT title FROM rewards WHERE id=?", (item,)).fetchone()[0]
            after.update(reward=item, title=title, cost=cost)
        else:
            if notify:
                recipient = _resolve_submitter_email(db, order["file_id"])
                config = rewards.effective_mail_config(db, current_app.config.get("MAIL_SETTINGS"),
                                                       dev_bypass=bool(current_app.config.get("DEV_AUTH_BYPASS")))
                if not recipient or not config:
                    raise server.Problem(409, "没有可用的收件邮箱或邮件服务，请取消勾选邮件通知后重试")
            rewards.return_stock(db, order["reward"], 1, server.Problem)
            db.execute("""UPDATE redemptions SET status='cancelled', cancel_reason=?, cancel_recipient=?,
                          mail=?, retry=0, revision=revision+1 WHERE id=?""",
                       (reason, recipient, "pending" if recipient else "skipped", oid))
            after["status"] = "cancelled"
            web_push.enqueue(db, "reward_update", owner=order["member"])
        server.record_audit(db, "redemptions", action, f"#{oid}", actor["id"], actor["name"],
                            {"member": order["member"], "file_id": order["file_id"], "before": before, "after": after,
                             "reason": reason, "mail_queued": bool(recipient)})
    return jsonify(ok=True, mail_queued=bool(recipient))


@bp.post("/api/guild-hub/mail")
def save_mail_settings():
    body = _json_body()
    use_override = body.get("use_override")
    if type(use_override) is not bool:
        raise server.Problem(400, "邮件模式开关不合法")
    raw_recipient = body.get("recipient", "")
    recipient = ""
    if isinstance(raw_recipient, str) and raw_recipient.strip():
        recipient = registration.normalize_email(raw_recipient, server.Problem)
    elif raw_recipient not in ("", None):
        raise server.Problem(400, "管理员收件邮箱格式不正确")

    with closing(_connect()) as db, db:
        actor = _begin_management_write(db)
        existing = db.execute("SELECT * FROM mail_config WHERE id=1").fetchone()
        if not use_override:
            if recipient:
                db.execute(
                    """INSERT OR REPLACE INTO mail_config(id,host,port,mode,sender,recipient,username,password,use_override)
                       VALUES(1,'',0,'','',?,'','',0)""",
                    (recipient,),
                )
            else:
                db.execute("DELETE FROM mail_config WHERE id=1")
            server.record_audit(db, "mail", "inherit_manager", recipient or "default", actor["id"], actor["name"], {})
        else:
            host = server.field(body, "host", 253)
            port, mode = body.get("port"), body.get("mode")
            if not host or type(port) is not int or not 1 <= port <= 65535 or mode not in ("ssl", "starttls"):
                raise server.Problem(400, "请检查 SMTP 主机、端口和加密方式")
            if any(ch.isspace() or not (ch.isalnum() or ch in ".-") for ch in host):
                raise server.Problem(400, "SMTP 主机格式不正确")
            sender = registration.normalize_email(body.get("sender"), server.Problem)
            if not recipient:
                recipient = sender
            try:
                if not Address(addr_spec=sender).domain or not Address(addr_spec=recipient).domain:
                    raise ValueError
            except ValueError:
                raise server.Problem(400, "请检查邮箱地址")
            username = body.get("username", "")
            if not isinstance(username, str) or len(username.strip()) > 254:
                raise server.Problem(400, "SMTP 登录账号格式不正确")
            username = username.strip()
            raw_pwd = body.get("password")
            if isinstance(raw_pwd, str) and raw_pwd:
                password = raw_pwd
            elif existing and existing["password"]:
                password = existing["password"]
            else:
                password = ""
            if len(password) > 512:
                raise server.Problem(400, "SMTP 密码或授权码过长")
            db.execute(
                """INSERT OR REPLACE INTO mail_config(id,host,port,mode,sender,recipient,username,password,use_override)
                   VALUES(1,?,?,?,?,?,?,?,1)""",
                (host, port, mode, sender, recipient, username, password),
            )
            server.record_audit(db, "mail", "save_override", host, actor["id"], actor["name"], {"sender": sender, "recipient": recipient})
        db.execute("UPDATE redemptions SET retry=0 WHERE mail!='sent'")
    return jsonify(ok=True)
