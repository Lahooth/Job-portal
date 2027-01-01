import os
from functools import wraps

from flask import (
    Flask,
    flash,
    redirect,
    render_template_string,
    request,
    session,
    url_for,
)

from shared import (
    ADMIN_PASSCODE,
    BASE_CSS,
    FINE_CAP_INR,
    HR_PASSCODE,
    PENALTY_PER_STRIKE_INR,
    SECRET_KEY,
    SLA_WORKING_DAYS,
    add_working_days,
    connect_db,
    init_db,
    sync_overdue_strikes,
    utc_now,
)

app = Flask(__name__)
app.secret_key = SECRET_KEY
init_db()


def ensure_job_status_columns() -> None:
    conn = connect_db()
    try:
        try:
            conn.execute("ALTER TABLE jobs ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT 'open'")
            conn.execute("ALTER TABLE jobs ADD COLUMN IF NOT EXISTS closed_reason TEXT")
            conn.execute("ALTER TABLE jobs ADD COLUMN IF NOT EXISTS closed_at TEXT")
            conn.commit()
        except Exception:
            conn.rollback()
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


ensure_job_status_columns()


def hr_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not session.get("hr_auth"):
            return redirect(url_for("login", next=request.path))
        return fn(*args, **kwargs)

    return wrapper


NAV_HTML = """
<nav>
  <a class="brand" href="{{ url_for('dashboard') }}">
    <span class="brand-dot"></span>
    <span>KILCK</span>
    <span class="brand-sub">HR &amp; SLA CONSOLE</span>
  </a>
  <div class="nav-links">
    <a href="{{ url_for('dashboard') }}">Dashboard</a>
    <a href="{{ url_for('dashboard', tab='completed') }}">Completed Jobs</a>
    <a href="{{ url_for('logout') }}">Logout</a>
  </div>
</nav>
"""

EXTRA_CSS = """
<style>
  .tabs { display: flex; gap: 10px; margin-bottom: 16px; flex-wrap: wrap; }
  .tab-link {
    display: inline-block;
    padding: 8px 14px;
    border-radius: 8px;
    border: 1px solid var(--border);
    background: var(--panel);
    color: var(--text);
    text-decoration: none;
    font-size: 14px;
    font-weight: 600;
  }
  .tab-link.active { border-color: var(--accent); background: rgba(239, 68, 68, 0.16); }
  .actions { display: flex; gap: 10px; flex-wrap: wrap; margin-top: 12px; }
  .actions a, .actions button { width: auto; text-decoration: none; display: inline-block; }
  .btn-secondary {
    background: #1f2937;
    border-color: var(--border);
    color: var(--text);
    padding: 9px 14px;
    border-radius: 8px;
    font-weight: 600;
    font-size: 14px;
  }
  .btn-danger {
    background: #b91c1c;
    border-color: #ef4444;
    color: #fff;
    padding: 9px 14px;
    border-radius: 8px;
    font-weight: 600;
    font-size: 14px;
  }
  .modal-backdrop {
    position: fixed;
    inset: 0;
    background: rgba(0, 0, 0, 0.72);
    display: none;
    align-items: center;
    justify-content: center;
    padding: 16px;
    z-index: 999;
  }
  .modal-backdrop.open { display: flex; }
  .modal-card {
    width: 100%;
    max-width: 480px;
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 20px;
  }
  .radio-row { display: flex; gap: 14px; margin: 10px 0 14px; flex-wrap: wrap; }
  .radio-row label { display: inline-flex; align-items: center; gap: 6px; cursor: pointer; }
  .radio-row input[type="radio"] { width: auto; }
  .badge {
    display: inline-block;
    padding: 3px 8px;
    border-radius: 999px;
    font-size: 12px;
    border: 1px solid var(--border);
    color: var(--muted);
  }
</style>
"""

