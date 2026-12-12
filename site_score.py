"""Score a business's website from 0 to 100 and explain the score in plain words.

Each check is something a business owner understands and a customer notices:
does it load quickly, does it work on a phone, does Chrome call it "Not
secure", can Google tell what it is, is the copyright from this decade. The
score is the sum of the points earned, so it is easy to defend on a call::

    result = score_website("https://example-roofing.com")
    result.score       # 47
    result.grade       # "Weak"
    result.checks      # [Check("Secure (HTTPS)", passed=False, points=0, of=15, …), …]

A business with no website scores 0 and gets a single "No website" check.

Speed comes from Google PageSpeed Insights when it answers (it is free; a
``PAGESPEED_API_KEY`` in the app's .env makes it reliable); otherwise from how
long the page itself took to download.

:func:`audit_html` turns a result into the one-page report the email links to,
and :func:`audit_payload` is the same data as JSON for the hosted report page
(``vercel/api/audit.js``).
"""

from __future__ import annotations

import html as html_lib
import re
from dataclasses import asdict, dataclass, field
from datetime import date
from typing import Callable, List, Optional

GRADES = ((80, "Strong"), (60, "Fair"), (40, "Weak"), (0, "Poor"))
#: Below this a site is flagged as weak in the app.
WEAK_BELOW = 60

_OUTDATED_BUILDERS = ("GoDaddy Website Builder", "Weebly", "Wix", "Squarespace")


@dataclass
class Check:
    name: str
    passed: bool
    points: int
    of: int
    detail: str = ""
    #: What it costs the business, in one sentence an owner relates to.
    why: str = ""


@dataclass
class SiteScore:
    url: str
    score: int
    reachable: bool
    checks: List[Check] = field(default_factory=list)
    platform: str = ""
    speed_source: str = ""

    @property
    def grade(self) -> str:
        for floor, label in GRADES:
            if self.score >= floor:
                return label
        return "Poor"

    @property
    def weak(self) -> bool:
        return self.score < WEAK_BELOW

    @property
    def failed(self) -> List[Check]:
        return [c for c in self.checks if not c.passed]

    def summary(self, limit: int = 3) -> str:
        """The biggest problems, for a table tooltip or an email line."""
        worst = sorted(self.failed, key=lambda c: c.of - c.points, reverse=True)
        return "; ".join(c.name for c in worst[:limit])

    def to_dict(self) -> dict:
        data = asdict(self)
        data["grade"] = self.grade
        return data


def no_website(name: str = "") -> SiteScore:
    return SiteScore(url="", score=0, reachable=False, checks=[Check(
        "Has a website", False, 0, 100,
        detail=f"No website found for {name}." if name else "No website found.",
        why="Most customers look a business up before they call. Without a site "
            "they find a competitor instead.")])


def _speed_points(pagespeed: Optional[int], elapsed_ms: int) -> tuple[int, str, str]:
    if pagespeed is not None:
        points = round(25 * pagespeed / 100)
        return points, f"Google PageSpeed (mobile): {pagespeed}/100", "pagespeed"
    if elapsed_ms <= 800:
        points = 25
    elif elapsed_ms <= 1500:
        points = 20
    elif elapsed_ms <= 3000:
        points = 12
    elif elapsed_ms <= 6000:
        points = 6
    else:
        points = 0
    return points, f"Page downloaded in {elapsed_ms / 1000:.1f}s", "download"


