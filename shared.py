import math
import os
import sqlite3
from datetime import datetime, timedelta, timezone

try:
    import psycopg2
    import psycopg2.extras
except ImportError:
    psycopg2 = None

SECRET_KEY = os.environ.get("FLASK_SECRET_KEY", "dev-only-change-me")
HR_PASSCODE = os.environ.get("HR_PASSCODE", "hr123")
ADMIN_PASSCODE = os.environ.get("ADMIN_PASSCODE", "admin123")
DB_PATH = os.environ.get("PORTAL_DB_PATH", "portal.db")
DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
FINE_CAP_INR = int(os.environ.get("FINE_CAP_INR", "5000"))

USE_POSTGRES = bool(DATABASE_URL)

BASE_CSS = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>KILCK</title>
  <meta name="theme-color" content="#d5001c">
  <link rel="manifest" href="/static/manifest.json">
  <link rel="icon" type="image/png" sizes="192x192" href="/static/icons/staticicons192x192.png">
  <link rel="apple-touch-icon" href="/static/icons/staticicons512x512.png">
  <style>
    :root {
      --bg: #0b0d10;
      --panel: #12161c;
      --border: #262d38;
      --text: #f3f4f6;
      --muted: #9ca3af;
      --accent: #d5001c;
      --ok: #16a34a;
      --warn: #d97706;
      --err: #dc2626;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      background: var(--bg);
      color: var(--text);
      font-family: Inter, system-ui, -apple-system, sans-serif;
      padding: 24px;
      max-width: 980px;
      margin-inline: auto;
    }
    nav {
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 12px;
      padding: 14px 18px;
      background: var(--panel);
      border: 1px solid var(--border);
      border-top: 3px solid var(--accent);
      border-radius: 10px;
      margin-bottom: 24px;
    }
    .brand {
      color: var(--text);
      text-decoration: none;
      font-weight: 800;
      letter-spacing: 0.08em;
      display: inline-flex;
      align-items: center;
      gap: 8px;
    }
    .brand-dot {
      width: 10px;
      height: 10px;
      border-radius: 999px;
      background: var(--accent);
      display: inline-block;
    }
    .brand-sub {
      font-size: 11px;
      color: var(--muted);
      font-weight: 600;
      letter-spacing: 0.12em;
    }
    .nav-links { display: flex; flex-wrap: wrap; gap: 14px; }
    .nav-links a {
      color: var(--text);
      text-decoration: none;
      font-size: 14px;
      opacity: 0.9;
    }
    .nav-links a:hover { color: #ff4d64; }
    h1, h2, h3 { margin-top: 0; }
    .muted { color: var(--muted); }
    .badge-flag {
      display: inline-block;
      margin-left: 8px;
      padding: 2px 8px;
      border-radius: 999px;
      font-size: 11px;
      font-weight: 700;
      background: rgba(220, 38, 38, 0.18);
      border: 1px solid var(--err);
      color: #fca5a5;
      vertical-align: middle;
    }
    .badge-verified {
      display: inline-block;
      margin-left: 8px;
      padding: 2px 8px;
      border-radius: 999px;
      font-size: 11px;
      font-weight: 700;
      background: rgba(217, 119, 6, 0.18);
      border: 1px solid var(--warn);
      color: #fcd34d;
      vertical-align: middle;
    }
    .grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
      gap: 12px;
      margin-bottom: 20px;
    }
    input, select, textarea, button {
      width: 100%;
      padding: 11px 13px;
      border-radius: 8px;
      border: 1px solid var(--border);
      background: var(--panel);
      color: var(--text);
      font-size: 14px;
      font-family: inherit;
    }
    button {
      background: var(--accent);
      border-color: var(--accent);
      font-weight: 700;
      cursor: pointer;
    }
    button:hover { filter: brightness(1.08); }
    .card {
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 18px;
      margin-bottom: 14px;
    }
    .msg, .warn, .err {
      padding: 12px 14px;
      border-radius: 8px;
      margin-bottom: 16px;
      border: 1px solid transparent;
    }
    .msg { background: rgba(22, 163, 74, 0.14); border-color: var(--ok); }
    .warn { background: rgba(217, 119, 6, 0.14); border-color: var(--warn); }
    .err { background: rgba(220, 38, 38, 0.14); border-color: var(--err); }
  </style>
</head>
<body>
<script>
  if ("serviceWorker" in navigator) {
    window.addEventListener("load", () => {
      navigator.serviceWorker.register("/sw.js", { scope: "/" }).catch(() => {});
    });
  }
