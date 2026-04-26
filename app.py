import os
import re
import sqlite3
import csv
from io import StringIO, BytesIO
from datetime import date, timedelta
from typing import Any, Dict, Optional


def _is_vercel() -> bool:
    return (os.environ.get("VERCEL") or "").lower() in ("1", "true", "yes")


# Load .env from the project folder (next to this file) so CAMPUS_* works with `python app.py`
try:
    from dotenv import load_dotenv  # type: ignore[import-not-found]

    _root = os.path.dirname(os.path.abspath(__file__))
    load_dotenv(os.path.join(_root, ".env"))
except ImportError:
    pass

# Vercel serverless: only /tmp is writable; DB and uploads must not use the read-only project tree.
if _is_vercel():
    os.environ.setdefault("CAMPUS_CLUB_DB", "/tmp/campus_club.db")

from flask import (
    Flask,
    render_template,
    request,
    session,
    redirect,
    url_for,
    flash,
    g,
    jsonify,
    abort,
    Response,
    send_from_directory,
)
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
from functools import wraps
from database import get_db_connection, is_built_in_system_admin_email
from hardening import apply_hardening
from portal_extras import rate_limited, audit_write, build_vevent_ics, lines_pdf_bytes

_ROOT = os.path.dirname(os.path.abspath(__file__))

if _is_vercel():
    _ub = (os.environ.get("CAMPUS_UPLOAD_BASE", "/tmp/campus_club_uploads") or "/tmp/campus_club_uploads").strip()
    UPLOAD_FOLDER = os.path.join(_ub, "events")
else:
    UPLOAD_FOLDER = os.path.join(_ROOT, "static", "uploads", "events")
os.makedirs(UPLOAD_FOLDER, exist_ok=True)

# On Vercel, static assets are mirrored to public/static/ by vercel_build.py and served from the edge CDN.
_static_dir = "public/static" if (_is_vercel() and os.path.isdir(os.path.join(_ROOT, "public", "static"))) else "static"
app = Flask(__name__, static_folder=_static_dir, static_url_path="/static")
apply_hardening(app)

def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if session.get('student_id') is None:
            p = (request.path or "").strip("/")
            if p == "api" or p.startswith("api/"):
                return jsonify(ok=False, error="Authentication required."), 401
            return redirect(url_for("login"))
        return f(*args, **kwargs)
    return decorated_function


def _system_admin_emails():
    """Comma-separated list in CAMPUS_ADMIN_EMAILS (e.g. admin@school.edu). Case-insensitive."""
    raw = os.environ.get("CAMPUS_ADMIN_EMAILS", "")
    return {e.strip().lower() for e in raw.split(",") if e.strip()}


def is_system_admin_user():
    u = getattr(g, "user", None)
    if u is None:
        return False
    em = (u["Email"] or "").strip()
    if is_built_in_system_admin_email(em):
        return True
    return (em or "").lower() in _system_admin_emails()


def system_admin_required(f):
    @wraps(f)
    def w(*args, **kwargs):
        if session.get("student_id") is None:
            return redirect(url_for("login"))
        if not is_system_admin_user():
            flash(
                "System admin only. Log in with the built-in admin account (see .env.example) or add your email to CAMPUS_ADMIN_EMAILS.",
                "error",
            )
            return redirect(url_for("index"))
        return f(*args, **kwargs)
    return w


@app.context_processor
def _inject_system_admin():
    return {
        "is_system_admin": is_system_admin_user(),
        "notification_unread": int(getattr(g, "notification_unread", 0) or 0),
    }


# Tables allowed in read-only admin browser (exact SQLite names)
_ADMIN_TABLE_NAMES = (
    "Students",
    "Clubs",
    "Memberships",
    "Events",
    "EventRegistrations",
    "Attendance",
    "Notifications",
    "EventComments",
    "AuditLog",
)


def _add_notification(conn, student_id, message, category="info"):
    if not message or not student_id:
        return
    text = (message or "")[:2000]
    conn.execute(
        "INSERT INTO Notifications (Student_ID, Message, Category) VALUES (?, ?, ?)",
        (student_id, text, (category or "info")[:40]),
    )


def _count_event_registered(conn, event_id) -> int:
    return int(
        conn.execute(
            "SELECT COUNT(*) AS n FROM EventRegistrations WHERE Event_ID = ? AND Status = 'Registered'",
            (event_id,),
        ).fetchone()["n"]
        or 0
    )


def _next_registration_status_after_change(conn, event_id) -> str:
    ev = conn.execute("SELECT Event_ID, EventName, MaxCapacity FROM Events WHERE Event_ID = ?", (event_id,)).fetchone()
    if not ev:
        return "Registered"
    cap = ev["MaxCapacity"]
    if cap is None or (isinstance(cap, int) and cap < 1):
        return "Registered"
    n_reg = _count_event_registered(conn, event_id)
    if n_reg < int(cap):
        return "Registered"
    return "Waitlisted"


def _promote_waitlist_for_event(conn, event_id) -> None:
    ev = conn.execute(
        "SELECT Event_ID, EventName, MaxCapacity FROM Events WHERE Event_ID = ?",
        (event_id,),
    ).fetchone()
    if not ev or ev["MaxCapacity"] is None:
        return
    cap = int(ev["MaxCapacity"] or 0)
    if cap < 1:
        return
    ename = ev["EventName"] or "Event"
    while _count_event_registered(conn, event_id) < cap:
        nxt = conn.execute(
            """
            SELECT Registration_ID, Student_ID
            FROM EventRegistrations
            WHERE Event_ID = ? AND Status = 'Waitlisted'
            ORDER BY RegistrationDate ASC, Registration_ID ASC
            LIMIT 1
            """,
            (event_id,),
        ).fetchone()
        if not nxt:
            break
        conn.execute(
            "UPDATE EventRegistrations SET Status = 'Registered' WHERE Registration_ID = ?",
            (nxt["Registration_ID"],),
        )
        _add_notification(
            conn,
            nxt["Student_ID"],
            f'A spot opened for "{ename}" — you are now registered (no longer on the waitlist).',
            "success",
        )


@app.before_request
def load_logged_in_user():
    student_id = session.get("student_id")
    g.notification_unread = 0
    if student_id is None:
        g.user = None
    else:
        conn = get_db_connection()
        g.user = conn.execute("SELECT * FROM Students WHERE Student_ID = ?", (student_id,)).fetchone()
        if g.user is not None:
            g.notification_unread = int(
                conn.execute(
                    "SELECT COUNT(*) AS n FROM Notifications WHERE Student_ID = ? AND IsRead = 0",
                    (g.user["Student_ID"],),
                ).fetchone()["n"]
                or 0
            )
        conn.close()

@app.route('/')
@login_required
def index():
    """Render the dashboard for logged in users."""
    conn = get_db_connection()
    
    admin_club_ids_list = _admin_club_ids(conn, g.user['Student_ID'])
    is_admin = len(admin_club_ids_list) > 0
    
    notifications = []
    
    if is_admin:
        # Fetch Admin Metrics (all clubs this user created or leads)
        admin_club_ids = [str(cid) for cid in admin_club_ids_list]
        placeholders = ','.join('?' for _ in admin_club_ids)
        
        # Total members in their clubs
        total_members = conn.execute(f'SELECT COUNT(*) FROM Memberships WHERE Club_ID IN ({placeholders}) AND Status = ?', (*admin_club_ids, 'Approved')).fetchone()[0]
        
        # Pending requests
        pending_requests = conn.execute(f'SELECT COUNT(*) FROM Memberships WHERE Club_ID IN ({placeholders}) AND Status = ?', (*admin_club_ids, 'Pending')).fetchone()[0]
        
        # Fetch Admin Notifications (New pending requests)
        pending_memberships = conn.execute(f'''
            SELECT 'New membership request from ' || s.FirstName || ' for ' || c.ClubName as Message, m.JoiningDate as Date
            FROM Memberships m
            JOIN Students s ON m.Student_ID = s.Student_ID
            JOIN Clubs c ON m.Club_ID = c.Club_ID
            WHERE m.Club_ID IN ({placeholders}) AND m.Status = 'Pending'
            LIMIT 5
        ''', (*admin_club_ids,)).fetchall()
        
        for p in pending_memberships:
            notifications.append({'message': p['Message'], 'type': 'alert'})
            
        metrics = {
            'total_members': total_members,
            'pending_requests': pending_requests,
            'my_clubs_count': len(admin_club_ids_list)
        }
    else:
        # Standard Student Metrics
        clubs_count = conn.execute(
            "SELECT COUNT(*) FROM Memberships WHERE Student_ID = ? AND Status = 'Approved'",
            (g.user['Student_ID'],),
        ).fetchone()[0]
        events_count = conn.execute(
            "SELECT COUNT(*) FROM EventRegistrations WHERE Student_ID = ? AND Status != 'Cancelled'",
            (g.user['Student_ID'],),
        ).fetchone()[0]
        
        # Calculate Live Attendance Rate (active registrations only)
        attendance_stats = conn.execute('''
            SELECT 
                COUNT(*) as total_registered,
                SUM(CASE WHEN a.PresenceStatus = 'Present' THEN 1 ELSE 0 END) as total_present
            FROM EventRegistrations er
            LEFT JOIN Attendance a ON er.Event_ID = a.Event_ID AND er.Student_ID = a.Student_ID
            WHERE er.Student_ID = ? AND er.Status != 'Cancelled'
        ''', (g.user['Student_ID'],)).fetchone()
        
        attendance_rate = 0
        if attendance_stats['total_registered'] and attendance_stats['total_registered'] > 0:
            total_present = attendance_stats['total_present'] if attendance_stats['total_present'] else 0
            attendance_rate = int((total_present / attendance_stats['total_registered']) * 100)
            
        metrics = {
            'clubs_count': clubs_count,
            'events_count': events_count,
            'attendance_rate': attendance_rate
        }
        
        # Student Notifications (e.g., approved memberships)
        approved_memberships = conn.execute('''
            SELECT 'Membership approved for ' || c.ClubName as Message
            FROM Memberships m
            JOIN Clubs c ON m.Club_ID = c.Club_ID
            WHERE m.Student_ID = ? AND m.Status = 'Approved'
            LIMIT 3
        ''', (g.user['Student_ID'],)).fetchall()
        
        for a in approved_memberships:
            notifications.append({'message': a['Message'], 'type': 'success'})

    # Shared: Fetch Live Recent Activity (role shown when applicable)
    activities = conn.execute('''
        SELECT
            'Membership: ' || c.ClubName ||
            CASE
                WHEN m.Status = 'Approved' THEN ' — ' || m.Status || ' (' || m.Role || ')'
                ELSE ' — ' || m.Status
            END as Activity,
            m.JoiningDate as Date,
            m.Status
        FROM Memberships m
        JOIN Clubs c ON m.Club_ID = c.Club_ID
        WHERE m.Student_ID = ?
        UNION
        SELECT 'Registered Event: ' || e.EventName as Activity, er.RegistrationDate as Date, er.Status
        FROM EventRegistrations er
        JOIN Events e ON er.Event_ID = e.Event_ID
        WHERE er.Student_ID = ?
        ORDER BY Date DESC
        LIMIT 5
    ''', (g.user['Student_ID'], g.user['Student_ID'])).fetchall()

    inbox = conn.execute(
        """
        SELECT Message, Category, CreatedAt, IsRead
        FROM Notifications
        WHERE Student_ID = ?
        ORDER BY CreatedAt DESC, Notification_ID DESC
        LIMIT 6
        """,
        (g.user['Student_ID'],),
    ).fetchall()

    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    reminders = conn.execute(
        """
        SELECT e.EventName, e.EventDate, e.Event_ID, e.Location, c.ClubName
        FROM EventRegistrations er
        JOIN Events e ON e.Event_ID = er.Event_ID
        JOIN Clubs c ON c.Club_ID = e.Club_ID
        WHERE er.Student_ID = ? AND er.Status IN ('Registered', 'Waitlisted')
        AND e.EventDate = ? AND e.EventDate >= date('now')
        """,
        (g.user["Student_ID"], tomorrow),
    ).fetchall()

    if is_admin:
        chart_data = {
            "labels": ["Total members (your clubs)", "Pending requests"],
            "values": [int(metrics.get("total_members", 0)), int(metrics.get("pending_requests", 0))],
        }
    else:
        chart_data = {
            "labels": ["Approved clubs", "Active event sign-ups", "Attendance % (attended/registered events)"],
            "values": [
                int(metrics.get("clubs_count", 0)),
                int(metrics.get("events_count", 0)),
                int(metrics.get("attendance_rate", 0)),
            ],
        }

    conn.close()

    return render_template(
        "dashboard.html",
        title="Dashboard",
        is_admin=is_admin,
        metrics=metrics,
        activities=activities,
        notifications=notifications,
        inbox_notifications=inbox,
        tomorrow_reminders=reminders,
        chart_data=chart_data,
    )

