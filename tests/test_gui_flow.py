"""End-to-end tests that drive the desktop window itself, in demo mode.

These build the real MainWindow offscreen and click through the same flow a
user would: search, select, scan, export, compose. Nothing touches the network,
a browser, or SMTP.
"""

from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6", reason="the desktop app needs PySide6")

from PySide6.QtCore import QEventLoop, QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from gui.app import build_app, selftest  # noqa: E402


@pytest.fixture(scope="session")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def isolated_dirs(tmp_path, monkeypatch):
    monkeypatch.setenv("LLSP_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("LLSP_DATA_DIR", str(tmp_path / "appdata"))


class SilentMessageBox:
    """Stands in for QMessageBox: records what was asked, answers, returns.

    A real modal blocks the event loop forever with nobody there to click it.
    Prompts are answered "yes", so the tests follow the path a user who
    confirms would take.
    """

    Yes = QMessageBox.Yes
    No = QMessageBox.No
    Ok = QMessageBox.Ok
    Cancel = QMessageBox.Cancel
    calls: list = []
    answer = QMessageBox.Yes

    @classmethod
    def _record(cls, kind, args):
        cls.calls.append((kind, [arg for arg in args if isinstance(arg, str)]))

    @classmethod
    def information(cls, *args, **kwargs):
        cls._record("information", args)
        return cls.Ok

    @classmethod
    def warning(cls, *args, **kwargs):
        cls._record("warning", args)
        return cls.Ok

    @classmethod
    def critical(cls, *args, **kwargs):
        cls._record("critical", args)
        return cls.Ok

    @classmethod
    def question(cls, *args, **kwargs):
        cls._record("question", args)
        return cls.answer


@pytest.fixture(autouse=True)
def no_modal_dialogs(monkeypatch):
    """Swap QMessageBox out in every page module for the duration of a test."""
    import importlib
    import pkgutil

    import gui.pages

    SilentMessageBox.calls = []
    SilentMessageBox.answer = QMessageBox.Yes
    modules = [gui.pages]
    for info in pkgutil.iter_modules(gui.pages.__path__):
        modules.append(importlib.import_module(f"gui.pages.{info.name}"))
    for module in modules:
        if hasattr(module, "QMessageBox"):
            monkeypatch.setattr(module, "QMessageBox", SilentMessageBox)
    return SilentMessageBox


@pytest.fixture
def window(qapp, tmp_path):
    _app, window = build_app([])
    window.state.settings["demo_mode"] = True
    window.state.settings["data_root"] = str(tmp_path / "exports")
    window.resize(1280, 820)
    window.show()
    yield window
    for page in window.pages.values():
        page.on_close()
    window.close()


def pump(msecs: int = 30) -> None:
    loop = QEventLoop()
    QTimer.singleShot(msecs, loop.quit)
    loop.exec()


def drain(runner, timeout_ms: int = 60000) -> None:
    waited = 0
    while runner.running and waited < timeout_ms:
        pump(50)
        waited += 50
    pump(100)
    assert not runner.running, "job did not finish in time"


def run_search(window, terms="Roofing Contractors, Plumbers") -> None:
    dashboard = window.pages["dashboard"]
    dashboard.location.setText("Columbus, Ohio, USA")
    dashboard.industry.setCurrentText(terms)
    dashboard.start()
    drain(dashboard.runner)


# --------------------------------------------------------------------------- #
#  shell
# --------------------------------------------------------------------------- #
def test_every_sidebar_destination_opens(window):
    for key in window.sidebar.keys():
        window.go_to(key)
        pump(10)
        assert window.stack.currentWidget() is window.pages[key]


def test_selftest_entry_point_passes():
    assert selftest([]) == 0


# --------------------------------------------------------------------------- #
#  search
# --------------------------------------------------------------------------- #
def test_search_fills_a_tab_per_industry(window):
    run_search(window)
    dashboard = window.pages["dashboard"]

    assert window.state.industries() == ["Roofing Contractors", "Plumbers"]
    assert dashboard.tabs.count() == 2
    assert dashboard.stat_industries.value.text() == "2"
    assert dashboard.progress.value() == 100
    assert "Completed" in dashboard.stat_status.value.text()
    # Each industry produced its own set of businesses.
    assert len(window.state.leads) == 10
    assert len(dashboard._rows) == 5  # only the visible tab's rows


def test_search_writes_a_listings_csv(window, tmp_path):
    run_search(window, "Roofing Contractors")
    exports = list((tmp_path / "exports").rglob("listings*.csv"))
    assert exports, "the run should have exported its listings"
    assert "Roofing" in exports[0].read_text(encoding="utf-8")


def test_empty_industry_field_is_refused(window, no_modal_dialogs):
    dashboard = window.pages["dashboard"]
    dashboard.industry.setCurrentText("   ")
    dashboard.start()
    assert not dashboard.runner.running
    assert any(kind == "warning" for kind, _text in no_modal_dialogs.calls)


def test_results_appear_while_the_search_is_still_running(window):
    """Rows land in the table as they are found, not only at the end."""
    dashboard = window.pages["dashboard"]
    dashboard.location.setText("Columbus, Ohio, USA")
    dashboard.industry.setCurrentText("Roofing Contractors")
    dashboard.start()

    seen_early = 0
    waited = 0
    while dashboard.runner.running and waited < 30000:
        pump(50)
        waited += 50
        if window.state.leads and dashboard.runner.running:
            seen_early = len(window.state.leads)
            break
    drain(dashboard.runner)

    assert seen_early > 0, "no rows arrived before the run finished"
    assert len(window.state.leads) == 5
    # The end-of-industry sweep must not duplicate the streamed rows.
    assert len({lead.key for lead in window.state.leads}) == 5


def test_stopping_a_search_keeps_the_rows_already_found(window):
    dashboard = window.pages["dashboard"]
    dashboard.location.setText("Columbus, Ohio, USA")
    dashboard.industry.setCurrentText("Roofing Contractors, Plumbers")
    dashboard.start()

    waited = 0
    while dashboard.runner.running and waited < 30000:
        pump(50)
        waited += 50
        if window.state.leads:
            dashboard.stop()
            break
    drain(dashboard.runner)

    kept = len(window.state.leads)
    assert kept > 0, "stopping threw away everything the search had found"
    assert "Stopped" in dashboard.stat_status.value.text()
    assert any("stopped by user" in line for line in window.state.log_lines)


def test_select_all_flows_into_the_scraper(window):
    run_search(window, "Roofing Contractors")
    dashboard = window.pages["dashboard"]
    dashboard._set_all(True)
    pump(10)

    assert len(window.state.selected_leads()) == 5
    assert dashboard.next_button.isEnabled()
    assert "(5 Selected)" in dashboard.next_button.text()

    window.go_to("scraper")
    assert len(window.pages["scraper"]._targets) == 5


# --------------------------------------------------------------------------- #
#  website scan
# --------------------------------------------------------------------------- #
def test_scan_populates_contacts_and_insight_counts(window):
    run_search(window, "Roofing Contractors")
    window.pages["dashboard"]._set_all(True)
    window.go_to("scraper")

    scraper = window.pages["scraper"]
    scraper.start()
    drain(scraper.runner)

    scanned = window.state.scanned_leads()
    assert len(scanned) == 5
    assert any(lead.business.emails for lead in scanned)
    # The Live Progress panel adds up what the scan found.
    assert scraper.ov_completed.value.text() == "5"
    assert int(scraper.ov_points.value.text()) > 0
    assert scraper.progress.value() == 100
    # Category counts come off a business that actually had data.
    with_data = [lead for lead in scanned if lead.business.insights]
    assert with_data and with_data[0].business.insights["services"] > 0


def test_scan_can_be_stopped_midway(window):
    run_search(window, "Roofing Contractors")
    window.pages["dashboard"]._set_all(True)
    window.go_to("scraper")

    scraper = window.pages["scraper"]
    scraper.start()
    pump(120)
    scraper.stop()
    drain(scraper.runner)

    assert not scraper.runner.running
    assert scraper.start_button.isEnabled()  # the page is usable again


def test_scan_pause_toggles_the_control(window):
    run_search(window, "Roofing Contractors")
    window.pages["dashboard"]._set_all(True)
    window.go_to("scraper")
    scraper = window.pages["scraper"]
    scraper.start()
    pump(60)

    scraper.toggle_pause()
    assert scraper.runner.control.paused
    assert "Resume" in scraper.pause_button.text()
    scraper.toggle_pause()
    assert not scraper.runner.control.paused

    scraper.stop()
    drain(scraper.runner)


# --------------------------------------------------------------------------- #
#  grids
# --------------------------------------------------------------------------- #
def test_listings_filter_and_search_narrow_the_grid(window):
    run_search(window)
    window.go_to("listings")
    panel = window.pages["listings"].listings

    assert len(panel.matching()) == 10
    panel.search.setText("Plumber")
    assert panel.matching()
    assert all("plumber" in lead.business.name.lower()
               for lead in panel.matching())

    panel.search.clear()
    panel.filter.setCurrentIndex(1)  # "Has email" — nothing is scanned yet
    assert panel.matching() == []


def test_listings_pagination_splits_the_rows(window):
    run_search(window)
    window.go_to("listings")
    panel = window.pages["listings"].listings
    panel.page_size.setCurrentText("25")
    panel.refresh()
    assert panel.page_label.text() == "1 / 1"

    panel.page_size.setCurrentText("All")
    panel.refresh()
    assert len(panel._visible) == 10


def test_selecting_in_one_grid_shows_in_the_other(window):
    """Both grids read their ticks from the shared leads, not a stale copy."""
    run_search(window, "Roofing Contractors")
    window.go_to("listings")
    page = window.pages["listings"]
    listings, results = page.listings, page.results

    listings._set_all(True)
    pump(20)
    assert len(window.state.selected_leads()) == 5
    assert len(results.table.checked_rows()) == len(results._visible) == 5

    # Un-ticking in the second grid must not be undone by the first one's
    # stale view when it syncs back.
    results.table.set_all_checked(False)
    pump(20)
    assert window.state.selected_leads() == []
    assert listings.table.checked_rows() == []


def test_imported_leads_keep_their_emailed_status(window, tmp_path):
    import csv

    import data_store

    path = tmp_path / "previous.csv"
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(data_store.LISTING_FIELDS),
                                extrasaction="ignore", restval="")
        writer.writeheader()
        writer.writerow({"name": "Already Contacted", "phone": "(614) 555-0100",
                         "emailed": "yes", "emailed_to": "hi@example.com"})
        writer.writerow({"name": "Never Contacted", "phone": "(614) 555-0101"})

    tools = window.pages["tools"]
    tools.import_path.setText(str(path))
    tools._load_csv()

    by_name = {lead.business.name: lead for lead in window.state.leads}
    assert by_name["Already Contacted"].business.emailed is True
    assert by_name["Never Contacted"].business.emailed is False
    # The contacted one is kept out of the call queue.
    queue = [lead.business.name for lead in window.state.callable_leads()]
    assert queue == ["Never Contacted"]


