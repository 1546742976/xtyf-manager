"""Durable guild identity and the guild half of an internal membership transfer."""
import json
import secrets
from contextlib import closing
from common import get_db
from . import server

SCHEMA = """
CREATE TABLE IF NOT EXISTS guild_files(
    id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE NOT NULL
);
CREATE TRIGGER IF NOT EXISTS guild_file_create AFTER INSERT ON users BEGIN
    INSERT INTO guild_files(username) VALUES(NEW.name);
END;
CREATE TRIGGER IF NOT EXISTS guild_file_rename AFTER UPDATE OF name ON users BEGIN
    UPDATE guild_files SET username=NEW.name WHERE username=OLD.name;
END;
CREATE TRIGGER IF NOT EXISTS guild_file_delete AFTER DELETE ON users BEGIN
    DELETE FROM guild_closed_claims WHERE file_id=(SELECT id FROM guild_files WHERE username=OLD.name);
    DELETE FROM guild_files WHERE username=OLD.name;
END;
INSERT OR IGNORE INTO guild_files(username) SELECT name FROM users
WHERE name NOT IN (SELECT username FROM guild_files);
CREATE TABLE IF NOT EXISTS guild_closed_claims(
    file_id INTEGER NOT NULL, quest INTEGER NOT NULL, title TEXT NOT NULL, former_status TEXT NOT NULL,
    reason TEXT NOT NULL, actor TEXT NOT NULL, closed INTEGER NOT NULL,
    note TEXT, review_note TEXT, image BLOB, mime TEXT, original TEXT NOT NULL, id INTEGER PRIMARY KEY
);
"""


def apply_receipt(db, receipt):
    """Replay after interruption using the immutable receipt saved with the member."""
    if db.execute("SELECT 1 FROM guild_promotions WHERE file_id=? AND member_id=?",
                  (receipt["file_id"], receipt["member_id"])).fetchone():
        return
    owner = receipt["owner"]
    row = db.execute("SELECT username FROM guild_files WHERE id=?", (receipt["file_id"],)).fetchone()
    if not row or row[0] != owner:
        raise RuntimeError("转正档案与已确认的身份不一致")
    db.execute("INSERT INTO guild_promotions(file_id,member_id,owner,bonus) VALUES(?,?,?,?)",
               (receipt["file_id"], receipt["member_id"], owner, receipt["bonus"]))
    db.execute("UPDATE users SET salt=?, hash='', is_banned=1, banned_reason='已转为梯队队员' WHERE name=?",
               (secrets.token_hex(16), owner))
    db.execute("DELETE FROM sessions WHERE name=?", (owner,))
    for table in ("password_reset_codes", "email_change_codes", "registration_codes"):
        db.execute(f"DELETE FROM {table} WHERE username=? OR email=(SELECT email FROM users WHERE name=?)",
                   (owner, owner))
    db.execute("DELETE FROM guild_push_subscriptions WHERE owner=?", (owner,))
    db.execute("DELETE FROM guild_push_test_results WHERE owner=?", (owner,))
    server.record_audit(db, "users", "promote", owner, receipt["actor_id"], receipt["actor_name"],
                        dict(file_id=receipt["file_id"], member_id=receipt["member_id"],
                             bonus=receipt["bonus"], **json.loads(receipt["details"])))


def begin_write(db):
    # Lock order matches ordinary member creation: guild first, Manager second.
    # The durable receipt lives in the same transaction as the member and groups.
    # A crashed worker can leave either projection pending; replay issues no new grant.
    db.execute("BEGIN IMMEDIATE")
    manager = get_db()
    while pending := manager.execute("SELECT * FROM guild_transfers WHERE applied=0").fetchall():
        for receipt in pending:
            apply_receipt(db, receipt)
        db.commit()
        with manager:
            manager.executemany("UPDATE guild_transfers SET applied=1 WHERE member_id=?",
                                [(row["member_id"],) for row in pending])
        db.execute("BEGIN IMMEDIATE")


def recover(connect):
    if get_db().execute("SELECT 1 FROM guild_transfers WHERE applied=0 LIMIT 1").fetchone():
        with closing(connect()) as db, db:
            begin_write(db)
