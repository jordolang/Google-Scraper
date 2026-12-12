"""Screens 4 and 5 — outreach: email campaigns and the call assistant."""

from __future__ import annotations

import os
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QComboBox, QGridLayout, QDoubleSpinBox, QHBoxLayout, QInputDialog, QLineEdit, QListWidget,
    QListWidgetItem, QMessageBox, QPlainTextEdit, QScrollArea, QSpinBox, QSplitter,
    QTabWidget, QTextBrowser, QVBoxLayout, QWidget,
)


from .. import services, theme
from ..scripts import ObjectionCard, ScriptStep, objection_cards, script_steps
from ..state import AppState, Lead
from ..widgets.common import (
    Card, DataTable, Field, KeyValueRow, LogView, Stat, button, checkbox, hint, h_line,
    progress_bar, section_heading, title,
)
from ..widgets.send_monitor import SendMonitor
from ..workers import JobRunner
from . import Page

SEND_METHODS = ["Send for real", "Dry run (compose only, nothing sent)"]
CALL_OUTCOMES = ["Interested — follow up", "Not interested", "Voicemail",
                 "Wrong number", "Call back later", "Won the job"]


# ===========================================================================
#  Tab 1 — Outreach Dashboard
# ===========================================================================
class OutreachDashboard(QWidget):
    """Where the pipeline stands, and what to do next."""

    navigate_requested = Signal(str)

    def __init__(self, state: AppState, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.state = state
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        tiles = Card()
        self.tile_total = Stat("Total Leads", "0")
        self.tile_email = Stat("With Email", "0")
        self.tile_phone = Stat("With Phone", "0")
        self.tile_emailed = Stat("Already Emailed", "0", green=True)
        self.tile_to_call = Stat("Call Queue", "0")
        line = QHBoxLayout()
        line.setSpacing(28)
        for tile in (self.tile_total, self.tile_email, self.tile_phone,
                     self.tile_emailed, self.tile_to_call):
            line.addWidget(tile)
        line.addStretch(1)
        tiles.add_layout(line)
        layout.addWidget(tiles)

        split = QHBoxLayout()
        split.setSpacing(12)

        next_card = Card("Next Steps")
        for label, key, note in (
            ("Find more businesses", "dashboard",
             "Search Google Maps for another industry or city."),
            ("Scan websites for contact details", "scraper",
             "Turn listings into emails, names and phone numbers."),
            ("Review the extracted data", "listings",
             "Filter, search and export what has been collected."),
        ):
            btn = button(label)
            btn.clicked.connect(lambda _c=False, k=key: self.navigate_requested.emit(k))
            next_card.add(btn)
            next_card.add(hint(note))
        next_card.body().addStretch(1)
        split.addWidget(next_card, 2)

        activity = Card("Recent Outreach Activity")
        self.activity = LogView(max_lines=400)
        activity.add(self.activity, 1)
        split.addWidget(activity, 3)
        layout.addLayout(split, 1)

        state.leads_changed.connect(self.refresh)
        state.logged.connect(self._on_logged)

    def _on_logged(self, source: str, line: str) -> None:
        if source in {"email", "call", "export"}:
            self.activity.append(line)

    def refresh(self) -> None:
        leads = self.state.leads
        self.tile_total.set_value(len(leads))
        self.tile_email.set_value(sum(1 for lead in leads if lead.business.has_email))
        self.tile_phone.set_value(
            sum(1 for lead in leads if lead.business.phones or lead.business.phone))
        self.tile_emailed.set_value(sum(1 for lead in leads if lead.business.emailed))
        self.tile_to_call.set_value(len(self.state.callable_leads()))


# ===========================================================================
#  Tab 2 — Email Campaigns
# ===========================================================================
class EmailCampaigns(QWidget):
    """Compose from the industry templates and send over SMTP."""

    def __init__(self, state: AppState, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.state = state
        self.runner = JobRunner(self)
        self._recipients: List[Lead] = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        body = QHBoxLayout()
        body.setSpacing(12)
        # The setup column is taller than a laptop screen leaves room for:
        # scroll it rather than squash every field to a sliver.
        setup_scroll = QScrollArea()
        setup_scroll.setWidgetResizable(True)
        setup_scroll.setFrameShape(QScrollArea.NoFrame)
        setup_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        setup_scroll.setWidget(self._build_setup())
        body.addWidget(setup_scroll, 3)
        body.addWidget(self._build_recipients(), 5)
        layout.addLayout(body, 1)
        bottom = QHBoxLayout()
        bottom.setSpacing(12)
        bottom.addWidget(self._build_stats(), 2)
        self.monitor = SendMonitor()
        bottom.addWidget(self.monitor, 5)
        layout.addLayout(bottom)

        self.runner.message.connect(self._on_message)
        self.runner.event.connect(self.monitor.handle)
        self.runner.finished.connect(self._on_finished)
        self.runner.failed.connect(self._on_failed)
        self.runner.cancelled.connect(self._on_cancelled)
        self.runner.ended.connect(lambda: self._set_running(False))
        state.leads_changed.connect(self.refresh)
        state.selection_changed.connect(self.refresh)

    # -- left column -------------------------------------------------------
    def _build_setup(self) -> Card:
        card = Card("4.  OUTREACH SETUP")
        settings = self.state.settings

        self.campaign_name = QLineEdit(str(settings.get("campaign_name", "")))
        self.from_email = QLineEdit(str(settings.get("from_email", "")))
        self.reply_to = QLineEdit(str(settings.get("reply_to", "")))
        self.subject = QLineEdit()
        self.subject.setPlaceholderText("Auto — generated per business")
        self.subject.setToolTip(
            "Leave blank to use the per-business subject the generator writes.")

        self.template = QComboBox()
        self.template.addItem("Auto — match each business's industry", "")
        self._reload_templates()
        self.edit_template_button = button("Edit Template…")
        self.edit_template_button.clicked.connect(self._edit_template)
        self.templates_folder_button = button("Open Templates Folder")
        self.templates_folder_button.clicked.connect(self._open_templates_folder)
        self.reload_templates_button = button("Reload Templates")
        self.reload_templates_button.clicked.connect(self._reload_templates)

        self.email_image = QLineEdit(str(settings.get("email_image", "")))
        self.email_image.setPlaceholderText("https://… or upload one")
        self.email_image.setToolTip(
            "Shown near the top of every email that has no website preview of its "
            "own. Must be a public https address; Upload puts a file on your "
            "image host and fills this in.")
        self.upload_image_button = button("Upload Image…")
        self.upload_image_button.clicked.connect(self._upload_image)

        self.auto_previews = checkbox(
            "Make a website preview for each business before sending",
            bool(settings.get("auto_previews", False)))
        self.include_audit = checkbox(
            "Quote the website score and link the free report",
            bool(settings.get("include_audit_link", True)))
        self.include_audit.setToolTip(
            "For businesses scored with “Score Websites”, the email says what their "
            "site scored and links a one-page report. Opening it shows up as a "
            "report view on the Lead Pipeline page. Needs the unsubscribe site "
            "and Vercel Blob token from Settings.")
        self.auto_previews.setToolTip(
            "Uses Higgsfield to draw a screenshot of a new website for each "
            "business that has no preview yet, and puts it at the top of its "
            "email. Set up under Settings → Website Previews.")

        self.send_method = QComboBox()
        self.send_method.addItems(SEND_METHODS)
        self.send_method.setCurrentIndex(1 if settings.get("dry_run", True) else 0)

        self.delay = QDoubleSpinBox()
        self.delay.setDecimals(0)
        self.delay.setRange(0.0, 600.0)
        self.delay.setSuffix(" seconds")
        self.delay.setValue(float(settings.get("email_delay", 30.0)))
        self.delay.setToolTip("Pause between messages; keeps you under provider rate limits.")

        self.daily_limit = QSpinBox()
        self.daily_limit.setRange(1, 5000)
        self.daily_limit.setValue(int(settings.get("daily_limit", 50)))
        self.daily_limit.setSuffix(" emails/day")
        self.daily_limit.setToolTip(
            "The most emails a day once warmed up. Warm-up (Settings → Sending "
            "Schedule) starts lower and grows each week.")
        self.plan_label = hint("", wrap=True)

        self.test_email = QLineEdit(str(
            settings.get("test_email") or settings.get("reply_to")
            or settings.get("from_email") or ""))
        self.test_email.setPlaceholderText("you@yourdomain.com")
        self.test_email.setToolTip(
            "Where Send Test Email goes. Use an inbox you check — ideally a "
            "different provider (e.g. Gmail) to see how it lands for a business.")

        for label, widget in (
            ("Campaign Name", self.campaign_name),
            ("From Email", self.from_email),
            ("Reply To", self.reply_to),
            ("Subject Line", self.subject),
            ("Email Template", self.template),
        ):
            card.add(Field(label, widget))
        card.add(self.edit_template_button)
        template_actions = QHBoxLayout()
        template_actions.addWidget(self.templates_folder_button)
        template_actions.addWidget(self.reload_templates_button)
        card.body().addLayout(template_actions)
        image_row = QHBoxLayout()
        image_row.addWidget(Field("Email Image", self.email_image), 1)
        image_column = QVBoxLayout()
        image_column.addSpacing(15)
        image_column.addWidget(self.upload_image_button)
        image_row.addLayout(image_column)
        card.add_layout(image_row)
        card.add(self.auto_previews)
        card.add(self.include_audit)
        card.add(h_line())
        card.add(section_heading("Send Options"))
        for label, widget in (
            ("Send Method", self.send_method),
            ("Delay Between Emails", self.delay),
            ("Daily Send Limit", self.daily_limit),
            ("Send Test To (your inbox)", self.test_email),
        ):
            card.add(Field(label, widget))

        self.preview_button = button("Preview Email")
        self.preview_button.clicked.connect(self.preview)
        self.test_button = button("✉  Send Test to Me", "Primary")
        self.test_button.setToolTip(
            "Final check before the campaign: sends ONE real email to the "
            "Send Test To address, composed exactly as the highlighted (or "
            "first selected) business would get it — same subject, template, "
            "website preview, header and footer. Draws the preview first if "
            "that box is ticked. No business is emailed and nothing is logged "
            "as outreach.")
        self.test_button.clicked.connect(self.send_test)
        actions = QHBoxLayout()
        actions.addWidget(self.preview_button, 1)
        actions.addWidget(self.test_button, 1)
        card.add_layout(actions)
        card.body().addStretch(1)
        return card

    # -- right column ------------------------------------------------------
    def _build_recipients(self) -> Card:
        card = Card("Recipients")
        self.recipient_count = hint("0 selected", wrap=False)
        card.add(self.recipient_count)

        self.table = DataTable(
            ["Business Name", "Email", "Lead Score", "Site", "Status", "Contact",
             "Website", "Industry", "Preview"],
            checkable=True, stretch_column=6)
        self.table.selection_toggled.connect(self._sync_selection)
        card.add(self.table, 1)

        self.total_label = hint("Total Leads: 0", wrap=False)
        self.select_all_button = button("Select All")
        self.select_none_button = button("Select None")
        self.import_button = button("Import Leads…")
        self.previews_button = button("🖼  Make Previews")
        self.previews_button.setToolTip(
            "Draw a website preview for each selected business that has none yet.")
        self.schedule_button = button("🗓  Schedule")
        self.schedule_button.setToolTip(
            "Queue the selected businesses. They go out automatically during "
            "your sending hours, within the daily cap, while the app is open "
            "with Autopilot on (Lead Pipeline page).")
        self.schedule_button.clicked.connect(self.schedule)
        self.send_button = button("✉  Send Emails", "Primary")
        self.stop_button = button("■  Stop", "Danger")
        self.stop_button.setEnabled(False)
        self.select_all_button.clicked.connect(lambda: self._set_all(True))
        self.select_none_button.clicked.connect(lambda: self._set_all(False))
        self.import_button.clicked.connect(self.import_leads)
        self.previews_button.clicked.connect(self.make_previews)
        self.send_button.clicked.connect(self.send)
        self.stop_button.clicked.connect(lambda: self.runner.stop())

        controls = QHBoxLayout()
        controls.addWidget(self.total_label)
        controls.addStretch(1)
        for widget in (self.select_all_button, self.select_none_button,
                       self.import_button, self.previews_button):
            controls.addWidget(widget)
        card.add_layout(controls)
        actions = QHBoxLayout()
        actions.addStretch(1)
        for widget in (self.schedule_button, self.send_button, self.stop_button):
            actions.addWidget(widget)
        card.add_layout(actions)

        self.progress = progress_bar(blue=True)
        self.progress.setVisible(False)
        card.add(self.progress)
        return card

    def _build_stats(self) -> Card:
        card = Card("Campaign Stats")
        self.stat_widgets: Dict[str, Stat] = {}
        grid = QGridLayout()
        grid.setHorizontalSpacing(28)
        grid.setVerticalSpacing(14)
        tracked = {"sent", "delivered", "bounced"}
        for position, (key, label) in enumerate((
                ("sent", "✉ Sent"), ("delivered", "✓ Delivered"),
                ("bounced", "⚠ Failed"), ("opened", "👁 Opened"),
                ("clicked", "↗ Clicked"), ("replied", "↩ Replied"))):
            stat = Stat(label, "0" if key in tracked else "—")
            if key not in tracked:
                stat.setToolTip(
                    "Every campaign so far, from the lead database. Opens and "
                    "clicks need the unsubscribe site (Settings); replies come "
                    "from Check Replies on the Lead Pipeline page.")
            grid.addWidget(stat, position // 3, position % 3)
            self.stat_widgets[key] = stat
        card.add_layout(grid)
        card.add(self.plan_label)
        card.body().addStretch(1)
        return card

    # -- data --------------------------------------------------------------
    def refresh(self) -> None:
        import lead_db

        pool = [lead for lead in self.state.leads if lead.business.has_email]
        pool.sort(key=lambda lead: -lead.rank())
        self._recipients = pool
        rows = []
        for lead in pool:
            b = lead.business
            rows.append([b.name, b.primary_email, lead.rank(), lead.site_label,
                         lead_db.STATUS_LABELS.get(lead.status, lead.status),
                         ", ".join(b.contact_names), b.website, lead.industry,
                         "✓" if b.hero_image else ""])
        self.table.set_rows(rows, checked=[lead.selected for lead in pool])
        for index, lead in enumerate(pool):
            if lead.business.emailed or lead.status not in ("new", "queued"):
                self.table.tint_row(index, theme.GREEN_SOFT)
        self._update_plan()
        chosen = [lead for lead in pool if lead.selected]
        self.recipient_count.setText(f"{len(chosen)} selected")
        self.total_label.setText(f"Total Leads: {len(pool)}")
        self.send_button.setEnabled(bool(chosen) and not self.runner.running)
        self.schedule_button.setEnabled(bool(chosen) and not self.runner.running)
        self.previews_button.setEnabled(bool(chosen) and not self.runner.running)
        self.preview_button.setEnabled(bool(chosen))
        self.test_button.setEnabled(bool(chosen) and not self.runner.running)
        for key, value in self.state.campaign_stats.items():
            if key in self.stat_widgets and self.stat_widgets[key].value.text() != "—":
                self.stat_widgets[key].set_value(value)

    def _sync_selection(self) -> None:
        checked = set(self.table.checked_rows())
        for index, lead in enumerate(self._recipients):
            lead.selected = index in checked
        self.state.selection_changed.emit()

    def _set_all(self, selected: bool) -> None:
        self.state.set_selected(self._recipients, selected)
        self.table.set_all_checked(selected)

    def chosen(self) -> List[Lead]:
        return [lead for lead in self._recipients if lead.selected]

    # -- actions -----------------------------------------------------------
    def _save_settings(self) -> None:
        self.state.update_settings(
            campaign_name=self.campaign_name.text().strip(),
            from_email=self.from_email.text().strip(),
            reply_to=self.reply_to.text().strip(),
            email_delay=float(self.delay.value()),
            daily_limit=int(self.daily_limit.value()),
            dry_run=self.send_method.currentIndex() == 1,
            email_image=self.email_image.text().strip(),
            auto_previews=self.auto_previews.isChecked(),
            include_audit_link=self.include_audit.isChecked(),
            test_email=self.test_email.text().strip(),
        )

    def _upload_image(self) -> None:
        """Pick an image, put it on the image host, and use its public URL."""
        from PySide6.QtWidgets import QFileDialog

        from image_host import ImageHost, ImageHostError

        path, _filter = QFileDialog.getOpenFileName(
            self, "Choose an image for your emails", str(Path.home()),
            "Images (*.png *.jpg *.jpeg *.gif *.webp)")
        if not path:
            return
        services.runtime.load_env()
        settings = self.state.settings
        host = ImageHost(folder=settings.get("blob_folder", ""))
        if not host.configured():
            QMessageBox.information(
                self, "Set up image hosting first",
                "Emails can only show images that live at a public web address.\n\n"
                "Paste your Vercel Blob read-write token (vercel_blob_rw_…) "
                "under Settings → Image Hosting, then upload again.")
            return
        self.upload_image_button.setEnabled(False)
        self.upload_image_button.setText("Uploading…")
        try:
            url = host.upload_file(path)
        except (ImageHostError, OSError) as exc:
            QMessageBox.critical(self, "Upload failed", str(exc))
            return
        except Exception as exc:  # noqa: BLE001 - network errors, mostly
            QMessageBox.critical(self, "Upload failed",
                                 f"{exc}\n\nCheck your internet connection.")
            return
        finally:
            self.upload_image_button.setEnabled(True)
            self.upload_image_button.setText("Upload Image…")
        self.email_image.setText(url)
        self._save_settings()
        self.state.log("email", f"Uploaded {Path(path).name} → {url}")

    def _build_message(self, lead: Lead, pipeline, *, unsubscribe_for: str = "",
                       outreach=None, token: str = ""):
        return compose(lead, pipeline, template=self.template.currentData() or None,
                       image=self.email_image.text().strip(),
                       subject=self.subject.text().strip(),
                       include_audit=self.include_audit.isChecked(),
                       unsubscribe_for=unsubscribe_for, outreach=outreach, token=token)

    def preview(self) -> None:
        chosen = self.chosen()
        if not chosen:
            return
        self._save_settings()
        try:
            message = self._build_message(chosen[0], self.state.make_pipeline())
        except Exception as exc:  # noqa: BLE001 - templates are user-editable
            QMessageBox.critical(self, "Preview failed", str(exc))
            return
        path = Path(tempfile.gettempdir()) / "llsp_email_preview.html"
        path.write_text(message.html, encoding="utf-8")
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
        self.state.log("email", f"Previewed “{message.subject}” for {message.business.name}")

    def _reload_templates(self) -> None:
        try:
            available = services.available_templates()
        except ValueError as exc:
            QMessageBox.warning(self, "Template catalog needs attention", str(exc))
            return
        selected = self.template.currentData()
        self.template.blockSignals(True)
        self.template.clear()
        self.template.addItem("Auto — match each business's industry", "")
        self.template.addItem("Auto — industry hero showcase", "@showcase")
        for label, key in available:
            self.template.addItem(label, key)
        index = self.template.findData(selected)
        self.template.setCurrentIndex(max(0, index))
        self.template.blockSignals(False)

    def _open_templates_folder(self) -> None:
        directory = services.runtime.user_asset("email_templates")
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(directory.resolve())))

    def _edit_template(self) -> None:
        key = self.template.currentData()
        if not key or key.startswith("@"):
            QMessageBox.information(
                self, "Pick a template",
                "Choose a specific industry template to edit — “Auto” renders "
                "whichever template matches each business.")
            return
        import industries

        directory = services.runtime.user_asset("email_templates")
        try:
            path = directory / industries.get(key, directory).template_filename
        except ValueError as exc:
            QMessageBox.warning(self, "Template catalog needs attention", str(exc))
            return
        if not path.exists():
            QMessageBox.warning(self, "Template missing", f"{path} was not found.")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.resolve())))

    def import_leads(self) -> None:
        from PySide6.QtWidgets import QFileDialog

        path, _filter = QFileDialog.getOpenFileName(
            self, "Import leads", str(services.default_export_dir(self.state.settings)),
            "CSV files (*.csv)")
        if not path:
            return
        import csv

        from tui.models import Business

        try:
            with open(path, newline="", encoding="utf-8-sig") as handle:
                rows = list(csv.DictReader(handle))
        except OSError as exc:
            QMessageBox.critical(self, "Import failed", str(exc))
            return
        businesses = [Business.from_dict(row) for row in rows if row.get("name")]
        added = self.state.add_businesses(businesses, "Imported")
        self.state.log("email", f"Imported {len(added)} lead(s) from {path}")
        QMessageBox.information(
            self, "Imported",
            f"Added {len(added)} new lead(s) from {Path(path).name}\n"
            f"({len(businesses) - len(added)} were already in the list).")

    def _previews_ready(self) -> bool:
        """True when Higgsfield keys are saved (or in demo mode); else explain."""
        services.runtime.load_env()
        if self.state.settings.get("demo_mode") or (
                os.environ.get("HF_API_KEY_ID") and os.environ.get("HF_API_KEY_SECRET")):
            return True
        QMessageBox.information(
            self, "Set up website previews first",
            "Website previews are drawn by Higgsfield.\n\n"
            "Add your Higgsfield API key ID and secret under Settings → Website "
            "Previews (get them at console.higgsfield.ai → API keys), then try again.")
        return False

    def make_previews(self) -> None:
        if self.runner.running:
            return
        chosen = self.chosen()
        missing = [lead.business for lead in chosen if not lead.business.hero_image]
        if not missing:
            QMessageBox.information(self, "Previews",
                                    "Every selected business already has a preview.")
            return
        if not self._previews_ready():
            return
        self._save_settings()
        pipeline = self.state.make_pipeline()
        self._set_running(True)
        self.progress.setRange(0, len(missing))
        self.progress.setValue(0)
        self.progress.setVisible(True)
        self.state.set_status("Drawing website previews…")
        self.state.log("email", f"Making website previews for {len(missing)} business(es)")

        def job(progress, on_event):
            return {"previews": pipeline.make_previews(missing, progress=progress)}

        self.runner.start(job)

    def _send_password(self) -> Optional[str]:
        """The Resend key or SMTP password for a live send; None if unavailable."""
        if self.state.settings.get("send_via") == "resend":
            services.runtime.load_env()
            key = os.environ.get("RESEND_API_KEY", "")
            if not key:
                QMessageBox.warning(
                    self, "No Resend API key",
                    "Sending is set to Resend, but no API key is saved. Add it "
                    "under Settings → Deliverability, or switch Send With back "
                    "to your email account.")
                return None
            return key
        password = self.state.password
        if not password:
            password, ok = QInputDialog.getText(
                self, "SMTP password",
                "App-specific password for "
                f"{self.state.settings.get('smtp_username') or self.from_email.text()}:",
                QLineEdit.Password)
            if not ok or not password:
                return None
            self.state.password = password
        return password

    def _test_lead(self) -> Optional[Lead]:
        """The highlighted business if it is selected, else the first selected one."""
        chosen = self.chosen()
        row = self.table.currentRow()
        if 0 <= row < len(self._recipients) and self._recipients[row].selected:
            return self._recipients[row]
        return chosen[0] if chosen else None

    def send_test(self) -> None:
        """Send one real copy of the final email to your own inbox."""
        if self.runner.running:
            return
        lead = self._test_lead()
        if lead is None:
            return
        to_email = self.test_email.text().strip()
        if "@" not in to_email:
            QMessageBox.warning(
                self, "Where should the test go?",
                "Enter your own email address under Send Test To.")
            self.test_email.setFocus()
            return
        self._save_settings()
        demo = bool(self.state.settings.get("demo_mode"))
        password = "" if demo else self._send_password()
        if password is None:
            return
        need_preview = (self.auto_previews.isChecked()
                        and not lead.business.hero_image)
        if need_preview and not self._previews_ready():
            return

        pipeline = self.state.make_pipeline()
        self._set_running(True)
        self.progress.setRange(0, 0)  # busy: one email, maybe one preview
        self.progress.setVisible(True)
        self.state.set_status("Sending test email…")
        self.state.log(
            "email", f"Test email for {lead.business.name} → {to_email}"
            + (" (drawing its website preview first)" if need_preview else ""))
        build = self._build_message

        def job(progress, on_event):
            if need_preview:
                pipeline.make_previews([lead.business], progress=progress)
            progress(f"Composing the email for {lead.business.name}…")
            message = build(lead, pipeline, unsubscribe_for=to_email)
            return pipeline.send_test(message, to_email, password=password,
                                      progress=progress)

        self.runner.start(job)

    def send(self) -> None:
        if self.runner.running:
            return
        chosen = self.chosen()
        if not chosen:
            return
        dry_run = self.send_method.currentIndex() == 1
        if dry_run:
            # A dry run composes every email and sends none. It is the saved
            # default, so it is easy to press Send Emails, get "sent 0,
            # failed 0, skipped 0" and think sending is broken. Ask.
            answer = QMessageBox.question(
                self, "Send Method is “Dry run”",
                "Send Method is set to Dry run — emails are composed but "
                "NOTHING is actually sent.\n\n"
                "Yes — switch to “Send for real” and send them now\n"
                "No — run the dry run anyway (nothing is sent)\n"
                "Cancel — go back",
                QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel,
                QMessageBox.Yes)
            if answer == QMessageBox.Yes:
                self.send_method.setCurrentIndex(0)
                dry_run = False
            elif answer != QMessageBox.No:
                return
        self._save_settings()

        if not dry_run:
            allowance = self._allowance_today()
            if len(chosen) > allowance:
                extra = chosen[allowance:]
                if allowance <= 0:
                    text = (f"Today's sending limit is used up ({self._plan_text()}).\n\n"
                            f"Queue all {len(chosen)} to go out automatically in the "
                            "next sending window?")
                else:
                    text = (f"{len(chosen)} selected, but today's limit allows "
                            f"{allowance} more ({self._plan_text()}).\n\n"
                            f"Send {allowance} now and queue the other {len(extra)} "
                            "for the next sending days?")
                answer = QMessageBox.question(self, "Over today's limit", text)
                if answer != QMessageBox.Yes:
                    return
                self._queue(extra)
                chosen = chosen[:allowance]
                if not chosen:
                    return

        password = ""
        demo = bool(self.state.settings.get("demo_mode"))
        if not dry_run:
            password = "" if demo else self._send_password()
            if password is None:
                return
            confirm = QMessageBox.question(
                self, "Send for real?",
                f"This sends {len(chosen)} email(s) from "
                f"{self.from_email.text().strip()}.\n\nContinue?")
            if confirm != QMessageBox.Yes:
                return

        need_previews = [lead.business for lead in chosen if not lead.business.hero_image]
        if not self.auto_previews.isChecked():
            need_previews = []
        elif need_previews and not self._previews_ready():
            return

        pipeline = self.state.make_pipeline()
        delay = float(self.delay.value())
        self._set_running(True)
        # Two passes emit "[i/n]" lines — composing, then sending — so the bar
        # spans both instead of filling up before a single email goes out.
        # Drawing previews first adds a third.
        self.progress.setRange(
            0, len(chosen) * (1 if dry_run else 2) + len(need_previews))
        self.progress.setValue(0)
        self.progress.setVisible(True)
        self.state.set_status("Sending…")
        self.state.log(
            "email",
            f"Campaign “{self.campaign_name.text().strip()}”: "
            f"{len(chosen)} recipient(s), {'dry run' if dry_run else 'live send'}")

        self.monitor.begin(len(chosen), dry_run=dry_run)
        if need_previews:
            self.monitor.note(
                "preview", f"Drawing {len(need_previews)} website preview(s) first…")

        build = self._build_message
        total = len(chosen)
        outreach = self.state.outreach()
        outreach.attach(pipeline)
        audits = ([lead for lead in chosen if lead.site_result is not None]
                  if self.include_audit.isChecked() and not dry_run else [])

        def job(progress, on_event):
            if need_previews:
                pipeline.make_previews(need_previews, progress=progress)
            if audits and outreach.tracker is not None and outreach.tracker.can_read():
                progress(f"Publishing {len(audits)} website report(s)…")
                for lead in audits:
                    outreach.publish_audit(lead.business, lead.site_result)
            messages = []
            for index, lead in enumerate(chosen, 1):
                progress(f"[{index}/{total}] composing for {lead.business.name}…")
                on_event({"kind": "email", "index": index, "total": total,
                          "status": "composing", "detail": "building the email",
                          "business": lead.business.name,
                          "to": lead.business.primary_email})
                messages.append(build(lead, pipeline, outreach=outreach))
            return pipeline.send(messages, password=password, delay=delay,
                                 dry_run=dry_run, progress=progress,
                                 on_event=on_event)

        self.runner.start(job)

    # -- schedule ------------------------------------------------------------
    def _plan(self):
        from send_schedule import SendPlan

        return SendPlan.from_settings(self.state.settings)

    def _plan_text(self) -> str:
        from datetime import datetime as _dt

        try:
            first = self.state.db.first_send_date()
        except Exception:  # noqa: BLE001
            first = None
        return self._plan().describe(_dt.now(), first)

    def _allowance_today(self) -> int:
        from datetime import datetime as _dt

        db = self.state.db
        now = _dt.now()
        return self._plan().allowance(now, sent_today=db.sent_on(now),
                                      first_send=db.first_send_date(),
                                      ignore_window=True)

    def _update_plan(self) -> None:
        from datetime import datetime as _dt

        try:
            sent = self.state.db.sent_on(_dt.now())
            left = self._allowance_today()
            queued = len(self.state.db.leads(statuses=["queued"]))
        except Exception:  # noqa: BLE001 - the label is informational
            return
        self.plan_label.setText(
            f"Today: {sent} sent, {left} left. {self._plan_text()}."
            + (f" {queued} queued." if queued else ""))
        try:
            counts = self.state.db.counts()
        except Exception:  # noqa: BLE001
            return
        if counts.get("messages"):
            self.stat_widgets["opened"].set_value(counts["opened"])
            self.stat_widgets["clicked"].set_value(counts["clicked"])
            self.stat_widgets["replied"].set_value(counts["replied"] + counts["won"])

    def _queue(self, leads: List[Lead]) -> int:
        db = self.state.db
        queued = 0
        template = self.template.currentData() or ""
        for lead in leads:
            key = db.upsert_business(lead.business, industry=lead.industry,
                                     site_score=lead.site_score, lead_score=lead.rank())
            row = db.get(key)
            if row and row["status"] == "new":
                db.set_status(key, "queued")
                db.set_template(key, template)
                queued += 1
        self.state.sync_statuses(leads)
        self.state.crm_changed.emit()
        self.state.log("email", f"Queued {queued} email(s) for the next sending window.")
        return queued

    def schedule(self) -> None:
        chosen = self.chosen()
        if not chosen:
            return
        self._save_settings()
        queued = self._queue(chosen)
        self.refresh()
        skipped = len(chosen) - queued
        autopilot = bool(self.state.settings.get("autopilot"))
        QMessageBox.information(
            self, "Scheduled",
            f"Queued {queued} email(s)."
            + (f" {skipped} were skipped because they were already contacted." if skipped else "")
            + f"\n\n{self._plan_text()}.\n\n"
            + ("Autopilot is on: they go out automatically while the app is open."
               if autopilot else
               "Turn on Autopilot on the Lead Pipeline page so they go out "
               "automatically while the app is open."))

    def _set_running(self, running: bool) -> None:
        self.send_button.setEnabled(not running and bool(self.chosen()))
        self.schedule_button.setEnabled(not running and bool(self.chosen()))
        self.test_button.setEnabled(not running and bool(self.chosen()))
        self.previews_button.setEnabled(not running and bool(self.chosen()))
        self.stop_button.setEnabled(running)
        self.import_button.setEnabled(not running)
        self.reload_templates_button.setEnabled(not running)
        self.edit_template_button.setEnabled(not running)
        if not running:
            self.progress.setVisible(False)
            self.state.set_status("Ready")

    def _on_message(self, line: str) -> None:
        self.state.log("email", line)
        if line.startswith("[") and "/" in line:
            self.progress.setValue(self.progress.value() + 1)

    def _on_finished(self, stats) -> None:
        if not isinstance(stats, dict):
            return
        if "previews" in stats:
            made = int(stats["previews"])
            self.refresh()
            self.state.leads_changed.emit()
            self.state.log("email", f"Made {made} website preview(s).")
            QMessageBox.information(
                self, "Previews ready",
                f"Made {made} website preview(s). Preview Email shows the first one.")
            return
        if stats.get("test"):
            self._on_test_finished(stats)
            return
        sent = int(stats.get("sent", 0))
        failed = int(stats.get("failed", 0))
        skipped = int(stats.get("skipped", 0))
        self.state.campaign_stats["sent"] += sent
        self.state.campaign_stats["delivered"] += sent
        self.state.campaign_stats["bounced"] += failed
        self.state.sync_statuses()
        self.state.crm_changed.emit()
        self.refresh()
        self.state.leads_changed.emit()
        error = str(stats.get("error") or "")
        self.monitor.finish(error=error)

        if stats.get("dry_run") and not error:
            composed = int(stats.get("composed", 0))
            summary = (f"Dry run — composed {composed}, skipped {skipped}. "
                       "Nothing was sent.")
            self.state.log("email", f"Campaign finished — {summary}")
            QMessageBox.information(
                self, "Dry run finished — nothing was sent",
                f"{summary}\n\nTo actually email these businesses, set Send "
                "Method to “Send for real” and press Send Emails again.")
            return

        summary = f"sent {sent}, failed {failed}, skipped {skipped}"
        self.state.log("email", f"Campaign finished — {summary}")
        if error:
            if "unsubscribe" in error:
                advice = ("Check the unsubscribe site and Vercel Blob token "
                          "under Settings, then try again. Nobody was emailed.")
            else:
                advice = ("Check the account and app-specific password (or "
                          "Resend key) on the Settings page. Nobody was emailed.")
            QMessageBox.warning(self, "Campaign not sent", f"{error}\n\n{advice}")
            return
        failures = stats.get("failures") or []
        if failures:
            lines = [f"• {f.get('business')} <{f.get('to')}>: {f.get('reason')}"
                     for f in failures[:8]]
            if len(failures) > 8:
                lines.append(f"…and {len(failures) - 8} more (see the Live Send Log).")
            QMessageBox.warning(
                self, "Campaign finished with failures",
                f"{summary}\n\nRefused by the server:\n" + "\n".join(lines))
        else:
            QMessageBox.information(self, "Campaign finished", summary)

    def _on_test_finished(self, stats: dict) -> None:
        """A test send never touches campaign stats or the emailed flags."""
        # A preview may have been drawn for the business; show it in the grid.
        self.refresh()
        self.state.leads_changed.emit()
        if stats.get("sent"):
            self.monitor.note("sent", f"Test email sent to {stats.get('to')} "
                              f"(composed for {stats.get('business')})")
            self.state.log("email", f"Test email sent to {stats.get('to')}")
            QMessageBox.information(
                self, "Test email sent",
                f"Sent to {stats.get('to')}, composed for {stats.get('business')}.\n\n"
                f"Subject: {stats.get('subject')}\n\n"
                "Check your inbox (and spam folder). If it looks right, press "
                "Send Emails to send the campaign. No business was emailed.")
            return
        problem = stats.get("error") or "the server did not accept the message"
        self.monitor.note("failed", f"Test email to {stats.get('to')} failed: {problem}")
        self.state.log("email", f"Test email failed: {problem}")
        QMessageBox.warning(
            self, "Test email not sent",
            f"{problem}\n\nCheck the account and app-specific password on the "
            "Settings page.")

    def _on_cancelled(self) -> None:
        """A stopped campaign still delivered some mail; show that it counted.

        The pipeline records deliveries in a finally block, so the businesses
        are already marked — this just repaints the grids that show them.
        """
        delivered = sum(1 for lead in self.state.leads if lead.business.emailed)
        self.monitor.finish(cancelled=True)
        self.state.log(
            "email", f"Send stopped — {delivered} business(es) logged as contacted.")
        self.refresh()
        self.state.leads_changed.emit()

    def _on_failed(self, message: str) -> None:
        self.state.log("email", f"ERROR {message}")
        self.monitor.finish(error=message)
        QMessageBox.critical(
            self, "Send failed", f"{message}\n\n{services.explain_failure(message)}")

    def on_close(self) -> None:
        if self.runner.running:
            self.runner.stop()
            self.runner.wait(4000)


