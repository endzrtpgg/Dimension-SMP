import sqlite3

DB = sqlite3.connect("dimension_smp.db")
DB.execute("PRAGMA journal_mode=WAL")

DB.executescript("""
CREATE TABLE IF NOT EXISTS settings (
    guild_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    value TEXT NOT NULL,
    PRIMARY KEY (guild_id, name)
);
CREATE TABLE IF NOT EXISTS reaction_roles (
    guild_id INTEGER NOT NULL,
    channel_id INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    emoji TEXT NOT NULL,
    role_id INTEGER NOT NULL,
    PRIMARY KEY (message_id, emoji)
);
CREATE TABLE IF NOT EXISTS ok_scores (
    guild_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    username TEXT NOT NULL,
    count INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (guild_id, user_id)
);
CREATE TABLE IF NOT EXISTS ok_last_user (
    guild_id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS count_state (
    guild_id INTEGER PRIMARY KEY,
    channel_id INTEGER NOT NULL,
    current_number INTEGER NOT NULL DEFAULT 0,
    last_user_id INTEGER
);
CREATE TABLE IF NOT EXISTS count_scores (
    guild_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    username TEXT NOT NULL,
    current_score INTEGER NOT NULL DEFAULT 0,
    high_score INTEGER NOT NULL DEFAULT 0,
    total_score INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (guild_id, user_id)
);
""")
DB.commit()


def get_setting(guild_id: int, name: str):
    row = DB.execute(
        "SELECT value FROM settings WHERE guild_id=? AND name=?",
        (guild_id, name)
    ).fetchone()
    return row[0] if row else None


def set_setting(guild_id: int, name: str, value: str):
    DB.execute("""
        INSERT INTO settings(guild_id, name, value) VALUES(?, ?, ?)
        ON CONFLICT(guild_id, name) DO UPDATE SET value=excluded.value
    """, (guild_id, name, str(value)))
    DB.commit()
