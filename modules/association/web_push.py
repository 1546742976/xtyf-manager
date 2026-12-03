"""Web Push subscriptions and a durable delivery queue in the guild database."""
import base64
import binascii
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from contextlib import closing
from email.utils import getaddresses
from pathlib import Path
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from flask import current_app, session

from common import get_db

from .server import Problem

SCHEMA = """
CREATE TABLE IF NOT EXISTS guild_push_subscriptions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    binding TEXT UNIQUE NOT NULL,
    endpoint TEXT UNIQUE NOT NULL,
    p256dh TEXT NOT NULL,
    auth TEXT NOT NULL,
    vapid_key TEXT NOT NULL,
    owner TEXT NOT NULL,
    member_id INTEGER,
    generation TEXT NOT NULL,
    last_test INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS guild_push_owner ON guild_push_subscriptions(owner);
CREATE TABLE IF NOT EXISTS guild_push_outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    subscription_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    available_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS guild_push_ready ON guild_push_outbox(available_at, id);
CREATE INDEX IF NOT EXISTS guild_push_subscription ON guild_push_outbox(subscription_id);
CREATE INDEX IF NOT EXISTS guild_push_member ON guild_push_subscriptions(member_id);
CREATE TABLE IF NOT EXISTS guild_push_test_results (
    binding TEXT PRIMARY KEY,
    owner TEXT NOT NULL,
    generation TEXT NOT NULL,
    vapid_key TEXT NOT NULL,
    job_id INTEGER NOT NULL UNIQUE,
    keep_until INTEGER NOT NULL,
    state TEXT NOT NULL,
    code INTEGER
);
CREATE TABLE IF NOT EXISTS guild_push_mirrored_mail (
    event_key TEXT PRIMARY KEY,
    forget_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS guild_push_mirrored_mail_expiry ON guild_push_mirrored_mail(forget_at);
CREATE TRIGGER IF NOT EXISTS guild_push_forget_jobs AFTER DELETE ON guild_push_subscriptions
BEGIN
    DELETE FROM guild_push_outbox WHERE subscription_id=OLD.id;
END;
"""
PUSH_HOSTS = {"fcm.googleapis.com", "updates.push.services.mozilla.com"}
PUSH_SUFFIXES = (".push.apple.com", ".notify.windows.com")
MAX_DEVICES = 12
LIFETIME = 6 * 3600


def _b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64(value, length):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,90}", value):
        raise ValueError("Invalid key")
    raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    if len(raw) != length or _b64(raw) != value:
        raise ValueError("Invalid key")
    return raw


def load_config(app):
    path = os.environ.get("PROGRESS_PUSH_VAPID_KEY_FILE")
    subject = os.environ.get("PROGRESS_PUSH_VAPID_SUBJECT", "").strip()
    if not path and not subject:
        return
    try:
        if not path or not re.fullmatch(r"mailto:[^\s@]+@[^\s@]+", subject):
            raise ValueError("Incomplete VAPID settings")
        key = serialization.load_pem_private_key(Path(path).read_bytes(), password=None)
        if not isinstance(key, ec.EllipticCurvePrivateKey) or not isinstance(key.curve, ec.SECP256R1):
            raise ValueError("Expected a P-256 private key")
        public = key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        private = key.private_bytes(serialization.Encoding.DER, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    except (OSError, ValueError, TypeError):
        app.logger.error("酒馆推送配置无效，请检查 VAPID 私钥和联系邮箱")
        return
    app.config["GUILD_PUSH"] = {"public": _b64(public), "private": _b64(private), "subject": subject}


def _config():
    return current_app.config.get("GUILD_PUSH") if current_app.config["PWA_ENABLED"] else None


def _allowed_endpoint(value):
    if not isinstance(value, str) or len(value) > 2048 or not re.fullmatch(r"[!-~]+", value):
        return False
    try:
        url = urlsplit(value)
        host = url.hostname or ""
        return (url.scheme == "https" and url.netloc == host and
                (host in PUSH_HOSTS or host.endswith(PUSH_SUFFIXES)) and
                url.path.startswith("/") and len(url.path) > 1 and
                not url.fragment and "\\" not in value)
    except ValueError:
        return False


def _subscription_values(body):
    try:
        endpoint = body["endpoint"]
        keys = body["keys"]
        if not _allowed_endpoint(endpoint):
            raise ValueError("Unsupported endpoint")
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), _unb64(keys["p256dh"], 65))
        _unb64(keys["auth"], 16)
    except (KeyError, TypeError, ValueError, binascii.Error):
        raise Problem(400, "当前浏览器的通知订阅无效或不受支持") from None
    return endpoint, keys["p256dh"], keys["auth"]


