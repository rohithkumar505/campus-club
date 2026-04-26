import os
import sqlite3

import pytest

# Safe defaults so hardening (secret key in production) never fails pytest when env is odd.
if not (os.environ.get("CAMPUS_SECRET_KEY") or os.environ.get("SECRET_KEY") or "").strip():
    os.environ["CAMPUS_SECRET_KEY"] = "pytest_only_" + ("x" * 40)
os.environ.setdefault("CAMPUS_PRODUCTION", "0")
from werkzeug.security import generate_password_hash

from database import get_db_connection


def _seed(path: str) -> None:
    """Minimal live data: Alice (head), Bob (pending + will register for event)."""
    h = generate_password_hash("testpass", method="pbkdf2:sha256")
    conn = sqlite3.connect(path)
    c = conn.cursor()
    c.execute("PRAGMA foreign_keys = ON;")
    c.execute(
        "INSERT INTO Students (FirstName, LastName, Email, PasswordHash) VALUES (?,?,?,?)",
        ("Alice", "A", "alice@t.test", h),
    )
    c.execute(
        "INSERT INTO Students (FirstName, LastName, Email, PasswordHash) VALUES (?,?,?,?)",
        ("Bob", "B", "bob@t.test", h),
    )
    c.execute(
        "INSERT INTO Clubs (ClubName, Description, Creator_ID, FoundationDate, Status) VALUES (?,?,?,date('now'),'Active')",
        ("Test Club", "Desc", 1),
    )
    c.execute(
        "INSERT INTO Memberships (Student_ID, Club_ID, Role, Status, JoiningDate) VALUES (1,1,'Head','Approved',date('now'))"
    )
    c.execute(
        "INSERT INTO Events (Club_ID, EventName, EventDate, Location) VALUES (1, 'Gala', '2030-06-15', 'Hall A')"
    )
    conn.commit()
    conn.close()


@pytest.fixture
def test_db_path(tmp_path, monkeypatch):
    path = str(tmp_path / "itest.db")
    monkeypatch.setenv("CAMPUS_CLUB_DB", path)
    monkeypatch.setenv("CAMPUS_DISABLE_BUILT_IN_ADMIN", "1")
    get_db_connection().close()
    _seed(path)
    yield path


@pytest.fixture
def app_client(test_db_path):
    from app import app

    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


def login(c, email="alice@t.test", password="testpass"):
    return c.post("/login", data={"email": email, "password": password}, follow_redirects=True)
