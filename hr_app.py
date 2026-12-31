import os
from functools import wraps

from flask import Flask, redirect, render_template_string, request, session, url_for

from shared import (
    ADMIN_PASSCODE,
    BASE_CSS,
    FINE_CAP_INR,
    HR_PASSCODE,
    SECRET_KEY,
    add_working_days,
    connect_db,
    init_db,
    sync_overdue_strikes,
    utc_now,
)

app = Flask(__name__)
app.secret_key = SECRET_KEY

CITY_COORDS = {
    ("india", "chennai"): (13.0827, 80.2707),
    ("india", "bengaluru"): (12.9716, 77.5946),
    ("india", "bangalore"): (12.9716, 77.5946),
    ("india", "mumbai"): (19.0760, 72.8777),
    ("india", "delhi"): (28.6139, 77.2090),
    ("india", "hyderabad"): (17.3850, 78.4867),
}


def _ensure_nullable_job_coords() -> None:
    """Repair older local SQLite databases where jobs.lat / jobs.lon were NOT NULL."""
    conn = connect_db()
    try:
        # Only SQLite uses PRAGMA table_info; Postgres DDL already allows NULL.
        if hasattr(conn, "_conn"):
            return
        cols = conn.execute("PRAGMA table_info(jobs)").fetchall()
        if not cols:
            return
        notnull_map = {c["name"]: c["notnull"] for c in cols}
        if notnull_map.get("lat") or notnull_map.get("lon"):
            conn.execute("PRAGMA foreign_keys=OFF;")
            conn.executescript(
                """
                BEGIN TRANSACTION;
                CREATE TABLE jobs_new (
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
                INSERT INTO jobs_new (
                    id, title, company, country, state, city, area,
                    lat, lon, salary_currency, salary_min, salary_max,
                    salary_period, skills, created_at
                )
                SELECT
                    id, title, company, country, state, city, area,
                    lat, lon, salary_currency, salary_min, salary_max,
                    salary_period, skills, created_at
                FROM jobs;
                DROP TABLE jobs;
                ALTER TABLE jobs_new RENAME TO jobs;
                COMMIT;
                """
            )
            conn.execute("PRAGMA foreign_keys=ON;")
            conn.commit()
    finally:
        conn.close()


init_db()
_ensure_nullable_job_coords()


def hr_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not session.get("hr_authed"):
            return redirect(url_for("login", next=request.path))
        return fn(*args, **kwargs)

    return wrapper


def _parse_optional_float(value: str | None):
    if not value:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def _resolve_coords(country: str, city: str, raw_lat: str | None, raw_lon: str | None):
    lat = _parse_optional_float(raw_lat)
    lon = _parse_optional_float(raw_lon)
    if lat is not None and lon is not None:
        return lat, lon
    fallback = CITY_COORDS.get((country.strip().lower(), city.strip().lower()))
    if fallback:
        return fallback
    return lat, lon


NAV_HTML = """
<nav>
  <a class="brand" href="{{ url_for('dashboard') }}">
    <span class="brand-dot"></span>
    <span>KILCK</span>
    <span class="brand-sub">HR &amp; ADMIN</span>
  </a>
  <div class="nav-links">
    <a href="{{ url_for('dashboard') }}">Dashboard</a>
    <a href="{{ url_for('post_job') }}">Post Job</a>
    <a href="{{ url_for('logout') }}">Logout (HR)</a>
  </div>
</nav>
"""

LOGIN_TEMPLATE = (
    BASE_CSS
    + """
<div class="card" style="max-width:440px;margin:48px auto;">
  <h2>HR &amp; Admin Login</h2>
  <p class="muted">Enter your HR or Admin passcode to manage jobs and SLAs.</p>
  {% if error %}<div class="err">{{ error }}</div>{% endif %}
  <form method="post">
    <div class="grid" style="grid-template-columns:1fr;">
      <select name="role">
        <option value="hr">HR</option>
        <option value="admin">Admin</option>
      </select>
      <input type="password" name="passcode" placeholder="Passcode" required>
      <button type="submit">Sign In</button>
    </div>
  </form>
</div>
</body></html>
"""
)

