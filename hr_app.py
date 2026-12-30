from functools import wraps

from flask import Flask, g, redirect, render_template_string, request, session, url_for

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
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
init_db()

BOILERPLATE_PHRASES = (
    "better candidates",
    "other candidates",
    "not a good fit",
    "not a cultural fit",
    "decided to move forward",
    "wish you the best",
    "position has been filled",
    "careful consideration",
)


def get_db():
    if "db" not in g:
        g.db = connect_db()
    return g.db


@app.teardown_appcontext
def close_db(exception):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def hr_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not (session.get("hr_authenticated") or session.get("admin_authenticated")):
            return redirect(url_for("login"))
        return fn(*args, **kwargs)

    return wrapper


def admin_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not session.get("admin_authenticated"):
            return redirect(url_for("dashboard", err="Admin login required."))
        return fn(*args, **kwargs)

    return wrapper


def is_valid_rejection_reason(reason: str) -> tuple[bool, str]:
    cleaned = reason.strip()
    if len(cleaned) < 25:
        return False, "Rejection reason must be at least 25 characters with specific feedback."
    lowered = cleaned.lower()
    for phrase in BOILERPLATE_PHRASES:
        if phrase in lowered:
            return False, f"Generic boilerplate rejected ('{phrase}'). Give specific skill/experience feedback."
    return True, ""


NAV_HTML = """
<nav>
  <a href="{{ url_for('dashboard') }}" class="brand">
    <span class="brand-dot"></span>KILCK<span class="brand-sub">HR & ADMIN</span>
  </a>
  <div class="nav-links">
    {% if session.get('hr_authenticated') or session.get('admin_authenticated') %}
      <a href="{{ url_for('dashboard') }}">Dashboard</a>
      <a href="{{ url_for('post_job') }}">Post Job</a>
      {% if session.get('admin_authenticated') %}
        <a href="{{ url_for('admin_panel') }}">Admin Panel</a>
        <a href="{{ url_for('logout') }}">Logout (ADMIN)</a>
      {% else %}
        <a href="{{ url_for('logout') }}">Logout (HR)</a>
      {% endif %}
    {% else %}
      <a href="{{ url_for('login') }}">Login</a>
    {% endif %}
  </div>
</nav>
"""

LOGIN_HTML = (
    BASE_CSS
    + NAV_HTML
    + """
<h1>HR / Admin Login</h1>
<p class="muted">Enter your HR or Admin passcode to manage jobs, SLA responses, and compliance flags.</p>
{% if err %}
  <div class="err">{{ err }}</div>
{% endif %}
<form method="post" class="grid" style="grid-template-columns: 1fr auto;">
  <input type="password" name="passcode" placeholder="Enter HR or Admin Passcode" required>
  <button type="submit">Sign In</button>
</form>
"""
)

DASHBOARD_HTML = (
    BASE_CSS
    + NAV_HTML
    + """
<h1>HR & SLA Dashboard</h1>
<p class="muted">Pending applications must be shortlisted or rejected within 3 working days. Overdue strikes accrue ₹500 each (capped at ₹{{ "{:,}".format(cap) }}).</p>

{% if msg %}
  <div class="msg">{{ msg }}</div>
{% endif %}
{% if err %}
  <div class="err">{{ err }}</div>
{% endif %}

<h2>Applications ({{ apps|length }})</h2>
{% if not apps %}
  <div class="card"><p class="muted">No applications yet.</p></div>
{% endif %}
{% for a in apps %}
  <div class="card">
    <h3>{{ a.title }} — {{ a.company }}</h3>
    <p>
      <strong>{{ a.candidate_name }}</strong> ({{ a.candidate_email }})
      · Status: <strong>{{ a.status|upper }}</strong>
      · Due: <span class="muted">{{ a.response_due }}</span>
    </p>
    <p class="muted">Skills: {{ a.candidate_skills }}</p>
    <p>{{ a.resume_note }}</p>
    {% if a.status == 'pending' %}
      <div class="grid" style="margin-top: 12px; margin-bottom: 0;">
        <form method="post" action="{{ url_for('decide', app_id=a.id) }}">
          <input type="hidden" name="action" value="shortlist">
          <button type="submit" style="background: var(--ok); border-color: var(--ok);">Shortlist</button>
        </form>
        <form method="post" action="{{ url_for('decide', app_id=a.id) }}" class="grid" style="margin-bottom: 0; grid-template-columns: 1fr auto;">
          <input type="hidden" name="action" value="reject">
          <input type="text" name="rejection_reason" placeholder="Specific rejection reason (min 25 chars)" required>
          <button type="submit">Reject</button>
        </form>
      </div>
    {% elif a.rejection_reason %}
      <div class="err" style="margin-top: 10px; margin-bottom: 0;">
        <strong>Rejection Reason:</strong> {{ a.rejection_reason }}
      </div>
    {% endif %}
  </div>
{% endfor %}

<h2>Company SLA Strikes</h2>
{% if not strikes %}
  <div class="card"><p class="muted">No overdue SLA strikes recorded.</p></div>
{% endif %}
{% for s in strikes %}
  <div class="card">
    <p>
      <strong>{{ s.company }}</strong>
      · Strikes: <strong>{{ s.strikes }}</strong>
      · Unpaid Penalty: <strong>₹{{ "{:,}".format(s.unpaid_penalty_inr) }}</strong>
      <span class="muted">(cap ₹{{ "{:,}".format(cap) }})</span>
    </p>
  </div>
{% endfor %}
"""
)

