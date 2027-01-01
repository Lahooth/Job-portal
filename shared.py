from datetime import datetime, timedelta, timezone
import math
import os
import re
import sqlite3

try:
    import psycopg2
    from psycopg2.extras import RealDictCursor
except ImportError:  # pragma: no cover
    psycopg2 = None
    RealDictCursor = None

SECRET_KEY = os.environ.get("FLASK_SECRET_KEY", "dev-secret-change-me")
HR_PASSCODE = os.environ.get("HR_PASSCODE", "hr123")
ADMIN_PASSCODE = os.environ.get("ADMIN_PASSCODE", "admin123")

DATABASE_URL = (os.environ.get("DATABASE_URL") or "").strip()
SQLITE_PATH = os.environ.get("SQLITE_PATH", "portal.db")

SLA_WORKING_DAYS = 3
PENALTY_PER_STRIKE_INR = 500
FINE_CAP_INR = 2000

BASE_CSS = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>KILCK</title>
  <style>
    :root {
      --bg: #0b0f17;
      --panel: #121826;
      --border: #253047;
      --text: #e5e7eb;
      --muted: #9ca3af;
      --accent: #ef4444;
      --err: #f87171;
      --ok: #34d399;
      --warn: #fbbf24;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
      background: var(--bg);
      color: var(--text);
      padding: 20px;
    }
    nav {
      display: flex;
      justify-content: space-between;
      align-items: center;
      flex-wrap: wrap;
      gap: 12px;
      padding: 12px 16px;
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: 12px;
      margin-bottom: 20px;
    }
    .brand {
      display: inline-flex;
      align-items: center;
      gap: 8px;
      color: var(--text);
      text-decoration: none;
      font-weight: 700;
      letter-spacing: 0.04em;
    }
    .brand-dot {
      width: 10px;
      height: 10px;
      border-radius: 999px;
      background: var(--accent);
      display: inline-block;
    }
    .brand-sub { color: var(--muted); font-size: 12px; font-weight: 600; }
    .nav-links { display: flex; gap: 14px; flex-wrap: wrap; }
    .nav-links a { color: var(--text); text-decoration: none; font-size: 14px; }
    .nav-links a:hover { color: var(--accent); }
    h1, h2, h3 { margin-top: 0; }
    .muted { color: var(--muted); font-size: 14px; }
    .card {
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 16px;
      margin-bottom: 12px;
    }
    .grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
      gap: 10px;
    }
    input, select, textarea, button {
      width: 100%;
      padding: 10px 12px;
      border-radius: 8px;
      border: 1px solid var(--border);
      background: #0d1320;
      color: var(--text);
      font-size: 14px;
    }
    button {
      background: var(--accent);
      border-color: var(--accent);
      color: #fff;
      font-weight: 600;
      cursor: pointer;
    }
    .msg {
      background: rgba(52, 211, 153, 0.12);
      border: 1px solid var(--ok);
      color: #a7f3d0;
      padding: 10px 14px;
      border-radius: 10px;
      margin-bottom: 14px;
    }
    .warn {
      background: rgba(251, 191, 36, 0.12);
      border: 1px solid var(--warn);
      color: #fde68a;
      padding: 10px 14px;
      border-radius: 10px;
    }
    .err {
      background: rgba(248, 113, 113, 0.12);
      border: 1px solid var(--err);
      color: #fecaca;
      padding: 10px 14px;
      border-radius: 10px;
      margin-bottom: 14px;
    }
    a { color: #93c5fd; }
  </style>
</head>
<body>
"""


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def add_working_days(start: datetime, days: int) -> datetime:
    current = start
    remaining = max(0, int(days))
    while remaining > 0:
        current += timedelta(days=1)
        if current.weekday() < 5:
            remaining -= 1
    return current


def haversine_km(lat1, lon1, lat2, lon2) -> float | None:
    if None in (lat1, lon1, lat2, lon2):
        return None
    r_km = 6371.0
    p1, p2 = math.radians(float(lat1)), math.radians(float(lat2))
    dp = math.radians(float(lat2) - float(lat1))
    dl = math.radians(float(lon2) - float(lon1))
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return r_km * (2 * math.atan2(math.sqrt(a), math.sqrt(1 - a)))


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts)
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def _convert_sql_qmarks(sql: str) -> str:
    return re.sub(r"\?", "%s", sql)


class _PgCursorWrapper:
    def __init__(self, cursor):
        self._cursor = cursor

    def fetchone(self):
        row = self._cursor.fetchone()
        return dict(row) if row is not None else None

    def fetchall(self):
        return [dict(r) for r in self._cursor.fetchall()]

    @property
    def rowcount(self):
        return self._cursor.rowcount


class _PgConnectionWrapper:
    """Thin DB-API wrapper so `?` placeholders and `.execute()` match SQLite."""

    def __init__(self, conn):
        self._conn = conn

    def execute(self, sql: str, params=()):
        cur = self._conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(_convert_sql_qmarks(sql), params)
        return _PgCursorWrapper(cur)

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        self._conn.close()


def connect_db():
    if DATABASE_URL:
        if psycopg2 is None:
            raise RuntimeError("DATABASE_URL is set, but psycopg2 is not installed.")
        dsn = DATABASE_URL
        if dsn.startswith("postgres://"):
            dsn = "postgresql://" + dsn[len("postgres://") :]
        conn = psycopg2.connect(dsn, sslmode="require")
        return _PgConnectionWrapper(conn)

    conn = sqlite3.connect(SQLITE_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def init_db() -> None:
    conn = connect_db()
    is_pg = isinstance(conn, _PgConnectionWrapper)
    try:
        if is_pg:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS jobs (
                    id SERIAL PRIMARY KEY,
                    title TEXT NOT NULL,
                    company TEXT NOT NULL,
                    country TEXT NOT NULL,
                    state TEXT NOT NULL,
                    city TEXT NOT NULL,
                    area TEXT NOT NULL,
                    lat DOUBLE PRECISION,
                    lon DOUBLE PRECISION,
                    salary_currency TEXT NOT NULL,
                    salary_min INTEGER NOT NULL,
                    salary_max INTEGER NOT NULL,
                    salary_period TEXT NOT NULL,
                    skills TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'open',
                    closed_reason TEXT,
                    closed_at TEXT
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS applications (
                    id SERIAL PRIMARY KEY,
                    job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
                    candidate_name TEXT NOT NULL,
                    candidate_email TEXT NOT NULL,
                    candidate_skills TEXT NOT NULL,
                    resume_note TEXT,
                    status TEXT NOT NULL DEFAULT 'pending',
                    rejection_reason TEXT,
                    applied_at TEXT NOT NULL,
                    response_due TEXT NOT NULL,
                    responded_at TEXT
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS company_strikes (
                    company TEXT PRIMARY KEY,
                    strikes INTEGER NOT NULL DEFAULT 0,
                    unpaid_penalty_inr INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS penalty_payments (
                    id SERIAL PRIMARY KEY,
                    company TEXT NOT NULL,
                    amount_inr INTEGER NOT NULL,
                    payment_ref TEXT NOT NULL,
                    cleared_by TEXT NOT NULL,
                    paid_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                ALTER TABLE jobs
                ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT 'open'
                """
            )
            conn.execute(
                """
                ALTER TABLE jobs
                ADD COLUMN IF NOT EXISTS closed_reason TEXT
                """
            )
            conn.execute(
                """
                ALTER TABLE jobs
                ADD COLUMN IF NOT EXISTS closed_at TEXT
                """
            )
        else:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS jobs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    company TEXT NOT NULL,
                    country TEXT NOT NULL,
                    state TEXT NOT NULL,
                    city TEXT NOT NULL,
                    area TEXT NOT NULL,
                    lat REAL,
                    lon REAL,
                    salary_currency TEXT NOT NULL,
                    salary_min INTEGER NOT NULL,
                    salary_max INTEGER NOT NULL,
                    salary_period TEXT NOT NULL,
                    skills TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'open',
                    closed_reason TEXT,
                    closed_at TEXT
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS applications (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
                    candidate_name TEXT NOT NULL,
                    candidate_email TEXT NOT NULL,
                    candidate_skills TEXT NOT NULL,
                    resume_note TEXT,
                    status TEXT NOT NULL DEFAULT 'pending',
                    rejection_reason TEXT,
                    applied_at TEXT NOT NULL,
                    response_due TEXT NOT NULL,
                    responded_at TEXT
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS company_strikes (
                    company TEXT PRIMARY KEY,
                    strikes INTEGER NOT NULL DEFAULT 0,
                    unpaid_penalty_inr INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS penalty_payments (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    company TEXT NOT NULL,
                    amount_inr INTEGER NOT NULL,
                    payment_ref TEXT NOT NULL,
                    cleared_by TEXT NOT NULL,
                    paid_at TEXT NOT NULL
                )
                """
            )
            cols = {c["name"] for c in conn.execute("PRAGMA table_info(jobs)").fetchall()}
            if "status" not in cols:
                conn.execute("ALTER TABLE jobs ADD COLUMN status TEXT NOT NULL DEFAULT 'open'")
            if "closed_reason" not in cols:
                conn.execute("ALTER TABLE jobs ADD COLUMN closed_reason TEXT")
            if "closed_at" not in cols:
                conn.execute("ALTER TABLE jobs ADD COLUMN closed_at TEXT")
        conn.commit()
    finally:
        conn.close()


def sync_overdue_strikes(conn=None) -> None:
    owns_conn = conn is None
    if owns_conn:
        conn = connect_db()
    try:
        now = utc_now()
        rows = conn.execute(
            """
            SELECT a.id, a.response_due, j.company
            FROM applications a
            JOIN jobs j ON j.id = a.job_id
            WHERE a.status = 'pending'
            """
        ).fetchall()

        overdue_by_company: dict[str, int] = {}
        for row in rows:
            due_dt = _parse_iso(row["response_due"])
            if due_dt and now > due_dt:
                company = row["company"]
                overdue_by_company[company] = overdue_by_company.get(company, 0) + 1

        for company, overdue_count in overdue_by_company.items():
            existing = conn.execute(
                "SELECT strikes, unpaid_penalty_inr FROM company_strikes WHERE company = ?",
                (company,),
            ).fetchone()
            prev_strikes = int(existing["strikes"]) if existing else 0
            prev_unpaid = int(existing["unpaid_penalty_inr"]) if existing else 0

            if overdue_count > prev_strikes:
                delta = overdue_count - prev_strikes
                new_strikes = overdue_count
                new_unpaid = min(FINE_CAP_INR, prev_unpaid + delta * PENALTY_PER_STRIKE_INR)
                now_iso = now.isoformat(timespec="seconds")
                if existing:
                    conn.execute(
                        """
                        UPDATE company_strikes
                        SET strikes = ?, unpaid_penalty_inr = ?, updated_at = ?
                        WHERE company = ?
                        """,
                        (new_strikes, new_unpaid, now_iso, company),
                    )
                else:
                    conn.execute(
                        """
                        INSERT INTO company_strikes (company, strikes, unpaid_penalty_inr, updated_at)
                        VALUES (?, ?, ?, ?)
                        """,
                        (company, new_strikes, new_unpaid, now_iso),
                    )
        if overdue_by_company:
            conn.commit()
    finally:
        if owns_conn:
            conn.close()