def test_data_results_export_writes_every_matching_row(window, tmp_path, monkeypatch):
    run_search(window, "Roofing Contractors")
    window.pages["dashboard"]._set_all(True)
    window.go_to("scraper")
    window.pages["scraper"].start()
    drain(window.pages["scraper"].runner)

    target = tmp_path / "results.xlsx"
    monkeypatch.setattr(
        "gui.pages.listings.QFileDialog.getSaveFileName",
        staticmethod(lambda *args, **kwargs: (str(target), "")))

    panel = window.pages["listings"].results
    panel.refresh()
    panel.export("xlsx")
    assert target.exists() and target.stat().st_size > 0


# --------------------------------------------------------------------------- #
#  outreach
# --------------------------------------------------------------------------- #
def test_recipients_are_the_leads_with_an_email(window):
    run_search(window, "Roofing Contractors")
    window.pages["dashboard"]._set_all(True)
    window.go_to("scraper")
    window.pages["scraper"].start()
    drain(window.pages["scraper"].runner)

    window.go_to("outreach")
    campaigns = window.pages["outreach"].campaigns
    assert campaigns._recipients
    assert all(lead.business.has_email for lead in campaigns._recipients)


def test_dry_run_composes_without_sending(window, no_modal_dialogs):
    run_search(window, "Roofing Contractors")
    window.pages["dashboard"]._set_all(True)
    window.go_to("scraper")
    window.pages["scraper"].start()
    drain(window.pages["scraper"].runner)

    window.go_to("outreach")
    campaigns = window.pages["outreach"].campaigns
    campaigns.send_method.setCurrentIndex(1)  # dry run
    campaigns.delay.setValue(0)
    no_modal_dialogs.answer = QMessageBox.No  # "run the dry run anyway"
    campaigns.send()
    drain(campaigns.runner)

    assert window.state.campaign_stats["sent"] == 0
    assert not any(lead.business.emailed for lead in window.state.leads)
    assert any("DRY RUN" in line for line in window.state.log_lines)
    # The result says plainly that nothing went out, instead of "sent 0".
    assert any("nothing was sent" in " ".join(texts).lower()
               for kind, texts in no_modal_dialogs.calls if kind == "information")
    counts = campaigns.monitor.counts
    assert counts["dry_run"] > 0 and counts["sent"] == 0