LOGIN_TEMPLATE = (
    BASE_CSS
    + """
<div class="card" style="max-width:420px;margin:40px auto;">
  <h1>KILCK HR Login</h1>
  <p class="muted">Sign in to post, edit, close jobs, and manage SLA responses.</p>
  {% if error %}<div class="err">{{ error }}</div>{% endif %}
  <form method="post">
    <div class="grid" style="grid-template-columns:1fr;">
      <input type="password" name="passcode" placeholder="Enter HR passcode" required>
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
{% with messages = get_flashed_messages(with_categories=true) %}
  {% for category, msg in messages %}
    <div class="{{ 'err' if category == 'error' else 'msg' }}">{{ msg }}</div>
  {% endfor %}
{% endwith %}

<h1>HR Dashboard</h1>
<div class="tabs">
  <a class="tab-link {{ 'active' if tab != 'completed' else '' }}" href="{{ url_for('dashboard', tab='open') }}">
    Open Jobs ({{ open_jobs|length }})
  </a>
  <a class="tab-link {{ 'active' if tab == 'completed' else '' }}" href="{{ url_for('dashboard', tab='completed') }}">
    Completed Jobs ({{ completed_jobs|length }})
  </a>
</div>

{% if tab != 'completed' %}
  <div class="card">
    <h2>Post New Job</h2>
    <form method="post" action="{{ url_for('create_job') }}">
      <div class="grid">
        <input type="text" name="title" placeholder="Job title" required>
        <input type="text" name="company" placeholder="Company name" required>
        <input type="text" name="country" value="India" placeholder="Country" required>
        <input type="text" name="state" value="Karnataka" placeholder="State" required>
        <input type="text" name="city" value="Bengaluru" placeholder="City" required>
        <input type="text" name="area" value="Indiranagar" placeholder="Area" required>
        <input type="text" name="salary_currency" value="INR" placeholder="Currency" required>
        <input type="number" name="salary_min" placeholder="Min salary" required>
        <input type="number" name="salary_max" placeholder="Max salary" required>
        <select name="salary_period">
          <option value="monthly">monthly</option>
          <option value="annual">annual</option>
        </select>
        <input type="text" name="skills" placeholder="Skills (comma separated)" required>
        <button type="submit">Publish Job</button>
      </div>
    </form>
  </div>

  <h2>Open Jobs</h2>
  {% if open_jobs %}
    {% for job in open_jobs %}
      <div class="card">
        <strong>{{ job['title'] }}</strong> &mdash; {{ job['company'] }}
        <span class="badge">OPEN</span>
        <div class="muted" style="margin-top:4px;">
          {{ job['area'] }}, {{ job['city'] }}, {{ job['state'] }}, {{ job['country'] }}
          &middot; {{ job['salary_currency'] }} {{ job['salary_min'] }}&ndash;{{ job['salary_max'] }} ({{ job['salary_period'] }})
        </div>
        <div class="muted" style="margin-top:4px;">Skills: {{ job['skills'] }}</div>
        <div class="actions">
          <a class="btn-secondary" href="{{ url_for('edit_job', job_id=job['id']) }}">Edit Job</a>
          <button type="button"
                  class="btn-danger delete-job-btn"
                  data-job-id="{{ job['id'] }}"
                  data-job-title="{{ job['title'] }}">
            Delete Job
          </button>
        </div>
      </div>
    {% endfor %}
  {% else %}
    <div class="card"><span class="muted">No open jobs right now.</span></div>
  {% endif %}
{% else %}
  <h2>Completed Jobs</h2>
  {% if completed_jobs %}
    {% for job in completed_jobs %}
      <div class="card">
        <strong>{{ job['title'] }}</strong> &mdash; {{ job['company'] }}
        <span class="badge">CLOSED</span>
        <div class="muted" style="margin-top:4px;">
          Closed at: {{ job['closed_at'] or 'N/A' }}
        </div>
        <div class="warn" style="margin-top:8px;">
          Reason: {{ job['closed_reason'] or 'Position closed' }}
        </div>
      </div>
    {% endfor %}
  {% else %}
    <div class="card"><span class="muted">No completed jobs archived yet.</span></div>
  {% endif %}
{% endif %}

<h2>Applications ({{ applications|length }})</h2>
{% if applications %}
  {% for app in applications %}
    <div class="card">
      <strong>{{ app['candidate_name'] }}</strong> ({{ app['candidate_email'] }})
      <div class="muted" style="margin-top:4px;">
        Job: {{ app['job_title'] }} &middot; Status: {{ app['status'] }} &middot; Due: {{ app['response_due'] }}
      </div>
      <div class="muted" style="margin-top:4px;">Skills: {{ app['candidate_skills'] }}</div>
      {% if app['status'] == 'pending' %}
        <form method="post" action="{{ url_for('respond_application', app_id=app['id']) }}" style="margin-top:10px;">
          <div class="grid">
            <select name="decision">
              <option value="shortlisted">Shortlist</option>
              <option value="rejected">Reject</option>
            </select>
            <input type="text" name="rejection_reason" placeholder="Feedback (required if rejecting)">
            <button type="submit">Send Response</button>
          </div>
        </form>
      {% endif %}
    </div>
  {% endfor %}
{% else %}
  <div class="card"><span class="muted">No applications yet.</span></div>
{% endif %}

<h2>Company SLA Strikes</h2>
{% if strikes %}
  {% for s in strikes %}
    <div class="card">
      <strong>{{ s['company'] }}</strong> &mdash; Strikes: {{ s['strikes'] }} &middot; Unpaid Penalty: INR {{ s['unpaid_penalty_inr'] }}
    </div>
  {% endfor %}
{% else %}
  <div class="card"><span class="muted">No SLA strikes recorded.</span></div>
{% endif %}

<div id="deleteModal" class="modal-backdrop" aria-hidden="true">
  <div class="modal-card">
    <h3>Close / Delete Job</h3>
    <p id="deleteModalJobTitle" class="muted"></p>
    <form id="deleteJobForm" method="post">
      <div class="muted">Is the position closed?</div>
      <div class="radio-row">
        <label><input type="radio" name="position_closed" value="yes" required> Yes</label>
        <label><input type="radio" name="position_closed" value="no" required> No</label>
      </div>
      <div id="customReasonWrap" style="display:none;margin-bottom:14px;">
        <label class="muted" for="customReasonInput">Reason for removing this job (required)</label>
        <input id="customReasonInput" type="text" name="custom_reason" placeholder="e.g. Budget frozen, role paused">
      </div>
      <div id="modalError" class="err" style="display:none;"></div>
      <div class="actions">
        <button type="submit" class="btn-danger">Confirm &amp; Remove</button>
        <button type="button" id="cancelDeleteBtn" class="btn-secondary">Cancel</button>
      </div>
    </form>
  </div>
</div>

<script>
(() => {
  const modal = document.getElementById("deleteModal");
  const form = document.getElementById("deleteJobForm");
  const titleEl = document.getElementById("deleteModalJobTitle");
  const reasonWrap = document.getElementById("customReasonWrap");
  const reasonInput = document.getElementById("customReasonInput");
  const modalError = document.getElementById("modalError");
  const cancelBtn = document.getElementById("cancelDeleteBtn");

  function openDeleteModal(jobId, jobTitle) {
    form.action = `/jobs/${jobId}/delete`;
    titleEl.textContent = `Job: ${jobTitle}`;
    form.reset();
    reasonWrap.style.display = "none";
    reasonInput.required = false;
    modalError.style.display = "none";
    modalError.textContent = "";
    modal.classList.add("open");
    modal.setAttribute("aria-hidden", "false");
  }

  function closeDeleteModal() {
    modal.classList.remove("open");
    modal.setAttribute("aria-hidden", "true");
  }

  document.querySelectorAll(".delete-job-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      openDeleteModal(btn.dataset.jobId, btn.dataset.jobTitle || "");
    });
  });

  form.querySelectorAll('input[name="position_closed"]').forEach((radio) => {
    radio.addEventListener("change", () => {
      const isNo = radio.value === "no" && radio.checked;
      reasonWrap.style.display = isNo ? "block" : "none";
      reasonInput.required = isNo;
      if (!isNo) {
        modalError.style.display = "none";
      }
    });
  });

  form.addEventListener("submit", (e) => {
    const selected = form.querySelector('input[name="position_closed"]:checked');
    if (!selected) {
      e.preventDefault();
      modalError.textContent = "Please select Yes or No.";
      modalError.style.display = "block";
      return;
    }
    if (selected.value === "no" && !reasonInput.value.trim()) {
      e.preventDefault();
      modalError.textContent = "Please enter a custom reason when the position is not closed.";
      modalError.style.display = "block";
      reasonInput.focus();
    }
  });

  cancelBtn.addEventListener("click", closeDeleteModal);
  modal.addEventListener("click", (e) => {
    if (e.target === modal) closeDeleteModal();
  });
})();
</script>
</body></html>
"""
)