@app.route('/register', methods=('GET', 'POST'))
def register():
    if request.method == 'POST':
        first_name = request.form['first_name']
        last_name = request.form['last_name']
        email = request.form['email']
        password = request.form['password']
        
        conn = get_db_connection()
        error = None
        
        if not email or not password:
            error = 'Email and Password are required.'
        elif conn.execute('SELECT Student_ID FROM Students WHERE Email = ?', (email,)).fetchone() is not None:
            error = f"Email {email} is already registered."
        elif len(password) < 8:
            error = "Password must be at least 8 characters."
        if error is None:
            hashed_pw = generate_password_hash(password, method='pbkdf2:sha256')
            conn.execute('INSERT INTO Students (FirstName, LastName, Email, PasswordHash) VALUES (?, ?, ?, ?)',
                         (first_name, last_name, email, hashed_pw))
            conn.commit()
            conn.close()
            flash('Registration successful. Please log in.', 'success')
            return redirect(url_for('login'))
            
        conn.close()
        flash(error, 'error')
        
    return render_template('register.html', title="Register")

@app.route('/login', methods=('GET', 'POST'))
def login():
    if request.method == 'POST':
        email = request.form['email']
        password = request.form['password']
        
        conn = get_db_connection()
        user = conn.execute('SELECT * FROM Students WHERE Email = ?', (email,)).fetchone()
        conn.close()
        
        if user is None or not check_password_hash(user['PasswordHash'], password):
            flash('Incorrect email or password.', 'error')
        else:
            session.clear()
            session['student_id'] = user['Student_ID']
            return redirect(url_for('index'))
            
    return render_template('login.html', title="Login")

@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


def _student_public_dict(row) -> Optional[Dict[str, Any]]:
    if not row:
        return None
    return {
        "student_id": row["Student_ID"],
        "first_name": row["FirstName"],
        "last_name": row["LastName"],
        "email": row["Email"],
    }


@app.route("/api/auth/login", methods=["POST"])
def api_auth_login():
    """JSON login for the React SPA (session cookie, same as form login)."""
    data = request.get_json(silent=True) or {}
    email = (data.get("email") or "").strip()
    password = data.get("password") or ""
    if not email or not password:
        return jsonify(ok=False, error="Email and password are required."), 400
    conn = get_db_connection()
    user = conn.execute("SELECT * FROM Students WHERE Email = ?", (email,)).fetchone()
    conn.close()
    if user is None or not check_password_hash(user["PasswordHash"], password):
        return jsonify(ok=False, error="Incorrect email or password."), 401
    session.clear()
    session["student_id"] = user["Student_ID"]
    return jsonify(ok=True, user=_student_public_dict(user))


@app.route("/api/auth/logout", methods=["POST"])
def api_auth_logout():
    session.clear()
    return jsonify(ok=True)


@app.route("/api/auth/me", methods=["GET"])
def api_auth_me():
    sid = session.get("student_id")
    if not sid:
        return jsonify(ok=False, error="Not logged in."), 401
    conn = get_db_connection()
    user = conn.execute("SELECT * FROM Students WHERE Student_ID = ?", (sid,)).fetchone()
    conn.close()
    if not user:
        session.clear()
        return jsonify(ok=False, error="Session invalid."), 401
    return jsonify(ok=True, user=_student_public_dict(user))


@app.route("/profile", methods=("GET", "POST"))
@login_required
def profile():
    if request.method == "POST" and (request.form.get("change_password") or "").strip() == "1":
        old_p = request.form.get("old_password") or ""
        new_p = request.form.get("new_password") or ""
        c2 = request.form.get("new_password_confirm") or ""
        if not old_p or not new_p:
            flash("Enter your current and new password.", "error")
        elif len(new_p) < 8:
            flash("New password must be at least 8 characters.", "error")
        elif new_p != c2:
            flash("New passwords do not match.", "error")
        else:
            conn = get_db_connection()
            u = conn.execute("SELECT PasswordHash FROM Students WHERE Student_ID = ?", (g.user["Student_ID"],)).fetchone()
            if not check_password_hash(u["PasswordHash"], old_p):
                flash("Current password is incorrect.", "error")
                conn.close()
            else:
                h = generate_password_hash(new_p, method="pbkdf2:sha256")
                conn.execute("UPDATE Students SET PasswordHash = ? WHERE Student_ID = ?", (h, g.user["Student_ID"]))
                audit_write(
                    conn,
                    g.user["Student_ID"],
                    "password_change",
                    "Student",
                    g.user["Student_ID"],
                    "",
                )
                conn.commit()
                conn.close()
                flash("Password updated.", "success")
                return redirect(url_for("profile"))
        return render_template("profile.html", title="My profile", user=g.user)
    if request.method == "POST":
        phone = (request.form.get("phone_number") or "").strip()[:20]
        dept = (request.form.get("department") or "").strip()[:100]
        year_raw = (request.form.get("graduation_year") or "").strip()
        bio = (request.form.get("bio") or "").strip()[:2000]
        gy = None
        if year_raw:
            try:
                gy = int(year_raw)
            except ValueError:
                flash("Graduation year must be a valid number.", "error")
                return render_template("profile.html", title="My profile", user=g.user)
        conn = get_db_connection()
        conn.execute(
            """
            UPDATE Students
            SET PhoneNumber = ?, Department = ?, GraduationYear = ?, Bio = ?
            WHERE Student_ID = ?
            """,
            (phone or None, dept or None, gy, bio or None, g.user["Student_ID"]),
        )
        conn.commit()
        g.user = conn.execute(
            "SELECT * FROM Students WHERE Student_ID = ?",
            (g.user["Student_ID"],),
        ).fetchone()
        g.notification_unread = int(
            conn.execute(
                "SELECT COUNT(*) AS n FROM Notifications WHERE Student_ID = ? AND IsRead = 0",
                (g.user["Student_ID"],),
            ).fetchone()["n"]
            or 0
        )
        conn.close()
        flash("Profile updated.", "success")
        return redirect(url_for("profile"))
    return render_template("profile.html", title="My profile", user=g.user)


@app.route("/notifications")
@login_required
def notifications_page():
    conn = get_db_connection()
    items = conn.execute(
        """
        SELECT Notification_ID, Message, Category, IsRead, CreatedAt
        FROM Notifications
        WHERE Student_ID = ?
        ORDER BY CreatedAt DESC, Notification_ID DESC
        LIMIT 200
        """,
        (g.user["Student_ID"],),
    ).fetchall()
    conn.execute(
        "UPDATE Notifications SET IsRead = 1 WHERE Student_ID = ? AND IsRead = 0",
        (g.user["Student_ID"],),
    )
    conn.commit()
    g.notification_unread = 0
    conn.close()
    return render_template("notifications.html", title="Notifications", items=items)


@app.route("/export/club/<int:club_id>/members")
@login_required
def export_club_members(club_id):
    conn = get_db_connection()
    club = conn.execute("SELECT * FROM Clubs WHERE Club_ID = ?", (club_id,)).fetchone()
    if not club:
        conn.close()
        abort(404)
    if not _is_club_admin_row(conn, club, g.user["Student_ID"]):
        conn.close()
        flash("You do not manage this club.", "error")
        return redirect(url_for("clubs_list"))
    rows = conn.execute(
        """
        SELECT s.FirstName, s.LastName, s.Email, s.PhoneNumber, s.Department, s.GraduationYear,
               m.Role, m.Status, m.JoiningDate
        FROM Memberships m
        JOIN Students s ON s.Student_ID = m.Student_ID
        WHERE m.Club_ID = ? AND m.Status = 'Approved'
        ORDER BY s.LastName, s.FirstName
        """,
        (club_id,),
    ).fetchall()
    cname = (club["ClubName"] or "club").replace("/", "-")[:80]
    conn.close()
    buf = StringIO()
    w = csv.writer(buf)
    w.writerow(
        ["FirstName", "LastName", "Email", "Phone", "Department", "GradYear", "Role", "Status", "JoiningDate"]
    )
    for r in rows:
        w.writerow(
            [
                r["FirstName"] or "",
                r["LastName"] or "",
                r["Email"] or "",
                r["PhoneNumber"] or "",
                r["Department"] or "",
                r["GraduationYear"] or "",
                r["Role"] or "",
                r["Status"] or "",
                r["JoiningDate"] or "",
            ]
        )
    return Response(
        "\ufeff" + buf.getvalue(),
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename=members_{cname}.csv"},
    )


