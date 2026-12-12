"""Lead Pipeline — everyone you have found or contacted, and what happens next.

The lead database remembers every business across searches and sessions.
This page shows where each one stands (new, queued, emailed, replied, won…),
how they engaged (opens, clicks, report views), when their next follow-up is
due, and runs Autopilot: while the app is open it checks the inbox for
replies, pulls opens and clicks, and sends due follow-ups and queued emails
inside the sending window, never past the day's cap.
"""

from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import (
    QComboBox, QFileDialog, QHBoxLayout, QInputDialog, QLineEdit, QMessageBox,
)

from .. import services, theme
from ..state import Lead
from ..widgets.common import (
    Card, DataTable, Stat, button, checkbox, hint, search_box, title,
)
from ..workers import JobRunner
from . import Page

HEADERS = ["Business Name", "Email", "Status", "Lead Score", "Site Score", "Industry",
           "Location", "Emails Sent", "Last Sent", "Opens", "Clicks", "Report Views",
           "Next Follow-up", "Notes"]
FILTERS = [("All leads", None), ("Needs action (replied)", ["replied"]),
           ("Waiting (emailed)", ["emailed"]), ("Queued", ["queued"]),
           ("New", ["new"]), ("Won", ["won"]),
           ("Closed (not interested, bounced, do not contact)",
            ["not_interested", "bounced", "do_not_contact"])]
#: How often Autopilot wakes up while the app is open.
AUTOPILOT_MINUTES = 10


