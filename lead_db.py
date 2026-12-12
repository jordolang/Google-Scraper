"""A local database of every business the app has found and contacted.

Search results come and go with each session, but outreach has to remember
who was emailed last week, who replied, and which follow-up is due. That lives
here, in one SQLite file next to the app's other data::

    db = LeadDB(path)
    db.upsert_business(business, industry="Roofing")
    db.already_emailed("owner@shop.com")       # True once anything was sent
    db.record_sent(business, to_email=..., subject=..., message_id=..., token=...)
    db.set_status(key, "replied")

SQLite is part of Python, so this works the same inside the Windows .exe and
the Mac .app with nothing extra to install.

Statuses, in the order a lead usually moves through them:

* ``new``           found, never emailed
* ``queued``        scheduled to send in a later sending window
* ``emailed``       the first email went out (follow-ups may follow)
* ``replied``       they wrote back — follow-ups stop
* ``won``           became a client
* ``not_interested`` said no — follow-ups stop
* ``bounced``       the address did not exist
* ``do_not_contact`` unsubscribed or asked to be left alone — never emailed again
"""

from __future__ import annotations

import json
import sqlite3
import threading
from dataclasses import asdict, fields
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, Iterable, List, Optional

STATUSES = ("new", "queued", "emailed", "replied", "won", "not_interested",
            "bounced", "do_not_contact")
