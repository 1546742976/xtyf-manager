"""Durable guild identity and the guild half of an internal membership transfer."""
import json
import secrets
import time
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
CREATE INDEX IF NOT EXISTS guild_closed_claims_by_owner ON guild_closed_claims(file_id,quest,id);
"""

# Each cancellation archives the previous claim before its slot can be taken
# again. Include that generation and the review versions even within one second.
CLAIM_STATE = """coalesce(f.id,0) || '/' || p.quest || '/' || p.status || '/' || p.updated
    || '/' || coalesce((SELECT MAX(c.id) FROM guild_closed_claims c
                         WHERE c.file_id=f.id AND c.quest=p.quest),0)
    || '/' || coalesce(s.id,0) || '/' || coalesce(s.revision,0)
    || '/' || q.revision || '/' || coalesce(u.revision,0) AS state"""
CLAIM_FROM = """ FROM progress p JOIN quests q ON q.id=p.quest
    LEFT JOIN submissions s ON s.quest=p.quest AND s.name=p.name
    LEFT JOIN guild_files f ON f.username=p.name
    LEFT JOIN users u ON u.name=p.name"""


def can_cancel(claim):
    return claim["status"] == "taken" and claim["review_status"] in (None, "rejected")


def claim_history(db, user):
    tasks = [dict(r) for r in db.execute(f"""SELECT p.quest,q.name,q.status AS quest_status,
        COALESCE(p.awarded_coins,q.coins) AS coins,p.status,p.updated,s.id AS submission,
        s.note,s.review_note,s.review_status,s.submitted_at,s.reviewed_at,s.reviewed_by_name,
        length(s.image)>0 AS has_image, {CLAIM_STATE}
        {CLAIM_FROM}
        WHERE p.name=? ORDER BY p.quest""", (user["name"],))]
    closed = [dict(r) for r in db.execute("""SELECT id,quest,title,former_status,reason,actor,closed,note,review_note,original,
        length(image)>0 AS has_image FROM guild_closed_claims WHERE file_id=? ORDER BY id""", (user["id"],))]
    for task in tasks:
        task["cancellable"] = can_cancel(task)
    for claim in closed:
        claim["original"] = json.loads(claim["original"])
    return tasks, closed


def close_claim(db, user, quest, actor, reason, expected):
    """Called under the guild write lock by both user management and promotion."""
    row = db.execute(f"""SELECT p.status,p.updated,q.name,s.note,s.review_note,s.image,s.mime,s.id,
        s.submitted_at,s.reviewed_at,s.review_status,s.reviewed_by_id,s.reviewed_by_name,
        {CLAIM_STATE} {CLAIM_FROM}
        WHERE p.name=? AND p.quest=?""", (user["name"], quest)).fetchone()
    if not row or expected != row["state"]:
        raise server.Problem(409, "委托状态已变化，请重新核对")
    if not can_cancel(row):
        raise server.Problem(409, "仅可取消未交付或已打回的委托，待审核和已完成的委托不能取消")
    db.execute("""INSERT INTO guild_closed_claims(file_id,quest,title,former_status,reason,actor,closed,
                  note,review_note,image,mime,original) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
               (user["id"], quest, row["name"], row["status"], reason, actor["name"], int(time.time()),
                row["note"], row["review_note"], row["image"], row["mime"],
                json.dumps({k: row[k] for k in ("id", "updated", "submitted_at", "reviewed_at", "review_status",
                                                "reviewed_by_id", "reviewed_by_name")}, ensure_ascii=False)))
    for table in ("submissions", "progress"):
        db.execute(f"DELETE FROM {table} WHERE quest=? AND name=?", (quest, user["name"]))
    server.record_audit(db, "deliveries", "close", user["name"], actor["id"], actor["name"],
                        dict(file_id=user["id"], quest=quest, reason=reason))
    server.record_quest_history(db, quest, "close", actor["id"], actor["name"],
                                "管理员取消接取，释放一个名额",
                                {"status": row["status"], "review_status": row["review_status"]},
                                {"status": "closed"})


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