@app.route("/export/event/<int:event_id>/registrations")
@login_required
def export_event_registrations(event_id):
    conn = get_db_connection()
    event = conn.execute("SELECT * FROM Events WHERE Event_ID = ?", (event_id,)).fetchone()
    if not event:
        conn.close()
        abort(404)
    club = conn.execute("SELECT * FROM Clubs WHERE Club_ID = ?", (event["Club_ID"],)).fetchone()
    if not _is_club_admin_row(conn, club, g.user["Student_ID"]):
        conn.close()
        flash("You do not manage this event.", "error")
        return redirect(url_for("events"))
    rows = conn.execute(
        """
        SELECT s.FirstName, s.LastName, s.Email, s.PhoneNumber, er.Status, er.RegistrationDate
        FROM EventRegistrations er
        JOIN Students s ON s.Student_ID = er.Student_ID
        WHERE er.Event_ID = ? AND er.Status != 'Cancelled'
        ORDER BY er.Status DESC, s.LastName, s.FirstName
        """,
        (event_id,),
    ).fetchall()
    ename = (event["EventName"] or "event").replace("/", "-")[:80]
    fmt = (request.args.get("format") or "csv").strip().lower()
    if fmt == "pdf":
        lines: list = []
        for r in rows:
            lines.append(
                f"{(r['FirstName'] or '').strip()} {(r['LastName'] or '').strip()}  |  {(r['Email'] or '')}  |  "
                f"{(r['Status'] or '')}  |  {(r['RegistrationDate'] or '')}"
            )
        if not lines:
            lines = ["(No active registrations)"]
        pdf_b = lines_pdf_bytes(f"Registrations — {ename}", lines)
        conn.close()
        return Response(
            pdf_b,
            mimetype="application/pdf",
            headers={"Content-Disposition": f"inline; filename=registrations_{ename[:60]}.pdf"},
        )
    buf = StringIO()
    w = csv.writer(buf)
    w.writerow(["FirstName", "LastName", "Email", "Phone", "RegistrationStatus", "RegistrationDate"])
    for r in rows:
        w.writerow(
            [
                r["FirstName"] or "",
                r["LastName"] or "",
                r["Email"] or "",
                r["PhoneNumber"] or "",
                r["Status"] or "",
                r["RegistrationDate"] or "",
            ]
        )
    conn.close()
    return Response(
        "\ufeff" + buf.getvalue(),
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename=registrations_{ename}.csv"},
    )


# --- Club management helpers (live data from database) ---


def _is_club_admin_row(conn, club, student_id):
    if not club or student_id is None:
        return False
    if club['Creator_ID'] == student_id:
        return True
    m = conn.execute(
        """
        SELECT 1 FROM Memberships
        WHERE Club_ID = ? AND Student_ID = ? AND Status = 'Approved' AND Role = 'Head'
        """,
        (club['Club_ID'], student_id),
    ).fetchone()
    return m is not None


def _admin_club_ids(conn, student_id):
    """Club IDs this user can administer (creator or approved Head)."""
    created = conn.execute("SELECT Club_ID FROM Clubs WHERE Creator_ID = ?", (student_id,)).fetchall()
    headed = conn.execute(
        "SELECT Club_ID FROM Memberships WHERE Student_ID = ? AND Status = 'Approved' AND Role = 'Head'",
        (student_id,),
    ).fetchall()
    return sorted({r['Club_ID'] for r in list(created) + list(headed)})


def _club_to_card(conn, row, student_id):
    """Build one club record with approved member count and this user's membership status."""
    m = conn.execute(
        "SELECT * FROM Memberships WHERE Club_ID = ? AND Student_ID = ?",
        (row['Club_ID'], student_id),
    ).fetchone()
    if m:
        my_status = m['Status']
    else:
        my_status = None
    count_row = conn.execute(
        "SELECT COUNT(*) AS n FROM Memberships WHERE Club_ID = ? AND Status = 'Approved'",
        (row['Club_ID'],),
    ).fetchone()
    is_admin = _is_club_admin_row(conn, row, student_id)
    ann = ""
    if "Announcement" in row.keys() and row["Announcement"]:
        ann = (row["Announcement"] or "")[:2000]
    return {
        "club_id": row['Club_ID'],
        "club_name": row['ClubName'],
        "description": row['Description'] or '',
        "status": row['Status'],
        "member_count": int(count_row['n'] or 0),
        "my_status": my_status,
        "is_admin": is_admin,
        "can_request_join": row['Status'] == 'Active' and (my_status is None or my_status == 'Rejected'),
        "announcement": ann,
    }


def _get_club_or_404(conn, club_id):
    row = conn.execute("SELECT * FROM Clubs WHERE Club_ID = ?", (club_id,)).fetchone()
    if not row:
        abort(404)
    return row


# --- Club pages ---


def _parse_optional_positive_int(name: str):
    """Return None = empty/unlimited, int >= 1, or string 'invalid' on bad input."""
    raw = (name or "").strip() if name is not None else ""
    if not raw:
        return None
    try:
        n = int(raw)
        if n < 1:
            return "invalid"
        return n
    except (TypeError, ValueError):
        return "invalid"


def _save_event_poster(file_storage, event_id: int) -> Optional[str]:
    if not file_storage or not getattr(file_storage, "filename", None):
        return None
    name = file_storage.filename or ""
    ext = (name.rsplit(".", 1)[-1] if "." in name else "").lower()
    if ext not in ("png", "jpg", "jpeg", "gif", "webp"):
        return None
    base = f"e{int(event_id)}_{secure_filename(name)[:50]}"
    if len(base) > 120:
        base = f"e{int(event_id)}.{ext}"
    path = os.path.join(UPLOAD_FOLDER, base)
    file_storage.save(path)
    return base


@app.route("/clubs")
@login_required
def clubs_list():
    """Card layout: all clubs, live from DB, with per-user membership status and counts."""
    q = (request.args.get("q") or "").strip()[:200]
    conn = get_db_connection()
    if q:
        like = f"%{q}%"
        rows = conn.execute(
            """
            SELECT * FROM Clubs WHERE Status = 'Active'
            AND (ClubName LIKE ? OR IFNULL(Description, '') LIKE ?)
            ORDER BY ClubName
            """,
            (like, like),
        ).fetchall()
    else:
        rows = conn.execute("SELECT * FROM Clubs WHERE Status = 'Active' ORDER BY ClubName").fetchall()
    cards = [_club_to_card(conn, r, g.user["Student_ID"]) for r in rows]
    conn.close()
    return render_template("clubs.html", title="Clubs", clubs=cards, search_q=q)


@app.route('/clubs/new', methods=('GET', 'POST'))
@login_required
def club_new():
    if request.method == 'POST':
        name = (request.form.get('club_name') or '').strip()
        desc = (request.form.get('description') or '').strip()
        if not name:
            flash('Club name is required.', 'error')
        else:
            conn = get_db_connection()
            taken = conn.execute('SELECT 1 FROM Clubs WHERE ClubName = ?', (name,)).fetchone()
            if taken:
                flash('A club with that name already exists.', 'error')
                conn.close()
            else:
                conn.execute(
                    """
                    INSERT INTO Clubs (ClubName, Description, Creator_ID, FoundationDate, Status)
                    VALUES (?, ?, ?, ?, 'Active')
                    """,
                    (name, desc, g.user['Student_ID'], date.today().isoformat()),
                )
                new_id = conn.execute('SELECT last_insert_rowid()').fetchone()[0]
                conn.execute(
                    """
                    INSERT OR IGNORE INTO Memberships (Student_ID, Club_ID, Role, Status, JoiningDate)
                    VALUES (?, ?, 'Head', 'Approved', ?)
                    """,
                    (g.user['Student_ID'], new_id, date.today().isoformat()),
                )
                conn.commit()
                conn.close()
                flash('Club created. You are the head member.', 'success')
                return redirect(url_for('clubs_list'))
    return render_template('club_new.html', title='Create club')


@app.route('/clubs/<int:club_id>/manage', methods=('GET', 'POST'))
@login_required
def club_manage(club_id):
    """Administrators: edit club, review pending members."""
    conn = get_db_connection()
    club = _get_club_or_404(conn, club_id)
    if not _is_club_admin_row(conn, club, g.user['Student_ID']):
        conn.close()
        flash('You do not manage this club.', 'error')
        return redirect(url_for('clubs_list'))

    if request.method == 'POST':
        action = request.form.get('action')
        if action == 'save_club':
            cname = (request.form.get('club_name') or '').strip()
            cdesc = (request.form.get('description') or '').strip()
            cann = (request.form.get('announcement') or '').strip()[:2000] or None
            cstatus = (request.form.get('club_status') or 'Active').strip()
            if cstatus not in ('Active', 'Inactive'):
                cstatus = 'Active'
            if cname:
                other = conn.execute(
                    "SELECT 1 FROM Clubs WHERE ClubName = ? AND Club_ID != ?",
                    (cname, club_id),
                ).fetchone()
                if not other:
                    conn.execute(
                        "UPDATE Clubs SET ClubName = ?, Description = ?, Status = ?, Announcement = ? WHERE Club_ID = ?",
                        (cname, cdesc, cstatus, cann, club_id),
                    )
                    conn.commit()
                    audit_write(
                        conn,
                        g.user["Student_ID"],
                        "club_update",
                        "Club",
                        club_id,
                        cname[:200],
                    )
                    conn.close()
                    flash("Club updated.", "success")
                else:
                    conn.close()
                    flash("That club name is already taken.", "error")
                return redirect(url_for("club_manage", club_id=club_id))
        conn.close()
        return redirect(url_for('club_manage', club_id=club_id))

    pending = conn.execute(
        """
        SELECT m.Membership_ID, m.Student_ID, s.FirstName, s.LastName, s.Email, m.JoiningDate
        FROM Memberships m
        JOIN Students s ON s.Student_ID = m.Student_ID
        WHERE m.Club_ID = ? AND m.Status = 'Pending'
        ORDER BY m.Membership_ID
        """,
        (club_id,),
    ).fetchall()
    approved = conn.execute(
        "SELECT COUNT(*) AS n FROM Memberships WHERE Club_ID = ? AND Status = 'Approved'",
        (club_id,),
    ).fetchone()
    card = _club_to_card(conn, club, g.user['Student_ID'])
    members = conn.execute(
        """
        SELECT m.Membership_ID, m.Student_ID, s.FirstName, s.LastName, s.Email, m.Role, m.Status
        FROM Memberships m
        JOIN Students s ON s.Student_ID = m.Student_ID
        WHERE m.Club_ID = ? AND m.Status = 'Approved'
        ORDER BY
            CASE m.Role WHEN 'Head' THEN 0 WHEN 'Core' THEN 1 ELSE 2 END,
            s.LastName, s.FirstName
        """,
        (club_id,),
    ).fetchall()
    conn.close()
    return render_template(
        "club_manage.html",
        title="Manage " + (club["ClubName"] or "Club"),
        club=club,
        club_card=card,
        pending=pending,
        approved_count=int(approved["n"] or 0),
        members=members,
    )


