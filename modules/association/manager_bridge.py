"""Mount the guild in the Manager Flask application under /association/."""
import hmac
import os
import re
import secrets
import sqlite3
import threading
import time
from contextlib import closing
from functools import wraps
from pathlib import Path

from flask import (
    Blueprint, Response, abort, current_app, g, jsonify, redirect, render_template, request,
    session, url_for,
)
from common import DB_PATH, current_user, get_db
from modules import email_api, password_recovery
from modules.security import has_permission
from modules.asset_cache import digest, file_version, pinned, send_public_bytes, send_public_file
from . import promotion_storage, registration, rewards, server, web_push

bp = Blueprint("association", __name__, url_prefix="/association")
PAGES = {"index.html", "admin.html", "profile.html", "rewards.html"}
ASSET_REFERENCE = re.compile(r"""(?P<quote>["'])(?P<url>assets/(?P<name>[A-Za-z0-9_.-]+))(?P=quote)""")


def connect():
    db = sqlite3.connect(current_app.config["ASSOCIATION_DB"], timeout=15)
    db.row_factory = sqlite3.Row
    return db


def install(app):
    folder = Path(os.environ.get("ASSOCIATION_DATA_DIR", Path(DB_PATH).resolve().parent / "data" / "association"))
    path = server.initialize(folder)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS manager_identities(member_id INTEGER PRIMARY KEY, owner TEXT UNIQUE NOT NULL)")
        db.executescript(web_push.SCHEMA)
        db.executescript(promotion_storage.SCHEMA)
    app.config["ASSOCIATION_DB"] = str(path)
    web_push.load_config(app)
    app.register_blueprint(bp)


def start_mail_worker(app):
    def mirror(recipient, order):
        with app.app_context():
            web_push.mirror_redemption_mail(recipient, order)

    threading.Thread(
        target=rewards.notify_loop,
        args=(
            app.config["ASSOCIATION_DB"],
            lambda: app.config.get("MAIL_SETTINGS"),
            lambda: bool(app.config.get("DEV_AUTH_BYPASS")),
            mirror,
        ),
        daemon=True,
    ).start()


def start_push_worker(app):
    web_push.start_worker(app, connect)


def with_guild_identity_lock(view):
    @wraps(view)
    def locked(*args, **kwargs):
        # Both account stores reserve the guild writer first, through the member commit.
        with closing(connect()) as guild_db, guild_db:
            promotion_storage.begin_write(guild_db)
            return view(guild_db, *args, **kwargs)
    return locked


def external_identity_conflict(guild_db, username):
    if server.find_user_by_identifier(guild_db, username):
        return f"用户名 {username} 已被酒馆账号使用，请使用其他用户名"
    return None


def manager_identifier(identifier):
    if not isinstance(identifier, str):
        return False
    ident = identifier.strip()
    if not ident:
        return False
    db = get_db()
    if db.execute("SELECT 1 FROM members WHERE username=?", (ident,)).fetchone() is not None:
        return True
    if "@" in ident:
        return db.execute(
            "SELECT 1 FROM member_email WHERE lower(address)=lower(?) AND verified=1",
            (ident,),
        ).fetchone() is not None
    return False


manager_name = manager_identifier


def manager_email_taken(email):
    if not isinstance(email, str) or not email.strip():
        return False
    return get_db().execute(
        "SELECT 1 FROM members WHERE lower(username)=lower(?) UNION ALL "
        "SELECT 1 FROM member_email WHERE lower(address)=lower(?) AND verified=1 LIMIT 1",
        (email.strip(), email.strip()),
    ).fetchone() is not None


def revoke_local_session():
    token = session.get("guild_token")
    if token or session.get("guild_push_binding"):
        with closing(connect()) as db, db:
            db.execute("DELETE FROM sessions WHERE token=?", (token,))
            web_push.forget_device(db)


def verify_local_credentials(identifier, password):
    """Verify an external guild account's credentials without starting a session."""
    with closing(connect()) as db:
        row = server.find_user_by_identifier(db, identifier)
        if not row or not hmac.compare_digest(row["hash"], server.password_hash(password, row["salt"])):
            return None
        return {"name": row["name"], "role": server.external_role(row["role"]), "is_banned": bool(row["is_banned"])}