def test_send_with_dry_run_selected_offers_to_send_for_real(window, no_modal_dialogs):
    run_search(window, "Roofing Contractors")
    window.pages["dashboard"]._set_all(True)
    window.go_to("scraper")
    window.pages["scraper"].start()
    drain(window.pages["scraper"].runner)

    window.go_to("outreach")
    campaigns = window.pages["outreach"].campaigns
    campaigns.send_method.setCurrentIndex(1)  # the saved default
    campaigns.auto_previews.setChecked(False)
    campaigns.delay.setValue(0)
    campaigns.send()  # answered "Yes — send for real"
    drain(campaigns.runner)

    assert campaigns.send_method.currentIndex() == 0
    assert window.state.settings["dry_run"] is False
    sent = window.state.campaign_stats["sent"]
    assert sent > 0
    assert campaigns.monitor.counts["sent"] == sent
    assert campaigns.monitor.table.rowCount() >= sent


def test_send_cancelled_at_the_dry_run_prompt_sends_nothing(window, no_modal_dialogs):
    run_search(window, "Roofing Contractors")
    window.pages["dashboard"]._set_all(True)
    window.go_to("outreach")
    campaigns = window.pages["outreach"].campaigns
    campaigns.send_method.setCurrentIndex(1)
    no_modal_dialogs.answer = QMessageBox.Cancel
    campaigns.send()

    assert not campaigns.runner.running
    assert window.state.campaign_stats["sent"] == 0


