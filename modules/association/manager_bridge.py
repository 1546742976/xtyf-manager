"""Mount the guild in the Manager Flask application under /association/."""
import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import stat
import threading
import time
from contextlib import closing
from functools import lru_cache
from pathlib import Path

from flask import (
    Blueprint, Response, abort, current_app, g, jsonify, redirect, render_template, request,
    send_from_directory, session, url_for,
)
from werkzeug.security import safe_join

from common import DB_PATH, current_user, get_db
from modules import email_api, password_recovery
from . import registration, rewards, server, web_push

bp = Blueprint("association", __name__, url_prefix="/association")
PUBLIC_FILES = {"index.html", "guild.js", "tavern.js", "tavern.css", "admin.html", "admin.js",
                "profile.html", "profile.js", "rewards.html", "rewards.js"}
ADMIN_ONLY_OPERATIONS = {"create-user", "role", "rewards/mail", "rewards/add", "rewards/stock", "rewards/remove"}
ASSET_REFERENCE = re.compile(r"""(?P<quote>["'])(?P<url>assets/(?P<name>[A-Za-z0-9_.-]+))(?P=quote)""")
ASSET_MAX_AGE = 365 * 24 * 60 * 60
ASSET_SOURCE_TYPES = {"tavern.css": "text/css", "guild.js": "text/javascript"}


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
        "SELECT 1 FROM member_email WHERE lower(address)=lower(?) AND verified=1",
        (email.strip(),),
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
        return {"name": row["name"], "role": row["role"], "is_banned": bool(row["is_banned"])}


def login_local(identifier, password):
    """Called only after Manager's login gate and a negative Manager identifier lookup."""
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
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
    return {"ok": True, "name": name, "role": row["role"], "account_type": "external"}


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
        row = db.execute("SELECT owner FROM manager_identities WHERE member_id=?", (manager["id"],)).fetchone()
        if row:
            return row[0], "admin"
        owner = f"Manager#{manager['id']}"
        while db.execute("SELECT 1 FROM users WHERE name=? UNION ALL SELECT 1 FROM manager_identities WHERE owner=?", (owner, owner)).fetchone():
            owner += "-" + secrets.token_hex(3)
        db.execute("INSERT INTO manager_identities VALUES(?,?)", (manager["id"], owner))
        db.execute(
            "INSERT INTO profiles(name,nickname,real_name,student_id,bio) VALUES(?,?,?,'','')",
            (owner, manager["name"], manager["name"]),
        )
        return owner, "admin"
    token = session.get("guild_token")
    row = db.execute("""SELECT u.name,u.role,u.is_banned FROM sessions s JOIN users u ON u.name=s.name
                        WHERE s.token=? AND s.expires>?""", (token, int(time.time()))).fetchone()
    if not row or row["is_banned"] or manager_identifier(row["name"]):
        raise server.Problem(401, "请先登录")
    return row["name"], row["role"]


@lru_cache(maxsize=128)
def _asset_digest(path, fingerprint):
    # File metadata only avoids rehashing. The URL version depends on the bytes alone.
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _asset_version(file):
    safe_path = safe_join(str(server.ROOT / "assets"), file)
    if safe_path is None:
        return None
    path = Path(safe_path)
    if path.is_symlink():
        return None
    try:
        info = path.stat()
        if stat.S_ISREG(info.st_mode):
            return _asset_digest(path, (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns))
    except FileNotFoundError:
        pass
    return None


def _versioned_source(file):
    def rewrite(match):
        version = _asset_version(match["name"])
        if not version:
            return match[0]
        return f'{match["quote"]}{match["url"]}?v={version}{match["quote"]}'

    return ASSET_REFERENCE.sub(rewrite, (server.ROOT / file).read_text(encoding="utf-8"))


@bp.get("/")
@bp.get("/<file>")
def page(file="index.html"):
    if file not in PUBLIC_FILES:
        abort(404)
    if file in {"index.html", "profile.html", "rewards.html", "admin.html"}:
        manager = current_user()
        if manager:
            if manager["must_change_password"]:
                return redirect(url_for("account"))
            if file == "admin.html":
                return redirect(url_for("guild_hub.index"))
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
        if current_app.config["PWA_ENABLED"]:
            head = render_template("_pwa_head.html", pwa_tavern=True)
            source = source.replace("</head>", head + "</head>", 1)
        return source
    if file in ASSET_SOURCE_TYPES:
        return Response(_versioned_source(file), mimetype=ASSET_SOURCE_TYPES[file])
    return send_from_directory(server.ROOT, file)


@bp.get("/assets/<file>")
def asset(file):
    version = _asset_version(file)
    if version is None:
        abort(404)
    immutable = request.args.getlist("v") == [version]
    response = send_from_directory(
        server.ROOT / "assets", file, etag=version, max_age=ASSET_MAX_AGE if immutable else None,
    )
    response.cache_control.public = True
    if immutable:
        response.cache_control.immutable = True
    return response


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
        db.execute("BEGIN IMMEDIATE")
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
            db.execute("BEGIN IMMEDIATE")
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
        db.execute("BEGIN IMMEDIATE")
        if body is not None and operation == "register":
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
                    hub_url=url_for("guild_hub.index") if manager else None,
                )
            if manager and manager["role"] != "admin" and operation in ADMIN_ONLY_OPERATIONS:
                raise server.Problem(403, "无权限，仅内部管理员可操作")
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
                    result["email_verified"] = bool(result.get("email"))
                    result["account_url"] = None
    if isinstance(result, server.Problem):
        raise result
    return result