def login_local(identifier, password):
    """Called only after Manager's login gate and a negative Manager identifier lookup."""
    with closing(connect()) as db, db:
        promotion_storage.begin_write(db)
        row = server.find_user_by_identifier(db, identifier)
        if not row or not hmac.compare_digest(row["hash"], server.password_hash(password, row["salt"])):
            return None
        name = row["name"]
        if row["is_banned"]:
            db.execute("DELETE FROM sessions WHERE name=?", (name,))
            reason = f"（原因：{row['banned_reason']}）" if row["banned_reason"] else ""
            return {"ok": False, "banned": True, "error": f"该账号已被暂时封禁{reason}"}
        token = secrets.token_urlsafe(32)
        web_push.forget_device(db)
        db.execute("DELETE FROM sessions WHERE expires<=? OR token=?", (int(time.time()), session.get("guild_token", "")))
        db.execute("INSERT INTO sessions VALUES(?,?,?)", (token, name, int(time.time()) + 86400))
    session.clear()
    session["guild_token"] = token
    return {"ok": True, "name": name, "role": server.external_role(row["role"]), "account_type": "external"}


def has_valid_local_session():
    token = session.get("guild_token")
    if not token:
        return False
    with closing(connect()) as db:
        row = db.execute(
            """SELECT u.name, u.is_banned FROM sessions s JOIN users u ON u.name=s.name
               WHERE s.token=? AND s.expires>?""",
            (token, int(time.time())),
        ).fetchone()
    return bool(row and not row["is_banned"] and not manager_identifier(row["name"]))


def principal(db):
    manager = current_user()
    if manager:
        if manager["must_change_password"]:
            raise server.Problem(403, "请先修改 Manager 初始密码")
        role = "admin" if has_permission("guild.manage", manager) else "member"
        row = db.execute("SELECT owner FROM manager_identities WHERE member_id=?", (manager["id"],)).fetchone()
        if row:
            return row[0], role
        owner = f"Manager#{manager['id']}"
        while db.execute("SELECT 1 FROM users WHERE name=? UNION ALL SELECT 1 FROM manager_identities WHERE owner=?", (owner, owner)).fetchone():
            owner += "-" + secrets.token_hex(3)
        db.execute("INSERT INTO manager_identities VALUES(?,?)", (manager["id"], owner))
        db.execute(
            "INSERT INTO profiles(name,nickname,real_name,student_id,bio) VALUES(?,?,?,'','')",
            (owner, manager["name"], manager["name"]),
        )
        return owner, role
    token = session.get("guild_token")
    row = db.execute("""SELECT u.name,u.role,u.is_banned FROM sessions s JOIN users u ON u.name=s.name
                        WHERE s.token=? AND s.expires>?""", (token, int(time.time()))).fetchone()
    if not row or row["is_banned"] or manager_identifier(row["name"]):
        raise server.Problem(401, "请先登录")
    return row["name"], server.external_role(row["role"])


def _versioned_source(file):
    def rewrite(match):
        version = file_version(server.ROOT / "assets", match["name"])
        return f'{match["quote"]}{pinned(match["url"], version)}{match["quote"]}'

    return ASSET_REFERENCE.sub(rewrite, (server.ROOT / file).read_text(encoding="utf-8"))


@bp.get("/")
@bp.get("/<file>")
def page(file="index.html"):
    if file not in PAGES:
        abort(404)
    manager = current_user()
    if file == "admin.html":
        if not manager or not has_permission("guild.manage", manager):
            abort(403)
        return redirect(url_for("guild_hub.index"))
    if manager:
        if manager["must_change_password"]:
            return redirect(url_for("account"))
    elif not has_valid_local_session():
        destination = request.path
        view = request.args.get("view")
        if destination == "/association/" and view in ("commissions", "deliveries"):
            destination += "?view=" + view
        elif destination == "/association/profile.html" and view == "tasks":
            destination += "?view=tasks"
        elif destination == "/association/" and "shared-picture" in request.args:
            destination = request.full_path
        return redirect(url_for("login", portal="association", next=destination))
    source = _versioned_source(file)
    for name in ("tavern.css", "guild.js"):
        version = digest(_versioned_source(name).encode())
        source = source.replace(f'"{name}"', f'"{pinned(name, version)}"')
    for name in ("image-viewer.css", "image-viewer.js"):
        source = source.replace(f'"/static/{name}"', f'"{url_for("static", filename=name)}"')
    if current_app.config["PWA_ENABLED"]:
        head = render_template("_pwa_head.html", pwa_tavern=True)
        source = source.replace("</head>", head + "</head>", 1)
    return source


