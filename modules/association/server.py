"""Local guild account and quest service. Run with python server.py."""
import argparse
import base64
import binascii
import hashlib
import hmac
import json
import mimetypes
if __package__:
    from . import guild_identity, registration, rewards
else:
    import guild_identity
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
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parent
VIEWER_ASSETS = {"/static/image-viewer.js", "/static/image-viewer.css"}
ROLES = ("member", "reader")


class Problem(Exception):
    def __init__(self, status, message):
        self.status = status
        super().__init__(message)


def password_hash(password, salt):
    return hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1).hex()


def external_role(role):
    # Legacy external admin rows never confer internal privileges.
    return "reader" if role == "reader" else "member"


def new_user(db, name, password, role, *, email="", real_name="", student_id="", nickname=None):
    if role not in ROLES:
        raise Problem(400, "外部账号只能是成员或只读")
    salt = secrets.token_hex(16)
    now = int(time.time())
    clean_email = (email or "").strip().lower() or None
    clean_real = (real_name or "").strip()
    clean_student = (student_id or "").strip()
    try:
        db.execute(
            """INSERT INTO users(name,salt,hash,role,email,real_name,student_id,is_banned,banned_reason,banned_at,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?,0,'',NULL,?,?)""",
            (name, salt, password_hash(password, salt), role, clean_email, clean_real, clean_student, now, now),
        )
    except sqlite3.IntegrityError:
        raise Problem(409, "账号或邮箱已存在")
    if nickname is not None:
        db.execute(
            "INSERT OR IGNORE INTO profiles(name,nickname,real_name,student_id,bio) VALUES(?,?,?,?,'')",
            (name, nickname, clean_real, clean_student),
        )


def validate_username(raw):
    return registration.validate_username(raw, Problem)


def find_user_by_identifier(db, identifier):
    if not isinstance(identifier, str):
        return None
    ident = identifier.strip()
    if not ident:
        return None
    row = db.execute("SELECT * FROM users WHERE name=?", (ident,)).fetchone()
    if row:
        return row
    if "@" in ident:
        return db.execute("SELECT * FROM users WHERE lower(email)=lower(?)", (ident,)).fetchone()
    return None


def user_revision(file_id, revision):
    # Bind the version to the immutable file; a reused login also starts at 0.
    return f"{file_id}/{revision}"


def external_user(db, file_id):
    if type(file_id) is not int or not 0 < file_id < 2**63:
        raise Problem(404, "外部账号不存在")
    row = db.execute("""SELECT f.id, u.name, u.role, u.email, u.revision
                       FROM guild_files f JOIN users u ON u.name=f.username
                       WHERE f.id=? AND u.name NOT IN (SELECT owner FROM manager_identities)
                         AND u.name NOT IN (SELECT owner FROM guild_promotions)""", (file_id,)).fetchone()
    if not row:
        raise Problem(404, "外部账号不存在")
    return row


def checked_external_user(db, file_id, body):
    row = external_user(db, file_id)
    if body.get("revision") != user_revision(row["id"], row["revision"]):
        raise Problem(409, "外部账号已变化，请刷新后重新核对")
    return row


def check_quest_revision(row, body):
    revision = body.get("revision")
    if type(revision) is not int or revision != row["revision"]:
        raise Problem(409, "委托已变化，请刷新后重新核对")


def record_quest_history(db, quest_id, action, actor_id, actor_name, summary, before_obj=None, after_obj=None):
    db.execute(
        """INSERT INTO quest_history(quest_id,action,actor_id,actor_name,summary,before_json,after_json,created_at)
           VALUES(?,?,?,?,?,?,?,?)""",
        (
            quest_id,
            action,
            actor_id,
            actor_name or "",
            summary or "",
            json.dumps(before_obj or {}, ensure_ascii=False),
            json.dumps(after_obj or {}, ensure_ascii=False),
            int(time.time()),
        ),
    )


def record_audit(db, category, action, target, actor_id, actor_name, details=None):
    db.execute(
        """INSERT INTO guild_audit_logs(category,action,target,actor_id,actor_name,details_json,created_at)
           VALUES(?,?,?,?,?,?,?)""",
        (
            category,
            action,
            str(target or ""),
            actor_id,
            actor_name or "",
            json.dumps(details or {}, ensure_ascii=False),
            int(time.time()),
        ),
    )