def test_test_email_goes_to_you_without_touching_the_campaign(window):
    run_search(window, "Roofing Contractors")
    window.pages["dashboard"]._set_all(True)
    window.go_to("scraper")
    window.pages["scraper"].start()
    drain(window.pages["scraper"].runner)

    window.go_to("outreach")
    campaigns = window.pages["outreach"].campaigns
    campaigns.send_method.setCurrentIndex(0)  # even with "Send for real" chosen
    campaigns.auto_previews.setChecked(False)
    campaigns.test_email.setText("me@example.com")
    campaigns.send_test()
    drain(campaigns.runner)

    assert window.state.campaign_stats["sent"] == 0
    assert not any(lead.business.emailed for lead in window.state.leads)
    assert any("TEST → me@example.com" in line for line in window.state.log_lines)
    assert window.state.settings.get("test_email") == "me@example.com"


def test_call_scripts_walk_the_pitch(window):
    run_search(window, "Roofing Contractors")
    window.go_to("outreach")
    calls = window.pages["outreach"].calls

    assert calls.queue_picker.count() == 5
    assert calls._steps
    first = calls.guide_title.text()
    calls.go_step(1)
    assert calls.guide_title.text() != first
    assert calls.objection_picker.count() > 0
    assert "{" not in calls.objection_view.toPlainText()


