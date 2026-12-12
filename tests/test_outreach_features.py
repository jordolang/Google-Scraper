"""Lead database, follow-ups, reply checks, scores, tracking and send limits."""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

import followups
import lead_score
import send_schedule
import site_score
import tracking
from lead_db import LeadDB, lead_key
from outreach import Outreach, audit_id_for
from reply_checker import ReplyChecker, imap_host_for
from salescall.intel.fetch import PageData
from tui.models import Business, EmailMessage


def biz(name="Acme Roofing", email="owner@acme.com", website="", reviews="120",
        rating="4.7", **extra):
    return Business(name=name, address=f"1 Main St, Columbus, OH", category="Roofer",
                    website=website, reviews_count=reviews, rating=rating,
                    emails=[email] if email else [], phone="(614) 555-0100", **extra)


@pytest.fixture
def db(tmp_path):
    database = LeadDB(tmp_path / "leads.sqlite3")
    yield database
    database.close()


# -- lead database -------------------------------------------------------------
def test_lead_db_remembers_businesses_and_first_emails(db):
    b = biz()
    key = db.upsert_business(b, industry="Roofing")
    assert db.get(key)["status"] == "new"
    assert not db.already_emailed("owner@acme.com")

    db.record_sent(b, to_email="Owner@Acme.com", subject="Hi", token="aa11",
                   message_id="<1@x>")
    assert db.get(key)["status"] == "emailed"
    assert db.already_emailed("owner@acme.com")

    # A later search finding the same business never resets its status.
    db.upsert_business(b, industry="Roofing")
    assert db.get(key)["status"] == "emailed"
    assert db.business(key).name == "Acme Roofing"


def test_status_changes_and_blocking(db):
    b = biz()
    key = db.upsert_business(b)
    db.set_status(key, "do_not_contact", note="asked")
    assert db.blocked("owner@acme.com")
    assert "asked" in db.get(key)["notes"]
    with pytest.raises(ValueError):
        db.set_status(key, "nope")


def test_daily_counts_and_tracking_rollup(db):
    now = datetime(2026, 12, 14, 10)
    db.record_sent(biz(), to_email="owner@acme.com", subject="Hi", token="aa11", now=now)
    db.record_sent(biz("Bolt", "b@bolt.com"), to_email="b@bolt.com", subject="Hi",
                   token="bb22", now=now)
    assert db.sent_on(now) == 2
    assert db.sent_on(now + timedelta(days=1)) == 0
    assert db.apply_tracking({"aa11": {"open": 3, "click": 1, "audit": 1}}) == 1
    counts = db.counts()
    assert counts["emailed"] == 2 and counts["opened"] == 1 and counts["clicked"] == 1


# -- follow-ups ----------------------------------------------------------------
def test_followups_are_due_in_order_and_stop_on_reply(db):
    sent = datetime(2026, 12, 1, 9)
    b = biz()
    key = db.record_sent(b, to_email="owner@acme.com", subject="Your site", token="aa11",
                         message_id="<first@x>", now=sent)
    assert followups.due_followups(db, now=sent + timedelta(days=2)) == []

    due = followups.due_followups(db, now=sent + timedelta(days=3, hours=1))
    assert [(d.step, d.message_id) for d in due] == [(1, "<first@x>")]

    db.record_sent(b, to_email="owner@acme.com", subject="Re: Your site", token="aa12",
                   step=1, now=sent + timedelta(days=3))
    due = followups.due_followups(db, now=sent + timedelta(days=8))
    assert [d.step for d in due] == [2]

    db.set_status(key, "replied")
    assert followups.due_followups(db, now=sent + timedelta(days=8)) == []


def test_followup_message_threads_under_the_first_email(db):
    sent = datetime(2026, 12, 1, 9)
    b = biz(contact_names=["Dana Smith"])
    db.record_sent(b, to_email="owner@acme.com", subject="Your site", token="aa11",
                   message_id="<first@x>", now=sent)
    outreach = Outreach(db, {"from_email": "me@jlang.dev", "sender_name": "Jordan",
                             "sender_address": "1 Elm St"})
    due = followups.due_followups(db, now=sent + timedelta(days=4))[0]
    message = outreach.build_followup(due, unsubscribe_url="https://u.example/x")
    assert message.subject == "Re: Your site"
    assert message.in_reply_to == "<first@x>" and message.step == 1
    assert "Hi Dana" in message.html and "Jordan" in message.html
    assert "Unsubscribe" in message.html and message.message_id.endswith("@jlang.dev>")


