"""Open and click tracking, and the hosted website-audit report.

This rides on the small Vercel site in ``vercel/`` that already handles
unsubscribes — same address, same signing secret, same Blob store, so there is
nothing new to sign up for. Each email gets a random token:

* a 1×1 image ``/api/track?e=open&m=<token>&s=<sig>`` records an open
* every link is sent through ``/api/track?e=click&m=<token>&u=<url>&k=<sig>``,
  which records the click and forwards to the real page
* the audit report lives at ``/api/audit?a=<id>&m=<token>&s=<sig>``; opening it
  records an ``audit`` view — the strongest buying signal there is

Each event is stored as an empty file named ``events/<token>/<kind>/<time>…``
in the Blob store, and :meth:`Tracker.read_events` counts them. Signatures stop
anyone from forging events or turning the click link into an open redirect.

Opens are a rough signal: Apple Mail and some corporate filters load images
for every message, so a click or an audit view means far more.
"""

from __future__ import annotations

import json
import os
import re
import secrets
from datetime import datetime
from typing import Dict, Iterable, Optional
from urllib.parse import quote

from image_host import BlobStore, ImageHostError
from opt_outs import SECRET_ENV, URL_ENV, sign

EVENT_PREFIX = "events/"
AUDIT_PREFIX = "audits/"
KINDS = ("open", "click", "audit")

_HREF = re.compile(r'(<a\b[^>]*?\bhref\s*=\s*)(["\'])(https?://[^"\']+)\2', re.I)


class TrackingError(RuntimeError):
    pass


def new_token() -> str:
    """A random id for one sent email (also used in event file names)."""
    return secrets.token_hex(8)


def event_signature(secret: str, kind: str, token: str, extra: str = "") -> str:
    return sign(secret, f"{kind}:{token}:{extra}")


class Tracker:
    def __init__(self, url: str = "", secret: str = "", token: str = "",
                 timeout: float = 30) -> None:
        self.url = (url or os.environ.get(URL_ENV, "")).strip().rstrip("/")
        self.secret = (secret or os.environ.get(SECRET_ENV, "")).strip()
        self.store = BlobStore(token, timeout=timeout)

    def configured(self) -> bool:
        return bool(self.url.startswith("https://") and self.secret)

    def can_read(self) -> bool:
        return self.configured() and self.store.configured()

    # -- links ----------------------------------------------------------------
    def pixel_url(self, token: str) -> str:
        sig = event_signature(self.secret, "open", token)
        return f"{self.url}/api/track?e=open&m={token}&s={sig}"

    def click_url(self, token: str, target: str) -> str:
        sig = event_signature(self.secret, "click", token, target)
        return (f"{self.url}/api/track?e=click&m={token}"
                f"&u={quote(target, safe='')}&k={sig}")

    def audit_url(self, audit_id: str, token: str = "") -> str:
        sig = event_signature(self.secret, "audit", token, audit_id)
        return f"{self.url}/api/audit?a={audit_id}&m={token}&s={sig}"

    def instrument(self, html: str, token: str, *, skip: Iterable[str] = ()) -> str:
        """Route the email's links through the tracker and add the open pixel.

        Unsubscribe links (and anything in ``skip``) are left alone: an
        unsubscribe must never depend on the tracker, and the List-Unsubscribe
        header has to match the footer.
        """
        if not self.configured() or not token:
            return html
        skipped = {s for s in skip if s}

        def rewrite(match: re.Match) -> str:
            target = match.group(3).replace("&amp;", "&")
            if (target in skipped or "/api/unsubscribe" in target
                    or "/api/audit" in target or target.startswith(self.url + "/api/track")):
                return match.group(0)
            new = self.click_url(token, target).replace("&", "&amp;")
            return f"{match.group(1)}{match.group(2)}{new}{match.group(2)}"

        html = _HREF.sub(rewrite, html)
        pixel = (f'<img src="{self.pixel_url(token).replace("&", "&amp;")}" width="1" '
                 'height="1" alt="" style="display:block;border:0;width:1px;height:1px;'
                 'opacity:0" />')
        if re.search(r"</body>", html, re.I):
            return re.sub(r"</body>", pixel + "</body>", html, count=1, flags=re.I)
        return html + pixel

    # -- audits ---------------------------------------------------------------
    def upload_audit(self, audit_id: str, payload: dict) -> None:
        if not self.store.configured():
            raise TrackingError(
                "Hosting the audit report needs your Vercel Blob token "
                "(Settings → Image Hosting).")
        try:
            self.store.put(f"{AUDIT_PREFIX}{audit_id}.json",
                           json.dumps(payload).encode("utf-8"), "application/json",
                           cache_seconds=60)
        except ImageHostError as exc:
            raise TrackingError(str(exc)) from exc

    # -- events ---------------------------------------------------------------
    def read_events(self, tokens: Optional[Iterable[str]] = None) -> Dict[str, Dict]:
        """Count opens, clicks and audit views per email token."""
        if not self.store.configured():
            raise TrackingError("Reading opens and clicks needs your Vercel Blob token.")
        wanted = set(tokens) if tokens is not None else None
        counts: Dict[str, Dict] = {}
        try:
            names = list(self.store.list_pathnames(EVENT_PREFIX))
        except ImageHostError as exc:
            raise TrackingError(str(exc)) from exc
        for name in names:
            parsed = parse_event(name)
            if parsed is None:
                continue
            token, kind, when = parsed
            if wanted is not None and token not in wanted:
                continue
            entry = counts.setdefault(token, {"open": 0, "click": 0, "audit": 0,
                                              "first_open": "", "first_click": ""})
            entry[kind] += 1
            stamp_key = "first_open" if kind == "open" else "first_click"
            if kind in ("open", "click") and when and (
                    not entry[stamp_key] or when < entry[stamp_key]):
                entry[stamp_key] = when
        return counts


def parse_event(pathname: str):
    """``events/<token>/<kind>/<ms>-<rand>.json`` → (token, kind, iso time)."""
    parts = pathname.split("/")
    if len(parts) != 4 or parts[0] + "/" != EVENT_PREFIX or parts[2] not in KINDS:
        return None
    if not re.fullmatch(r"[0-9a-f]{8,64}", parts[1]):
        return None
    when = ""
    stamp = parts[3].split("-", 1)[0]
    if stamp.isdigit():
        when = datetime.fromtimestamp(int(stamp) / 1000).replace(microsecond=0).isoformat()
    return parts[1], parts[2], when