DASHBOARD_TEMPLATE = (
    BASE_CSS
    + NAV_HTML
    + """
<h1>HR &amp; SLA Dashboard</h1>
<p class="muted">
  Pending applications must be shortlisted or rejected within 3 working days.
  Overdue strikes accrue &#8377;500 each (capped at &#8377;{{ fine_cap }}).
</p>

{% if message %}<div class="msg">{{ message }}</div>{% endif %}

<h2>Applications ({{ applications|length }})</h2>
{% if applications %}
  {% for app in applications %}
    <div class="card">
      <strong>{{ app['candidate_name'] }}</strong> &mdash; {{ app['job_title'] }} ({{ app['company'] }})
      <div class="muted" style="margin:6px 0;">
        {{ app['candidate_email'] }} &middot; Status: {{ app['status'] }} &middot; Due: {{ app['response_due'] }}
      </div>
      <div>Skills: {{ app['candidate_skills'] }}</div>
      {% if app['resume_note'] %}<div class="muted" style="margin-top:6px;">{{ app['resume_note'] }}</div>{% endif %}
      {% if app['status'] == 'pending' %}
        <form method="post" action="{{ url_for('decide_application', app_id=app['id']) }}" style="margin-top:12px;">
          <div class="grid">
            <select name="decision">
              <option value="shortlisted">Shortlist</option>
              <option value="rejected">Reject</option>
            </select>
            <input type="text" name="rejection_reason" placeholder="Structured feedback (required if rejecting)">
            <button type="submit">Submit Decision</button>
          </div>
        </form>
      {% elif app['rejection_reason'] %}
        <div class="warn" style="margin-top:10px;">Feedback: {{ app['rejection_reason'] }}</div>
      {% endif %}
    </div>
  {% endfor %}
{% else %}
  <div class="card"><span class="muted">No applications yet.</span></div>
{% endif %}

<h2>Open Jobs ({{ jobs|length }})</h2>
{% if jobs %}
  {% for job in jobs %}
    <div class="card">
      <strong>{{ job['title'] }}</strong> &mdash; {{ job['company'] }}
      <div class="muted" style="margin-top:4px;">
        {{ job['area'] }}, {{ job['city'] }}, {{ job['state'] }}, {{ job['country'] }}
        &middot; {{ job['salary_currency'] }} {{ job['salary_min'] }}&ndash;{{ job['salary_max'] }} ({{ job['salary_period'] }})
      </div>
      <div class="muted" style="margin-top:4px;">Skills: {{ job['skills'] }}</div>
    </div>
  {% endfor %}
{% else %}
  <div class="card"><span class="muted">No jobs published yet.</span></div>
{% endif %}

<h2>Company SLA Strikes</h2>
{% if strikes %}
  {% for s in strikes %}
    <div class="card">
      <strong>{{ s['company'] }}</strong> &mdash; {{ s['strikes'] }} strike(s) &middot; Unpaid: &#8377;{{ s['unpaid_penalty_inr'] }}
      {% if session.get('role') == 'admin' and s['unpaid_penalty_inr'] > 0 %}
        <form method="post" action="{{ url_for('clear_penalty') }}" style="margin-top:10px;">
          <input type="hidden" name="company" value="{{ s['company'] }}">
          <div class="grid">
            <input type="text" name="payment_ref" placeholder="Payment reference" required>
            <button type="submit">Mark Penalty Paid</button>
          </div>
        </form>
      {% endif %}
    </div>
  {% endfor %}
{% else %}
  <div class="card"><span class="muted">No overdue SLA strikes recorded.</span></div>
{% endif %}
</body></html>
"""
)

POST_JOB_TEMPLATE = (
    BASE_CSS
    + NAV_HTML
    + """
<h1>Post a Transparent Job</h1>
<p class="muted">Salary range is mandatory on KILCK.</p>

{% if error %}<div class="err">{{ error }}</div>{% endif %}
{% if message %}<div class="msg">{{ message }}</div>{% endif %}

<form method="post">
  <div class="grid">
    <input type="text" name="title" placeholder="Job title" required>
    <input type="text" name="company" placeholder="Company" required>
    <input type="text" name="country" placeholder="Country" required>
    <input type="text" name="state" placeholder="State" required>
    <input type="text" name="city" placeholder="City" required>
    <input type="text" name="area" placeholder="Area / Locality" required>
    <input type="text" name="salary_currency" value="INR" placeholder="Currency" required>
    <input type="number" name="salary_min" placeholder="Min salary" required>
    <input type="number" name="salary_max" placeholder="Max salary" required>
    <select name="salary_period">
      <option value="monthly">monthly</option>
      <option value="annual">annual</option>
      <option value="hourly">hourly</option>
    </select>
    <input type="text" name="skills" placeholder="Skills (comma-separated)" required>
    <button type="submit">Publish Job</button>
  </div>
</form>
</body></html>
"""
)


@app.route("/login", methods=["GET", "POST"])
def login():
    error = None
    if request.method == "POST":
        role = (request.form.get("role") or "hr").strip().lower()
        passcode = request.form.get("passcode") or ""
        expected = ADMIN_PASSCODE if role == "admin" else HR_PASSCODE
        if passcode == expected:
            session["hr_authed"] = True
            session["role"] = role
            next_url = request.args.get("next") or url_for("dashboard")
            return redirect(next_url)
        error = "Invalid passcode."
    return render_template_string(LOGIN_TEMPLATE, error=error)


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/")
@hr_required
def dashboard():
    conn = connect_db()
    try:
        sync_overdue_strikes(conn)
        applications = conn.execute(
            """
            SELECT a.*, j.title AS job_title, j.company AS company
            FROM applications a
            JOIN jobs j ON j.id = a.job_id
            ORDER BY a.id DESC
            """
        ).fetchall()
        jobs = conn.execute("SELECT * FROM jobs ORDER BY id DESC").fetchall()
        strikes = conn.execute(
            "SELECT * FROM company_strikes ORDER BY unpaid_penalty_inr DESC, company ASC"
        ).fetchall()
    finally:
        conn.close()

    message = request.args.get("msg")
    return render_template_string(
        DASHBOARD_TEMPLATE,
        applications=applications,
        jobs=jobs,
        strikes=strikes,
        fine_cap=FINE_CAP_INR,
        message=message,
    )


