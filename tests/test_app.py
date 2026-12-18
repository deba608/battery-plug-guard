"""Settings tab and status text tests, run offscreen without showing a window."""
import json
import logging
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtWidgets import QApplication  # noqa: E402

import battery_plug_guard as core  # noqa: E402
import battery_plug_app as app  # noqa: E402
import guard_engine as ge  # noqa: E402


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
        with mock.patch.object(app.QMessageBox, "question",
                               return_value=app.QMessageBox.StandardButton.Reset):
            tab.reset_cycles.click()
        self.assertEqual(commands, ["reset_cycles"])
        with mock.patch.object(app.QMessageBox, "question",
                               return_value=app.QMessageBox.StandardButton.Cancel):
            tab.reset_cycles.click()
        self.assertEqual(commands, ["reset_cycles"])

    def test_health_tab_shows_daily_report_and_opens_the_file(self):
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
        opened = []
        with mock.patch.object(app, "open_report_file", lambda: opened.append(ge.REPORT_PATH)):
            tab.open_report.click()
        self.assertEqual(opened, [ge.REPORT_PATH])

    def test_health_tab_explains_a_report_write_failure(self):
        tab = app.HealthTab(lambda _name: None)
        with mock.patch.object(ge, "write_report", side_effect=OSError("disk full")):
            tab.open_report.click()
        self.assertIn("disk full", tab.report.text())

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
