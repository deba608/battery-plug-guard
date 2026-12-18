# Daily health report — implementation plan

Status: in progress (target release v2.6.0)

## Goal

Keep a daily record of how the laptop was charged and how the battery's
estimated capacity changes, so the user can tell:

1. whether the 30–80% (or custom) charge-band routine is actually being
   followed, and
2. whether the battery's estimated health is trending down faster than
   expected — or not.

The app already saves one capacity reading a day in `battery-health.csv`
and keeps an estimated cycle count in `state.json`. It does not record how
much time the battery spent inside the band, above the limit, charging, or
how often the plug switched. This plan adds that daily telemetry and turns
it into a readable report.

## Non-goals

- No cloud upload, telemetry, or account changes.
- No changes to `battery-health.csv` (existing format stays compatible).
- No claim that battery aging can be attributed with certainty: the report
  reports observations and flags unusual trends, not a diagnosis.
- No notifications by default (a daily tray notification can be added later).

## Data files

All files live in the app's data folder (`DATA`, next to `config.json`).

| File | Purpose |
|---|---|
| `battery-health.csv` | Existing daily capacity readings (`date,full_charge_mwh,design_mwh`) — unchanged. |
| `daily-health.csv` | New one-row-per-day summary of charging behaviour and cycle use. |
| `health-report.md` | New human-readable report, regenerated when data changes. |
| `state.json` | Holds the current day's unfinished accumulator under `"daily"` so a restart does not lose the day. |

### `daily-health.csv` columns

| Column | Meaning |
|---|---|
| `date` | Local date (`YYYY-MM-DD`). |
| `coverage_seconds` | Time between engine checks while the engine was running. |
| `known_seconds` | Part of coverage where battery % was readable. |
| `min_percent`, `max_percent` | Lowest/highest readable battery %. |
| `avg_percent` | Time-weighted average battery %. |
| `in_band_seconds` | Time with `on_at < percent <= off_at`. |
| `below_limit_seconds` | Time at or below `on_at`. |
| `above_limit_seconds` | Time above `off_at` (includes allowed exceptions). |
| `allowed_above_seconds` | Part of above-limit time during gaming mode, paused limit or one-time full charge. |
| `charging_seconds` | Time Windows reported `charging = true`. |
| `gaming_seconds` | Time gaming mode kept the charger on. |
| `full_charge_seconds` | Time in one-time charge-to-100% mode. |
| `switches_on`, `switches_off` | Plug switch commands sent that day. |
| `errors` | Failed plug checks recorded that day. |
| `cloud_seconds` | Time controlled through the TP-Link cloud fallback. |
| `cycles` | Estimated battery cycles used that day (discharge counted as before: 100% used = 1 cycle). |
| `health_full_mwh`, `health_design_mwh` | Latest capacity reading for that day, blank if the reading failed. |
| `off_at`, `on_at` | Limits in effect at the end of the day. |

Rows are written only for days with `coverage_seconds > 0`; damaged or
unknown rows are skipped when reading, matching `load_health()`.

## Engine changes (`guard_engine.py`)

### Daily accumulator

- New `DAILY_HEALTH_PATH = core.DATA / "daily-health.csv"` and
  `REPORT_PATH = core.DATA / "health-report.md"`.
- On every `tick()`, add the elapsed time since the previous tick to the
  current day's accumulator using the current battery/mode/plug state:
  - coverage, readable percent (min/max/weighted sum), band classification
  - charging time
  - gaming / full-charge / paused exemption time
  - cloud fallback time
- `_count_discharge()` adds the discharged delta (`(last - now) / 100`) to
  the day's `cycles`.
- `_switch()` increments `switches_on` / `switches_off`.
- `_failed()` increments `errors`.
- `_refresh_health()` stores the day's `health_full_mwh` /
  `health_design_mwh` when the daily reading succeeds.
- The accumulator is persisted in `state.json["daily"]` at most every five
  minutes, and on switches, mode changes, and clean shutdown. A restart on
  the same day continues where it left off.
- When the date changes (or the saved day is older than today), the
  previous day is finalized to `daily-health.csv` and a fresh accumulator
  starts. Missing days are simply absent (no invented zeros). The report
  treats gaps as missing coverage.

### Report generator

- `build_report(rows, health_rows, today, ...) -> str` — pure function so
  it is easy to test without touching disk.
- `write_report(...)` reads `daily-health.csv` + `battery-health.csv` and
  writes `health-report.md` atomically.
- The report is regenerated when a day is finalized, when a new health
  reading arrives, and on demand when the Health tab is opened/refreshed.

## Report contents

Sections:

1. **Header** — date, days with data, current limits.
2. **Today so far** (or **Yesterday** when today has no coverage yet) —
   coverage %, health and 7-day median, charge range and average, in-band
   %, time above limit (split allowed vs unintended), charging time,
   switches, errors, cycle use.
