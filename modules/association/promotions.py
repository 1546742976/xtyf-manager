"""Promote a selected external file and expose only the member's own tavern history."""
import hashlib
import json
import secrets
from contextlib import closing
from datetime import datetime

from flask import Blueprint, Response, current_app, redirect, render_template, request, session, url_for
from itsdangerous import BadSignature, URLSafeTimedSerializer

from common import ROLE_NAMES, current_user, get_db, login_required, now_str
from modules.input_validation import clean_text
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
                return candidate_page(db, user, actor, str(exc)), exc.status
    return page("error", message=str(exc)), exc.status


def page(mode, **data):
    return render_template("guild/promotion.html", mode=mode, me=current_user(), role_names=ROLE_NAMES,
                           page="account" if mode == "archive" else "guild", **data)


def _active_member():
    actor = current_user()
    if not actor:
        raise server.Problem(401, "登录状态已变化，请重新登录")
    return actor


def admin():
    actor = _active_member()
    if actor["role"] != "admin":
        raise server.Problem(403, "仅超级管理员可办理转正")
    return actor


def source(db, file_id):
    if file_id > 2**63 - 1:
        raise server.Problem(404, "档案不存在")
    row = db.execute("""SELECT f.id,u.name,u.real_name,u.student_id,u.email,u.email_verified,u.role,u.is_banned,
                      COALESCE(NULLIF(p.nickname,''),u.name) AS nickname FROM guild_files f JOIN users u ON u.name=f.username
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
    tasks, closed = promotion_storage.claim_history(db, user)
    orders = [dict(r) for r in db.execute("""SELECT d.id,r.title,d.cost,d.created,d.status,d.revision,d.cancel_reason
        FROM redemptions d JOIN rewards r ON r.id=d.reward WHERE d.member=? ORDER BY d.id DESC""", (name,))]
    grant = db.execute("SELECT bonus FROM guild_promotions WHERE file_id=?", (user["id"],)).fetchone()
    return dict(tasks=tasks, closed=closed, orders=orders, earned=sum(t["coins"] for t in tasks if t["status"] == "done"),
                pending=sum(o["cost"] for o in orders if o["status"] == "pending"),
                spent=sum(o["cost"] for o in orders if o["status"] == "approved"),
                bonus=grant[0] if grant else 0, balance=rewards.balance(db, name))


def serializer():
    return URLSafeTimedSerializer(current_app.secret_key, salt="guild-transfer-v2")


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


def matches_for(user, name):
    matches = [dict(row) for row in get_db().execute(
        "SELECT id,name,username FROM members WHERE name IN (?,?) AND deleted_at IS NULL ORDER BY id",
        (user["real_name"], name))]
    for match in matches:
        match["matched_on"] = [label for label, value in (("酒馆实名", user["real_name"]), ("拟用姓名", name))
                               if match["name"] == value]
    return matches


def fingerprint(snapshot):
    return hashlib.sha256(json.dumps(snapshot, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def snapshot(db, user):
    data = history(db, user)
    rows = groups()
    credentials = db.execute("SELECT salt,hash FROM users WHERE name=?", (user["name"],)).fetchone()
    digest = fingerprint([user, rows, data, list(credentials), BONUS])
    return data, rows, digest


def candidate_page(db, user, actor, message=None):
    data, rows, digest = snapshot(db, user)
    submitted = request.endpoint == "promotions.confirm"
    values = request.form if submitted else {}
    name = values.get("name", user["real_name"] or user["nickname"] or user["name"])
    username = values.get("username", user["name"])
    selected = request.form.getlist("group_ids") if submitted else []
    matches = matches_for(user, name.strip())
    token = serializer().dumps(dict(file=user["id"], actor=actor["id"], digest=digest,
                                    matches=fingerprint(matches), key=secrets.token_hex(16)))
    return page("candidate", user=user, groups=rows, history=data, token=token, bonus=BONUS,
                after=data["balance"] + BONUS, matches=matches, message=message,
                name=name, username=username, selected=selected, resubmitted=submitted)


@bp.get("/guild/promotions/<int:file_id>")
@login_required
def candidate(file_id):
    actor = admin()
    with closing(manager_bridge.connect()) as db, db:
        db.execute("BEGIN")
        user = source(db, file_id)
        eligible(db, user)
        return candidate_page(db, user, actor)


@bp.post("/guild/promotions/<int:file_id>/close/<int:quest>")
@login_required
def close_claim(file_id, quest):
    admin()
    if quest > 2**63 - 1:
        raise server.Problem(404, "委托不存在")
    reason = server.field(request.form, "reason", 300)
    with closing(manager_bridge.connect()) as db, db:
        promotion_storage.begin_write(db)
        actor = admin()
        user = source(db, file_id)
        eligible(db, user)
        promotion_storage.close_claim(db, user, quest, actor, reason, request.form.get("state"))
    return redirect(url_for(".candidate", file_id=file_id), 303)


@bp.post("/guild/promotions/<int:file_id>/confirm")
@login_required
def confirm(file_id):
    actor = admin()
    try:
        ticket = serializer().loads(request.form.get("token", ""), max_age=600)
    except BadSignature as err:
        raise server.Problem(409, "页面已过期，请核对最新资料后重新提交") from err
    if ticket["actor"] != actor["id"] or ticket["file"] != file_id:
        raise server.Problem(409, "请重新选择转正账号")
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
                return success(manager, existing["member_id"])
            user = source(db, file_id)
            eligible(db, user)
            data, rows, digest = snapshot(db, user)
            if digest != ticket["digest"]:
                raise server.Problem(409, "账号、专业组或酒馆记录已变化，请核对最新资料再提交")
            t = target_fields()
            if not set(t["group_ids"]).issubset({r["id"] for r in rows}):
                raise server.Problem(409, "专业组已变化，请重新选择")
            external = server.find_user_by_identifier(db, t["username"])
            if (manager_bridge.manager_identifier(t["username"])
                    or (external and external["name"] != user["name"])):
                raise server.Problem(409, "登录名已被占用，请更换登录名")
            if manager_bridge.manager_email_taken(user["email"]):
                raise server.Problem(409, "邮箱已被内部账号使用，请先核对已有成员或修改酒馆邮箱")
            if any(task["status"] != "done" for task in data["tasks"]):
                raise server.Problem(409, "请先处理未结委托")
            matches = matches_for(user, t["name"])
            if matches and (ticket["matches"] != fingerprint(matches)
                            or request.form.get("distinct_people") != "yes"):
                raise server.Problem(409, "存在同名内部成员，请核对后再转正")
            salt, password_hash = db.execute("SELECT salt,hash FROM users WHERE name=?", (user["name"],)).fetchone()
            mid = manager.execute("""INSERT INTO members(name,username,password_hash,role,created_at)
                VALUES(?,?,?,'reserve',?)""", (t["name"], t["username"],
                    f"guild-scrypt${salt}${password_hash}", now_str())).lastrowid
            if user["email"]:
                manager.execute("""INSERT INTO member_email(member_id,address,verified,generation,requested_at)
                    VALUES(?,?,?,?,0)""", (mid, user["email"], user["email_verified"], secrets.token_hex(24)))
            _set_member_groups(manager, mid, t["group_ids"])
            details = dict(target=t, before=data["balance"], after=data["balance"] + BONUS)
            manager.execute("""INSERT INTO guild_transfers(file_id,member_id,owner,request_key,bonus,
                actor_id,actor_name,details) VALUES(?,?,?,?,?,?,?,?)""",
                (file_id, mid, user["name"], ticket["key"], BONUS, actor["id"], actor["name"],
                 json.dumps(details, ensure_ascii=False)))
        receipt = manager.execute("SELECT * FROM guild_transfers WHERE member_id=?", (mid,)).fetchone()
        promotion_storage.apply_receipt(db, receipt)
    with manager:
        manager.execute("UPDATE guild_transfers SET applied=1 WHERE member_id=?", (mid,))
    return success(manager, mid)


def success(manager, mid):
    member = manager.execute("SELECT id,name,username FROM members WHERE id=?", (mid,)).fetchone()
    return page("success", member=member, bonus=BONUS)


def own_file(db):
    row = db.execute("SELECT file_id FROM guild_promotions WHERE member_id=?", (_active_member()["id"],)).fetchone()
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
