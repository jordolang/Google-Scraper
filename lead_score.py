"""How good a prospect a business is, from 0 to 100.

The app exists to find businesses that need a website and can afford one, so
the score rewards exactly that:

* no website at all (or a weak one, when it has been scored)
* plenty of Google reviews — a busy business with money to spend
* a good rating — proud of its reputation, and easy to compliment
* a way to reach the owner (an email, a phone, a name)

``lead_score(business)`` returns the number; ``explain(business)`` returns the
reasons, which the app shows as a tooltip so the ranking never feels arbitrary.
"""

from __future__ import annotations

import math
import re
from typing import List, Optional, Tuple


def _number(value) -> float:
    try:
        return float(re.sub(r"[^\d.]", "", str(value or "")) or 0)
    except ValueError:
        return 0.0


def has_real_website(website: str) -> bool:
    """A site of its own — not a Facebook page or a directory listing."""
    text = (website or "").strip().lower()
    if not text or "." not in text:
        return False
    for host in ("facebook.com", "instagram.com", "yelp.com", "google.com",
                 "business.site", "yellowpages.com", "linktr.ee", "nextdoor.com"):
        if host in text:
            return False
    return True


def breakdown(business, site_score: Optional[int] = None) -> List[Tuple[str, int]]:
    """(reason, points) pairs that add up to the score."""
    parts: List[Tuple[str, int]] = []
    if not has_real_website(business.website):
        parts.append(("No website of its own", 40))
    elif site_score is not None:
        if site_score < 40:
            parts.append((f"Weak website ({site_score}/100)", 32))
        elif site_score < 60:
            parts.append((f"Mediocre website ({site_score}/100)", 22))
        elif site_score < 80:
            parts.append((f"Decent website ({site_score}/100)", 10))
        else:
            parts.append((f"Strong website ({site_score}/100)", 0))
    else:
        parts.append(("Has a website (not scored yet)", 12))

    reviews = _number(business.reviews_count)
    if reviews:
        # 10 reviews ≈ 10 points, 100 ≈ 20, 1,000+ = 25.
        points = int(min(25, round(math.log10(reviews + 1) * 8.5)))
        parts.append((f"{int(reviews):,} Google reviews", points))

    rating = _number(business.rating)
    if rating >= 4.5:
        parts.append((f"{rating:g}★ rating", 12))
    elif rating >= 4.0:
        parts.append((f"{rating:g}★ rating", 8))
    elif rating >= 3.0:
        parts.append((f"{rating:g}★ rating", 3))

    if getattr(business, "has_email", False):
        parts.append(("Email found", 15))
    if getattr(business, "phones", None) or getattr(business, "phone", ""):
        parts.append(("Phone found", 4))
    if getattr(business, "contact_names", None):
        parts.append(("Owner/contact name found", 4))
    return parts


def lead_score(business, site_score: Optional[int] = None) -> int:
    return max(0, min(100, sum(points for _reason, points in breakdown(business, site_score))))


def explain(business, site_score: Optional[int] = None) -> str:
    lines = [f"+{points}  {reason}" for reason, points in breakdown(business, site_score)
             if points]
    return "\n".join(lines) or "Nothing stands out yet."


def grade(score: Optional[int]) -> str:
    """A one-word label for a lead score."""
    if score is None:
        return ""
    if score >= 70:
        return "Hot"
    if score >= 45:
        return "Warm"
    return "Cool"
