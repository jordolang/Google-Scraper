"""Find replies (and bounces) to outreach email in the sender's inbox.

Reads the inbox over IMAP with the same account and app password the app
already sends with, so Gmail, iCloud, Outlook, Zoho and most hosts work with
nothing new to set up. It only *reads*: it never marks anything as read,
moves or deletes mail.

For each address the app has emailed it asks the server for messages FROM that
address since the first email went out. A hit marks the lead ``replied`` (or
``do_not_contact`` when the reply asks to be removed), which stops follow-ups.
Delivery-failure notices from the mail server mark the address ``bounced``.
"""

from __future__ import annotations

import email
import imaplib
import re
from dataclasses import dataclass, field
from datetime import datetime
from email.header import decode_header, make_header
from typing import Callable, Dict, Iterable, List, Optional, Tuple

from lead_db import STOPPED, LeadDB, normalise_email

# SMTP host → IMAP host, for the providers people actually use.
IMAP_HOSTS = {
    "smtp.gmail.com": "imap.gmail.com",
    "smtp.googlemail.com": "imap.gmail.com",
    "smtp.mail.me.com": "imap.mail.me.com",
    "smtp.office365.com": "outlook.office365.com",
    "smtp-mail.outlook.com": "outlook.office365.com",
    "smtp.live.com": "outlook.office365.com",
    "smtp.mail.yahoo.com": "imap.mail.yahoo.com",
    "smtp.zoho.com": "imap.zoho.com",
    "smtp.fastmail.com": "imap.fastmail.com",
    "smtp.titan.email": "imap.titan.email",
    "smtpout.secureserver.net": "imap.secureserver.net",
}

OPT_OUT = re.compile(r"\b(unsubscribe|remove me|take me off|stop emailing|"
                     r"not interested|do not (?:email|contact))\b", re.I)
BOUNCE_SENDERS = ("mailer-daemon", "postmaster")


class ReplyCheckError(RuntimeError):
    pass


def imap_host_for(smtp_server: str, email_address: str = "") -> str:
    """Best guess at the IMAP server that goes with an SMTP server."""
    host = (smtp_server or "").strip().lower()
    if host in IMAP_HOSTS:
        return IMAP_HOSTS[host]
    if host.startswith("smtp."):
        return "imap." + host[5:]
    if not host and "@" in (email_address or ""):
        domain = email_address.rsplit("@", 1)[1].lower()
        if domain in ("gmail.com", "googlemail.com"):
            return "imap.gmail.com"
        if domain in ("icloud.com", "me.com", "mac.com"):
            return "imap.mail.me.com"
        if domain in ("outlook.com", "hotmail.com", "live.com"):
            return "outlook.office365.com"
        return f"imap.{domain}"
    return host


@dataclass
class CheckResult:
    replied: List[str] = field(default_factory=list)      # lead keys
    opted_out: List[str] = field(default_factory=list)
    bounced: List[str] = field(default_factory=list)
    checked: int = 0
    error: str = ""

    @property
    def changed(self) -> int:
        return len(self.replied) + len(self.opted_out) + len(self.bounced)


def _imap_date(when: datetime) -> str:
    return when.strftime("%d-%b-%Y")


def _decode(value: str) -> str:
    try:
        return str(make_header(decode_header(value or "")))
    except Exception:  # noqa: BLE001 - odd encodings
        return value or ""


def _text_of(raw: bytes) -> str:
    message = email.message_from_bytes(raw)
    parts = []
    for part in message.walk() if message.is_multipart() else [message]:
        if part.get_content_type() in ("text/plain", "message/delivery-status",
                                       "text/rfc822-headers"):
            try:
                parts.append(part.get_payload(decode=True).decode(
                    part.get_content_charset() or "utf-8", "replace"))
            except Exception:  # noqa: BLE001
                continue
    return _decode(message.get("Subject", "")) + "\n" + "\n".join(parts)


class ReplyChecker:
    def __init__(self, host: str, username: str, password: str, *, port: int = 993,
                 connect: Optional[Callable[..., imaplib.IMAP4]] = None) -> None:
        self.host = host
        self.username = username
        self.password = password
        self.port = port
        self._connect = connect or (lambda h, p: imaplib.IMAP4_SSL(h, p, timeout=30))

    def _open(self):
        if not self.host or not self.username or not self.password:
            raise ReplyCheckError(
                "Checking replies needs your inbox's IMAP server, username and "
                "app password (Settings → Follow-ups & Replies).")
        try:
            imap = self._connect(self.host, self.port)
            imap.login(self.username, self.password)
            # Read-only: nothing is marked as seen.
            status, _ = imap.select("INBOX", readonly=True)
            if status != "OK":
                raise ReplyCheckError("The inbox could not be opened.")
            return imap
        except imaplib.IMAP4.error as exc:
            raise ReplyCheckError(
                f"The mail server refused the login ({exc}). Use the same app "
                "password you send with.") from exc
        except OSError as exc:
            raise ReplyCheckError(f"Could not reach {self.host}: {exc}") from exc

    @staticmethod
    def _search(imap, *criteria: str) -> List[bytes]:
        status, data = imap.search(None, *criteria)
        if status != "OK" or not data or not data[0]:
            return []
        return data[0].split()

    @staticmethod
    def _fetch(imap, number: bytes) -> bytes:
        status, data = imap.fetch(number, "(BODY.PEEK[])")
        if status != "OK":
            return b""
        for item in data:
            if isinstance(item, tuple) and len(item) >= 2:
                return item[1]
        return b""

    def check(self, db: LeadDB, *, progress: Callable[[str], None] = lambda _m: None
              ) -> CheckResult:
        """Look for replies from every emailed lead that is still waiting."""
        result = CheckResult()
        waiting = db.leads(statuses=["emailed"])
        targets: Dict[str, Tuple[str, datetime]] = {}
        for lead in waiting:
            messages = db.messages_for(lead["key"])
            if not messages:
                continue
            address = normalise_email(messages[0]["to_email"])
            since = datetime.fromisoformat(messages[0]["sent_at"])
            targets[lead["key"]] = (address, since)
        if not targets:
            return result

        imap = self._open()
        try:
            earliest = min(since for _a, since in targets.values())
            for key, (address, since) in targets.items():
                result.checked += 1
                numbers = self._search(imap, "FROM", f'"{address}"',
                                       "SINCE", _imap_date(since))
                if not numbers:
                    continue
                text = _text_of(self._fetch(imap, numbers[-1]))
                if OPT_OUT.search(text):
                    db.set_status(key, "do_not_contact",
                                  note=f"{datetime.now():%Y-%m-%d} asked to be removed")
                    result.opted_out.append(key)
                    progress(f"↩ {address} asked to be removed — no more emails.")
                else:
                    db.set_status(key, "replied",
                                  note=f"{datetime.now():%Y-%m-%d} replied")
                    result.replied.append(key)
                    progress(f"↩ {address} replied — follow-ups stopped.")

            by_address = {address: key for key, (address, _s) in targets.items()}
            for sender in BOUNCE_SENDERS:
                for number in self._search(imap, "FROM", sender, "SINCE",
                                           _imap_date(earliest)):
                    text = _text_of(self._fetch(imap, number)).lower()
                    for address, key in by_address.items():
                        if key in result.bounced or key in result.replied:
                            continue
                        if address in text:
                            db.set_status(key, "bounced",
                                          note=f"{datetime.now():%Y-%m-%d} bounced")
                            result.bounced.append(key)
                            progress(f"⚠ {address} bounced — marked as bad address.")
        finally:
            try:
                imap.logout()
            except Exception:  # noqa: BLE001
                pass
        return result
