"""Follow-up emails that go out on a schedule and stop the moment someone replies.

A first email rarely gets the answer; a short, polite nudge a few days later
often does. The rules here are deliberately simple:

* follow-up 1 goes ``days[0]`` days after the first email, follow-up 2
  ``days[1]`` days after that first email, and so on
* nothing goes to a lead whose status is replied, won, not interested,
  bounced or do-not-contact (see :data:`lead_db.STOPPED`)
* each follow-up is sent as a reply to the first email (``Re:`` subject, and
  In-Reply-To / References headers when the first email's Message-ID is known)
  so it lands in the same conversation in the owner's inbox

The wording is plain text the user edits in Settings, with a few merge fields:
``{first_name}``, ``{business}``, ``{website}``, ``{sender_name}``,
``{audit_url}`` and ``{site_score}``.
"""

from __future__ import annotations

import html as html_lib
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Sequence

from lead_db import STOPPED, LeadDB

DEFAULT_DAYS = (3, 7)

DEFAULT_TEMPLATES = (
    "Hi {first_name},\n\n"
    "Just floating my note from a few days ago back to the top of your inbox. "
    "If a better website for {business} is on your list this year, I'd be glad "
    "to show you what I had in mind. It only takes 10 minutes.\n\n"
    "{sender_name}",
    "Hi {first_name},\n\n"
    "I don't want to keep filling your inbox, so this is my last note. If the "
    "timing is ever right for a new site for {business}, just reply to this "
    "email and I'll pick it up from there.\n\n"
    "Thanks,\n{sender_name}",
)


@dataclass
class DueFollowUp:
    lead_key: str
    step: int               # 1 for the first follow-up, 2 for the second…
    to_email: str
    subject: str            # the first email's subject
    message_id: str         # the first email's Message-ID ("" if unknown)
    first_sent: datetime
    due: datetime


def reply_subject(subject: str) -> str:
    subject = (subject or "").strip()
    return subject if subject.lower().startswith("re:") else f"Re: {subject}"


def due_followups(db: LeadDB, *, days: Sequence[int] = DEFAULT_DAYS,
                  now: Optional[datetime] = None) -> List[DueFollowUp]:
    """Every follow-up whose day has come, oldest first, one per lead."""
    now = now or datetime.now()
    days = [int(d) for d in days if int(d) > 0]
    if not days:
        return []
    out: List[DueFollowUp] = []
    for lead in db.leads():
        if lead["status"] in STOPPED or lead["status"] in ("new", "queued"):
            continue
        messages = db.messages_for(lead["key"])
        first = next((m for m in messages if m["step"] == 0), None)
        if first is None:
            continue
        sent_steps = {m["step"] for m in messages}
        first_sent = datetime.fromisoformat(first["sent_at"])
        for step, offset in enumerate(days, 1):
            if step in sent_steps:
                continue
            due = first_sent + timedelta(days=offset)
            if due <= now:
                out.append(DueFollowUp(
                    lead_key=lead["key"], step=step, to_email=first["to_email"],
                    subject=first["subject"], message_id=first["message_id"],
                    first_sent=first_sent, due=due))
            break  # only ever the next step in line
    out.sort(key=lambda item: item.due)
    return out


def upcoming(db: LeadDB, *, days: Sequence[int] = DEFAULT_DAYS,
             now: Optional[datetime] = None, within_days: int = 14) -> List[DueFollowUp]:
    """Follow-ups that are not due yet but will be within ``within_days``."""
    now = now or datetime.now()
    horizon = now + timedelta(days=within_days)
    later = due_followups(db, days=days, now=horizon)
    return [item for item in later if item.due > now]


def render(template: str, values: Dict[str, str]) -> str:
    """Fill ``{field}`` merge fields; unknown or broken ones are left as typed."""
    class _Keep(dict):
        def __missing__(self, key):
            return "{" + key + "}"

    try:
        return template.format_map(_Keep(values))
    except (ValueError, IndexError):
        return template


def to_html(text: str) -> str:
    """Plain-text follow-up → a minimal, personal-looking HTML email."""
    paragraphs = [p.strip() for p in (text or "").split("\n\n") if p.strip()]
    body = "".join(
        f'<p style="margin:0 0 14px">{html_lib.escape(p).replace(chr(10), "<br>")}</p>'
        for p in paragraphs)
    return ("<!doctype html><html><body style=\"font-family:-apple-system,"
            "BlinkMacSystemFont,'Segoe UI',Arial,sans-serif;font-size:15px;"
            f"line-height:1.55;color:#1f2937\">{body}</body></html>")


def merge_values(business, *, sender_name: str, site_score: Optional[int] = None,
                 audit_url: str = "") -> Dict[str, str]:
    from generate_emails import first_name, website_domain

    first = first_name(", ".join(getattr(business, "contact_names", []) or []))
    return {
        "first_name": first or "there",
        "business": business.name or "your business",
        "website": website_domain(business.website) if business.website else "",
        "sender_name": sender_name or "",
        "site_score": "" if site_score is None else str(site_score),
        "audit_url": audit_url or "",
    }
