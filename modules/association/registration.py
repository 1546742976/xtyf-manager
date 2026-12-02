"""Email verification for self-service member registration."""
import hashlib
import hmac
import re
import secrets
import smtplib
import sqlite3
import time
import unicodedata
from contextlib import closing
from email.headerregistry import Address
from email.message import EmailMessage

if __package__:
    from .rewards import send_mail
else:
    from rewards import send_mail


def initialize(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS registered_members(
            student TEXT PRIMARY KEY, real_name TEXT NOT NULL, email TEXT NOT NULL UNIQUE
        );
        CREATE TABLE IF NOT EXISTS registration_settings(id INTEGER PRIMARY KEY, secret BLOB NOT NULL);
        CREATE TABLE IF NOT EXISTS registration_codes(
            email TEXT PRIMARY KEY, student TEXT NOT NULL, digest BLOB NOT NULL,
            expires INTEGER NOT NULL, attempts INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS password_reset_codes(
            email TEXT PRIMARY KEY, student TEXT NOT NULL, digest BLOB NOT NULL,
            expires INTEGER NOT NULL, attempts INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS registration_sends(
            token TEXT PRIMARY KEY, email TEXT NOT NULL, created INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS registration_sends_email ON registration_sends(email, created);
    """)
    db.execute("INSERT OR IGNORE INTO registration_settings VALUES(1,?)", (secrets.token_bytes(32),))


def student_number(body, problem):
    student = body.get("student")
    if not isinstance(student, str) or not re.fullmatch(r"[0-9]{9}", student):
        raise problem(400, "学号必须是 9 位数字")
    return student


def identity(body, problem):
    student = student_number(body, problem)
    raw_email = body.get("email")
    if not isinstance(raw_email, str):
        raise problem(400, "请输入有效的邮箱地址")
    email = raw_email.strip().lower()
    try:
        if len(email) > 254 or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email, re.ASCII):
            raise ValueError
        if Address(addr_spec=email).addr_spec != email:
            raise ValueError
    except (ValueError, UnicodeError):
        raise problem(400, "请输入有效的邮箱地址") from None
    return student, email


def check_available(db, student, email, problem):
    if db.execute("SELECT 1 FROM users WHERE name=?", (student,)).fetchone():
        raise problem(409, "该学号已注册")
    if db.execute("SELECT 1 FROM registered_members WHERE email=?", (email,)).fetchone():
        raise problem(409, "该邮箱已注册")


def digest(db, table, email, student, code):
    secret = db.execute("SELECT secret FROM registration_settings WHERE id=1").fetchone()[0]
    purpose = "password-reset\n" if table == "password_reset_codes" else ""
    return hmac.new(secret, f"{purpose}{email}\n{student}\n{code}".encode(), hashlib.sha256).digest()


def bound_email(db, student):
    record = db.execute("""SELECT m.email FROM registered_members m
        JOIN users u ON u.name=m.student WHERE m.student=?""", (student,)).fetchone()
    return record[0] if record else None


def send_code(database, body, problem, *, reset=False):
    table = "password_reset_codes" if reset else "registration_codes"
    student, email = (student_number(body, problem), None) if reset else identity(body, problem)
    now = int(time.time())
    token = secrets.token_hex(16)
    code = f"{secrets.randbelow(1000000):06d}"
    with closing(sqlite3.connect(database)) as db:
        db.row_factory = sqlite3.Row
        with db:
            db.execute("BEGIN IMMEDIATE")
            config = db.execute("SELECT * FROM mail_config WHERE id=1").fetchone()
            if not config:
                raise problem(503, "邮箱验证服务尚未配置，请联系管理员")
            if reset:
                email = bound_email(db, student)
                if not email:
                    return {}
            else:
                check_available(db, student, email, problem)
            db.execute("DELETE FROM registration_sends WHERE created<=?", (now - 3600,))
            db.execute(f"DELETE FROM {table} WHERE expires<=?", (now,))
            count, latest = db.execute("SELECT COUNT(*),MAX(created) FROM registration_sends WHERE email=?", (email,)).fetchone()
            if count >= 5:
                if reset:
                    return {}
                raise problem(429, "该邮箱发送次数已达上限，请稍后再试")
            if latest is not None and latest > now - 60:
                if reset:
                    return {}
                raise problem(429, "请等待 60 秒后再发送验证码")
            previous = db.execute(f"SELECT student,digest FROM {table} WHERE email=?", (email,)).fetchone()
            if previous and hmac.compare_digest(previous["digest"], digest(db, table, email, previous["student"], code)):
                code = f"{(int(code) + 1 + secrets.randbelow(999999)) % 1000000:06d}"
            db.execute("INSERT INTO registration_sends VALUES(?,?,?)", (token, email, now))

        message = EmailMessage()
        message["From"], message["To"] = config["sender"], email
        action = "密码重置" if reset else "注册"
        message["Subject"] = f"巡天御风冒险家协会 · {action}验证码"
        message.set_content(f"你的{action}验证码是 {code}，10 分钟内有效。")
        try:
            send_mail(config, message)
        except (OSError, smtplib.SMTPException, ValueError) as exc:
            if reset:
                return {}
            raise problem(503, "验证码发送失败，请等待 60 秒后重试") from exc

        with db:
            db.execute("BEGIN IMMEDIATE")
            if reset:
                if bound_email(db, student) != email:
                    return {}
            else:
                check_available(db, student, email, problem)
            latest_token = db.execute(
                "SELECT token FROM registration_sends WHERE email=? ORDER BY created DESC LIMIT 1", (email,)
            ).fetchone()
            if not latest_token or latest_token[0] != token:
                if reset:
                    return {}
                raise problem(409, "已有更新的验证码请求，请使用最新邮件")
            db.execute(f"""INSERT INTO {table}(email,student,digest,expires) VALUES(?,?,?,?)
                ON CONFLICT(email) DO UPDATE SET student=excluded.student,digest=excluded.digest,
                expires=excluded.expires,attempts=0""",
                       (email, student, digest(db, table, email, student, code), int(time.time()) + 600))
    return {}


def register(db, body, problem, new_user):
    student, email = identity(body, problem)
    nickname, real_name, password, code = (body.get(key) for key in ("nickname", "real_name", "password", "code"))
    if not isinstance(nickname, str) or not re.fullmatch(r"[a-z]{1,48}", nickname):
        raise problem(400, "昵称须为小写英文姓名缩写")
    if not isinstance(real_name, str) or not 1 <= len(real_name) <= 48 or not all(
        char == "〇" or unicodedata.name(char, "").startswith(
            ("CJK UNIFIED IDEOGRAPH-", "CJK COMPATIBILITY IDEOGRAPH-")
        )
        for char in real_name
    ):
        raise problem(400, "姓名须填写汉字")
    validate_password(password, problem)
    check_available(db, student, email, problem)
    failure = verify_code(db, "registration_codes", email, student, code, problem)
    if failure:
        return failure
    new_user(db, student, password, "member")
    db.execute("INSERT INTO profiles VALUES(?,?,'')", (student, nickname))
    db.execute("INSERT INTO registered_members VALUES(?,?,?)", (student, real_name, email))
    return {"name": student}


def validate_password(password, problem):
    if not isinstance(password, str) or not re.fullmatch(r"[A-Za-z0-9]{8,256}", password):
        raise problem(400, "密码须为至少 8 位的英文字母或数字")


def verify_code(db, table, email, student, code, problem):
    if not isinstance(code, str) or not re.fullmatch(r"[0-9]{6}", code):
        raise problem(400, "验证码须为 6 位数字")
    record = db.execute(f"SELECT * FROM {table} WHERE email=?", (email,)).fetchone()
    if not record or record["expires"] <= int(time.time()) or record["student"] != student:
        raise problem(400, "请先获取有效验证码")
    if record["attempts"] >= 5:
        raise problem(429, "验证码尝试次数已达上限，请重新发送")
    if not hmac.compare_digest(record["digest"], digest(db, table, email, student, code)):
        db.execute(f"UPDATE {table} SET attempts=attempts+1 WHERE email=?", (email,))
        return problem(400, "验证码错误")
    db.execute(f"DELETE FROM {table} WHERE email=?", (email,))


def reset_password(db, body, problem, password_hash):
    student = student_number(body, problem)
    password = body.get("password")
    validate_password(password, problem)
    failure = verify_code(db, "password_reset_codes", bound_email(db, student), student, body.get("code"), problem)
    if failure:
        return failure
    salt = secrets.token_hex(16)
    db.execute("UPDATE users SET salt=?,hash=? WHERE name=?", (salt, password_hash(password, salt), student))
    db.execute("DELETE FROM sessions WHERE name=?", (student,))
    return {"name": student}