def score_page(page, *, pagespeed: Optional[int] = None,
               today: Optional[date] = None) -> SiteScore:
    """Score a fetched page (a :class:`salescall.intel.fetch.PageData`)."""
    from bs4 import BeautifulSoup

    url = page.final_url or page.url
    if not page.reachable or (page.status and page.status >= 400):
        detail = page.error or f"The server answered {page.status}."
        return SiteScore(url=url, score=5, reachable=False, checks=[Check(
            "Website loads", False, 0, 100, detail=detail,
            why="Anyone who clicks through from Google sees an error page.")])

    soup = BeautifulSoup(page.html or "", "lxml")
    text = soup.get_text(" ", strip=True)
    lowered_html = (page.html or "").lower()
    checks: List[Check] = []

    # Speed (25)
    points, detail, source = _speed_points(pagespeed, page.elapsed_ms)
    checks.append(Check("Loads quickly", points >= 18, points, 25, detail,
                        "Over half of phone visitors leave a page that takes more "
                        "than three seconds."))

    # Works on a phone (15)
    viewport = soup.find("meta", attrs={"name": re.compile("^viewport$", re.I)})
    checks.append(Check("Works on phones", bool(viewport), 15 if viewport else 0, 15,
                        "Has a mobile layout." if viewport else
                        "No mobile layout — phones get a shrunken desktop page.",
                        "Most local searches happen on a phone."))

    # HTTPS (15)
    checks.append(Check("Secure (HTTPS)", page.https, 15 if page.https else 0, 15,
                        "Served over HTTPS." if page.https else
                        "Chrome labels the site “Not secure”.",
                        "A “Not secure” warning scares off customers before they read "
                        "a word."))

    # Google basics: title, description, heading (15)
    title = (soup.title.string or "").strip() if soup.title and soup.title.string else ""
    desc_tag = soup.find("meta", attrs={"name": re.compile("^description$", re.I)})
    desc = (desc_tag.get("content") or "").strip() if desc_tag else ""
    h1 = soup.find("h1")
    seo_points = (5 if 10 <= len(title) <= 70 else 2 if title else 0) \
        + (5 if desc else 0) + (5 if h1 and h1.get_text(strip=True) else 0)
    missing = [label for label, ok in (("page title", bool(title)),
                                       ("Google description", bool(desc)),
                                       ("main heading", bool(h1)))
               if not ok]
    checks.append(Check("Set up for Google", seo_points >= 12, seo_points, 15,
                        "Missing: " + ", ".join(missing) if missing
                        else "Title, description and heading are in place.",
                        "Google shows these in search results; without them the "
                        "listing looks blank next to competitors."))

    # Easy to contact (10)
    has_tel = bool(soup.select('a[href^="tel:"]'))
    has_phone_text = bool(re.search(r"\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}", text))
    has_form = bool(soup.find("form"))
    contact_points = (5 if has_tel else 3 if has_phone_text else 0) + (5 if has_form else 0)
    checks.append(Check("Easy to contact", contact_points >= 8, contact_points, 10,
                        ", ".join(bit for bit, ok in (
                            ("tap-to-call number", has_tel),
                            ("phone number shown", has_phone_text and not has_tel),
                            ("contact form", has_form)) if ok) or
                        "No tap-to-call number or contact form found.",
                        "Every extra step between interest and a phone call loses "
                        "customers."))

    # Kept up to date (10)
    year = (today or date.today()).year
    years = [int(y) for y in re.findall(r"(?:©|&copy;|copyright)\s*(?:\d{4}\s*[-–]\s*)?(\d{4})",
                                        page.html or "", flags=re.I)]
    newest = max(years) if years else None
    fresh = newest is not None and newest >= year - 1
    checks.append(Check("Kept up to date", fresh, 10 if fresh else (4 if newest is None else 0),
                        10,
                        f"Copyright {newest}." if newest else "No copyright year found.",
                        "An old date tells visitors nobody is minding the shop."))

    # Platform (10)
    platform = ""
    try:
        from salescall.intel.techstack import detect_stack

        stack, _findings = detect_stack(page)
        platform = ", ".join(stack)
    except Exception:  # noqa: BLE001 - fingerprinting is a nice-to-have
        stack = ()
    outdated = [p for p in stack if p in _OUTDATED_BUILDERS]
    if "jquery" in lowered_html and "jquery-1." in lowered_html:
        outdated.append("jQuery 1.x")
    checks.append(Check("Modern build", not outdated, 0 if outdated else 10, 10,
                        f"Built with {', '.join(outdated)}." if outdated else
                        (f"Built with {platform}." if platform else "No dated builder found."),
                        "Website builders cap speed and search ranking, and the "
                        "monthly fee never stops."))

    total = sum(c.points for c in checks)
    return SiteScore(url=url, score=max(0, min(100, total)), reachable=True,
                     checks=checks, platform=platform, speed_source=source)


