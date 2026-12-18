"""Settings tab and status text tests, run offscreen without showing a window."""
import json
import logging
import os
import sys
import tempfile
import time
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import QPoint, QRect, QSize, Qt, QTimer  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import battery_plug_guard as core  # noqa: E402
import battery_plug_app as app  # noqa: E402
import guard_engine as ge  # noqa: E402
import mac_dialogs  # noqa: E402
import mac_effects  # noqa: E402
import mac_ui  # noqa: E402


class AppTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qapp = QApplication.instance() or QApplication([])

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name)
        for module, name, value in (
            (core, "CONFIG_PATH", base / "config.json"),
            (core, "STATE_PATH", base / "state.json"),
            (ge, "ACTIVITY_PATH", base / "activity.jsonl"),
            (ge, "HEALTH_PATH", base / "battery-health.csv"),
            (ge, "DAILY_HEALTH_PATH", base / "daily-health.csv"),
            (ge, "REPORT_PATH", base / "health-report.md"),
        ):
            original = getattr(module, name)
            self.addCleanup(setattr, module, name, original)
            setattr(module, name, value)
        cfg = {
            **core.DEFAULTS,
            "plug": {**core.DEFAULTS["plug"], "username": "me@example.com", "password": "old-plain"},
        }
        core.CONFIG_PATH.write_text(json.dumps(cfg), encoding="utf-8")
        self.tab = app.SettingsTab()

    def saved_config(self):
        return json.loads(core.CONFIG_PATH.read_text(encoding="utf-8"))

    def test_old_plain_password_loads_and_is_encrypted_on_save(self):
        self.assertEqual(self.tab.password.text(), "old-plain")
        self.tab.save()
        saved = self.saved_config()
        self.assertTrue(saved["plug"]["password"].startswith(core.SECRET_PREFIX))
        self.assertNotIn("old-plain", saved["plug"]["password"])
        self.assertIsNone(core.validate_config(core.load_config(core.CONFIG_PATH)))
        self.tab.load()
        self.assertEqual(self.tab.password.text(), "old-plain")

    def test_settings_round_trip_new_fields(self):
        self.tab.interval.setValue(120)
        self.tab.currency.setText("$")
        self.tab.rate.setValue(7.5)
        self.tab.alert_sound.setChecked(False)
        self.tab.notify_switches.setChecked(True)
        self.tab.keep_sleep.setChecked(True)
        self.tab.save()
        saved = self.saved_config()
        self.assertEqual(saved["battery"]["interval_seconds"], 120)
        self.assertEqual(saved["power"], {"rate": 7.5, "currency": "$"})
        self.assertEqual(saved["notifications"], {"sound": False, "switches": True})
        self.assertTrue(saved["battery"]["keep_limit_sleep"])
        self.assertEqual(self.tab.rate.prefix(), "$")
        self.tab.interval.setValue(60)
        self.tab.keep_sleep.setChecked(False)
        self.tab.load()
        self.assertEqual(self.tab.interval.value(), 120)
        self.assertEqual(self.tab.currency.text(), "$")
        self.assertFalse(self.tab.alert_sound.isChecked())
        self.assertTrue(self.tab.notify_switches.isChecked())
        self.assertTrue(self.tab.keep_sleep.isChecked())
        self.assertFalse(self.tab.protect_on.isEnabled())
        self.assertFalse(self.tab.protect.isEnabled())

    def test_keep_limit_sleep_toggles_the_protect_threshold(self):
        self.assertTrue(self.tab.protect.isEnabled())
        self.tab.keep_sleep.setChecked(True)
        self.assertFalse(self.tab.protect_on.isEnabled())
        self.assertFalse(self.tab.protect.isEnabled())
        self.tab.keep_sleep.setChecked(False)
        self.assertTrue(self.tab.protect_on.isEnabled())
        self.assertTrue(self.tab.protect.isEnabled())

    def test_invalid_settings_are_not_saved(self):
        self.tab.on_at.setValue(78)
        self.tab.save()
        self.assertIn("5% below", self.tab.result.text())
        self.assertEqual(self.saved_config()["plug"]["password"], "old-plain")
        self.tab.on_at.setValue(30)
        self.tab.currency.setText("")
        self.tab.save()
        self.assertIn("currency symbol", self.tab.result.text())
        self.tab.currency.setText("$")
        self.tab.host.setText("999.1.1.1")
        self.tab.save()
        self.assertIn("IP address", self.tab.result.text())

    def test_settings_outside_the_form_are_checked_before_saving(self):
        cfg = self.saved_config()
        cfg["log_level"] = 5  # no Settings field for this; core validation catches it
        core.CONFIG_PATH.write_text(json.dumps(cfg), encoding="utf-8")
        self.tab.load()
        self.tab.save()
        self.assertIn("log_level", self.tab.result.text())
        self.assertEqual(self.saved_config()["log_level"], 5)
        self.assertFalse(core.CONFIG_PATH.with_suffix(".json.tmp").exists())

    def test_test_connection_handles_an_unreadable_config(self):
        core.CONFIG_PATH.write_text("{broken", encoding="utf-8")
        self.tab.test_connection()
        self.assertIn("config.json", self.tab.result.text())
        self.assertTrue(self.tab.test.isEnabled())
        self.assertEqual(self.tab.test.text(), "Test connection")

    def test_non_ascii_digits_are_not_an_ip_address(self):
        self.tab.host.setText("192.168.1.\u00b2")
        self.tab.test_connection()
        self.assertIn("IP address", self.tab.result.text())

    def test_malformed_sections_open_as_defaults_and_are_repaired_by_save(self):
        core.CONFIG_PATH.write_text(json.dumps(
            {"plug": "oops", "battery": [], "gaming": None, "power": 5}), encoding="utf-8")
        tab = app.SettingsTab()
        self.assertFalse(app.is_configured({"plug": "oops"}))
        self.assertEqual(tab.off_at.value(), 80)
        self.assertEqual(tab.host.text(), core.DEFAULTS["plug"]["host"])
        tab.email.setText("me@example.com")
        tab.password.setText("pw")
        tab.save()
        self.assertIn("saved", tab.result.text())
        saved = core.load_config(core.CONFIG_PATH)
        self.assertIsNone(core.validate_config(saved))
        self.assertTrue(saved["plug"]["password"].startswith(core.SECRET_PREFIX))

    def test_test_connection_uses_form_values_without_saving(self):
        seen = []
        original = ge.test_connection
        ge.test_connection = lambda plug, logger: (seen.append(plug), "Connected. Fake.")[1]
        self.addCleanup(setattr, ge, "test_connection", original)
        self.tab.host.setText("192.168.1.77")
        self.tab.password.setText("typed-secret")
        self.tab.test_connection()
        deadline = time.time() + 5
        while time.time() < deadline and "Connected" not in self.tab.result.text():
            self.qapp.processEvents()
            time.sleep(0.01)
        self.assertEqual(self.tab.result.text(), "Connected. Fake. Click Save settings to use this.")
        self.assertTrue(self.tab.test.isEnabled())
        self.assertEqual(self.tab.test.text(), "Test connection")
        self.assertEqual(seen[0]["host"], "192.168.1.77")
        self.assertEqual(seen[0]["password"], "typed-secret")
        self.assertEqual(self.saved_config()["plug"]["password"], "old-plain")

    def test_cloud_option_is_on_for_older_settings_and_can_be_turned_off(self):
        cfg = self.saved_config()
        del cfg["plug"]["cloud"]  # saved by a version without this option
        core.CONFIG_PATH.write_text(json.dumps(cfg), encoding="utf-8")
        self.tab.load()
        self.assertTrue(self.tab.cloud.isChecked())
        self.tab.cloud.setChecked(False)
        self.tab.save()
        self.assertIs(self.saved_config()["plug"]["cloud"], False)
        self.tab.show_test_result("Connected. Fake.")
        self.assertEqual(self.tab.result.text(), "Connected. Fake.")  # nothing left to save

    def test_test_connection_rejects_bad_ip_before_connecting(self):
        original = ge.test_connection
        ge.test_connection = lambda *_: self.fail("should not connect")
        self.addCleanup(setattr, ge, "test_connection", original)
        self.tab.host.setText("not-an-ip")
        self.tab.test_connection()
        self.assertIn("IP address", self.tab.result.text())

    def test_alerts_play_a_sound_and_switch_notes_are_optional(self):
        logger = logging.getLogger("test-ui")
        logger.addHandler(logging.NullHandler())
        logger.propagate = False
        engine = ge.GuardEngine(lambda *_: None, lambda *_: None, lambda *_: None, logger)
        window = app.MainWindow(engine, app.Bridge())
        self.addCleanup(window.tray.hide)
        shown = []
        with mock.patch.object(app.QSystemTrayIcon, "showMessage",
                               lambda _tray, *args: shown.append(args)), \
                mock.patch.object(app.winsound, "MessageBeep") as beep:
            engine.cfg["notifications"] = {"sound": True, "switches": False}
            window.show_alert("Plug not responding", "Can't reach the plug")
            self.assertEqual(beep.call_count, 1)
            self.assertEqual(shown[-1][:2], ("Plug not responding", "Can't reach the plug"))
            engine.cfg["notifications"]["sound"] = False
            window.show_alert("Battery not charging", "Battery is at 30% and not charging.")
            self.assertEqual(beep.call_count, 1)
            shown.clear()
            window._notify_switch({"kind": "on", "text": "Plug turned on"})
            self.assertEqual(shown, [])
            engine.cfg["notifications"]["switches"] = True
            window._notify_switch({"kind": "off", "text": "Plug turned off"})
            window._notify_switch({"kind": "error", "text": "Battery not charging"})
            self.assertEqual([args[1] for args in shown], ["Plug turned off"])
            engine.cfg["notifications"] = "broken"
            self.assertEqual(beep.call_count, 1)
            window.show_alert("Plug not responding", "Can't reach the plug")
            self.assertEqual(beep.call_count, 2)  # defaults back to sound on
            window._notify_switch({"kind": "on", "text": "Plug turned on"})
            self.assertEqual(len(shown), 2)  # and switches off

    def test_reset_cycle_count_asks_before_resetting(self):
        commands = []
        tab = app.HealthTab(commands.append)
        with mock.patch.object(app, "ask", return_value=True):
            tab.reset_cycles.click()
        self.assertEqual(commands, ["reset_cycles"])
        with mock.patch.object(app, "ask", return_value=False):
            tab.reset_cycles.click()
        self.assertEqual(commands, ["reset_cycles"])

    def test_health_tab_shows_the_daily_report_summary(self):
        row = ge.new_daily("2026-12-18", 80, 30)
        row.update(coverage_seconds=13 * 3600, known_seconds=13 * 3600,
                   in_band_seconds=13 * 3600, min_percent=40, max_percent=79,
                   avg_percent=60.0, cycles=0.25)
        ge.record_daily(row)
        ge.HEALTH_PATH.write_text("date,full_charge_mwh,design_mwh\n"
                                  "2026-12-18,58240,70070\n", encoding="utf-8")
        tab = app.HealthTab(lambda _name: None)
        self.assertIn("Routine:", tab.report.text())
        self.assertIn("Battery effect:", tab.report.text())
        snap = {"cycles": 3.48, "cycles_since": "2026-12-16", "health": (58240, 70070)}
        tab.show_state(snap)
        self.assertIn("WORKING", tab.report.text())
        self.assertTrue(ge.REPORT_PATH.exists())
        self.assertIn("daily health report", ge.REPORT_PATH.read_text(encoding="utf-8"))
        texts = [button.text() for page in (tab, app.ReportTab())
                 for button in page.findChildren(app.QPushButton)]
        self.assertIn("View daily report", texts)
        self.assertNotIn("Open report file", texts)  # reports are read inside the app

    def test_health_tab_explains_a_report_write_failure(self):
        tab = app.HealthTab(lambda _name: None)
        with mock.patch.object(ge, "write_report", side_effect=OSError("disk full")):
            tab.show_state({"cycles": 1.0, "cycles_since": "2026-12-16", "health": None})
        self.assertIn("disk full", tab.report.text())

    def write_sample_report_data(self):
        today = app.date.today().isoformat()
        row = ge.new_daily(today, 80, 30)
        row.update(coverage_seconds=13 * 3600, known_seconds=13 * 3600,
                   in_band_seconds=13 * 3600, min_percent=40, max_percent=79,
                   avg_percent=60.0, cycles=0.25)
        ge.record_daily(row)
        ge.HEALTH_PATH.write_text(f"date,full_charge_mwh,design_mwh\n{today},58240,70070\n",
                                  encoding="utf-8")
        core.STATE_PATH.write_text('{"discharged": 348, "cycles_since": "2026-12-16"}',
                                   encoding="utf-8")
        return today

    def test_report_tab_shows_the_full_report_inside_the_app(self):
        today = self.write_sample_report_data()
        tab = app.ReportTab()
        self.assertEqual(tab.routine_badge.text(), "WORKING")
        self.assertEqual(tab.health_badge.text(), "TOO EARLY TO TELL")
        self.assertIn("inside the band", tab.routine_text.text())
        self.assertIn("Wait for about 28 days", tab.health_text.text())
        self.assertEqual(tab.today_title.text(), f"Today so far ({today})")
        self.assertEqual(tab.tile_coverage.value.text(), "13 h")
        self.assertEqual(tab.tile_band.value.text(), "100%")
        self.assertEqual(tab.tile_band.caption.text(), "0% below · 0% above")
        self.assertEqual(tab.tile_cycles.value.text(), "0.25")
        self.assertIn("3.48 in total", tab.today_summary.text())
        self.assertEqual(tab.week_days.value.text(), "1 / 7")
        self.assertEqual(tab.week_band.value.text(), "100%")
        self.assertEqual(tab.health_latest.value.text(), "83.1%")
        self.assertIn("1 day of readings", tab.health_note.text())
        self.assertIn("Generated for", tab.generated.text())
        self.assertIn("1 day with stats", tab.generated.text())

    def test_report_tab_handles_empty_data_and_write_errors(self):
        tab = app.ReportTab()
        self.assertEqual(tab.routine_badge.text(), "TOO LITTLE DATA")
        self.assertEqual(tab.health_badge.text(), "NO DATA")
        self.assertEqual(tab.today_title.text(), "No daily stats recorded yet")
        self.assertEqual(tab.tile_coverage.value.text(), "–")
        self.assertIn("No daily stats in the last 7 days", tab.week_summary.text())
        self.assertIn("No battery health readings yet", tab.health_note.text())
        with mock.patch.object(ge, "write_report", side_effect=OSError("disk full")):
            tab.refresh.click()
        self.assertIn("disk full", tab.generated.text())
        with mock.patch.object(ge, "load_report_facts", side_effect=OSError("bad file")):
            tab.refresh_report()
        self.assertIn("Couldn't load the daily report", tab.generated.text())

    def test_report_tab_refreshes_when_cycles_or_health_change(self):
        tab = app.ReportTab()
        with mock.patch.object(tab, "refresh_report") as refresh:
            snap = {"health": None, "cycles": 1.0, "cycles_since": "2026-12-16"}
            tab.show_state(snap)
            self.assertEqual(refresh.call_count, 1)
            tab.show_state({**snap, "cycles": 1.0})
            self.assertEqual(refresh.call_count, 1)
            tab.show_state({**snap, "cycles": 1.5})
            self.assertEqual(refresh.call_count, 2)
            tab.show_state({**snap, "cycles": 1.5, "health": (58240, 70070)})
            self.assertEqual(refresh.call_count, 3)

    def test_report_tab_uses_that_day_wording_for_older_days(self):
        yesterday = (app.date.today() - timedelta(days=1)).isoformat()
        row = ge.new_daily(yesterday, 80, 30)
        row.update(coverage_seconds=3600, known_seconds=3600, in_band_seconds=3600,
                   min_percent=50, max_percent=79, avg_percent=65.0, cycles=0.25)
        ge.record_daily(row)
        tab = app.ReportTab()
        self.assertEqual(tab.today_title.text(), f"Yesterday ({yesterday})")
        self.assertTrue(tab.tile_cycles.caption.text().startswith("that day"))
        self.assertIn("Cycles: 0.25 that day", tab.today_summary.text())

    def test_health_tab_explains_when_windows_has_no_health_reading(self):
        tab = app.HealthTab(lambda _name: None)
        tab.show_state({"health": None, "cycles": 0.0, "cycles_since": "2026-12-16"})
        self.assertEqual(tab.now.text(), "–")
        self.assertIn("No battery health reading", tab.caption.text())
        self.assertFalse(tab.chart.isVisible())
        self.assertFalse(tab.waiting.isVisible())

    def test_empty_game_list_shows_guidance_and_buttons_have_tooltips(self):
        self.assertIn("No games added yet", self.tab.games.accessibleDescription())
        self.assertIn(".exe", self.tab.games.accessibleDescription())
        self.assertTrue(self.tab.games.toolTip())
        self.assertTrue(self.tab.remove_game.toolTip())
        self.assertIn("game", self.tab.games.toolTip().lower())
        self.assertTrue(self.tab.protect_on.toolTip())
        self.assertEqual(self.tab.games.count(), 0)
        self.assertIsInstance(self.tab.games, app.EmptyList)
        self.tab.games.grab()  # paints the empty-state text without errors

    def test_view_report_button_switches_to_the_report_tab(self):
        logger = logging.getLogger("test-ui")
        logger.addHandler(logging.NullHandler())
        logger.propagate = False
        engine = ge.GuardEngine(lambda *_: None, lambda *_: None, lambda *_: None, logger)
        window = app.MainWindow(engine, app.Bridge())
        self.addCleanup(window.tray.hide)
        self.assertIs(window.tabs.currentWidget(), window.status)
        window.health.view_report.click()
        self.assertIs(window.tabs.currentWidget(), window.report)
        labels = [action.text() for action in window.tray.contextMenu().actions()]
        self.assertIn("Daily report", labels)

    def make_window(self):
        logger = logging.getLogger("test-ui")
        logger.addHandler(logging.NullHandler())
        logger.propagate = False
        engine = ge.GuardEngine(lambda *_: None, lambda *_: None, lambda *_: None, logger)
        window = app.MainWindow(engine, app.Bridge())
        self.addCleanup(window.hide)
        self.addCleanup(window.tray.hide)
        return window

    def test_light_and_dark_themes_restyle_the_app(self):
        self.addCleanup(self.qapp.setStyleSheet, self.qapp.styleSheet())
        self.addCleanup(self.qapp.setPalette, self.qapp.palette())
        self.addCleanup(self.qapp.setProperty, "forcedDark", None)
        for dark in (False, True):
            app.apply_style(self.qapp, dark)
            colours = mac_ui.theme(self.qapp, dark)
            self.assertIs(colours["dark"], dark)
            self.assertIs(mac_ui.theme(self.qapp)["dark"], dark)  # what painted parts ask for
            self.assertEqual(self.qapp.palette().window().color(), colours["window"])
            self.assertEqual(colours["window"].lightnessF() < 0.5, dark)
            style = self.qapp.styleSheet()
            for part in ("QFrame#card", "QPushButton#primaryButton", "QPushButton#menuRow"):
                self.assertIn(part, style)
            self.assertNotIn("%(", style)

    def test_text_is_readable_in_both_themes(self):
        def luminance(colour):
            parts = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
                     for c in colour.getRgbF()[:3]]
            return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]

        for dark in (False, True):
            t = mac_ui.theme(self.qapp, dark)
            for ink, paper in (("text", "card"), ("muted", "card"), ("muted", "window"),
                               ("on_accent", "selected"), ("good", "good_back"),
                               ("warn", "warn_back"), ("bad", "bad_back"), ("text", "sidebar")):
                high, low = sorted((luminance(t[ink]), luminance(t[paper])), reverse=True)
                self.assertGreaterEqual((high + 0.05) / (low + 0.05), 4.5, (dark, ink, paper))
            # Apple's own button blue gives white text a little less than that.
            self.assertEqual(t["accent_fill"].name().upper(), "#0A84FF" if dark else "#007AFF")

    def test_sidebar_and_keyboard_change_the_page(self):
        window = self.make_window()
        pages = window.tabs
        self.assertEqual([pages.list.item(i).text() for i in range(pages.list.count())],
                         ["Status", "Power", "Health", "Report", "Activity", "Settings"])
        pages.setCurrentWidget(window.report)
        self.assertEqual(pages.title.text(), "Daily health report")
        window.show()
        window.activateWindow()
        self.assertTrue(QTest.qWaitForWindowActive(window, 2000))
        QTest.keyClick(window, Qt.Key_Tab, Qt.ControlModifier)
        self.assertIs(pages.currentWidget(), window.activity)
        pages.setCurrentWidget(window.settings)
        QTest.keyClick(window, Qt.Key_PageDown, Qt.ControlModifier)
        self.assertIs(pages.currentWidget(), window.status)

    def test_red_button_hides_to_the_tray_and_green_maximises(self):
        window = self.make_window()
        window.show()
        lights = window.tabs.lights
        lights.maximise.click()
        self.assertTrue(window.isMaximized())
        lights.maximise.click()
        self.assertFalse(window.isMaximized())
        with mock.patch.object(app.QSystemTrayIcon, "showMessage"):
            lights.close_button.click()
        self.assertFalse(window.isVisible())

    def test_alert_confirms_only_from_its_named_button(self):
        for press, expected in ((lambda a: QTest.keyClick(a, Qt.Key_Escape), False),
                                (lambda a: QTest.keyClick(a.cancel, Qt.Key_Return), False),
                                (lambda a: a.confirm.click(), True)):
            QTimer.singleShot(100, lambda press=press: press(self.qapp.activeModalWidget()))
            self.assertIs(mac_dialogs.ask(None, "Sure?", "This cannot be undone.", "Reset"), expected)

    def test_tray_panel_mirrors_the_status_page_and_pauses_the_limit(self):
        window = self.make_window()
        window.engine.cfg = core.load_config(core.CONFIG_PATH)
        snap = {"percent": 52, "on_at": 30, "off_at": 80, "error": None, "mode": ge.AUTO,
                "charging": False, "plug_on": False, "ac": False, "dry_run": False, "energy": None, "game": None,
                "rate": 0, "currency": "$", "health": None, "cycles": 1.0,
                "cycles_since": "2026-12-16", "checked": time.time()}
        window.show_state(snap)
        panel = window.panel
        self.assertEqual(panel.percent.text(), "52%")
        self.assertTrue(panel.limit.isChecked())
        self.assertEqual(panel.charge.text(), "Turn charger on")
        self.assertTrue(panel.charge.isEnabled())
        with mock.patch.object(window.engine, "call") as call:
            panel.limit.click()
            call.assert_called_once_with("pause")
            self.assertFalse(panel.limit.isEnabled())  # until the engine answers
            self.assertFalse(panel.limit.isChecked())
            window.show_state({**snap, "mode": ge.PAUSED})
            self.assertFalse(panel.limit.isChecked())
            panel.limit.click()
            call.assert_called_with("resume")

    def test_tray_panel_stays_on_screen_wherever_the_taskbar_is(self):
        panel = self.make_window().panel
        panel.setFixedHeight(340)
        area = self.qapp.primaryScreen().availableGeometry()
        edge = mac_dialogs.SHADOW
        for corner in (area.topLeft(), area.topRight(), area.bottomLeft(), area.bottomRight()):
            place = QRect(panel.place(QRect(corner, QSize(1, 1))), panel.size())
            self.assertTrue(area.contains(place.adjusted(edge, edge, -edge, -edge)), corner)

    def test_pages_settle_in_place_after_quick_changes(self):
        window = self.make_window()
        window.show()
        for row in (1, 2, 5, 0, 3):
            window.tabs.list.setCurrentRow(row)
            QTest.qWait(30)
        QTest.qWait(400)
        self.assertIs(window.tabs.currentWidget(), window.report)
        self.assertEqual(window.report.pos(), QPoint(0, 0))
        self.assertFalse(window.tabs.stack.ghost.isVisible())

    def test_glass_works_without_a_readable_wallpaper(self):
        window = self.make_window()
        for path in (None, Path("missing.jpg"), core.CONFIG_PATH):  # the last is not a picture
            with mock.patch.object(mac_effects.Wallpaper, "path", staticmethod(lambda path=path: path)):
                self.assertIsNone(mac_effects.Wallpaper.blurred(QSize(1920, 1080)))
                self.assertFalse(window.tabs.sidebar.grab().isNull())

    def test_window_opens_whole_and_centred_on_the_main_screen(self):
        window = self.make_window()
        window.show()
        area = self.qapp.primaryScreen().availableGeometry()
        self.assertTrue(area.contains(window.geometry()) or area.width() < 740 or area.height() < 520)

    def test_window_edges_resize_and_the_top_strip_drags(self):
        window = self.make_window()
        window.resize(880, 660)
        window.show()
        self.assertEqual(window.hit_test(QPoint(1, 1)), 13)
        self.assertEqual(window.hit_test(QPoint(878, 658)), 17)
        self.assertEqual(window.hit_test(QPoint(500, 20)), mac_ui.HTCAPTION)
        self.assertEqual(window.hit_test(QPoint(500, 300)), mac_ui.HTCLIENT)
        light = window.tabs.lights.close_button
        self.assertEqual(window.hit_test(light.mapTo(window, light.rect().center())), mac_ui.HTCLIENT)

    def test_switches_work_from_the_label_mouse_and_keyboard(self):
        self.tab.show()
        self.addCleanup(self.tab.hide)
        switch = self.tab.alert_sound
        label = next(x for x in self.tab.findChildren(app.QLabel) if x.buddy() is switch)
        self.assertEqual(switch.accessibleName(), label.text())
        self.assertTrue(switch.isChecked())
        QTest.mouseClick(label, Qt.LeftButton)
        self.assertFalse(switch.isChecked())
        QTest.mouseClick(switch, Qt.LeftButton)
        self.assertTrue(switch.isChecked())
        QTest.keyClick(switch, Qt.Key_Space)
        self.assertFalse(switch.isChecked())
        for other in self.tab.findChildren(mac_ui.Switch):
            if other is not self.tab.sign_in:
                self.assertTrue(other.accessibleName())

    def test_settings_controls_are_labelled_for_screen_readers(self):
        buddies = {label.buddy() for label in self.tab.findChildren(app.QLabel)
                   if label.buddy() is not None}
        for field in (self.tab.off_at, self.tab.on_at, self.tab.interval, self.tab.rate,
                      self.tab.currency, self.tab.host, self.tab.mac, self.tab.email,
                      self.tab.password):
            self.assertIn(field, buddies)
        self.assertEqual(self.tab.protect.accessibleName(), "Battery level for sleep protection")
        self.assertEqual(self.tab.games.accessibleName(), "Games that keep the charger on")

    def test_status_text_prioritises_config_problems(self):
        snap = {"config_error": "Settings problem: something", "error": "Can't reach the plug",
                "mode": ge.AUTO, "plug_on": False, "dry_run": False, "off_at": 80, "on_at": 30}
        self.assertEqual(app.status_text(snap), "Settings problem: something")


if __name__ == "__main__":
    unittest.main()