def test_render_leaves_unknown_fields_alone():
    assert followups.render("Hi {first_name} {oops}", {"first_name": "Al"}) == "Hi Al {oops}"


# -- skip rules ----------------------------------------------------------------
def test_outreach_skips_people_already_emailed_or_blocked(db):
    outreach = Outreach(db, {"from_email": "me@jlang.dev"})
    b = biz()
    message = EmailMessage(business=b, to_email="owner@acme.com", subject="Hi", html="")
    assert outreach.skip_reason(message) == ""
    outreach.record([outreach.prepare(message)])
    again = EmailMessage(business=b, to_email="owner@acme.com", subject="Hi", html="")
    assert "already emailed" in outreach.skip_reason(again)

    other = EmailMessage(business=biz("Bolt", "x@bolt.com"), to_email="x@bolt.com",
                         subject="Hi", html="")
    db.set_status(db.upsert_business(other.business), "do_not_contact")
    assert "do-not-contact" in outreach.skip_reason(other)


def test_pipeline_honours_skip_hook_and_records_delivery(db, tmp_path):
    from tui.pipeline import DemoPipeline

    pipeline = DemoPipeline(data_root=tmp_path / "data")
    outreach = Outreach(db, {"from_email": "me@jlang.dev"})
    outreach.attach(pipeline)
    b = biz()
    first = outreach.prepare(EmailMessage(business=b, to_email="owner@acme.com",
                                          subject="Hi", html="<html></html>"))
    stats = pipeline.send([first], password="", delay=0)
    assert stats["sent"] == 1 and db.already_emailed("owner@acme.com")
    again = outreach.prepare(EmailMessage(business=b, to_email="owner@acme.com",
                                          subject="Hi", html="<html></html>"))
    stats = pipeline.send([again], password="", delay=0)
    assert stats["sent"] == 0 and stats["skipped"] == 1


# -- reply checking ------------------------------------------------------------
class FakeImap:
    def __init__(self, mail):
        self.mail = mail  # [(from, raw bytes)]
        self.logged_in = None
        self.readonly = None

    def login(self, user, password):
        self.logged_in = (user, password)

    def select(self, box, readonly=False):
        self.readonly = readonly
        return "OK", [b"1"]

    def search(self, _charset, *criteria):
        who = criteria[1].strip('"').lower()
        hits = [str(i + 1).encode() for i, (sender, _raw) in enumerate(self.mail)
                if who in sender.lower()]
        return "OK", [b" ".join(hits)]

    def fetch(self, number, _what):
        return "OK", [(b"1", self.mail[int(number) - 1][1])]

    def logout(self):
        pass


def _raw(sender, subject, body):
    return (f"From: {sender}\r\nSubject: {subject}\r\n\r\n{body}").encode()


def test_reply_checker_marks_replies_opt_outs_and_bounces(db):
    for name, email in (("A", "a@x.com"), ("B", "b@x.com"), ("C", "c@x.com"), ("D", "d@x.com")):
        db.record_sent(biz(name, email), to_email=email, subject="Hi", token=name.lower() * 8)
    imap = FakeImap([
        ("a@x.com", _raw("a@x.com", "Re: Hi", "Sounds good, call me")),
        ("b@x.com", _raw("b@x.com", "Re: Hi", "Please remove me from your list")),
        ("MAILER-DAEMON@mx", _raw("MAILER-DAEMON@mx", "Undelivered", "550 c@x.com no such user")),
    ])
    checker = ReplyChecker("imap.test", "me", "pw", connect=lambda h, p: imap)
    result = checker.check(db)
    assert imap.readonly is True
    assert db.get(lead_key("A", biz().address))["status"] == "replied"
    assert db.get(lead_key("B", biz().address))["status"] == "do_not_contact"
    assert db.get(lead_key("C", biz().address))["status"] == "bounced"
    assert db.get(lead_key("D", biz().address))["status"] == "emailed"
    assert result.changed == 3 and result.checked == 4


