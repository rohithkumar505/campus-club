"""Rate limiting, audit logging, iCal, and simple PDF export for Campus Club."""

from __future__ import annotations

import re
import time
from collections import defaultdict
from io import BytesIO

# Simple per-process rate limit: key -> list of monotonic timestamps
_rate_buckets: dict[str, list[float]] = defaultdict(list)
_RATE_WINDOW = 60.0
_RATE_MAX = 50


def rate_limited(identity: str, action_key: str) -> bool:
    """
    Return True if request should be throttled (too many in window).
    identity: e.g. IP + user id; action_key: e.g. 'join:5' or 'reg:1'
    """
    k = f"{action_key}|{identity}"
    now = time.monotonic()
    win = _rate_buckets[k]
    cutoff = now - _RATE_WINDOW
    while win and win[0] < cutoff:
        win.pop(0)
    if len(win) >= _RATE_MAX:
        return True
    win.append(now)
    return False


def audit_write(conn, actor_id: int, action: str, entity: str, entity_id: int | None, detail: str = "") -> None:
    if not actor_id or not action:
        return
    d = (detail or "")[:1500]
    try:
        conn.execute(
            """
            INSERT INTO AuditLog (Actor_ID, Action, Entity, Entity_ID, Detail)
            VALUES (?, ?, ?, ?, ?)
            """,
            (int(actor_id), action[:80], (entity or "other")[:50], entity_id, d),
        )
    except Exception:
        pass


def ics_escape(s: str) -> str:
    t = s.replace("\\", "\\\\").replace(";", r"\;").replace(",", r"\,").replace("\n", " ")
    return t[:1000]


def _utc_stamp() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def build_vevent_ics(
    event_name: str,
    event_date: str,
    location: str,
    desc: str,
    uid: str,
    url: str = "",
) -> str:
    """All-day VEVENT; works with many calendar clients."""
    from datetime import datetime, timedelta

    desc_c = ics_escape((desc or "")[:2000])
    loc_c = ics_escape(location or "TBA")
    name_c = ics_escape(event_name or "Event")
    d = re.sub(r"[^0-9-]", "", str(event_date or ""))[:10]
    try:
        start = datetime.strptime(d, "%Y-%m-%d").date()
    except (ValueError, TypeError):
        start = datetime(2000, 1, 1).date()
    d8 = start.strftime("%Y%m%d")
    end = start + timedelta(days=1)
    end8 = end.strftime("%Y%m%d")
    line_url = f"URL:{ics_escape(url)}\n" if url else ""
    return (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Campus Club//EN\r\n"
        "CALSCALE:GREGORIAN\r\n"
        "BEGIN:VEVENT\r\n"
        f"UID:{ics_escape(uid)}@campus-club\r\n"
        f"DTSTAMP:{_utc_stamp()}\r\n"
        f"DTSTART;VALUE=DATE:{d8}\r\n"
        f"DTEND;VALUE=DATE:{end8}\r\n"
        f"SUMMARY:{name_c}\r\n"
        f"LOCATION:{loc_c}\r\n"
        f"DESCRIPTION:{desc_c}\r\n"
        f"{line_url}"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )


def lines_pdf_bytes(title: str, row_lines: list[str]) -> bytes:
    from fpdf import FPDF

    pdf = FPDF()
    pdf.set_auto_page_break(auto=True, margin=12)
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 12)
    pdf.multi_cell(0, 6, title[:200])
    pdf.ln(2)
    pdf.set_font("Helvetica", 8)
    for line in row_lines[:800]:
        pdf.multi_cell(0, 4, (line or "")[:250])
    buf = BytesIO()
    pdf.output(buf)
    return buf.getvalue()
