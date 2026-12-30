from flask import Flask, g, render_template_string, request, send_from_directory, url_for

from shared import (
    BASE_CSS,
    SECRET_KEY,
    add_working_days,
    connect_db,
    haversine_km,
    init_db,
    sync_overdue_strikes,
    utc_now,
)

app = Flask(__name__)
app.secret_key = SECRET_KEY
init_db()


def get_db():
    if "db" not in g:
        g.db = connect_db()
    return g.db


@app.teardown_appcontext
def close_db(exception):
    db = g.pop("db", None)
    if db is not None:
        db.close()


@app.route("/sw.js")
def service_worker():
    resp = send_from_directory("static", "sw.js", mimetype="application/javascript")
    resp.headers["Service-Worker-Allowed"] = "/"
    resp.headers["Cache-Control"] = "no-cache"
    return resp


NAV_HTML = """
<nav>
  <a href="{{ url_for('index') }}" class="brand">
    <span class="brand-dot"></span>KILCK<span class="brand-sub">TRANSPARENT JOBS</span>
  </a>
  <div class="nav-links">
    <a href="{{ url_for('index') }}">Browse Jobs</a>
    <a href="{{ url_for('status') }}">Check Status</a>
    <a href="{{ url_for('report_salary') }}">Report Salary Mismatch</a>
  </div>
</nav>
"""

INDEX_HTML = (
    BASE_CSS
    + NAV_HTML
    + """
<h1>Find Jobs With Real Salaries</h1>
<p class="muted">Zero candidate accounts. Mandatory salary ranges. 2–3 working day HR response SLA with anti-boilerplate rejection checks.</p>

<form method="get" action="{{ url_for('index') }}" class="grid">
  <input type="text" name="country" placeholder="Country (required)" value="{{ country }}" required>
  <input type="text" name="state" placeholder="State (required)" value="{{ state }}" required>
  <input type="text" name="city" placeholder="City (required)" value="{{ city }}" required>
  <input type="text" name="q" placeholder="Role or skill keyword" value="{{ q }}">
  <input type="number" name="radius" placeholder="Radius km (optional)" value="{{ radius }}" min="1" step="1">
  <button type="submit">Search Roles</button>
</form>

{% if searched %}
  <h2>{{ jobs|length }} Matching Role{{ '' if jobs|length == 1 else 's' }}</h2>
  {% if not jobs %}
    <div class="warn">No jobs matched that location/keyword filter. Try broadening your city or removing the keyword.</div>
  {% endif %}
  {% for job in jobs %}
    <div class="card">
      <h3>
        {{ job.title }}
        {% if job.verified_salary_flags > 0 %}
          <span class="badge-flag">Salary Mismatch Verified ({{ job.verified_salary_flags }})</span>
        {% elif job.open_salary_flags > 0 %}
          <span class="badge-verified">Salary Flag Under Review ({{ job.open_salary_flags }})</span>
        {% endif %}
      </h3>
      <p><strong>{{ job.company }}</strong> · {{ job.area }}, {{ job.city }}, {{ job.state }}, {{ job.country }}</p>
      <p>
        <strong>{{ job.salary_currency }} {{ "{:,}".format(job.salary_min) }} – {{ "{:,}".format(job.salary_max) }}</strong>
        <span class="muted">({{ job.salary_period }})</span>
        {% if job.distance_km is not none %}
          · <span class="muted">{{ "%.1f"|format(job.distance_km) }} km away</span>
        {% endif %}
      </p>
      <p class="muted">Skills: {{ job.skills }}</p>
      <a href="{{ url_for('apply', job_id=job.id) }}">Apply Without Account</a>
    </div>
  {% endfor %}
{% else %}
  <div class="card">
    <h3>Start with your location</h3>
    <p class="muted">Enter Country, State, and City above to view transparent listings near you (for example: <strong>India / Karnataka / Bengaluru</strong> or <strong>UAE / Dubai / Dubai</strong>).</p>
  </div>
{% endif %}
"""
)