def _generation(db, owner, manager):
    if manager:
        return str(manager["session_version"])
    return db.execute("SELECT salt FROM users WHERE name=?", (owner,)).fetchone()["salt"]


def _device(db, owner, manager, settings):
    return db.execute(
        """SELECT id,endpoint,last_test FROM guild_push_subscriptions
           WHERE binding=? AND owner=? AND vapid_key=? AND generation=?""",
        (session.get("guild_push_binding"), owner, settings["public"], _generation(db, owner, manager)),
    ).fetchone()


def status(db, owner, manager):
    settings = _config()
    device = _device(db, owner, manager, settings) if settings else None
    result = {"public_key": settings["public"] if settings else None,
              "endpoint": device["endpoint"] if device else None}
    if settings and (binding := session.get("guild_push_binding")):
        now = int(time.time())
        test = db.execute(
            """SELECT r.state,r.code,q.id AS pending FROM guild_push_test_results r
               LEFT JOIN guild_push_outbox q ON q.id=r.job_id AND q.expires_at>?
               WHERE r.binding=? AND r.owner=? AND r.generation=? AND r.vapid_key=? AND r.keep_until>?""",
            (now, binding, owner, _generation(db, owner, manager), settings["public"], now),
        ).fetchone()
        if test:
            state = test["state"]
            if state in {"queued", "retrying"} and test["pending"] is None:
                state = "expired"
            result["test_delivery"] = {"state": state, "code": test["code"]}
    return result


def forget_device(db):
    binding = session.pop("guild_push_binding", None)
    if binding:
        db.execute("DELETE FROM guild_push_subscriptions WHERE binding=?", (binding,))
        db.execute("DELETE FROM guild_push_test_results WHERE binding=?", (binding,))


def _enable(db, owner, manager, settings, body):
    if body.get("public_key") != settings["public"]:
        raise Problem(409, "通知配置已更新，请重新打开设置")
    endpoint, p256dh, auth = _subscription_values(body)
    binding = session.get("guild_push_binding") or secrets.token_urlsafe(24)
    member_id = manager["id"] if manager else None
    generation = _generation(db, owner, manager)
    current = db.execute(
        """SELECT id FROM guild_push_subscriptions
           WHERE binding=? AND endpoint=? AND p256dh=? AND auth=? AND vapid_key=? AND owner=? AND generation=?""",
        (binding, endpoint, p256dh, auth, settings["public"], owner, generation),
    ).fetchone()
    if not current:
        # A browser endpoint belongs to a single account. Rebinding also cancels its old queued notifications.
        db.execute("DELETE FROM guild_push_test_results WHERE binding=?", (binding,))
        db.execute("DELETE FROM guild_push_subscriptions WHERE binding=? OR endpoint=?", (binding, endpoint))
        count = db.execute("SELECT COUNT(*) FROM guild_push_subscriptions WHERE owner=?", (owner,)).fetchone()[0]
        if count >= MAX_DEVICES:
            db.execute(
                "DELETE FROM guild_push_subscriptions WHERE id=(SELECT MIN(id) FROM guild_push_subscriptions WHERE owner=?)",
                (owner,),
            )
        db.execute(
            """INSERT INTO guild_push_subscriptions(binding,endpoint,p256dh,auth,vapid_key,owner,member_id,generation)
               VALUES (?,?,?,?,?,?,?,?)""",
            (binding, endpoint, p256dh, auth, settings["public"], owner, member_id, generation),
        )
    session["guild_push_binding"] = binding


