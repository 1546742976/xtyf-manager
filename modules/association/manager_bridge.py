"""Mount the guild in the Manager Flask application under /association/."""
import hmac
import os
import secrets
import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path

from flask import Blueprint, abort, current_app, jsonify, request, send_from_directory, session

from common import DB_PATH, current_user, get_db
from modules import password_recovery
from . import registration, rewards, server

bp = Blueprint("association", __name__, url_prefix="/association")
PUBLIC_FILES = {"index.html", "guild.js", "tavern.js", "tavern.css", "admin.html", "admin.js",
                "profile.html", "profile.js", "rewards.html", "rewards.js"}


def connect():
    db = sqlite3.connect(current_app.config["ASSOCIATION_DB"], timeout=15)
    db.row_factory = sqlite3.Row
    return db


def install(app):
    folder = Path(os.environ.get("ASSOCIATION_DATA_DIR", Path(DB_PATH).resolve().parent / "data" / "association"))
    path = server.initialize(folder)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS manager_identities(member_id INTEGER PRIMARY KEY, owner TEXT UNIQUE NOT NULL)")
    app.config["ASSOCIATION_DB"] = str(path)
    app.register_blueprint(bp)


def start_mail_worker(app):
    threading.Thread(target=rewards.notify_loop, args=(app.config["ASSOCIATION_DB"],), daemon=True).start()


def manager_name(name):
    return isinstance(name, str) and get_db().execute("SELECT 1 FROM members WHERE username=?", (name,)).fetchone() is not None


def revoke_local_session():
    token = session.get("guild_token")
    if token:
        with closing(connect()) as db, db:
            db.execute("DELETE FROM sessions WHERE token=?", (token,))


def login_local(name, password):
    """Called only after Manager's login gate and a negative Manager name lookup."""
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT salt,hash,role FROM users WHERE name=?", (name,)).fetchone()
        if not row or not hmac.compare_digest(row["hash"], server.password_hash(password, row["salt"])):
            return None
        token = secrets.token_urlsafe(32)
        db.execute("DELETE FROM sessions WHERE expires<=? OR token=?", (int(time.time()), session.get("guild_token", "")))
        db.execute("INSERT INTO sessions VALUES(?,?,?)", (token, name, int(time.time()) + 86400))
    session.clear()
    session["guild_token"] = token
    return {"ok": True, "name": name, "role": row["role"]}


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
        db.execute("INSERT INTO profiles(name,nickname,bio) VALUES(?,?,'')", (owner, manager["name"]))
        return owner, "admin"
    token = session.get("guild_token")
    row = db.execute("""SELECT u.name,u.role FROM sessions s JOIN users u ON u.name=s.name
                        WHERE s.token=? AND s.expires>?""", (token, int(time.time()))).fetchone()
    if not row or manager_name(row["name"]):
        raise server.Problem(401, "请先登录")
    return row["name"], row["role"]


@bp.get("/")
@bp.get("/<file>")
def page(file="index.html"):
    if file not in PUBLIC_FILES:
        abort(404)
    return send_from_directory(server.ROOT, file)


@bp.get("/assets/<file>")
def asset(file):
    if (server.ROOT / "assets" / file).is_symlink():
        abort(404)
    return send_from_directory(server.ROOT / "assets", file)


@bp.errorhandler(server.Problem)
def problem_response(problem):
    return jsonify(error=str(problem)), problem.status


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
    if body is not None and operation in ("register", "register/code", "password-reset", "password-reset/code"):
        student = body.get("student")
        if manager_name(student):
            if operation.startswith("register"):
                raise server.Problem(409, "账号已存在")
            if operation.endswith("/code"):
                return password_recovery.request_reset({"username": student})
            response = current_app.make_response(password_recovery.confirm_reset({
                "username": student, "new_password": body.get("password"), "code": body.get("code")}))
            if response.status_code == 200:
                return jsonify(name=student)
            return response
        if operation.endswith("/code"):
            return registration.send_code(current_app.config["ASSOCIATION_DB"], body, server.Problem,
                                          reset=operation.startswith("password-reset"))
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if body is not None and operation == "register":
            result = registration.register(db, body, server.Problem, server.new_user)
        elif body is not None and operation == "password-reset":
            result = registration.reset_password(db, body, server.Problem, server.password_hash)
        elif body is not None and operation == "logout":
            db.execute("DELETE FROM sessions WHERE token=?", (session.get("guild_token", ""),))
            session.clear()
            result = {}
        else:
            name, role = principal(db)
            if body is not None and operation == "create-user" and role == "admin":
                target = server.field(body, "name", 48)
                if manager_name(target) or db.execute("SELECT 1 FROM manager_identities WHERE owner=?", (target,)).fetchone():
                    raise server.Problem(409, "账号已存在")
            result = server.member_action(db, "/api/" + operation, body, name, role)
    if isinstance(result, server.Problem):
        raise result
    return result
