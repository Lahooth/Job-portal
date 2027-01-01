import os

from flask import Flask, redirect, render_template_string, request, url_for

from shared import (
    BASE_CSS,
    SLA_WORKING_DAYS,
    add_working_days,
    connect_db,
    haversine_km,
    init_db,
    sync_overdue_strikes,
    utc_now,
)

app = Flask(__name__)
init_db()

OPEN_JOB_FILTER = "COALESCE(status, 'open') = 'open'"

NAV_HTML = """
<nav>
  <a class="brand" href="{{ url_for('home') }}">
    <span class="brand-dot"></span>
    <span>KILCK</span>
    <span class="brand-sub">TRANSPARENT JOBS</span>
  </a>
  <div class="nav-links">
    <a href="{{ url_for('home') }}">Jobs</a>
    <a href="{{ url_for('tracker') }}">My Applications</a>
  </div>
</nav>
"""

HOME_TEMPLATE = (
    BASE_CSS
    + NAV_HTML
    + """
<h1>Open Transparent Jobs</h1>
<p class="muted">Every listing shows salary upfront. HR has {{ sla_days }} working days to respond.</p>

<form method="get" action="{{ url_for('home') }}" style="margin:16px 0;">
  <div class="grid">
    <input type="text" name="q" value="{{ q }}" placeholder="Search title, company, or skill">
    <input type="text" name="city" value="{{ city }}" placeholder="City (e.g. Chennai, Bengaluru)">
    <button type="submit">Search</button>
  </div>
</form>

{% if jobs %}
  {% for job in jobs %}
    <div class="card">
      <strong>{{ job['title'] }}</strong> &mdash; {{ job['company'] }}
      <div class="muted" style="margin-top:4px;">
        {{ job['area'] }}, {{ job['city'] }}, {{ job['state'] }}, {{ job['country'] }}
        &middot; {{ job['salary_currency'] }} {{ job['salary_min'] }}&ndash;{{ job['salary_max'] }} ({{ job['salary_period'] }})
      </div>
      <div class="muted" style="margin-top:4px;">Skills: {{ job['skills'] }}</div>
      <div style="margin-top:12px;">
        <a href="{{ url_for('job_detail', job_id=job['id']) }}">View &amp; Apply</a>
      </div>
    </div>
  {% endfor %}
{% else %}
  <div class="card"><span class="muted">No open jobs match your search.</span></div>
{% endif %}
</body></html>
"""
)

JOB_DETAIL_TEMPLATE = (
    BASE_CSS
    + NAV_HTML
    + """
<h1>{{ job['title'] }}</h1>
<p class="muted">
  {{ job['company'] }} &middot; {{ job['area'] }}, {{ job['city'] }}, {{ job['state'] }}, {{ job['country'] }}
</p>
<div class="card">
  <strong>Salary:</strong> {{ job['salary_currency'] }} {{ job['salary_min'] }}&ndash;{{ job['salary_max'] }} ({{ job['salary_period'] }})
  <div class="muted" style="margin-top:6px;">Skills: {{ job['skills'] }}</div>
</div>

{% if error %}<div class="err">{{ error }}</div>{% endif %}
{% if message %}<div class="msg">{{ message }}</div>{% endif %}

<h2>Apply Now</h2>
<form method="post">
  <div class="grid">
    <input type="text" name="candidate_name" placeholder="Your full name" required>
    <input type="email" name="candidate_email" placeholder="Your email" required>
    <input type="text" name="candidate_skills" placeholder="Your skills" required>
    <input type="text" name="resume_note" placeholder="Short note / portfolio link">
    <button type="submit">Submit Application</button>
  </div>
</form>
</body></html>
"""
)