def score_website(url: str, *, use_pagespeed: bool = True,
                  fetch: Optional[Callable] = None,
                  pagespeed: Optional[Callable] = None) -> SiteScore:
    """Fetch ``url`` and score it. Never raises for network trouble."""
    if not (url or "").strip():
        return no_website()
    if fetch is None:
        from salescall.intel.fetch import fetch_page as fetch
    page = fetch(url)
    speed = None
    if use_pagespeed and page.reachable:
        if pagespeed is None:
            from salescall.intel.pagespeed import run_pagespeed as pagespeed
        try:
            speed = pagespeed(page.final_url or url, "mobile").performance
        except Exception:  # noqa: BLE001 - fall back to download time
            speed = None
    return score_page(page, pagespeed=speed)


def score_business(business, **kwargs) -> SiteScore:
    from lead_score import has_real_website

    if not has_real_website(business.website):
        return no_website(business.name)
    return score_website(business.website, **kwargs)


# -- the report ---------------------------------------------------------------
def audit_payload(business, result: SiteScore, *, sender_name: str = "",
                  sender_email: str = "") -> dict:
    """What the hosted report page shows (kept free of the owner's email)."""
    return {
        "business": business.name,
        "category": business.category,
        "website": result.url or business.website,
        "score": result.score,
        "grade": result.grade,
        "checks": [asdict(c) for c in result.checks],
        "sender_name": sender_name,
        "sender_email": sender_email,
        "generated": date.today().isoformat(),
    }


def audit_html(payload: dict) -> str:
    """A self-contained one-page report — the same layout the hosted page uses."""
    esc = html_lib.escape
    score = int(payload.get("score", 0))
    colour = "#16a34a" if score >= 80 else "#ca8a04" if score >= 60 else "#dc2626"
    rows = []
    for check in payload.get("checks", []):
        mark = "✓" if check.get("passed") else "✗"
        tint = "#16a34a" if check.get("passed") else "#dc2626"
        rows.append(
            f'<tr><td style="color:{tint};font-weight:700;width:28px">{mark}</td>'
            f'<td><strong>{esc(check.get("name", ""))}</strong>'
            f'<div class="d">{esc(check.get("detail", ""))}</div>'
            + (f'<div class="w">{esc(check.get("why", ""))}</div>'
               if not check.get("passed") and check.get("why") else "")
            + f'</td><td class="p">{int(check.get("points", 0))}/{int(check.get("of", 0))}</td></tr>')
    contact = ""
    if payload.get("sender_email"):
        contact = (f'<p class="cta">Questions? Reply to the email, or write to '
                   f'<a href="mailto:{esc(payload["sender_email"])}">'
                   f'{esc(payload.get("sender_name") or payload["sender_email"])}</a>.</p>')
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex"><title>Website check — {esc(payload.get("business", ""))}</title>
<style>body{{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;max-width:40rem;
margin:6vh auto;padding:0 1rem;color:#1f2937;line-height:1.5}}h1{{font-size:1.5rem;margin:0}}
.sub{{color:#6b7280;margin:.25rem 0 1.5rem}}.score{{display:flex;align-items:center;gap:1rem;
margin-bottom:1.5rem}}.ring{{width:96px;height:96px;border-radius:50%;border:8px solid {colour};
display:flex;align-items:center;justify-content:center;font-size:1.8rem;font-weight:800;color:{colour}}}
table{{width:100%;border-collapse:collapse}}td{{padding:.7rem .4rem;border-top:1px solid #e5e7eb;
vertical-align:top}}.d{{color:#4b5563;font-size:.92rem}}.w{{color:#9a3412;font-size:.88rem;margin-top:.2rem}}
.p{{text-align:right;color:#6b7280;white-space:nowrap}}.cta{{margin-top:1.5rem;padding:1rem;
background:#f3f4f6;border-radius:10px}}</style></head><body>
<h1>Website check for {esc(payload.get("business", ""))}</h1>
<p class="sub">{esc(payload.get("website", "") or "No website found")} · {esc(payload.get("generated", ""))}</p>
<div class="score"><div class="ring">{score}</div><div><strong>{esc(payload.get("grade", ""))}</strong>
<div class="d">out of 100, from {len(payload.get("checks", []))} checks customers notice</div></div></div>
<table>{''.join(rows)}</table>{contact}</body></html>"""