def _create_schema(db):
    db.executescript("""
            CREATE TABLE IF NOT EXISTS users(
                name TEXT PRIMARY KEY,
                salt TEXT NOT NULL,
                hash TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'member',
                email TEXT,
                real_name TEXT NOT NULL DEFAULT '',
                student_id TEXT NOT NULL DEFAULT '',
                is_banned INTEGER NOT NULL DEFAULT 0,
                banned_reason TEXT NOT NULL DEFAULT '',
                banned_at INTEGER,
                created_at INTEGER NOT NULL DEFAULT 0,
                updated_at INTEGER NOT NULL DEFAULT 0
            );
            CREATE UNIQUE INDEX IF NOT EXISTS idx_users_email_lower
                ON users(lower(email)) WHERE email IS NOT NULL AND email != '';
            CREATE TABLE IF NOT EXISTS profiles(
                name TEXT PRIMARY KEY,
                nickname TEXT NOT NULL DEFAULT '',
                real_name TEXT NOT NULL DEFAULT '',
                student_id TEXT NOT NULL DEFAULT '',
                bio TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS sessions(
                token TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                expires INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS quests(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                detail TEXT NOT NULL,
                mark TEXT NOT NULL,
                coins INTEGER NOT NULL DEFAULT 0,
                capacity INTEGER NOT NULL DEFAULT 1 CHECK(capacity >= 1),
                status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active', 'withdrawn')),
                created_by_id INTEGER,
                created_by_name TEXT NOT NULL DEFAULT '',
                created_at INTEGER NOT NULL DEFAULT 0,
                updated_by_id INTEGER,
                updated_by_name TEXT NOT NULL DEFAULT '',
                updated_at INTEGER NOT NULL DEFAULT 0,
                withdrawn_by_id INTEGER,
                withdrawn_by_name TEXT NOT NULL DEFAULT '',
                withdrawn_at INTEGER,
                withdrawn_reason TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS progress(
                name TEXT NOT NULL,
                quest INTEGER NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('taken', 'submitted', 'done')),
                updated INTEGER NOT NULL,
                PRIMARY KEY(name, quest)
            );
            CREATE TABLE IF NOT EXISTS submissions(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                quest INTEGER NOT NULL,
                note TEXT NOT NULL,
                mime TEXT NOT NULL,
                image BLOB NOT NULL,
                submitted_at INTEGER NOT NULL DEFAULT 0,
                review_status TEXT NOT NULL DEFAULT 'pending' CHECK(review_status IN ('pending', 'approved', 'rejected')),
                review_note TEXT NOT NULL DEFAULT '',
                reviewed_by_id INTEGER,
                reviewed_by_name TEXT NOT NULL DEFAULT '',
                reviewed_at INTEGER,
                UNIQUE(name, quest)
            );
            CREATE TABLE IF NOT EXISTS announcements(
                id INTEGER PRIMARY KEY, title TEXT NOT NULL, content TEXT NOT NULL,
                published INTEGER NOT NULL, withdrawn INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS quest_history(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                quest_id INTEGER NOT NULL,
                action TEXT NOT NULL,
                actor_id INTEGER,
                actor_name TEXT NOT NULL,
                summary TEXT NOT NULL DEFAULT '',
                before_json TEXT NOT NULL DEFAULT '{}',
                after_json TEXT NOT NULL DEFAULT '{}',
                created_at INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_quest_history_quest ON quest_history(quest_id, id DESC);
            CREATE TABLE IF NOT EXISTS guild_audit_logs(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                category TEXT NOT NULL,
                action TEXT NOT NULL,
                target TEXT NOT NULL DEFAULT '',
                actor_id INTEGER,
                actor_name TEXT NOT NULL,
                details_json TEXT NOT NULL DEFAULT '{}',
                created_at INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_guild_audit_logs_created ON guild_audit_logs(id DESC);
            CREATE INDEX IF NOT EXISTS idx_guild_audit_logs_target ON guild_audit_logs(category,target,id DESC);
    """)
    rewards.initialize(db)
    registration.initialize(db)


