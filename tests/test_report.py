"""Daily report calculations and output tests."""
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import battery_plug_guard as core  # noqa: E402
import guard_engine as ge  # noqa: E402

TODAY = "2026-12-18"


def daily(day, **changes):
    row = ge.new_daily(day, off_at=80, on_at=30)
    row.update(changes)
    return row


def day_row(day, coverage=13 * 3600, in_band=None, above=0.0, allowed=0.0, below=0.0, **changes):
    if in_band is None:
        in_band = coverage - above - below
    row = daily(day, coverage_seconds=coverage, known_seconds=coverage,
                in_band_seconds=in_band, above_limit_seconds=above,
                allowed_above_seconds=allowed, below_limit_seconds=below,
                min_percent=40, max_percent=79, avg_percent=60.0, cycles=0.25)
    row.update(changes)
    return row


class ReportTest(unittest.TestCase):
    def test_routine_working_when_in_band_and_low_unintended_above(self):
        rows = [day_row(TODAY, above=3600, allowed=3000)]  # 10 min unintended above
        verdict = ge._routine_analysis(rows, TODAY)
        self.assertEqual(verdict["label"], "WORKING")
        self.assertIn("inside the band", verdict["text"])

    def test_allowed_above_time_does_not_fail_the_routine(self):
        # 20% above the limit, but almost all of it during gaming/full/paused.
        rows = [day_row(TODAY, above=0.2 * 13 * 3600, allowed=0.2 * 13 * 3600 - 600)]
        verdict = ge._routine_analysis(rows, TODAY)
        self.assertEqual(verdict["label"], "WORKING")
        self.assertAlmostEqual(verdict["unintended_per_day"], 600)
        self.assertGreater(verdict["band_pct"], 75)

    def test_routine_thresholds(self):
        mostly = ge._routine_analysis(
            [day_row(TODAY, in_band=0.80 * 13 * 3600, above=0.20 * 13 * 3600,
                     allowed=0.20 * 13 * 3600 - 40 * 60)], TODAY)
        self.assertEqual(mostly["label"], "MOSTLY WORKING")
        failing = ge._routine_analysis(
            [day_row(TODAY, in_band=0.50 * 13 * 3600, above=0.50 * 13 * 3600,
                     allowed=600)], TODAY)
        self.assertEqual(failing["label"], "NOT WORKING")

    def test_routine_needs_at_least_twelve_hours_of_coverage(self):
        rows = [day_row(TODAY, coverage=4 * 3600) for _ in range(2)]
        self.assertEqual(ge._routine_analysis(rows, TODAY)["label"], "TOO LITTLE DATA")
        self.assertEqual(ge._routine_analysis([], TODAY)["label"], "TOO LITTLE DATA")

    def test_old_days_outside_the_window_are_not_counted(self):
        old = day_row("2026-12-01", in_band=0)
        recent = day_row(TODAY)
        verdict = ge._routine_analysis([old, recent], TODAY)
        self.assertEqual(verdict["eligible_days"], 1)
        self.assertEqual(verdict["label"], "WORKING")

    def test_health_is_too_early_before_four_weeks(self):
        start = date.fromisoformat(TODAY) - timedelta(days=3)
        rows = [((start + timedelta(days=i)).isoformat(), 58240, 70070) for i in range(4)]
        result = ge._health_analysis(ge._health_points(rows))
        self.assertEqual(result["label"], "TOO EARLY TO TELL")
        self.assertIn("Wait for about 28 days", result["text"])

    def test_health_stable_improving_and_declining(self):
        start = date.fromisoformat(TODAY) - timedelta(days=39)
        days = [(start + timedelta(days=i)).isoformat() for i in range(40)]
        stable = ge._health_analysis(ge._health_points([(d, 56056, 70070) for d in days]))
        self.assertEqual(stable["label"], "STABLE")
        improving = ge._health_analysis(ge._health_points(
            [(d, int(56056 + i * 35), 70070) for i, d in enumerate(days)]))
        self.assertEqual(improving["label"], "IMPROVING")
        declining = ge._health_analysis(ge._health_points(
            [(d, int(58158 - i * 35), 70070) for i, d in enumerate(days)]))
        self.assertEqual(declining["label"], "DECLINING SLOWLY")

    def test_health_7_day_median_ignores_a_single_outlier(self):
        start = date.fromisoformat(TODAY) - timedelta(days=39)
        rows = [((start + timedelta(days=i)).isoformat(), 56056, 70070) for i in range(40)]
        rows[-1] = (TODAY, 49049, 70070)  # single day drops 10 points
        result = ge._health_analysis(ge._health_points(rows))
        self.assertAlmostEqual(result["latest_median"], 80.0)
        self.assertEqual(result["label"], "CHECK READING")
        self.assertIn("in one day", result["text"])

    def test_health_30_day_drop_is_flagged(self):
        start = date.fromisoformat(TODAY) - timedelta(days=44)
        rows = []
        for i in range(45):
            day = (start + timedelta(days=i)).isoformat()
            full = 58158 if i < 40 else 56056  # drops ~3 points in the last 5 days
            rows.append((day, full, 70070))
        result = ge._health_analysis(ge._health_points(rows))
        self.assertEqual(result["label"], "CHECK READING")
        self.assertIn("30 days ago", result["text"])

    def test_health_30_day_slope_is_reported(self):
        start = date.fromisoformat(TODAY) - timedelta(days=39)
        rows = [((start + timedelta(days=i)).isoformat(), 80000 + i * 50, 100000)
                for i in range(40)]
        result = ge._health_analysis(ge._health_points(rows))
        self.assertAlmostEqual(result["slope_30"], 0.05, places=3)
        text = ge.build_report([], rows, today=TODAY, day_seconds=43200)
        self.assertIn("30-day trend:", text)
        self.assertIn("points/day", text)

    def test_report_handles_empty_data(self):
        text = ge.build_report([], [], today=TODAY, day_seconds=43200)
        self.assertIn("No daily stats recorded yet", text)
        self.assertIn("No battery health readings yet", text)
        self.assertIn("Routine: TOO LITTLE DATA", text)
        self.assertIn("Battery effect: NO DATA", text)

    def test_report_includes_today_yesterday_and_totals(self):
        rows = [day_row("2026-12-17", cycles=0.5),
                day_row(TODAY, coverage=6 * 3600, cycles=0.25)]
        text = ge.build_report(rows, [("2026-12-17", 58240, 70070)],
                               today=TODAY, day_seconds=12 * 3600,
                               cycles_total=3.48, cycles_since="2026-12-16")
        self.assertIn("Today so far (2026-12-18)", text)
        self.assertIn("Coverage: 6 h (50% of the day)", text)
        self.assertIn("Cycles used: 0.25 today; 3.48 in total since 2026-12-16", text)
        self.assertIn("Routine: WORKING", text)
        self.assertIn("Battery effect: TOO EARLY TO TELL", text)
        yesterday = ge.build_report([day_row("2026-12-17")], [],
                                    today=TODAY, day_seconds=43200)
        self.assertIn("Yesterday (2026-12-17)", yesterday)

    def test_write_report_creates_markdown_file(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name)
        original = core.STATE_PATH
        self.addCleanup(setattr, core, "STATE_PATH", original)
        core.STATE_PATH = base / "state.json"
        core.STATE_PATH.write_text('{"discharged": 348, "cycles_since": "2026-12-16"}',
                                   encoding="utf-8")
        daily_path, health_path, report_path = (base / "daily.csv", base / "health.csv",
                                                base / "health-report.md")
        ge.record_daily(day_row(TODAY), daily_path)
        health_path.write_text("date,full_charge_mwh,design_mwh\n"
                               "2026-12-18,58240,70070\n", encoding="utf-8")
        text = ge.write_report(daily_path, health_path, report_path, today=TODAY, day_seconds=43200)
        self.assertEqual(report_path.read_text(encoding="utf-8"), text)
        self.assertIn("3.48 in total since 2026-12-16", text)
        self.assertFalse(report_path.with_suffix(".md.tmp").exists())

    def test_report_facts_match_the_report_numbers(self):
        rows = [day_row(TODAY, coverage=6 * 3600, above=1800, allowed=600)]
        facts = ge.report_facts(rows, [(TODAY, 58240, 70070)], today=TODAY,
                                day_seconds=12 * 3600, cycles_total=3.48,
                                cycles_since="2026-12-16")
        self.assertEqual(facts["current_label"], f"Today so far ({TODAY})")
        self.assertEqual(facts["current_kind"], "today")
        self.assertAlmostEqual(facts["coverage_share"], 50)
        self.assertAlmostEqual(facts["known_pct"], 100)
        self.assertAlmostEqual(facts["band_pct"], 100 * (6 * 3600 - 1800) / (6 * 3600))
        self.assertAlmostEqual(facts["unintended_seconds"], 1200)
        self.assertEqual(facts["limits"], {"on_at": 30, "off_at": 80})
        self.assertEqual(facts["routine"]["label"], "TOO LITTLE DATA")
        self.assertEqual(facts["health"]["label"], "TOO EARLY TO TELL")
        self.assertEqual(facts["cycles_total"], 3.48)

    def test_load_report_facts_reads_the_saved_files(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name)
        originals = (core.STATE_PATH, ge.DAILY_HEALTH_PATH, ge.HEALTH_PATH)
        self.addCleanup(setattr, core, "STATE_PATH", originals[0])
        self.addCleanup(setattr, ge, "DAILY_HEALTH_PATH", originals[1])
        self.addCleanup(setattr, ge, "HEALTH_PATH", originals[2])
        core.STATE_PATH = base / "state.json"
        ge.DAILY_HEALTH_PATH = base / "daily.csv"
        ge.HEALTH_PATH = base / "health.csv"
        core.STATE_PATH.write_text('{"discharged": 200, "cycles_since": "2026-12-16"}',
                                   encoding="utf-8")
        ge.record_daily(day_row(TODAY), ge.DAILY_HEALTH_PATH)
        ge.HEALTH_PATH.write_text("date,full_charge_mwh,design_mwh\n"
                                  "2026-12-18,58240,70070\n", encoding="utf-8")
        facts = ge.load_report_facts(today=TODAY, day_seconds=43200)
        self.assertEqual(facts["days_recorded"], 1)
        self.assertEqual(facts["cycles_total"], 2.0)
        self.assertEqual(facts["cycles_since"], "2026-12-16")
        self.assertEqual(len(facts["points"]), 1)
        self.assertEqual(facts["health"]["label"], "TOO EARLY TO TELL")

    def test_record_daily_replaces_same_day_and_skips_empty(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "daily.csv"
        ge.record_daily(day_row(TODAY, cycles=0.1), path)
        ge.record_daily(day_row(TODAY, cycles=0.2), path)
        ge.record_daily(day_row("2026-12-17", coverage=0), path)
        rows = ge.load_daily_rows(path)
        self.assertEqual(len(rows), 1)
        self.assertAlmostEqual(rows[0]["cycles"], 0.2)


if __name__ == "__main__":
    unittest.main()