@app.route('/membership')
@login_required
def membership():
    """
    All membership rows for the current user (live from DB) and, for club heads/creators,
    a table of pending join requests across the clubs they administer.
    """
    conn = get_db_connection()
    sid = g.user['Student_ID']
    my_rows = conn.execute(
        """
        SELECT m.Membership_ID, m.Club_ID, c.ClubName, m.Role, m.Status, m.JoiningDate
        FROM Memberships m
        JOIN Clubs c ON c.Club_ID = m.Club_ID
        WHERE m.Student_ID = ?
        ORDER BY c.ClubName
        """,
        (sid,),
    ).fetchall()
    admin_ids = _admin_club_ids(conn, sid)
    incoming = []
    if admin_ids:
        ph = ','.join('?' * len(admin_ids))
        incoming = conn.execute(
            f"""
            SELECT m.Membership_ID, m.Student_ID, c.Club_ID, c.ClubName,
                   s.FirstName, s.LastName, s.Email, m.JoiningDate
            FROM Memberships m
            JOIN Students s ON s.Student_ID = m.Student_ID
            JOIN Clubs c ON c.Club_ID = m.Club_ID
            WHERE m.Status = 'Pending' AND m.Club_ID IN ({ph})
            ORDER BY m.JoiningDate ASC, c.ClubName, s.LastName
            """,
            tuple(admin_ids),
        ).fetchall()
    conn.close()
    return render_template(
        'membership.html',
        title='Membership',
        my_memberships=my_rows,
        incoming=incoming,
        is_moderator=len(admin_ids) > 0,
    )


# --- JSON API: join and membership actions (no full-page refresh on student UI) ---


@app.route('/api/clubs', methods=['GET'])
@login_required
def api_clubs_list():
    """All active clubs with live member counts and current user's status (for refresh after actions)."""
    conn = get_db_connection()
    rows = conn.execute(
        "SELECT * FROM Clubs WHERE Status = 'Active' ORDER BY ClubName"
    ).fetchall()
    clubs = [_club_to_card(conn, r, g.user['Student_ID']) for r in rows]
    conn.close()
    return jsonify(clubs=clubs)


@app.route('/api/clubs/<int:club_id>/join', methods=['POST'])
@login_required
def api_club_join(club_id):
    """
    Store a pending request (or reject duplicate / invalid). Updates are driven by the client
    from the JSON response without a manual refresh.
    """
    idty = f"{request.remote_addr or 'na'}|{g.user['Student_ID']}"
    if rate_limited(idty, f"join:{club_id}"):
        return jsonify(ok=False, error="Too many requests. Please wait a moment."), 429
    conn = get_db_connection()
    club = _get_club_or_404(conn, club_id)
    if club['Status'] != 'Active':
        conn.close()
        return jsonify(ok=False, error='This club is not active.'), 400
    student_id = g.user['Student_ID']
    m = conn.execute(
        "SELECT * FROM Memberships WHERE Student_ID = ? AND Club_ID = ?",
        (student_id, club_id),
    ).fetchone()
    if m:
        if m['Status'] == 'Pending':
            conn.close()
            return jsonify(ok=False, error='You already have a pending request for this club.'), 409
        if m['Status'] == 'Approved':
            conn.close()
            return jsonify(ok=False, error='You are already a member of this club.'), 409
        if m['Status'] == 'Rejected':
            conn.execute(
                "UPDATE Memberships SET Status = 'Pending', JoiningDate = ? WHERE Membership_ID = ?",
                (date.today().isoformat(), m['Membership_ID']),
            )
    else:
        conn.execute(
            """
            INSERT INTO Memberships (Student_ID, Club_ID, Role, Status, JoiningDate)
            VALUES (?, ?, 'Member', 'Pending', ?)
            """,
            (student_id, club_id, date.today().isoformat()),
        )
    conn.commit()
    card = _club_to_card(conn, club, student_id)
    conn.close()
    return jsonify(ok=True, message='Request submitted.', status='Pending', club=card)


@app.route('/api/memberships/<int:membership_id>/decision', methods=['POST'])
@login_required
def api_membership_decision(membership_id):
    data = request.get_json(silent=True) or request.form
    decision = (data.get('decision') or '').strip().lower()
    if decision not in ('approve', 'reject'):
        return jsonify(ok=False, error='Invalid decision.'), 400
    new_status = 'Approved' if decision == 'approve' else 'Rejected'
    role = (data.get('role') or 'Member').strip()
    if role not in ('Member', 'Core', 'Head'):
        role = 'Member'
    conn = get_db_connection()
    m = conn.execute("SELECT * FROM Memberships WHERE Membership_ID = ?", (membership_id,)).fetchone()
    if not m or m['Status'] != 'Pending':
        conn.close()
        return jsonify(ok=False, error='Request not found or not pending.'), 404
    club = _get_club_or_404(conn, m['Club_ID'])
    if not _is_club_admin_row(conn, club, g.user['Student_ID']):
        conn.close()
        return jsonify(ok=False, error='Not allowed.'), 403
    cname = club["ClubName"] or "the club"
    if new_status == "Approved":
        conn.execute(
            "UPDATE Memberships SET Status = 'Approved', JoiningDate = ?, Role = ? WHERE Membership_ID = ?",
            (date.today().isoformat(), role, membership_id),
        )
        _add_notification(
            conn,
            m["Student_ID"],
            f'You were approved for "{cname}" as {role}.',
            "success",
        )
    else:
        conn.execute(
            "UPDATE Memberships SET Status = 'Rejected' WHERE Membership_ID = ?",
            (membership_id,),
        )
        _add_notification(
            conn,
            m["Student_ID"],
            f'Your request to join "{cname}" was not approved.',
            "info",
        )
    audit_write(
        conn,
        g.user["Student_ID"],
        f"membership_{(data.get('decision') or '').strip().lower() or 'update'}",
        "Membership",
        int(membership_id),
        f"target={m['Student_ID']} club={m['Club_ID']}",
    )
    conn.commit()
    count_row = conn.execute(
        "SELECT COUNT(*) AS n FROM Memberships WHERE Club_ID = ? AND Status = 'Approved'",
        (m['Club_ID'],),
    ).fetchone()
    conn.close()
    return jsonify(
        ok=True,
        membership_id=membership_id,
        new_status=new_status,
        member_count=int(count_row['n'] or 0),
        role=role if new_status == 'Approved' else None,
    )


@app.route('/api/memberships/<int:membership_id>/role', methods=['PATCH', 'PUT'])
@login_required
def api_membership_role(membership_id):
    """Update Member / Core / Head for an approved membership (club heads/creators only)."""
    data = request.get_json(silent=True) or {}
    role = (data.get('role') or '').strip()
    if role not in ('Member', 'Core', 'Head'):
        return jsonify(ok=False, error='Invalid role. Use Member, Core, or Head.'), 400
    conn = get_db_connection()
    m = conn.execute("SELECT * FROM Memberships WHERE Membership_ID = ?", (membership_id,)).fetchone()
    if not m or m['Status'] != 'Approved':
        conn.close()
        return jsonify(ok=False, error='Not an approved membership.'), 400
    club = _get_club_or_404(conn, m['Club_ID'])
    if not _is_club_admin_row(conn, club, g.user['Student_ID']):
        conn.close()
        return jsonify(ok=False, error='Not allowed.'), 403
    conn.execute("UPDATE Memberships SET Role = ? WHERE Membership_ID = ?", (role, membership_id))
    conn.commit()
    conn.close()
    return jsonify(ok=True, membership_id=membership_id, role=role)


def get_admin_clubs():
    """Clubs the current user can create/edit events for (same rule as _admin_club_ids)."""
    conn = get_db_connection()
    ids = _admin_club_ids(conn, g.user['Student_ID'])
    if not ids:
        conn.close()
        return []
    ph = ','.join('?' * len(ids))
    rows = conn.execute(
        f"SELECT Club_ID, ClubName FROM Clubs WHERE Club_ID IN ({ph}) ORDER BY ClubName",
        tuple(ids),
    ).fetchall()
    conn.close()
    return list(rows)


def _event_row_dict(conn, event_id, student_id):
    """
    One event with live participant count and this student's registration state.
    participant_count = active registrations (Registered or Waitlisted).
    """
    ev = conn.execute(
        """
        SELECT e.Event_ID, e.EventName, e.Description, e.EventDate, e.Location, e.MaxCapacity,
               e.RepeatNote, e.PosterFileName, c.Club_ID, c.ClubName
        FROM Events e
        JOIN Clubs c ON c.Club_ID = e.Club_ID
        WHERE e.Event_ID = ?
        """,
        (event_id,),
    ).fetchone()
    if not ev:
        return None
    n = conn.execute(
        """
        SELECT COUNT(*) AS n FROM EventRegistrations
        WHERE Event_ID = ? AND Status IN ('Registered', 'Waitlisted')
        """,
        (event_id,),
    ).fetchone()
    n_reg = conn.execute(
        """
        SELECT COUNT(*) AS n FROM EventRegistrations
        WHERE Event_ID = ? AND Status = 'Registered'
        """,
        (event_id,),
    ).fetchone()
    n_wait = conn.execute(
        """
        SELECT COUNT(*) AS n FROM EventRegistrations
        WHERE Event_ID = ? AND Status = 'Waitlisted'
        """,
        (event_id,),
    ).fetchone()
    my = conn.execute(
        """
        SELECT Status, Registration_ID FROM EventRegistrations
        WHERE Event_ID = ? AND Student_ID = ?
        """,
        (event_id, student_id),
    ).fetchone()
    my_status = my['Status'] if my else None
    is_past = ev['EventDate'] < str(date.today())
    active = my_status in ('Registered', 'Waitlisted')
    can_register = (not is_past) and (my_status is None or my_status == 'Cancelled')
    can_cancel = (not is_past) and active
    cap = ev['MaxCapacity']
    reg_n = int(n_reg['n'] or 0)
    seats_left = None
    if cap is not None and int(cap) >= 1:
        seats_left = max(0, int(cap) - reg_n)
    rnote = (ev["RepeatNote"] or "") if "RepeatNote" in ev.keys() else ""
    pfile = (ev["PosterFileName"] or "") if "PosterFileName" in ev.keys() else ""
    return {
        'event_id': ev['Event_ID'],
        'event_name': ev['EventName'],
        'description': (ev['Description'] or '')[:500],
        'event_date': ev['EventDate'],
        'location': ev['Location'] or '',
        'repeat_note': rnote,
        'poster_file': pfile or None,
        'club_id': ev['Club_ID'],
        'club_name': ev['ClubName'],
        'participant_count': int(n['n'] or 0),
        'registered_count': reg_n,
        'waitlist_count': int(n_wait['n'] or 0),
        'max_capacity': int(cap) if cap is not None and int(cap) >= 1 else None,
        'seats_left': seats_left,
        'my_status': my_status,
        'is_past': is_past,
        'can_register': can_register,
        'can_cancel': can_cancel,
    }