def test_imap_host_guesses():
    assert imap_host_for("smtp.gmail.com") == "imap.gmail.com"
    assert imap_host_for("smtp.mail.me.com") == "imap.mail.me.com"
    assert imap_host_for("smtp.example.org") == "imap.example.org"
    assert imap_host_for("", "me@outlook.com") == "outlook.office365.com"


# -- scores --------------------------------------------------------------------
def page(html, *, https=True, ms=600, reachable=True, status=200):
    return PageData(url="https://acme.com", final_url="https://acme.com",
                    reachable=reachable, status=status, https=https, html=html,
                    elapsed_ms=ms)


GOOD = """<html><head><title>Acme Roofing | Columbus Roofers</title>
<meta name="viewport" content="width=device-width"><meta name="description" content="x">
</head><body><h1>Acme</h1><a href="tel:6145550100">Call</a><form></form>
<footer>© 2026 Acme</footer></body></html>"""


def test_site_score_rewards_a_healthy_site_and_explains_a_weak_one():
    strong = site_score.score_page(page(GOOD), today=date(2026, 12, 12))
    assert strong.score >= 90 and strong.grade == "Strong" and not strong.weak

    weak = site_score.score_page(
        page("<html><body>Welcome © 2014 wixstatic.com</body></html>", https=False, ms=7000),
        today=date(2026, 12, 12))
    assert weak.score < 40 and weak.weak
    failed = {c.name for c in weak.failed}
    assert {"Works on phones", "Secure (HTTPS)", "Loads quickly", "Modern build"} <= failed
    assert "Works on phones" in weak.summary(5)

    down = site_score.score_page(page("", reachable=False))
    assert down.score == 5 and not down.reachable
    assert site_score.score_business(biz(website="")).score == 0


def test_site_score_uses_pagespeed_when_available():
    result = site_score.score_website(
        "acme.com", fetch=lambda _u: page(GOOD),
        pagespeed=lambda _u, _s: type("R", (), {"performance": 20})())
    speed = next(c for c in result.checks if c.name == "Loads quickly")
    assert speed.points == 5 and result.speed_source == "pagespeed"


def test_audit_report_is_escaped():
    result = site_score.score_page(page(GOOD), today=date(2026, 12, 12))
    html = site_score.audit_html(site_score.audit_payload(biz(name="A <b>"), result))
    assert "A &lt;b&gt;" in html and "out of 100" in html


def test_lead_score_prefers_no_site_busy_reachable_businesses():
    hot = biz(website="", reviews="300", rating="4.8")
    cold = biz(website="https://acme.com", reviews="2", rating="3.1", email="")
    assert lead_score.lead_score(hot) >= 80
    assert lead_score.lead_score(cold, site_score=90) < 30
    assert lead_score.lead_score(cold, site_score=20) > lead_score.lead_score(cold, site_score=90)
    assert "No website" in lead_score.explain(hot)
    assert not lead_score.has_real_website("https://facebook.com/acme")
    assert lead_score.grade(85) == "Hot"


# -- tracking ------------------------------------------------------------------
def test_tracker_rewrites_links_but_not_unsubscribe():
    tracker = tracking.Tracker(url="https://t.example", secret="k1", token="x")
    html = ('<html><body><a href="https://acme.com/a?b=1&amp;c=2">site</a>'
            '<a href="https://t.example/api/unsubscribe?h=1">unsub</a>'
            '<a href="mailto:me@x.com">mail</a></body></html>')
    out = tracker.instrument(html, "abcdef0123456789")
    assert "api/track?e=click&amp;m=abcdef0123456789" in out
    assert "u=https%3A%2F%2Facme.com%2Fa%3Fb%3D1%26c%3D2" in out
    assert 'href="https://t.example/api/unsubscribe?h=1"' in out
    assert 'href="mailto:me@x.com"' in out
    assert "api/track?e=open" in out and out.index("api/track?e=open") < out.index("</body>")
    # Same signature the Vercel function checks (vercel/test/track.test.js).
    assert tracking.event_signature("k1", "open", "abcdef0123456789") == \
        "c4b1c2a83239eb304a0799ce7c0ad05c"