3. **7-day summary** — averages/compliance over the last 7 finalized +
   current days, total cycle use and cycles/day.
4. **Battery health trend** — baseline (first 7-day median), latest
   7-day median, change in percentage points, 30-day slope estimate when
   enough data exists.
5. **Verdict** — two plain-English lines:
   - *Routine*: working / mostly working / not working / too little data.
   - *Battery effect*: too early to tell (< 28 days) / stable / improving /
     declining faster than expected / check reading (large jump).
6. **Notes** — short explanation that Windows health is an estimate and
   what would make a drop worth checking.

## Verdict rules

### Routine (immediate)

Based on the last 7 days with coverage (ignore days with < 1 hour
coverage for the percentage):

- **Working**: ≥ 90% of readable time inside the band or in an allowed
  exception (gaming, paused limit, one-time full charge), and unintended
  time above the limit is < 30 minutes per day on average.
- **Mostly working**: ≥ 75% compliant, or unintended above-limit time
  < 60 minutes per day on average.
- **Not working**: below those.
- **Too little data**: less than 12 hours recorded total, or battery %
  was never readable.

Coverage hours are always shown in the report; sleep/off gaps are not
counted as coverage. Allowed above-limit time is still reported
separately. Plug errors are reported but do not change the verdict by
themselves.

### Battery effect (needs history)

- Uses the **7-day rolling median** of `full_charge_mwh / design_mwh` to
  smooth daily Windows estimates.
  - Require at least 2 readings in the window; use the median of the
    available readings.
- **Too early to tell** until at least 28 calendar days between the first
  and latest health reading (or fewer if we later decide differently —
  documented in the report as a guide, never a diagnosis).
- **Check reading**: single-day change vs previous reading ≥ 3 percentage
  points, or latest 7-day median vs 30-day-ago median ≥ 2 points lower
  (when 30+ days exist). Report suggests calibrating and comparing HP
  Support Assistant / HWiNFO before treating it as real.
- Otherwise report **stable / improving / declining slowly** using the
  7-day median change over the observed period, with no alarming wording:
  - improving: > +0.5 pp
  - declining slowly: < −0.5 pp
  - stable: otherwise
- A 90-day drop of ≥ 5 pp is always shown as "worth checking", not proven
  damage.

### Cycles

- Report cycles used in the last 7 days, cycles/day, and total since
  `cycles_since`. Reset cycle count clears the counter and the report
  reflects the new `cycles_since` date.

## UI (`battery_plug_app.py`, Health tab)

- New "Daily report" panel below the existing health details:
  - latest report summary text (monospace or wrapped label) showing today
    and the verdict lines
  - **Open full report** button opening `health-report.md` in the default
    viewer (like `Open full log`)
  - **Refresh report** is not needed if regenerated on tab show/snapshot;
    keep it simple: regenerate when Health tab is shown and after daily
    health reading.
- `HealthTab.show_state()` regenerates the report and populates the panel.
- Report file is included in the data folder docs/README.

## Tests

New/updated tests:

- `DailyStatsTest`:
  - accumulation over multiple ticks: coverage, weighted average,
    min/max, band buckets, charging, allowed-above exclusion
  - day rollover writes one CSV row and starts empty
  - restart mid-day continues the accumulator from `state.json`
  - discharge delta adds to `cycles`
  - switches, errors, cloud seconds counted
  - health values recorded for the day
  - malformed/partial `daily-health.csv` rows skipped
- `ReportTest`:
  - routine verdict thresholds (working / mostly / not / too little)
  - gaming/full/paused time excluded from unintended above-limit
  - health verdict: too early, stable, improving, declining, jump warning
  - 7-day median smoothing and 30-day comparison
  - report handles empty data and missing health readings
- UI tests:
  - `HealthTab` shows report summary and "Open report" button
  - report regenerated/populated on `show_state`
  - button opens `health-report.md`
- Keep all existing tests passing.

## README / version

- README: document the daily report, files, and what the verdicts mean;
  mention the measurement limitation honestly.
- Bump `__version__` to `2.6.0` when complete.
- Rebuild `.exe` and publish release after tests and CI are green.

## Acceptance criteria

- [ ] Existing `battery-health.csv` unchanged and all prior tests pass.
- [ ] A full day of engine ticks produces one `daily-health.csv` row with
      non-zero coverage and correct band times.
- [ ] Restarting the app mid-day merges instead of overwriting.
- [ ] `health-report.md` is generated with today's data and clear routine +
      health verdicts.
- [ ] Health tab shows the report summary and opens the full report.
- [ ] README explains the report and its limits.
- [ ] Version bumped to 2.6.0 and release built.
