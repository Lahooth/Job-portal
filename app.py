import math
import os
import re
import sqlite3
from datetime import datetime, timedelta
from functools import wraps

from flask import Flask, g, redirect, render_template_string, request, session, url_for

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "dev-secret-change-me")
HR_PASSCODE = os.environ.get("HR_PASSCODE", "hr123")
FINE_PER_OVERDUE_INR = 500
FINE_CAP_INR = 5000
DB_PATH = os.path.join(os.path.dirname(__file__), "portal.db")

BANNED_PHRASES = [
    "doesn't align with our standards",
    "does not align with our standards",
    "allign with our standards",
    "not proceeding with your candidature",
    "not proceeding with your candidacy",
    "keep your resume on file",
    "pool of qualified candidates",
    "best of luck in your job search",
    "we regret to inform you",
]


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
    return g.db


@app.teardown_appcontext
def close_db(_exc: object) -> None:
    db = g.pop("db", None)
    if db is not None:
        db.close()


def add_working_days(start: datetime, days: int = 3) -> datetime:
    current = start
    added = 0
    while added < days:
        current += timedelta(days=1)
        if current.weekday() < 5:  # Mon-Fri
            added += 1
    return current


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def validate_rejection_reason(reason: str) -> str | None:
    cleaned = re.sub(r"\s+", " ", (reason or "").strip().lower())
    if len(cleaned) < 25 or len(cleaned.split()) < 5:
        return "Write a specific rejection reason (at least 5 words), such as missing production SQL or notice-period mismatch."
    for phrase in BANNED_PHRASES:
        if phrase in cleaned:
            return f'Generic rejection text is blocked ("{phrase}"). State the actual skill, experience, or requirement gap.'
    return None


def init_db() -> None:
    conn = sqlite3.connect(DB_PATH)
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS hr_sla (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            overdue_strikes INTEGER NOT NULL DEFAULT 0,
            fine_due_inr INTEGER NOT NULL DEFAULT 0,
            is_locked INTEGER NOT NULL DEFAULT 0,
            last_payment_ref TEXT NOT NULL DEFAULT ''
        );

        INSERT OR IGNORE INTO hr_sla (id, overdue_strikes, fine_due_inr, is_locked)
        VALUES (1, 0, 0, 0);

        CREATE TABLE IF NOT EXISTS jobs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            company TEXT NOT NULL,
            skills TEXT NOT NULL,
            country TEXT NOT NULL,
            state TEXT NOT NULL,
            city TEXT NOT NULL,
            area TEXT NOT NULL,
            lat REAL NOT NULL,
            lon REAL NOT NULL,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS applications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            job_id INTEGER NOT NULL,
            candidate_name TEXT NOT NULL,
            candidate_email TEXT NOT NULL,
            candidate_skills TEXT NOT NULL,
            resume_note TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            rejection_reason TEXT DEFAULT '',
            applied_at TEXT NOT NULL,
            response_due TEXT NOT NULL,
            responded_at TEXT DEFAULT '',
            strike_counted INTEGER NOT NULL DEFAULT 0,
            FOREIGN KEY (job_id) REFERENCES jobs (id)
        );
        """
    )
    count = conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
    if count == 0:
        now = datetime.utcnow().isoformat(timespec="seconds")
        conn.executemany(
            """
            INSERT INTO jobs (title, company, skills, country, state, city, area, lat, lon, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                ("Python Backend Engineer", "Kaveri Systems", "python, fastapi, sql, docker", "India", "Karnataka", "Bengaluru", "Indiranagar", 12.9784, 77.6408, now),
                ("Data Analyst", "Deccan Metrics", "python, sql, pandas, excel", "India", "Karnataka", "Bengaluru", "Whitefield", 12.9698, 77.7499, now),
                ("Operations Executive", "GulfBridge Logistics", "excel, ops, reporting", "UAE", "Dubai", "Dubai", "Deira", 25.2697, 55.3095, now),
            ],
        )
    conn.commit()
    conn.close()


