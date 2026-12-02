"""Reward catalogue, coin ledger and durable redemption email notifications."""
import base64
from contextlib import closing
from email.headerregistry import Address
from email.message import EmailMessage
import os
from pathlib import Path
import re
import secrets
import smtplib
import sqlite3
import ssl
import time


def initialize(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS rewards(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            price INTEGER NOT NULL CHECK(price > 0),
            mime TEXT NOT NULL,
            photo BLOB NOT NULL,
            active INTEGER NOT NULL DEFAULT 1,
            stock INTEGER NOT NULL DEFAULT 1 CHECK(stock >= 0)
        );
        CREATE TRIGGER IF NOT EXISTS fixed_reward_price BEFORE UPDATE OF price ON rewards
            WHEN NEW.price != OLD.price BEGIN SELECT RAISE(ABORT,'fixed price'); END;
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


def balance(db, name):
    return db.execute("""SELECT (SELECT COALESCE(SUM(q.coins),0) FROM progress p JOIN quests q ON q.id=p.quest
        WHERE p.name=? AND p.status='done') - (SELECT COALESCE(SUM(cost),0) FROM redemptions WHERE member=?)""",
                      (name, name)).fetchone()[0]


def dispatch(db, path, body, name, role, field, read_image, problem):
    if path == "/api/rewards" and body is None:
        history = db.execute("""SELECT d.id,d.member,r.title,d.cost,d.created,d.mail FROM redemptions d
            JOIN rewards r ON r.id=d.reward WHERE ?='admin' OR d.member=? ORDER BY d.id DESC""", (role,name))
        result = {"role": role, "balance": balance(db,name), "history": [dict(r) for r in history],
                  "items": [dict(r) for r in db.execute("SELECT id,title,price,stock FROM rewards WHERE active=1 ORDER BY id DESC")]}
        if role == "admin":
            config = db.execute("SELECT host,port,mode,sender,recipient,username FROM mail_config").fetchone()
            result["config"] = dict(config) if config else None
        return result
    if path.startswith("/api/rewards/photo/") and body is None:
        row = db.execute("SELECT mime,photo FROM rewards WHERE id=? AND active=1",(path.rsplit("/",1)[1],)).fetchone()
        if not row:
            raise problem(404,"物品已下架")
        return {"image": "data:"+row["mime"]+";base64,"+base64.b64encode(row["photo"]).decode()}
    if path == "/api/rewards/redeem" and body is not None:
        if role == "reader":
            raise problem(403,"只读账号不能兑换")
        key = field(body,"request",64)
        item = body.get("id")
        if type(item) is not int or not 0 < item <= 2**63-1:
            raise problem(400,"请选择物品")
        prior = db.execute("SELECT reward FROM redemptions WHERE member=? AND request=?", (name,key)).fetchone()
        if prior:
            if prior[0] != item:
                raise problem(409,"兑换请求不一致")
            return {}
        row = db.execute("SELECT price,stock FROM rewards WHERE id=? AND active=1",(item,)).fetchone()
        if not row:
            raise problem(409,"物品已下架")
        if row["stock"] == 0:
            raise problem(409,"奖赏已兑完")
        if balance(db,name) < row["price"]:
            raise problem(409,"铜币不足")
        db.execute("UPDATE rewards SET stock=stock-1 WHERE id=?", (item,))
        db.execute("INSERT INTO redemptions(member,reward,cost,created,request) VALUES(?,?,?,?,?)",
                   (name,item,row["price"],int(time.time()),key))
        return {}
    if role != "admin":
        raise problem(403,"需要管理员权限")
    if path in ("/api/rewards/add", "/api/rewards/stock") and body is not None:
        stock = body.get("stock", 1) if path.endswith("/add") else body.get("stock")
        if type(stock) is not int or not 0 <= stock <= 2**53-1:
            raise problem(400,"库存必须是非负整数")
        if path.endswith("/stock"):
            item, previous = body.get("id"), body.get("previous")
            if type(item) is not int or not 0 < item <= 2**63-1 or type(previous) is not int or not 0 <= previous <= 2**53-1:
                raise problem(400,"请重新选择奖赏")
            if not db.execute("UPDATE rewards SET stock=? WHERE id=? AND active=1 AND stock=?",
                              (stock,item,previous)).rowcount:
                raise problem(409,"库存已变化或奖赏已下架，请刷新后再修改")
            return {}
    if path == "/api/rewards/add" and body is not None:
        price = body.get("price")
        if type(price) is not int or not 1 <= price <= 1000000:
            raise problem(400,"价格须为 1 至 1000000 铜币的整数")
        title = field(body,"title",80)
        mime, data = read_image(body)
        db.execute("INSERT INTO rewards(title,price,mime,photo,stock) VALUES(?,?,?,?,?)",(title,price,mime,data,stock))
        return {}
    if path == "/api/rewards/remove" and body is not None:
        item = body.get("id")
        if type(item) is not int or not 0 < item <= 2**63-1:
            raise problem(400,"请选择物品")
        db.execute("UPDATE rewards SET active=0 WHERE id=?", (item,))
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
    message["Subject"] = f"巡天御风协会 · 奖赏兑换 #{order['id']}"
    message["Message-ID"] = f"<guild-reward-{order['id']}-{order['created']}@{config['sender'].rsplit('@',1)[1]}>"
    message.set_content(f"成员：{order['member']}\n奖赏：{order['title']}\n花费：{order['cost']} 铜币\n请在内部工作台「冒险家协会 → 奖赏与邮件」查看记录。")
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


def notify_next(db, manager_settings=None, dev_bypass=False):
    config = effective_mail_config(db, manager_settings, dev_bypass=dev_bypass)
    if not config or not (config.get("recipient") or "").strip():
        return False
    order = db.execute("""SELECT d.*,r.title FROM redemptions d JOIN rewards r ON d.reward=r.id
        WHERE mail!='sent' AND retry<=? ORDER BY d.id LIMIT 1""", (int(time.time()),)).fetchone()
    if not order:
        return False
    try:
        send_notice(config, order)
        status, retry = "sent", 0
    except (OSError, smtplib.SMTPException, ValueError):
        status, retry = "failed", int(time.time()) + 300
    with db:
        db.execute("UPDATE redemptions SET mail=?,retry=? WHERE id=?", (status, retry, order["id"]))
    return True


def notify_loop(database, settings_getter=None, dev_bypass_getter=None):
    with closing(sqlite3.connect(database, timeout=15)) as db:
        db.row_factory = sqlite3.Row
        while True:
            try:
                mgr_cfg = settings_getter() if settings_getter else None
                dev_flag = bool(dev_bypass_getter()) if dev_bypass_getter else False
                if notify_next(db, mgr_cfg, dev_flag):
                    continue
            except sqlite3.OperationalError:
                pass
            time.sleep(5)