@bp.get("/tavern.css", defaults={"file": "tavern.css"})
@bp.get("/guild.js", defaults={"file": "guild.js"})
@bp.get("/tavern.js", defaults={"file": "tavern.js"})
@bp.get("/profile.js", defaults={"file": "profile.js"})
@bp.get("/rewards.js", defaults={"file": "rewards.js"})
def ui_asset(file):
    if file in {"tavern.css", "guild.js"}:
        mime = "text/css" if file.endswith(".css") else "text/javascript"
        return send_public_bytes(_versioned_source(file).encode(), mime)
    return send_public_file(server.ROOT, file, file_version(server.ROOT, file))


@bp.get("/assets/<file>")
def asset(file):
    directory = server.ROOT / "assets"
    version = file_version(directory, file)
    if version is None:
        abort(404)
    return send_public_file(directory, file, version)


def reward_photo_response(mime, data):
    # Call only after checking the current session and item visibility.
    response = Response(data, mimetype=mime)
    response.add_etag()
    response.make_conditional(request)
    response.cache_control.private = True
    response.cache_control.no_cache = True
    response.vary.add("Cookie")
    g.guild_reward_photo = response.status_code in (200, 304)
    return response


@bp.errorhandler(server.Problem)
def problem_response(problem):
    return jsonify(error=str(problem)), problem.status


@bp.route("/api/push", methods=["GET", "POST"])
def push_settings():
    with closing(connect()) as db, db:
        promotion_storage.begin_write(db)
        owner, _role = principal(db)
        manager = current_user()
        if request.method == "GET":
            return jsonify(web_push.status(db, owner, manager))
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            raise server.Problem(400, "请求必须是 JSON 对象")
        return jsonify(web_push.change(db, owner, manager, body))