def sync_overdue_strikes(db: sqlite3.Connection) -> sqlite3.Row:
    today_str = datetime.utcnow().date().isoformat()
    overdue_rows = db.execute(
        """
        SELECT id FROM applications
        WHERE status = 'pending' AND response_due < ? AND strike_counted = 0
        """,
        (today_str,),
    ).fetchall()

    new_strikes = len(overdue_rows)
    sla = db.execute("SELECT * FROM hr_sla WHERE id = 1").fetchone()
    strikes = sla["overdue_strikes"]
    fine_due = sla["fine_due_inr"]
    is_locked = sla["is_locked"]

    if new_strikes > 0:
        for row in overdue_rows:
            db.execute("UPDATE applications SET strike_counted = 1 WHERE id = ?", (row["id"],))
        strikes += new_strikes
        if strikes >= 3:
            is_locked = 1
            fine_due = min(FINE_CAP_INR, strikes * FINE_PER_OVERDUE_INR)
        db.execute(
            "UPDATE hr_sla SET overdue_strikes = ?, fine_due_inr = ?, is_locked = ? WHERE id = 1",
            (strikes, fine_due, is_locked),
        )
        db.commit()

    return db.execute("SELECT * FROM hr_sla WHERE id = 1").fetchone()


def hr_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not session.get("is_hr"):
            return redirect(url_for("hr_login", next=request.path))
        return fn(*args, **kwargs)

    return wrapper


BASE_CSS = """
<style>
  body { font-family: Arial, sans-serif; max-width: 940px; margin: 24px auto; padding: 0 16px; color: #1f2937; }
  nav { display: flex; gap: 16px; margin-bottom: 20px; padding-bottom: 10px; border-bottom: 1px solid #e5e7eb; }
  nav a { text-decoration: none; color: #1d4ed8; font-weight: 600; }
  .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 10px; margin-bottom: 14px; }
  input, select, textarea, button { padding: 9px; border: 1px solid #cbd5e1; border-radius: 6px; font-size: 14px; }
  button { background: #1d4ed8; color: #fff; border: none; cursor: pointer; font-weight: 600; }
  button.danger { background: #b91c1c; }
  button.ok { background: #15803d; }
  .card { border: 1px solid #e5e7eb; border-radius: 8px; padding: 14px; margin-bottom: 12px; }
  .muted { color: #6b7280; font-size: 13px; }
  .warn { background: #fffbeb; border: 1px solid #fcd34d; color: #92400e; padding: 12px; border-radius: 6px; margin-bottom: 12px; }
  .err { background: #fef2f2; border: 1px solid #fca5a5; color: #991b1b; padding: 12px; border-radius: 6px; margin-bottom: 12px; }
  .msg { background: #f0fdf4; border: 1px solid #86efac; color: #166534; padding: 12px; border-radius: 6px; margin-bottom: 12px; }
</style>
"""


@app.route("/")
def index():
    db = get_db()
    sla = sync_overdue_strikes(db)

    skills = request.args.get("skills", "").strip().lower()
    country = request.args.get("country", "").strip().lower()
    state = request.args.get("state", "").strip().lower()
    city = request.args.get("city", "").strip().lower()
    area = request.args.get("area", "").strip().lower()
    max_km_raw = request.args.get("max_km", "").strip()

    order_sql = "ORDER BY id DESC" if sla["overdue_strikes"] < 2 else "ORDER BY id ASC"
    rows = db.execute(f"SELECT * FROM jobs {order_sql}").fetchall()

    area_coords = None
    if area:
        match = next((r for r in rows if area in r["area"].lower()), None)
        if match:
            area_coords = (match["lat"], match["lon"])

    max_km = float(max_km_raw) if max_km_raw else None
    filtered = []
    for r in rows:
        if skills and skills not in r["skills"].lower() and skills not in r["title"].lower():
            continue
        if country and country not in r["country"].lower():
            continue
        if state and state not in r["state"].lower():
            continue
        if city and city not in r["city"].lower():
            continue
        dist_km = None
        if area_coords and max_km is not None:
            dist_km = haversine_km(area_coords[0], area_coords[1], r["lat"], r["lon"])
            if dist_km > max_km:
                continue
        elif area and area not in r["area"].lower() and max_km is None:
            continue
        filtered.append((r, dist_km))

    html = """
    <!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1"><title>Job Portal</title>""" + BASE_CSS + """</head><body>
    <nav>
      <a href="/">Browse Jobs</a>
      <a href="/status">Check Application Status</a>
      <a href="/hr">HR Portal</a>
    </nav>
    <h1>Open Jobs (No Account Required)</h1>
    <form method="get" class="grid">
      <input name="skills" placeholder="Skills (e.g. python, sql)" value="{{ skills }}">
      <input name="country" placeholder="Country" value="{{ country }}">
      <input name="state" placeholder="State" value="{{ state }}">
      <input name="city" placeholder="City" value="{{ city }}">
      <input name="area" placeholder="Area (e.g. Indiranagar)" value="{{ area }}">
      <input name="max_km" type="number" step="0.5" placeholder="Max distance (km)" value="{{ max_km }}">
      <button type="submit">Filter</button>
    </form>
    {% for job, dist in filtered %}
      <div class="card">
        <h3>{{ job['title'] }} — {{ job['company'] }}</h3>
        <p class="muted">{{ job['area'] }}, {{ job['city'] }}, {{ job['state'] }}, {{ job['country'] }}{% if dist is not none %} ({{ '%.1f'|format(dist) }} km from {{ area }}){% endif %}</p>
        <p><strong>Skills:</strong> {{ job['skills'] }}</p>
        <p class="muted">Guaranteed HR response within 2–3 working days.</p>
        <a href="/jobs/{{ job['id'] }}/apply">Apply Without Account</a>
      </div>
    {% else %}
      <p class="muted">No matching jobs found.</p>
    {% endfor %}
    </body></html>
    """
    return render_template_string(
        html,
        filtered=filtered,
        skills=request.args.get("skills", ""),
        country=request.args.get("country", ""),
        state=request.args.get("state", ""),
        city=request.args.get("city", ""),
        area=request.args.get("area", ""),
        max_km=max_km_raw,
    )


