"""Хранилище: пользователи, события (для статистики) и отложенные сообщения."""
import os
import time

import aiosqlite

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    user_id     INTEGER PRIMARY KEY,
    username    TEXT,
    first_name  TEXT,
    funnel      TEXT,
    source      TEXT,
    survey      TEXT,
    paid_at     REAL,
    blocked     INTEGER DEFAULT 0,
    created_at  REAL
);
CREATE TABLE IF NOT EXISTS events (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id  INTEGER,
    funnel   TEXT,
    event    TEXT,
    value    TEXT,
    ts       REAL
);
CREATE INDEX IF NOT EXISTS events_event ON events(event);
CREATE TABLE IF NOT EXISTS jobs (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id  INTEGER,
    kind     TEXT,
    run_at   REAL,
    sales    INTEGER DEFAULT 1,
    done     INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS jobs_due ON jobs(done, run_at);
"""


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
        await self.conn.executescript(SCHEMA)
        await self.conn.commit()

    async def close(self):
        if self.conn:
            await self.conn.close()

    # ── пользователи ──
    async def get_user(self, user_id: int):
        cur = await self.conn.execute("SELECT * FROM users WHERE user_id=?", (user_id,))
        return await cur.fetchone()

    async def upsert_user(self, user_id: int, username: str | None, first_name: str | None,
                          funnel: str, source: str) -> bool:
        """Создать или перезапустить пользователя в воронке. True — если пользователь новый."""
        existing = await self.get_user(user_id)
        if existing is None:
            await self.conn.execute(
                "INSERT INTO users(user_id, username, first_name, funnel, source, created_at)"
                " VALUES (?,?,?,?,?,?)",
                (user_id, username, first_name, funnel, source, self.clock()))
        else:
            await self.conn.execute(
                "UPDATE users SET username=?, first_name=?, funnel=?, source=?, blocked=0 WHERE user_id=?",
                (username, first_name, funnel, source, user_id))
        await self.conn.commit()
        return existing is None

    async def set_survey(self, user_id: int, answer: str):
        await self.conn.execute("UPDATE users SET survey=? WHERE user_id=?", (answer, user_id))
        await self.conn.commit()

    async def mark_paid(self, user_id: int) -> bool:
        """Отметить оплату. True — если это первая оплата (не повтор)."""
        cur = await self.conn.execute(
            "UPDATE users SET paid_at=? WHERE user_id=? AND paid_at IS NULL", (self.clock(), user_id))
        await self.conn.commit()
        return cur.rowcount > 0

    async def mark_blocked(self, user_id: int):
        await self.conn.execute("UPDATE users SET blocked=1 WHERE user_id=?", (user_id,))
        await self.conn.execute("UPDATE jobs SET done=1 WHERE user_id=? AND done=0", (user_id,))
        await self.conn.commit()

    async def reset_user(self, user_id: int):
        for table in ("users", "events", "jobs"):
            await self.conn.execute(f"DELETE FROM {table} WHERE user_id=?", (user_id,))
        await self.conn.commit()

    # ── события ──
    async def log(self, user_id: int, funnel: str | None, event: str, value: str | None = None):
        await self.conn.execute(
            "INSERT INTO events(user_id, funnel, event, value, ts) VALUES (?,?,?,?,?)",
            (user_id, funnel, event, value, self.clock()))
        await self.conn.commit()

    async def has_event(self, user_id: int, event: str) -> bool:
        """Было ли событие после последнего запуска воронки."""
        cur = await self.conn.execute(
            "SELECT 1 FROM events WHERE user_id=? AND event=? AND id > COALESCE("
            "(SELECT MAX(id) FROM events WHERE user_id=? AND event='start'), 0) LIMIT 1",
            (user_id, event, user_id))
        return await cur.fetchone() is not None

    # ── отложенные сообщения ──
    async def schedule(self, user_id: int, kind: str, delay_seconds: float, sales: bool = True):
        # одно и то же сообщение не ставим дважды
        await self.conn.execute(
            "UPDATE jobs SET done=1 WHERE user_id=? AND kind=? AND done=0", (user_id, kind))
        await self.conn.execute(
            "INSERT INTO jobs(user_id, kind, run_at, sales) VALUES (?,?,?,?)",
            (user_id, kind, self.clock() + delay_seconds, int(sales)))
        await self.conn.commit()

    async def cancel_jobs(self, user_id: int, sales_only: bool = False):
        q = "UPDATE jobs SET done=1 WHERE user_id=? AND done=0"
        if sales_only:
            q += " AND sales=1"
        await self.conn.execute(q, (user_id,))
        await self.conn.commit()

    async def due_jobs(self):
        cur = await self.conn.execute(
            "SELECT * FROM jobs WHERE done=0 AND run_at<=? ORDER BY run_at LIMIT 100",
            (self.clock(),))
        return await cur.fetchall()

    async def finish_job(self, job_id: int):
        await self.conn.execute("UPDATE jobs SET done=1 WHERE id=?", (job_id,))
        await self.conn.commit()

    # ── статистика ──
    async def funnel_counts(self, since: float = 0):
        """{(funnel, event): число уникальных пользователей}"""
        cur = await self.conn.execute(
            "SELECT funnel, event, COUNT(DISTINCT user_id) AS n FROM events WHERE ts>=? GROUP BY funnel, event",
            (since,))
        return {(r["funnel"], r["event"]): r["n"] for r in await cur.fetchall()}

    async def source_counts(self, since: float = 0):
        cur = await self.conn.execute(
            "SELECT u.source AS source,"
            " COUNT(DISTINCT e.user_id) AS starts,"
            " COUNT(DISTINCT CASE WHEN u.paid_at IS NOT NULL THEN u.user_id END) AS paid"
            " FROM events e JOIN users u ON u.user_id=e.user_id"
            " WHERE e.event='start' AND e.ts>=? GROUP BY u.source ORDER BY starts DESC", (since,))
        return await cur.fetchall()

    async def survey_counts(self, since: float = 0):
        cur = await self.conn.execute(
            "SELECT funnel, value, COUNT(DISTINCT user_id) AS n FROM events"
            " WHERE event='survey' AND ts>=? GROUP BY funnel, value ORDER BY n DESC", (since,))
        return await cur.fetchall()
