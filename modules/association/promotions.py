"""Promote a selected external file and expose only the member's own tavern history."""
import hashlib
import hmac
import json
import secrets
import time
from contextlib import closing
from datetime import datetime

from flask import Blueprint, Response, current_app, redirect, render_template, request, session, url_for
from itsdangerous import BadSignature, URLSafeTimedSerializer
from werkzeug.security import generate_password_hash

from common import ROLE_NAMES, current_user, get_db, login_required, now_str
from modules.input_validation import clean_text, valid_password
from modules.task_catalogs import _set_member_groups
from . import manager_bridge, promotion_storage, rewards, server

bp = Blueprint("promotions", __name__)
BONUS = 30


@bp.app_template_filter("guild_time")
def guild_time(epoch):
    return datetime.fromtimestamp(epoch).strftime("%Y-%m-%d %H:%M") if epoch else "—"


@bp.errorhandler(server.Problem)
def problem(exc):
    file_id = request.view_args.get("file_id")
    actor = current_user()
    if request.method == "POST" and file_id and actor and actor["role"] == "admin" and exc.status in (400, 409):
        with closing(manager_bridge.connect()) as db, db:
            db.execute("BEGIN")
            try:
                user = source(db, file_id)
                eligible(db, user)
            except server.Problem:
                pass
            else:
                return page("candidate", user=user, groups=groups(), history=history(db, user),
                            message=str(exc)), exc.status
    return page("error", message=str(exc)), exc.status


def page(mode, **data):
    return render_template("guild/promotion.html", mode=mode, me=current_user(), role_names=ROLE_NAMES,
                           page="account" if mode == "archive" else "guild", **data)


def admin():
    actor = current_user()
    if not actor or actor["role"] != "admin":
        raise server.Problem(403, "仅超级管理员可办理转正")
    return actor


def source(db, file_id):
    if file_id > 2**63 - 1:
        raise server.Problem(404, "档案不存在")
    row = db.execute("""SELECT f.id,u.name,u.real_name,u.student_id,u.email,u.role,u.is_banned,
                      COALESCE(p.nickname,u.name) AS nickname FROM guild_files f JOIN users u ON u.name=f.username
                      LEFT JOIN profiles p ON p.name=u.name WHERE f.id=?""", (file_id,)).fetchone()
    if not row:
        raise server.Problem(404, "档案不存在")
    return dict(row)


def eligible(db, user):
    if db.execute("SELECT 1 FROM guild_promotions WHERE file_id=?", (user["id"],)).fetchone():
        raise server.Problem(409, "该档案已经转正")
    if user["role"] != "member" or user["is_banned"]:
        raise server.Problem(409, "仅正常的普通酒馆成员可转正")


def history(db, user):
    name = user["name"]
    tasks = [dict(r) for r in db.execute("""SELECT p.quest,q.name,COALESCE(p.awarded_coins,q.coins) AS coins,p.status,p.updated,s.id AS submission,
        s.note,s.review_note,s.review_status,s.submitted_at,s.reviewed_at,s.reviewed_by_name,length(s.image)>0 AS has_image
        FROM progress p JOIN quests q ON q.id=p.quest LEFT JOIN submissions s ON s.quest=p.quest AND s.name=p.name
        WHERE p.name=? ORDER BY p.quest""", (name,))]
    closed = [dict(r) for r in db.execute("""SELECT id,quest,title,former_status,reason,actor,closed,note,review_note,original,
        length(image)>0 AS has_image FROM guild_closed_claims WHERE file_id=? ORDER BY id""", (user["id"],))]
    for claim in closed:
        claim["original"] = json.loads(claim["original"])
    orders = [dict(r) for r in db.execute("""SELECT d.id,r.title,d.cost,d.created,d.status,d.revision,d.cancel_reason
        FROM redemptions d JOIN rewards r ON r.id=d.reward WHERE d.member=? ORDER BY d.id DESC""", (name,))]
    grant = db.execute("SELECT bonus FROM guild_promotions WHERE file_id=?", (user["id"],)).fetchone()
    return dict(tasks=tasks, closed=closed, orders=orders, earned=sum(t["coins"] for t in tasks if t["status"] == "done"),
                pending=sum(o["cost"] for o in orders if o["status"] == "pending"),
                spent=sum(o["cost"] for o in orders if o["status"] == "approved"),
                bonus=grant[0] if grant else 0, balance=rewards.balance(db, name))