@app.route("/jobs/<int:job_id>/apply", methods=["GET", "POST"])
def apply_job(job_id: int):
    db = get_db()
    job = db.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if not job:
        return "Job not found", 404

    error = None
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        skills = request.form.get("skills", "").strip()
        resume_note = request.form.get("resume_note", "").strip()
        if not name or not email or not skills:
            error = "Name, email, and skills are required."
        else:
            now = datetime.utcnow()
            due = add_working_days(now, 3)
            db.execute(
                """
                INSERT INTO applications (job_id, candidate_name, candidate_email, candidate_skills, resume_note, applied_at, response_due)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (job_id, name, email, skills, resume_note, now.isoformat(timespec="seconds"), due.date().isoformat()),
            )
            db.commit()
            return redirect(url_for("status", email=email, submitted="1"))

    html = """
    <!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1"><title>Apply</title>""" + BASE_CSS + """</head><body>
    <nav><a href="/">Back to Jobs</a><a href="/status">Check Status</a></nav>
    <h2>Apply: {{ job['title'] }} ({{ job['company'] }})</h2>
    {% if error %}<div class="err">{{ error }}</div>{% endif %}
    <form method="post" class="grid" style="grid-template-columns:1fr;">
      <input name="name" placeholder="Your full name" required>
      <input name="email" type="email" placeholder="Your email (for status lookup)" required>
      <input name="skills" placeholder="Your key skills" required>
      <textarea name="resume_note" rows="4" placeholder="Short summary / portfolio or resume link"></textarea>
      <button type="submit">Submit Application</button>
    </form>
    </body></html>
    """
    return render_template_string(html, job=job, error=error)


@app.route("/status")
def status():
    email = request.args.get("email", "").strip().lower()
    submitted = request.args.get("submitted") == "1"
    apps = []
    if email:
        apps = get_db().execute(
            """
            SELECT a.*, j.title, j.company
            FROM applications a JOIN jobs j ON j.id = a.job_id
            WHERE a.candidate_email = ?
            ORDER BY a.id DESC
            """,
            (email,),
        ).fetchall()

    html = """
    <!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1"><title>Status</title>""" + BASE_CSS + """</head><body>
    <nav><a href="/">Browse Jobs</a><a href="/hr">HR Portal</a></nav>
    <h2>Application Status Lookup</h2>
    {% if submitted %}<div class="msg">Application submitted. Expected response by working day SLA shown below.</div>{% endif %}
    <form method="get" class="grid" style="grid-template-columns: 1fr auto;">
      <input name="email" type="email" placeholder="Enter email used to apply" value="{{ email }}" required>
      <button type="submit">Check</button>
    </form>
    {% for a in apps %}
      <div class="card">
        <h3>{{ a['title'] }} — {{ a['company'] }}</h3>
        <p><strong>Status:</strong> {{ a['status'] }} | <strong>Response SLA Due:</strong> {{ a['response_due'] }}</p>
        {% if a['status'] == 'rejected' %}
          <div class="err"><strong>Real Rejection Reason:</strong> {{ a['rejection_reason'] }}</div>
        {% endif %}
      </div>
    {% endfor %}
    </body></html>
    """
    return render_template_string(html, email=email, apps=apps, submitted=submitted)


@app.route("/hr/login", methods=["GET", "POST"])
def hr_login():
    error = None
    if request.method == "POST":
        if request.form.get("passcode") == HR_PASSCODE:
            session["is_hr"] = True
            return redirect(request.args.get("next") or url_for("hr_dashboard"))
        error = "Invalid HR passcode."
    html = """
    <!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1"><title>HR Login</title>""" + BASE_CSS + """</head><body>
    <nav><a href="/">Browse Jobs</a></nav>
    <h2>HR Portal Login</h2>
    {% if error %}<div class="err">{{ error }}</div>{% endif %}
    <form method="post" class="grid" style="grid-template-columns: 1fr auto;">
      <input name="passcode" type="password" placeholder="HR Passcode" required>
      <button type="submit">Enter HR Portal</button>
    </form>
    </body></html>
    """
    return render_template_string(html, error=error)


@app.route("/hr", methods=["GET", "POST"])
@hr_required
def hr_dashboard():
    db = get_db()
    sla = sync_overdue_strikes(db)
    error = None
    msg = None

    if request.method == "POST":
        action = request.form.get("action")
        if action == "post_job":
            if sla["is_locked"]:
                error = f"Account locked due to {sla['overdue_strikes']} overdue SLA strikes. Clear ₹{sla['fine_due_inr']} fine to post."
            else:
                db.execute(
                    """
                    INSERT INTO jobs (title, company, skills, country, state, city, area, lat, lon, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        request.form["title"].strip(),
                        request.form["company"].strip(),
                        request.form["skills"].strip(),
                        request.form["country"].strip(),
                        request.form["state"].strip(),
                        request.form["city"].strip(),
                        request.form["area"].strip(),
                        float(request.form.get("lat") or 12.9716),
                        float(request.form.get("lon") or 77.5946),
                        datetime.utcnow().isoformat(timespec="seconds"),
                    ),
                )
                db.commit()
                msg = "Job published."
        elif action == "advance":
            app_id = int(request.form["app_id"])
            db.execute(
                "UPDATE applications SET status = 'next_round', responded_at = ? WHERE id = ?",
                (datetime.utcnow().isoformat(timespec="seconds"), app_id),
            )
            db.commit()
            msg = "Candidate moved to next round."
        elif action == "reject":
            app_id = int(request.form["app_id"])
            reason = request.form.get("rejection_reason", "").strip()
            validation_error = validate_rejection_reason(reason)
            if validation_error:
                error = validation_error
            else:
                db.execute(
                    "UPDATE applications SET status = 'rejected', rejection_reason = ?, responded_at = ? WHERE id = ?",
                    (reason, datetime.utcnow().isoformat(timespec="seconds"), app_id),
                )
                db.commit()
                msg = "Candidate rejected with recorded reason."
        elif action == "pay_fine":
            ref = request.form.get("payment_ref", "").strip()
            if len(ref) < 4:
                error = "Enter a valid UPI/transaction reference to record fine payment."
            else:
                db.execute(
                    "UPDATE hr_sla SET overdue_strikes = 0, fine_due_inr = 0, is_locked = 0, last_payment_ref = ? WHERE id = 1",
                    (ref,),
                )
                db.commit()
                msg = f"Fine cleared (Ref: {ref}). HR posting privileges restored."
        sla = db.execute("SELECT * FROM hr_sla WHERE id = 1").fetchone()

    jobs = db.execute("SELECT * FROM jobs ORDER BY id DESC").fetchall()
    apps = db.execute(
        """
        SELECT a.*, j.title, j.company
        FROM applications a JOIN jobs j ON j.id = a.job_id
        ORDER BY a.id DESC
        """
    ).fetchall()
    today_str = datetime.utcnow().date().isoformat()

    html = """
    <!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1"><title>HR Portal</title>""" + BASE_CSS + """</head><body>
    <nav><a href="/">Browse Jobs</a><a href="/status">Status Lookup</a></nav>
    <h1>HR Dashboard</h1>
    <p class="muted">SLA Strikes: <strong>{{ sla['overdue_strikes'] }}</strong> | Fine Due: <strong>₹{{ sla['fine_due_inr'] }}</strong> (Cap: ₹{{ cap }}) | Status: <strong>{{ 'LOCKED' if sla['is_locked'] else 'ACTIVE' }}</strong></p>

    {% if sla['overdue_strikes'] == 1 %}
      <div class="warn"><strong>Warning (Strike 1/3):</strong> You have an overdue application past the 2–3 working day SLA. Respond now to avoid further strikes.</div>
    {% elif sla['overdue_strikes'] == 2 %}
      <div class="warn"><strong>Final Warning (Strike 2/3):</strong> Job visibility is deprioritized. One more overdue strike locks posting and triggers a ₹{{ per_fine }}/item penalty.</div>
    {% elif sla['is_locked'] %}
      <div class="err">
        <strong>Account Locked (Strike {{ sla['overdue_strikes'] }}/3):</strong> Penalty fee of <strong>₹{{ sla['fine_due_inr'] }}</strong> is owed to the platform owner.
        <form method="post" style="margin-top:10px;display:flex;gap:8px;flex-wrap:wrap;">
          <input type="hidden" name="action" value="pay_fine">
          <input name="payment_ref" placeholder="UPI / UTR reference after paying owner" required style="flex:1;min-width:240px;">
          <button type="submit" class="ok">Confirm Payment & Unlock</button>
        </form>
      </div>
    {% endif %}

    {% if error %}<div class="err">{{ error }}</div>{% endif %}
    {% if msg %}<div class="msg">{{ msg }}</div>{% endif %}

    <h2>Post a New Job</h2>
    {% if sla['is_locked'] %}
      <p class="muted">Job posting is locked until overdue SLA penalty is settled.</p>
    {% else %}
      <form method="post" class="grid">
        <input type="hidden" name="action" value="post_job">
        <input name="title" placeholder="Job Title" required>
        <input name="company" placeholder="Company" required>
        <input name="skills" placeholder="Skills (comma-separated)" required>
        <input name="country" placeholder="Country" required>
        <input name="state" placeholder="State" required>
        <input name="city" placeholder="City" required>
        <input name="area" placeholder="Area" required>
        <input name="lat" type="number" step="any" placeholder="Latitude (e.g. 12.9716)">
        <input name="lon" type="number" step="any" placeholder="Longitude (e.g. 77.5946)">
        <button type="submit">Publish Job</button>
      </form>
    {% endif %}

    <h2>Applications (2–3 Working Day SLA)</h2>
    {% for a in apps %}
      <div class="card">
        <h3>{{ a['candidate_name'] }} ({{ a['candidate_email'] }}) — {{ a['title'] }}</h3>
        <p><strong>Skills:</strong> {{ a['candidate_skills'] }} | <strong>Status:</strong> {{ a['status'] }} | <strong>Due:</strong> {{ a['response_due'] }}{% if a['status'] == 'pending' and a['response_due'] < today_str %} <span class="err">OVERDUE</span>{% endif %}</p>
        <p class="muted">{{ a['resume_note'] }}</p>
        {% if a['status'] == 'pending' %}
          <form method="post" style="display:inline;">
            <input type="hidden" name="action" value="advance">
            <input type="hidden" name="app_id" value="{{ a['id'] }}">
            <button type="submit" class="ok">Proceed to Next Round</button>
          </form>
          <form method="post" style="margin-top:8px;display:flex;gap:8px;flex-wrap:wrap;">
            <input type="hidden" name="action" value="reject">
            <input type="hidden" name="app_id" value="{{ a['id'] }}">
            <input name="rejection_reason" placeholder="Required real reason (no boilerplate)" style="flex:1;min-width:260px;" required>
            <button type="submit" class="danger">Reject with Reason</button>
          </form>
        {% elif a['status'] == 'rejected' %}
          <p class="err"><strong>Rejection Reason:</strong> {{ a['rejection_reason'] }}</p>
        {% endif %}
      </div>
    {% else %}
      <p class="muted">No applications yet.</p>
    {% endfor %}

    <h2>Published Jobs ({{ jobs|length }})</h2>
    {% for j in jobs %}
      <div class="card"><strong>{{ j['title'] }}</strong> — {{ j['company'] }} ({{ j['area'] }}, {{ j['city'] }})</div>
    {% endfor %}
    </body></html>
    """
    return render_template_string(
        html,
        jobs=jobs,
        apps=apps,
        sla=sla,
        error=error,
        msg=msg,
        today_str=today_str,
        cap=FINE_CAP_INR,
        per_fine=FINE_PER_OVERDUE_INR,
    )


if __name__ == "__main__":
    init_db()
    app.run(debug=True, port=5000)