APPLY_HTML = (
    BASE_CSS
    + NAV_HTML
    + """
<h1>Apply: {{ job.title }}</h1>
<div class="card">
  <p><strong>{{ job.company }}</strong> · {{ job.area }}, {{ job.city }}, {{ job.state }}, {{ job.country }}</p>
  <p><strong>{{ job.salary_currency }} {{ "{:,}".format(job.salary_min) }} – {{ "{:,}".format(job.salary_max) }}</strong> <span class="muted">({{ job.salary_period }})</span></p>
  <p class="muted">Skills: {{ job.skills }}</p>
</div>

{% if msg %}
  <div class="msg">{{ msg }}</div>
{% endif %}
{% if err %}
  <div class="err">{{ err }}</div>
{% endif %}

<form method="post" class="grid" style="grid-template-columns: 1fr;">
  <input type="text" name="candidate_name" placeholder="Full Name" required>
  <input type="email" name="candidate_email" placeholder="Email Address (used to check status)" required>
  <input type="text" name="candidate_skills" placeholder="Your key skills (e.g. Python, SQL, FastAPI)" required>
  <textarea name="resume_note" rows="4" placeholder="Short summary, relevant experience, or portfolio/resume link" required></textarea>
  <button type="submit">Submit Application</button>
</form>
"""
)

STATUS_HTML = (
    BASE_CSS
    + NAV_HTML
    + """
<h1>Check Application Status</h1>
<p class="muted">Enter the email you used when applying. No login or password required.</p>

<form method="get" action="{{ url_for('status') }}" class="grid" style="grid-template-columns: 1fr auto;">
  <input type="email" name="email" placeholder="you@example.com" value="{{ email }}" required>
  <button type="submit">Track</button>
</form>

{% if email %}
  <h2>Applications for {{ email }}</h2>
  {% if not apps %}
    <div class="warn">No applications found for that email address.</div>
  {% endif %}
  {% for a in apps %}
    <div class="card">
      <h3>{{ a.title }} — {{ a.company }}</h3>
      <p>
        Status: <strong>{{ a.status|upper }}</strong>
        · Applied: <span class="muted">{{ a.applied_at[:10] }}</span>
        · HR Response Due: <span class="muted">{{ a.response_due }}</span>
      </p>
      {% if a.status == 'rejected' and a.rejection_reason %}
        <div class="err" style="margin-top: 10px; margin-bottom: 0;">
          <strong>HR Rejection Reason:</strong> {{ a.rejection_reason }}
        </div>
      {% elif a.status == 'shortlisted' %}
        <div class="msg" style="margin-top: 10px; margin-bottom: 0;">
          Shortlisted by HR. Check your email for next steps.
        </div>
      {% elif a.status == 'pending' %}
        <p class="muted">Awaiting HR decision within the 3-working-day SLA window.</p>
      {% endif %}
    </div>
  {% endfor %}
{% endif %}
"""
)

REPORT_HTML = (
    BASE_CSS
    + NAV_HTML
    + """
<h1>Report Salary Mismatch</h1>
<p class="muted">If a company offered less than the transparent salary range posted in the JD, flag it here for Admin review.</p>

{% if msg %}
  <div class="msg">{{ msg }}</div>
{% endif %}
{% if err %}
  <div class="err">{{ err }}</div>
{% endif %}

<form method="post" class="grid" style="grid-template-columns: 1fr;">
  <select name="job_id" required>
    <option value="">Select the Job Listing</option>
    {% for j in jobs %}
      <option value="{{ j.id }}">{{ j.company }} — {{ j.title }} ({{ j.salary_currency }} {{ "{:,}".format(j.salary_min) }}–{{ "{:,}".format(j.salary_max) }} {{ j.salary_period }})</option>
    {% endfor %}
  </select>
  <input type="email" name="candidate_email" placeholder="Your Email Address" required>
  <input type="text" name="jd_salary" placeholder="Salary listed in JD (e.g. INR 12L - 16L annual)" required>
  <input type="text" name="offered_salary" placeholder="Actual salary offered in call/email" required>
  <textarea name="details" rows="4" placeholder="Describe what happened (date, recruiter name, offer details)" required></textarea>
  <button type="submit">Submit Report</button>
</form>
"""
)


