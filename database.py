import os
import sqlite3

# Apply DDL once per DB file path (no sample data — live app and tests add rows)
_last_schema_path = object()


def _env_flag_true(name: str) -> bool:
    v = (os.environ.get(name) or "").strip().lower()
    return v in ("1", "true", "yes", "on")


def built_in_system_admin_disabled() -> bool:
    """When true, do not create or recognize the built-in /admin account (use for tests & production)."""
    return _env_flag_true("CAMPUS_DISABLE_BUILT_IN_ADMIN") or _env_flag_true("CAMPUS_DISABLE_BUILTIN_SYSADMIN")


def built_in_system_admin_email() -> str:
    """Login value stored in Students.Email (default: admin / password admin for full DB browser)."""
    return (os.environ.get("CAMPUS_BUILT_IN_ADMIN_EMAIL") or "admin").strip()


def is_built_in_system_admin_email(email: str) -> bool:
    if built_in_system_admin_disabled() or not email:
        return False
    return email.strip().lower() == built_in_system_admin_email().lower()


def _ensure_built_in_system_admin(conn: sqlite3.Connection) -> None:
    """Create the single system-admin student row on first use (read-only /admin) unless disabled."""
    if built_in_system_admin_disabled():
        return
    email = built_in_system_admin_email()
    if not email:
        return
    if conn.execute("SELECT 1 FROM Students WHERE Email = ?", (email,)).fetchone() is not None:
        return
    password = os.environ.get("CAMPUS_BUILT_IN_ADMIN_PASSWORD") or "admin"
    from werkzeug.security import generate_password_hash

    h = generate_password_hash(password, method="pbkdf2:sha256")
    conn.execute(
        "INSERT INTO Students (FirstName, LastName, Email, PasswordHash) VALUES (?, ?, ?, ?)",
        ("System", "Admin", email, h),
    )
    conn.commit()


def get_db_connection():
    """Establishes and returns a connection to the SQLite database.
    Set CAMPUS_CLUB_DB to an absolute path in tests for isolated temp databases."""
    path = os.environ.get("CAMPUS_CLUB_DB", "campus_club.db")
    global _last_schema_path
    if _last_schema_path != path:
        from schema_sql import SCHEMA

        c = sqlite3.connect(path)
        c.execute("PRAGMA foreign_keys = ON;")
        c.executescript(SCHEMA)
        c.commit()
        c.close()
        _last_schema_path = path
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row  # This allows accessing columns by name
    conn.execute("PRAGMA foreign_keys = ON;")
    _apply_migrations(conn)
    _ensure_built_in_system_admin(conn)
    return conn


def _table_columns(conn: sqlite3.Connection, table: str) -> set:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _apply_migrations(conn: sqlite3.Connection) -> None:
    """Idempotent column/table adds for existing DB files created before schema updates."""
    try:
        cols = _table_columns(conn, "Students")
        if "Bio" not in cols:
            conn.execute("ALTER TABLE Students ADD COLUMN Bio TEXT")
    except sqlite3.OperationalError:
        pass
    try:
        cols = _table_columns(conn, "Events")
        if "MaxCapacity" not in cols:
            conn.execute("ALTER TABLE Events ADD COLUMN MaxCapacity INTEGER")
        if "RepeatNote" not in cols:
            conn.execute("ALTER TABLE Events ADD COLUMN RepeatNote TEXT")
        if "PosterFileName" not in cols:
            conn.execute("ALTER TABLE Events ADD COLUMN PosterFileName TEXT")
    except sqlite3.OperationalError:
        pass
    try:
        cols = _table_columns(conn, "Clubs")
        if "Announcement" not in cols:
            conn.execute("ALTER TABLE Clubs ADD COLUMN Announcement TEXT")
    except sqlite3.OperationalError:
        pass
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS Notifications (
            Notification_ID INTEGER PRIMARY KEY AUTOINCREMENT,
            Student_ID INTEGER NOT NULL,
            Message TEXT NOT NULL,
            Category VARCHAR(40) DEFAULT 'info',
            IsRead INTEGER NOT NULL DEFAULT 0,
            CreatedAt TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (Student_ID) REFERENCES Students(Student_ID) ON DELETE CASCADE,
            CHECK (IsRead IN (0, 1))
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS EventComments (
            Comment_ID INTEGER PRIMARY KEY AUTOINCREMENT,
            Event_ID INTEGER NOT NULL,
            Student_ID INTEGER NOT NULL,
            Body TEXT NOT NULL,
            CreatedAt TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (Event_ID) REFERENCES Events(Event_ID) ON DELETE CASCADE,
            FOREIGN KEY (Student_ID) REFERENCES Students(Student_ID) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS AuditLog (
            Audit_ID INTEGER PRIMARY KEY AUTOINCREMENT,
            Actor_ID INTEGER NOT NULL,
            Action VARCHAR(80) NOT NULL,
            Entity VARCHAR(50) NOT NULL,
            Entity_ID INTEGER,
            Detail TEXT,
            CreatedAt TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (Actor_ID) REFERENCES Students(Student_ID) ON DELETE CASCADE
        )
        """
    )
    conn.commit()