EDIT_JOB_TEMPLATE = (
    BASE_CSS
    + NAV_HTML
    + """
<h1>Edit Job</h1>
{% if error %}<div class="err">{{ error }}</div>{% endif %}
<div class="card">
  <form method="post">
    <div class="grid">
      <input type="text" name="title" value="{{ job['title'] }}" required>
      <input type="text" name="company" value="{{ job['company'] }}" required>
      <input type="text" name="country" value="{{ job['country'] }}" required>
      <input type="text" name="state" value="{{ job['state'] }}" required>
      <input type="text" name="city" value="{{ job['city'] }}" required>
      <input type="text" name="area" value="{{ job['area'] }}" required>
      <input type="text" name="salary_currency" value="{{ job['salary_currency'] }}" required>
      <input type="number" name="salary_min" value="{{ job['salary_min'] }}" required>
      <input type="number" name="salary_max" value="{{ job['salary_max'] }}" required>
      <select name="salary_period">
        <option value="monthly" {{ 'selected' if job['salary_period'] == 'monthly' else '' }}>monthly</option>
        <option value="annual" {{ 'selected' if job['salary_period'] == 'annual' else '' }}>annual</option>
      </select>
      <input type="text" name="skills" value="{{ job['skills'] }}" required>
      <button type="submit">Save Changes</button>
    </div>
  </form>
</div>
</body></html>
"""
)