</script>
"""


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def add_working_days(start: datetime, days: int = 3) -> datetime:
    current = start
    added = 0
    while added < days:
        current += timedelta(days=1)
        if current.weekday() < 5:
            added += 1
    return current


def haversine_km(lat1, lon1, lat2, lon2):
    if None in (lat1, lon1, lat2, lon2):
        return None
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = (
        math.sin(dlat / 2) ** 2
        + math.cos(p1) * math.cos(p2) * math.sin(dlon / 2) ** 2
    )
    return 2 * r * math.asin(math.sqrt(a))


class _PgConnectionWrapper:
    """Thin wrapper so existing SQLite-style queries (?, execute, commit, close) work on Postgres."""

    def __init__(self, conn):
        self._conn = conn

    def execute(self, sql: str, params=None):
        cur = self._conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        pg_sql = sql.replace("?", "%s")
        cur.execute(pg_sql, params or ())
        return cur

    def commit(self):
        self._conn.commit()

    def close(self):
        self._conn.close()


def connect_db():
    if USE_POSTGRES:
        if psycopg2 is None:
            raise RuntimeError("psycopg2-binary is required when DATABASE_URL is set.")
        db_url = DATABASE_URL
        if db_url.startswith("postgres://"):
            db_url = db_url.replace("postgres://", "postgresql://", 1)
        raw_conn = psycopg2.connect(db_url)
        return _PgConnectionWrapper(raw_conn)

    db_dir = os.path.dirname(os.path.abspath(DB_PATH))
    if db_dir:
        os.makedirs(db_dir, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def init_db() -> None:
    conn = connect_db()
    try:
        if USE_POSTGRES:
            ddl_statements = [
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
                    created_at TEXT NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS applications (
                    id SERIAL PRIMARY KEY,
                    job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
                    candidate_name TEXT NOT NULL,
                    candidate_email TEXT NOT NULL,
                    candidate_skills TEXT NOT NULL,
                    resume_note TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    rejection_reason TEXT,
                    applied_at TEXT NOT NULL,
                    response_due TEXT NOT NULL,
                    responded_at TEXT
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS salary_reports (
                    id SERIAL PRIMARY KEY,
                    job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
                    candidate_email TEXT NOT NULL,
                    jd_salary TEXT NOT NULL,
                    offered_salary TEXT NOT NULL,
                    details TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'open',
                    created_at TEXT NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS company_strikes (
                    company TEXT PRIMARY KEY,
                    strikes INTEGER NOT NULL DEFAULT 0,
                    unpaid_penalty_inr INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS penalty_payments (
                    id SERIAL PRIMARY KEY,
                    company TEXT NOT NULL,
                    amount_inr INTEGER NOT NULL,
                    payment_ref TEXT NOT NULL,
                    cleared_by TEXT NOT NULL DEFAULT 'admin',
                    paid_at TEXT NOT NULL
                )
                """,
            ]
            for stmt in ddl_statements:
                conn.execute(stmt)
            conn.commit()
        else:
            conn.executescript(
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
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS applications (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
                    candidate_name TEXT NOT NULL,
                    candidate_email TEXT NOT NULL,
                    candidate_skills TEXT NOT NULL,
                    resume_note TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    rejection_reason TEXT,
                    applied_at TEXT NOT NULL,
                    response_due TEXT NOT NULL,
                    responded_at TEXT
                );

                CREATE TABLE IF NOT EXISTS salary_reports (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
                    candidate_email TEXT NOT NULL,
                    jd_salary TEXT NOT NULL,
                    offered_salary TEXT NOT NULL,
                    details TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'open',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS company_strikes (
                    company TEXT PRIMARY KEY,
                    strikes INTEGER NOT NULL DEFAULT 0,
                    unpaid_penalty_inr INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS penalty_payments (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    company TEXT NOT NULL,
                    amount_inr INTEGER NOT NULL,
                    payment_ref TEXT NOT NULL,
                    cleared_by TEXT NOT NULL DEFAULT 'admin',
                    paid_at TEXT NOT NULL
                );
                """
            )
            conn.commit()
    finally:
        conn.close()


def sync_overdue_strikes(conn) -> None:
    today = utc_now().date().isoformat()
    overdue_rows = conn.execute(
        """
        SELECT a.id, j.company
        FROM applications a
        JOIN jobs j ON j.id = a.job_id
        WHERE a.status = 'pending'
          AND a.response_due < ?
        """,
        (today,),
    ).fetchall()

    if not overdue_rows:
        return

    now_iso = utc_now().isoformat(timespec="seconds")
    for row in overdue_rows:
        conn.execute(
            """
            UPDATE applications
            SET status = 'overdue_strike', responded_at = ?
            WHERE id = ? AND status = 'pending'
            """,
            (now_iso, row["id"]),
        )
        if USE_POSTGRES:
            conn.execute(
                """
                INSERT INTO company_strikes (company, strikes, unpaid_penalty_inr, updated_at)
                VALUES (?, 1, 500, ?)
                ON CONFLICT (company) DO UPDATE SET
                    strikes = company_strikes.strikes + 1,
                    unpaid_penalty_inr = LEAST(company_strikes.unpaid_penalty_inr + 500, ?),
                    updated_at = EXCLUDED.updated_at
                """,
                (row["company"], now_iso, FINE_CAP_INR),
            )
        else:
            conn.execute(
                """
                INSERT INTO company_strikes (company, strikes, unpaid_penalty_inr, updated_at)
                VALUES (?, 1, 500, ?)
                ON CONFLICT(company) DO UPDATE SET
                    strikes = strikes + 1,
                    unpaid_penalty_inr = MIN(unpaid_penalty_inr + 500, ?),
                    updated_at = excluded.updated_at
                """,
                (row["company"], now_iso, FINE_CAP_INR),
            )
    conn.commit()
