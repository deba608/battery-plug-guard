"""Engine tests with a simulated plug and battery. Run: python -m unittest discover tests"""
import asyncio
import json
import logging
import sys
import tempfile
import time
import unittest
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import battery_plug_guard as core  # noqa: E402
import guard_engine as ge  # noqa: E402

LOG = logging.getLogger("test")
LOG.addHandler(logging.NullHandler())
LOG.propagate = False


class FakeController:
    on = True
    broken = False
    switches = 0

    def __init__(self, cfg, logger, dry_run):
        self.dry_run = dry_run

    async def state(self):
        if FakeController.broken:
            raise core.PlugError("cannot reach plug")
        return None if self.dry_run else FakeController.on

    async def set_state(self, on):
        if FakeController.broken:
            raise core.PlugError("cannot reach plug")
        if not self.dry_run:
            FakeController.on = on
            FakeController.switches += 1

    def energy(self):
        return None if self.dry_run else {"watts": 81.9, "today_wh": 102, "month_wh": 102}

    async def reset(self):
        pass


class EngineTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name)
        for module, name, value in (
            (core, "CONFIG_PATH", base / "config.json"),
            (core, "STATE_PATH", base / "state.json"),
            (ge, "ACTIVITY_PATH", base / "activity.jsonl"),
            (ge, "HEALTH_PATH", base / "health.csv"),
            (ge, "DAILY_HEALTH_PATH", base / "daily-health.csv"),
            (ge, "REPORT_PATH", base / "health-report.md"),
            (core, "read_battery", lambda: dict(self.battery)),
            (ge, "running_programs", lambda: self.programs),
        ):
            original = getattr(module, name)
            self.addCleanup(setattr, module, name, original)
            setattr(module, name, value)
        FakeController.on, FakeController.broken, FakeController.switches = True, False, 0
        self.battery = {"percent": 60, "ac": True, "charging": True}
        self.programs = set()
        self.alerts, self.events, self.snapshots = [], [], []
        self.write_config()
        self.engine = self.make()

    def write_config(self, dry_run=False, **sections):
        core.CONFIG_PATH.write_text(json.dumps({"dry_run": dry_run, **sections}), encoding="utf-8")

    def use_game(self):
        self.write_config(gaming={"apps": ["Game.exe"]})
        self.engine = self.make()

    def make(self):
        return ge.GuardEngine(
            self.snapshots.append, self.events.append,
            lambda title, text: self.alerts.append(title), LOG, FakeController,
        )

    def at(self, percent, ac=None, charging=None):
        ac = FakeController.on if ac is None else ac
        self.battery = {"percent": percent, "ac": ac, "charging": ac if charging is None else charging}
        asyncio.run(self.engine.tick())

    def do(self, command):
        asyncio.run(getattr(self.engine, f"_do_{command}")())

    def test_limits(self):
        for percent, expected in ((79, True), (80, False), (31, False), (30, True), (79, True), (80, False)):
            self.at(percent)
            self.assertIs(FakeController.on, expected, percent)

    def test_check_command_publishes_a_fresh_snapshot(self):
        self.at(60)
        self.battery = {"percent": 55, "ac": False, "charging": False}
        before = len(self.snapshots)
        self.do("check")
        self.assertEqual(len(self.snapshots), before + 1)
        self.assertEqual(self.snapshots[-1]["percent"], 55)
        self.assertFalse(self.snapshots[-1]["ac"])

    def test_charge_now_stops_at_limit(self):
        self.at(80)
        self.at(60)
        self.do("charge")
        self.assertTrue(FakeController.on)
        self.at(79)
        self.assertTrue(FakeController.on)
        self.at(80)
        self.assertFalse(FakeController.on)

    def test_charge_now_above_limit_does_nothing(self):
        self.at(90)
        self.do("charge")
        self.assertFalse(FakeController.on)
        self.at(50)
        self.assertFalse(FakeController.on)

    def test_full_charge_once_then_limit_returns(self):
        self.at(85)
        self.assertFalse(FakeController.on)
        self.do("full")
        self.at(99)
        self.assertTrue(FakeController.on)
        self.at(100)
        self.assertFalse(FakeController.on)
        self.assertEqual(self.engine.mode, ge.AUTO)

    def test_full_charge_ends_if_battery_stops_below_100(self):
        self.do("full")
        for _ in range(3):
            self.at(98, ac=True, charging=False)
        self.assertEqual(self.engine.mode, ge.AUTO)
        self.assertFalse(FakeController.on)

    def test_pause_keeps_power_on_and_survives_restart(self):
        self.at(85)
        self.do("pause")
        self.at(100)
        self.assertTrue(FakeController.on)
        self.engine = self.make()
        self.at(100)
        self.assertTrue(FakeController.on)
        self.do("resume")
        self.assertFalse(FakeController.on)

    def test_pause_retries_until_plug_answers(self):
        self.at(85)
        FakeController.broken = True
        self.do("pause")
        FakeController.broken = False
        self.at(85)
        self.assertTrue(FakeController.on)

    def test_protect_before_sleep(self):
        self.at(80)
        self.at(55)
        self.do("protect")
        self.assertFalse(FakeController.on)
        self.at(45)
        self.do("protect")
        self.assertTrue(FakeController.on)

    def test_keep_limit_sleep_only_charges_at_the_lower_limit(self):
        self.write_config(battery={"keep_limit_sleep": True})
        self.engine = self.make()
        self.at(80)
        self.at(60)
        self.do("protect")
        self.assertFalse(FakeController.on)
        self.at(40)
        self.do("protect")
        self.assertFalse(FakeController.on)
        self.battery = {"percent": 30, "ac": False, "charging": False}
        self.do("protect")
        self.assertTrue(FakeController.on)

    def test_keep_limit_sleep_turns_off_a_charging_plug(self):
        self.write_config(battery={"keep_limit_sleep": True})
        self.engine = self.make()
        self.at(50)  # between the limits: the charger stays on and charges
        self.assertTrue(FakeController.on)
        switches = FakeController.switches
        self.do("protect")
        self.assertFalse(FakeController.on)
        self.assertEqual(FakeController.switches, switches + 1)
        self.at(50)  # the plug stays off after waking until the battery is low
        self.assertFalse(FakeController.on)
        self.at(30)
        self.do("protect")
        self.assertTrue(FakeController.on)
        self.assertEqual(FakeController.switches, switches + 2)  # off at sleep, on again at 30%

    def test_quit_turns_plug_on(self):
        self.at(80)

        async def quit_engine():
            self.engine._stopped = asyncio.Event()
            await self.engine._do_quit()

        asyncio.run(quit_engine())
        self.assertTrue(FakeController.on)

    def test_one_alert_per_outage(self):
        FakeController.broken = True
        for _ in range(6):
            self.at(60, ac=False)
        self.assertEqual(self.alerts, ["Plug not responding"])
        self.assertTrue(self.snapshots[-1]["error"])
        FakeController.broken = False
        self.at(60)
        self.assertIsNone(self.snapshots[-1]["error"])
        self.assertIn("restored", self.events[-1]["text"])

    def test_low_battery_alert_repeats_every_five_percent(self):
        self.at(30, ac=False)
        for percent in (30, 29, 26, 25, 24):
            self.at(percent, ac=False)
        self.assertEqual(self.alerts, ["Battery not charging"] * 2)

    def test_notices_outside_switch(self):
        self.at(60)
        FakeController.on = False
        self.at(60)
        self.assertIn("outside this app", self.events[-1]["text"])

    def test_test_mode_never_switches(self):
        self.write_config(dry_run=True)
        self.engine = self.make()
        self.at(85)
        self.assertEqual(FakeController.switches, 0)
        self.assertIn("test mode", self.events[-1]["text"])

    def test_game_keeps_charger_on_past_the_limit(self):
        self.use_game()
        self.at(85)
        self.assertFalse(FakeController.on)
        self.programs = {"game.exe", "explorer.exe"}
        self.at(84)
        self.assertTrue(FakeController.on)
        self.at(100)
        self.assertTrue(FakeController.on)
        self.assertEqual(self.snapshots[-1]["game"], "Game.exe")

    def test_limit_returns_after_the_grace_period(self):
        self.use_game()
        self.programs = {"game.exe"}
        self.at(90)
        self.programs = set()
        self.at(90)
        self.assertTrue(FakeController.on)
        self.engine._game_seen -= ge.GAME_GRACE_SECONDS
        self.at(90)
        self.assertFalse(FakeController.on)
        self.assertIsNone(self.engine.game)

    def test_off_stops_charging_until_the_lower_limit(self):
        self.at(60)
        self.do("off")
        self.assertFalse(FakeController.on)
        self.at(50)
        self.assertFalse(FakeController.on)
        self.at(30)
        self.assertTrue(FakeController.on)

    def test_off_ends_pause_and_full_charge(self):
        for command in ("pause", "full"):
            self.at(60)
            self.do(command)
            self.do("off")
            self.assertFalse(FakeController.on, command)
            self.assertEqual(self.engine.mode, ge.AUTO)

    def test_off_during_a_game_lasts_until_that_game_closes(self):
        self.use_game()
        self.programs = {"game.exe"}
        self.at(60)
        self.do("off")
        self.at(60)
        self.assertFalse(FakeController.on)
        self.programs = set()
        self.engine._game_seen -= ge.GAME_GRACE_SECONDS
        self.at(60)
        self.programs = {"game.exe"}
        self.at(60)
        self.assertTrue(FakeController.on)

    def test_removing_the_game_ends_gaming_mode(self):
        self.use_game()
        self.programs = {"game.exe"}
        self.at(90)
        self.write_config()
        self.do("reload")
        self.assertFalse(FakeController.on)

    def test_repeated_clicks_count_once(self):
        self.at(60)
        for command in ("pause", "pause", "pause", "resume", "resume"):
            self.do(command)
        self.assertEqual([e["text"] for e in self.events if e["kind"] == "user"],
                         ["You paused the limit", "You resumed the limit"])

    def test_energy_is_cleared_when_the_plug_is_lost(self):
        self.at(60)
        self.assertEqual(self.snapshots[-1]["energy"]["watts"], 81.9)
        FakeController.broken = True
        self.at(60)
        self.assertIsNone(self.snapshots[-1]["energy"])

    def test_watts_are_not_stale_after_a_switch(self):
        self.at(85)
        self.assertEqual(self.snapshots[-1]["energy"]["watts"], 0.0)
        self.assertTrue(self.snapshots[-1]["settling"])
        self.engine._recheck_at = 0
        self.at(85)
        self.assertFalse(self.snapshots[-1]["settling"])

    def test_cycles_count_only_discharge_and_survive_restart(self):
        for percent in (80, 40, 80):
            self.at(percent)
        self.engine = self.make()
        self.at(20)
        self.assertEqual(self.snapshots[-1]["cycles"], 1.0)

    def test_reset_cycles_starts_counting_from_zero(self):
        for percent in (80, 40):
            self.at(percent)
        self.assertEqual(self.snapshots[-1]["cycles"], 0.4)
        self.do("reset_cycles")
        self.assertEqual(self.snapshots[-1]["cycles"], 0.0)
        self.assertIn("reset", self.events[-1]["text"].lower())
        self.at(30)
        self.assertEqual(self.snapshots[-1]["cycles"], 0.1)

    def test_health_history_skips_bad_rows(self):
        ge.HEALTH_PATH.write_text("date,full_charge_mwh,design_mwh\n2026-12-16,58240,70070\n"
                                  "2026-12-17,oops,70070\n2026-12", encoding="utf-8")
        self.assertEqual(ge.load_health(), [("2026-12-16", 58240, 70070)])

    def test_health(self):
        xml = ('<BatteryReport xmlns="urn:x"><Batteries><Battery><DesignCapacity>70070</DesignCapacity>'
               "<FullChargeCapacity>58240</FullChargeCapacity></Battery></Batteries></BatteryReport>")
        self.assertEqual(ge.parse_health(xml), (58240, 70070))
        ge.record_health(58240, 70070)
        ge.record_health(58240, 70070)
        self.assertEqual(len(ge.HEALTH_PATH.read_text(encoding="utf-8").splitlines()), 2)

    def test_failed_health_reading_is_retried_on_the_next_check(self):
        original = ge.read_health
        calls = []

        def flaky():
            calls.append(1)
            if len(calls) == 1:
                raise OSError("powercfg busy")
            return (58240, 70070)

        ge.read_health = flaky
        self.addCleanup(setattr, ge, "read_health", original)
        asyncio.run(self.engine._refresh_health())
        self.assertIsNone(self.engine._health)
        asyncio.run(self.engine._refresh_health())
        self.assertEqual(self.engine._health, (58240, 70070))
        self.assertEqual(len(calls), 2)
        asyncio.run(self.engine._refresh_health())
        self.assertEqual(len(calls), 2)  # recorded once for the day

    def use_clock(self, start=1000.0):
        now = {"value": start}
        self.today = time.strftime("%Y-%m-%d")
        self.tomorrow = (date.today() + timedelta(days=1)).isoformat()
        self.engine._now = lambda: now["value"]
        self.engine._today = lambda: self.today
        return now

    def test_daily_stats_track_band_and_time(self):
        now = self.use_clock()
        self.at(60)  # first check starts the clock
        now["value"] += 60
        self.at(85)  # above the 80% limit
        now["value"] += 60
        self.at(25)  # below the 30% limit
        now["value"] += 60
        self.at(55)  # inside the band
        daily = self.engine._daily
        self.assertAlmostEqual(daily["coverage_seconds"], 180)
        self.assertAlmostEqual(daily["above_limit_seconds"], 60)
        self.assertAlmostEqual(daily["below_limit_seconds"], 60)
        self.assertAlmostEqual(daily["in_band_seconds"], 60)
        self.assertEqual(daily["min_percent"], 25)
        self.assertEqual(daily["max_percent"], 85)
        self.assertAlmostEqual(daily["avg_percent"], 55)
        self.assertAlmostEqual(daily["charging_seconds"], 120)
        self.assertEqual(daily["switches_on"], 1)
        self.assertEqual(daily["switches_off"], 1)

    def test_daily_stats_finalize_to_csv_on_day_rollover(self):
        now = self.use_clock()
        self.at(60)
        now["value"] += 60
        self.at(85)
        self.engine._save_daily_state(now["value"])
        self.engine._today = lambda: self.tomorrow
        now["value"] += 60
        self.at(50)
        rows = ge.load_daily_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["date"], self.today)
        self.assertAlmostEqual(rows[0]["coverage_seconds"], 60)
        self.assertAlmostEqual(rows[0]["above_limit_seconds"], 60)
        self.assertEqual(self.engine._daily["date"], self.tomorrow)

    def test_daily_stats_survive_a_restart(self):
        now = self.use_clock()
        self.at(60)
        now["value"] += 60
        self.at(50)
        self.engine._save_daily_state(now["value"])
        self.engine = self.make()
        self.engine._now = lambda: now["value"] + 60
        self.engine._today = lambda: self.today
        self.at(40)  # first check after restart starts the clock again
        now["value"] += 60
        self.at(40)
        self.assertAlmostEqual(self.engine._daily["coverage_seconds"], 120)
        self.assertAlmostEqual(self.engine._daily["in_band_seconds"], 120)

    def test_daily_stats_ignore_a_long_sleep_gap(self):
        now = self.use_clock()
        self.at(60)
        now["value"] += 8 * 3600
        self.at(60)
        self.assertLessEqual(self.engine._daily["coverage_seconds"], 120)

    def test_daily_stats_record_cycles_errors_cloud_and_health(self):
        now = self.use_clock()
        self.at(70)
        now["value"] += 60
        self.at(40)
        self.assertAlmostEqual(self.engine._daily["cycles"], 0.3)
        self.engine.controller.via_cloud = True
        now["value"] += 60
        self.at(40)
        self.assertAlmostEqual(self.engine._daily["cloud_seconds"], 60)
        FakeController.broken = True
        now["value"] += 60
        self.at(40)
        self.assertEqual(self.engine._daily["errors"], 1)
        original = ge.read_health
        ge.read_health = lambda: (58240, 70070)
        self.addCleanup(setattr, ge, "read_health", original)
        asyncio.run(self.engine._refresh_health())
        self.assertEqual(self.engine._daily["health_full_mwh"], 58240)
        self.assertEqual(self.engine._daily["health_design_mwh"], 70070)
        self.engine._save_daily_state(now["value"])
        self.engine._today = lambda: self.tomorrow
        now["value"] += 60
        self.at(40)
        row = ge.load_daily_rows()[0]
        self.assertAlmostEqual(row["cycles"], 0.3)
        self.assertEqual(row["errors"], 1)
        self.assertEqual(row["health_full_mwh"], 58240)

    def test_mode_change_saves_the_day_and_daily_csv(self):
        now = self.use_clock()
        self.at(60)
        now["value"] += 60
        self.at(60)
        self.engine._set_mode(ge.PAUSED)
        saved = core.load_state()
        self.assertEqual(saved["mode"], ge.PAUSED)
        self.assertEqual(saved["daily"]["date"], self.today)
        self.assertAlmostEqual(saved["daily"]["coverage_seconds"], 60)
        rows = ge.load_daily_rows()
        self.assertEqual(len(rows), 1)
        self.assertAlmostEqual(rows[0]["coverage_seconds"], 60)

    def test_engine_writes_daily_csv_and_report(self):
        self.write_config(battery={"interval_seconds": 3600})
        self.engine = self.make()
        now = self.use_clock()
        self.at(60)
        for _ in range(13):
            now["value"] += 3600
            self.at(60)
        self.engine._save_daily_state(now["value"])
        self.assertTrue(ge.DAILY_HEALTH_PATH.exists())
        self.engine._today = lambda: self.tomorrow
        now["value"] += 3600
        self.at(45)
        text = ge.REPORT_PATH.read_text(encoding="utf-8")
        self.assertIn("Battery Plug Guard", text)
        self.assertIn("Routine: WORKING", text)
        self.assertIn("Battery effect:", text)
        rows = ge.load_daily_rows()
        self.assertEqual([row["date"] for row in rows], [self.today, self.tomorrow])
        self.assertAlmostEqual(rows[0]["coverage_seconds"], 13 * 3600)
        self.assertAlmostEqual(rows[1]["coverage_seconds"], 3600)

    def test_daily_stats_skip_damaged_rows(self):
        ge.DAILY_HEALTH_PATH.write_text(
            "date,coverage_seconds,known_seconds,min_percent,max_percent,avg_percent,"
            "in_band_seconds,below_limit_seconds,above_limit_seconds,allowed_above_seconds,"
            "charging_seconds,gaming_seconds,full_charge_seconds,switches_on,switches_off,"
            "errors,cloud_seconds,cycles,health_full_mwh,health_design_mwh,off_at,on_at\n"
            "not-a-date,60,60,50,60,55,60,0,0,0,0,0,0,0,0,0,0,0,,,80,30\n"
            "2026-12-18,60,60,50,60,55,60,0,0,0,0,0,0,0,0,0,0,0,,,80,30\n"
            "2026-12-19,bad,60,50,60,55,60,0,0,0,0,0,0,0,0,0,0,0,,,80,30\n",
            encoding="utf-8")
        self.assertEqual([row["date"] for row in ge.load_daily_rows()], ["2026-12-18"])

    def test_activity_skips_damaged_lines(self):
        self.at(80)
        with ge.ACTIVITY_PATH.open("a", encoding="utf-8") as handle:
            handle.write('{"time": "20')
        self.assertEqual(len(ge.load_events()), 1)

    def test_bad_config_is_reported_not_treated_as_plug_outage(self):
        self.write_config(battery={"off_at": 30, "on_at": 80})
        self.engine = self.make()
        self.at(85)
        self.assertIn("above", self.snapshots[-1]["config_error"])
        self.assertIsNone(self.snapshots[-1]["error"])
        self.assertEqual(FakeController.switches, 0)
        self.assertEqual(self.alerts, [])

    def test_corrupt_config_is_reported(self):
        core.CONFIG_PATH.write_text("{not json", encoding="utf-8")
        self.engine = self.make()
        self.at(85)
        self.assertIn("config.json", self.snapshots[-1]["config_error"])
        self.assertEqual(FakeController.switches, 0)

    def test_non_object_config_is_reported(self):
        core.CONFIG_PATH.write_text("[]", encoding="utf-8")
        self.engine = self.make()
        self.at(60)
        self.assertIn("config.json", self.snapshots[-1]["config_error"])
        self.assertEqual(FakeController.switches, 0)

    def test_saving_valid_settings_clears_the_config_error(self):
        self.write_config(battery={"off_at": 30, "on_at": 80})
        self.engine = self.make()
        self.at(85)
        self.assertTrue(self.snapshots[-1]["config_error"])
        self.write_config()
        self.do("reload")
        self.assertIsNone(self.snapshots[-1]["config_error"])
        self.at(85)
        self.assertFalse(FakeController.on)

    def test_engine_loop_survives_an_unexpected_error(self):
        calls = []

        async def flaky_tick():
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("boom")
            self.engine._stopped.set()

        async def no_wait():
            pass

        self.engine.tick = flaky_tick
        self.engine._refresh_health = no_wait
        self.engine._wait_for_next_check = no_wait
        original = ge.ERROR_RETRY_SECONDS
        ge.ERROR_RETRY_SECONDS = 0.01
        self.addCleanup(setattr, ge, "ERROR_RETRY_SECONDS", original)
        asyncio.run(self.engine._main())
        self.assertEqual(len(calls), 2)
        self.assertIn("stopped unexpectedly", self.snapshots[-1]["error"])

    def test_connection_test_reads_without_switching(self):
        message = ge.test_connection({"host": "x"}, LOG, FakeController)
        self.assertIn("plug is on", message)
        self.assertIn("82 W", message)
        self.assertEqual(FakeController.switches, 0)

    def test_connection_test_reports_failures(self):
        FakeController.broken = True
        self.assertIn("Can't reach the plug", ge.test_connection({}, LOG, FakeController))

    def test_activity_file_is_trimmed_when_it_grows_large(self):
        with ge.ACTIVITY_PATH.open("w", encoding="utf-8") as handle:
            for index in range(ge.MAX_EVENTS + 50):
                handle.write(json.dumps({"time": "2026-12-17 00:00:00", "kind": "info",
                                         "text": f"entry {index}"}) + "\n")
        original = ge.ACTIVITY_COMPACT_BYTES
        ge.ACTIVITY_COMPACT_BYTES = 100
        self.addCleanup(setattr, ge, "ACTIVITY_COMPACT_BYTES", original)
        self.engine._event("info", "latest")
        lines = ge.load_events()
        self.assertEqual(len(lines), ge.MAX_EVENTS)
        self.assertEqual(lines[-1]["text"], "latest")
        self.assertEqual(len(ge.ACTIVITY_PATH.read_text(encoding="utf-8").splitlines()),
                         ge.MAX_EVENTS)
        self.assertFalse(ge.ACTIVITY_PATH.with_suffix(".jsonl.tmp").exists())

    def test_friendly_errors(self):
        self.assertIn("saved Tapo password", ge.friendly_error(
            ValueError("could not decrypt the saved Tapo password")))
        self.assertIn("rejected the login", ge.friendly_error(core.PlugError("invalid authentication")))


if __name__ == "__main__":
    unittest.main()
