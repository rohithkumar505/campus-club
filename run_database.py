"""
Create or upgrade the local SQLite file (default: campus_club.db).
No demo users, clubs, or events are inserted — all data comes from the live app
(registration, clubs, events) after you use the system.
Set CAMPUS_CLUB_DB to use a custom path (same as the Flask app).
"""
import os
import sqlite3

from schema_sql import SCHEMA

path = os.environ.get("CAMPUS_CLUB_DB", "campus_club.db")
conn = sqlite3.connect(path)
conn.execute("PRAGMA foreign_keys = ON;")
print(f"Applying schema to {path!r} (empty tables, live data only from the app).")
conn.executescript(SCHEMA)
conn.commit()
conn.close()
print("Done. Run the app and use Register, Clubs, and Events to add data.")
