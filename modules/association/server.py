"""Local guild account and quest service. Run with python server.py."""
import argparse
import base64
import binascii
import hashlib
import hmac
import json
import mimetypes
if __package__:
    from . import registration, rewards
else:
    import registration
    import rewards
import threading
import secrets
import sqlite3
import time
from contextlib import closing
from http.cookies import SimpleCookie
from io import BytesIO
from PIL import Image
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent
ROLES = ("admin", "member", "reader")


class Problem(Exception):
    def __init__(self, status, message):
        self.status = status
        super().__init__(message)


def password_hash(password, salt):
    return hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1).hex()


def new_user(db, name, password, role):
    salt = secrets.token_hex(16)
    try:
        db.execute("INSERT INTO users VALUES(?,?,?,?)", (name, salt, password_hash(password, salt), role))
    except sqlite3.IntegrityError:
        raise Problem(409, "账号已存在")


def initialize(directory):
    directory.mkdir(parents=True, exist_ok=True)
    database = directory / "guild.sqlite3"
    with closing(sqlite3.connect(database)) as db, db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS users(name TEXT PRIMARY KEY,salt TEXT,hash TEXT,role TEXT);
            CREATE TABLE IF NOT EXISTS profiles(name TEXT PRIMARY KEY,nickname TEXT NOT NULL,bio TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY,name TEXT,expires INTEGER);
            CREATE TABLE IF NOT EXISTS quests(id INTEGER PRIMARY KEY,name TEXT,detail TEXT,mark TEXT,coins INTEGER);
            CREATE TABLE IF NOT EXISTS progress(name TEXT,quest INTEGER,status TEXT,updated INTEGER,
                PRIMARY KEY(name,quest));
            CREATE TABLE IF NOT EXISTS submissions(id INTEGER PRIMARY KEY,name TEXT NOT NULL,quest INTEGER NOT NULL,
                note TEXT NOT NULL,mime TEXT NOT NULL,image BLOB NOT NULL, UNIQUE(name,quest));
        """)
        rewards.initialize(db)
        registration.initialize(db)
        db.commit()
        db.execute("BEGIN IMMEDIATE")
        if "capacity" not in {row[1] for row in db.execute("PRAGMA table_info(quests)")}:
            db.execute("ALTER TABLE quests ADD COLUMN capacity INTEGER NOT NULL DEFAULT 1 CHECK(capacity >= 1)")
            db.execute("""UPDATE quests SET capacity = MAX(1, (SELECT COUNT(*) FROM progress WHERE quest=quests.id))""")
        if not db.execute("SELECT 1 FROM users LIMIT 1").fetchone():
            password = secrets.token_urlsafe(18)
            new_user(db, "admin", password, "admin")
            (directory / "admin-login.txt").write_text("admin\n" + password + "\n", encoding="utf-8")
    return database


def field(body, key, limit, *, trim=True):
    value = body.get(key)
    if not isinstance(value, str):
        raise Problem(400, "请填写完整信息")
    if trim:
        value = value.strip()
    if not 1 <= len(value) <= limit:
        raise Problem(400, "请检查输入长度")
    return value


def read_image(body):
    try:
        data = base64.b64decode(body.get("image", ""), validate=True)
        if not 0 < len(data) <= 5 * 1024 * 1024:
            raise ValueError
        with Image.open(BytesIO(data), formats=("PNG", "JPEG", "WEBP")) as picture:
            if picture.width * picture.height > 32_000_000:
                raise ValueError
            mime = Image.MIME[picture.format]
            picture.verify()
        with Image.open(BytesIO(data)) as picture:
            picture.load()
    except (TypeError, ValueError, binascii.Error, OSError, SyntaxError, Image.DecompressionBombError):
        raise Problem(400, "请选择有效的 JPG、PNG 或 WebP 图片，最多 5 MB、3200 万像素")
    return mime, data


class Handler(BaseHTTPRequestHandler):
    def send(self, status, content, kind, cookie=None):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(content)

    def do_GET(self):
        path = urlsplit(self.path).path
        if path.startswith("/api/"):
            return self.api(path, None)
        file = ROOT / ("index.html" if path == "/" else path[1:])
        if file.resolve() not in self.server.files:
            return self.send(404, b"", "text/plain")
        self.send(200, file.read_bytes(), mimetypes.guess_type(file.name)[0] or "application/octet-stream")

    def do_POST(self):
        path = urlsplit(self.path).path
        if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
            return self.send(415, b"", "text/plain")
        origin = self.headers.get("Origin")
        if origin and origin != "http://" + self.headers.get("Host", ""):
            return self.send(403, b"", "text/plain")
        try:
            length = int(self.headers.get("Content-Length", 0))
            limit = 7 * 1024 * 1024 if path in ("/api/action","/api/rewards/add") else 32768
            if length > limit:
                return self.send(413, '{"error":"图片超过大小限制"}'.encode(), "application/json; charset=utf-8")
            if length <= 0:
                raise ValueError
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            return self.send(400, b"", "text/plain")
        self.api(path, body)

    def api(self, path, body):
        self.cookie = None
        try:
            if path in ("/api/register/code", "/api/password-reset/code") and body is not None:
                result = registration.send_code(self.server.database, body, Problem, reset=path.startswith("/api/password-reset"))
            else:
                with closing(sqlite3.connect(self.server.database)) as db, db:
                    db.row_factory = sqlite3.Row
                    db.execute("BEGIN IMMEDIATE" if body is not None else "BEGIN")
                    result = self.dispatch(db, path, body)
                if isinstance(result, Problem):
                    raise result
            status = 200
        except Problem as exc:
            status, result = exc.status, {"error": str(exc)}
        self.send(status, json.dumps(result, ensure_ascii=False).encode(), "application/json; charset=utf-8", self.cookie)

    def dispatch(self, db, path, body):
        if path == "/api/register" and body is not None:
            return registration.register(db, body, Problem, new_user)
        if path == "/api/password-reset" and body is not None:
            return registration.reset_password(db, body, Problem, password_hash)
        cookies = SimpleCookie()
        cookies.load(self.headers.get("Cookie", ""))
        token = cookies["guild"].value if "guild" in cookies else ""
        now = int(time.time())
        if path == "/api/login" and body is not None:
            name = field(body, "name", 48)
            password = field(body, "password", 256, trim=False)
            user = db.execute("SELECT * FROM users WHERE name=?", (name,)).fetchone()
            if not user or not hmac.compare_digest(user["hash"], password_hash(password, user["salt"])):
                raise Problem(401, "账号或密码有误")
            db.execute("DELETE FROM sessions WHERE expires<=? OR token=?", (now, token))
            token = secrets.token_urlsafe(32)
            db.execute("INSERT INTO sessions VALUES(?,?,?)", (token, name, now + 86400))
            self.cookie = f"guild={token}; Path=/; HttpOnly; SameSite=Strict"
            return {"name": name, "role": user["role"]}
        user = db.execute("""SELECT u.name, u.role FROM sessions s JOIN users u ON u.name=s.name
                             WHERE s.token=? AND s.expires>?""", (token, now)).fetchone()
        if not user:
            raise Problem(401, "请先登录")
        name, role = user
        if body is not None and path == "/api/logout":
            db.execute("DELETE FROM sessions WHERE token=?", (token,))
            self.cookie = "guild=; Max-Age=0; Path=/; HttpOnly; SameSite=Strict"
            return {}
        return member_action(db, path, body, name, role)


def member_action(db, path, body, name, role):
    now = int(time.time())
    if path == "/api/profile":
        if body is not None:
            nickname = field(body, "nickname", 48)
            bio = body.get("bio")
            if not isinstance(bio, str) or len(bio) > 300:
                raise Problem(400, "简介最多 300 字")
            db.execute("""INSERT INTO profiles VALUES(?,?,?) ON CONFLICT(name) DO UPDATE SET
                          nickname=excluded.nickname, bio=excluded.bio""", (name, nickname, bio.strip()))
        profile = db.execute("SELECT nickname,bio FROM profiles WHERE name=?", (name,)).fetchone()
        result = dict(profile) if profile else {"nickname": name, "bio": ""}
        result.update(name=name, role=role, balance=rewards.balance(db,name))
        result["tasks"] = [dict(r) for r in db.execute("""SELECT q.name,q.mark,p.status,p.updated FROM progress p
            JOIN quests q ON q.id=p.quest WHERE p.name=? ORDER BY p.updated DESC,q.id DESC""",(name,))]
        result["orders"] = [dict(r) for r in db.execute("""SELECT r.title,d.cost,d.created FROM redemptions d
            JOIN rewards r ON r.id=d.reward WHERE d.member=? ORDER BY d.id DESC""",(name,))]
        return result
    if path.startswith("/api/rewards"):
        return rewards.dispatch(db,path,body,name,role,field,read_image,Problem)
    if body is None and path == "/api/me":
        return {"name": name, "role": role}
    if body is None and path == "/api/quests":
        return {"role": role, "quests": [dict(r) for r in db.execute("""
            SELECT q.*, (SELECT COUNT(*) FROM progress WHERE quest=q.id) AS claimed, p.status FROM quests q LEFT JOIN progress p ON p.quest=q.id AND p.name=?
            ORDER BY q.id DESC""", (name,))]}
    if path == "/api/action" and body is not None:
        if role == "reader":
            raise Problem(403, "只读账号无法领取或交付任务")
        q = body.get("id")
        if type(q) is not int or not db.execute("SELECT 1 FROM quests WHERE id=?", (q,)).fetchone():
            raise Problem(404, "任务不存在")
        if body.get("action") == "take":
            full = db.execute("""SELECT capacity <= (SELECT COUNT(*) FROM progress WHERE quest=?)
                                 FROM quests WHERE id=?""", (q,q)).fetchone()[0]
            if full:
                raise Problem(409, "任务名额已满")
            changed = db.execute("INSERT OR IGNORE INTO progress VALUES(?,?,'taken',?)", (name,q,now))
        elif body.get("action") == "deliver":
            note = field(body, "note", 1000)
            mime, data = read_image(body)
            changed = db.execute("UPDATE progress SET status='done',updated=? WHERE name=? AND quest=? AND status='taken'", (now,name,q))
            if changed.rowcount:
                db.execute("INSERT INTO submissions(name,quest,note,mime,image) VALUES(?,?,?,?,?)",
                           (name,q,note,mime,data))
        else:
            raise Problem(400, "无效操作")
        if not changed.rowcount:
            raise Problem(409, "任务状态已变化，请重新打开任务板")
        if body.get("action") == "take":
            signer = db.execute("SELECT nickname FROM profiles WHERE name=?", (name,)).fetchone()
            return {"nickname": signer[0] if signer else name}
        return {}
    if role != "admin":
        raise Problem(403, "需要管理员权限")
    if path == "/api/admin" and body is None:
        return {"users": [dict(r) for r in db.execute("SELECT name,role FROM users ORDER BY name")],
                "quests": [dict(r) for r in db.execute("SELECT id,name,capacity FROM quests ORDER BY id DESC")],
                "progress": [dict(r) for r in db.execute("""SELECT p.*, s.id AS submission, s.note FROM progress p
                    LEFT JOIN submissions s ON s.quest=p.quest AND s.name=p.name ORDER BY p.updated DESC""")]}
    if body is None and path.startswith("/api/submission/"):
        record = db.execute("SELECT mime,image FROM submissions WHERE id=?", (path.rsplit("/",1)[-1],)).fetchone()
        if not record:
            raise Problem(404, "找不到交付图片")
        return {"image": "data:" + record["mime"] + ";base64," + base64.b64encode(record["image"]).decode("ascii")}
    if path in ("/api/publish", "/api/capacity") and body is not None:
        capacity = body.get("capacity", 1) if path == "/api/publish" else body.get("capacity")
        if type(capacity) is not int or not 1 <= capacity <= 9007199254740991:
            raise Problem(400, "领取人数上限必须是正整数")
        if path == "/api/capacity":
            quest = body.get("id")
            if type(quest) is not int or not db.execute("SELECT 1 FROM quests WHERE id=?", (quest,)).fetchone():
                raise Problem(404, "任务不存在")
            if capacity < db.execute("SELECT COUNT(*) FROM progress WHERE quest=?", (quest,)).fetchone()[0]:
                raise Problem(409, "上限不能低于已领取人数")
            db.execute("UPDATE quests SET capacity=? WHERE id=?", (capacity,quest))
            return {}
        mark, coins = body.get("mark"), body.get("coins")
        if mark not in list("视机控宣硬") or type(coins) is not int or not 0 <= coins <= 100000:
            raise Problem(400, "请选择分类，报酬范围为 0 到 100000")
        db.execute("INSERT INTO quests(name,detail,mark,coins,capacity) VALUES(?,?,?,?,?)",
                   (field(body,"name",80),field(body,"detail",1200),mark,coins,capacity))
        return {}
    if path in ("/api/create-user", "/api/role") and body is not None:
        target, new_role = field(body,"name",48), body.get("role")
        if new_role not in ROLES:
            raise Problem(400, "无效权限")
        if path == "/api/create-user":
            password = field(body,"password",256,trim=False)
            if len(password)<8:
                raise Problem(400, "密码至少需要 8 个字符")
            new_user(db,target,password,new_role)
        else:
            admins = [r[0] for r in db.execute("SELECT name FROM users WHERE role='admin'")]
            if admins == [target] and new_role != "admin":
                raise Problem(409, "请先设置另一位管理员")
            if not db.execute("UPDATE users SET role=? WHERE name=?", (new_role,target)).rowcount:
                raise Problem(404, "账号不存在")
        return {}
    raise Problem(404, "未找到操作")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--data", type=Path, default=ROOT / ".tavern-data")
    args = parser.parse_args()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    server.database = initialize(args.data)
    server.files = {ROOT / f for f in ("index.html","tavern.js","tavern.css","admin.html","admin.js","guild.js","rewards.html","rewards.js","profile.html","profile.js")}
    server.files.update(f.resolve() for f in (ROOT / "assets").iterdir() if f.is_file() and not f.is_symlink())
    print(f"http://127.0.0.1:{server.server_port}   |   admin-login.txt: {args.data.resolve()}", flush=True)
    threading.Thread(target=rewards.notify_loop, args=(server.database,), daemon=True).start()
    server.serve_forever()
