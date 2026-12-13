"""Stable association ownership shared by tavern accounts and Manager members."""

REGISTRY_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS guild_files(
        id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS manager_identities(
        member_id INTEGER PRIMARY KEY, owner TEXT UNIQUE NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS guild_closed_claims(
        file_id INTEGER NOT NULL, quest INTEGER NOT NULL, title TEXT NOT NULL, former_status TEXT NOT NULL,
        reason TEXT NOT NULL, actor TEXT NOT NULL, closed INTEGER NOT NULL,
        note TEXT, review_note TEXT, image BLOB, mime TEXT, original TEXT NOT NULL, id INTEGER PRIMARY KEY)""",
    """CREATE INDEX IF NOT EXISTS guild_closed_claims_by_owner ON guild_closed_claims(file_id,quest,id)""",
    """CREATE TRIGGER IF NOT EXISTS guild_file_create AFTER INSERT ON users BEGIN
        INSERT INTO guild_files(username) VALUES(NEW.name);
    END""",
    """CREATE TRIGGER IF NOT EXISTS guild_file_rename AFTER UPDATE OF name ON users BEGIN
        UPDATE guild_files SET username=NEW.name WHERE username=OLD.name;
    END""",
    """CREATE TRIGGER IF NOT EXISTS guild_file_delete AFTER DELETE ON users BEGIN
        DELETE FROM guild_closed_claims WHERE file_id=(SELECT id FROM guild_files WHERE username=OLD.name);
        DELETE FROM guild_files WHERE username=OLD.name;
    END""",
    """CREATE TRIGGER IF NOT EXISTS guild_manager_file_create AFTER INSERT ON manager_identities BEGIN
        INSERT INTO guild_files(username) VALUES(NEW.owner);
    END""",
)


def initialize_registry(db):
    for statement in REGISTRY_SCHEMA:
        db.execute(statement)
    if db.execute("SELECT 1 FROM users u JOIN manager_identities m ON m.owner=u.name LIMIT 1").fetchone():
        raise RuntimeError("协会档案迁移发现内外部账号共用同一旧标识，请先核对记录归属")
    db.execute("""INSERT INTO guild_files(username)
        SELECT name FROM users WHERE name NOT IN (SELECT username FROM guild_files)""")
    db.execute("""INSERT INTO guild_files(username)
        SELECT owner FROM manager_identities WHERE owner NOT IN (SELECT username FROM guild_files)""")


def file_id(db, owner):
    row = db.execute("SELECT id FROM guild_files WHERE username=?", (owner,)).fetchone()
    return row[0] if row else None


def has_stable_ownership(db):
    return any(column[1] == "file_id" for column in db.execute("PRAGMA table_info(progress)"))


def _replace_owner_key(db, table, owner_column, columns, definition):
    if db.execute(f"""SELECT 1 FROM {table} record LEFT JOIN guild_files f ON f.username=record.{owner_column}
                      WHERE f.id IS NULL LIMIT 1""").fetchone():
        raise RuntimeError(f"协会档案迁移发现 {table} 有无法归属的历史记录，请先核对")
    sequence = db.execute("SELECT seq FROM sqlite_sequence WHERE name=?", (table,)).fetchone()
    legacy = f"legacy_{table}"
    db.execute(f"ALTER TABLE {table} RENAME TO {legacy}")
    db.execute(f"CREATE TABLE {table} ({definition})")
    values = ",".join(f"record.{column}" for column in columns.split(","))
    db.execute(f"""INSERT INTO {table}(file_id,{columns})
                   SELECT f.id,{values} FROM {legacy} record JOIN guild_files f ON f.username=record.{owner_column}""")
    db.execute(f"DROP TABLE {legacy}")
    if sequence is not None:
        db.execute("DELETE FROM sqlite_sequence WHERE name=?", (table,))
        db.execute("INSERT INTO sqlite_sequence(name,seq) VALUES(?,?)", (table, sequence[0]))


def migrate_ownership(db):
    """Replace the legacy name keys in one transaction, preserving all public IDs."""
    _replace_owner_key(db, "progress", "name", "quest,status,updated,awarded_coins", """
        file_id INTEGER NOT NULL REFERENCES guild_files(id),
        quest INTEGER NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('taken','submitted','done')),
        updated INTEGER NOT NULL,
        awarded_coins INTEGER CHECK(awarded_coins >= 0),
        PRIMARY KEY(file_id,quest)
    """)
    _replace_owner_key(db, "submissions", "name",
                       "id,quest,note,mime,image,submitted_at,review_status,review_note,"
                       "reviewed_by_id,reviewed_by_name,reviewed_at,revision", """
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        file_id INTEGER NOT NULL REFERENCES guild_files(id),
        quest INTEGER NOT NULL, note TEXT NOT NULL, mime TEXT NOT NULL, image BLOB NOT NULL,
        submitted_at INTEGER NOT NULL DEFAULT 0,
        review_status TEXT NOT NULL DEFAULT 'pending' CHECK(review_status IN ('pending','approved','rejected')),
        review_note TEXT NOT NULL DEFAULT '', reviewed_by_id INTEGER,
        reviewed_by_name TEXT NOT NULL DEFAULT '', reviewed_at INTEGER,
        revision INTEGER NOT NULL DEFAULT 0,
        UNIQUE(file_id,quest)
    """)
    _replace_owner_key(db, "redemptions", "member",
                       "id,reward,cost,created,request,mail,retry,status,revision,requested_reward,"
                       "cancel_reason,cancel_recipient", """
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        file_id INTEGER NOT NULL REFERENCES guild_files(id),
        reward INTEGER NOT NULL, cost INTEGER NOT NULL, created INTEGER NOT NULL, request TEXT NOT NULL,
        mail TEXT NOT NULL DEFAULT 'pending', retry INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL DEFAULT 'approved' CHECK(status IN ('pending','approved','cancelled')),
        revision INTEGER NOT NULL DEFAULT 0, requested_reward INTEGER,
        cancel_reason TEXT NOT NULL DEFAULT '', cancel_recipient TEXT NOT NULL DEFAULT '',
        UNIQUE(file_id,request)
    """)
    db.execute("CREATE INDEX idx_guild_progress_quest ON progress(quest)")
    db.execute("CREATE INDEX idx_redemptions_reward ON redemptions(reward)")
    db.execute("CREATE INDEX idx_redemptions_status ON redemptions(status,id DESC)")
