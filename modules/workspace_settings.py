"""Account appearance preferences and shared workspace settings."""
from datetime import date, datetime, timedelta, timezone
import re

import mistune
from flask import Blueprint, g, jsonify, request

from common import current_user, get_db, login_required, now_str

bp = Blueprint("workspace_settings", __name__)
LIGHT_THEMES = frozenset({"silver", "rm-light", "mist", "paw"})
DARK_THEMES = frozenset({"space", "rm-dark", "graphite", "xueli"})
DEFAULT_LIGHT_ACCENT = "#3266c7"
DEFAULT_DARK_ACCENT = "#80aaff"
THEME_MODES = frozenset({"light", "dark", "system"})
BEIJING = timezone(timedelta(hours=8))


def migrate(db):
    """Keep the legacy two-value column and preserve existing dark accounts."""
    db.execute("BEGIN IMMEDIATE")
    try:
        columns = {row[1] for row in db.execute("PRAGMA table_info(members)")}
        if "theme_mode" not in columns:
            db.execute("ALTER TABLE members ADD COLUMN theme_mode TEXT NOT NULL DEFAULT 'light' "
                       "CHECK(theme_mode IN ('light','dark','system'))")
            db.execute("UPDATE members SET theme_mode=ui_theme")
        if "light_theme" not in columns:
            db.execute("ALTER TABLE members ADD COLUMN light_theme TEXT NOT NULL DEFAULT 'silver' "
                       "CHECK(light_theme IN ('silver','rm-light','mist','paw'))")
        if "dark_theme" not in columns:
            db.execute("ALTER TABLE members ADD COLUMN dark_theme TEXT NOT NULL DEFAULT 'space' "
                       "CHECK(dark_theme IN ('space','rm-dark','graphite','xueli'))")
        for name, definition in (
            ("workspace_layout", "TEXT NOT NULL DEFAULT 'classic' CHECK(workspace_layout IN ('classic','clarity'))"),
            ("light_custom", "INTEGER NOT NULL DEFAULT 0 CHECK(light_custom IN (0,1))"),
            ("dark_custom", "INTEGER NOT NULL DEFAULT 0 CHECK(dark_custom IN (0,1))"),
            ("light_accent", "TEXT NOT NULL DEFAULT '#3266c7'"),
            ("dark_accent", "TEXT NOT NULL DEFAULT '#80aaff'"),
        ):
            if name not in columns:
                db.execute(f"ALTER TABLE members ADD COLUMN {name} {definition}")
        db.execute("UPDATE members SET workspace_layout='classic' "
                   "WHERE workspace_layout IS NULL OR workspace_layout NOT IN ('classic','clarity')")
        db.execute("""CREATE TABLE IF NOT EXISTS workspace_countdown (
            id INTEGER PRIMARY KEY CHECK(id=1),
            title TEXT NOT NULL DEFAULT '', target_date TEXT NOT NULL DEFAULT '',
            version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1),
            updated_by INTEGER REFERENCES members(id), updated_at TEXT NOT NULL DEFAULT ''
        )""")
        db.execute("INSERT OR IGNORE INTO workspace_countdown(id) VALUES(1)")
        db.execute("""CREATE TABLE IF NOT EXISTS workspace_quick_links (
            id INTEGER PRIMARY KEY CHECK(id=1),
            markdown TEXT NOT NULL DEFAULT '',
            version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1)
        )""")
        db.execute("INSERT OR IGNORE INTO workspace_quick_links(id) VALUES(1)")
        db.commit()
    except Exception:
        db.rollback()
        raise


def preferences(user=None):
    if user is None:
        return {"theme": "light", "mode": "light", "light_theme": "silver", "dark_theme": "space",
                "light_custom": False, "dark_custom": False,
                "light_accent": DEFAULT_LIGHT_ACCENT, "dark_accent": DEFAULT_DARK_ACCENT}
    return {"theme": user["ui_theme"], "mode": user["theme_mode"],
            "light_theme": user["light_theme"], "dark_theme": user["dark_theme"],
            "light_custom": bool(user["light_custom"]), "dark_custom": bool(user["dark_custom"]),
            "light_accent": user["light_accent"], "dark_accent": user["dark_accent"]}


def theme_context():
    return {"theme_preferences": preferences(current_user())}


class QuickLinksRenderer(mistune.HTMLRenderer):
    SAFE_PROTOCOLS = ("http:", "https:", "mailto:")
    GOOD_DATA_PROTOCOLS = ()

    def link(self, text, url, title=None):
        href = self.sanitize_url(url)
        if href == "#harmful-link":
            return text
        attrs = self.render_attrs({"href": href, "title": title, "target": "_blank", "rel": "noopener noreferrer"})
        return f"<a{attrs}>{text}</a>"

    def image(self, text, url, title=None):
        # Avoid fetching third-party images on every member's dashboard.
        return text

    def heading(self, text, level, **attrs):
        return super().heading(text, min(level + 2, 6))


render_links = mistune.create_markdown(
    renderer=QuickLinksRenderer(escape=True), hard_wrap=True, plugins=["url", "table", "strikethrough"],
)