@bp.route("/api/<path:operation>", methods=["GET", "POST"])
def api(operation):
    body = None
    if request.method == "POST":
        limit = 7 * 1024 * 1024 if operation in ("action", "rewards/add") else 32768
        if request.content_length and request.content_length > limit:
            raise server.Problem(413, "请求内容过大")
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            raise server.Problem(400, "请求必须是 JSON 对象")
    mgr_mail = current_app.config.get("MAIL_SETTINGS")
    dev_bypass = bool(current_app.config.get("DEV_AUTH_BYPASS"))
    if body is not None and operation in ("register", "register/code", "password-reset", "password-reset/code"):
        identifier = body.get("account")
        if identifier is None:
            identifier = body.get("username") if body.get("username") is not None else body.get("student")
        if operation.startswith("register") and manager_email_taken(body.get("email")):
            raise server.Problem(409, "该邮箱已绑定内部账号")
        if manager_identifier(identifier):
            if operation.startswith("register"):
                raise server.Problem(409, "账号已存在")
            if operation.endswith("/code"):
                return password_recovery.request_reset({"username": identifier})
            response = current_app.make_response(password_recovery.confirm_reset({
                "username": identifier, "new_password": body.get("password"), "code": body.get("code")}))
            if response.status_code == 200:
                return jsonify(name=identifier)
            return response
        if operation.endswith("/code"):
            return registration.send_code(
                current_app.config["ASSOCIATION_DB"],
                body,
                server.Problem,
                reset=operation.startswith("password-reset"),
                manager_settings=mgr_mail,
                dev_bypass=dev_bypass,
            )
    if body is not None and operation == "profile/email/code":
        with closing(connect()) as db, db:
            promotion_storage.begin_write(db)
            name, _role = principal(db)
        manager = current_user()
        if manager:
            if manager["must_change_password"]:
                raise server.Problem(403, "请先修改 Manager 初始密码")
            return email_api.request_email()
        return registration.send_email_change_code(
            current_app.config["ASSOCIATION_DB"],
            name,
            body.get("email"),
            server.Problem,
            manager_settings=mgr_mail,
            dev_bypass=dev_bypass,
            manager_email_taken=manager_email_taken,
        )
    if body is not None and operation == "profile/email/confirm":
        manager = current_user()
        if manager:
            if manager["must_change_password"]:
                raise server.Problem(403, "请先修改 Manager 初始密码")
            return email_api.verify()
    with closing(connect()) as db, db:
        promotion_storage.begin_write(db)
        if body is not None and operation == "register":
            username, email = registration.identity(body, server.Problem)
            if manager_identifier(username):
                raise server.Problem(409, "该用户名已被内部成员占用")
            if manager_email_taken(email):
                raise server.Problem(409, "该邮箱已绑定内部账号")
            result = registration.register(db, body, server.Problem, server.new_user, dev_bypass=dev_bypass)
        elif body is not None and operation == "password-reset":
            result = registration.reset_password(db, body, server.Problem, server.password_hash)
        elif body is not None and operation == "logout":
            db.execute("DELETE FROM sessions WHERE token=?", (session.get("guild_token", ""),))
            web_push.forget_device(db)
            session.clear()
            result = {}
        else:
            name, role = principal(db)
            manager = current_user()
            if body is None and operation.startswith("rewards/photo/") and request.args.get("raw") == "1":
                mime, data = rewards.photo(db, operation.rsplit("/", 1)[1], server.Problem)
                return reward_photo_response(mime, data)
            if body is None and operation == "session-meta":
                return jsonify(
                    name=name,
                    role=role,
                    account_type="internal" if manager else "external",
                    hub_url=url_for("guild_hub.index") if manager and role == "admin" else None,
                )
            if operation in ("create-user", "role") and role != "admin":
                raise server.Problem(403, "需要内部协会管理权限")
            if body is not None and operation == "role" and isinstance(body.get("name"), str):
                if db.execute("SELECT 1 FROM guild_promotions WHERE owner=?", (body["name"],)).fetchone():
                    raise server.Problem(409, "该成员已转正")
            if body is not None and operation == "create-user" and role == "admin":
                target = server.validate_username(body.get("name"))
                if manager_identifier(target) or db.execute("SELECT 1 FROM manager_identities WHERE owner=?", (target,)).fetchone():
                    raise server.Problem(409, "账号已存在")
            if body is not None and operation == "profile/email/confirm":
                result = registration.confirm_email_change(
                    db,
                    name,
                    body.get("email"),
                    body.get("code"),
                    server.Problem,
                    dev_bypass=dev_bypass,
                    manager_email_taken=manager_email_taken,
                    audit_fn=server.record_audit,
                )
            else:
                result = server.member_action(
                    db,
                    "/api/" + operation,
                    body,
                    name,
                    role,
                    actor_id=manager["id"] if manager else None,
                    actor_display=manager["name"] if manager else None,
                    review_rewards=True,
                )
            if operation == "rewards" and body is None:
                # Reconcile a lost receipt in this tab without sharing retries
                # across accounts or relying on the mutable tavern username.
                if manager:
                    result["request_scope"] = f"member/{manager['id']}"
                else:
                    file = db.execute("SELECT id FROM guild_files WHERE username=?", (name,)).fetchone()
                    if not file:
                        raise server.Problem(401, "登录状态已变化，请重新登录")
                    result["request_scope"] = f"file/{file['id']}"
            if operation == "profile" and isinstance(result, dict):
                result["account_type"] = "internal" if manager else "external"
                result["dev_auth_bypass"] = dev_bypass
                if manager:
                    row = get_db().execute(
                        "SELECT address, verified FROM member_email WHERE member_id=?",
                        (manager["id"],),
                    ).fetchone()
                    result["email"] = row["address"] if row and row["address"] else ""
                    result["email_verified"] = bool(row and row["verified"])
                    result["account_url"] = url_for("account")
                else:
                    result["closed_claims"] = [dict(r) for r in db.execute(
                        """SELECT c.title,c.reason FROM guild_closed_claims c JOIN guild_files f ON f.id=c.file_id
                           WHERE f.username=? ORDER BY c.id""", (name,))]
                    result["account_url"] = None
    if isinstance(result, server.Problem):
        raise result
    return result