def code_for(file_id, salt, bucket):
    return hmac.new(current_app.secret_key.encode(),
                    f"guild-transfer:{file_id}:{salt}:{bucket}".encode(), hashlib.sha256).hexdigest()[:12]


def issue_proof(db, owner):
    row = db.execute("SELECT f.id,u.salt FROM guild_files f JOIN users u ON f.username=u.name WHERE u.name=?",
                     (owner,)).fetchone()
    return code_for(row[0], row[1], int(time.time()) // 600)


def serializer():
    return URLSafeTimedSerializer(current_app.secret_key, salt="guild-transfer-preview-v1")


def groups():
    return [dict(r) for r in get_db().execute("SELECT id,name FROM groups WHERE deleted_at IS NULL ORDER BY name,id")]


def target_fields():
    try:
        name = clean_text(request.form.get("name"), "内部姓名", 64, allow_newlines=False)
        username = clean_text(request.form.get("username"), "登录名", 64, allow_newlines=False)
        ids = sorted({int(v) for v in request.form.getlist("group_ids")})
    except (TypeError, ValueError) as err:
        raise server.Problem(400, "请核对姓名、登录名和专业组") from err
    return dict(name=name, username=username, group_ids=ids)


def preview(db, file_id, target, method, evidence):
    user = source(db, file_id)
    eligible(db, user)
    rows = groups()
    selected = [r for r in rows if r["id"] in target["group_ids"]]
    if len(selected) != len(target["group_ids"]):
        raise server.Problem(409, "专业组已变化，请重新选择")
    username = target["username"]
    external = server.find_user_by_identifier(db, username)
    if (manager_bridge.manager_identifier(username) or manager_bridge.manager_identifier(user["name"])
            or manager_bridge.manager_email_taken(user["email"]) or (external and external["name"] != user["name"])):
        raise server.Problem(409, "登录身份与已有账号冲突，请核对已有成员或另选登录名")
    data = history(db, user)
    matches = [dict(row) for row in get_db().execute(
        "SELECT id,name,username FROM members WHERE name IN (?,?) AND deleted_at IS NULL ORDER BY id",
        (user["real_name"], target["name"]))]
    for match in matches:
        match["matched_on"] = [label for label, value in (("酒馆实名", user["real_name"]), ("拟用姓名", target["name"]))
                               if match["name"] == value]
    return dict(user=user, target=target, selected=selected, history=data, matches=matches,
                method=method, evidence=evidence, bonus=BONUS, after=data["balance"] + BONUS)


def fingerprint(snapshot):
    return hashlib.sha256(json.dumps(snapshot, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


@bp.route("/guild/promotions/<int:file_id>", methods=["GET", "POST"])
@login_required
def candidate(file_id):
    actor = admin()
    with closing(manager_bridge.connect()) as db, db:
        promotion_storage.begin_write(db)
        user = source(db, file_id)
        eligible(db, user)
        if request.method == "GET":
            return page("candidate", user=user, groups=groups(), history=history(db, user))
        target = target_fields()
        method = request.form.get("method")
        evidence = server.field(request.form, "evidence", 250)
        if method == "code":
            salt = db.execute("SELECT salt FROM users WHERE name=?", (user["name"],)).fetchone()[0]
            bucket = int(time.time()) // 600
            if not any(hmac.compare_digest(evidence.encode(), code_for(file_id, salt, b).encode())
                       for b in (bucket, bucket-1)):
                raise server.Problem(409, "本人确认码无效或已过期")
            evidence = "已核对原酒馆会话确认码"
        elif method != "manual":
            raise server.Problem(400, "请选择本人核验方式")
        snap = preview(db, file_id, target, method, evidence)
        token = serializer().dumps(dict(file=file_id, actor=actor["id"], target=target, method=method,
                                        evidence=evidence, digest=fingerprint(snap), key=secrets.token_hex(16)))
        return page("preview", **snap, token=token)


@bp.post("/guild/promotions/<int:file_id>/close/<int:quest>")
@login_required
def close_claim(file_id, quest):
    actor = admin()
    if quest > 2**63 - 1:
        raise server.Problem(404, "委托不存在")
    reason = server.field(request.form, "reason", 300)
    with closing(manager_bridge.connect()) as db, db:
        promotion_storage.begin_write(db)
        user = source(db, file_id)
        eligible(db, user)
        row = db.execute("""SELECT p.status,p.updated,q.name,s.note,s.review_note,s.image,s.mime,s.id,
            s.submitted_at,s.reviewed_at,s.review_status,s.reviewed_by_id,s.reviewed_by_name FROM progress p
            JOIN quests q ON q.id=p.quest LEFT JOIN submissions s ON s.name=p.name AND s.quest=p.quest
            WHERE p.name=? AND p.quest=? AND p.status!='done'""", (user["name"], quest)).fetchone()
        if not row or request.form.get("state") != f"{row['status']}/{row['updated']}":
            raise server.Problem(409, "委托状态已变化，请重新核对")
        db.execute("""INSERT INTO guild_closed_claims(file_id,quest,title,former_status,reason,actor,closed,
                      note,review_note,image,mime,original) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                   (file_id, quest, row["name"], row["status"], reason, actor["name"], int(time.time()),
                    row["note"], row["review_note"], row["image"], row["mime"],
                    json.dumps({k: row[k] for k in ("id", "updated", "submitted_at", "reviewed_at", "review_status",
                                                    "reviewed_by_id", "reviewed_by_name")}, ensure_ascii=False)))
        for table in ("submissions", "progress"):
            db.execute(f"DELETE FROM {table} WHERE quest=? AND name=?", (quest, user["name"]))
        server.record_audit(db, "deliveries", "close", user["name"], actor["id"], actor["name"],
                            dict(file_id=file_id, quest=quest, reason=reason))
    return redirect(url_for(".candidate", file_id=file_id), 303)


@bp.post("/guild/promotions/<int:file_id>/confirm")
@login_required
def confirm(file_id):
    actor = admin()
    try:
        ticket = serializer().loads(request.form.get("token", ""), max_age=600)
    except BadSignature as err:
        raise server.Problem(409, "预览无效或已过期，请重新预览") from err
    if ticket["actor"] != actor["id"] or ticket["file"] != file_id:
        raise server.Problem(409, "请重新选择并预览档案")
    manager = get_db()
    with closing(manager_bridge.connect()) as db, db:
        promotion_storage.begin_write(db)
        with manager:
            manager.execute("BEGIN IMMEDIATE")
            admin()
            existing = manager.execute("SELECT * FROM guild_transfers WHERE file_id=?", (file_id,)).fetchone()
            if existing:
                if existing["request_key"] != ticket["key"]:
                    raise server.Problem(409, "另一笔转正已完成")
                return page("success", member_id=existing["member_id"])
            t = ticket["target"]
            snap = preview(db, file_id, t, ticket["method"], ticket["evidence"])
            if fingerprint(snap) != ticket["digest"]:
                raise server.Problem(409, "档案、专业组、余额或订单已变化，请重新预览")
            if any(task["status"] != "done" for task in snap["history"]["tasks"]):
                raise server.Problem(409, "请先结清未结委托")
            if snap["matches"] and request.form.get("distinct_people") != "yes":
                raise server.Problem(409, "请先逐一核对同名内部成员，属于同一人应停止转正")
            if request.form.get("verified") != "yes":
                raise server.Problem(400, "请先核对账号归属和转正结果")
            password = request.form.get("password")
            if not valid_password(password):
                raise server.Problem(400, "请设置 8 至 1024 位初始密码")
            mid = manager.execute("""INSERT INTO members(name,username,password_hash,role,created_at,must_change_password)
                VALUES(?,?,?,'reserve',?,1)""", (t["name"], t["username"], generate_password_hash(password), now_str())).lastrowid
            _set_member_groups(manager, mid, t["group_ids"])
            details = dict(target=t, verification=ticket["evidence"], method=ticket["method"],
                           before=snap["history"]["balance"], after=snap["after"])
            manager.execute("""INSERT INTO guild_transfers(file_id,member_id,owner,request_key,bonus,
                actor_id,actor_name,details) VALUES(?,?,?,?,?,?,?,?)""",
                (file_id, mid, snap["user"]["name"], ticket["key"], BONUS, actor["id"], actor["name"],
                 json.dumps(details, ensure_ascii=False)))
        receipt = manager.execute("SELECT * FROM guild_transfers WHERE member_id=?", (mid,)).fetchone()
        promotion_storage.apply_receipt(db, receipt)
    with manager:
        manager.execute("UPDATE guild_transfers SET applied=1 WHERE member_id=?", (mid,))
    return page("success", member_id=mid)


def own_file(db):
    row = db.execute("SELECT file_id FROM guild_promotions WHERE member_id=?", (current_user()["id"],)).fetchone()
    if not row:
        raise server.Problem(404, "当前账号没有关联酒馆档案")
    return source(db, row[0])


@bp.get("/account/tavern")
@login_required
def archive():
    with closing(manager_bridge.connect()) as db, db:
        db.execute("BEGIN")
        user = own_file(db)
        items = [dict(r) for r in db.execute("SELECT id,title,price,stock FROM rewards WHERE active=1 ORDER BY id DESC")]
        receipt = session.pop("tavern_redemption", None)
        return page("archive", user=user, history=history(db, user), items=items, key=secrets.token_hex(16),
                    receipt=receipt if receipt and receipt["owner"] == user["name"] else None)


@bp.post("/account/tavern/redeem")
@login_required
def redeem():
    with closing(manager_bridge.connect()) as db, db:
        promotion_storage.begin_write(db)
        user = own_file(db)
        try:
            body = dict(id=int(request.form["id"]), price=int(request.form["price"]), request=request.form.get("key"))
        except (ValueError, KeyError) as err:
            raise server.Problem(400, "请重新选择奖赏") from err
        if not 0 < body["id"] < 2**63:
            raise server.Problem(400, "奖赏无效")
        result = rewards.dispatch(db, "/api/rewards/redeem", body, user["name"], "member", server.field,
                                  server.read_image, server.Problem, review_required=True)
    session["tavern_redemption"] = dict(owner=user["name"], item=body["id"], status=result["status"])
    return redirect(url_for(".archive"), 303)


@bp.get("/account/tavern/attachments/<kind>/<int:item>")
@login_required
def attachment(kind, item):
    if item > 2**63 - 1:
        raise server.Problem(404, "附件不存在")
    with closing(manager_bridge.connect()) as db:
        user = own_file(db)
        if kind == "closed":
            row = db.execute("SELECT image,mime FROM guild_closed_claims WHERE id=? AND file_id=?",
                             (item, user["id"])).fetchone()
        elif kind == "submission":
            row = db.execute("SELECT image,mime FROM submissions WHERE id=? AND name=?", (item, user["name"])).fetchone()
        else:
            row = None
        if not row or not row["image"]:
            raise server.Problem(404, "附件不存在")
        return Response(row["image"], mimetype=row["mime"])