@bp.get("/api/workspace/quick-links")
@login_required
def dashboard_links():
    row = get_db().execute("SELECT markdown, version FROM workspace_quick_links WHERE id=1").fetchone()
    source = dict(row) if current_user()["role"] == "admin" else {}
    return jsonify(ok=True, html=render_links(row["markdown"]), **source)


@bp.post("/api/workspace/quick-links/preview")
@bp.put("/api/workspace/quick-links")
@login_required
def workspace_quick_links():
    actor = current_user()
    if not actor or actor["role"] != "admin" or actor["must_change_password"]:
        return jsonify(ok=False, error="仅超级管理员可编辑快捷链接"), 403
    data = request.get_json(silent=True)
    markdown = data.get("markdown") if isinstance(data, dict) else None
    if not isinstance(markdown, str) or len(markdown) > 20000 or "\x00" in markdown:
        return jsonify(ok=False, error="请提交不超过 20000 字的 Markdown 文本"), 400
    if not markdown.strip():
        markdown = ""
    html = render_links(markdown)
    if request.method == "POST":
        return jsonify(ok=True, html=html)

    version = data.get("version")
    if type(version) is not int or not 1 <= version <= 9223372036854775807:
        return jsonify(ok=False, error="快捷链接版本无效，请刷新页面"), 400
    db = get_db()
    with db:
        db.execute("BEGIN IMMEDIATE")
        # Authorization and the update must use the same write transaction.
        actor = current_user()
        if not actor or actor["role"] != "admin" or actor["must_change_password"]:
            return jsonify(ok=False, error="管理员身份已变化，请重新登录"), 403
        updated = db.execute("UPDATE workspace_quick_links SET markdown=?, version=version+1 "
                             "WHERE id=1 AND version=?", (markdown, version))
        if not updated.rowcount:
            return jsonify(ok=False, error="其他管理员已更新快捷链接。请先复制当前内容，再刷新页面合并修改。"), 409
    return jsonify(ok=True, html=html, markdown=markdown, version=version + 1)


def beijing_today():
    return datetime.now(BEIJING).date()


def countdown_payload(row, today=None):
    today = today or beijing_today()
    configured = bool(row["title"] and row["target_date"])
    return {"title": row["title"], "target_date": row["target_date"],
            "version": row["version"], "configured": configured,
            "today": today.isoformat(),
            "days_left": (date.fromisoformat(row["target_date"]) - today).days if configured else None}


@bp.route("/api/workspace/countdown", methods=["GET", "PUT"])
@login_required
def workspace_countdown():
    db = get_db()
    if request.method == "GET":
        return jsonify(ok=True, countdown=countdown_payload(
            db.execute("SELECT * FROM workspace_countdown WHERE id=1").fetchone()))
    actor = current_user()
    if actor["role"] != "admin":
        return jsonify(ok=False, error="仅超级管理员可修改目标倒计时"), 403
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or set(data) != {"title", "target_date", "version"}:
        return jsonify(ok=False, error="请提交目标名称、日期及版本"), 400
    title, target, version = data["title"], data["target_date"], data["version"]
    if (not isinstance(title, str) or not isinstance(target, str)
            or type(version) is not int or not 1 <= version <= 9223372036854775807):
        return jsonify(ok=False, error="目标名称、日期或版本格式不正确"), 400
    title = title.strip()
    if len(title) > 80 or any(ord(char) < 32 or ord(char) == 127 for char in title):
        return jsonify(ok=False, error="目标名称最长 80 字且不能含控制字符"), 400
    if bool(title) != bool(target):
        return jsonify(ok=False, error="请同时填写目标名称和日期，或同时清空以隐藏横幅"), 400
    if target:
        try:
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", target, flags=re.ASCII):
                raise ValueError()
            date.fromisoformat(target)
        except ValueError:
            return jsonify(ok=False, error="请选择有效的目标日期"), 400
    db.execute("BEGIN IMMEDIATE")
    try:
        previous = db.execute("SELECT * FROM workspace_countdown WHERE id=1").fetchone()
        if previous["version"] != version:
            db.rollback()
            return jsonify(ok=False, error="目标已由其他管理员修改，请刷新后重新确认",
                           countdown=countdown_payload(previous)), 409
        db.execute("UPDATE workspace_countdown SET title=?,target_date=?,version=version+1,"
                   "updated_by=?,updated_at=? WHERE id=1", (title, target, actor["id"], now_str()))
        row = db.execute("SELECT * FROM workspace_countdown WHERE id=1").fetchone()
        db.commit()
    except Exception:
        db.rollback()
        raise
    # The common request audit records actor, endpoint and success/failure. Add
    # changed configuration metadata without logging free-text user content.
    if hasattr(g, "audit_details"):
        g.audit_details["countdown"] = {
            "previous_date": previous["target_date"], "target_date": target,
            "previous_version": version, "version": row["version"],
            "title_changed": previous["title"] != title, "configured": bool(target),
        }
    return jsonify(ok=True, countdown=countdown_payload(row))