class PipelinePage(Page):
    navigate_requested = Signal(str)
    heading = "Lead Pipeline"

    def __init__(self, state, parent=None) -> None:
        super().__init__(state, parent)
        self.runner = JobRunner(self)
        self._rows: List[Dict] = []
        self._last_autopilot: Optional[datetime] = None

        self.root().addWidget(title("5.  LEAD PIPELINE  —  FOLLOW-UPS, REPLIES & TRACKING"))
        self.root().addWidget(self._build_tiles())
        self.root().addWidget(self._build_autopilot())
        self.root().addWidget(self._build_table(), 1)

        self.runner.message.connect(lambda line: self.state.log("pipeline", line))
        self.runner.finished.connect(self._on_finished)
        self.runner.failed.connect(self._on_failed)
        self.runner.ended.connect(self._on_ended)
        state.crm_changed.connect(self.refresh)
        state.leads_changed.connect(self.refresh)

        self.timer = QTimer(self)
        self.timer.setInterval(AUTOPILOT_MINUTES * 60 * 1000)
        self.timer.timeout.connect(self.autopilot_tick)
        self.timer.start()

    # -- construction ------------------------------------------------------
    def _build_tiles(self) -> Card:
        card = Card()
        self.tiles: Dict[str, Stat] = {}
        line = QHBoxLayout()
        line.setSpacing(26)
        for key, label, green in (
                ("total", "Leads", False), ("emailed", "Waiting", False),
                ("opened", "Opened", False), ("clicked", "Clicked", False),
                ("audit_viewed", "Viewed Report", False), ("replied", "Replied", True),
                ("won", "Won", True), ("due", "Follow-ups Due", False),
                ("queued", "Queued", False), ("left", "Can Send Today", False)):
            stat = Stat(label, "0", green=green)
            self.tiles[key] = stat
            line.addWidget(stat)
        line.addStretch(1)
        card.add_layout(line)
        return card

    def _build_autopilot(self) -> Card:
        card = Card("Autopilot")
        self.autopilot = checkbox(
            "Autopilot (runs while the app is open)",
            bool(self.state.settings.get("autopilot", False)))
        self.autopilot.setToolTip(
            "Every few minutes: check replies, update opens and clicks, and send "
            "due follow-ups and queued emails during sending hours.")
        self.autopilot.toggled.connect(self._toggle_autopilot)
        self.plan_label = hint("", wrap=True)
        self.check_button = button("↩  Check Replies")
        self.check_button.setToolTip(
            "Read your inbox (read-only) for replies and bounces from everyone "
            "you have emailed. A reply stops their follow-ups.")
        self.check_button.clicked.connect(lambda: self.run(replies=True))
        self.track_button = button("👁  Update Opens && Clicks")
        self.track_button.clicked.connect(lambda: self.run(tracking=True))
        self.followup_button = button("✉  Send Due Follow-ups Now")
        self.followup_button.setToolTip(
            "Send every follow-up that is due, right now, within today's limit "
            "(ignores sending hours).")
        self.followup_button.clicked.connect(
            lambda: self.run(followups=True, queued=False, ignore_window=True))
        self.run_button = button("▶  Run Autopilot Now", "Primary")
        self.run_button.clicked.connect(
            lambda: self.run(replies=True, tracking=True, followups=True, queued=True))
        line = QHBoxLayout()
        line.addWidget(self.autopilot, 1)
        for widget in (self.check_button, self.track_button, self.followup_button,
                       self.run_button):
            line.addWidget(widget)
        card.add_layout(line)
        card.add(self.plan_label)
        return card

    def _build_table(self) -> Card:
        card = Card("All Leads")
        self.filter = QComboBox()
        for label, _statuses in FILTERS:
            self.filter.addItem(label)
        self.filter.currentIndexChanged.connect(lambda _i: self.refresh())
        self.search = search_box("Search name, email, industry or place…")
        self.search.textChanged.connect(lambda _t: self.refresh())
        top = QHBoxLayout()
        top.addWidget(self.filter)
        top.addWidget(self.search, 1)
        card.add_layout(top)

        self.table = DataTable(HEADERS, stretch_column=13)
        card.add(self.table, 1)

        import lead_db

        self.status_choice = QComboBox()
        for status in lead_db.STATUSES:
            self.status_choice.addItem(lead_db.STATUS_LABELS[status], status)
        self.set_status_button = button("Set Status")
        self.set_status_button.clicked.connect(self.set_status)
        self.note_button = button("Add Note…")
        self.note_button.clicked.connect(self.add_note)
        self.load_button = button("Open in Outreach")
        self.load_button.setToolTip(
            "Bring the highlighted leads into this session's lists, to call or "
            "email them from Contacts & Outreach.")
        self.load_button.clicked.connect(self.open_in_outreach)
        self.export_button = button("Export CSV")
        self.export_button.clicked.connect(self.export)
        self.count_label = hint("", wrap=False)
        bottom = QHBoxLayout()
        bottom.addWidget(self.count_label)
        bottom.addStretch(1)
        bottom.addWidget(self.status_choice)
        for widget in (self.set_status_button, self.note_button, self.load_button,
                       self.export_button):
            bottom.addWidget(widget)
        card.add_layout(bottom)
        return card

    # -- data --------------------------------------------------------------
    def _plan(self):
        from send_schedule import SendPlan

        return SendPlan.from_settings(self.state.settings)

    def _followup_days(self) -> List[int]:
        return self.state.outreach().days()

    def refresh(self) -> None:
        import followups
        import lead_db

        db = self.state.db
        statuses = FILTERS[self.filter.currentIndex()][1]
        self._rows = db.leads(statuses=statuses, search=self.search.text().strip())
        days = self._followup_days() if self.state.settings.get("followups_enabled", True) else []
        due_by_key: Dict[str, datetime] = {}
        if days:
            for item in followups.upcoming(db, days=days, within_days=60):
                due_by_key[item.lead_key] = item.due
            for item in followups.due_followups(db, days=days):
                due_by_key[item.lead_key] = item.due

        rows, tints = [], []
        now = datetime.now()
        for row in self._rows:
            messages = db.messages_for(row["key"])
            stats = db.engagement(row["key"])
            last = messages[-1]["sent_at"].replace("T", " ")[:16] if messages else ""
            due = due_by_key.get(row["key"])
            due_text = ""
            if due is not None and row["status"] == "emailed":
                due_text = "due now" if due <= now else f"{due:%b %d}"
            rows.append([
                row["name"], row["email"], lead_db.STATUS_LABELS.get(row["status"], row["status"]),
                "" if row["lead_score"] is None else row["lead_score"],
                "" if row["site_score"] is None else row["site_score"],
                row["industry"], row["location"], stats["sent"] or "", last,
                stats["opens"] or "", stats["clicks"] or "", stats["audit_views"] or "",
                due_text, (row["notes"] or "").splitlines()[-1] if row["notes"] else "",
            ])
            tints.append({"replied": theme.BLUE_SOFT, "won": theme.GREEN_SOFT,
                          "bounced": theme.RED_SOFT, "do_not_contact": theme.RED_SOFT,
                          "not_interested": theme.RED_SOFT}.get(row["status"]))
        self.table.set_rows(rows)
        for index, tint in enumerate(tints):
            if tint:
                self.table.tint_row(index, tint)
        self.count_label.setText(f"{len(rows)} lead(s)")

        counts = db.counts()
        self.tiles["total"].set_value(sum(counts[s] for s in lead_db.STATUSES))
        for key in ("emailed", "opened", "clicked", "audit_viewed", "replied", "won", "queued"):
            self.tiles[key].set_value(counts.get(key, 0))
        due_now = len(followups.due_followups(db, days=days)) if days else 0
        self.tiles["due"].set_value(due_now)
        left = self._plan().allowance(now, sent_today=db.sent_on(now),
                                      first_send=db.first_send_date(), ignore_window=True)
        self.tiles["left"].set_value(left)
        self._update_plan_label()

    def _update_plan_label(self) -> None:
        plan = self._plan()
        now = datetime.now()
        first = self.state.db.first_send_date()
        text = plan.describe(now, first) + "."
        if not plan.in_window(now):
            text += f" Outside sending hours — next window {plan.next_window(now):%a %b %d, %H:%M}."
        if self.autopilot.isChecked():
            text += f" Autopilot checks every {AUTOPILOT_MINUTES} minutes"
            if self._last_autopilot:
                text += f" (last run {self._last_autopilot:%H:%M})"
            text += "."
        self.plan_label.setText(text)

    def _selected_rows(self) -> List[Dict]:
        rows = self.table.checked_rows()
        return [self._rows[r] for r in rows if 0 <= r < len(self._rows)]

    # -- table actions -----------------------------------------------------
    def set_status(self) -> None:
        chosen = self._selected_rows()
        if not chosen:
            QMessageBox.information(self, "Pick leads", "Highlight one or more rows first.")
            return
        status = self.status_choice.currentData()
        for row in chosen:
            self.state.db.set_status(row["key"], status,
                                     note=f"{datetime.now():%Y-%m-%d} set to {status}")
        self.state.log("pipeline", f"Marked {len(chosen)} lead(s) as {status}.")
        self.state.sync_statuses()
        self.state.crm_changed.emit()

    def add_note(self) -> None:
        chosen = self._selected_rows()
        if not chosen:
            return
        text, ok = QInputDialog.getText(self, "Add note", "Note:", QLineEdit.Normal)
        if not ok or not text.strip():
            return
        for row in chosen:
            self.state.db.set_status(row["key"], row["status"],
                                     note=f"{datetime.now():%Y-%m-%d} {text.strip()}")
        self.state.crm_changed.emit()

    def open_in_outreach(self) -> None:
        chosen = self._selected_rows() or self._rows
        businesses = []
        for row in chosen:
            business = self.state.db.business(row["key"])
            if business is not None:
                businesses.append((business, row))
        added = self.state.add_businesses([b for b, _r in businesses], "From Pipeline")
        by_key = {row["key"]: row for _b, row in businesses}
        for lead in added:
            row = by_key.get(lead.key)
            if row:
                lead.site_score = row["site_score"]
                lead.lead_score = row["lead_score"]
        self.state.log("pipeline", f"Opened {len(added)} lead(s) in Outreach.")
        self.navigate_requested.emit("outreach")

    def export(self) -> None:
        if not self._rows:
            return
        suggested = services.default_export_dir(self.state.settings) / \
            services.suggested_filename("pipeline", "csv")
        path, _f = QFileDialog.getSaveFileName(self, "Export pipeline", str(suggested),
                                               "CSV files (*.csv)")
        if not path:
            return
        rows = [[self.table.item(r, c).text() if self.table.item(r, c) else ""
                 for c in range(self.table.columnCount())]
                for r in range(self.table.rowCount())]
        services.export_csv(Path(path), HEADERS, rows)
        self.state.log("export", f"Exported {len(rows)} pipeline row(s) → {path}")

    # -- autopilot ---------------------------------------------------------
    def _toggle_autopilot(self, on: bool) -> None:
        self.state.update_settings(autopilot=bool(on))
        if on and not self._credentials_ready(ask=True):
            self.autopilot.blockSignals(True)
            self.autopilot.setChecked(False)
            self.autopilot.blockSignals(False)
            self.state.update_settings(autopilot=False)
            return
        self.state.log("pipeline", f"Autopilot {'on' if on else 'off'}.")
        self._update_plan_label()
        if on:
            QTimer.singleShot(500, self.autopilot_tick)

    def _send_secret(self) -> str:
        if self.state.settings.get("send_via") == "resend":
            services.runtime.load_env()
            return os.environ.get("RESEND_API_KEY", "")
        return self.state.password

    def _credentials_ready(self, ask: bool = False) -> bool:
        if self.state.demo or self._send_secret():
            return True
        if not ask or self.state.settings.get("send_via") == "resend":
            if ask:
                QMessageBox.warning(self, "No Resend API key",
                                    "Add your Resend API key under Settings → Deliverability.")
            return False
        password, ok = QInputDialog.getText(
            self, "App password",
            "Autopilot sends follow-ups and reads replies with your email account.\n"
            "App-specific password (kept in memory only):", QLineEdit.Password)
        if ok and password:
            self.state.password = password
            return True
        return False

    def autopilot_tick(self) -> None:
        if not self.autopilot.isChecked() or self.runner.running:
            return
        if not self._credentials_ready():
            self.state.log("pipeline", "Autopilot paused: no password for this session.")
            return
        self.run(replies=True, tracking=True, followups=True, queued=True, quiet=True)

    def run(self, *, replies: bool = False, tracking: bool = False, followups: bool = False,
            queued: bool = False, ignore_window: bool = False, quiet: bool = False) -> None:
        """Do any mix of the Autopilot steps on a worker thread."""
        if self.runner.running:
            return
        if (replies or followups or queued) and not self._credentials_ready(ask=not quiet):
            return
        settings = dict(self.state.settings)
        demo = self.state.demo
        outreach = self.state.outreach()
        pipeline = self.state.make_pipeline()
        outreach.attach(pipeline)
        plan = self._plan()
        password = "" if demo else self._send_secret()
        db = self.state.db
        do_followups = followups and bool(settings.get("followups_enabled", True))
        self._quiet = quiet
        self._set_busy(True)
        self.state.set_status("Autopilot running…" if quiet else "Working…")

        def job(progress, on_event):
            summary: Dict[str, object] = {"replied": 0, "bounced": 0, "opted_out": 0,
                                          "tracked": 0, "sent": 0, "notes": []}
            if replies and not demo:
                summary.update(check_replies(db, settings, password, progress))
            if tracking:
                try:
                    if outreach.tracker is not None and outreach.tracker.can_read():
                        summary["tracked"] = outreach.refresh_engagement()
                        progress(f"Updated opens and clicks ({summary['tracked']} changed).")
                except Exception as exc:  # noqa: BLE001 - keep going
                    summary["notes"].append(f"Opens & clicks: {exc}")
            if do_followups or queued:
                summary.update(send_scheduled(
                    db, outreach, pipeline, plan, password, settings,
                    followups=do_followups, queued=queued, ignore_window=ignore_window,
                    progress=progress))
            return summary

        self.runner.start(job)

    def _set_busy(self, busy: bool) -> None:
        for widget in (self.check_button, self.track_button, self.followup_button,
                       self.run_button):
            widget.setEnabled(not busy)

    def _on_finished(self, summary) -> None:
        self._last_autopilot = datetime.now()
        if not isinstance(summary, dict):
            return
        self.state.sync_statuses()
        self.state.crm_changed.emit()
        parts = []
        for key, label in (("replied", "replied"), ("opted_out", "asked to be removed"),
                           ("bounced", "bounced"), ("tracked", "engagement updates"),
                           ("sent", "emails sent")):
            if summary.get(key):
                parts.append(f"{summary[key]} {label}")
        text = ", ".join(parts) or "nothing new"
        notes = summary.get("notes") or []
        self.state.log("pipeline", f"Autopilot: {text}." + (f" {' '.join(notes)}" if notes else ""))
        if not getattr(self, "_quiet", False):
            message = text[0].upper() + text[1:] + "."
            if notes:
                message += "\n\n" + "\n".join(notes)
            QMessageBox.information(self, "Done", message)

    def _on_failed(self, message: str) -> None:
        self.state.log("pipeline", f"ERROR {message}")
        if not getattr(self, "_quiet", False):
            QMessageBox.warning(self, "Something went wrong",
                                f"{message}\n\n{services.explain_failure(message)}")

    def _on_ended(self) -> None:
        self._set_busy(False)
        self.state.set_status("Ready")
        self.refresh()

    def on_show(self) -> None:
        self.refresh()

    def on_close(self) -> None:
        self.timer.stop()
        if self.runner.running:
            self.runner.stop()
            self.runner.wait(4000)


