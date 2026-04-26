"""End-to-end integration tests (isolated temp DB per run via CAMPUS_CLUB_DB)."""

import os
import sqlite3

from tests.conftest import login


def test_unauthenticated_root_redirects(app_client):
    r = app_client.get("/")
    assert r.status_code == 302
    assert "/login" in r.location


def test_login_and_dashboard(app_client):
    r = app_client.get("/login")
    assert r.status_code == 200
    r2 = login(app_client, "alice@t.test", "testpass")
    assert r2.status_code == 200
    r3 = app_client.get("/")
    assert r3.status_code == 200
    assert b"Dashboard" in r3.data


def test_club_join_pending_and_duplicate(app_client):
    login(app_client, "bob@t.test", "testpass")
    r = app_client.post("/api/clubs/1/join", json={})
    assert r.status_code == 200
    d = r.get_json()
    assert d["ok"] is True
    r2 = app_client.post("/api/clubs/1/join", json={})
    assert r2.status_code == 409


def test_membership_approve_reflects_in_api(app_client):
    login(app_client, "bob@t.test", "testpass")
    j = app_client.post("/api/clubs/1/join", json={}).get_json()
    assert j["ok"] is True
    path = os.environ.get("CAMPUS_CLUB_DB")
    conn = sqlite3.connect(path)
    mid = conn.execute(
        "SELECT Membership_ID FROM Memberships WHERE Student_ID=2 AND Club_ID=1 AND Status='Pending'"
    ).fetchone()[0]
    conn.close()
    login(app_client, "alice@t.test", "testpass")
    r = app_client.post(f"/api/memberships/{mid}/decision", json={"decision": "approve", "role": "Member"})
    assert r.status_code == 200
    d = r.get_json()
    assert d["ok"] is True
    login(app_client, "bob@t.test", "testpass")
    r2 = app_client.get("/api/clubs")
    c = next(x for x in r2.get_json()["clubs"] if x["club_id"] == 1)
    assert c["my_status"] == "Approved"


def test_event_register_cancel_and_duplicate(app_client):
    login(app_client, "bob@t.test", "testpass")
    r = app_client.post("/api/events/1/register", json={})
    assert r.status_code == 200
    d = r.get_json()
    assert d["event"]["participant_count"] >= 1
    r2 = app_client.post("/api/events/1/register", json={})
    assert r2.status_code == 409
    r3 = app_client.post("/api/events/1/cancel", json={})
    assert r3.status_code == 200
    r4 = app_client.post("/api/events/1/register", json={})
    assert r4.status_code == 200


def test_attendance_update_and_forbidden_for_non_head(app_client):
    login(app_client, "bob@t.test", "testpass")
    reg = app_client.post("/api/events/1/register", json={})
    assert reg.status_code == 200
    login(app_client, "alice@t.test", "testpass")
    r = app_client.post(
        "/api/attendance/update",
        json={"event_id": 1, "student_id": 2, "status": "Present"},
    )
    assert r.status_code == 200
    d = r.get_json()
    assert d["ok"] is True
    assert d["stats"]["present"] >= 1
    assert d["stats"]["rate"] == 100
    # Bob cannot mark attendance
    login(app_client, "bob@t.test", "testpass")
    r2 = app_client.post(
        "/api/attendance/update",
        json={"event_id": 1, "student_id": 1, "status": "Present"},
    )
    assert r2.status_code == 403


def test_attendance_overview_renders(app_client):
    login(app_client, "bob@t.test", "testpass")
    app_client.post("/api/events/1/register", json={})
    r = app_client.get("/attendance")
    assert r.status_code == 200
    assert b"Gala" in r.data


def test_waitlist_and_promote_on_cancel(app_client):
    path = os.environ.get("CAMPUS_CLUB_DB")
    conn = sqlite3.connect(path)
    conn.execute("UPDATE EventRegistrations SET Status = 'Cancelled' WHERE Event_ID = 1")
    conn.execute("UPDATE Events SET MaxCapacity = 1 WHERE Event_ID = 1")
    conn.commit()
    conn.close()
    login(app_client, "bob@t.test", "testpass")
    r = app_client.post("/api/events/1/register", json={})
    assert r.status_code == 200
    assert r.get_json()["event"]["my_status"] == "Registered"
    login(app_client, "alice@t.test", "testpass")
    r2 = app_client.post("/api/events/1/register", json={})
    assert r2.status_code == 200
    d = r2.get_json()
    assert d["ok"] and d["event"]["my_status"] == "Waitlisted"
    login(app_client, "bob@t.test", "testpass")
    app_client.post("/api/events/1/cancel", json={})
    login(app_client, "alice@t.test", "testpass")
    out = app_client.get("/api/events").get_json()["events"]
    ev1 = next(e for e in out if e["event_id"] == 1)
    assert ev1["my_status"] == "Registered"