def initialize(directory):
    directory.mkdir(parents=True, exist_ok=True)
    database = directory / "guild.sqlite3"
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("PRAGMA foreign_keys=ON")
        _create_schema(db)
        db.commit()
        db.execute("BEGIN IMMEDIATE")
        for table in ("announcements", "users", "quests", "submissions"):
            if not any(col[1] == "revision" for col in db.execute(f"PRAGMA table_info({table})")):
                db.execute(f"ALTER TABLE {table} ADD COLUMN revision INTEGER NOT NULL DEFAULT 0")
        if not any(col[1] == "email_verified" for col in db.execute("PRAGMA table_info(users)")):
            db.execute("ALTER TABLE users ADD COLUMN email_verified INTEGER NOT NULL DEFAULT 0")
        guild_identity.initialize_registry(db)
        if not guild_identity.has_stable_ownership(db):
            # Historical approval evidence refers to the legacy owner spelling.
            rewards.migrate_settled_coins(db)
            guild_identity.migrate_ownership(db)
        # These rows are written by both the guild hub and the tavern (including
        # profile, email and password changes). Multiple writes may share a second.
        for table in ("users", "quests", "submissions"):
            db.execute(f"""CREATE TRIGGER IF NOT EXISTS guild_{table}_revision
                AFTER UPDATE ON {table} WHEN NEW.revision = OLD.revision BEGIN
                    UPDATE {table} SET revision=revision+1 WHERE rowid=NEW.rowid;
                END""")
        # Management is granted to internal member IDs only. Preserve external history.
        db.execute("UPDATE users SET role='member' WHERE role='admin'")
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
        url = urlsplit(self.path)
        path = url.path
        if path.startswith("/api/"):
            raw_photo = path.startswith("/api/rewards/photo/") and parse_qs(url.query).get("raw") == ["1"]
            return self.api(path, None, raw_photo=raw_photo)
        if path in VIEWER_ASSETS:
            file = ROOT.parent.parent / path[1:]
            return self.send(200, file.read_bytes(), mimetypes.guess_type(file.name)[0])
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

    def api(self, path, body, *, raw_photo=False):
        self.cookie = None
        try:
            if path in ("/api/register/code", "/api/password-reset/code") and body is not None:
                result = registration.send_code(self.server.database, body, Problem, reset=path.startswith("/api/password-reset"))
            elif path == "/api/profile/email/code" and body is not None:
                cookies = SimpleCookie()
                cookies.load(self.headers.get("Cookie", ""))
                token = cookies["guild"].value if "guild" in cookies else ""
                with closing(sqlite3.connect(self.server.database)) as db:
                    db.row_factory = sqlite3.Row
                    user = db.execute(
                        """SELECT u.name, u.is_banned FROM sessions s JOIN users u ON u.name=s.name
                           WHERE s.token=? AND s.expires>?""",
                        (token, int(time.time())),
                    ).fetchone()
                if not user or user["is_banned"]:
                    raise Problem(401, "请先登录")
                result = registration.send_email_change_code(self.server.database, user["name"], body.get("email"), Problem)
            else:
                with closing(sqlite3.connect(self.server.database)) as db, db:
                    db.row_factory = sqlite3.Row
                    db.execute("PRAGMA foreign_keys=ON")
                    db.execute("BEGIN IMMEDIATE" if body is not None else "BEGIN")
                    result = self.dispatch(db, path, body, raw_photo=raw_photo)
                if isinstance(result, Problem):
                    raise result
                if raw_photo:
                    mime, data = result
                    return self.send(200, data, mime)
            status = 200
        except Problem as exc:
            status, result = exc.status, {"error": str(exc)}
        self.send(status, json.dumps(result, ensure_ascii=False).encode(), "application/json; charset=utf-8", self.cookie)

    def dispatch(self, db, path, body, *, raw_photo=False):
        if path == "/api/register" and body is not None:
            return registration.register(db, body, Problem, new_user)
        if path == "/api/password-reset" and body is not None:
            return registration.reset_password(db, body, Problem, password_hash)
        cookies = SimpleCookie()
        cookies.load(self.headers.get("Cookie", ""))
        token = cookies["guild"].value if "guild" in cookies else ""
        now = int(time.time())
        if path == "/api/login" and body is not None:
            identifier = field(body, "name", 254)
            password = field(body, "password", 256, trim=False)
            user = find_user_by_identifier(db, identifier)
            if not user or not hmac.compare_digest(user["hash"], password_hash(password, user["salt"])):
                raise Problem(401, "账号或密码有误")
            if user["is_banned"]:
                reason = f"（原因：{user['banned_reason']}）" if user["banned_reason"] else ""
                raise Problem(403, f"该账号已被暂时封禁{reason}")
            name = user["name"]
            db.execute("DELETE FROM sessions WHERE expires<=? OR token=?", (now, token))
            token = secrets.token_urlsafe(32)
            db.execute("INSERT INTO sessions VALUES(?,?,?)", (token, name, now + 86400))
            self.cookie = f"guild={token}; Path=/; HttpOnly; SameSite=Strict"
            return {"name": name, "role": external_role(user["role"])}
        user = db.execute("""SELECT u.name, u.role, u.is_banned FROM sessions s JOIN users u ON u.name=s.name
                             WHERE s.token=? AND s.expires>?""", (token, now)).fetchone()
        if not user or user["is_banned"]:
            raise Problem(401, "请先登录")
        name, role = user["name"], user["role"]
        if raw_photo:
            return rewards.photo(db, path.rsplit("/", 1)[1], Problem)
        if body is not None and path == "/api/logout":
            db.execute("DELETE FROM sessions WHERE token=?", (token,))
            self.cookie = "guild=; Max-Age=0; Path=/; HttpOnly; SameSite=Strict"
            return {}
        return member_action(db, path, body, name, role)