POST_JOB_HTML = (
    BASE_CSS
    + NAV_HTML
    + """
<h1>Post a Transparent Job</h1>
<p class="muted">Salary range is mandatory on KILCK.</p>
{% if msg %}
  <div class="msg">{{ msg }}</div>
{% endif %}
{% if err %}
  <div class="err">{{ err }}</div>
{% endif %}
<form method="post" class="grid">
  <input type="text" name="title" placeholder="Job Title" required>
  <input type="text" name="company" placeholder="Company Name" required>
  <input type="text" name="country" placeholder="Country (e.g. India)" required>
  <input type="text" name="state" placeholder="State (e.g. Karnataka)" required>
  <input type="text" name="city" placeholder="City (e.g. Bengaluru)" required>
  <input type="text" name="area" placeholder="Area (e.g. Indiranagar)" required>
  <input type="text" name="salary_currency" placeholder="Currency (e.g. INR, AED)" value="INR" required>
  <input type="number" name="salary_min" placeholder="Min Salary" min="1" required>
  <input type="number" name="salary_max" placeholder="Max Salary" min="1" required>
  <select name="salary_period" required>
    <option value="annual">annual</option>
    <option value="monthly">monthly</option>
  </select>
  <input type="text" name="skills" placeholder="Required skills (comma separated)" required>
  <button type="submit">Publish Job</button>
</form>
"""
)

