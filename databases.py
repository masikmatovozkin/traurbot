import re
from datetime import datetime, timezone
import aiosqlite
import discord

from config import CHANNEL_IDS, DB_PATH

SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS users (
    discord_id INTEGER PRIMARY KEY,
    ic_name TEXT,
    static_id TEXT,
    tp_balance INTEGER NOT NULL DEFAULT 0,
    on_vacation INTEGER NOT NULL DEFAULT 0,
    vacation_until TEXT,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS warns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    discord_id INTEGER NOT NULL,
    issued_by INTEGER NOT NULL,
    reason TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS blacklist (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    discord_id INTEGER,
    static_id TEXT,
    ic_name TEXT,
    reason TEXT NOT NULL,
    added_by INTEGER NOT NULL,
    expires_at TEXT,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS archives (
    discord_id INTEGER PRIMARY KEY,
    channel_id INTEGER NOT NULL,
    ic_name TEXT NOT NULL,
    static_id TEXT NOT NULL,
    weekly_hours TEXT NOT NULL,
    last_activity_at TEXT NOT NULL,
    notified_48h INTEGER NOT NULL DEFAULT 0,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS plus_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id INTEGER,
    channel_id INTEGER NOT NULL,
    created_by INTEGER NOT NULL,
    title TEXT NOT NULL,
    time_label TEXT NOT NULL,
    is_open INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS plus_participants (
    event_id INTEGER NOT NULL,
    discord_id INTEGER NOT NULL,
    status TEXT NOT NULL,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (event_id, discord_id),
    FOREIGN KEY (event_id) REFERENCES plus_events(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS vacations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    discord_id INTEGER NOT NULL,
    ic_name TEXT NOT NULL,
    static_id TEXT NOT NULL,
    reason TEXT NOT NULL,
    duration_text TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    reviewed_by INTEGER,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS shop_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    description TEXT NOT NULL,
    price_tp INTEGER NOT NULL,
    stock INTEGER,
    active INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS shop_orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id INTEGER NOT NULL,
    discord_id INTEGER NOT NULL,
    price_tp INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    handled_by INTEGER,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (item_id) REFERENCES shop_items(id)
);

CREATE TABLE IF NOT EXISTS applications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    applicant_id INTEGER NOT NULL,
    channel_id INTEGER,
    ic_name TEXT NOT NULL,
    static_id TEXT NOT NULL,
    hours_per_day TEXT NOT NULL,
    prev_families TEXT NOT NULL,
    why_traur TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    handled_by INTEGER,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
"""


async def init_db() -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.executescript(SCHEMA_SQL)
        await db.commit()


async def ensure_user(
    discord_id: int,
    ic_name: str | None = None,
    static_id: str | None = None,
) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            INSERT INTO users (discord_id, ic_name, static_id)
            VALUES (?, ?, ?)
            ON CONFLICT(discord_id) DO UPDATE SET
                ic_name = COALESCE(excluded.ic_name, users.ic_name),
                static_id = COALESCE(excluded.static_id, users.static_id),
                updated_at = CURRENT_TIMESTAMP
            """,
            (discord_id, ic_name, static_id),
        )
        await db.commit()


def has_any_role(user: discord.abc.User, role_ids: set[int]) -> bool:
    if not isinstance(user, discord.Member):
        return False
    if user.guild_permissions.administrator:
        return True
    return any(r.id in role_ids for r in user.roles)


def slugify(text: str, fallback: str = "item") -> str:
    cleaned = re.sub(r"[^a-zA-Zа-яА-ЯёЁ0-9\s-]", "", text).strip().lower()
    cleaned = re.sub(r"\s+", "-", cleaned)[:24]
    return cleaned or fallback


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def parse_iso_dt(iso_str: str) -> datetime:
    dt = datetime.fromisoformat(iso_str)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


async def send_log_embed(bot: discord.Client, embed: discord.Embed) -> None:
    ch = bot.get_channel(CHANNEL_IDS["logs"])
    if isinstance(ch, discord.TextChannel):
        await ch.send(embed=embed)