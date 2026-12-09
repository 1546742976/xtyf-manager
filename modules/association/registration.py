"""Email verification for self-service member registration."""
import hashlib
import hmac
import re
import secrets
import smtplib
import sqlite3
import time
from contextlib import closing
from email.headerregistry import Address
from email.message import EmailMessage

if __package__:
    from . import rewards
    from .rewards import send_mail
else:
    import rewards
    from rewards import send_mail


def initialize(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS registration_settings(id INTEGER PRIMARY KEY, secret BLOB NOT NULL);
        CREATE TABLE IF NOT EXISTS registration_codes(
            email TEXT PRIMARY KEY,
            username TEXT NOT NULL,
            digest BLOB NOT NULL,
            expires INTEGER NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS password_reset_codes(
            email TEXT PRIMARY KEY,
            username TEXT NOT NULL,
            digest BLOB NOT NULL,
            expires INTEGER NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS email_change_codes(
            email TEXT PRIMARY KEY,
            username TEXT NOT NULL,
            digest BLOB NOT NULL,
            expires INTEGER NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS registration_sends(
            token TEXT PRIMARY KEY,
            email TEXT NOT NULL,
            created INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS registration_sends_email ON registration_sends(email, created);
    """)
    db.execute("INSERT OR IGNORE INTO registration_settings VALUES(1,?)", (secrets.token_bytes(32),))


def validate_real_name(raw, problem):
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise problem(400, "姓名格式不正确")
    value = raw.strip()
    if len(value) > 48:
        raise problem(400, "姓名最多 48 个字符")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise problem(400, "姓名不能包含控制字符")
    return value


def validate_student_id(raw, problem):
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise problem(400, "学号格式不正确")
    value = raw.strip()
    if len(value) > 32:
        raise problem(400, "学号最多 32 个字符")
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise problem(400, "学号不能包含空格或控制字符")
    return value


def validate_username(raw, problem):
    if not isinstance(raw, str):
        raise problem(400, "请输入用户名")
    value = raw.strip()
    if not 2 <= len(value) <= 48:
        raise problem(400, "用户名长度须为 2 至 48 个字符")
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise problem(400, "用户名不能包含空格或控制字符")
    if "@" in value:
        raise problem(400, "用户名不能包含 @ 符号")
    if value.lower().startswith("manager#"):
        raise problem(400, "该用户名为系统保留前缀")
    return value


def account_username(body, problem):
    raw = body.get("username") if body.get("username") is not None else body.get("student")
    return validate_username(raw, problem)


def normalize_email(raw_email, problem):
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
    return email


def identity(body, problem):
    return account_username(body, problem), normalize_email(body.get("email"), problem)


def check_available(db, username, email, problem):
    if db.execute("SELECT 1 FROM users WHERE name=?", (username,)).fetchone():
        raise problem(409, "该用户名已注册")
    if db.execute("SELECT 1 FROM users WHERE lower(email)=lower(?)", (email,)).fetchone():
        raise problem(409, "该邮箱已注册")


def digest(db, table, email, username, code):
    secret = db.execute("SELECT secret FROM registration_settings WHERE id=1").fetchone()[0]
    if table == "password_reset_codes":
        purpose = "password-reset\n"
    elif table == "email_change_codes":
        purpose = "email-change\n"
    else:
        purpose = ""
    return hmac.new(secret, f"{purpose}{email}\n{username}\n{code}".encode(), hashlib.sha256).digest()


def bound_user_and_email(db, identifier):
    if not isinstance(identifier, str):
        return None, None
    ident = identifier.strip()
    if not ident:
        return None, None
    row = db.execute("SELECT name, email FROM users WHERE name=? AND name NOT IN (SELECT owner FROM guild_promotions)", (ident,)).fetchone()
    if row:
        return (row["name"], row["email"]) if row["email"] else (None, None)
    if "@" in ident:
        row = db.execute("SELECT name, email FROM users WHERE lower(email)=lower(?) AND name NOT IN (SELECT owner FROM guild_promotions)", (ident,)).fetchone()
        if row and row["email"]:
            return row["name"], row["email"]
    return None, None


def bound_email(db, identifier):
    return bound_user_and_email(db, identifier)[1]


def send_code(database, body, problem, *, reset=False, manager_settings=None, dev_bypass=False):
    table = "password_reset_codes" if reset else "registration_codes"
    if reset:
        identifier = body.get("account")
        if identifier is None:
            identifier = body.get("username") if body.get("username") is not None else body.get("student")
        if not isinstance(identifier, str) or not 1 <= len(identifier.strip()) <= 254:
            raise problem(400, "请输入用户名或绑定邮箱")
        identifier = identifier.strip()
        email = None
    else:
        username, email = identity(body, problem)
        identifier = username
    now = int(time.time())
    token = secrets.token_hex(16)
    code = f"{secrets.randbelow(1000000):06d}"
    with closing(sqlite3.connect(database)) as db:
        db.row_factory = sqlite3.Row
        with db:
            db.execute("BEGIN IMMEDIATE")
            config = rewards.effective_mail_config(db, manager_settings, dev_bypass=dev_bypass)
            if not config:
                raise problem(503, "邮箱验证服务尚未配置，请先在主系统配置邮件服务或设置协会覆盖配置")
            if reset:
                canonical_name, email = bound_user_and_email(db, identifier)
                if not canonical_name or not email:
                    return {}
            else:
                canonical_name = identifier
                check_available(db, canonical_name, email, problem)
            db.execute("DELETE FROM registration_sends WHERE created<=?", (now - 3600,))
            db.execute(f"DELETE FROM {table} WHERE expires<=?", (now,))
            count, latest = db.execute("SELECT COUNT(*),MAX(created) FROM registration_sends WHERE email=?", (email,)).fetchone()
            if not dev_bypass:
                if count >= 5:
                    if reset:
                        return {}
                    raise problem(429, "该邮箱发送次数已达上限，请稍后再试")
                if latest is not None and latest > now - 60:
                    if reset:
                        return {}
                    raise problem(429, "请等待 60 秒后再发送验证码")
            previous = db.execute(f"SELECT username,digest FROM {table} WHERE email=?", (email,)).fetchone()
            if previous and hmac.compare_digest(previous["digest"], digest(db, table, email, previous["username"], code)):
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
                latest_name, latest_email = bound_user_and_email(db, identifier)
                if latest_email != email or latest_name != canonical_name:
                    return {}
            else:
                check_available(db, canonical_name, email, problem)
            latest_token = db.execute(
                "SELECT token FROM registration_sends WHERE email=? ORDER BY created DESC LIMIT 1", (email,)
            ).fetchone()
            if not latest_token or latest_token[0] != token:
                if reset:
                    return {}
                raise problem(409, "已有更新的验证码请求，请使用最新邮件")
            db.execute(f"""INSERT INTO {table}(email,username,digest,expires) VALUES(?,?,?,?)
                ON CONFLICT(email) DO UPDATE SET username=excluded.username,digest=excluded.digest,
                expires=excluded.expires,attempts=0""",
                       (email, canonical_name, digest(db, table, email, canonical_name, code), int(time.time()) + 600))
    return {"dev_code": code} if dev_bypass else {}


def register(db, body, problem, new_user, *, dev_bypass=False):
    username, email = identity(body, problem)
    raw_nickname = body.get("nickname")
    nickname = raw_nickname.strip() if isinstance(raw_nickname, str) and raw_nickname.strip() else username
    if len(nickname) > 48:
        raise problem(400, "昵称最多 48 个字符")
    real_name = validate_real_name(body.get("real_name"), problem)
    if not real_name:
        raise problem(400, "请输入姓名")
    student_id = validate_student_id(body.get("student_id"), problem)
    if not student_id:
        raise problem(400, "请输入学号")
    password = body.get("password")
    validate_password(password, problem)
    check_available(db, username, email, problem)
    code = body.get("code")
    if not (dev_bypass and (code is None or (isinstance(code, str) and not code.strip()))):
        failure = verify_code(db, "registration_codes", email, username, code, problem)
        if failure:
            return failure
    new_user(db, username, password, "member", email=email, real_name=real_name, student_id=student_id, nickname=nickname)
    return {"name": username}


def validate_password(password, problem):
    if (
        not isinstance(password, str)
        or not 8 <= len(password) <= 256
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in password)
    ):
        raise problem(400, "密码须为 8 至 256 位可见字符")


def verify_code(db, table, email, username, code, problem):
    if not isinstance(code, str) or not re.fullmatch(r"[0-9]{6}", code):
        raise problem(400, "验证码须为 6 位数字")
    record = db.execute(f"SELECT * FROM {table} WHERE email=?", (email,)).fetchone()
    if not record or record["expires"] <= int(time.time()) or record["username"] != username:
        raise problem(400, "请先获取有效验证码")
    if record["attempts"] >= 5:
        raise problem(429, "验证码尝试次数已达上限，请重新发送")
    if not hmac.compare_digest(record["digest"], digest(db, table, email, username, code)):
        db.execute(f"UPDATE {table} SET attempts=attempts+1 WHERE email=?", (email,))
        return problem(400, "验证码错误")
    db.execute(f"DELETE FROM {table} WHERE email=?", (email,))


def reset_password(db, body, problem, password_hash):
    identifier = body.get("account")
    if identifier is None:
        identifier = body.get("username") if body.get("username") is not None else body.get("student")
    if not isinstance(identifier, str) or not 1 <= len(identifier.strip()) <= 254:
        raise problem(400, "请输入用户名或绑定邮箱")
    canonical_name, email = bound_user_and_email(db, identifier.strip())
    password = body.get("password")
    validate_password(password, problem)
    failure = verify_code(db, "password_reset_codes", email, canonical_name, body.get("code"), problem)
    if failure:
        return failure
    salt = secrets.token_hex(16)
    db.execute("UPDATE users SET salt=?,hash=?,updated_at=? WHERE name=?", (salt, password_hash(password, salt), int(time.time()), canonical_name))
    db.execute("DELETE FROM sessions WHERE name=?", (canonical_name,))
    return {"name": canonical_name}


def send_email_change_code(database, username, raw_email, problem, *, manager_settings=None, dev_bypass=False, manager_email_taken=None):
    new_email = normalize_email(raw_email, problem)
    if manager_email_taken and manager_email_taken(new_email):
        raise problem(409, "该邮箱已绑定内部账号")
    now = int(time.time())
    token = secrets.token_hex(16)
    code = f"{secrets.randbelow(1000000):06d}"
    with closing(sqlite3.connect(database)) as db:
        db.row_factory = sqlite3.Row
        with db:
            db.execute("BEGIN IMMEDIATE")
            config = rewards.effective_mail_config(db, manager_settings, dev_bypass=dev_bypass)
            if not config:
                raise problem(503, "邮箱验证服务尚未配置，请先在主系统配置邮件服务或设置协会覆盖配置")
            user = db.execute("SELECT name, email, is_banned FROM users WHERE name=?", (username,)).fetchone()
            if not user or user["is_banned"]:
                raise problem(401, "请先登录")
            if (user["email"] or "").strip().lower() == new_email:
                raise problem(400, "新邮箱与当前绑定邮箱相同")
            existing = db.execute("SELECT name FROM users WHERE lower(email)=lower(?)", (new_email,)).fetchone()
            if existing and existing["name"] != username:
                raise problem(409, "该邮箱已被其他账号绑定")
            db.execute("DELETE FROM registration_sends WHERE created<=?", (now - 3600,))
            db.execute("DELETE FROM email_change_codes WHERE expires<=?", (now,))
            count, latest = db.execute("SELECT COUNT(*),MAX(created) FROM registration_sends WHERE email=?", (new_email,)).fetchone()
            if not dev_bypass:
                if count >= 5:
                    raise problem(429, "该邮箱发送次数已达上限，请稍后再试")
                if latest is not None and latest > now - 60:
                    raise problem(429, "请等待 60 秒后再发送验证码")
            previous = db.execute("SELECT username,digest FROM email_change_codes WHERE email=?", (new_email,)).fetchone()
            if previous and hmac.compare_digest(previous["digest"], digest(db, "email_change_codes", new_email, previous["username"], code)):
                code = f"{(int(code) + 1 + secrets.randbelow(999999)) % 1000000:06d}"
            db.execute("INSERT INTO registration_sends VALUES(?,?,?)", (token, new_email, now))

        message = EmailMessage()
        message["From"], message["To"] = config["sender"], new_email
        message["Subject"] = "巡天御风冒险家协会 · 邮箱换绑验证码"
        message.set_content(f"你的邮箱换绑验证码是 {code}，10 分钟内有效。如非本人操作请忽略本邮件。")
        try:
            send_mail(config, message)
        except (OSError, smtplib.SMTPException, ValueError) as exc:
            raise problem(503, "验证码发送失败，请等待 60 秒后重试") from exc

        with db:
            db.execute("BEGIN IMMEDIATE")
            if manager_email_taken and manager_email_taken(new_email):
                raise problem(409, "该邮箱已绑定内部账号")
            user = db.execute("SELECT name, email, is_banned FROM users WHERE name=?", (username,)).fetchone()
            if not user or user["is_banned"]:
                raise problem(401, "请先登录")
            if (user["email"] or "").strip().lower() == new_email:
                raise problem(400, "新邮箱与当前绑定邮箱相同")
            existing = db.execute("SELECT name FROM users WHERE lower(email)=lower(?)", (new_email,)).fetchone()
            if existing and existing["name"] != username:
                raise problem(409, "该邮箱已被其他账号绑定")
            latest_token = db.execute(
                "SELECT token FROM registration_sends WHERE email=? ORDER BY created DESC LIMIT 1", (new_email,)
            ).fetchone()
            if not latest_token or latest_token[0] != token:
                raise problem(409, "已有更新的验证码请求，请使用最新邮件")
            db.execute(
                """INSERT INTO email_change_codes(email,username,digest,expires) VALUES(?,?,?,?)
                   ON CONFLICT(email) DO UPDATE SET username=excluded.username,digest=excluded.digest,
                   expires=excluded.expires,attempts=0""",
                (new_email, username, digest(db, "email_change_codes", new_email, username, code), int(time.time()) + 600),
            )
    return {"email": new_email, "dev_code": code} if dev_bypass else {"email": new_email}


def confirm_email_change(db, username, raw_email, code, problem, *, dev_bypass=False, manager_email_taken=None, audit_fn=None):
    new_email = normalize_email(raw_email, problem)
    if manager_email_taken and manager_email_taken(new_email):
        raise problem(409, "该邮箱已绑定内部账号")
    user = db.execute("SELECT name, email, is_banned FROM users WHERE name=?", (username,)).fetchone()
    if not user or user["is_banned"]:
        raise problem(401, "请先登录")
    old_email = (user["email"] or "").strip().lower()
    if old_email == new_email:
        raise problem(400, "新邮箱与当前绑定邮箱相同")
    existing = db.execute("SELECT name FROM users WHERE lower(email)=lower(?)", (new_email,)).fetchone()
    if existing and existing["name"] != username:
        raise problem(409, "该邮箱已被其他账号绑定")
    if not (dev_bypass and (code is None or (isinstance(code, str) and not code.strip()))):
        failure = verify_code(db, "email_change_codes", new_email, username, code, problem)
        if failure:
            return failure
    now = int(time.time())
    db.execute("UPDATE users SET email=?, updated_at=? WHERE name=?", (new_email, now, username))
    db.execute("DELETE FROM email_change_codes WHERE username=? OR email=?", (username, new_email))
    db.execute("DELETE FROM password_reset_codes WHERE username=? OR email=?", (username, old_email))
    db.execute("DELETE FROM registration_codes WHERE email=?", (new_email,))
    if audit_fn:
        audit_fn(db, "users", "change_email", username, None, username, {"old": old_email, "new": new_email})
    return {"email": new_email}
