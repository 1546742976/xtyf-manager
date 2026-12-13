"""Reward catalogue, coin ledger and durable redemption email notifications."""
import base64
from contextlib import closing
from email.headerregistry import Address
from email.message import EmailMessage
import json
import os
from pathlib import Path
import re
import secrets
import smtplib
import sqlite3
import ssl
import time

REDEMPTION_STATES = ("pending", "approved", "cancelled")


def initialize(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS guild_promotions(
            file_id INTEGER PRIMARY KEY, member_id INTEGER NOT NULL UNIQUE,
            owner TEXT NOT NULL UNIQUE, bonus INTEGER NOT NULL CHECK(bonus >= 0)
        );
        CREATE TABLE IF NOT EXISTS rewards(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            price INTEGER NOT NULL CHECK(price > 0),
            mime TEXT NOT NULL,
            photo BLOB NOT NULL,
            active INTEGER NOT NULL DEFAULT 1,
            stock INTEGER NOT NULL DEFAULT 1 CHECK(stock >= 0),
            revision INTEGER NOT NULL DEFAULT 0,
            photo_revision INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS redemptions(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            member TEXT NOT NULL,
            reward INTEGER NOT NULL,
            cost INTEGER NOT NULL,
            created INTEGER NOT NULL,
            request TEXT NOT NULL,
            mail TEXT NOT NULL DEFAULT 'pending',
            retry INTEGER NOT NULL DEFAULT 0,
            UNIQUE(member, request)
        );
        CREATE INDEX IF NOT EXISTS idx_redemptions_reward ON redemptions(reward);
        CREATE TABLE IF NOT EXISTS mail_config(
            id INTEGER PRIMARY KEY CHECK(id = 1),
            host TEXT NOT NULL DEFAULT '',
            port INTEGER NOT NULL DEFAULT 0,
            mode TEXT NOT NULL DEFAULT '',
            sender TEXT NOT NULL DEFAULT '',
            recipient TEXT NOT NULL DEFAULT '',
            username TEXT NOT NULL DEFAULT '',
            password TEXT NOT NULL DEFAULT '',
            use_override INTEGER NOT NULL DEFAULT 0
        );
    """)
    with db:
        db.execute("BEGIN IMMEDIATE")
        reward_columns = {row[1] for row in db.execute("PRAGMA table_info(rewards)")}
        if "revision" not in reward_columns:
            db.execute("ALTER TABLE rewards ADD COLUMN revision INTEGER NOT NULL DEFAULT 0")
        if "photo_revision" not in reward_columns:
            db.execute("ALTER TABLE rewards ADD COLUMN photo_revision INTEGER NOT NULL DEFAULT 0")
        db.execute("DROP TRIGGER IF EXISTS fixed_reward_price")
        columns = {row[1] for row in db.execute("PRAGMA table_info(redemptions)")}
        for column, definition in {
            "status": "TEXT NOT NULL DEFAULT 'approved' CHECK(status IN ('pending','approved','cancelled'))",
            "revision": "INTEGER NOT NULL DEFAULT 0",
            "requested_reward": "INTEGER",
            "cancel_reason": "TEXT NOT NULL DEFAULT ''",
            "cancel_recipient": "TEXT NOT NULL DEFAULT ''",
        }.items():
            if column not in columns:
                db.execute(f"ALTER TABLE redemptions ADD COLUMN {column} {definition}")
        db.execute("CREATE INDEX IF NOT EXISTS idx_redemptions_status ON redemptions(status,id DESC)")


def effective_mail_config(db, manager_settings=None, *, dev_bypass=False):
    row = db.execute("SELECT * FROM mail_config WHERE id=1").fetchone()
    row_dict = dict(row) if row else None
    recipient = (row_dict.get("recipient") or "").strip() if row_dict else ""
    mgr = manager_settings or {}

    if mgr.get("mode") == "preview":
        sender = (row_dict.get("sender") if row_dict and row_dict.get("sender") else "") or mgr.get("sender") or "preview@example.invalid"
        return {
            "source": "preview",
            "mode": "preview",
            "sender": sender,
            "recipient": recipient or mgr.get("sender") or "",
            "preview_dir": mgr.get("preview_dir") or "",
        }
    if row_dict and row_dict.get("use_override", 1) and row_dict.get("host") and row_dict.get("sender"):
        return dict(row_dict, source="override")
    if mgr.get("mode") == "smtp" and mgr.get("host") and mgr.get("sender"):
        return {
            "source": "manager",
            "host": mgr["host"],
            "port": mgr["port"],
            "mode": mgr["tls"],
            "sender": mgr["sender"],
            "username": mgr.get("username", ""),
            "password": mgr.get("password", ""),
            "recipient": recipient or mgr["sender"],
        }
    if dev_bypass:
        return {
            "source": "dev_bypass",
            "mode": "preview",
            "sender": "dev@example.invalid",
            "recipient": recipient,
            "preview_dir": mgr.get("preview_dir") or "",
        }
    return None


def _reassigned_approvals(db):
    # Both approval and rename events can occur in the same second. Replay their
    # common audit sequence, moving old approvals with the owner, never the spelling.
    renames = {}
    names = set()
    for event_id, action, target, details in db.execute("""SELECT id,action,target,details_json FROM guild_audit_logs
            WHERE category='users' AND (action='hard_delete' OR (action='rename' AND json_valid(details_json)))"""):
        if action == "hard_delete":
            names.add(target)
            continue
        data = json.loads(details)
        if not isinstance(data, dict):
            continue
        old, new = data.get("old_name"), data.get("new_name")
        if isinstance(old, str) and old and isinstance(new, str) and new and old != new:
            renames[event_id] = old, new
            names.update((old, new))
    if not names:
        return
    approvals = {}
    audit = {}
    for event_id, action, target, actor, created, details in db.execute("""
            SELECT id,action,target,actor_id,created_at,details_json FROM guild_audit_logs
            WHERE (category='users' AND action IN ('create','hard_delete','rename'))
               OR (category='deliveries' AND action='approve') ORDER BY id"""):
        if action == "rename":
            if event_id in renames:
                old, new = renames[event_id]
                approvals[new] = approvals.pop(old, {})
        elif action in ("create", "hard_delete"):
            approvals.pop(target, None)
        else:
            # Legacy targets are "#<quest> <title> · <username>". A username
            # cannot contain whitespace, but the title may contain the separator.
            match = re.fullmatch(r"#([0-9]{1,19}) .* · (\S+)", target, re.DOTALL)
            if not match or match[2] not in names:
                continue
            quest, owner = int(match[1]), match[2]
            try:
                data = json.loads(details)
            except ValueError:
                continue
            coins = data.get("coins") if isinstance(data, dict) else None
            if type(coins) is not int or not 0 <= coins < 2**63 or not 0 < quest < 2**63:
                continue
            records = approvals.setdefault(owner, {})
            trail = audit.setdefault((owner, quest), [])
            # A member can complete a quest only once. Don't guess on conflicting evidence.
            records[quest] = None if quest in records else (owner, len(trail))
            trail.append((coins, actor, created))

    # An alias may be reused before the clock ticks. Every approval under that
    # alias must pair in insertion order across the two logs, not just one row.
    verified = {}
    for (owner, quest), trail in audit.items():
        history = db.execute("""SELECT json_extract(after_json,'$.coins'),actor_id,created_at
            FROM quest_history WHERE quest_id=? AND action='approve'
              AND json_valid(before_json) AND json_valid(after_json)
              AND json_extract(before_json,'$.submitter')=? AND json_type(after_json,'$.coins')='integer'
            ORDER BY id""", (quest, owner)).fetchall()
        if len(history) == len(trail) and all(
                h[0] == coins and h[1] == actor and h[2] <= created
                for h, (coins, actor, created) in zip(history, trail)):
            verified[owner, quest] = history
    for name, records in approvals.items():
        for quest, approval in records.items():
            if approval and (history := verified.get((approval[0], quest))):
                coins, _, created = history[approval[1]]
                yield name, quest, coins, created


def migrate_settled_coins(db):
    # Caller holds BEGIN IMMEDIATE across the backfill and its completion marker.
    # Subsequent price edits are not evidence about a pre-upgrade payout.
    db.execute("CREATE TABLE IF NOT EXISTS guild_migrations(name TEXT PRIMARY KEY) WITHOUT ROWID")
    fresh = not any(column[1] == "awarded_coins" for column in db.execute("PRAGMA table_info(progress)"))
    migration = "awarded_coins_rename_v1"
    if not fresh and db.execute("SELECT 1 FROM guild_migrations WHERE name=?", (migration,)).fetchone():
        return
    if fresh:
        db.execute("ALTER TABLE progress ADD COLUMN awarded_coins INTEGER CHECK(awarded_coins >= 0)")
        # Standalone databases may lack either audit trail. Preserve their old
        # balance in the absence of an identifiable approval.
        # Exclude history from a previous owner of the same login. If a release
        # and a new approval tie on time, only the ordered audit below can tell.
        db.execute("""WITH released AS (
            SELECT CASE WHEN action='hard_delete' THEN target ELSE json_extract(details_json,'$.old_name') END AS name,
                   MAX(created_at) AS last_release FROM guild_audit_logs
            WHERE category='users' AND (action='hard_delete' OR (action='rename' AND json_valid(details_json)))
            GROUP BY 1
        ) UPDATE progress AS p SET awarded_coins = COALESCE((
            SELECT MIN(json_extract(h.after_json,'$.coins')) FROM quest_history h
            WHERE h.quest_id=p.quest AND h.action='approve'
              AND json_valid(h.before_json) AND json_valid(h.after_json)
              AND json_extract(h.before_json,'$.submitter')=p.name
              AND json_type(h.after_json,'$.coins')='integer'
              AND json_extract(h.after_json,'$.coins') >= 0
              AND h.created_at >= p.updated
              AND NOT EXISTS (SELECT 1 FROM released WHERE name=p.name AND last_release>=h.created_at)
            GROUP BY h.quest_id HAVING COUNT(DISTINCT json_extract(h.after_json,'$.coins'))=1
        ), (SELECT coins FROM quests WHERE id=p.quest)) WHERE status='done'""")

    # Also repair databases already backfilled by current username. Require a
    # matching quest approval and evidence of a previous fallback price. Do not
    # change unrelated settlements or write again on restart.
    for name, quest, coins, created in _reassigned_approvals(db):
        db.execute("""UPDATE progress AS p SET awarded_coins=?
            WHERE p.name=? AND p.quest=? AND p.status='done' AND p.awarded_coins IS NOT ? AND p.updated<=?
              AND (? OR p.awarded_coins IS NULL OR p.awarded_coins=(SELECT coins FROM quests WHERE id=p.quest)
                  OR EXISTS (SELECT 1 FROM quest_history h WHERE h.quest_id=p.quest
                      AND h.created_at>=p.updated AND json_valid(h.after_json)
                      AND json_extract(h.after_json,'$.coins')=p.awarded_coins
                      AND (h.action='edit' OR (h.action='approve' AND json_valid(h.before_json)
                           AND json_extract(h.before_json,'$.submitter')=p.name))))""",
                   (coins, name, quest, coins, created, fresh))
    db.execute("INSERT OR IGNORE INTO guild_migrations(name) VALUES(?)", (migration,))


def balance(db, file_id):
    return db.execute("""SELECT (SELECT COALESCE(SUM(p.awarded_coins),0) FROM progress p
        WHERE p.file_id=? AND p.status='done') + COALESCE((SELECT bonus FROM guild_promotions WHERE file_id=?),0)
        - (SELECT COALESCE(SUM(cost),0) FROM redemptions WHERE file_id=? AND status!='cancelled')""",
                      (file_id, file_id, file_id)).fetchone()[0]


def photo(db, item, problem, *, include_inactive=False):
    row = db.execute("SELECT mime,photo FROM rewards WHERE id=? AND (active=1 OR ?)",
                     (str(item), include_inactive)).fetchone()
    if not row:
        raise problem(404, "找不到奖赏图片")
    return row["mime"], row["photo"]


def photo_data_url(mime, data):
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


def validate_stock(stock, problem):
    if type(stock) is not int or not 0 <= stock <= 2**53-1:
        raise problem(400, "库存必须是非负整数")
    return stock


def validate_price(price, problem):
    if type(price) is not int or not 1 <= price <= 1000000:
        raise problem(400, "价格须为 1 至 1000000 铜币的整数")
    return price


def update_details(db, item, revision, price, stock, image, problem):
    mime, data = image if image is not None else (None, None)
    changed = db.execute(
        """UPDATE rewards SET price=?, stock=?, mime=COALESCE(?,mime), photo=COALESCE(?,photo),
           revision=revision+1, photo_revision=photo_revision+? WHERE id=? AND revision=?""",
        (price, stock, mime, data, int(image is not None), str(item), revision),
    )
    if not changed.rowcount:
        raise problem(409, "奖赏或库存已变化，请刷新后再修改")


def delete_unused(db, item, problem):
    row = db.execute("SELECT title FROM rewards WHERE id=?", (str(item),)).fetchone()
    if not row:
        raise problem(404, "奖赏不存在或已删除")
    if db.execute("SELECT 1 FROM redemptions WHERE reward=? LIMIT 1", (str(item),)).fetchone():
        raise problem(409, "已有兑换记录，请使用下架")
    db.execute("DELETE FROM rewards WHERE id=?", (str(item),))
    return row["title"]


def return_stock(db, item, quantity, problem):
    updated = db.execute("UPDATE rewards SET stock=stock+?, revision=revision+1 WHERE id=? AND stock<=?",
                         (quantity, item, 2**53-1-quantity))
    if not updated.rowcount:
        raise problem(409, "库存无法退回，请检查原奖赏及库存上限")


def edit_redemption(db, order, item, cost, problem):
    if cost > order["cost"] and cost - order["cost"] > balance(db, order["file_id"]):
        raise problem(409, "兑换人剩余铜币不足以补齐差额")
    if item != order["reward"]:
        taken = db.execute("UPDATE rewards SET stock=stock-1, revision=revision+1 WHERE id=? AND active=1 AND stock>0",
                           (item,))
        if not taken.rowcount:
            raise problem(409, "新奖赏已下架或库存不足")
        return_stock(db, order["reward"], 1, problem)
    db.execute("""UPDATE redemptions SET requested_reward=COALESCE(requested_reward,reward),
                  reward=?, cost=?, revision=revision+1 WHERE id=?""", (item, cost, order["id"]))


def dispatch(db, path, body, file_id, role, field, read_image, problem, *, review_required=False):
    if path == "/api/rewards" and body is None:
        history = db.execute("""SELECT d.id,f.username AS member,r.title,d.cost,d.created,d.mail,d.status,d.cancel_reason,
            CASE WHEN d.file_id=? THEN d.request END AS request FROM redemptions d
            JOIN guild_files f ON f.id=d.file_id JOIN rewards r ON r.id=d.reward
            WHERE ? OR d.file_id=? ORDER BY d.id DESC""",
            (file_id, role == "admin" and not review_required, file_id))
        result = {"role": role, "balance": balance(db, file_id), "history": [dict(r) for r in history],
                  "request_scope": f"file/{file_id}",
                  "items": [dict(r) for r in db.execute("SELECT id,title,price,stock,revision,photo_revision FROM rewards WHERE active=1 ORDER BY id DESC")]}
        if role == "admin":
            config = db.execute("SELECT host,port,mode,sender,recipient,username FROM mail_config").fetchone()
            result["config"] = dict(config) if config else None
        return result
    if path.startswith("/api/rewards/photo/") and body is None:
        return {"image": photo_data_url(*photo(db, path.rsplit("/", 1)[1], problem))}
    if path == "/api/rewards/redeem" and body is not None:
        if role == "reader":
            raise problem(403,"只读账号不能兑换")
        key = field(body,"request",64)
        item = body.get("id")
        if type(item) is not int or not 0 < item <= 2**63-1:
            raise problem(400,"请选择物品")
        prior = db.execute("SELECT COALESCE(requested_reward,reward),status,id FROM redemptions WHERE file_id=? AND request=?", (file_id,key)).fetchone()
        if prior:
            if prior[0] != item:
                raise problem(409,"兑换请求不一致")
            return {"id": prior["id"], "status": prior["status"], "balance": balance(db, file_id)}
        row = db.execute("SELECT price,stock FROM rewards WHERE id=? AND active=1",(item,)).fetchone()
        if not row:
            raise problem(409,"物品已下架")
        if "price" in body and validate_price(body["price"], problem) != row["price"]:
            raise problem(409, "奖赏价格已变化，请重新确认后兑换")
        if row["stock"] == 0:
            raise problem(409,"奖赏已兑完")
        if balance(db,file_id) < row["price"]:
            raise problem(409,"铜币不足")
        db.execute("UPDATE rewards SET stock=stock-1, revision=revision+1 WHERE id=?", (item,))
        status = "pending" if review_required else "approved"
        order_id = db.execute("INSERT INTO redemptions(file_id,reward,cost,created,request,status) VALUES(?,?,?,?,?,?)",
                              (file_id,item,row["price"],int(time.time()),key,status)).lastrowid
        return {"id": order_id, "status": status, "balance": balance(db, file_id)}
    if role != "admin":
        raise problem(403,"需要管理员权限")
    if path in ("/api/rewards/add", "/api/rewards/stock") and body is not None:
        stock = validate_stock(body.get("stock", 1) if path.endswith("/add") else body.get("stock"), problem)
        if path.endswith("/stock"):
            item, previous = body.get("id"), body.get("previous")
            if type(item) is not int or not 0 < item <= 2**63-1 or type(previous) is not int or not 0 <= previous <= 2**53-1:
                raise problem(400,"请重新选择奖赏")
            if not db.execute("UPDATE rewards SET stock=?, revision=revision+1 WHERE id=? AND active=1 AND stock=?",
                              (stock,item,previous)).rowcount:
                raise problem(409,"库存已变化或奖赏已下架，请刷新后再修改")
            return {}
    if path == "/api/rewards/add" and body is not None:
        price = validate_price(body.get("price"), problem)
        title = field(body,"title",80)
        mime, data = read_image(body)
        db.execute("INSERT INTO rewards(title,price,mime,photo,stock) VALUES(?,?,?,?,?)",(title,price,mime,data,stock))
        return {}
    if path == "/api/rewards/remove" and body is not None:
        item = body.get("id")
        if type(item) is not int or not 0 < item <= 2**63-1:
            raise problem(400,"请选择物品")
        db.execute("UPDATE rewards SET active=0, revision=revision+1 WHERE id=? AND active=1", (item,))
        return {}
    if path == "/api/rewards/mail" and body is not None:
        host = field(body,"host",253)
        port, mode = body.get("port"), body.get("mode")
        if not re.fullmatch(r"[A-Za-z0-9.-]+",host) or type(port) is not int or not 1 <= port <= 65535 or mode not in ("ssl","starttls"):
            raise problem(400,"请检查 SMTP 主机、端口和加密方式")
        sender, recipient = field(body,"sender",254), field(body,"recipient",254)
        for address in (sender,recipient):
            try:
                if not Address(addr_spec=address).domain:
                    raise ValueError
            except ValueError:
                raise problem(400,"请检查邮箱地址")
        db.execute(
            """INSERT OR REPLACE INTO mail_config(id,host,port,mode,sender,recipient,username,password,use_override)
               VALUES(1,?,?,?,?,?,?,?,1)""",
            (host, port, mode, sender, recipient, field(body, "username", 254), field(body, "password", 512, trim=False)),
        )
        db.execute("UPDATE redemptions SET retry=0 WHERE mail!='sent'")
        return {}
    raise problem(404,"未找到操作")


def send_notice(config, order):
    message = EmailMessage()
    message["From"], message["To"] = config["sender"], config["recipient"]
    label = "奖赏兑换待审核" if order["status"] == "pending" else "奖赏兑换"
    message["Subject"] = f"巡天御风协会 · {label} #{order['id']}"
    message["Message-ID"] = f"<guild-reward-{order['id']}-{order['created']}@{config['sender'].rsplit('@',1)[1]}>"
    cost_label = "预留" if order["status"] == "pending" else "花费"
    message.set_content(f"成员：{order['member']}\n奖赏：{order['title']}\n{cost_label}：{order['cost']} 铜币\n请在内部工作台「冒险家协会 → 兑换管理」查看记录。")
    send_mail(config, message)


def send_cancellation_notice(config, order):
    message = EmailMessage()
    message["From"], message["To"] = config["sender"], order["cancel_recipient"]
    message["Subject"] = f"巡天御风协会 · 兑换 #{order['id']} 已撤销"
    message["Message-ID"] = f"<guild-reward-cancel-{order['id']}-{order['created']}@{config['sender'].rsplit('@',1)[1]}>"
    message.set_content(
        f"你申请兑换的「{order['title']}」已撤销，{order['cost']} 铜币已退回余额。\n"
        f"撤销原因：{order['cancel_reason']}\n请在酒馆的兑换记录查看状态。"
    )
    send_mail(config, message)


def send_rejection_notice(config, recipient, *, display_name, quest_name, coins, reason, reviewer_name):
    message = EmailMessage()
    message["From"], message["To"] = config["sender"], recipient
    message["Subject"] = f"巡天御风冒险家协会 · 委托交付审核未通过「{quest_name}」"
    message.set_content(
        f"{display_name}，你好：\n\n"
        f"你提交的委托「{quest_name}」（报酬：{coins} 铜币）未通过审核，已被打回并退回「待完成」状态。\n\n"
        f"打回原因：{reason}\n"
        f"审核人：{reviewer_name}\n\n"
        "请根据打回原因调整后，前往巡天御风冒险家协会酒馆的「交付任务」重新提交完成材料。"
    )
    send_mail(config, message)


def send_mail(config, message):
    if config.get("mode") == "preview":
        preview_dir = config.get("preview_dir") or ""
        if preview_dir:
            root = Path(preview_dir)
            root.mkdir(parents=True, exist_ok=True)
            if os.name == "posix":
                root.chmod(0o700)
            filename = f"guild-{int(time.time())}-{secrets.token_hex(4)}.eml"
            fd = os.open(root / filename, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as stream:
                stream.write(message.as_bytes())
        return
    tls = ssl.create_default_context()
    if config["mode"] == "ssl":
        connection = smtplib.SMTP_SSL(config["host"], config["port"], timeout=15, context=tls)
    else:
        connection = smtplib.SMTP(config["host"], config["port"], timeout=15)
    with connection:
        if config["mode"] == "starttls":
            connection.starttls(context=tls)
        if config.get("username"):
            connection.login(config["username"], config["password"])
        connection.send_message(message)


def notify_next(db, manager_settings=None, dev_bypass=False, mirror=None):
    config = effective_mail_config(db, manager_settings, dev_bypass=dev_bypass)
    if not config:
        return False
    order = db.execute("""SELECT d.*,f.username AS member,r.title FROM redemptions d JOIN rewards r ON d.reward=r.id
        JOIN guild_files f ON f.id=d.file_id
        WHERE d.mail IN ('pending','failed') AND d.retry<=? AND
              ((d.status IN ('pending','approved') AND ?) OR (d.status='cancelled' AND d.cancel_recipient!=''))
        ORDER BY d.id LIMIT 1""", (int(time.time()), bool((config.get("recipient") or "").strip()))).fetchone()
    if not order:
        return False
    try:
        if order["status"] == "cancelled":
            send_cancellation_notice(config, order)
        else:
            if mirror and config["mode"] != "preview":
                mirror(config["recipient"], order)
            send_notice(config, order)
        status, retry = "sent", 0
    except (OSError, smtplib.SMTPException, ValueError):
        status, retry = "failed", int(time.time()) + 300
    with db:
        db.execute("UPDATE redemptions SET mail=?,retry=? WHERE id=? AND (status='cancelled')=?",
                   (status, retry, order["id"], order["status"] == "cancelled"))
    return True


def notify_loop(database, settings_getter=None, dev_bypass_getter=None, mirror=None):
    with closing(sqlite3.connect(database, timeout=15)) as db:
        db.row_factory = sqlite3.Row
        while True:
            try:
                mgr_cfg = settings_getter() if settings_getter else None
                dev_flag = bool(dev_bypass_getter()) if dev_bypass_getter else False
                if notify_next(db, mgr_cfg, dev_flag, mirror=mirror):
                    continue
            except sqlite3.OperationalError:
                pass
            time.sleep(5)