def test_marking_a_call_complete_logs_it(window):
    run_search(window, "Roofing Contractors")
    window.go_to("outreach")
    calls = window.pages["outreach"].calls
    calls.notes.setPlainText("Asked me to call back Tuesday.")
    calls.mark_complete()

    assert any(lead.call_status == "called" for lead in window.state.leads)
    assert any("call" in line for line in window.state.log_lines)


# --------------------------------------------------------------------------- #
#  settings
# --------------------------------------------------------------------------- #
def test_settings_page_saves_and_reloads(window, tmp_path):
    settings = window.pages["settings"]
    settings.from_email.setText("someone@example.com")
    settings.headless.setChecked(False)
    settings.save()

    assert window.state.settings["from_email"] == "someone@example.com"
    assert window.state.settings["headless"] is False
    from gui import settings_store

    assert settings_store.load()["from_email"] == "someone@example.com"


def test_password_is_never_written_to_disk(window):
    settings = window.pages["settings"]
    settings.password.setText("hunter2-app-specific")
    settings.save()

    from gui import settings_store

    stored = settings_store.config_path().read_text(encoding="utf-8")
    assert "hunter2" not in stored
    assert window.state.password == "hunter2-app-specific"


# --------------------------------------------------------------------------- #
#  lead pipeline: batch searches, scoring, scheduling, follow-ups
# --------------------------------------------------------------------------- #
def _emailed_leads(window):
    run_search(window, "Roofing Contractors")
    window.pages["dashboard"]._set_all(True)
    window.go_to("scraper")
    window.pages["scraper"].start()
    drain(window.pages["scraper"].runner)


def test_batch_search_runs_every_term_in_every_place(window):
    dashboard = window.pages["dashboard"]
    dashboard.location.setText("43215; 43004")
    dashboard.industry.setCurrentText("Roofing Contractors, Plumbers")
    dashboard.start()
    drain(dashboard.runner)

    keys = set(dashboard._industry_progress)
    assert keys == {"Roofing Contractors @ 43215", "Roofing Contractors @ 43004",
                    "Plumbers @ 43215", "Plumbers @ 43004"}
    assert dashboard.progress.value() == 100
    assert window.state.settings["locations"] == "43215; 43004"


def test_score_websites_fills_site_and_lead_scores(window):
    run_search(window, "Roofing Contractors")
    dashboard = window.pages["dashboard"]
    dashboard._set_all(True)
    dashboard.score_websites()
    drain(dashboard.runner)

    scored = [lead for lead in window.state.leads if lead.site_score is not None]
    assert scored
    stored = window.state.db.get(scored[0].key)
    assert stored["site_score"] == scored[0].site_score
    assert stored["lead_score"] is not None
    headers = [dashboard.table.horizontalHeaderItem(c).text()
               for c in range(dashboard.table.columnCount())]
    assert "Site Score" in headers and "Lead Score" in headers


def test_real_send_is_recorded_and_never_repeated(window):
    _emailed_leads(window)
    window.go_to("outreach")
    campaigns = window.pages["outreach"].campaigns
    campaigns.send_method.setCurrentIndex(0)
    campaigns.auto_previews.setChecked(False)
    campaigns.delay.setValue(0)
    window.state.settings["warmup_enabled"] = False
    campaigns.send()
    drain(campaigns.runner)
    sent = window.state.campaign_stats["sent"]
    assert sent > 0
    db = window.state.db
    assert db.counts()["emailed"] == sent
    assert db.sent_on(__import__("datetime").datetime.now()) == sent

    # The same people again: everyone is skipped, nobody is emailed twice.
    campaigns.send()
    drain(campaigns.runner)
    assert db.counts()["messages"] == sent
    assert db.counts()["emailed"] == sent

    window.go_to("pipeline")
    page = window.pages["pipeline"]
    page.refresh()
    assert page.table.rowCount() >= sent
    assert page.tiles["emailed"].value.text() == str(sent)