def change(db, owner, manager, body):
    action = body.get("action")
    if action == "disable":
        forget_device(db)
        return {"ok": True}
    settings = _config()
    if not settings:
        raise Problem(503, "酒馆通知尚未启用")
    if action == "enable":
        _enable(db, owner, manager, settings, body)
    elif action == "test":
        now = int(time.time())
        device = _device(db, owner, manager, settings)
        if not device:
            raise Problem(409, "请先在这台设备开启通知")
        if device["last_test"] > now - 30:
            raise Problem(429, "请间隔 30 秒再发送测试通知")
        db.execute("UPDATE guild_push_subscriptions SET last_test=? WHERE id=?", (now, device["id"]))
        job = db.execute(
            "INSERT INTO guild_push_outbox(subscription_id,kind,available_at,expires_at) VALUES (?,'test',?,?)",
            (device["id"], now, now + 120),
        )
        db.execute(
            """INSERT OR REPLACE INTO guild_push_test_results(binding,owner,generation,vapid_key,job_id,keep_until,state)
               VALUES (?,?,?,?,?,?,'queued')""",
            (session["guild_push_binding"], owner, _generation(db, owner, manager),
             settings["public"], job.lastrowid, now + 600),
        )
        return {"ok": True, "test_delivery": {"state": "queued", "code": None}}
    else:
        raise Problem(400, "无效的通知操作")
    return {"ok": True}


def enqueue(db, kind, *, owner=None):
    settings = _config()
    if not settings:
        return
    now = int(time.time())
    db.execute(
        """INSERT INTO guild_push_outbox(subscription_id,kind,available_at,expires_at)
           SELECT id,?,?,? FROM guild_push_subscriptions
           WHERE vapid_key=? AND (? IS NULL OR owner=?)
           AND NOT EXISTS (SELECT 1 FROM guild_push_outbox
                           WHERE subscription_id=guild_push_subscriptions.id AND kind=? AND expires_at>?)""",
        (kind, now, now + LIFETIME, settings["public"], owner, owner, kind, now),
    )