STATUS_LABELS = {
    "new": "New", "queued": "Queued", "emailed": "Emailed", "replied": "Replied",
    "won": "Won", "not_interested": "Not interested", "bounced": "Bounced",
    "do_not_contact": "Do not contact",
}
#: Statuses after which nothing more is sent automatically.
STOPPED = {"replied", "won", "not_interested", "bounced", "do_not_contact"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS leads (
    key          TEXT PRIMARY KEY,
    name         TEXT NOT NULL DEFAULT '',
    email        TEXT NOT NULL DEFAULT '',
    phone        TEXT NOT NULL DEFAULT '',
    website      TEXT NOT NULL DEFAULT '',
    category     TEXT NOT NULL DEFAULT '',
    industry     TEXT NOT NULL DEFAULT '',
    location     TEXT NOT NULL DEFAULT '',
    status       TEXT NOT NULL DEFAULT 'new',
    site_score   INTEGER,
    lead_score   INTEGER,
    audit_url    TEXT NOT NULL DEFAULT '',
    template     TEXT NOT NULL DEFAULT '',
    notes        TEXT NOT NULL DEFAULT '',
    data         TEXT NOT NULL DEFAULT '{}',
    first_seen   TEXT NOT NULL,
    last_seen    TEXT NOT NULL,
    status_at    TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS leads_email ON leads(email);
CREATE INDEX IF NOT EXISTS leads_status ON leads(status);

CREATE TABLE IF NOT EXISTS messages (
    token        TEXT PRIMARY KEY,
    lead_key     TEXT NOT NULL,
    to_email     TEXT NOT NULL,
    subject      TEXT NOT NULL DEFAULT '',
    step         INTEGER NOT NULL DEFAULT 0,
    message_id   TEXT NOT NULL DEFAULT '',
    sent_at      TEXT NOT NULL,
    opens        INTEGER NOT NULL DEFAULT 0,
    clicks       INTEGER NOT NULL DEFAULT 0,
    audit_views  INTEGER NOT NULL DEFAULT 0,
    first_open   TEXT NOT NULL DEFAULT '',
    first_click  TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS messages_lead ON messages(lead_key);
CREATE INDEX IF NOT EXISTS messages_email ON messages(to_email);
CREATE INDEX IF NOT EXISTS messages_sent ON messages(sent_at);
"""


def now_iso(now: Optional[datetime] = None) -> str:
    return (now or datetime.now()).replace(microsecond=0).isoformat()


def lead_key(name: str, address: str) -> str:
    """The same key the desktop app's Lead uses: name and address, lower-cased."""
    return f"{(name or '').strip().lower()}|{(address or '').strip().lower()}"


def normalise_email(email: str) -> str:
    return (email or "").strip().lower()


def business_to_json(business) -> str:
    try:
        return json.dumps(asdict(business), default=str)
    except TypeError:  # not a dataclass — keep what we can
        return json.dumps({k: v for k, v in vars(business).items()
                           if isinstance(v, (str, int, float, bool, list, dict))})


def business_from_json(text: str):
    """Rebuild a :class:`tui.models.Business` saved by :func:`business_to_json`."""
    from tui.models import Business

    try:
        data = json.loads(text or "{}")
    except ValueError:
        data = {}
    known = {f.name for f in fields(Business)}
    return Business(**{k: v for k, v in data.items() if k in known})


class LeadDB:
    """Thread-safe wrapper around the leads SQLite file.

    The GUI touches it from the main thread and from background jobs, so every
    call takes a lock and uses its own short transaction.
    """

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False,
                                     timeout=30)
        self._conn.row_factory = sqlite3.Row
        with self._lock, self._conn:
            self._conn.executescript(SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # -- leads --------------------------------------------------------------
    def upsert_business(self, business, *, industry: str = "",
                        lead_score: Optional[int] = None,
                        site_score: Optional[int] = None,
                        now: Optional[datetime] = None) -> str:
        """Add or refresh a business; never moves its status backwards."""
        key = lead_key(business.name, business.address)
        stamp = now_iso(now)
        email = normalise_email(getattr(business, "primary_email", ""))
        phone = (business.phones[0] if business.phones else business.phone) or ""
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT email, site_score, lead_score FROM leads WHERE key=?",
                (key,)).fetchone()
            if row is None:
                self._conn.execute(
                    "INSERT INTO leads (key, name, email, phone, website, category,"
                    " industry, location, status, site_score, lead_score, data,"
                    " first_seen, last_seen, status_at) VALUES"
                    " (?,?,?,?,?,?,?,?,'new',?,?,?,?,?,?)",
                    (key, business.name, email, phone, business.website,
                     business.category, industry or business.search_term,
                     business.search_location, site_score, lead_score,
                     business_to_json(business), stamp, stamp, stamp))
            else:
                self._conn.execute(
                    "UPDATE leads SET name=?, email=?, phone=?, website=?,"
                    " category=?, industry=COALESCE(NULLIF(?, ''), industry),"
                    " location=COALESCE(NULLIF(?, ''), location),"
                    " site_score=COALESCE(?, site_score),"
                    " lead_score=COALESCE(?, lead_score), data=?, last_seen=?"
                    " WHERE key=?",
                    (business.name, email or row["email"], phone, business.website,
                     business.category, industry or business.search_term,
                     business.search_location, site_score, lead_score,
                     business_to_json(business), stamp, key))
        return key

    def upsert_many(self, businesses: Iterable, industry: str = "") -> int:
        count = 0
        for business in businesses:
            self.upsert_business(business, industry=industry)
            count += 1
        return count

    def get(self, key: str) -> Optional[Dict]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM leads WHERE key=?", (key,)).fetchone()
        return dict(row) if row else None

    def business(self, key: str):
        row = self.get(key)
        return business_from_json(row["data"]) if row else None

    def leads(self, statuses: Optional[Iterable[str]] = None,
              search: str = "") -> List[Dict]:
        """Every lead (optionally only some statuses), newest activity first."""
        query = "SELECT * FROM leads"
        clauses, params = [], []
        if statuses:
            wanted = list(statuses)
            clauses.append(f"status IN ({','.join('?' * len(wanted))})")
            params.extend(wanted)
        if search:
            clauses.append("(name LIKE ? OR email LIKE ? OR industry LIKE ?"
                           " OR location LIKE ?)")
            params.extend([f"%{search}%"] * 4)
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY COALESCE(NULLIF(status_at,''), last_seen) DESC"
        with self._lock:
            return [dict(row) for row in self._conn.execute(query, params)]

    def statuses_for(self, keys: Iterable[str]) -> Dict[str, str]:
        keys = list(keys)
        out: Dict[str, str] = {}
        with self._lock:
            for start in range(0, len(keys), 500):
                chunk = keys[start:start + 500]
                for row in self._conn.execute(
                        f"SELECT key, status FROM leads WHERE key IN"
                        f" ({','.join('?' * len(chunk))})", chunk):
                    out[row["key"]] = row["status"]
        return out

    def set_status(self, key: str, status: str, *, note: str = "",
                   now: Optional[datetime] = None) -> None:
        if status not in STATUSES:
            raise ValueError(f"unknown status {status!r}")
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE leads SET status=?, status_at=?,"
                " notes=CASE WHEN ?='' THEN notes"
                "            WHEN notes='' THEN ? ELSE notes || char(10) || ? END"
                " WHERE key=?",
                (status, now_iso(now), note, note, note, key))

    def set_status_by_email(self, email: str, status: str, *, note: str = "",
                            only_from: Optional[Iterable[str]] = None) -> List[str]:
        """Set the status of every lead with this address; returns their keys."""
        address = normalise_email(email)
        if not address:
            return []
        with self._lock:
            rows = self._conn.execute(
                "SELECT DISTINCT lead_key AS key FROM messages WHERE to_email=?"
                " UNION SELECT key FROM leads WHERE email=?",
                (address, address)).fetchall()
        changed = []
        allowed = set(only_from) if only_from else None
        for row in rows:
            current = self.get(row["key"])
            if current is None:
                continue
            if allowed is not None and current["status"] not in allowed:
                continue
            self.set_status(row["key"], status, note=note)
            changed.append(row["key"])
        return changed

    def set_scores(self, key: str, *, site_score: Optional[int] = None,
                   lead_score: Optional[int] = None, audit_url: str = "") -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE leads SET site_score=COALESCE(?, site_score),"
                " lead_score=COALESCE(?, lead_score),"
                " audit_url=COALESCE(NULLIF(?, ''), audit_url) WHERE key=?",
                (site_score, lead_score, audit_url, key))

    def set_template(self, key: str, template: str) -> None:
        with self._lock, self._conn:
            self._conn.execute("UPDATE leads SET template=? WHERE key=?",
                               (template or "", key))

    # -- messages -----------------------------------------------------------
    def already_emailed(self, email: str) -> bool:
        """True once a first email has gone to this address, from any search."""
        address = normalise_email(email)
        if not address:
            return False
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM messages WHERE to_email=? AND step=0 LIMIT 1",
                (address,)).fetchone()
        return row is not None

    def blocked(self, email: str) -> bool:
        """True when this address must never be emailed again."""
        address = normalise_email(email)
        if not address:
            return False
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM leads WHERE email=? AND status IN"
                " ('do_not_contact','bounced') LIMIT 1", (address,)).fetchone()
        return row is not None

    def record_sent(self, business, *, to_email: str, subject: str, token: str,
                    message_id: str = "", step: int = 0, industry: str = "",
                    now: Optional[datetime] = None) -> str:
        key = self.upsert_business(business, industry=industry, now=now)
        stamp = now_iso(now)
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR REPLACE INTO messages (token, lead_key, to_email, subject,"
                " step, message_id, sent_at) VALUES (?,?,?,?,?,?,?)",
                (token, key, normalise_email(to_email), subject, int(step),
                 message_id or "", stamp))
            # A first email moves a lead to "emailed"; a follow-up leaves a
            # reply or a win where it is.
            self._conn.execute(
                "UPDATE leads SET status='emailed', status_at=?,"
                " email=CASE WHEN email='' THEN ? ELSE email END"
                " WHERE key=? AND status IN ('new','queued')",
                (stamp, normalise_email(to_email), key))
        return key

    def messages_for(self, key: str) -> List[Dict]:
        with self._lock:
            return [dict(r) for r in self._conn.execute(
                "SELECT * FROM messages WHERE lead_key=? ORDER BY sent_at", (key,))]

    def message(self, token: str) -> Optional[Dict]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM messages WHERE token=?",
                                     (token,)).fetchone()
        return dict(row) if row else None

    def tokens(self) -> List[str]:
        with self._lock:
            return [r[0] for r in self._conn.execute("SELECT token FROM messages")]

    def sent_on(self, day: datetime) -> int:
        """Emails (first sends and follow-ups) sent on ``day``'s date."""
        start = day.replace(hour=0, minute=0, second=0, microsecond=0)
        end = start + timedelta(days=1)
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) FROM messages WHERE sent_at>=? AND sent_at<?",
                (now_iso(start), now_iso(end))).fetchone()
        return int(row[0])

    def first_send_date(self) -> Optional[datetime]:
        with self._lock:
            row = self._conn.execute("SELECT MIN(sent_at) FROM messages").fetchone()
        if not row or not row[0]:
            return None
        return datetime.fromisoformat(row[0])

    def apply_tracking(self, counts: Dict[str, Dict[str, object]]) -> int:
        """Store open/click/audit counts read from the tracking site.

        ``counts`` maps a message token to ``{"open": n, "click": n,
        "audit": n, "first_open": iso, "first_click": iso}``. Returns how many
        messages changed.
        """
        changed = 0
        with self._lock, self._conn:
            for token, seen in counts.items():
                cur = self._conn.execute(
                    "UPDATE messages SET opens=?, clicks=?, audit_views=?,"
                    " first_open=CASE WHEN first_open='' THEN ? ELSE first_open END,"
                    " first_click=CASE WHEN first_click='' THEN ? ELSE first_click END"
                    " WHERE token=? AND (opens<>? OR clicks<>? OR audit_views<>?)",
                    (int(seen.get("open", 0)), int(seen.get("click", 0)),
                     int(seen.get("audit", 0)), str(seen.get("first_open", "")),
                     str(seen.get("first_click", "")), token,
                     int(seen.get("open", 0)), int(seen.get("click", 0)),
                     int(seen.get("audit", 0))))
                changed += cur.rowcount
        return changed

    def engagement(self, key: str) -> Dict[str, int]:
        with self._lock:
            row = self._conn.execute(
                "SELECT COALESCE(SUM(opens),0), COALESCE(SUM(clicks),0),"
                " COALESCE(SUM(audit_views),0), COUNT(*) FROM messages WHERE lead_key=?",
                (key,)).fetchone()
        return {"opens": int(row[0]), "clicks": int(row[1]),
                "audit_views": int(row[2]), "sent": int(row[3])}

    # -- summary ------------------------------------------------------------
    def counts(self) -> Dict[str, int]:
        out = {status: 0 for status in STATUSES}
        with self._lock:
            for row in self._conn.execute(
                    "SELECT status, COUNT(*) AS n FROM leads GROUP BY status"):
                out[row["status"]] = int(row["n"])
            totals = self._conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(opens>0),0), COALESCE(SUM(clicks>0),0),"
                " COALESCE(SUM(audit_views>0),0) FROM messages").fetchone()
        out["messages"] = int(totals[0])
        out["opened"] = int(totals[1])
        out["clicked"] = int(totals[2])
        out["audit_viewed"] = int(totals[3])
        return out