@app.route("/")
def index():
    db = get_db()
    sync_overdue_strikes(db)

    country = (request.args.get("country") or "").strip()
    state = (request.args.get("state") or "").strip()
    city = (request.args.get("city") or "").strip()
    q = (request.args.get("q") or "").strip()
    radius_raw = (request.args.get("radius") or "").strip()

    searched = bool(country and state and city)
    jobs = []

    if searched:
        sql = """
            SELECT
                j.*,
                (
                    SELECT COUNT(*)
                    FROM salary_reports sr
                    JOIN jobs j2 ON j2.id = sr.job_id
                    WHERE LOWER(j2.company) = LOWER(j.company)
                      AND sr.status = 'verified'
                ) AS verified_salary_flags,
                (
                    SELECT COUNT(*)
                    FROM salary_reports sr
                    JOIN jobs j2 ON j2.id = sr.job_id
                    WHERE LOWER(j2.company) = LOWER(j.company)
                      AND sr.status = 'open'
                ) AS open_salary_flags
            FROM jobs j
            WHERE LOWER(j.country) = LOWER(?)
              AND LOWER(j.state) = LOWER(?)
              AND LOWER(j.city) = LOWER(?)
        """
        params = [country, state, city]
        if q:
            like = f"%{q}%"
            sql += " AND (LOWER(j.title) LIKE LOWER(?) OR LOWER(j.skills) LIKE LOWER(?) OR LOWER(j.company) LIKE LOWER(?))"
            params.extend([like, like, like])
        sql += " ORDER BY j.id DESC"

        rows = db.execute(sql, params).fetchall()
        center_lat = rows[0]["lat"] if rows else None
        center_lon = rows[0]["lon"] if rows else None
        radius_val = float(radius_raw) if radius_raw.replace(".", "", 1).isdigit() else None

        for r in rows:
            item = dict(r)
            if center_lat is not None and center_lon is not None:
                dist = haversine_km(center_lat, center_lon, r["lat"], r["lon"])
            else:
                dist = None
            item["distance_km"] = dist
            if radius_val is not None and dist is not None and dist > radius_val:
                continue
            jobs.append(item)

    return render_template_string(
        INDEX_HTML,
        country=country,
        state=state,
        city=city,
        q=q,
        radius=radius_raw,
        searched=searched,
        jobs=jobs,
    )


@app.route("/apply/<int:job_id>", methods=["GET", "POST"])
def apply(job_id: int):
    db = get_db()
    job = db.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if not job:
        return "Job not found", 404

    msg = None
    err = None

    if request.method == "POST":
        name = (request.form.get("candidate_name") or "").strip()
        email = (request.form.get("candidate_email") or "").strip().lower()
        skills = (request.form.get("candidate_skills") or "").strip()
        note = (request.form.get("resume_note") or "").strip()

        if not (name and email and skills and note):
            err = "All fields are required."
        else:
            now = utc_now()
            due_date = add_working_days(now, days=3).date().isoformat()
            db.execute(
                """
                INSERT INTO applications (
                    job_id, candidate_name, candidate_email, candidate_skills,
                    resume_note, applied_at, response_due
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (job_id, name, email, skills, note, now.isoformat(timespec="seconds"), due_date),
            )
            db.commit()
            msg = f"Application submitted! HR must respond by {due_date}. Track status using {email}."

    return render_template_string(APPLY_HTML, job=job, msg=msg, err=err)


@app.route("/status")
def status():
    db = get_db()
    sync_overdue_strikes(db)
    email = (request.args.get("email") or "").strip().lower()
    apps = []
    if email:
        apps = db.execute(
            """
            SELECT a.*, j.title, j.company
            FROM applications a
            JOIN jobs j ON j.id = a.job_id
            WHERE LOWER(a.candidate_email) = LOWER(?)
            ORDER BY a.id DESC
            """,
            (email,),
        ).fetchall()
    return render_template_string(STATUS_HTML, email=email, apps=apps)


@app.route("/report-salary", methods=["GET", "POST"])
def report_salary():
    db = get_db()
    jobs = db.execute("SELECT * FROM jobs ORDER BY id DESC").fetchall()
    msg = None
    err = None

    if request.method == "POST":
        job_id = request.form.get("job_id")
        email = (request.form.get("candidate_email") or "").strip().lower()
        jd_salary = (request.form.get("jd_salary") or "").strip()
        offered_salary = (request.form.get("offered_salary") or "").strip()
        details = (request.form.get("details") or "").strip()

        if not (job_id and email and jd_salary and offered_salary and details):
            err = "Please complete all fields before submitting your report."
        else:
            now = utc_now().isoformat(timespec="seconds")
            db.execute(
                """
                INSERT INTO salary_reports (
                    job_id, candidate_email, jd_salary, offered_salary, details, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (int(job_id), email, jd_salary, offered_salary, details, now),
            )
            db.commit()
            msg = "Salary mismatch report submitted for Admin review. Thank you for keeping KILCK transparent."

    return render_template_string(REPORT_HTML, jobs=jobs, msg=msg, err=err)


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=True)