def mirror_member_mail(member_id, kind, event_key):
    """The mail worker can enqueue even when the VAPID key is only installed on the web service."""
    path = current_app.config.get("ASSOCIATION_DB")
    if not path or not current_app.config.get("PWA_ENABLED"):
        return
    now = int(time.time())
    try:
        with closing(sqlite3.connect(path, timeout=2)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM guild_push_mirrored_mail WHERE forget_at<=?", (now,))
            seen = db.execute(
                """INSERT OR IGNORE INTO guild_push_mirrored_mail(event_key,forget_at)
                   SELECT ?,? WHERE EXISTS (SELECT 1 FROM guild_push_subscriptions WHERE member_id=?)""",
                (event_key, now + 7 * 86400, member_id),
            )
            if seen.rowcount:
                db.execute(
                    """INSERT INTO guild_push_outbox(subscription_id,kind,available_at,expires_at)
                       SELECT id,?,?,? FROM guild_push_subscriptions WHERE member_id=?""",
                    (kind, now, now + LIFETIME, member_id),
                )
    except sqlite3.Error:
        current_app.logger.warning("邮件的并行推送未能入队")


def mirror_redemption_mail(recipient, order):
    # The configured recipient can be an external or shared mailbox. Only mirror a unique verified admin.
    try:
        addresses = getaddresses([recipient])
        if len(addresses) != 1 or not addresses[0][1]:
            return
        members = get_db().execute(
            """SELECT m.id,m.role FROM member_email e JOIN members m ON m.id=e.member_id
               WHERE lower(e.address)=lower(?) AND e.verified=1 AND m.is_active=1 AND m.deleted_at IS NULL
               LIMIT 2""",
            (addresses[0][1],),
        ).fetchall()
        if len(members) == 1 and members[0]["role"] == "admin":
            mirror_member_mail(members[0]["id"], "reward_queue", f'guild-redemption:{order["id"]}:{order["created"]}')
    except (ValueError, sqlite3.Error):
        current_app.logger.warning("兑换邮件的并行推送未能入队")


def _active_owner(db, job):
    if job["member_id"] is not None:
        member = get_db().execute(
            "SELECT session_version FROM members WHERE id=? AND is_active=1 AND deleted_at IS NULL AND must_change_password=0",
            (job["member_id"],),
        ).fetchone()
        return member is not None and str(member["session_version"]) == job["generation"]
    return db.execute(
        "SELECT 1 FROM users WHERE name=? AND is_banned=0 AND salt=?", (job["owner"], job["generation"]),
    ).fetchone() is not None


def _send(job, settings):
    from pywebpush import WebPushException, webpush
    from requests import RequestException, Session

    with Session() as http:
        # Limit all outbound traffic to the validated provider, including redirect responses.
        http.max_redirects = 0
        try:
            response = webpush(
                {"endpoint": job["endpoint"], "keys": {"p256dh": job["p256dh"], "auth": job["auth"]}},
                data=json.dumps({"kind": job["kind"]}),
                vapid_private_key=settings["private"], vapid_claims={"sub": settings["subject"]},
                timeout=6, ttl=max(1, job["expires_at"] - int(time.time())), requests_session=http,
                headers={"Urgency": "high"} if job["kind"] == "test" else None,
            )
        except WebPushException as exc:
            return exc.response.status_code if exc.response is not None else 0
        except RequestException:
            return 0
        return response.status_code


def deliver_one(db, settings):
    now = int(time.time())
    with db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("DELETE FROM guild_push_outbox WHERE expires_at<=?", (now,))
        db.execute("DELETE FROM guild_push_test_results WHERE keep_until<=?", (now,))
        job = db.execute(
            """SELECT q.id AS job_id,q.kind,q.expires_at,q.attempts,s.*
               FROM guild_push_outbox q JOIN guild_push_subscriptions s ON s.id=q.subscription_id
               WHERE q.available_at<=? ORDER BY q.available_at,q.id LIMIT 1""",
            (now,),
        ).fetchone()
        if not job:
            return False
        # Commit the lease before outbound I/O so another worker can recover a crashed sender.
        db.execute("UPDATE guild_push_outbox SET available_at=?,attempts=attempts+1 WHERE id=?",
                   (now + 90, job["job_id"]))
    if job["vapid_key"] != settings["public"] or not _allowed_endpoint(job["endpoint"]) or not _active_owner(db, job):
        code = 410
    elif job["kind"] == "reward_queue" and not get_db().execute(
        "SELECT 1 FROM members WHERE id=? AND role='admin'", (job["member_id"],),
    ).fetchone():
        # A role change invalidates this notice but leaves the device subscribed.
        code = 204
    else:
        code = _send(job, settings)
    accepted = 200 <= code < 300
    retry = (code in (0, 429) or code >= 500) and job["attempts"] < 3
    with db:
        lease = (job["job_id"], job["attempts"] + 1)
        if retry:
            saved = db.execute("UPDATE guild_push_outbox SET available_at=? WHERE id=? AND attempts=?",
                               (now + 30 * 2 ** job["attempts"], *lease))
        else:
            saved = db.execute("DELETE FROM guild_push_outbox WHERE id=? AND attempts=?", lease)
        if not saved.rowcount:
            return True
        if job["kind"] == "test":
            state = "retrying" if retry else "accepted" if accepted else "failed"
            db.execute("UPDATE guild_push_test_results SET state=?,code=? WHERE job_id=?",
                       (state, code, job["job_id"]))
        if code in (404, 410):
            db.execute("DELETE FROM guild_push_subscriptions WHERE id=?", (job["id"],))
        elif not retry and not accepted:
            current_app.logger.warning("酒馆通知投递失败，状态码 %s", code)
    return True


def start_worker(app, connect):
    if not app.config["PWA_ENABLED"] or not app.config.get("GUILD_PUSH"):
        return

    def poll():
        while True:
            try:
                with app.app_context(), closing(connect()) as db:
                    settings = _config()
                    if settings:
                        for _ in range(25):
                            if not deliver_one(db, settings):
                                break
            except Exception:
                app.logger.error("酒馆推送队列暂不可用，稍后重试")
            time.sleep(5)

    threading.Thread(target=poll, name="guild-web-push", daemon=True).start()