@app.route("/login", methods=["GET", "POST"])
def login():
    error = None
    if request.method == "POST":
        passcode = (request.form.get("passcode") or "").strip()
        if passcode in {HR_PASSCODE, ADMIN_PASSCODE}:
            session["hr_auth"] = True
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
    tab = (request.args.get("tab") or "open").strip().lower()
    conn = connect_db()
    try:
        sync_overdue_strikes(conn)
        open_jobs = conn.execute(
            "SELECT * FROM jobs WHERE COALESCE(status, 'open') = 'open' ORDER BY id DESC"
        ).fetchall()
        completed_jobs = conn.execute(
            "SELECT * FROM jobs WHERE COALESCE(status, 'open') != 'open' ORDER BY id DESC"
        ).fetchall()
        applications = conn.execute(
            """
            SELECT a.*, j.title AS job_title
            FROM applications a
            JOIN jobs j ON j.id = a.job_id
            ORDER BY a.id DESC
            """
        ).fetchall()
        strikes = conn.execute(
            "SELECT * FROM company_strikes ORDER BY unpaid_penalty_inr DESC, company ASC"
        ).fetchall()
    finally:
        conn.close()

    return render_template_string(
        DASHBOARD_TEMPLATE,
        tab=tab,
        open_jobs=open_jobs,
        completed_jobs=completed_jobs,
        applications=applications,
        strikes=strikes,
    )


@app.route("/jobs", methods=["POST"])
@hr_required
def create_job():
    title = (request.form.get("title") or "").strip()
    company = (request.form.get("company") or "").strip()
    country = (request.form.get("country") or "").strip()
    state = (request.form.get("state") or "").strip()
    city = (request.form.get("city") or "").strip()
    area = (request.form.get("area") or "").strip()
    currency = (request.form.get("salary_currency") or "INR").strip()
    salary_min = int(request.form.get("salary_min") or 0)
    salary_max = int(request.form.get("salary_max") or 0)
    salary_period = (request.form.get("salary_period") or "monthly").strip()
    skills = (request.form.get("skills") or "").strip()

    if not title or not company or not skills:
        flash("Title, company, and skills are required.", "error")
        return redirect(url_for("dashboard"))

    conn = connect_db()
    try:
        conn.execute(
            """
            INSERT INTO jobs (
                title, company, country, state, city, area,
                salary_currency, salary_min, salary_max, salary_period,
                skills, created_at, status
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'open')
            """,
            (
                title,
                company,
                country,
                state,
                city,
                area,
                currency,
                salary_min,
                salary_max,
                salary_period,
                skills,
                utc_now().isoformat(timespec="seconds"),
            ),
        )
        conn.commit()
    finally:
        conn.close()

    flash("Job published.", "success")
    return redirect(url_for("dashboard"))