ADMIN_HTML = (
    BASE_CSS
    + NAV_HTML
    + """
<h1>Admin Compliance Panel</h1>
<p class="muted">Review candidate salary-mismatch reports and clear company penalties with an immutable payment reference.</p>
{% if msg %}
  <div class="msg">{{ msg }}</div>
{% endif %}
{% if err %}
  <div class="err">{{ err }}</div>
{% endif %}

<h2>Salary Mismatch Reports ({{ reports|length }})</h2>
{% if not reports %}
  <div class="card"><p class="muted">No salary mismatch reports submitted yet.</p></div>
{% endif %}
{% for r in reports %}
  <div class="card">
    <h3>{{ r.company }} — {{ r.title }}</h3>
    <p>
      Reporter: <strong>{{ r.candidate_email }}</strong>
      · Status: <strong>{{ r.status|upper }}</strong>
      · JD: <span class="muted">{{ r.jd_salary }}</span>
      · Offered: <strong>{{ r.offered_salary }}</strong>
    </p>
    <p>{{ r.details }}</p>
    {% if r.status == 'open' %}
      <div class="grid" style="max-width: 420px; margin-bottom: 0;">
        <form method="post" action="{{ url_for('update_report', report_id=r.id) }}">
          <input type="hidden" name="status" value="verified">
          <button type="submit">Mark Verified</button>
        </form>
        <form method="post" action="{{ url_for('update_report', report_id=r.id) }}">
          <input type="hidden" name="status" value="dismissed">
          <button type="submit" style="background: var(--border); border-color: var(--border);">Dismiss</button>
        </form>
      </div>
    {% endif %}
  </div>
{% endfor %}

<h2>Company Strikes & Penalties</h2>
{% if not strikes %}
  <div class="card"><p class="muted">No active company penalties.</p></div>
{% endif %}
{% for s in strikes %}
  <div class="card">
    <p>
      <strong>{{ s.company }}</strong>
      · Strikes: <strong>{{ s.strikes }}</strong>
      · Unpaid Penalty: <strong>₹{{ "{:,}".format(s.unpaid_penalty_inr) }}</strong>
      <span class="muted">(cap ₹{{ "{:,}".format(cap) }})</span>
    </p>
    {% if s.unpaid_penalty_inr > 0 %}
      <form method="post" action="{{ url_for('clear_penalty') }}" class="grid" style="max-width: 520px; margin-top: 10px; margin-bottom: 0; grid-template-columns: 1fr auto;">
        <input type="hidden" name="company" value="{{ s.company }}">
        <input type="text" name="payment_ref" placeholder="Payment reference / UTR (required)" required>
        <button type="submit" style="background: var(--ok); border-color: var(--ok);">Mark Penalty Paid</button>
      </form>
    {% endif %}
  </div>
{% endfor %}

<h2>Penalty Payment Audit Log ({{ payments|length }})</h2>
{% if not payments %}
  <div class="card"><p class="muted">No penalty payments recorded yet.</p></div>
{% endif %}
{% for p in payments %}
  <div class="card">
    <p>
      <strong>{{ p.company }}</strong>
      · Paid: <strong>₹{{ "{:,}".format(p.amount_inr) }}</strong>
      · Ref: <strong>{{ p.payment_ref }}</strong>
      · Cleared by: <span class="muted">{{ p.cleared_by }}</span>
      · Date: <span class="muted">{{ p.paid_at }}</span>
    </p>
  </div>
{% endfor %}
"""
)


@app.route("/login", methods=["GET", "POST"])
def login():
    err = None
    if request.method == "POST":
        code = (request.form.get("passcode") or "").strip()
        if code == ADMIN_PASSCODE:
            session.clear()
            session["admin_authenticated"] = True
            return redirect(url_for("dashboard"))
        if code == HR_PASSCODE:
            session.clear()
            session["hr_authenticated"] = True
            return redirect(url_for("dashboard"))
        err = "Invalid passcode."
    return render_template_string(LOGIN_HTML, err=err)


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/")
@hr_required
def dashboard():
    db = get_db()
    sync_overdue_strikes(db)
    apps = db.execute(
        """
        SELECT a.*, j.title, j.company
        FROM applications a
        JOIN jobs j ON j.id = a.job_id
        ORDER BY a.id DESC
        """
    ).fetchall()
    strikes = db.execute("SELECT * FROM company_strikes ORDER BY strikes DESC, company ASC").fetchall()
    return render_template_string(
        DASHBOARD_HTML,
        apps=apps,
        strikes=strikes,
        cap=FINE_CAP_INR,
        msg=request.args.get("msg"),
        err=request.args.get("err"),
    )


@app.route("/decide/<int:app_id>", methods=["POST"])
@hr_required
def decide(app_id: int):
    db = get_db()
    action = (request.form.get("action") or "").strip().lower()
    now_iso = utc_now().isoformat(timespec="seconds")

    if action == "shortlist":
        db.execute(
            "UPDATE applications SET status = 'shortlisted', responded_at = ? WHERE id = ? AND status = 'pending'",
            (now_iso, app_id),
        )
        db.commit()
        return redirect(url_for("dashboard", msg="Candidate shortlisted."))

    if action == "reject":
        reason = (request.form.get("rejection_reason") or "").strip()
        ok, err_msg = is_valid_rejection_reason(reason)
        if not ok:
            return redirect(url_for("dashboard", err=err_msg))
        db.execute(
            """
            UPDATE applications
            SET status = 'rejected', rejection_reason = ?, responded_at = ?
            WHERE id = ? AND status = 'pending'
            """,
            (reason, now_iso, app_id),
        )
        db.commit()
        return redirect(url_for("dashboard", msg="Rejection saved with specific feedback."))

    return redirect(url_for("dashboard", err="Unknown action."))