# ===========================================================================
#  Tab 3 — Call Scripts
# ===========================================================================
class CallScripts(QWidget):
    """The call assistant: who to ring, what to say, what to say back."""

    def __init__(self, state: AppState, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.state = state
        self._queue: List[Lead] = []
        self._lead: Optional[Lead] = None
        self._steps: List[ScriptStep] = script_steps()
        self._step = 0
        self._call_started: Optional[datetime] = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        top = QHBoxLayout()
        top.setSpacing(12)
        top.addWidget(self._build_current(), 3)
        top.addWidget(self._build_progress(), 3)
        layout.addLayout(top)

        middle = QSplitter(Qt.Horizontal)
        middle.addWidget(self._build_guide())
        middle.addWidget(self._build_objections())
        middle.setSizes([560, 460])
        layout.addWidget(middle, 1)

        layout.addWidget(self._build_notes())
        state.leads_changed.connect(self.refresh)

    def _build_current(self) -> Card:
        card = Card("Current Call")
        self.queue_picker = QComboBox()
        self.queue_picker.currentIndexChanged.connect(self._pick_from_queue)
        card.add(Field("Call Queue", self.queue_picker))
        self.row_name = KeyValueRow("Business Name", "—")
        self.row_phone = KeyValueRow("Phone", "—")
        self.row_contact = KeyValueRow("Contact", "Owner / Manager")
        self.row_website = KeyValueRow("Website", "—")
        for widget in (self.row_name, self.row_phone, self.row_contact, self.row_website):
            card.add(widget)
        self.complete_button = button("✔  Mark Call Complete", "Success")
        self.complete_button.clicked.connect(self.mark_complete)
        card.add(self.complete_button)
        card.body().addStretch(1)
        return card

    def _build_progress(self) -> Card:
        card = Card("Call Progress")
        self.steps_list = QListWidget()
        self.steps_list.setStyleSheet(
            f"QListWidget {{ border: 1px solid {theme.BORDER}; border-radius: 6px;"
            f" background: {theme.CARD}; color: {theme.INK}; }}"
            f"QListWidget::item {{ padding: 5px 8px; color: {theme.INK}; }}"
            f"QListWidget::item:selected {{ background: {theme.BLUE_SOFT}; color: {theme.INK}; }}"
        )
        self.steps_list.currentRowChanged.connect(self.go_step)
        for index, step in enumerate(self._steps, 1):
            self.steps_list.addItem(QListWidgetItem(f"{index}.  {step.title}"))
        card.add(self.steps_list, 1)
        self.call_timer_label = hint("No call in progress")
        card.add(self.call_timer_label)
        return card

    def _build_guide(self) -> Card:
        card = Card("Script Guide")
        self.guide_title = section_heading("")
        self.guide = QTextBrowser()
        self.guide.setOpenExternalLinks(True)
        self.guide.setStyleSheet(
            f"QTextBrowser {{ border: 1px solid {theme.BORDER}; border-radius: 6px;"
            f" padding: 8px; background: {theme.CARD}; }}")
        card.add(self.guide_title)
        card.add(self.guide, 1)
        self.prev_step_button = button("‹  Previous Step")
        self.next_step_button = button("Next Step  ›", "Primary")
        self.prev_step_button.clicked.connect(lambda: self.go_step(self._step - 1))
        self.next_step_button.clicked.connect(lambda: self.go_step(self._step + 1))
        nav = QHBoxLayout()
        nav.addWidget(self.prev_step_button)
        nav.addStretch(1)
        nav.addWidget(self.next_step_button)
        card.add_layout(nav)
        return card

    def _build_objections(self) -> Card:
        card = Card("Objection Handling")
        self.objection_picker = QComboBox()
        self.objection_picker.currentIndexChanged.connect(self._show_objection)
        card.add(self.objection_picker)
        self.objection_view = QTextBrowser()
        self.objection_view.setStyleSheet(
            f"QTextBrowser {{ border: 1px solid {theme.BORDER}; border-radius: 6px;"
            f" padding: 8px; background: {theme.CARD}; }}")
        card.add(self.objection_view, 1)
        return card

    def _build_notes(self) -> Card:
        card = Card("Call Notes")
        self.notes = QPlainTextEdit()
        self.notes.setPlaceholderText("Add notes about this call…")
        self.notes.setFixedHeight(70)
        card.add(self.notes)
        self.outcome = QComboBox()
        self.outcome.addItems(CALL_OUTCOMES)
        self.end_button = button("✕  End Call", "Danger")
        self.followup_button = button("🗓  Schedule Follow Up")
        self.end_button.clicked.connect(self.end_call)
        self.followup_button.clicked.connect(self.schedule_followup)
        line = QHBoxLayout()
        line.addWidget(Field("Outcome", self.outcome), 2)
        line.addStretch(1)
        line.addWidget(self.followup_button)
        line.addWidget(self.end_button)
        card.add_layout(line)
        return card

    # -- data --------------------------------------------------------------
    def refresh(self) -> None:
        self._queue = self.state.callable_leads()
        current = self.queue_picker.currentIndex()
        self.queue_picker.blockSignals(True)
        self.queue_picker.clear()
        for lead in self._queue:
            b = lead.business
            phone = (b.phones[0] if b.phones else b.phone) or "no number"
            mark = "✔ " if lead.call_status else ""
            self.queue_picker.addItem(f"{mark}{b.name}  —  {phone}")
        self.queue_picker.blockSignals(False)
        if self._queue:
            self.queue_picker.setCurrentIndex(min(max(current, 0), len(self._queue) - 1))
            self._pick_from_queue(self.queue_picker.currentIndex())
        else:
            self._lead = None
            self.row_name.set_value("—")
            self.row_phone.set_value("—")
            self.row_website.set_value("—")
            self._load_objections()
            self.go_step(0)

    def _pick_from_queue(self, index: int) -> None:
        if not (0 <= index < len(self._queue)):
            return
        # Keep whatever was typed against the lead we are leaving.
        if self._lead is not None:
            self._lead.notes = self.notes.toPlainText()
        self._lead = self._queue[index]
        b = self._lead.business
        self.row_name.set_value(b.name or "—")
        self.row_phone.set_value((b.phones[0] if b.phones else b.phone) or "—")
        self.row_contact.set_value(", ".join(b.contact_names) or "Owner / Manager")
        self.row_website.set_value(b.website or "no website")
        self.notes.setPlainText(self._lead.notes)
        self._load_objections()
        self.go_step(0)
        if self._call_started is None:
            self._call_started = datetime.now()
        self.call_timer_label.setText(f"Started {self._call_started:%I:%M %p}")

    def _load_objections(self) -> None:
        business = self._lead.business if self._lead else None
        self._objections: List[ObjectionCard] = objection_cards(business)
        self.objection_picker.blockSignals(True)
        self.objection_picker.clear()
        for card in self._objections:
            self.objection_picker.addItem(card.label)
        self.objection_picker.blockSignals(False)
        self._show_objection(0)

    def _show_objection(self, index: int) -> None:
        if not getattr(self, "_objections", None) or not (0 <= index < len(self._objections)):
            self.objection_view.setHtml("")
            return
        card = self._objections[index]
        html = [
            f'<p style="color:{theme.RED};font-weight:600;margin:0 0 6px 0">'
            f'Objection: “{card.label}”</p>',
            f'<p style="margin:0 0 10px 0"><b>Response:</b> {card.response}</p>',
            f'<p style="margin:0 0 10px 0;color:{theme.INK_SOFT}">'
            f'<b>Next action:</b> {card.next_action}</p>',
        ]
        if card.fallback:
            html.append(
                f'<p style="margin:0;color:{theme.MUTED}"><b>If they still push back:</b> '
                f'{card.fallback}</p>')
        self.objection_view.setHtml("".join(html))

    def go_step(self, index: int) -> None:
        if not self._steps:
            return
        self._step = max(0, min(index, len(self._steps) - 1))
        step = self._steps[self._step]
        self.guide_title.setText(f"{self._step + 1}.  {step.title.upper()}")
        self.guide.setMarkdown(self._personalise(step.body))
        if self.steps_list.currentRow() != self._step:
            self.steps_list.blockSignals(True)
            self.steps_list.setCurrentRow(self._step)
            self.steps_list.blockSignals(False)
        self.prev_step_button.setEnabled(self._step > 0)
        self.next_step_button.setEnabled(self._step < len(self._steps) - 1)

    def _personalise(self, text: str) -> str:
        """Swap the script's [Business] style placeholders for the real name."""
        if self._lead is None:
            return text
        b = self._lead.business
        replacements = {
            "[Business]": b.name or "[Business]",
            "[Business Name]": b.name or "[Business Name]",
            "[business]": b.name or "[business]",
            "[Name]": ", ".join(b.contact_names) or "[Name]",
            "[City]": (b.address.split(",")[1].strip()
                       if b.address.count(",") >= 1 else "[City]"),
        }
        for needle, value in replacements.items():
            text = text.replace(needle, value)
        return text

    # -- actions -----------------------------------------------------------
    def mark_complete(self) -> None:
        if self._lead is None:
            return
        self._lead.call_status = "called"
        self._lead.notes = self.notes.toPlainText()
        self._lead.history.append(
            f"{datetime.now():%Y-%m-%d %H:%M} — call completed ({self.outcome.currentText()})")
        self.state.log(
            "call",
            f"{self._lead.business.name}: {self.outcome.currentText()}"
            + (f" — {self._lead.notes.splitlines()[0]}" if self._lead.notes.strip() else ""))
        index = self.queue_picker.currentIndex()
        self.refresh()
        if index + 1 < self.queue_picker.count():
            self.queue_picker.setCurrentIndex(index + 1)

    def end_call(self) -> None:
        self._call_started = None
        self.call_timer_label.setText("No call in progress")
        if self._lead is not None:
            self._lead.notes = self.notes.toPlainText()
            self.state.log("call", f"{self._lead.business.name}: call ended")

    def schedule_followup(self) -> None:
        if self._lead is None:
            return
        when, ok = QInputDialog.getText(
            self, "Schedule follow up",
            "When should this business be called back?", QLineEdit.Normal,
            "Tuesday morning")
        if not ok or not when.strip():
            return
        self._lead.call_status = "follow-up"
        self._lead.history.append(f"{datetime.now():%Y-%m-%d %H:%M} — follow up: {when.strip()}")
        self.state.log("call", f"{self._lead.business.name}: follow up {when.strip()}")
        QMessageBox.information(
            self, "Follow up noted",
            f"{self._lead.business.name} is marked for a follow-up {when.strip()}.\n"
            "It stays in the call queue and shows a ✔ in the picker.")
        self.refresh()


# ===========================================================================
#  The page itself
# ===========================================================================
class OutreachPage(Page):
    navigate_requested = Signal(str)
    heading = "Contacts & Outreach"

    def __init__(self, state, parent=None) -> None:
        super().__init__(state, parent)
        self.root().addWidget(title("4.  OUTREACH  —  EMAIL CAMPAIGNS & CALL ASSISTANT"))
        self.tabs = QTabWidget()
        self.dashboard = OutreachDashboard(state)
        self.campaigns = EmailCampaigns(state)
        self.calls = CallScripts(state)
        self.dashboard.navigate_requested.connect(self.navigate_requested)
        self.tabs.addTab(self.dashboard, "Outreach Dashboard")
        self.tabs.addTab(self.campaigns, "Email Campaigns")
        self.tabs.addTab(self.calls, "Call Scripts")
        self.root().addWidget(self.tabs, 1)

    def on_show(self) -> None:
        self.dashboard.refresh()
        self.campaigns.refresh()
        self.calls.refresh()

    def on_close(self) -> None:
        self.campaigns.on_close()


def compose(lead: Lead, pipeline, *, template=None, image: str = "", subject: str = "",
            include_audit: bool = True, unsubscribe_for: str = "", outreach=None,
            token: str = ""):
    """Build one business's email the same way for preview, test, send and queue.

    With ``outreach`` the message also gets its tracking token, Message-ID and
    tracked links; with a website score it quotes the score and (when the
    report was hosted) links to it.
    """
    from tracking import new_token

    token = token or (new_token() if outreach is not None else "")
    result = lead.site_result
    audit_url = ""
    if include_audit and outreach is not None and lead.site_score is not None:
        audit_url = outreach.audit_link(lead.business, token)
    message = pipeline.build_message(
        lead.business, industry_key=template or None,
        hero_image=lead.business.hero_image or image,
        unsubscribe_for=unsubscribe_for,
        site_score=lead.site_score if include_audit else None,
        audit_url=audit_url,
        site_problems=result.summary(3) if include_audit and result is not None else "")
    if subject:
        message.subject = subject.replace("{business}", lead.business.name)
    if outreach is not None:
        outreach.prepare(message, token=token)
    return message