# -- worker-thread steps (plain functions, so they are easy to test) ---------
def imap_settings(settings: Dict) -> tuple:
    from reply_checker import imap_host_for

    username = (settings.get("imap_username") or settings.get("smtp_username")
                or settings.get("reply_to") or settings.get("from_email") or "")
    host = settings.get("imap_server") or imap_host_for(
        settings.get("smtp_server") or "", username)
    return host, username


def check_replies(db, settings: Dict, password: str, progress) -> Dict[str, object]:
    from reply_checker import ReplyCheckError, ReplyChecker

    host, username = imap_settings(settings)
    if settings.get("send_via") == "resend" and not settings.get("imap_server"):
        return {"notes": ["Replies: add your inbox's IMAP server under Settings → "
                          "Follow-ups & Replies (Resend can't read your inbox)."]}
    progress(f"Checking {host} for replies…")
    try:
        result = ReplyChecker(host, username, password).check(db, progress=progress)
    except ReplyCheckError as exc:
        return {"notes": [f"Replies: {exc}"]}
    progress(f"Checked {result.checked} conversation(s).")
    return {"replied": len(result.replied), "bounced": len(result.bounced),
            "opted_out": len(result.opted_out)}


def send_scheduled(db, outreach, pipeline, plan, password: str, settings: Dict, *,
                   followups: bool, queued: bool, ignore_window: bool,
                   progress, now: Optional[datetime] = None) -> Dict[str, object]:
    """Send due follow-ups first, then queued first emails, within the cap."""
    import followups as followups_mod
    from tracking import new_token

    from .outreach import compose

    now = now or datetime.now()
    allowance = plan.allowance(now, sent_today=db.sent_on(now),
                               first_send=db.first_send_date(),
                               ignore_window=ignore_window)
    if allowance <= 0:
        reason = ("outside sending hours" if not ignore_window and not plan.in_window(now)
                  else "today's limit is reached")
        progress(f"Nothing sent: {reason}.")
        return {"sent": 0}
    messages = []
    if followups:
        for due in followups_mod.due_followups(db, days=outreach.days(), now=now):
            if len(messages) >= allowance:
                break
            unsubscribe = pipeline._unsubscribe_link(due.to_email, progress)
            try:
                messages.append(outreach.build_followup(due, unsubscribe_url=unsubscribe))
            except ValueError as exc:
                progress(f"⚠ {exc}")
    if queued and len(messages) < allowance:
        for row in db.leads(statuses=["queued"]):
            if len(messages) >= allowance:
                break
            business = db.business(row["key"])
            if business is None or not business.has_email:
                continue
            lead = Lead(business=business, industry=row["industry"],
                        site_score=row["site_score"], lead_score=row["lead_score"])
            message = compose(lead, pipeline, template=row["template"] or None,
                              image=settings.get("email_image", ""),
                              include_audit=bool(settings.get("include_audit_link", True)),
                              outreach=outreach, token=new_token())
            messages.append(message)
    if not messages:
        progress("Nothing due to send.")
        return {"sent": 0}
    progress(f"Sending {len(messages)} email(s) ({allowance} allowed right now)…")
    stats = pipeline.send(messages, password=password,
                          delay=float(settings.get("email_delay") or 30.0),
                          dry_run=False, progress=progress)
    notes = [f"Sending: {stats['error']}"] if stats.get("error") else []
    return {"sent": int(stats.get("sent", 0)), "notes": notes}