@app.route("/post-job", methods=["GET", "POST"])
@hr_required
def post_job():
    msg = None
    err = None
    if request.method == "POST":
        title = (request.form.get("title") or "").strip()
        company = (request.form.get("company") or "").strip()
        country = (request.form.get("country") or "").strip()
        state = (request.form.get("state") or "").strip()
        city = (request.form.get("city") or "").strip()
        area = (request.form.get("area") or "").strip()
        currency = (request.form.get("salary_currency") or "INR").strip().upper()
        period = (request.form.get("salary_period") or "annual").strip().lower()
        skills = (request.form.get("skills") or "").strip()
        try:
            s_min = int(request.form.get("salary_min") or "0")
            s_max = int(request.form.get("salary_max") or "0")
        except ValueError:
            s_min, s_max = 0, 0

        if not (title and company and country and state and city and area and skills) or s_min <= 0 or s_max < s_min:
            err = "All fields are required and max salary must be greater than or equal to min salary."
        else:
            db = get_db()
            db.execute(
                """
                INSERT INTO jobs (
                    title, company, country, state, city, area,
                    salary_currency, salary_min, salary_max, salary_period, skills, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    title,
                    company,
                    country,
                    state,
                    city,
                    area,
                    currency,
                    s_min,
                    s_max,
                    period,
                    skills,
                    utc_now().isoformat(timespec="seconds"),
                ),
            )
            db.commit()
            msg = f"Published '{title}' at {company}."

    return render_template_string(POST_JOB_HTML, msg=msg, err=err)


@app.route("/admin")
@admin_required
def admin_panel():
    db = get_db()
    sync_overdue_strikes(db)
    reports = db.execute(
        """
        SELECT r.*, j.title, j.company
        FROM salary_reports r
        JOIN jobs j ON j.id = r.job_id
        ORDER BY r.id DESC
        """
    ).fetchall()
    strikes = db.execute("SELECT * FROM company_strikes ORDER BY strikes DESC, company ASC").fetchall()
    payments = db.execute("SELECT * FROM penalty_payments ORDER BY id DESC").fetchall()
    return render_template_string(
        ADMIN_HTML,
        reports=reports,
        strikes=strikes,
        payments=payments,
        cap=FINE_CAP_INR,
        msg=request.args.get("msg"),
        err=request.args.get("err"),
    )


@app.route("/admin/report/<int:report_id>", methods=["POST"])
@admin_required
def update_report(report_id: int):
    new_status = (request.form.get("status") or "").strip().lower()
    if new_status not in ("verified", "dismissed"):
        return redirect(url_for("admin_panel", err="Invalid report status."))
    db = get_db()
    db.execute("UPDATE salary_reports SET status = ? WHERE id = ?", (new_status, report_id))
    db.commit()
    return redirect(url_for("admin_panel", msg=f"Report #{report_id} marked as {new_status}."))


@app.route("/admin/clear-penalty", methods=["POST"])
@admin_required
def clear_penalty():
    company = (request.form.get("company") or "").strip()
    payment_ref = (request.form.get("payment_ref") or "").strip()
    if not company or not payment_ref:
        return redirect(url_for("admin_panel", err="Company and payment reference are required."))

    db = get_db()
    row = db.execute(
        "SELECT unpaid_penalty_inr FROM company_strikes WHERE company = ?",
        (company,),
    ).fetchone()
    if not row or row["unpaid_penalty_inr"] <= 0:
        return redirect(url_for("admin_panel", err=f"No unpaid penalty found for {company}."))

    now_iso = utc_now().isoformat(timespec="seconds")
    amount = int(row["unpaid_penalty_inr"])
    db.execute(
        """
        INSERT INTO penalty_payments (company, amount_inr, payment_ref, cleared_by, paid_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (company, amount, payment_ref, "admin", now_iso),
    )
    db.execute(
        "UPDATE company_strikes SET unpaid_penalty_inr = 0, updated_at = ? WHERE company = ?",
        (now_iso, company),
    )
    db.commit()
    return redirect(url_for("admin_panel", msg=f"Cleared ₹{amount:,} for {company} (Ref: {payment_ref})."))


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5001, debug=True)