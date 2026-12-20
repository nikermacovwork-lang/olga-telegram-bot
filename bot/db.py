"""Хранилище: пользователи, теги, покупки, события (для статистики) и отложенные сообщения."""
import json
import os
import time

import aiosqlite

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    user_id     INTEGER PRIMARY KEY,
    username    TEXT,
    first_name  TEXT,
    scenario    TEXT,
    source      TEXT,
    state       TEXT,
    form        TEXT,
    blocked     INTEGER DEFAULT 0,
    created_at  REAL
);
CREATE TABLE IF NOT EXISTS tags (
    user_id  INTEGER,
    tag      TEXT,
    ts       REAL,
    PRIMARY KEY (user_id, tag)
);
CREATE TABLE IF NOT EXISTS purchases (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id   INTEGER,
    product   TEXT,
    amount    INTEGER,
    scenario  TEXT,
    source    TEXT,
    ts        REAL,
    UNIQUE (user_id, product)
);
CREATE TABLE IF NOT EXISTS events (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id   INTEGER,
    scenario  TEXT,
    event     TEXT,
    value     TEXT,
    ts        REAL
);
CREATE INDEX IF NOT EXISTS events_event ON events(event);
CREATE TABLE IF NOT EXISTS jobs (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id  INTEGER,
    kind     TEXT,
    arg      TEXT,
    run_at   REAL,
    done     INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS jobs_due ON jobs(done, run_at);
CREATE TABLE IF NOT EXISTS admin_links (
    admin_msg_id  INTEGER,
    admin_id      INTEGER,
    user_id       INTEGER,
    PRIMARY KEY (admin_id, admin_msg_id)
);
"""

# колонки, которых могло не быть в базе первой версии бота
MIGRATIONS = {
    "users": {"scenario": "TEXT", "state": "TEXT", "form": "TEXT"},
    "events": {"scenario": "TEXT"},
    "jobs": {"arg": "TEXT"},
}


class DB:
    def __init__(self, path: str):
        self.path = path
        self.conn: aiosqlite.Connection | None = None
        self.clock = time.time  # в тестах подменяется, чтобы «перематывать» время

    async def connect(self):
        if self.path != ":memory:":
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        self.conn = await aiosqlite.connect(self.path)
        self.conn.row_factory = aiosqlite.Row
        await self._migrate_old_tables()
        await self.conn.executescript(SCHEMA)
        await self.conn.commit()

    async def _migrate_old_tables(self):
        for table, cols in MIGRATIONS.items():
            cur = await self.conn.execute(f"PRAGMA table_info({table})")
            existing = {r[1] for r in await cur.fetchall()}
            if not existing:
                continue
            for col, typ in cols.items():
                if col not in existing:
                    await self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
        await self.conn.commit()

    async def close(self):
        if self.conn:
            await self.conn.close()

    # ── пользователи ──
    async def get_user(self, user_id: int):
        cur = await self.conn.execute("SELECT * FROM users WHERE user_id=?", (user_id,))
        return await cur.fetchone()

    async def upsert_user(self, user_id: int, username: str | None, first_name: str | None,
                          scenario: str | None = None, source: str | None = None) -> bool:
        """Создать пользователя или обновить имя. Сценарий/источник меняются, только если переданы.
        True — если пользователь новый."""
        existing = await self.get_user(user_id)
        if existing is None:
            await self.conn.execute(
                "INSERT INTO users(user_id, username, first_name, scenario, source, created_at)"
                " VALUES (?,?,?,?,?,?)",
                (user_id, username, first_name, scenario, source or "direct", self.clock()))
        else:
            await self.conn.execute(
                "UPDATE users SET username=?, first_name=?, blocked=0,"
                " scenario=COALESCE(?, scenario), source=COALESCE(?, source) WHERE user_id=?",
                (username, first_name, scenario, source, user_id))
        await self.conn.commit()
        return existing is None

    async def set_state(self, user_id: int, state: str | None, form: dict | None = None):
        await self.conn.execute(
            "UPDATE users SET state=?, form=COALESCE(?, form) WHERE user_id=?",
            (state, json.dumps(form, ensure_ascii=False) if form is not None else None, user_id))
        await self.conn.commit()

    async def get_form(self, user_id: int) -> dict:
        u = await self.get_user(user_id)
        return json.loads(u["form"]) if u and u["form"] else {}

    async def mark_blocked(self, user_id: int):
        await self.conn.execute("UPDATE users SET blocked=1 WHERE user_id=?", (user_id,))
        await self.conn.execute("UPDATE jobs SET done=1 WHERE user_id=? AND done=0", (user_id,))
        await self.conn.commit()

    async def reset_user(self, user_id: int):
        for table in ("users", "events", "jobs", "tags", "purchases"):
            await self.conn.execute(f"DELETE FROM {table} WHERE user_id=?", (user_id,))
        await self.conn.commit()

    # ── теги ──
    async def add_tag(self, user_id: int, tag: str):
        await self.conn.execute(
            "INSERT OR IGNORE INTO tags(user_id, tag, ts) VALUES (?,?,?)", (user_id, tag, self.clock()))
        await self.conn.commit()

    async def remove_tag(self, user_id: int, tag: str):
        await self.conn.execute("DELETE FROM tags WHERE user_id=? AND tag=?", (user_id, tag))
        await self.conn.commit()

    async def get_tags(self, user_id: int) -> set[str]:
        cur = await self.conn.execute("SELECT tag FROM tags WHERE user_id=?", (user_id,))
        return {r[0] for r in await cur.fetchall()}

    async def tag_counts(self):
        cur = await self.conn.execute("SELECT tag, COUNT(*) AS n FROM tags GROUP BY tag")
        return {r["tag"]: r["n"] for r in await cur.fetchall()}

    # ── покупки ──
    async def add_purchase(self, user_id: int, product: str, amount: int,
                           scenario: str | None, source: str | None) -> bool:
        """True — если это первая покупка продукта (не повтор)."""
        cur = await self.conn.execute(
            "INSERT OR IGNORE INTO purchases(user_id, product, amount, scenario, source, ts)"
            " VALUES (?,?,?,?,?,?)", (user_id, product, amount, scenario, source, self.clock()))
        await self.conn.commit()
        return cur.rowcount > 0

    async def has_purchase(self, user_id: int, product: str) -> bool:
        cur = await self.conn.execute(
            "SELECT 1 FROM purchases WHERE user_id=? AND product=?", (user_id, product))
        return await cur.fetchone() is not None

    async def purchase_stats(self, since: float = 0):
        cur = await self.conn.execute(
            "SELECT product, COUNT(*) AS n, SUM(amount) AS revenue FROM purchases"
            " WHERE ts>=? GROUP BY product", (since,))
        return {r["product"]: (r["n"], r["revenue"] or 0) for r in await cur.fetchall()}

    async def purchases_by(self, column: str, since: float = 0):
        assert column in ("scenario", "source")
        cur = await self.conn.execute(
            f"SELECT {column} AS k, product, COUNT(*) AS n FROM purchases WHERE ts>=?"
            f" AND amount>0 GROUP BY {column}, product", (since,))
        return await cur.fetchall()

    # ── события ──
    async def log(self, user_id: int, scenario: str | None, event: str, value: str | None = None):
        await self.conn.execute(
            "INSERT INTO events(user_id, scenario, event, value, ts) VALUES (?,?,?,?,?)",
            (user_id, scenario, event, value, self.clock()))
        await self.conn.commit()

    async def event_counts(self, since: float = 0):
        """{(scenario, event): число уникальных пользователей}"""
        cur = await self.conn.execute(
            "SELECT scenario, event, COUNT(DISTINCT user_id) AS n FROM events WHERE ts>=?"
            " GROUP BY scenario, event", (since,))
        return {(r["scenario"], r["event"]): r["n"] for r in await cur.fetchall()}

    async def starts_by_source(self, since: float = 0):
        cur = await self.conn.execute(
            "SELECT value AS source, COUNT(DISTINCT user_id) AS n FROM events"
            " WHERE event='start' AND ts>=? GROUP BY value ORDER BY n DESC", (since,))
        return await cur.fetchall()

    # ── отложенные сообщения ──
    async def schedule(self, user_id: int, kind: str, delay_seconds: float, arg: str | None = None):
        """Поставить сообщение. Такое же (kind+arg), ещё не отправленное, заменяется."""
        await self.conn.execute(
            "UPDATE jobs SET done=1 WHERE user_id=? AND kind=? AND COALESCE(arg,'')=COALESCE(?, '') AND done=0",
            (user_id, kind, arg))
        await self.conn.execute(
            "INSERT INTO jobs(user_id, kind, arg, run_at) VALUES (?,?,?,?)",
            (user_id, kind, arg, self.clock() + delay_seconds))
        await self.conn.commit()

    async def has_job(self, user_id: int, kind: str, arg: str | None = None) -> bool:
        cur = await self.conn.execute(
            "SELECT 1 FROM jobs WHERE user_id=? AND kind=? AND COALESCE(arg,'')=COALESCE(?, '') AND done=0",
            (user_id, kind, arg))
        return await cur.fetchone() is not None

    async def cancel_jobs(self, user_id: int, kinds: tuple[str, ...] | None = None, arg: str | None = None):
        q, params = "UPDATE jobs SET done=1 WHERE user_id=? AND done=0", [user_id]
        if kinds:
            q += f" AND kind IN ({','.join('?' * len(kinds))})"
            params += list(kinds)
        if arg is not None:
            q += " AND arg=?"
            params.append(arg)
        await self.conn.execute(q, params)
        await self.conn.commit()

    async def due_jobs(self):
        cur = await self.conn.execute(
            "SELECT * FROM jobs WHERE done=0 AND run_at<=? ORDER BY run_at LIMIT 100", (self.clock(),))
        return await cur.fetchall()

    async def finish_job(self, job_id: int):
        await self.conn.execute("UPDATE jobs SET done=1 WHERE id=?", (job_id,))
        await self.conn.commit()

    # ── связь «сообщение у админа → покупательница» (для ответа reply) ──
    async def link_admin_message(self, admin_id: int, admin_msg_id: int, user_id: int):
        await self.conn.execute(
            "INSERT OR REPLACE INTO admin_links(admin_msg_id, admin_id, user_id) VALUES (?,?,?)",
            (admin_msg_id, admin_id, user_id))
        await self.conn.commit()

    async def user_for_admin_message(self, admin_id: int, admin_msg_id: int) -> int | None:
        cur = await self.conn.execute(
            "SELECT user_id FROM admin_links WHERE admin_id=? AND admin_msg_id=?", (admin_id, admin_msg_id))
        r = await cur.fetchone()
        return r[0] if r else None