def member_action(db, path, body, name, role, *, actor_id=None, actor_display=None, review_rewards=False):
    now = int(time.time())
    if actor_id is None:
        role = external_role(role)
    actor_label = actor_display or name
    file_id = guild_identity.file_id(db, name)
    if file_id is None:
        raise Problem(401, "协会档案已变化，请重新登录")
    if path == "/api/announcements" and body is None:
        return {"items": [dict(row) for row in db.execute(
            "SELECT id,title,content,published FROM announcements WHERE withdrawn=0 ORDER BY published DESC,id DESC"
        )]}
    if path == "/api/admin/announcements":
        if role != "admin":
            raise Problem(403, "需要管理员权限")
        if body is None:
            return {"items": [dict(row) for row in db.execute(
                "SELECT * FROM announcements ORDER BY published DESC,id DESC"
            )]}
        action = body.get("action")
        if action in ("publish", "edit"):
            title, content = field(body, "title", 80), field(body, "content", 4000)
        if action == "publish":
            notice_id = db.execute("INSERT INTO announcements(title,content,published) VALUES(?,?,?)",
                                   (title, content, now)).lastrowid
            details = {"title": title}
        else:
            notice_id = body.get("id")
            if action not in ("edit", "withdraw", "restore") or type(notice_id) is not int or not 0 < notice_id < 2**63:
                raise Problem(400, "公告操作无效")
            previous = db.execute("SELECT title,content,withdrawn,revision FROM announcements WHERE id=?", (notice_id,)).fetchone()
            revision = body.get("revision")
            if (not previous or type(revision) is not int or previous["revision"] != revision
                    or bool(previous["withdrawn"]) != (action == "restore")):
                raise Problem(409, "请重新核对最新公告及发布状态后再操作")
            details = {"title": previous["title"]}
            if action == "edit":
                db.execute("UPDATE announcements SET title=?,content=?,revision=revision+1 WHERE id=?", (title, content, notice_id))
                details.update(previous_title=previous["title"], title=title, content_changed=previous["content"] != content)
            else:
                db.execute("UPDATE announcements SET withdrawn=?,revision=revision+1 WHERE id=?", (int(action == "withdraw"), notice_id))
        record_audit(db, "announcements", action, f"#{notice_id}", actor_id, actor_label, details)
        return {}
    if path == "/api/profile":
        if body is not None:
            nickname = field(body, "nickname", 48)
            real_name = registration.validate_real_name(body.get("real_name"), Problem)
            student_id = registration.validate_student_id(body.get("student_id"), Problem)
            bio = body.get("bio")
            if not isinstance(bio, str) or len(bio) > 300:
                raise Problem(400, "简介最多 300 字")
            db.execute(
                """INSERT INTO profiles(name,nickname,real_name,student_id,bio) VALUES(?,?,?,?,?)
                   ON CONFLICT(name) DO UPDATE SET
                   nickname=excluded.nickname, real_name=excluded.real_name,
                   student_id=excluded.student_id, bio=excluded.bio""",
                (name, nickname, real_name, student_id, bio.strip()),
            )
            db.execute(
                "UPDATE users SET real_name=?, student_id=?, updated_at=? WHERE name=?",
                (real_name, student_id, now, name),
            )
        profile = db.execute("SELECT nickname,real_name,student_id,bio FROM profiles WHERE name=?", (name,)).fetchone()
        user_row = db.execute("SELECT COALESCE(email,'') AS email, email_verified, real_name, student_id FROM users WHERE name=?", (name,)).fetchone()
        result = {
            "nickname": (profile["nickname"] if profile and profile["nickname"] else name),
            "real_name": (profile["real_name"] if profile and profile["real_name"] else (user_row["real_name"] if user_row else "")),
            "student_id": (profile["student_id"] if profile and profile["student_id"] else (user_row["student_id"] if user_row else "")),
            "bio": (profile["bio"] if profile else ""),
            "email": (user_row["email"] if user_row else ""),
            "email_verified": bool(user_row and user_row["email_verified"]),
        }
        result.update(name=name, role=role, balance=rewards.balance(db, file_id))
        result["tasks"] = [dict(r) for r in db.execute("""
            SELECT q.name, q.mark, COALESCE(p.awarded_coins,q.coins) AS coins, p.status, p.updated,
                   COALESCE(s.review_status,'') AS review_status,
                   COALESCE(s.review_note,'') AS review_note
            FROM progress p
            JOIN quests q ON q.id=p.quest
            LEFT JOIN submissions s ON s.quest=p.quest AND s.file_id=p.file_id
            WHERE p.file_id=?
            ORDER BY p.updated DESC, q.id DESC""", (file_id,))]
        result["orders"] = [dict(r) for r in db.execute("""SELECT r.title,d.cost,d.created,d.status,d.cancel_reason FROM redemptions d
            JOIN rewards r ON r.id=d.reward WHERE d.file_id=? ORDER BY d.id DESC""", (file_id,))]
        return result
    if path == "/api/profile/email/confirm" and body is not None:
        return registration.confirm_email_change(db, name, body.get("email"), body.get("code"), Problem, audit_fn=record_audit)
    if path.startswith("/api/rewards"):
        return rewards.dispatch(db,path,body,file_id,role,field,read_image,Problem,review_required=review_rewards)
    if body is None and path == "/api/me":
        return {"name": name, "role": role}
    if body is None and path == "/api/quests":
        return {"role": role, "quests": [dict(r) for r in db.execute("""
            SELECT q.id, q.name, q.detail, q.mark, COALESCE(p.awarded_coins,q.coins) AS coins, q.capacity,
                   q.status AS quest_status,
                   (SELECT COUNT(*) FROM progress WHERE quest=q.id) AS claimed,
                   p.status AS status,
                   COALESCE(s.review_status,'') AS review_status,
                   COALESCE(s.review_note,'') AS review_note
            FROM quests q
            LEFT JOIN progress p ON p.quest=q.id AND p.file_id=?
            LEFT JOIN submissions s ON s.quest=q.id AND s.file_id=?
            WHERE q.status='active'
            ORDER BY q.id DESC""", (file_id, file_id))]}
    if path == "/api/action" and body is not None:
        if role == "reader":
            raise Problem(403, "只读账号无法领取或交付任务")
        q = body.get("id")
        quest = db.execute("SELECT status FROM quests WHERE id=?", (q,)).fetchone() if type(q) is int else None
        if not quest:
            raise Problem(404, "任务不存在")
        if quest["status"] != "active":
            raise Problem(409, "该任务已撤回")
        if body.get("action") == "take":
            full = db.execute("""SELECT capacity <= (SELECT COUNT(*) FROM progress WHERE quest=?)
                                 FROM quests WHERE id=?""", (q,q)).fetchone()[0]
            if full:
                raise Problem(409, "任务名额已满")
            changed = db.execute("INSERT OR IGNORE INTO progress(file_id,quest,status,updated) VALUES(?,?,'taken',?)", (file_id,q,now))
        elif body.get("action") == "deliver":
            note = field(body, "note", 1000)
            mime, data = read_image(body)
            changed = db.execute("UPDATE progress SET status='submitted',updated=? WHERE file_id=? AND quest=? AND status='taken'", (now,file_id,q))
            if changed.rowcount:
                db.execute(
                    """INSERT INTO submissions(file_id,quest,note,mime,image,submitted_at,review_status,review_note,reviewed_by_id,reviewed_by_name,reviewed_at)
                       VALUES(?,?,?,?,?,?,'pending','',NULL,'',NULL)
                       ON CONFLICT(file_id,quest) DO UPDATE SET
                       note=excluded.note, mime=excluded.mime, image=excluded.image,
                       submitted_at=excluded.submitted_at, review_status='pending',
                       review_note='', reviewed_by_id=NULL, reviewed_by_name='', reviewed_at=NULL""",
                    (file_id, q, note, mime, data, now),
                )
        else:
            raise Problem(400, "无效操作")
        if not changed.rowcount:
            raise Problem(409, "任务状态已变化，请重新打开任务板")
        if body.get("action") == "take":
            signer = db.execute("SELECT nickname FROM profiles WHERE name=?", (name,)).fetchone()
            return {"nickname": signer[0] if signer else name}
        return {"status": "submitted"}
    if role != "admin":
        raise Problem(403, "需要管理员权限")
    if path == "/api/admin" and body is None:
        return {"users": [dict(r, revision=user_revision(r["file_id"], r["revision"])) for r in db.execute(
                    """SELECT f.id AS file_id, u.name, u.role, u.revision FROM users u
                       JOIN guild_files f ON f.username=u.name
                       WHERE u.name NOT IN (SELECT owner FROM guild_promotions)
                         AND u.name NOT IN (SELECT owner FROM manager_identities) ORDER BY u.name""")],
                "quests": [dict(r) for r in db.execute("SELECT id,name,capacity,revision FROM quests ORDER BY id DESC")],
                "progress": [dict(r) for r in db.execute("""SELECT p.*, f.username AS name, s.id AS submission, s.note
                    FROM progress p JOIN guild_files f ON f.id=p.file_id
                    LEFT JOIN submissions s ON s.quest=p.quest AND s.file_id=p.file_id ORDER BY p.updated DESC""")]}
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
            row = db.execute("SELECT id,name,detail,mark,coins,capacity,status,revision FROM quests WHERE id=?", (quest,)).fetchone() if type(quest) is int else None
            if not row:
                raise Problem(404, "任务不存在")
            check_quest_revision(row, body)
            if capacity < db.execute("SELECT COUNT(*) FROM progress WHERE quest=?", (quest,)).fetchone()[0]:
                raise Problem(409, "上限不能低于已领取人数")
            before_obj = {"name": row["name"], "detail": row["detail"], "mark": row["mark"], "coins": row["coins"], "capacity": row["capacity"]}
            after_obj = dict(before_obj, capacity=capacity)
            db.execute("UPDATE quests SET capacity=?,updated_by_id=?,updated_by_name=?,updated_at=? WHERE id=?",
                       (capacity, actor_id, actor_label, now, quest))
            record_quest_history(db, quest, "edit", actor_id, actor_label, f"调整人数上限 {row['capacity']} → {capacity}", before_obj, after_obj)
            record_audit(db, "quests", "capacity", f"#{quest} {row['name']}", actor_id, actor_label, {"capacity": capacity})
            return {}
        mark, coins = body.get("mark"), body.get("coins")
        if mark not in list("视机控宣硬") or type(coins) is not int or not 0 <= coins <= 100000:
            raise Problem(400, "请选择分类，报酬范围为 0 到 100000")
        q_name = field(body, "name", 80)
        q_detail = field(body, "detail", 1200)
        qid = db.execute(
            """INSERT INTO quests(name,detail,mark,coins,capacity,status,created_by_id,created_by_name,created_at,updated_by_id,updated_by_name,updated_at)
               VALUES(?,?,?,?,?,'active',?,?,?,?,?,?)""",
            (q_name, q_detail, mark, coins, capacity, actor_id, actor_label, now, actor_id, actor_label, now),
        ).lastrowid
        after_obj = {"name": q_name, "detail": q_detail, "mark": mark, "coins": coins, "capacity": capacity, "status": "active"}
        record_quest_history(db, qid, "publish", actor_id, actor_label, f"发布任务「{q_name}」", {}, after_obj)
        record_audit(db, "quests", "publish", f"#{qid} {q_name}", actor_id, actor_label, after_obj)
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
            row = checked_external_user(db, body.get("file_id"), body)
            if row["name"] != target:
                raise Problem(409, "外部账号已变化，请刷新后重新核对")
            db.execute("UPDATE users SET role=? WHERE name=?", (new_role,target))
        return {}
    raise Problem(404, "未找到操作")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--data", type=Path, default=ROOT / ".tavern-data")
    args = parser.parse_args()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    server.database = initialize(args.data)
    server.files = {ROOT / f for f in ("index.html","tavern.js","tavern.css","guild.js","rewards.html","rewards.js","profile.html","profile.js")}
    server.files.update(f.resolve() for f in (ROOT / "assets").iterdir() if f.is_file() and not f.is_symlink())
    print(f"http://127.0.0.1:{server.server_port}", flush=True)
    threading.Thread(target=rewards.notify_loop, args=(server.database,), daemon=True).start()
    server.serve_forever()
