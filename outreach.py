"""The outreach bookkeeping that ties sending to the lead database.

The desktop app hands every pipeline it sends with to :class:`Outreach`, which

* gives each email a tracking token and its own Message-ID (:meth:`prepare`)
* refuses to email anyone who unsubscribed, bounced, already got a first
  email, or has replied since a follow-up was queued (:meth:`skip_reason`)
* records every delivered email in the lead database (:meth:`record`)
* builds follow-ups that reply to the first email (:meth:`build_followup`)
* hosts the website report an email links to (:meth:`publish_audit`)

Keeping this out of the Qt code means it is tested directly and behaves the
same whichever screen starts a send.
"""

from __future__ import annotations

import hashlib
from email.utils import make_msgid
from typing import Iterable, List, Optional, Sequence

from followups import (DEFAULT_TEMPLATES, DueFollowUp, merge_values, render,
                       reply_subject, to_html)
from lead_db import STOPPED, LeadDB, lead_key
from tracking import Tracker, TrackingError, new_token


def audit_id_for(key: str) -> str:
    """A stable, unguessable-enough id for one lead's report."""
    return hashlib.sha256(("audit:" + key).encode("utf-8")).hexdigest()[:16]


class Outreach:
    def __init__(self, db: LeadDB, settings: dict, tracker: Optional[Tracker] = None):
        self.db = db
        self.settings = settings
        self.tracker = tracker

    # -- switches --------------------------------------------------------------
    @property
    def tracking(self) -> bool:
        return bool(self.settings.get("track_engagement", True)
                    and self.tracker is not None and self.tracker.configured())

    @property
    def skip_contacted(self) -> bool:
        return bool(self.settings.get("skip_contacted", True))

    def attach(self, pipeline) -> None:
        """Hook into a pipeline's send: skip rules before, recording after."""
        pipeline.should_skip = self.skip_reason
        pipeline.on_delivered = self.record

    # -- sending ---------------------------------------------------------------
    def prepare(self, message, *, token: str = "", step: int = 0,
                in_reply_to: str = ""):
        """Stamp a composed message with its token, Message-ID and tracking."""
        message.token = token or message.token or new_token()
        sender = self.settings.get("from_email") or ""
        domain = sender.rsplit("@", 1)[-1] if "@" in sender else None
        message.message_id = message.message_id or make_msgid(domain=domain)
        message.step = step
        message.in_reply_to = in_reply_to
        if self.tracking:
            message.html = self.tracker.instrument(
                message.html, message.token, skip=[message.unsubscribe_url])
        return message

    def skip_reason(self, message) -> str:
        address = (message.to_email or "").strip().lower()
        if self.db.blocked(address):
            return "on the do-not-contact list"
        key = lead_key(message.business.name, message.business.address)
        row = self.db.get(key)
        if message.step == 0:
            if self.skip_contacted and self.db.already_emailed(address):
                return "already emailed before"
            if row and row["status"] in STOPPED:
                return f"marked {row['status'].replace('_', ' ')}"
        elif row and row["status"] in STOPPED:
            return f"follow-up cancelled ({row['status'].replace('_', ' ')})"
        return ""

    def record(self, messages: Sequence) -> None:
        industry = ""
        for message in messages:
            self.db.record_sent(
                message.business, to_email=message.to_email, subject=message.subject,
                token=message.token or new_token(), message_id=message.message_id,
                step=message.step,
                industry=industry or message.business.search_term)

    # -- follow-ups ------------------------------------------------------------
    def templates(self) -> List[str]:
        stored = self.settings.get("followup_templates")
        stored = stored if isinstance(stored, list) else []
        out = []
        for index, default in enumerate(DEFAULT_TEMPLATES):
            custom = str(stored[index]).strip() if index < len(stored) else ""
            out.append(custom or default)
        out.extend(str(t) for t in stored[len(DEFAULT_TEMPLATES):] if str(t).strip())
        return out

    def days(self) -> List[int]:
        stored = self.settings.get("followup_days")
        if isinstance(stored, list) and stored:
            return [int(d) for d in stored if str(d).strip().isdigit() and int(d) > 0]
        return [3, 7]

    def build_followup(self, due: DueFollowUp, *, unsubscribe_url: str = ""):
        """A short reply-style follow-up, ready for :meth:`prepare`'s output."""
        from tui.models import EmailMessage

        business = self.db.business(due.lead_key)
        if business is None:
            raise ValueError(f"lead {due.lead_key!r} is not in the database")
        row = self.db.get(due.lead_key) or {}
        templates = self.templates()
        text = templates[min(due.step, len(templates)) - 1]
        token = new_token()
        audit_url = ""
        if row.get("audit_url") and self.tracker is not None and self.tracker.configured():
            audit_url = self.tracker.audit_url(audit_id_for(due.lead_key), token)
        values = merge_values(business, sender_name=self.settings.get("sender_name", ""),
                              site_score=row.get("site_score"), audit_url=audit_url)
        html = to_html(render(text, values))
        footer = []
        if self.settings.get("sender_address"):
            footer.append(self.settings["sender_address"])
        if unsubscribe_url:
            footer.append(f'<a href="{unsubscribe_url}" style="color:#9ca3af">Unsubscribe</a>')
        if footer:
            html = html.replace(
                "</body>",
                '<p style="margin-top:24px;font-size:12px;color:#9ca3af">'
                + " · ".join(footer) + "</p></body>")
        message = EmailMessage(business=business, to_email=due.to_email,
                               subject=reply_subject(due.subject), html=html,
                               unsubscribe_url=unsubscribe_url)
        return self.prepare(message, token=token, step=due.step,
                            in_reply_to=due.message_id)

    # -- the website report ----------------------------------------------------
    def publish_audit(self, business, result) -> str:
        """Upload a lead's report once; returns its audit id ('' if not hosted)."""
        if self.tracker is None or not self.tracker.configured():
            return ""
        from site_score import audit_payload

        key = lead_key(business.name, business.address)
        audit_id = audit_id_for(key)
        payload = audit_payload(business, result,
                                sender_name=self.settings.get("sender_name", ""),
                                sender_email=self.settings.get("reply_to")
                                or self.settings.get("from_email", ""))
        try:
            self.tracker.upload_audit(audit_id, payload)
        except TrackingError:
            return ""
        self.db.upsert_business(business)
        self.db.set_scores(key, site_score=result.score, audit_url=audit_id)
        return audit_id

    def audit_link(self, business, token: str) -> str:
        if self.tracker is None or not self.tracker.configured():
            return ""
        row = self.db.get(lead_key(business.name, business.address))
        if not row or not row.get("audit_url"):
            return ""
        return self.tracker.audit_url(row["audit_url"], token)

    # -- engagement ------------------------------------------------------------
    def refresh_engagement(self) -> int:
        """Pull opens, clicks and report views from the tracking site."""
        if self.tracker is None or not self.tracker.can_read():
            raise TrackingError(
                "Opens and clicks are read from your Vercel Blob store — add the "
                "unsubscribe site, its secret and the Blob token in Settings.")
        counts = self.tracker.read_events(self.db.tokens())
        return self.db.apply_tracking(counts)


def known_keys(db: LeadDB, businesses: Iterable) -> dict:
    """{lead key: status} for businesses already in the database."""
    return db.statuses_for(lead_key(b.name, b.address) for b in businesses)