@app.route("/jobs/<int:job_id>/edit", methods=["GET", "POST"])
@hr_required
def edit_job(job_id: int):
    conn = connect_db()
    try:
        job = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if not job:
            flash("Job not found.", "error")
            return redirect(url_for("dashboard"))

        error = None
        if request.method == "POST":
            title = (request.form.get("title") or "").strip()
            company = (request.form.get("company") or "").strip()
            country = (request.form.get("country") or "").strip()
            state = (request.form.get("state") or "").strip()
            city = (request.form.get("city") or "").strip()
            area = (request.form.get("area") or "").strip()
            currency = (request.form.get("salary_currency") or "INR").strip()
            salary_min = int(request.form.get("salary_min") or 0)
            salary_max = int(request.form.get("salary_max") or 0)
            salary_period = (request.form.get("salary_period") or "monthly").strip()
            skills = (request.form.get("skills") or "").strip()

            if not title or not company or not skills:
                error = "Title, company, and skills are required."
            else:
                conn.execute(
                    """
                    UPDATE jobs
                    SET title = ?, company = ?, country = ?, state = ?, city = ?, area = ?,
                        salary_currency = ?, salary_min = ?, salary_max = ?, salary_period = ?, skills = ?
                    WHERE id = ?
                    """,
                    (
                        title,
                        company,
                        country,
                        state,
                        city,
                        area,
                        currency,
                        salary_min,
                        salary_max,
                        salary_period,
                        skills,
                        job_id,
                    ),
                )
                conn.commit()
                flash("Job updated.", "success")
                return redirect(url_for("dashboard"))

        return render_template_string(EDIT_JOB_TEMPLATE, job=job, error=error)
    finally:
        conn.close()


@app.route("/jobs/<int:job_id>/delete", methods=["POST"])
@hr_required
def delete_job(job_id: int):
    position_closed = (request.form.get("position_closed") or "").strip().lower()
    custom_reason = (request.form.get("custom_reason") or "").strip()

    if position_closed == "yes":
        reason = "Position closed"
    elif position_closed == "no":
        if not custom_reason:
            flash("Please provide a reason when the position is not closed.", "error")
            return redirect(url_for("dashboard"))
        reason = custom_reason
    else:
        flash("Please select Yes or No before removing a job.", "error")
        return redirect(url_for("dashboard"))

    conn = connect_db()
    try:
        cur = conn.execute(
            """
            UPDATE jobs
            SET status = 'closed', closed_reason = ?, closed_at = ?
            WHERE id = ?
            """,
            (reason, utc_now().isoformat(timespec="seconds"), job_id),
        )
        conn.commit()
        if cur.rowcount == 0:
            flash("Job not found.", "error")
            return redirect(url_for("dashboard"))
    finally:
        conn.close()

    flash("The job has been successfully removed from your dashboard.", "success")
    return redirect(url_for("dashboard", tab="completed"))


@app.route("/applications/<int:app_id>/respond", methods=["POST"])
@hr_required
def respond_application(app_id: int):
    decision = (request.form.get("decision") or "").strip().lower()
    reason = (request.form.get("rejection_reason") or "").strip()

    if decision not in {"shortlisted", "rejected"}:
        flash("Invalid decision.", "error")
        return redirect(url_for("dashboard"))
    if decision == "rejected" and not reason:
        flash("Feedback is required when rejecting an application.", "error")
        return redirect(url_for("dashboard"))

    conn = connect_db()
    try:
        conn.execute(
            """
            UPDATE applications
            SET status = ?, rejection_reason = ?, responded_at = ?
            WHERE id = ?
            """,
            (decision, reason if decision == "rejected" else None, utc_now().isoformat(timespec="seconds"), app_id),
        )
        conn.commit()
    finally:
        conn.close()

    flash(f"Application marked as {decision}.", "success")
    return redirect(url_for("dashboard"))


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5001"))
    app.run(host="0.0.0.0", port=port, debug=True)