def _events_list_for_user(
    conn,
    student_id,
    club_id=None,
    sort="date_desc",
    upcoming_only=False,
    q=None,
    date_from=None,
    date_to=None,
    my_clubs_only=False,
    event_id_only=None,
):
    """All events with live counts, registration status, and rich filters."""
    today = str(date.today())
    args: list = [student_id]
    w_extra = []
    if event_id_only is not None:
        w_extra.append("e.Event_ID = ?")
        args.append(int(event_id_only))
    if club_id is not None:
        w_extra.append("c.Club_ID = ?")
        args.append(int(club_id))
    if upcoming_only:
        w_extra.append("e.EventDate >= ?")
        args.append(today)
    if date_from:
        w_extra.append("e.EventDate >= ?")
        args.append(str(date_from)[:10])
    if date_to:
        w_extra.append("e.EventDate <= ?")
        args.append(str(date_to)[:10])
    if my_clubs_only:
        w_extra.append(
            "c.Club_ID IN (SELECT m.Club_ID FROM Memberships m WHERE m.Student_ID = ? AND m.Status = 'Approved')"
        )
        args.append(student_id)
    if q:
        w_extra.append("(e.EventName LIKE ? OR IFNULL(e.Description, '') LIKE ?)")
        like = f"%{q[:200]}%"
        args.extend((like, like))
    w_sql = " AND ".join(w_extra) if w_extra else "1=1"
    order = "e.EventDate DESC, e.EventName" if (sort or "").lower() != "date_asc" else "e.EventDate ASC, e.EventName"
    rows = conn.execute(
        f"""
        SELECT
            e.Event_ID, e.EventName, e.Description, e.EventDate, e.Location, e.MaxCapacity, e.RepeatNote, e.PosterFileName,
            c.Club_ID, c.ClubName,
            (SELECT COUNT(*) FROM EventRegistrations er
             WHERE er.Event_ID = e.Event_ID
             AND er.Status IN ('Registered', 'Waitlisted')) AS participant_count,
            (SELECT COUNT(*) FROM EventRegistrations er2
             WHERE er2.Event_ID = e.Event_ID
             AND er2.Status = 'Registered') AS registered_count,
            (SELECT COUNT(*) FROM EventRegistrations er3
             WHERE er3.Event_ID = e.Event_ID
             AND er3.Status = 'Waitlisted') AS waitlist_count,
            myreg.Status AS my_status
        FROM Events e
        JOIN Clubs c ON c.Club_ID = e.Club_ID
        LEFT JOIN EventRegistrations myreg
            ON myreg.Event_ID = e.Event_ID AND myreg.Student_ID = ?
        WHERE {w_sql}
        ORDER BY {order}
        """,
        tuple(args),
    ).fetchall()
    out = []
    for r in rows:
        my_status = r['my_status']
        is_past = r['EventDate'] < today
        active = my_status in ('Registered', 'Waitlisted')
        can_register = (not is_past) and (my_status is None or my_status == 'Cancelled')
        can_cancel = (not is_past) and active
        cap = r['MaxCapacity']
        reg_n = int(r['registered_count'] or 0)
        seats_left = None
        if cap is not None and int(cap) >= 1:
            seats_left = max(0, int(cap) - reg_n)
        pfn = (
            (r["PosterFileName"] or None)
            if "PosterFileName" in r.keys() and r["PosterFileName"]
            else None
        )
        out.append(
            {
                "event_id": r["Event_ID"],
                "event_name": r["EventName"],
                "description": r["Description"] or "",
                "event_date": r["EventDate"],
                "location": r["Location"] or "",
                "club_id": r["Club_ID"],
                "club_name": r["ClubName"],
                "repeat_note": (r["RepeatNote"] or "")
                if "RepeatNote" in r.keys() and r["RepeatNote"] is not None
                else "",
                "poster_file": pfn,
                "participant_count": int(r["participant_count"] or 0),
                "registered_count": reg_n,
                "waitlist_count": int(r["waitlist_count"] or 0),
                "max_capacity": int(cap) if cap is not None and int(cap) >= 1 else None,
                "seats_left": seats_left,
                "my_status": my_status,
                "is_past": is_past,
                "can_register": can_register,
                "can_cancel": can_cancel,
            }
        )
    return out


@app.route("/events")
@login_required
def events():
    club_f = request.args.get("club", type=int)
    sort = (request.args.get("sort") or "date_desc").lower()
    if sort not in ("date_asc", "date_desc"):
        sort = "date_desc"
    upcoming_only = request.args.get("upcoming") == "1"
    q = (request.args.get("q") or "").strip()[:200] or None
    date_from = (request.args.get("date_from") or "").strip()[:12] or None
    date_to = (request.args.get("date_to") or "").strip()[:12] or None
    my_clubs_only = request.args.get("my_clubs") == "1"
    conn = get_db_connection()
    event_list = _events_list_for_user(
        conn,
        g.user["Student_ID"],
        club_id=club_f,
        sort=sort,
        upcoming_only=upcoming_only,
        q=q,
        date_from=date_from,
        date_to=date_to,
        my_clubs_only=my_clubs_only,
    )
    filter_clubs = conn.execute(
        "SELECT Club_ID, ClubName FROM Clubs WHERE Status = 'Active' ORDER BY ClubName"
    ).fetchall()
    conn.close()
    admin_clubs = get_admin_clubs()
    admin_club_ids = [c["Club_ID"] for c in admin_clubs] if admin_clubs else []
    return render_template(
        "events.html",
        title="Events",
        events=event_list,
        admin_club_ids=admin_club_ids,
        filter_clubs=filter_clubs,
        current_club=club_f,
        current_sort=sort,
        upcoming_only=upcoming_only,
        search_q=q or "",
        date_from=date_from or "",
        date_to=date_to or "",
        my_clubs_only=my_clubs_only,
    )

@app.route('/events/create', methods=('GET', 'POST'))
@login_required
def create_event():
    admin_clubs = get_admin_clubs()
    if not admin_clubs:
        flash("Unauthorized: You must be a Club Head to create events.", "error")
        return redirect(url_for('events'))

    clone = None
    if request.method == "GET" and session.get("event_clone"):
        clone = session.pop("event_clone", None)

    if request.method == "POST":
        club_id = (request.form.get("club_id") or "").strip()
        event_name = (request.form.get("event_name") or "").strip()
        description = (request.form.get("description") or "").strip()
        event_date = (request.form.get("event_date") or "").strip()
        location = (request.form.get("location") or "").strip()
        repeat_note = (request.form.get("repeat_note") or "").strip()[:2000] or None
        mc = _parse_optional_positive_int(request.form.get("max_capacity"))
        f = request.files.get("poster")
        poster_err = None
        if f and f.filename:
            ext = (f.filename.rsplit(".", 1)[-1] if "." in f.filename else "").lower()
            if ext not in ("png", "jpg", "jpeg", "gif", "webp"):
                poster_err = "Poster must be a PNG, JPG, GIF, or WebP file."

        if not event_name or not event_date or not location:
            flash("Event name, date, and location are required.", "error")
        elif not club_id:
            flash("Select a hosting club.", "error")
        elif mc == "invalid":
            flash("Max capacity must be a positive number, or leave blank for no limit.", "error")
        elif poster_err:
            flash(poster_err, "error")
        else:
            valid_club = any(str(c["Club_ID"]) == str(club_id) for c in admin_clubs)
            if not valid_club:
                flash("Invalid club selected.", "error")
            else:
                conn = get_db_connection()
                cap_v = int(mc) if isinstance(mc, int) else None
                cur = conn.execute(
                    """
                    INSERT INTO Events (Club_ID, EventName, Description, EventDate, Location, MaxCapacity, RepeatNote, PosterFileName)
                    VALUES (?, ?, ?, ?, ?, ?, ?, NULL)
                    """,
                    (int(club_id), event_name, description, event_date, location, cap_v, repeat_note),
                )
                eid = int(cur.lastrowid)
                p_saved = _save_event_poster(f, eid) if (f and f.filename) else None
                if p_saved:
                    conn.execute(
                        "UPDATE Events SET PosterFileName = ? WHERE Event_ID = ?",
                        (p_saved, eid),
                    )
                audit_write(
                    conn,
                    g.user["Student_ID"],
                    "event_create",
                    "Event",
                    eid,
                    f"club={club_id}",
                )
                conn.commit()
                conn.close()
                flash("Event created successfully.", "success")
                return redirect(url_for("events"))

    return render_template(
        "event_form.html",
        title="Create Event",
        admin_clubs=admin_clubs,
        event=None,
        clone=clone,
    )

@app.route("/events/<int:event_id>/clone", methods=["GET"])
@login_required
def clone_event(event_id):
    admin_clubs = get_admin_clubs()
    if not admin_clubs:
        flash("You must be a Club Head to clone events.", "error")
        return redirect(url_for("events"))
    admin_ids = {c["Club_ID"] for c in admin_clubs}
    conn = get_db_connection()
    ev = conn.execute("SELECT * FROM Events WHERE Event_ID = ?", (event_id,)).fetchone()
    if not ev:
        conn.close()
        flash("Event not found.", "error")
        return redirect(url_for("events"))
    if ev["Club_ID"] not in admin_ids:
        conn.close()
        flash("You can only clone events for clubs you manage.", "error")
        return redirect(url_for("events"))
    cap = ev["MaxCapacity"]
    rnote = (ev["RepeatNote"] or "") if "RepeatNote" in ev.keys() else ""
    ed = str(ev["EventDate"] or "")[:10] if ev["EventDate"] else ""
    if not ed:
        ed = (date.today() + timedelta(days=7)).isoformat()
    session["event_clone"] = {
        "club_id": int(ev["Club_ID"]),
        "event_name": (ev["EventName"] or "Event") + " (copy)",
        "description": ev["Description"] or "",
        "location": ev["Location"] or "",
        "event_date": ed,
        "max_capacity": int(cap) if cap is not None else None,
        "repeat_note": rnote,
    }
    conn.close()
    return redirect(url_for("create_event"))


@app.route("/events/<int:event_id>/calendar.ics")
@login_required
def event_ical(event_id):
    conn = get_db_connection()
    ev = conn.execute(
        """
        SELECT e.*, c.ClubName FROM Events e
        JOIN Clubs c ON c.Club_ID = e.Club_ID
        WHERE e.Event_ID = ?
        """,
        (event_id,),
    ).fetchone()
    conn.close()
    if not ev:
        abort(404)
    uid = f"event-{event_id}@{request.host or 'campus-club'}"
    u = url_for("event_detail", event_id=event_id, _external=True)
    ics = build_vevent_ics(
        ev["EventName"] or "Event",
        str(ev["EventDate"]),
        ev["Location"] or "",
        ev["Description"] or "",
        uid,
        url=u,
    )
    return Response(
        ics,
        mimetype="text/calendar; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename=event_{event_id}.ics"},
    )