def test_tracker_counts_events():
    class Store:
        def configured(self):
            return True

        def list_pathnames(self, prefix):
            return iter([
                "events/aa11aa11/open/1765530000000-abc.json",
                "events/aa11aa11/open/1765531000000-abd.json",
                "events/aa11aa11/click/1765532000000-abe.json",
                "events/bb22bb22/audit/1765533000000-abf.json",
                "events/zz/open/1-x.json",
            ])

    tracker = tracking.Tracker(url="https://t.example", secret="k1")
    tracker.store = Store()
    counts = tracker.read_events()
    assert counts["aa11aa11"]["open"] == 2 and counts["aa11aa11"]["click"] == 1
    assert counts["aa11aa11"]["first_open"].startswith("2025-12-")
    assert counts["bb22bb22"]["audit"] == 1 and "zz" not in counts


def test_audit_link_for_published_report(db):
    class Store:
        uploaded = {}

        def configured(self):
            return True

        def put(self, path, data, content_type, cache_seconds=0):
            self.uploaded[path] = data
            return "https://blob/" + path

    tracker = tracking.Tracker(url="https://t.example", secret="k1")
    tracker.store = Store()
    outreach = Outreach(db, {"from_email": "me@x.com"}, tracker)
    b = biz(website="https://acme.com")
    result = site_score.score_page(page(GOOD))
    audit_id = outreach.publish_audit(b, result)
    assert audit_id == audit_id_for(lead_key(b.name, b.address))
    assert f"audits/{audit_id}.json" in Store.uploaded
    link = outreach.audit_link(b, "abcdef0123456789")
    assert link.startswith(f"https://t.example/api/audit?a={audit_id}&m=abcdef0123456789&s=")


# -- send schedule -------------------------------------------------------------
def test_warmup_grows_weekly_up_to_the_daily_limit():
    plan = send_schedule.SendPlan(daily_limit=50, warmup=True, warmup_start=15,
                                  warmup_step=10)
    first = datetime(2026, 12, 1, 9)
    assert plan.cap_for(first, None) == 15
    assert plan.cap_for(first + timedelta(days=8), first) == 25
    assert plan.cap_for(first + timedelta(days=60), first) == 50
    plan.warmup = False
    assert plan.cap_for(first, first) == 50


def test_sending_window_and_allowance():
    plan = send_schedule.SendPlan(daily_limit=20, warmup=False, window_start=9,
                                  window_end=17, weekdays=(0, 1, 2, 3, 4))
    monday_10 = datetime(2026, 12, 14, 10)
    assert plan.in_window(monday_10)
    assert not plan.in_window(monday_10.replace(hour=18))
    assert not plan.in_window(datetime(2026, 12, 12, 10))  # Saturday
    assert plan.allowance(monday_10, sent_today=15) == 5
    assert plan.allowance(monday_10.replace(hour=20), sent_today=0) == 0
    assert plan.allowance(monday_10.replace(hour=20), sent_today=0, ignore_window=True) == 20
    assert plan.next_window(datetime(2026, 12, 12, 10)) == datetime(2026, 12, 14, 9)
    plan2 = send_schedule.SendPlan.from_settings({"daily_limit": 30, "send_days": "0,2"})
    assert plan2.weekdays == (0, 2) and plan2.daily_limit == 30


# -- email copy ----------------------------------------------------------------
def test_email_quotes_the_site_score_and_links_the_report():
    from generate_emails import EmailGenerator

    generator = EmailGenerator(output_dir="generated_emails", from_email="me@x.com",
                               templates_dir="email_templates")
    html, _f, _e = generator.generate_email(
        biz(website="https://acme.com").to_generator_row(), industry_key="general",
        site_score=42, audit_url="https://t.example/api/audit?a=1",
        site_problems="Works on phones; Secure (HTTPS)")
    assert "scored 42/100" in html
    assert "https://t.example/api/audit?a=1" in html
    assert "Works on phones" in html