def test_due_followups_go_out_in_the_same_thread(window):
    from datetime import datetime, timedelta

    from gui.pages.pipeline_page import send_scheduled

    _emailed_leads(window)
    window.go_to("outreach")
    campaigns = window.pages["outreach"].campaigns
    campaigns.send_method.setCurrentIndex(0)
    campaigns.auto_previews.setChecked(False)
    campaigns.delay.setValue(0)
    window.state.settings["warmup_enabled"] = False
    campaigns.send()
    drain(campaigns.runner)
    db = window.state.db
    first = db.counts()["messages"]
    assert first > 0

    settings = dict(window.state.settings, email_delay=0, warmup_enabled=False)
    outreach = window.state.outreach()
    pipeline = window.state.make_pipeline()
    outreach.attach(pipeline)
    from send_schedule import SendPlan

    later = datetime.now() + timedelta(days=4)
    result = send_scheduled(db, outreach, pipeline, SendPlan.from_settings(settings), "",
                            settings, followups=True, queued=False,
                            ignore_window=True, progress=lambda _m: None, now=later)
    assert result["sent"] == first
    steps = {m["step"] for key in [r["key"] for r in db.leads()]
             for m in db.messages_for(key)}
    assert steps == {0, 1}
    followup = [m for r in db.leads() for m in db.messages_for(r["key"]) if m["step"] == 1][0]
    assert followup["subject"].startswith("Re: ")


def test_replied_leads_get_no_followups(window):
    from datetime import datetime, timedelta

    import followups

    _emailed_leads(window)
    window.go_to("outreach")
    campaigns = window.pages["outreach"].campaigns
    campaigns.send_method.setCurrentIndex(0)
    campaigns.auto_previews.setChecked(False)
    campaigns.delay.setValue(0)
    window.state.settings["warmup_enabled"] = False
    campaigns.send()
    drain(campaigns.runner)
    db = window.state.db
    rows = db.leads(statuses=["emailed"])
    db.set_status(rows[0]["key"], "replied")
    due = followups.due_followups(db, days=[3, 7], now=datetime.now() + timedelta(days=4))
    assert rows[0]["key"] not in {item.lead_key for item in due}
    assert len(due) == len(rows) - 1


def test_schedule_queues_and_autopilot_sends_them(window):
    _emailed_leads(window)
    window.go_to("outreach")
    campaigns = window.pages["outreach"].campaigns
    campaigns.schedule()
    db = window.state.db
    queued = len(db.leads(statuses=["queued"]))
    assert queued > 0

    window.state.settings.update(email_delay=0, warmup_enabled=False)
    window.go_to("pipeline")
    page = window.pages["pipeline"]
    page.run(queued=True, followups=False, ignore_window=True)
    drain(page.runner)
    assert len(db.leads(statuses=["queued"])) == 0
    assert db.counts()["emailed"] == queued


def test_warmup_caps_a_new_address(window):
    _emailed_leads(window)
    window.go_to("outreach")
    campaigns = window.pages["outreach"].campaigns
    campaigns.send_method.setCurrentIndex(0)
    campaigns.auto_previews.setChecked(False)
    campaigns.delay.setValue(0)
    window.state.settings.update(warmup_enabled=True, warmup_start=1, warmup_step=0)
    campaigns.send()  # "Yes" queues the rest for later
    drain(campaigns.runner)
    db = window.state.db
    assert db.counts()["emailed"] == 1
    assert len(db.leads(statuses=["queued"])) >= 1


def test_settings_save_follow_up_and_schedule_choices(window):
    window.go_to("settings")
    page = window.pages["settings"]
    page.followup_day_1.setValue(2)
    page.followup_day_2.setValue(0)
    page.followup_text_1.setPlainText("Hi {first_name}, any thoughts?")
    page.window_start.setValue(8)
    page.send_day_boxes[5].setChecked(True)
    page.save()
    s = window.state.settings
    assert s["followup_days"] == [2]
    assert s["followup_templates"][0] == "Hi {first_name}, any thoughts?"
    assert s["send_window_start"] == 8
    assert 5 in s["send_days"]
    assert window.state.outreach().templates()[1]  # blank falls back to the default