@app.route("/events/<int:event_id>/edit", methods=('GET', 'POST'))
@login_required
def edit_event(event_id):
    conn = get_db_connection()
    event = conn.execute('SELECT * FROM Events WHERE Event_ID = ?', (event_id,)).fetchone()
    
    admin_clubs = get_admin_clubs()
    admin_club_ids = [c['Club_ID'] for c in admin_clubs] if admin_clubs else []
    
    if not event or event['Club_ID'] not in admin_club_ids:
        conn.close()
        flash("Unauthorized or event not found.", "error")
        return redirect(url_for('events'))
        
    if request.method == "POST":
        event_name = (request.form.get("event_name") or "").strip()
        description = (request.form.get("description") or "").strip()
        event_date = (request.form.get("event_date") or "").strip()
        location = (request.form.get("location") or "").strip()
        repeat_note = (request.form.get("repeat_note") or "").strip()[:2000] or None
        mc = _parse_optional_positive_int(request.form.get("max_capacity"))
        clear_p = (request.form.get("clear_poster") or "") == "1"
        f = request.files.get("poster")
        old_fn = (event["PosterFileName"] or "") if "PosterFileName" in event.keys() else ""
        poster_err = None
        if f and f.filename:
            ext = (f.filename.rsplit(".", 1)[-1] if "." in f.filename else "").lower()
            if ext not in ("png", "jpg", "jpeg", "gif", "webp"):
                poster_err = "Poster must be a PNG, JPG, GIF, or WebP file."
        if not event_name or not event_date or not location:
            flash("Event name, date, and location are required.", "error")
        elif mc == "invalid":
            flash("Max capacity must be a positive number, or leave blank for no limit.", "error")
        elif poster_err:
            flash(poster_err, "error")
        else:
            cap = int(mc) if isinstance(mc, int) else None
            new_poster: Optional[str] = old_fn or None
            poster_ok = True
            if clear_p and old_fn:
                try:
                    os.remove(os.path.join(UPLOAD_FOLDER, old_fn))
                except OSError:
                    pass
                new_poster = None
            elif f and f.filename:
                saved = _save_event_poster(f, int(event_id))
                if not saved:
                    flash("Could not save poster. Check file type and size (max 2MB).", "error")
                    poster_ok = False
                else:
                    if old_fn and old_fn != saved:
                        try:
                            os.remove(os.path.join(UPLOAD_FOLDER, old_fn))
                        except OSError:
                            pass
                    new_poster = saved
            if poster_ok:
                conn.execute(
                    "UPDATE Events SET EventName = ?, Description = ?, EventDate = ?, Location = ?, MaxCapacity = ?, RepeatNote = ?, PosterFileName = ? WHERE Event_ID = ?",
                    (event_name, description, event_date, location, cap, repeat_note, new_poster, event_id),
                )
                audit_write(
                    conn,
                    g.user["Student_ID"],
                    "event_update",
                    "Event",
                    int(event_id),
                    f"club={event['Club_ID']}",
                )
                conn.commit()
                conn.close()
                flash("Event updated successfully.", "success")
                return redirect(url_for("events"))

    conn.close()
    return render_template("event_form.html", title="Edit Event", admin_clubs=admin_clubs, event=event, clone=None)


@app.route("/events/<int:event_id>", methods=["GET", "POST"])
@login_required
def event_detail(event_id):
    if request.method == "POST":
        body = (request.form.get("body") or "").strip()
        if len(body) < 1:
            flash("Add a message for the Q&A thread.", "error")
        elif len(body) > 2000:
            flash("Message is too long (2000 characters max).", "error")
        else:
            idty = f"{request.remote_addr or 'na'}|{g.user['Student_ID']}"
            if rate_limited(idty, f"evc:{event_id}"):
                flash("You are posting too quickly. Please wait a moment.", "error")
            else:
                conn = get_db_connection()
                evx = conn.execute("SELECT Event_ID FROM Events WHERE Event_ID = ?", (event_id,)).fetchone()
                if not evx:
                    conn.close()
                    flash("Event not found.", "error")
                    return redirect(url_for("events"))
                conn.execute(
                    "INSERT INTO EventComments (Event_ID, Student_ID, Body) VALUES (?, ?, ?)",
                    (event_id, g.user["Student_ID"], body),
                )
                audit_write(
                    conn,
                    g.user["Student_ID"],
                    "event_comment",
                    "Event",
                    int(event_id),
                    f"club_comment",
                )
                conn.commit()
                conn.close()
                return redirect(url_for("event_detail", event_id=event_id))
        return redirect(url_for("event_detail", event_id=event_id))

    conn = get_db_connection()
    evrows = _events_list_for_user(
        conn,
        g.user["Student_ID"],
        event_id_only=event_id,
    )
    club_row = conn.execute("SELECT * FROM Clubs WHERE Club_ID = (SELECT Club_ID FROM Events WHERE Event_ID = ? LIMIT 1)", (event_id,)).fetchone()
    comments = conn.execute(
        """
        SELECT ec.Body, ec.CreatedAt, s.FirstName, s.LastName, s.Student_ID, ec.Comment_ID
        FROM EventComments ec
        JOIN Students s ON s.Student_ID = ec.Student_ID
        WHERE ec.Event_ID = ?
        ORDER BY ec.CreatedAt ASC, ec.Comment_ID ASC
        """,
        (event_id,),
    ).fetchall()
    conn.close()
    if not evrows:
        flash("Event not found.", "error")
        return redirect(url_for("events"))
    admin_clubs = get_admin_clubs()
    admin_club_ids = [c["Club_ID"] for c in admin_clubs] if admin_clubs else []
    return render_template(
        "event_detail.html",
        title=(evrows[0]["event_name"] or "Event"),
        event=evrows[0],
        club=club_row,
        comments=comments,
        admin_club_ids=admin_club_ids,
    )


@app.route("/clubs/<int:club_id>/audit")
@login_required
def club_audit(club_id):
    conn = get_db_connection()
    club = conn.execute("SELECT * FROM Clubs WHERE Club_ID = ?", (club_id,)).fetchone()
    if not club:
        conn.close()
        abort(404)
    if not _is_club_admin_row(conn, club, g.user["Student_ID"]):
        conn.close()
        flash("You do not manage this club.", "error")
        return redirect(url_for("clubs_list"))
    cid = int(club_id)
    like_c = f"%club={cid}%"
    rows = conn.execute(
        """
        SELECT a.Audit_ID, a.Actor_ID, a.Action, a.Entity, a.Entity_ID, a.Detail, a.CreatedAt,
               s.FirstName, s.LastName
        FROM AuditLog a
        LEFT JOIN Students s ON s.Student_ID = a.Actor_ID
        WHERE
            a.Detail LIKE ?
            OR (a.Entity = 'Club' AND a.Entity_ID = ?)
            OR (a.Entity = 'Event' AND a.Entity_ID IN (SELECT Event_ID FROM Events WHERE Club_ID = ?))
        ORDER BY a.Audit_ID DESC
        LIMIT 500
        """,
        (like_c, cid, cid),
    ).fetchall()
    conn.close()
    return render_template(
        "club_audit.html",
        title="Audit: " + (club["ClubName"] or "Club"),
        club=club,
        audit_rows=rows,
    )


# --- Event registration API (live counts + no duplicate active registration) ---


@app.route("/api/events", methods=["GET"])
@login_required
def api_events_list():
    club_f = request.args.get("club", type=int)
    sort = (request.args.get("sort") or "date_desc").lower()
    if sort not in ("date_asc", "date_desc"):
        sort = "date_desc"
    upcoming_only = request.args.get("upcoming") == "1"
    q = (request.args.get("q") or "").strip()[:200] or None
    date_from = (request.args.get("date_from") or "").strip()[:12] or None
    date_to = (request.args.get("date_to") or "").strip()[:12] or None
    my_clubs_only = request.args.get("my_clubs") == "1"
    conn = get_db_connection()
    evs = _events_list_for_user(
        conn,
        g.user["Student_ID"],
        club_id=club_f,
        sort=sort,
        upcoming_only=upcoming_only,
        q=q,
        date_from=date_from,
        date_to=date_to,
        my_clubs_only=my_clubs_only,
    )
    conn.close()
    return jsonify(events=evs)


@app.route("/api/events/<int:event_id>/register", methods=["POST"])
@login_required
def api_event_register(event_id):
    idty = f"{request.remote_addr or 'na'}|{g.user['Student_ID']}"
    if rate_limited(idty, f"reg:{event_id}"):
        return jsonify(ok=False, error="Too many requests. Please wait a moment."), 429
    conn = get_db_connection()
    ev = conn.execute("SELECT * FROM Events WHERE Event_ID = ?", (event_id,)).fetchone()
    if not ev:
        conn.close()
        return jsonify(ok=False, error="Event not found."), 404
    if ev["EventDate"] < str(date.today()):
        conn.close()
        return jsonify(ok=False, error="This event is in the past."), 400
    sid = g.user["Student_ID"]
    ename = (ev["EventName"] or "Event").replace('"', "'")
    r = conn.execute(
        "SELECT * FROM EventRegistrations WHERE Event_ID = ? AND Student_ID = ?",
        (event_id, sid),
    ).fetchone()
    if r and r["Status"] in ("Registered", "Waitlisted"):
        conn.close()
        return jsonify(ok=False, error="You are already registered for this event."), 409
    st = _next_registration_status_after_change(conn, event_id)
    if r and r["Status"] == "Cancelled":
        conn.execute(
            """
            UPDATE EventRegistrations
            SET Status = ?, RegistrationDate = CURRENT_TIMESTAMP
            WHERE Registration_ID = ?
            """,
            (st, r["Registration_ID"]),
        )
    else:
        try:
            conn.execute(
                "INSERT INTO EventRegistrations (Event_ID, Student_ID, Status) VALUES (?, ?, ?)",
                (event_id, sid, st),
            )
        except sqlite3.IntegrityError:
            conn.rollback()
            conn.close()
            return jsonify(ok=False, error="You are already registered for this event."), 409
    msg = "You are registered."
    if st == "Waitlisted":
        msg = "This event is at capacity — you are on the waitlist. We will notify you if a spot opens."
        _add_notification(
            conn,
            sid,
            f'You joined the waitlist for "{ename}".',
            "info",
        )
    audit_write(
        conn,
        sid,
        "event_register",
        "Event",
        int(event_id),
        f"status={st}",
    )
    conn.commit()
    row = _event_row_dict(conn, event_id, sid)
    conn.close()
    if not row:
        return jsonify(ok=False, error="Event not found."), 404
    return jsonify(ok=True, message=msg, event=row)