@app.route("/post-job", methods=["GET", "POST"])
@hr_required
def post_job():
    error = None
    message = None
    if request.method == "POST":
        title = (request.form.get("title") or "").strip()
        company = (request.form.get("company") or "").strip()
        country = (request.form.get("country") or "").strip()
        state = (request.form.get("state") or "").strip()
        city = (request.form.get("city") or "").strip()
        area = (request.form.get("area") or "").strip()
        currency = (request.form.get("salary_currency") or "INR").strip().upper()
        period = (request.form.get("salary_period") or "monthly").strip()
        skills = (request.form.get("skills") or "").strip()

        try:
            salary_min = int(request.form.get("salary_min", "0"))
            salary_max = int(request.form.get("salary_max", "0"))
        except ValueError:
            error = "Salary min and max must be whole numbers."
            return render_template_string(POST_JOB_TEMPLATE, error=error, message=message)

        if salary_min <= 0 or salary_max < salary_min:
            error = "Provide a valid salary range where max >= min."
            return render_template_string(POST_JOB_TEMPLATE, error=error, message=message)

        lat, lon = _resolve_coords(
            country,
            city,
            request.form.get("lat"),
            request.form.get("lon"),
        )
        created_at = utc_now().isoformat(timespec="seconds")

        conn = connect_db()
        try:
            conn.execute(
                """
                INSERT INTO jobs (
                    title, company, country, state, city, area,
                    lat, lon, salary_currency, salary_min, salary_max,
                    salary_period, skills, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    title,
                    company,
                    country,
                    state,
                    city,
                    area,
                    lat,
                    lon,
                    currency,
                    salary_min,
                    salary_max,
                    period,
                    skills,
                    created_at,
                ),
            )
            conn.commit()
        finally:
            conn.close()

        return redirect(url_for("dashboard", msg="Job published."))

    return render_template_string(POST_JOB_TEMPLATE, error=error, message=message)


@app.route("/applications/<int:app_id>/decision", methods=["POST"])
@hr_required
def decide_application(app_id: int):
    decision = (request.form.get("decision") or "").strip()
    reason = (request.form.get("rejection_reason") or "").strip()
    if decision not in ("shortlisted", "rejected"):
        return redirect(url_for("dashboard", msg="Invalid decision."))
    if decision == "rejected" and not reason:
        return redirect(url_for("dashboard", msg="Rejection feedback is required."))

    now_iso = utc_now().isoformat(timespec="seconds")
    conn = connect_db()
    try:
        conn.execute(
            """
            UPDATE applications
            SET status = ?, rejection_reason = ?, responded_at = ?
            WHERE id = ?
            """,
            (decision, reason if decision == "rejected" else None, now_iso, app_id),
        )
        conn.commit()
    finally:
        conn.close()
    return redirect(url_for("dashboard", msg=f"Application marked {decision}."))


@app.route("/penalties/clear", methods=["POST"])
@hr_required
def clear_penalty():
    if session.get("role") != "admin":
        return redirect(url_for("dashboard", msg="Admin access required."))
    company = (request.form.get("company") or "").strip()
    payment_ref = (request.form.get("payment_ref") or "").strip()
    if not company or not payment_ref:
        return redirect(url_for("dashboard", msg="Company and payment reference required."))

    now_iso = utc_now().isoformat(timespec="seconds")
    conn = connect_db()
    try:
        row = conn.execute(
            "SELECT unpaid_penalty_inr FROM company_strikes WHERE company = ?",
            (company,),
        ).fetchone()
        amount = int(row["unpaid_penalty_inr"]) if row else 0
        conn.execute(
            """
            UPDATE company_strikes
            SET unpaid_penalty_inr = 0, updated_at = ?
            WHERE company = ?
            """,
            (now_iso, company),
        )
        conn.execute(
            """
            INSERT INTO penalty_payments (company, amount_inr, payment_ref, cleared_by, paid_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (company, amount, payment_ref, "admin", now_iso),
        )
        conn.commit()
    finally:
        conn.close()
    return redirect(url_for("dashboard", msg=f"Cleared penalty for {company}."))


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5001"))
    app.run(host="0.0.0.0", port=port, debug=True)