TRACKER_TEMPLATE = (
    BASE_CSS
    + NAV_HTML
    + """
<h1>Application Tracker</h1>
<form method="get" action="{{ url_for('tracker') }}" style="margin:16px 0;">
  <div class="grid">
    <input type="email" name="email" value="{{ email }}" placeholder="Enter your email to check status" required>
    <button type="submit">Check Status</button>
  </div>
</form>

{% if email %}
  {% if applications %}
    {% for app in applications %}
      <div class="card">
        <strong>{{ app['job_title'] }}</strong> &mdash; {{ app['company'] }}
        <div class="muted" style="margin-top:4px;">
          Status: {{ app['status'] }} &middot; SLA Due: {{ app['response_due'] }}
        </div>
        {% if app['rejection_reason'] %}
          <div class="warn" style="margin-top:8px;">Feedback: {{ app['rejection_reason'] }}</div>
        {% endif %}
      </div>
    {% endfor %}
  {% else %}
    <div class="card"><span class="muted">No applications found for {{ email }}.</span></div>
  {% endif %}
{% endif %}
</body></html>
"""
)


@app.route("/")
def home():
    q = (request.args.get("q") or "").strip()
    city = (request.args.get("city") or "").strip()

    clauses = [OPEN_JOB_FILTER]
    params = []

    if q:
        like = f"%{q}%"
        clauses.append("(title LIKE ? OR company LIKE ? OR skills LIKE ?)")
        params.extend([like, like, like])

    if city:
        clauses.append("LOWER(city) LIKE ?")
        params.append(f"%{city.lower()}%")

    sql = f"SELECT * FROM jobs WHERE {' AND '.join(clauses)} ORDER BY id DESC"

    conn = connect_db()
    try:
        sync_overdue_strikes(conn)
        jobs = conn.execute(sql, tuple(params)).fetchall()
    finally:
        conn.close()

    return render_template_string(
        HOME_TEMPLATE,
        jobs=jobs,
        q=q,
        city=city,
        sla_days=SLA_WORKING_DAYS,
    )


@app.route("/jobs/<int:job_id>", methods=["GET", "POST"])
def job_detail(job_id: int):
    conn = connect_db()
    try:
        job = conn.execute(
            f"SELECT * FROM jobs WHERE id = ? AND {OPEN_JOB_FILTER}",
            (job_id,),
        ).fetchone()
        if not job:
            return redirect(url_for("home"))

        error = None
        message = None
        if request.method == "POST":
            name = (request.form.get("candidate_name") or "").strip()
            email = (request.form.get("candidate_email") or "").strip()
            skills = (request.form.get("candidate_skills") or "").strip()
            note = (request.form.get("resume_note") or "").strip()

            if not name or not email or not skills:
                error = "Name, email, and skills are required."
            else:
                now = utc_now()
                due = add_working_days(now, SLA_WORKING_DAYS)
                conn.execute(
                    """
                    INSERT INTO applications (
                        job_id, candidate_name, candidate_email, candidate_skills,
                        resume_note, status, applied_at, response_due
                    )
                    VALUES (?, ?, ?, ?, ?, 'pending', ?, ?)
                    """,
                    (
                        job_id,
                        name,
                        email,
                        skills,
                        note,
                        now.isoformat(timespec="seconds"),
                        due.isoformat(timespec="seconds"),
                    ),
                )
                conn.commit()
                message = "Application submitted. SLA timer is active."

        return render_template_string(
            JOB_DETAIL_TEMPLATE,
            job=job,
            error=error,
            message=message,
        )
    finally:
        conn.close()


@app.route("/tracker")
def tracker():
    email = (request.args.get("email") or "").strip()
    applications = []
    if email:
        conn = connect_db()
        try:
            sync_overdue_strikes(conn)
            applications = conn.execute(
                """
                SELECT a.*, j.title AS job_title, j.company AS company
                FROM applications a
                JOIN jobs j ON j.id = a.job_id
                WHERE LOWER(a.candidate_email) = LOWER(?)
                ORDER BY a.id DESC
                """,
                (email,),
            ).fetchall()
        finally:
            conn.close()

    return render_template_string(TRACKER_TEMPLATE, email=email, applications=applications)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    app.run(host="0.0.0.0", port=port, debug=True)