@app.route("/api/events/<int:event_id>/cancel", methods=["POST"])
@login_required
def api_event_cancel(event_id):
    conn = get_db_connection()
    ev = conn.execute("SELECT * FROM Events WHERE Event_ID = ?", (event_id,)).fetchone()
    if not ev:
        conn.close()
        return jsonify(ok=False, error="Event not found."), 404
    if ev["EventDate"] < str(date.today()):
        conn.close()
        return jsonify(ok=False, error="This event is in the past."), 400
    sid = g.user["Student_ID"]
    r = conn.execute(
        "SELECT * FROM EventRegistrations WHERE Event_ID = ? AND Student_ID = ?",
        (event_id, sid),
    ).fetchone()
    if not r or r["Status"] not in ("Registered", "Waitlisted"):
        conn.close()
        return jsonify(ok=False, error="No active registration to cancel."), 400
    had_seat = r["Status"] == "Registered"
    conn.execute(
        "UPDATE EventRegistrations SET Status = 'Cancelled' WHERE Registration_ID = ?",
        (r["Registration_ID"],),
    )
    if had_seat:
        _promote_waitlist_for_event(conn, event_id)
    conn.commit()
    row = _event_row_dict(conn, event_id, sid)
    conn.close()
    if not row:
        return jsonify(ok=False, error="Event not found."), 404
    return jsonify(ok=True, message="Registration cancelled.", event=row)


@app.route('/attendance')
@login_required
def attendance_overview():
    """Your attendance across events, plus links for club heads to record per-event rosters."""
    conn = get_db_connection()
    sid = g.user['Student_ID']
    my_rows = conn.execute(
        """
        SELECT e.Event_ID, e.EventName, e.EventDate, c.ClubName, a.PresenceStatus
        FROM EventRegistrations er
        JOIN Events e ON e.Event_ID = er.Event_ID
        JOIN Clubs c ON c.Club_ID = e.Club_ID
        LEFT JOIN Attendance a ON a.Event_ID = er.Event_ID AND a.Student_ID = er.Student_ID
        WHERE er.Student_ID = ? AND er.Status != 'Cancelled'
        ORDER BY e.EventDate DESC
        """,
        (sid,),
    ).fetchall()
    admin_ids = _admin_club_ids(conn, sid)
    manage_events = []
    managed_set = set()
    for cid in admin_ids:
        evs = conn.execute(
            """
            SELECT e.Event_ID, e.EventName, e.EventDate, e.Location
            FROM Events e
            WHERE e.Club_ID = ?
            ORDER BY e.EventDate DESC
            """,
            (cid,),
        ).fetchall()
        for ev in evs:
            managed_set.add(int(ev['Event_ID']))
            n = conn.execute(
                "SELECT COUNT(*) AS n FROM EventRegistrations er WHERE er.Event_ID = ? AND er.Status != 'Cancelled'",
                (ev['Event_ID'],),
            ).fetchone()
            manage_events.append(
                {
                    'event_id': ev['Event_ID'],
                    'event_name': ev['EventName'],
                    'event_date': ev['EventDate'],
                    'location': ev['Location'] or '',
                    'registrant_count': int(n['n'] or 0),
                }
            )
    conn.close()
    return render_template(
        'attendance_overview.html',
        title='Attendance',
        my_attendance=my_rows,
        manage_events=manage_events,
        is_club_admin=len(admin_ids) > 0,
        managed_event_ids=managed_set,
    )


@app.route('/events/<int:event_id>/attendance')
@login_required
def event_attendance(event_id):
    conn = get_db_connection()
    event = conn.execute('SELECT * FROM Events WHERE Event_ID = ?', (event_id,)).fetchone()
    if not event:
        conn.close()
        flash('Event not found.', 'error')
        return redirect(url_for('events'))
    club = conn.execute('SELECT * FROM Clubs WHERE Club_ID = ?', (event['Club_ID'],)).fetchone()
    if not _is_club_admin_row(conn, club, g.user['Student_ID']):
        conn.close()
        flash('You do not run this club or event.', 'error')
        return redirect(url_for('attendance_overview'))
        
    # Get registered students and their current attendance status
    roster = conn.execute(
        """
        SELECT
            s.Student_ID, s.FirstName, s.LastName, s.Email, er.Status AS reg_status,
            a.PresenceStatus
        FROM EventRegistrations er
        JOIN Students s ON er.Student_ID = s.Student_ID
        LEFT JOIN Attendance a ON er.Event_ID = a.Event_ID AND er.Student_ID = s.Student_ID
        WHERE er.Event_ID = ? AND er.Status IN ('Registered', 'Waitlisted')
        ORDER BY s.LastName, s.FirstName
        """,
        (event_id,),
    ).fetchall()
    
    # Calculate stats (include waitlisted; only marked Present count)
    total_registered = len(roster)
    total_present = sum(1 for r in roster if r['PresenceStatus'] == 'Present')
    attendance_rate = int((total_present / total_registered) * 100) if total_registered > 0 else 0

    conn.close()
    return render_template(
        'event_attendance.html',
        title='Attendance: ' + (event['EventName'] or 'Event'),
        event=event,
        roster=roster,
        stats={'total': total_registered, 'present': total_present, 'rate': attendance_rate},
    )

@app.route('/api/attendance/update', methods=['POST'])
@login_required
def update_attendance():
    data = request.get_json(silent=True) or {}
    event_id = data.get('event_id')
    student_id = data.get('student_id')
    status = data.get('status')
    if status not in ('Present', 'Absent'):
        return jsonify(ok=False, error='Use Present or Absent.'), 400
    try:
        event_id = int(event_id)
        student_id = int(student_id)
    except (TypeError, ValueError):
        return jsonify(ok=False, error='Invalid event or student id.'), 400

    conn = get_db_connection()
    event = conn.execute('SELECT * FROM Events WHERE Event_ID = ?', (event_id,)).fetchone()
    if not event:
        conn.close()
        return jsonify(ok=False, error='Event not found.'), 404
    club = conn.execute('SELECT * FROM Clubs WHERE Club_ID = ?', (event['Club_ID'],)).fetchone()
    if not _is_club_admin_row(conn, club, g.user['Student_ID']):
        conn.close()
        return jsonify(ok=False, error='Not allowed.'), 403

    registration = conn.execute(
        """
        SELECT * FROM EventRegistrations
        WHERE Event_ID = ? AND Student_ID = ? AND Status != 'Cancelled'
        """,
        (event_id, student_id),
    ).fetchone()
    if not registration or registration['Status'] not in ('Registered', 'Waitlisted'):
        conn.close()
        return jsonify(ok=False, error='Student is not in an active registration for this event.'), 400

    existing = conn.execute(
        "SELECT * FROM Attendance WHERE Event_ID = ? AND Student_ID = ?",
        (event_id, student_id),
    ).fetchone()
    if existing:
        conn.execute(
            'UPDATE Attendance SET PresenceStatus = ? WHERE Event_ID = ? AND Student_ID = ?',
            (status, event_id, student_id),
        )
    else:
        conn.execute(
            'INSERT INTO Attendance (Event_ID, Student_ID, PresenceStatus) VALUES (?, ?, ?)',
            (event_id, student_id, status),
        )

    roster = conn.execute(
        """
        SELECT a.PresenceStatus
        FROM EventRegistrations er
        LEFT JOIN Attendance a ON er.Event_ID = a.Event_ID AND er.Student_ID = a.Student_ID
        WHERE er.Event_ID = ? AND er.Status IN ('Registered', 'Waitlisted')
        """,
        (event_id,),
    ).fetchall()
    total_registered = len(roster)
    total_present = sum(1 for r in roster if r['PresenceStatus'] == 'Present')
    attendance_rate = int((total_present / total_registered) * 100) if total_registered > 0 else 0
    audit_write(
        conn,
        g.user["Student_ID"],
        "attendance_set",
        "Event",
        int(event_id),
        f"student={student_id} presence={status}",
    )
    conn.commit()
    conn.close()
    return jsonify(
        ok=True, stats={'total': total_registered, 'present': total_present, 'rate': attendance_rate}
    )


def _redact_row(table_name, row):
    d = {k: row[k] for k in row.keys()}
    if table_name == "Students" and "PasswordHash" in d:
        ph = d["PasswordHash"] or ""
        d["PasswordHash"] = f"[{len(ph)} chars hashed]" if ph else ""
    return d


def _admin_table_search_sql(table_name: str, q: str):
    """Return (where_fragment, params) for safe LIKE search, or ('', []) if no filter."""
    q = (q or "").strip()[:200]
    if not q:
        return "", []
    like = f"%{q}%"
    if table_name == "Students":
        return (
            "WHERE (Email LIKE ? OR FirstName LIKE ? OR LastName LIKE ? OR IFNULL(PhoneNumber,'') LIKE ? OR IFNULL(Department,'') LIKE ? OR IFNULL(Bio,'') LIKE ?)",
            (like, like, like, like, like, like),
        )
    if table_name == "Clubs":
        return ("WHERE (ClubName LIKE ? OR IFNULL(Description,'') LIKE ? OR IFNULL(Announcement,'') LIKE ?)", (like, like, like))
    if table_name == "Events":
        return (
            "WHERE (EventName LIKE ? OR IFNULL(Description,'') LIKE ? OR IFNULL(Location,'') LIKE ? OR IFNULL(RepeatNote,'') LIKE ?)",
            (like, like, like, like),
        )
    if table_name == "AuditLog":
        return (
            "WHERE (Action LIKE ? OR IFNULL(Entity,'') LIKE ? OR IFNULL(Detail,'') LIKE ? OR CAST(Actor_ID AS TEXT) LIKE ? OR CAST(Entity_ID AS TEXT) LIKE ?)",
            (like, like, like, like, like),
        )
    if table_name == "Notifications":
        return ("WHERE (Message LIKE ? OR Category LIKE ?)", (like, like))
    if table_name == "EventComments":
        return ("WHERE (Body LIKE ? OR CAST(Comment_ID AS TEXT) LIKE ?)", (like, like))
    return ("", [])


def _db_file_size() -> str:
    p = os.environ.get("CAMPUS_CLUB_DB", "campus_club.db")
    if not os.path.isabs(p):
        p = os.path.join(_ROOT, p)
    try:
        b = os.path.getsize(p)
    except OSError:
        return "n/a"
    if b < 1024:
        return f"{b} B"
    if b < 1024**2:
        return f"{b / 1024:.1f} KB"
    return f"{b / (1024**2):.1f} MB"


