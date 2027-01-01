import os
from functools import wraps

from flask import Flask, redirect, render_template_string, request, session, url_for

from shared import (
    ADMIN_PASSCODE,
    BASE_CSS,
    FINE_CAP_INR,
    HR_PASSCODE,
    SECRET_KEY,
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


def _ensure_job_status_columns() -> None:
    """Add status, closed_reason, and closed_at columns to jobs if missing (SQLite & Postgres)."""
    conn = connect_db()
    is_pg = hasattr(conn, "_conn")
    try:
        if is_pg:
            existing = {
                row["column_name"]
                for row in conn.execute(
                    """
                    SELECT column_name
                    FROM information_schema.columns
                    WHERE table_name = 'jobs'
                    """
                ).fetchall()
            }
            if "status" not in existing:
                conn.execute("ALTER TABLE jobs ADD COLUMN status TEXT NOT NULL DEFAULT 'open'")
            if "closed_reason" not in existing:
                conn.execute("ALTER TABLE jobs ADD COLUMN closed_reason TEXT")
            if "closed_at" not in existing:
                conn.execute("ALTER TABLE jobs ADD COLUMN closed_at TEXT")
            conn.commit()
        else:
            existing = {c["name"] for c in conn.execute("PRAGMA table_info(jobs)").fetchall()}
            if "status" not in existing:
                conn.execute("ALTER TABLE jobs ADD COLUMN status TEXT NOT NULL DEFAULT 'open'")
            if "closed_reason" not in existing:
                conn.execute("ALTER TABLE jobs ADD COLUMN closed_reason TEXT")
            if "closed_at" not in existing:
                conn.execute("ALTER TABLE jobs ADD COLUMN closed_at TEXT")
            conn.commit()
    finally:
        conn.close()


init_db()
_ensure_nullable_job_coords()
_ensure_job_status_columns()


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

EXTRA_CSS = """
<style>
  .tabs { display: flex; flex-wrap: wrap; gap: 8px; margin: 18px 0 14px; }
  .tab-btn {
    width: auto;
    padding: 8px 16px;
    background: var(--panel);
    border: 1px solid var(--border);
    color: var(--muted);
    font-weight: 600;
  }
  .tab-btn.active {
    background: var(--accent);
    border-color: var(--accent);
    color: #fff;
  }
  .job-actions { display: flex; gap: 10px; margin-top: 12px; flex-wrap: wrap; }
  .btn-secondary {
    display: inline-block;
    width: auto;
    padding: 8px 14px;
    border-radius: 8px;
    background: #1f2937;
    border: 1px solid var(--border);
    color: var(--text);
    text-decoration: none;
    font-size: 13px;
    font-weight: 600;
    cursor: pointer;
  }
  .btn-danger {
    width: auto;
    padding: 8px 14px;
    border-radius: 8px;
    background: rgba(220, 38, 38, 0.16);
    border: 1px solid var(--err);
    color: #fca5a5;
    font-size: 13px;
    font-weight: 600;
    cursor: pointer;
  }
  .modal-backdrop {
    display: none;
    position: fixed;
    inset: 0;
    background: rgba(0, 0, 0, 0.72);
    z-index: 1000;
    align-items: center;
    justify-content: center;
    padding: 16px;
  }
  .modal-backdrop.open { display: flex; }
  .modal-box {
    background: var(--panel);
    border: 1px solid var(--border);
    border-top: 3px solid var(--accent);
    border-radius: 12px;
    max-width: 460px;
    width: 100%;
    padding: 20px;
  }
  .radio-row { display: flex; gap: 18px; margin: 12px 0; }
  .radio-row label { display: inline-flex; align-items: center; gap: 6px; cursor: pointer; }
  .radio-row input { width: auto; }
</style>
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
    + EXTRA_CSS
    + NAV_HTML
    + """
<h1>HR &amp; SLA Dashboard</h1>
<p class="muted">
  Pending applications must be shortlisted or rejected within 3 working days.
  Overdue strikes accrue &#8377;500 each (capped at &#8377;{{ fine_cap }}).
</p>

{% if message %}<div class="msg">{{ message }}</div>{% endif %}
{% if error %}<div class="err">{{ error }}</div>{% endif %}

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

<div class="tabs">
  <button type="button" class="tab-btn active" id="tab-open" onclick="showTab('open')">
    Open Jobs ({{ open_jobs|length }})
  </button>
  <button type="button" class="tab-btn" id="tab-completed" onclick="showTab('completed')">
    Completed Jobs ({{ completed_jobs|length }})
  </button>
</div>

<div id="panel-open">
  {% if open_jobs %}
    {% for job in open_jobs %}
      <div class="card">
        <strong>{{ job['title'] }}</strong> &mdash; {{ job['company'] }}
        <div class="muted" style="margin-top:4px;">
          {{ job['area'] }}, {{ job['city'] }}, {{ job['state'] }}, {{ job['country'] }}
          &middot; {{ job['salary_currency'] }} {{ job['salary_min'] }}&ndash;{{ job['salary_max'] }} ({{ job['salary_period'] }})
        </div>
        <div class="muted" style="margin-top:4px;">Skills: {{ job['skills'] }}</div>
        <div class="job-actions">
          <a class="btn-secondary" href="{{ url_for('edit_job', job_id=job['id']) }}">Edit Job</a>
          <button type="button" class="btn-danger"
                  onclick="openDeleteModal({{ job['id'] }}, {{ job['title']|tojson }})">
            Delete Job
          </button>
        </div>
      </div>
    {% endfor %}
  {% else %}
    <div class="card"><span class="muted">No open jobs published yet.</span></div>
  {% endif %}
</div>

<div id="panel-completed" style="display:none;">
  {% if completed_jobs %}
    {% for job in completed_jobs %}
      <div class="card">
        <strong>{{ job['title'] }}</strong> &mdash; {{ job['company'] }}
        <div class="muted" style="margin-top:4px;">
          {{ job['area'] }}, {{ job['city'] }}, {{ job['state'] }}, {{ job['country'] }}
          &middot; {{ job['salary_currency'] }} {{ job['salary_min'] }}&ndash;{{ job['salary_max'] }} ({{ job['salary_period'] }})
        </div>
        <div class="warn" style="margin-top:8px;">
          <strong>Status:</strong> Completed / Removed
          {% if job['closed_reason'] %} &middot; <strong>Reason:</strong> {{ job['closed_reason'] }}{% endif %}
          {% if job['closed_at'] %} &middot; <span class="muted">{{ job['closed_at'] }}</span>{% endif %}
        </div>
      </div>
    {% endfor %}
  {% else %}
    <div class="card"><span class="muted">No completed jobs yet.</span></div>
  {% endif %}
</div>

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

<!-- Delete / Close Job Modal -->
<div class="modal-backdrop" id="deleteModal">
  <div class="modal-box">
    <h3>Remove Job Posting</h3>
    <p class="muted" id="deleteJobTitle" style="margin-bottom:8px;"></p>
    <form method="post" id="deleteJobForm" onsubmit="return validateDeleteForm();">
      <p style="margin:6px 0;"><strong>Has this position been closed?</strong></p>
      <div class="radio-row">
        <label>
          <input type="radio" name="position_closed" value="yes" checked onchange="toggleReasonBox()">
          Yes
        </label>
        <label>
          <input type="radio" name="position_closed" value="no" onchange="toggleReasonBox()">
          No
        </label>
      </div>
      <div id="reasonBox" style="display:none;margin-bottom:12px;">
        <label for="closeReasonInput" class="muted" style="display:block;margin-bottom:6px;">
          Please enter a valid reason (required):
        </label>
        <textarea id="closeReasonInput" name="close_reason" rows="3"
                  placeholder="Enter reason for removing this job..."></textarea>
      </div>
      <div style="display:flex;gap:10px;">
        <button type="submit">Confirm Removal</button>
        <button type="button" class="btn-secondary" onclick="closeDeleteModal()">Cancel</button>
      </div>
    </form>
  </div>
</div>

<script>
  function showTab(tab) {
    const isOpen = tab === "open";
    document.getElementById("panel-open").style.display = isOpen ? "block" : "none";
    document.getElementById("panel-completed").style.display = isOpen ? "none" : "block";
    document.getElementById("tab-open").classList.toggle("active", isOpen);
    document.getElementById("tab-completed").classList.toggle("active", !isOpen);
  }

  function openDeleteModal(jobId, title) {
    document.getElementById("deleteJobTitle").textContent = "Job: " + title;
    document.getElementById("deleteJobForm").action = "/jobs/" + jobId + "/delete";
    document.querySelector('input[name="position_closed"][value="yes"]').checked = true;
    document.getElementById("closeReasonInput").value = "";
    toggleReasonBox();
    document.getElementById("deleteModal").classList.add("open");
  }

  function closeDeleteModal() {
    document.getElementById("deleteModal").classList.remove("open");
  }

  function toggleReasonBox() {
    const isNo = document.querySelector('input[name="position_closed"]:checked').value === "no";
    const box = document.getElementById("reasonBox");
    const input = document.getElementById("closeReasonInput");
    box.style.display = isNo ? "block" : "none";
    input.required = isNo;
  }

  function validateDeleteForm() {
    const isNo = document.querySelector('input[name="position_closed"]:checked').value === "no";
    if (isNo && !document.getElementById("closeReasonInput").value.trim()) {
      alert("Please enter a valid reason before removing this job.");
      return false;
    }
    return true;
  }

  if (window.location.hash === "#completed") {
    showTab("completed");
  }
</script>
</body></html>
"""
)

JOB_FORM_TEMPLATE = (
    BASE_CSS
    + NAV_HTML
    + """
<h1>{{ heading }}</h1>
<p class="muted">Salary range is mandatory on KILCK.</p>

{% if error %}<div class="err">{{ error }}</div>{% endif %}

<form method="post">
  <div class="grid">
    <input type="text" name="title" value="{{ job['title'] if job else '' }}" placeholder="Job title" required>
    <input type="text" name="company" value="{{ job['company'] if job else '' }}" placeholder="Company" required>
    <input type="text" name="country" value="{{ job['country'] if job else '' }}" placeholder="Country" required>
    <input type="text" name="state" value="{{ job['state'] if job else '' }}" placeholder="State" required>
    <input type="text" name="city" value="{{ job['city'] if job else '' }}" placeholder="City" required>
    <input type="text" name="area" value="{{ job['area'] if job else '' }}" placeholder="Area / Locality" required>
    <input type="text" name="salary_currency" value="{{ job['salary_currency'] if job else 'INR' }}" placeholder="Currency" required>
    <input type="number" name="salary_min" value="{{ job['salary_min'] if job else '' }}" placeholder="Min salary" required>
    <input type="number" name="salary_max" value="{{ job['salary_max'] if job else '' }}" placeholder="Max salary" required>
    <select name="salary_period">
      {% set period = job['salary_period'] if job else 'monthly' %}
      <option value="monthly" {% if period == 'monthly' %}selected{% endif %}>monthly</option>
      <option value="annual" {% if period == 'annual' %}selected{% endif %}>annual</option>
      <option value="hourly" {% if period == 'hourly' %}selected{% endif %}>hourly</option>
    </select>
    <input type="text" name="skills" value="{{ job['skills'] if job else '' }}" placeholder="Skills (comma-separated)" required>
    <button type="submit">{{ submit_label }}</button>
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
        open_jobs = conn.execute(
            "SELECT * FROM jobs WHERE COALESCE(status, 'open') = 'open' ORDER BY id DESC"
        ).fetchall()
        completed_jobs = conn.execute(
            "SELECT * FROM jobs WHERE status = 'completed' ORDER BY closed_at DESC, id DESC"
        ).fetchall()
        strikes = conn.execute(
            "SELECT * FROM company_strikes ORDER BY unpaid_penalty_inr DESC, company ASC"
        ).fetchall()
    finally:
        conn.close()

    return render_template_string(
        DASHBOARD_TEMPLATE,
        applications=applications,
        open_jobs=open_jobs,
        completed_jobs=completed_jobs,
        strikes=strikes,
        fine_cap=FINE_CAP_INR,
        message=request.args.get("msg"),
        error=request.args.get("err"),
    )


@app.route("/post-job", methods=["GET", "POST"])
@hr_required
def post_job():
    error = None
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
            return render_template_string(
                JOB_FORM_TEMPLATE,
                heading="Post a Transparent Job",
                submit_label="Publish Job",
                job=None,
                error=error,
            )

        if salary_min <= 0 or salary_max < salary_min:
            error = "Provide a valid salary range where max >= min."
            return render_template_string(
                JOB_FORM_TEMPLATE,
                heading="Post a Transparent Job",
                submit_label="Publish Job",
                job=None,
                error=error,
            )

        lat, lon = _resolve_coords(country, city, request.form.get("lat"), request.form.get("lon"))
        created_at = utc_now().isoformat(timespec="seconds")

        conn = connect_db()
        try:
            conn.execute(
                """
                INSERT INTO jobs (
                    title, company, country, state, city, area,
                    lat, lon, salary_currency, salary_min, salary_max,
                    salary_period, skills, created_at, status
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'open')
                """,
                (
                    title, company, country, state, city, area,
                    lat, lon, currency, salary_min, salary_max,
                    period, skills, created_at,
                ),
            )
            conn.commit()
        finally:
            conn.close()

        return redirect(url_for("dashboard", msg="Job published."))

    return render_template_string(
        JOB_FORM_TEMPLATE,
        heading="Post a Transparent Job",
        submit_label="Publish Job",
        job=None,
        error=error,
    )


@app.route("/jobs/<int:job_id>/edit", methods=["GET", "POST"])
@hr_required
def edit_job(job_id: int):
    conn = connect_db()
    try:
        job = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if not job:
            return redirect(url_for("dashboard", err="Job not found."))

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
                return render_template_string(
                    JOB_FORM_TEMPLATE,
                    heading="Edit Job Posting",
                    submit_label="Save Changes",
                    job=job,
                    error="Salary min and max must be whole numbers.",
                )

            if salary_min <= 0 or salary_max < salary_min:
                return render_template_string(
                    JOB_FORM_TEMPLATE,
                    heading="Edit Job Posting",
                    submit_label="Save Changes",
                    job=job,
                    error="Provide a valid salary range where max >= min.",
                )

            lat, lon = _resolve_coords(country, city, request.form.get("lat"), request.form.get("lon"))
            conn.execute(
                """
                UPDATE jobs
                SET title = ?, company = ?, country = ?, state = ?, city = ?, area = ?,
                    lat = ?, lon = ?, salary_currency = ?, salary_min = ?, salary_max = ?,
                    salary_period = ?, skills = ?
                WHERE id = ?
                """,
                (
                    title, company, country, state, city, area,
                    lat, lon, currency, salary_min, salary_max,
                    period, skills, job_id,
                ),
            )
            conn.commit()
            return redirect(url_for("dashboard", msg="Job updated successfully."))

        return render_template_string(
            JOB_FORM_TEMPLATE,
            heading="Edit Job Posting",
            submit_label="Save Changes",
            job=job,
            error=None,
        )
    finally:
        conn.close()


@app.route("/jobs/<int:job_id>/delete", methods=["POST"])
@hr_required
def delete_job(job_id: int):
    position_closed = (request.form.get("position_closed") or "").strip().lower()
    custom_reason = (request.form.get("close_reason") or "").strip()

    if position_closed == "yes":
        closed_reason = "Position closed"
    elif position_closed == "no":
        if not custom_reason:
            return redirect(
                url_for("dashboard", err="Please provide a valid reason when selecting No.")
            )
        closed_reason = custom_reason
    else:
        return redirect(url_for("dashboard", err="Invalid removal option."))

    now_iso = utc_now().isoformat(timespec="seconds")
    conn = connect_db()
    try:
        conn.execute(
            """
            UPDATE jobs
            SET status = 'completed', closed_reason = ?, closed_at = ?
            WHERE id = ?
            """,
            (closed_reason, now_iso, job_id),
        )
        conn.commit()
    finally:
        conn.close()

    return redirect(
        url_for("dashboard", msg="The job has been successfully removed from your dashboard.")
    )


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