@app.route("/admin")
@login_required
@system_admin_required
def admin_data_home():
    """System admin: overview, KPIs, recent audit, table counts."""
    conn = get_db_connection()
    info = []
    for t in _ADMIN_TABLE_NAMES:
        n = conn.execute(f"SELECT COUNT(*) AS n FROM {t}").fetchone()["n"]
        info.append({"name": t, "count": int(n)})

    stats = {
        "students": int(conn.execute("SELECT COUNT(*) AS n FROM Students").fetchone()["n"] or 0),
        "clubs": int(conn.execute("SELECT COUNT(*) AS n FROM Clubs").fetchone()["n"] or 0),
        "events": int(conn.execute("SELECT COUNT(*) AS n FROM Events").fetchone()["n"] or 0),
        "pending_memberships": int(
            conn.execute("SELECT COUNT(*) AS n FROM Memberships WHERE Status = 'Pending'").fetchone()["n"] or 0
        ),
        "registrations": int(
            conn.execute(
                "SELECT COUNT(*) AS n FROM EventRegistrations WHERE Status != 'Cancelled'"
            ).fetchone()["n"]
            or 0
        ),
        "audit_7d": int(
            conn.execute("SELECT COUNT(*) AS n FROM AuditLog WHERE date(CreatedAt) >= date('now', '-7 days')").fetchone()["n"]
            or 0
        ),
    }
    try:
        recent = conn.execute(
            """
            SELECT a.Audit_ID, a.Actor_ID, a.Action, a.Entity, a.Entity_ID, a.Detail, a.CreatedAt,
                   s.FirstName, s.LastName, s.Email
            FROM AuditLog a
            LEFT JOIN Students s ON s.Student_ID = a.Actor_ID
            ORDER BY a.Audit_ID DESC
            LIMIT 20
            """
        ).fetchall()
    except sqlite3.OperationalError:
        recent = []
    conn.close()
    return render_template(
        "admin_index.html",
        title="System admin",
        tables=info,
        stats=stats,
        recent_audit=recent,
    )


@app.route("/admin/audit")
@login_required
@system_admin_required
def admin_audit_log():
    q = (request.args.get("q") or "").strip()[:200]
    entity = (request.args.get("entity") or "").strip()[:50] or None
    actor = request.args.get("actor", type=int)
    page = max(request.args.get("page", 1, type=int) or 1, 1)
    per = min(max(request.args.get("per", 50, type=int) or 50, 1), 200)

    w: list = ["1=1"]
    args: list = []
    if q:
        like = f"%{q}%"
        w.append(
            """(a.Action LIKE ? OR a.Entity LIKE ? OR IFNULL(a.Detail,'') LIKE ? OR
            IFNULL(s.Email,'') LIKE ? OR IFNULL(s.FirstName,'') LIKE ? OR IFNULL(s.LastName,'') LIKE ?)"""
        )
        args.extend([like, like, like, like, like, like])
    if entity:
        w.append("a.Entity = ?")
        args.append(entity)
    if actor is not None:
        w.append("a.Actor_ID = ?")
        args.append(actor)
    wh = " AND ".join(w)
    conn = get_db_connection()
    total = int(
        conn.execute(
            f"SELECT COUNT(*) AS n FROM AuditLog a LEFT JOIN Students s ON s.Student_ID = a.Actor_ID WHERE {wh}",
            tuple(args),
        ).fetchone()["n"]
        or 0
    )
    n_pages = max((total + per - 1) // per, 1) if total else 1
    page = min(page, n_pages)
    offset = (page - 1) * per
    rows = conn.execute(
        f"""
        SELECT a.Audit_ID, a.Actor_ID, a.Action, a.Entity, a.Entity_ID, a.Detail, a.CreatedAt,
               s.FirstName, s.LastName, s.Email
        FROM AuditLog a
        LEFT JOIN Students s ON s.Student_ID = a.Actor_ID
        WHERE {wh}
        ORDER BY a.Audit_ID DESC
        LIMIT ? OFFSET ?
        """,
        (*args, per, offset),
    ).fetchall()
    conn.close()
    return render_template(
        "admin_audit.html",
        title="Audit log",
        rows=rows,
        total=total,
        page=page,
        per=per,
        n_pages=n_pages,
        q=q or "",
        filter_entity=entity or "",
        filter_actor=actor,
    )


@app.route("/admin/audit/export")
@login_required
@system_admin_required
def admin_audit_export():
    q = (request.args.get("q") or "").strip()[:200]
    entity = (request.args.get("entity") or "").strip()[:50] or None
    actor = request.args.get("actor", type=int)
    w: list = ["1=1"]
    args: list = []
    if q:
        like = f"%{q}%"
        w.append(
            """(a.Action LIKE ? OR a.Entity LIKE ? OR IFNULL(a.Detail,'') LIKE ? OR
            IFNULL(s.Email,'') LIKE ? OR IFNULL(s.FirstName,'') LIKE ? OR IFNULL(s.LastName,'') LIKE ?)"""
        )
        args.extend([like, like, like, like, like, like])
    if entity:
        w.append("a.Entity = ?")
        args.append(entity)
    if actor is not None:
        w.append("a.Actor_ID = ?")
        args.append(actor)
    wh = " AND ".join(w)
    conn = get_db_connection()
    rows = conn.execute(
        f"""
        SELECT a.CreatedAt, a.Actor_ID, s.Email, s.FirstName, s.LastName, a.Action, a.Entity, a.Entity_ID, a.Detail
        FROM AuditLog a
        LEFT JOIN Students s ON s.Student_ID = a.Actor_ID
        WHERE {wh}
        ORDER BY a.Audit_ID DESC
        LIMIT 20000
        """,
        tuple(args),
    ).fetchall()
    conn.close()
    buf = StringIO()
    wcsv = csv.writer(buf)
    wcsv.writerow(["CreatedAt", "Actor_ID", "Email", "FirstName", "LastName", "Action", "Entity", "Entity_ID", "Detail"])
    for r in rows:
        wcsv.writerow(
            [
                r["CreatedAt"] or "",
                r["Actor_ID"] or "",
                r["Email"] or "",
                r["FirstName"] or "",
                r["LastName"] or "",
                r["Action"] or "",
                r["Entity"] or "",
                r["Entity_ID"] or "",
                (r["Detail"] or "")[:2000],
            ]
        )
    fn = f"audit_export_{date.today().isoformat()}.csv"
    return Response(
        "\ufeff" + buf.getvalue(),
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename={fn}"},
    )


@app.route("/admin/broadcast", methods=["GET", "POST"])
@login_required
@system_admin_required
def admin_broadcast():
    if request.method == "POST":
        message = (request.form.get("message") or "").strip()[:2000]
        category = (request.form.get("category") or "info").strip()[:40]
        if category not in ("info", "success", "error"):
            category = "info"
        if not message:
            flash("Message is required.", "error")
        else:
            conn = get_db_connection()
            sids = [r[0] for r in conn.execute("SELECT Student_ID FROM Students").fetchall()]
            for sid in sids:
                _add_notification(conn, int(sid), f"[System] {message}", category)
            audit_write(
                conn,
                g.user["Student_ID"],
                "admin_broadcast",
                "System",
                None,
                f"recipients={len(sids)} category={category} len={len(message)}",
            )
            conn.commit()
            conn.close()
            flash(f"Broadcast queued to {len(sids)} user(s).", "success")
            return redirect(url_for("admin_broadcast"))
    return render_template("admin_broadcast.html", title="System broadcast")


@app.route("/admin/system")
@login_required
@system_admin_required
def admin_system():
    db_path = os.environ.get("CAMPUS_CLUB_DB", "campus_club.db")
    if not os.path.isabs(db_path):
        display_path = os.path.join(_ROOT, db_path)
    else:
        display_path = db_path
    conn = get_db_connection()
    one = conn.execute("SELECT 1").fetchone()
    try:
        sqlite_vers = conn.execute("SELECT sqlite_version()").fetchone()[0]
    except sqlite3.OperationalError:
        sqlite_vers = sqlite3.sqlite_version
    conn.close()
    return render_template(
        "admin_system.html",
        title="System information",
        db_path=display_path,
        db_ok=one is not None,
        db_size=_db_file_size(),
        sqlite_version=sqlite_vers,
        app_debug=app.debug,
    )


@app.route("/admin/table/<string:table_name>/export")
@login_required
@system_admin_required
def admin_table_export(table_name):
    if table_name not in _ADMIN_TABLE_NAMES:
        abort(404)
    q = (request.args.get("q") or "").strip()[:200]
    w_sql, w_args = _admin_table_search_sql(table_name, q)
    conn = get_db_connection()
    cols = [r[1] for r in conn.execute(f'PRAGMA table_info("{table_name}")').fetchall()]
    sql = f'SELECT * FROM "{table_name}" {w_sql}'
    rows = conn.execute(sql, w_args).fetchall()
    conn.close()
    buf = StringIO()
    wr = csv.writer(buf)
    wr.writerow(cols)
    for r in rows:
        d = _redact_row(table_name, r)
        wr.writerow([d.get(c) for c in cols])
    safe = re.sub(r"[^a-zA-Z0-9_-]+", "_", table_name)[:40]
    fn = f"{safe}_export_{date.today().isoformat()}.csv"
    return Response(
        "\ufeff" + buf.getvalue(),
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename={fn}"},
    )


@app.route("/admin/table/<string:table_name>")
@login_required
@system_admin_required
def admin_data_table(table_name):
    if table_name not in _ADMIN_TABLE_NAMES:
        abort(404)
    limit = min(max(request.args.get("limit", default=200, type=int) or 200, 1), 500)
    page = max(request.args.get("page", 1, type=int) or 1, 1)
    offset = (page - 1) * limit
    q = (request.args.get("q") or "").strip()[:200]
    w_sql, w_args = _admin_table_search_sql(table_name, q)
    conn = get_db_connection()
    cols = [r[1] for r in conn.execute(f'PRAGMA table_info("{table_name}")').fetchall()]
    count_sql = f'SELECT COUNT(*) AS n FROM "{table_name}" {w_sql}'
    total = int(conn.execute(count_sql, w_args).fetchone()["n"] or 0)
    n_pages = max((total + limit - 1) // limit, 1) if total else 1
    if page > n_pages:
        page = n_pages
        offset = (page - 1) * limit
    data_sql = f'SELECT * FROM "{table_name}" {w_sql} LIMIT ? OFFSET ?'
    rows = conn.execute(data_sql, (*w_args, limit, offset)).fetchall()
    conn.close()
    out = [_redact_row(table_name, r) for r in rows]
    return render_template(
        "admin_table.html",
        title=f"Table: {table_name}",
        table_name=table_name,
        columns=cols,
        rows=out,
        limit=limit,
        page=page,
        total=total,
        n_pages=n_pages,
        q=q or "",
        has_search=w_sql != "",
    )


if __name__ == "__main__":
    pro = (os.environ.get("CAMPUS_PRODUCTION", "").strip().lower() in ("1", "true", "yes")) or (
        (os.environ.get("FLASK_ENV", "").strip().lower() or os.environ.get("CAMPUS_ENV", "").strip().lower()) in ("production", "prod")
    )
    debug = (not pro) and (os.environ.get("FLASK_DEBUG", "1").strip().lower() not in ("0", "false", "no", ""))
    try:
        port = int((os.environ.get("CAMPUS_PORT") or os.environ.get("PORT") or "5000").split("#")[0].strip())
    except (TypeError, ValueError):
        port = 5000
    host = (os.environ.get("CAMPUS_HOST") or "127.0.0.1").strip() or "127.0.0.1"
    app.run(debug=debug, port=port, host=host)
