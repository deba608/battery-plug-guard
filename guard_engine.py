"""Control engine for the desktop app. Contains no UI code.

Runs in its own thread. It applies the charge limits, carries out the user's
commands, records activity, and reports through three callbacks:

    on_snapshot(dict)        current state, after every check
    on_event(dict)           a new entry in the activity list
    on_alert(title, text)    something the user should see now
"""
from __future__ import annotations

import asyncio
import csv
import ctypes
import json
import math
import os
import subprocess
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from ctypes import wintypes
from datetime import date, timedelta
from pathlib import Path

import battery_plug_guard as core

ACTIVITY_PATH = core.DATA / "activity.jsonl"
HEALTH_PATH = core.DATA / "battery-health.csv"
DAILY_HEALTH_PATH = core.DATA / "daily-health.csv"
REPORT_PATH = core.DATA / "health-report.md"

AUTO, PAUSED, FULL = "auto", "paused", "full"
FAILURES_BEFORE_ALERT = 3
MAX_EVENTS = 1000
GAME_CHECK_SECONDS = 10
SETTLE_SECONDS = 6  # charger power and the plug's watt reading lag behind a switch
GAME_GRACE_SECONDS = 120  # a restart or a crash should not toggle the plug
ERROR_RETRY_SECONDS = 15  # pause after an unexpected error before checking again
ACTIVITY_COMPACT_BYTES = 256_000  # trim activity.jsonl once it grows past this size
DAILY_SAVE_SECONDS = 300  # how often the current day's stats are saved to state.json


# ---------------------------------------------------------------- activity ---
def load_events(path: Path | None = None) -> list[dict]:
    path = path or ACTIVITY_PATH
    events = []
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                events.append(json.loads(line))
            except ValueError:
                continue  # a partly written line after a power loss
    return events[-MAX_EVENTS:]


def compact_activity(path: Path | None = None) -> None:
    """Trim the activity file to its newest entries once it has grown large enough."""
    path = path or ACTIVITY_PATH
    if not path.exists() or path.stat().st_size <= ACTIVITY_COMPACT_BYTES:
        return
    keep = path.read_text(encoding="utf-8").splitlines()[-MAX_EVENTS:]
    temporary = path.with_suffix(".jsonl.tmp")
    temporary.write_text("\n".join(keep) + ("\n" if keep else ""), encoding="utf-8")
    os.replace(temporary, path)


def friendly_error(exc: BaseException) -> str:
    text = repr(exc).lower()
    if "decrypt" in text or "dpapi" in text:
        return "Couldn't read the saved Tapo password. Enter it again in Settings."
    if "two-step verification" in text:
        return "The TP-Link cloud needs a two-step verification code, which this app can't enter yet."
    if "cloud login refused" in text:
        return "TP-Link rejected the login. Check the Tapo email and password, then save Settings."
    if "cloud: " in text:
        return ("Can't reach the plug on this Wi-Fi or through the TP-Link cloud. "
                "Check that the laptop and the plug have internet.")
    if any(word in text for word in ("authentic", "credential", "invalid login", "unauthorized")):
        return "The plug rejected the login. Check the Tapo email and password in Settings."
    return ("Can't reach the plug. Connect the laptop to the plug's Wi-Fi, "
            "or turn on the TP-Link cloud option and enter the MAC address in Settings.")


def test_connection(plug: dict, logger, controller_factory=core.PlugController,
                    timeout: float | None = None) -> str:
    """Read the plug's state with the given details, without switching it."""
    if timeout is None:
        timeout = 90.0 if plug.get("cloud") else 35.0  # the cloud is tried after the LAN fails

    async def check() -> str:
        controller = controller_factory(dict(plug), logger, False)
        try:
            on = await asyncio.wait_for(controller.state(), timeout=timeout)
            energy = controller.energy()
            cloud = getattr(controller, "via_cloud", False)
        finally:
            await controller.reset()
        if on is None:
            return "The plug answered but didn't say whether it is on or off."
        text = f"Connected{' through the TP-Link cloud' if cloud else ''}. The plug is {'on' if on else 'off'}"
        if energy and energy.get("watts") is not None:
            text += f", using {energy['watts']:.0f} W"
        return text + "."

    try:
        return asyncio.run(check())
    except Exception as exc:  # noqa: BLE001 - show why the test failed
        logger.error("connection test failed: %r", exc)
        return friendly_error(exc)


# ------------------------------------------------------------------ health ---
def parse_health(xml_text: str) -> tuple[int, int] | None:
    """Return (full charge, design) capacity in mWh from a powercfg XML report."""
    full = design = 0
    for element in ET.fromstring(xml_text).iter():
        tag = element.tag.rsplit("}", 1)[-1]
        if tag == "Battery":
            values = {child.tag.rsplit("}", 1)[-1]: child.text for child in element}
            full += int(values.get("FullChargeCapacity") or 0)
            design += int(values.get("DesignCapacity") or 0)
    return (full, design) if full and design else None


def read_health() -> tuple[int, int] | None:
    with tempfile.TemporaryDirectory() as folder:
        report = Path(folder) / "battery.xml"
        subprocess.run(
            ["powercfg", "/batteryreport", "/xml", "/output", str(report)],
            check=True, capture_output=True, timeout=60,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        return parse_health(report.read_text(encoding="utf-8-sig"))


def record_health(full: int, design: int, path: Path | None = None) -> None:
    """Keep one reading per day, for a long-term trend."""
    path = path or HEALTH_PATH
    today = time.strftime("%Y-%m-%d")
    is_new = not path.exists()
    if not is_new and today in path.read_text(encoding="utf-8"):
        return
    with path.open("a", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        if is_new:
            writer.writerow(["date", "full_charge_mwh", "design_mwh"])
        writer.writerow([today, full, design])


def load_health(path: Path | None = None) -> list[tuple[str, int, int]]:
    """Return (date, full charge, design) for every saved day."""
    path = path or HEALTH_PATH
    if not path.exists():
        return []
    rows = []
    with path.open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            try:
                time.strptime(row["date"], "%Y-%m-%d")
                full, design = int(row["full_charge_mwh"]), int(row["design_mwh"])
            except (KeyError, TypeError, ValueError):
                continue
            if design > 0:
                rows.append((row["date"], full, design))
    return rows


# ----------------------------------------------------------- daily summary ---
DAILY_FIELDS = (
    "date", "coverage_seconds", "known_seconds", "min_percent", "max_percent",
    "avg_percent", "in_band_seconds", "below_limit_seconds", "above_limit_seconds",
    "allowed_above_seconds", "charging_seconds", "gaming_seconds", "full_charge_seconds",
    "switches_on", "switches_off", "errors", "cloud_seconds", "cycles",
    "health_full_mwh", "health_design_mwh", "off_at", "on_at",
)
DAILY_SECONDS = (
    "coverage_seconds", "known_seconds", "in_band_seconds", "below_limit_seconds",
    "above_limit_seconds", "allowed_above_seconds", "charging_seconds", "gaming_seconds",
    "full_charge_seconds", "cloud_seconds",
)
DAILY_COUNTS = ("switches_on", "switches_off", "errors")


def new_daily(day: str, off_at: int = 80, on_at: int = 30) -> dict:
    """A fresh day's charging statistics."""
    record = {
        "date": day, "coverage_seconds": 0.0, "known_seconds": 0.0,
        "min_percent": None, "max_percent": None, "avg_percent": None,
        "in_band_seconds": 0.0, "below_limit_seconds": 0.0, "above_limit_seconds": 0.0,
        "allowed_above_seconds": 0.0, "charging_seconds": 0.0, "gaming_seconds": 0.0,
        "full_charge_seconds": 0.0, "switches_on": 0, "switches_off": 0, "errors": 0,
        "cloud_seconds": 0.0, "cycles": 0.0, "health_full_mwh": None,
        "health_design_mwh": None, "off_at": int(off_at), "on_at": int(on_at),
    }
    return record


def _clean_daily(raw: dict, path_is_csv: bool = False) -> dict:
    """Validate one day's stats; raise ValueError if the row is damaged."""
    if path_is_csv:
        raw = {key: raw.get(key, "") for key in DAILY_FIELDS}
    try:
        day = str(raw["date"])
        time.strptime(day, "%Y-%m-%d")
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("bad date") from exc

    record = new_daily(day)
    for key in DAILY_SECONDS:
        value = raw.get(key, 0)
        number = float(value) if value not in ("", None) else 0.0
        if not math.isfinite(number) or number < 0:
            raise ValueError(key)
        record[key] = number
    for key in DAILY_COUNTS:
        value = raw.get(key, 0)
        number = int(value) if value not in ("", None) else 0
        if number < 0 or (path_is_csv and str(number) != str(value).strip()):
            raise ValueError(key)
        record[key] = number
    cycles = float(raw.get("cycles", 0) or 0)
    if not math.isfinite(cycles) or cycles < 0:
        raise ValueError("cycles")
    record["cycles"] = cycles

    avg = raw.get("avg_percent", "")
    if avg not in ("", None):
        value = float(avg)
        if not math.isfinite(value) or not 0 <= value <= 100:
            raise ValueError("avg_percent")
        record["avg_percent"] = value
    for key in ("min_percent", "max_percent"):
        value = raw.get(key, "")
        if value not in ("", None):
            number = int(value)
            if not 0 <= number <= 100:
                raise ValueError(key)
            record[key] = number
    for key in ("off_at", "on_at"):
        number = int(raw.get(key, 30))
        if not 0 <= number <= 100:
            raise ValueError(key)
        record[key] = number
    for key in ("health_full_mwh", "health_design_mwh"):
        value = raw.get(key, "")
        if value not in ("", None):
            number = int(value)
            if number <= 0:
                raise ValueError(key)
            record[key] = number
    return record


def load_daily_rows(path: Path | None = None) -> list[dict]:
    """Return saved daily summaries, oldest first, skipping damaged rows."""
    path = path or DAILY_HEALTH_PATH
    if not path.exists():
        return []
    rows = []
    try:
        with path.open(newline="", encoding="utf-8") as handle:
            for row in csv.DictReader(handle):
                try:
                    rows.append(_clean_daily(row, path_is_csv=True))
                except (KeyError, TypeError, ValueError):
                    continue
    except OSError:
        return []
    rows.sort(key=lambda row: row["date"])
    return rows


def _daily_csv_row(record: dict) -> dict:
    row = {}
    for key in DAILY_FIELDS:
        value = record.get(key)
        if value is None:
            row[key] = ""
        elif key in DAILY_SECONDS:
            row[key] = int(round(float(value)))
        elif key == "avg_percent":
            row[key] = f"{float(value):.2f}"
        elif key == "cycles":
            row[key] = f"{float(value):.3f}"
        else:
            row[key] = value
    return row


def record_daily(record: dict, path: Path | None = None) -> None:
    """Save one day's summary, replacing an earlier row for the same day."""
    path = path or DAILY_HEALTH_PATH
    if float(record.get("coverage_seconds", 0)) <= 0:
        return
    cleaned = _clean_daily(record)
    rows = {row["date"]: row for row in load_daily_rows(path)}
    rows[cleaned["date"]] = cleaned
    temporary = path.with_suffix(".csv.tmp")
    with temporary.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=DAILY_FIELDS)
        writer.writeheader()
        for day in sorted(rows):
            writer.writerow(_daily_csv_row(rows[day]))
    os.replace(temporary, path)


# ------------------------------------------------------------------ report ---
HEALTH_MIN_DAYS = 28
ROUTINE_MIN_SECONDS = 3600
ROUTINE_MIN_TOTAL_SECONDS = 12 * 3600


def _median(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    middle = len(ordered) // 2
    return ordered[middle] if len(ordered) % 2 else (ordered[middle - 1] + ordered[middle]) / 2


def _health_points(health_rows) -> list[tuple[date, float]]:
    by_day = {}
    for day, full, design in health_rows:
        try:
            when = date.fromisoformat(day)
            pct = 100 * full / design
        except (TypeError, ValueError, ZeroDivisionError):
            continue
        if design > 0 and math.isfinite(pct):
            by_day[when] = pct
    return sorted(by_day.items())


def _health_median(points: list[tuple[date, float]], end: date, days: int = 7) -> float | None:
    start = end - timedelta(days=days - 1)
    return _median([pct for when, pct in points if start <= when <= end])


def _health_analysis(points: list[tuple[date, float]]) -> dict:
    result = {"label": "NO DATA", "text": "No battery health readings yet."}
    if not points:
        return result
    first_day, first_pct = points[0]
    latest_day, latest_pct = points[-1]
    span_days = (latest_day - first_day).days + 1
    baseline = _health_median(points, first_day)
    latest_median = _health_median(points, latest_day)
    change = None if baseline is None or latest_median is None else latest_median - baseline
    previous = points[-2][1] if len(points) > 1 else None
    jump = None if previous is None else latest_pct - previous
    older_30 = (_health_median(points, latest_day - timedelta(days=30))
                if (latest_day - first_day).days >= 30 else None)
    older_90 = (_health_median(points, latest_day - timedelta(days=90))
                if (latest_day - first_day).days >= 90 else None)
    slope_30 = None
    window = [(when, pct) for when, pct in points
              if (latest_day - when).days < 30]
    if len(window) >= 7:
        # Least-squares slope of the last 30 days of readings, in points/day.
        origin = window[0][0]
        xs = [(when - origin).days for when, _ in window]
        ys = [pct for _, pct in window]
        if len(set(xs)) > 1:
            mean_x = sum(xs) / len(xs)
            mean_y = sum(ys) / len(ys)
            denominator = sum((x - mean_x) ** 2 for x in xs)
            if denominator:
                slope_30 = (sum((x - mean_x) * (y - mean_y)
                                for x, y in zip(xs, ys)) / denominator)
    result.update({
        "points": len(points), "first_day": first_day, "latest_day": latest_day,
        "latest_pct": latest_pct, "first_pct": first_pct, "span_days": span_days,
        "baseline_median": baseline, "latest_median": latest_median, "change": change,
        "jump": jump, "older_30": older_30, "older_90": older_90,
        "slope_30": slope_30,
    })
    if jump is not None and abs(jump) >= 3:
        result["check_jump"] = True
    if older_30 is not None and change is not None:
        result["drop_30"] = latest_median - older_30
    if older_90 is not None:
        result["drop_90"] = latest_median - older_90
    if span_days < HEALTH_MIN_DAYS:
        result["label"] = "TOO EARLY TO TELL"
        text = (f"{span_days} day{'s' if span_days != 1 else ''} of health readings. "
                f"Wait for about {HEALTH_MIN_DAYS} days before judging the long-term effect.")
        if result.get("check_jump"):
            text += (f" The latest reading changed {jump:+.1f} points in a day; "
                     "single-day estimates can be noisy.")
        result["text"] = text
        return result
    reasons = []
    if result.get("check_jump"):
        reasons.append(f"latest reading changed {jump:+.1f} points in one day")
    if result.get("drop_30") is not None and result["drop_30"] <= -2.0:
        reasons.append(f"7-day median is {result['drop_30']:+.1f} points vs 30 days ago")
    if result.get("drop_90") is not None and result["drop_90"] <= -5.0:
        reasons.append(f"7-day median is {result['drop_90']:+.1f} points vs 90 days ago")
    if reasons:
        result["label"] = "CHECK READING"
        result["text"] = ("Worth checking: " + "; ".join(reasons) +
                          ". Calibrate the battery (one full charge and discharge) and compare "
                          "with HP Support Assistant or HWiNFO before treating it as real damage.")
    elif change is not None and change > 0.5:
        result["label"] = "IMPROVING"
        result["text"] = (f"7-day median {latest_median:.1f}% vs starting {baseline:.1f}% "
                          f"({change:+.1f} points over {span_days} days).")
    elif change is not None and change < -0.5:
        result["label"] = "DECLINING SLOWLY"
        result["text"] = (f"7-day median {latest_median:.1f}% vs starting {baseline:.1f}% "
                          f"({change:+.1f} points over {span_days} days). Watch the trend over months.")
    else:
        result["label"] = "STABLE"
        result["text"] = (f"7-day median {latest_median:.1f}% vs starting {baseline:.1f}% "
                          f"({change:+.1f} points over {span_days} days).")
    return result


def _span(seconds: float) -> str:
    seconds = max(0, float(seconds))
    minutes = int(round(seconds / 60))
    if minutes < 1:
        return f"{int(round(seconds))} s"
    hours, minutes = divmod(minutes, 60)
    if hours and minutes:
        return f"{hours} h {minutes} min"
    if hours:
        return f"{hours} h"
    return f"{minutes} min"


def _recent_daily(rows: list[dict], today: str, days: int = 7) -> list[dict]:
    end = date.fromisoformat(today)
    start = end - timedelta(days=days - 1)
    out = []
    for row in rows:
        try:
            when = date.fromisoformat(row["date"])
        except (KeyError, TypeError, ValueError):
            continue
        if start <= when <= end:
            out.append(row)
    return out


def _routine_analysis(rows: list[dict], today: str) -> dict:
    recent = _recent_daily(rows, today)
    eligible = [row for row in recent if row["coverage_seconds"] >= ROUTINE_MIN_SECONDS]
    result = {
        "window_days": len(recent), "eligible_days": len(eligible),
        "coverage_hours": 0.0, "band_pct": None, "compliant_pct": None,
        "above_allowed_pct": None, "unintended_per_day": 0.0,
        "errors": sum(row["errors"] for row in eligible),
        "cycles": sum(row["cycles"] for row in eligible),
    }
    if not eligible or sum(row["coverage_seconds"] for row in eligible) < ROUTINE_MIN_TOTAL_SECONDS:
        result["label"] = "TOO LITTLE DATA"
        result["text"] = "Not enough recorded time yet; keep the app running for a day or two."
        return result
    known = sum(row["known_seconds"] for row in eligible)
    if known <= 0:
        result["label"] = "TOO LITTLE DATA"
        result["text"] = "Battery percentage could not be read during the recorded time."
        return result
    coverage = sum(row["coverage_seconds"] for row in eligible)
    above = sum(row["above_limit_seconds"] for row in eligible)
    allowed = sum(row["allowed_above_seconds"] for row in eligible)
    unintended = max(0.0, above - allowed)
    result["coverage_hours"] = coverage / len(eligible) / 3600
    in_band = sum(row["in_band_seconds"] for row in eligible)
    result["band_pct"] = 100 * in_band / known
    # Time above the limit is not a routine failure while gaming, paused or
    # doing a one-time full charge; those seconds are reported separately.
    result["compliant_pct"] = 100 * (in_band + min(allowed, above)) / known
    result["above_allowed_pct"] = 100 * allowed / above if above else 0.0
    result["unintended_per_day"] = unintended / len(eligible)
    detail = (f"{result['band_pct']:.0f}% inside the band, "
              f"{_span(result['unintended_per_day'])}/day above the limit outside allowed modes.")
    if result["compliant_pct"] >= 90 and result["unintended_per_day"] < 30 * 60:
        result["label"] = "WORKING"
        result["text"] = detail
    elif result["compliant_pct"] >= 75 or result["unintended_per_day"] < 60 * 60:
        result["label"] = "MOSTLY WORKING"
        result["text"] = detail
    else:
        result["label"] = "NOT WORKING"
        result["text"] = detail
    return result


def report_facts(daily_rows: list[dict] | None = None, health_rows=None,
                 today: str | None = None, day_seconds: int | None = None,
                 cycles_total: float | None = None, cycles_since: str | None = None) -> dict:
    """All the numbers behind the report, shared by the report and the UI."""
    if daily_rows is None:
        daily_rows = load_daily_rows()
    if health_rows is None:
        health_rows = load_health()
    today = today or time.strftime("%Y-%m-%d")
    try:
        date.fromisoformat(today)
    except (TypeError, ValueError):
        today = time.strftime("%Y-%m-%d")
    if day_seconds is None:
        if today == time.strftime("%Y-%m-%d"):
            local = time.localtime()
            day_seconds = local.tm_hour * 3600 + local.tm_min * 60 + local.tm_sec
        else:
            day_seconds = 86400
    day_seconds = max(1, int(day_seconds))
    rows = sorted(daily_rows, key=lambda row: row["date"])
    by_day = {row["date"]: row for row in rows}
    current = by_day.get(today) or (rows[-1] if rows else None)
    if current is None:
        current_label, current_kind = "No daily stats recorded yet", "none"
    elif current["date"] == today:
        current_label, current_kind = f"Today so far ({today})", "today"
    elif current["date"] == (date.fromisoformat(today) - timedelta(days=1)).isoformat():
        current_label, current_kind = f"Yesterday ({current['date']})", "yesterday"
    else:
        current_label, current_kind = f"Last recorded day ({current['date']})", "last"

    points = _health_points(health_rows)
    health = _health_analysis(points)
    routine = _routine_analysis(rows, today)
    recent = _recent_daily(rows, today)
    limits = current or (recent[-1] if recent else None)
    off_at = int(limits["off_at"]) if limits else 80
    on_at = int(limits["on_at"]) if limits else 30

    coverage = float(current["coverage_seconds"]) if current else 0.0
    known = float(current["known_seconds"]) if current else 0.0
    share = 0.0
    if current:
        share = 100 * coverage / (day_seconds if current["date"] == today else 86400)
    known_pct = 100 * known / coverage if coverage else 0.0
    band_pct = 100 * current["in_band_seconds"] / known if current and known else 0.0
    below_pct = 100 * current["below_limit_seconds"] / known if current and known else 0.0
    above_pct = 100 * current["above_limit_seconds"] / known if current and known else 0.0
    allowed = float(current["allowed_above_seconds"]) if current else 0.0
    above = float(current["above_limit_seconds"]) if current else 0.0
    recent_coverage_hours = sum(row["coverage_seconds"] for row in recent) / 3600
    return {
        "today": today, "day_seconds": day_seconds, "rows": rows,
        "days_recorded": len(rows), "current": current, "current_label": current_label,
        "current_kind": current_kind, "coverage": coverage, "known": known,
        "coverage_share": max(0.0, min(100.0, share)), "known_pct": known_pct,
        "band_pct": band_pct, "below_pct": below_pct, "above_pct": above_pct,
        "allowed_seconds": allowed, "unintended_seconds": max(0.0, above - allowed),
        "limits": {"on_at": on_at, "off_at": off_at},
        "recent": recent, "recent_coverage_hours": recent_coverage_hours,
        "routine": routine, "points": points, "health": health,
        "cycles_total": cycles_total, "cycles_since": cycles_since,
    }


def load_report_facts(today: str | None = None, day_seconds: int | None = None) -> dict:
    """Read the saved CSVs and state and return the facts shown in the report."""
    state = core.load_state()
    try:
        total = float(state.get("discharged", 0)) / 100
    except (TypeError, ValueError):
        total = None
    since = state.get("cycles_since") if isinstance(state.get("cycles_since"), str) else None
    return report_facts(today=today, day_seconds=day_seconds,
                        cycles_total=total, cycles_since=since)


def build_report(daily_rows: list[dict], health_rows, today: str | None = None,
                 day_seconds: int | None = None, cycles_total: float | None = None,
                 cycles_since: str | None = None) -> str:
    """Build a plain-English daily charging and battery-health report."""
    facts = report_facts(daily_rows, health_rows, today=today, day_seconds=day_seconds,
                         cycles_total=cycles_total, cycles_since=cycles_since)
    today = facts["today"]
    rows, current, current_label = facts["rows"], facts["current"], facts["current_label"]
    points, health, routine = facts["points"], facts["health"], facts["routine"]
    recent, off_at, on_at = facts["recent"], facts["limits"]["off_at"], facts["limits"]["on_at"]

    lines = ["# Battery Plug Guard — daily health report", "",
             f"Generated for {today}. Limits: start charging at {on_at}%, stop at {off_at}%. "
             f"Days with daily stats: {len(rows)}.", ""]
    lines += [f"## {current_label}"]
    if current is None:
        lines += ["- No checks recorded yet. Keep the app running; the report fills in after a few minutes."]
    else:
        coverage = current["coverage_seconds"]
        share = facts["coverage_share"]
        known_pct = facts["known_pct"]
        lines.append(f"- Coverage: {_span(coverage)} ({min(100, share):.0f}% of the day); "
                     f"battery % was readable {known_pct:.0f}% of that time.")
        if current["known_seconds"] and current["avg_percent"] is not None:
            lines.append(f"- Battery: range {current['min_percent']}–{current['max_percent']}%, "
                         f"average {current['avg_percent']:.0f}%.")
            known = current["known_seconds"]
            lines.append(f"- Band: {100 * current['in_band_seconds'] / known:.0f}% inside, "
                         f"{100 * current['below_limit_seconds'] / known:.0f}% below, "
                         f"{100 * current['above_limit_seconds'] / known:.0f}% above "
                         f"({_span(current['allowed_above_seconds'])} allowed by gaming/paused/full charge).")
        else:
            lines.append("- Battery: no readable battery percentage yet.")
        lines.append(f"- Charging time: {_span(current['charging_seconds'])}; "
                     f"switches: {current['switches_on']} on / {current['switches_off']} off; "
                     f"errors: {current['errors']}; cloud fallback: {_span(current['cloud_seconds'])}.")
        cycle_text = f"- Cycles used: {current['cycles']:.2f} today"
        if cycles_total is not None:
            cycle_text += f"; {cycles_total:.2f} in total"
            if cycles_since:
                cycle_text += f" since {cycles_since}"
        lines.append(cycle_text + ".")

    lines += ["", "## Last 7 days"]
    if recent:
        coverage_hours = facts["recent_coverage_hours"]
        lines.append(f"- Days with data: {len(recent)} of 7 "
                     f"({routine['eligible_days']} had at least 1 h). Total coverage: {coverage_hours:.1f} h.")
        if routine["band_pct"] is not None:
            lines.append(f"- Inside band: {routine['band_pct']:.0f}% of readable time.")
            lines.append(f"- Above limit outside allowed modes: {_span(routine['unintended_per_day'])}/day "
                         f"({routine['above_allowed_pct']:.0f}% of above-limit time was allowed).")
        lines.append(f"- Cycles used: {routine['cycles']:.2f} "
                     f"({routine['cycles'] / max(1, routine['eligible_days']):.2f}/day); "
                     f"errors: {routine['errors']}.")
    else:
        lines.append("- No daily stats in the last 7 days.")

    lines += ["", "## Battery health"]
    if points:
        latest_day, latest_pct = points[-1]
        day_word = "day" if len(points) == 1 else "days"
        span_word = "day" if health["span_days"] == 1 else "days"
        lines.append(f"- Readings: {len(points)} {day_word}, first {points[0][0].isoformat()} "
                     f"({points[0][1]:.1f}%) to latest {latest_day.isoformat()} ({latest_pct:.1f}%).")
        if health.get("latest_median") is not None and health.get("baseline_median") is not None:
            lines.append(f"- 7-day median: {health['latest_median']:.1f}% vs starting "
                         f"{health['baseline_median']:.1f}% "
                         f"(change {health['change']:+.1f} points over {health['span_days']} {span_word}).")
        if health.get("slope_30") is not None:
            lines.append(f"- 30-day trend: {health['slope_30']:+.3f} points/day "
                         "(least-squares fit, a rough guide only).")
        if current and current.get("health_full_mwh") and current.get("health_design_mwh"):
            lines.append(f"- Latest saved capacity: {current['health_full_mwh']:,} / "
                         f"{current['health_design_mwh']:,} mWh.")
    else:
        lines.append("- No battery health readings yet.")
    lines.append(f"- Battery effect: **{health['label']}** — {health['text']}")

    lines += ["", "## Verdict",
              f"- **Routine: {routine['label']}** — {routine['text']}",
              f"- **Battery effect: {health['label']}** — {health['text']}",
              "", "## Notes",
              "Windows estimates battery health from its own charge data, so single readings can "
              "move by several percent. This report tracks observations; it cannot prove that one "
              "charging habit caused a capacity change. Use the 7-day median and watch the trend "
              "over months."]
    return "\n".join(lines) + "\n"


def write_report(daily_path: Path | None = None, health_path: Path | None = None,
                 report_path: Path | None = None, today: str | None = None,
                 day_seconds: int | None = None) -> str:
    """Regenerate health-report.md from the saved daily and health CSVs."""
    state = core.load_state()
    try:
        total = float(state.get("discharged", 0)) / 100
    except (TypeError, ValueError):
        total = None
    since = state.get("cycles_since") if isinstance(state.get("cycles_since"), str) else None
    text = build_report(
        load_daily_rows(daily_path), load_health(health_path), today=today,
        day_seconds=day_seconds, cycles_total=total, cycles_since=since,
    )
    path = report_path or REPORT_PATH
    temporary = path.with_suffix(".md.tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)
    return text


# ------------------------------------------------------------------- games ---
class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


def running_programs() -> set[str]:
    """Lower-case file names of all running programs. Only reads names, so games' anti-cheat is unaffected."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    for function in (kernel32.Process32FirstW, kernel32.Process32NextW):
        function.argtypes = (wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W))
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    snapshot = kernel32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if snapshot == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    names = set()
    try:
        entry = PROCESSENTRY32W(dwSize=ctypes.sizeof(PROCESSENTRY32W))
        more = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            names.add(entry.szExeFile.lower())
            more = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snapshot)
    return names


# ------------------------------------------------------------------ engine ---
class GuardEngine:
    def __init__(self, on_snapshot, on_event, on_alert, logger, controller_factory=core.PlugController):
        self._on_snapshot = on_snapshot
        self._on_event = on_event
        self._on_alert = on_alert
        self.log = logger
        self._factory = controller_factory

        self.state = core.load_state()
        self.mode = self.state.get("mode", AUTO)
        if self.mode not in (AUTO, PAUSED, FULL):
            self.mode = AUTO
        self._config_error: str | None = None
        self._last_battery = {"percent": None, "ac": False, "charging": False}
        self._load_config()

        self.plug_on: bool | None = None
        self.failures = 0
        self.error: str | None = None
        self._want_on = False        # the user asked for power; retry until it works
        self._full_ticks = 0         # checks spent nearly full and no longer charging
        self._low_ticks = 0
        self._low_alert_at: int | None = None
        self._health: tuple[int, int] | None = None
        self._health_day = ""
        self._energy: dict | None = None
        self.game: str | None = None  # the running game, while gaming mode is active
        self._game_seen = 0.0
        self._skip_game = False  # the user turned the charger off during this game
        self._recheck_at: float | None = None  # set after a switch
        self.state.setdefault("cycles_since", time.strftime("%Y-%m-%d"))
        off_at, on_at = self._limits()
        today = self._today()
        self._daily = new_daily(today, off_at, on_at)
        raw_daily = self.state.get("daily")
        if isinstance(raw_daily, dict):
            try:
                if raw_daily.get("date") == today:
                    self._daily = _clean_daily(raw_daily)
                elif isinstance(raw_daily.get("date"), str) and raw_daily["date"] < today:
                    record_daily(_clean_daily(raw_daily), DAILY_HEALTH_PATH)
            except (OSError, TypeError, ValueError) as exc:
                self.log.warning("could not restore daily stats: %r", exc)
        self.state["daily"] = self._daily
        self._daily_tick_at: float | None = None
        self._daily_saved_at = 0.0

        self._loop: asyncio.AbstractEventLoop | None = None
        self._lock: asyncio.Lock | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()

    def _load_config(self) -> None:
        previous = getattr(self, "cfg", None)
        try:
            cfg = core.load_config(core.CONFIG_PATH)
        except (OSError, ValueError) as exc:
            self._config_error = "Can't read config.json. Fix or delete it, then save your settings."
            self.log.error("could not load config: %r", exc)
            cfg = previous if previous is not None else json.loads(json.dumps(core.DEFAULTS))
        else:
            problem = core.validate_config(cfg)
            if problem:
                self._config_error = f"Settings problem: {problem}"
                self.log.error("invalid config: %s", problem)
                cfg = previous if previous is not None else json.loads(json.dumps(core.DEFAULTS))
            else:
                self._config_error = None
        self.cfg = cfg
        self.dry_run = bool(self.cfg.get("dry_run", True))
        self.controller = self._factory(dict(self.cfg["plug"]), self.log, self.dry_run)

    # ---- thread ----
    def start(self) -> None:
        self._thread = threading.Thread(target=lambda: asyncio.run(self._main()), daemon=True)
        self._thread.start()
        self._ready.wait(10)

    async def _main(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._lock = asyncio.Lock()
        self._stopped = asyncio.Event()
        self._ready.set()
        while not self._stopped.is_set():
            try:
                async with self._lock:
                    await self.tick()
                await self._refresh_health()
                await self._wait_for_next_check()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - never leave the app controlling nothing
                self.log.exception("engine loop error: %r", exc)
                self.error = "The background check stopped unexpectedly. See the log for details."
                self._publish(self._last_battery)
                try:
                    await asyncio.wait_for(self._stopped.wait(), timeout=ERROR_RETRY_SECONDS)
                except TimeoutError:
                    pass
        try:
            await self.controller.reset()
        except Exception as exc:  # noqa: BLE001 - shutting down anyway
            self.log.debug("could not close the plug connection: %r", exc)

    def _interval(self) -> int:
        try:
            return max(15, int(self.cfg["battery"]["interval_seconds"]))
        except (KeyError, TypeError, ValueError):
            return 60

    def _now(self) -> float:
        return time.monotonic()

    def _today(self) -> str:
        return time.strftime("%Y-%m-%d")

    def _limits(self) -> tuple[int, int]:
        try:
            return int(self.cfg["battery"]["off_at"]), int(self.cfg["battery"]["on_at"])
        except (KeyError, TypeError, ValueError):
            return 80, 30

    def _roll_daily_if_needed(self) -> None:
        """Finalize yesterday's stats and start a fresh record for today."""
        today = self._today()
        if self._daily.get("date") == today:
            return
        old = self._daily
        try:
            if isinstance(old.get("date"), str) and old["date"] < today:
                record_daily(old, DAILY_HEALTH_PATH)
        except (OSError, TypeError, ValueError) as exc:
            self.log.error("could not save daily health stats: %r", exc)
        off_at, on_at = self._limits()
        self._daily = new_daily(today, off_at, on_at)
        self.state["daily"] = self._daily
        try:
            core.save_state(self.state)
        except OSError as exc:
            self.log.warning("could not save state: %r", exc)
        self._write_report_safely()

    def _write_report_safely(self) -> None:
        try:
            write_report()
        except Exception as exc:  # noqa: BLE001 - the report is informational
            self.log.warning("could not write the health report: %r", exc)

    def _save_daily_state(self, now: float) -> None:
        try:
            self.state["daily"] = self._daily
            core.save_state(self.state)
            self._daily_saved_at = now
        except OSError as exc:
            self.log.warning("could not save daily stats: %r", exc)
        if self._daily.get("coverage_seconds", 0) > 0:
            try:
                record_daily(self._daily, DAILY_HEALTH_PATH)
            except (OSError, TypeError, ValueError) as exc:
                self.log.warning("could not update daily-health.csv: %r", exc)

    def _track_daily(self, battery: dict) -> None:
        """Add the time since the last check to today's charging summary."""
        now = self._now()
        if self._daily_tick_at is None:
            dt = 0.0
        else:
            # A sleep or shutdown gap is not time the app was watching the battery.
            dt = min(max(0.0, now - self._daily_tick_at), max(120, self._interval() * 2))
        self._daily_tick_at = now
        self._roll_daily_if_needed()
        day = self._daily
        off_at, on_at = self._limits()
        day["off_at"], day["on_at"] = off_at, on_at
        if dt > 0:
            day["coverage_seconds"] += dt
            if battery.get("charging"):
                day["charging_seconds"] += dt
            if self.mode == FULL:
                day["full_charge_seconds"] += dt
            if self.game and not self._skip_game and self.mode == AUTO:
                day["gaming_seconds"] += dt
            percent = battery.get("percent")
            if isinstance(percent, int) and 0 <= percent <= 100:
                known = day["known_seconds"]
                day["known_seconds"] = known + dt
                average = day["avg_percent"]
                day["avg_percent"] = (percent if average is None or known <= 0
                                      else (average * known + percent * dt) / (known + dt))
                day["min_percent"] = percent if day["min_percent"] is None else min(day["min_percent"], percent)
                day["max_percent"] = percent if day["max_percent"] is None else max(day["max_percent"], percent)
                if percent > off_at:
                    day["above_limit_seconds"] += dt
                    exempt = (self.mode in (PAUSED, FULL)
                              or (self.game is not None and not self._skip_game and self.mode == AUTO))
                    if exempt:
                        day["allowed_above_seconds"] += dt
                elif percent <= on_at:
                    day["below_limit_seconds"] += dt
                else:
                    day["in_band_seconds"] += dt
        if getattr(self.controller, "via_cloud", False):
            day["cloud_seconds"] += dt
        if now - self._daily_saved_at >= DAILY_SAVE_SECONDS:
            self._save_daily_state(now)

    async def _wait_for_next_check(self) -> None:
        """Wait for the normal interval, but stop early when a game starts or ends."""
        due = time.monotonic() + self._interval()
        while not self._stopped.is_set() and (left := due - time.monotonic()) > 0:
            try:
                await asyncio.wait_for(self._stopped.wait(), timeout=min(left, GAME_CHECK_SECONDS))
            except TimeoutError:
                pass
            if self._recheck_at is not None and time.monotonic() >= self._recheck_at:
                return
            async with self._lock:
                if self._check_games():
                    return

    def _check_games(self) -> bool:
        """Update gaming mode. Returns True if it started or ended."""
        wanted = {str(app).lower(): str(app) for app in self.cfg["gaming"]["apps"]}
        if not wanted and not self.game:
            return False
        try:
            found = sorted(wanted.keys() & running_programs()) if wanted else []
        except OSError as exc:
            self.log.warning("could not list running programs: %r", exc)
            return False
        now = time.monotonic()
        if found:
            self._game_seen = now
            if self.game is None:
                self.game = wanted[found[0]]
                self._event("info", f"{self.game} started, charger stays on")
                return True
        elif self.game and (not wanted or now - self._game_seen >= GAME_GRACE_SECONDS):
            self._event("info", f"{self.game} closed, normal limit is back")
            self.game = None
            self._skip_game = False
            return True
        return False

    def call(self, name: str):
        """Run a command in the engine thread. Returns a concurrent Future."""
        return asyncio.run_coroutine_threadsafe(self._command(name), self._loop)

    async def _command(self, name: str) -> None:
        async with self._lock:
            await getattr(self, f"_do_{name}")()

    # ---- commands ----
    async def _do_check(self) -> None:
        await self.tick()

    async def _do_charge(self) -> None:
        """Start charging now; the normal limit still stops it."""
        self._skip_game = False
        if self.mode == AUTO and (self.plug_on or self._want_on):
            return self._publish(core.read_battery())
        self._set_mode(AUTO)
        self._want_on = True
        self._event("user", f"You turned the charger on to charge to {self.cfg['battery']['off_at']}%")
        await self.tick()

    async def _do_off(self) -> None:
        """Stop charging now. Charging starts again at the lower limit."""
        self._set_mode(AUTO)
        self._want_on = False
        self._skip_game = self.game is not None
        self._event("user", "You turned the charger off")
        try:
            if self.plug_on is not False:
                await self._switch(False, "Plug turned off")
        except Exception as exc:  # noqa: BLE001 - the check below reports it
            self.log.error("could not turn the plug off: %r", exc)
        await self.tick()

    async def _do_full(self) -> None:
        if self.mode == FULL:
            return self._publish(core.read_battery())
        self._set_mode(FULL)
        self._full_ticks = 0
        self._want_on = True
        self._event("user", "You started a one-time charge to 100%")
        await self.tick()

    async def _do_pause(self) -> None:
        if self.mode == PAUSED:
            return self._publish(core.read_battery())
        self._set_mode(PAUSED)
        self._want_on = True
        self._event("user", "You paused the limit")
        await self.tick()

    async def _do_resume(self) -> None:
        if self.mode == AUTO:
            return self._publish(core.read_battery())
        self._set_mode(AUTO)
        self._want_on = False
        self._event("user", "You resumed the limit")
        await self.tick()

    async def _do_reload(self) -> None:
        await self.controller.reset()
        self._load_config()
        self.failures = 0
        self.plug_on = None
        self._event("user", "You changed the settings")
        await self.tick()

    async def _do_wake(self) -> None:
        await self.controller.reset()  # connections do not survive sleep
        await self.tick()

    async def _do_reset_cycles(self) -> None:
        """Start the estimated cycle count again, for example after a battery replacement."""
        self.state["discharged"] = 0
        self.state["cycles_since"] = time.strftime("%Y-%m-%d")
        core.save_state(self.state)
        self._event("user", "You reset the cycle count")
        await self.tick()

    async def _do_protect(self) -> None:
        """The laptop is about to sleep or shut down and cannot switch the plug later."""
        battery_cfg = self.cfg["battery"]
        percent = core.read_battery()["percent"]
        if percent is None:
            return
        if bool(battery_cfg.get("keep_limit_sleep", False)):
            # Keep the cap: the plug stays off through sleep and only charges if the battery is low,
            # even if the charger was on and charging when sleep started.
            want = percent <= int(battery_cfg["on_at"])
            if self.plug_on is not want:
                await self._switch(
                    want, f"Battery {percent}% before sleep or shutdown, "
                          f"plug turned {'on' if want else 'off'} to keep the limit")
            return
        if self.plug_on:
            return
        limit = int(battery_cfg.get("protect_below", 0))
        if percent >= limit:
            return
        await self._switch(True, f"Battery {percent}% before sleep or shutdown, plug turned on")

    async def _do_quit(self) -> None:
        if self.plug_on is False:
            try:
                await self._switch(True, "App closed, plug turned on")
            except Exception as exc:  # noqa: BLE001 - still quit
                self.log.error("could not turn the plug on before quitting: %r", exc)
        self._save_daily_state(self._now())
        self._stopped.set()

    # ---- one check ----
    async def tick(self) -> None:
        battery = {"percent": None, "ac": False, "charging": False}
        if self._config_error:
            self.error = None
            try:
                battery = core.read_battery()
            except Exception as exc:  # noqa: BLE001 - still report the settings problem
                self.log.error("could not read battery: %r", exc)
            self._last_battery = battery
            self._publish(battery)
            return
        try:
            if self._recheck_at is not None and time.monotonic() >= self._recheck_at:
                self._recheck_at = None
            battery = core.read_battery()
            self._roll_daily_if_needed()
            self._count_discharge(battery["percent"])
            self._check_games()
            actual = await self.controller.state()
            self._energy = self.controller.energy()
            if actual is None:  # test mode: nothing to read, so use the last known state
                actual = self.plug_on if self.plug_on is not None else bool(self.state.get("plug_on", True))
            self._connected(actual)
            if battery["percent"] is not None:
                want, reason = self._decide(battery)
                if want != self.plug_on:
                    await self._switch(want, reason)
            self.log.info(
                "battery=%s%% ac=%s charging=%s plug=%s mode=%s",
                battery["percent"], battery["ac"], battery["charging"],
                "ON" if self.plug_on else "OFF", self.mode,
            )
        except Exception as exc:  # noqa: BLE001 - keep controlling after any failure
            await self._failed(exc)
        self._track_daily(battery)
        self._last_battery = battery
        self._check_low_battery(battery)
        self._publish(battery)

    def _decide(self, battery: dict) -> tuple[bool, str]:
        percent = battery["percent"]
        if self.mode == FULL:
            nearly_full = percent >= 95 and battery["ac"] and not battery["charging"]
            self._full_ticks = self._full_ticks + 1 if nearly_full else 0
            if percent < 100 and self._full_ticks < 3:
                return True, "Plug turned on to charge to 100%"
            self._set_mode(AUTO)
            self._want_on = False
            self._event("info", f"Charge finished at {percent}%, normal limit is back")
        if self.game and not self._skip_game and self.mode == AUTO:
            return True, f"Plug turned on for {self.game}"
        if self._want_on:
            if self.plug_on:
                self._want_on = False
            elif self.mode == PAUSED or percent < int(self.cfg["battery"]["off_at"]):
                return True, "Plug turned on"
            else:
                self._want_on = False
        if self.mode == PAUSED:
            return self.plug_on, ""
        want, reason = core.evaluate(percent, self.plug_on, self.cfg["battery"])
        return want, f"Battery {percent}%, plug turned {'on' if want else 'off'}" if reason else ""

    async def _switch(self, on: bool, text: str) -> None:
        await self.controller.set_state(on)
        self.plug_on = on
        self._roll_daily_if_needed()
        key = "switches_on" if on else "switches_off"
        self._daily[key] = int(self._daily.get(key, 0)) + 1
        self._recheck_at = time.monotonic() + SETTLE_SECONDS
        if self._energy:
            self._energy = {**self._energy, "watts": None if on else 0.0}
        if on:
            self._want_on = False
        self._event("on" if on else "off", f"{text} (test mode)" if self.dry_run else text)
        if not self.dry_run:
            self.state["plug_on"] = on
            self.state["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
            self._save_daily_state(self._now())

    def _connected(self, actual: bool) -> None:
        if self.failures >= FAILURES_BEFORE_ALERT:
            self._event("info", "Connection to the plug restored")
        elif self.plug_on is not None and actual != self.plug_on:
            self._event("on" if actual else "off",
                        f"Plug was turned {'on' if actual else 'off'} outside this app")
        self.failures = 0
        self.error = None
        self.plug_on = actual

    async def _failed(self, exc: Exception) -> None:
        self.log.error("check failed: %r", exc)
        await self.controller.reset()
        self.failures += 1
        self._roll_daily_if_needed()
        self._daily["errors"] = int(self._daily.get("errors", 0)) + 1
        self.error = friendly_error(exc)
        self._energy = None
        if self.failures == FAILURES_BEFORE_ALERT:
            self._event("error", self.error)
            self._on_alert("Plug not responding", self.error)

    def _check_low_battery(self, battery: dict) -> None:
        percent = battery["percent"]
        if percent is None or battery["ac"] or percent > int(self.cfg["battery"]["on_at"]):
            self._low_ticks = 0
            self._low_alert_at = None
            return
        self._low_ticks += 1
        if self._low_ticks < 2:  # give the plug one check to switch on
            return
        if self._low_alert_at is None or percent <= self._low_alert_at - 5:
            self._low_alert_at = percent
            text = f"Battery is at {percent}% and not charging. Turn the plug on in the Tapo app or check the charger."
            self._event("error", text)
            self._on_alert("Battery not charging", text)

    def _count_discharge(self, percent: int | None) -> None:
        """Add up battery use, including use while the app was not running. 100% used is one cycle."""
        last = self.state.get("last_percent")
        if percent is None or percent == last:
            return
        if last is not None and percent < last:
            delta = last - percent
            self.state["discharged"] = self.state.get("discharged", 0) + delta
            self._roll_daily_if_needed()
            self._daily["cycles"] = float(self._daily.get("cycles", 0.0)) + delta / 100
        self.state["last_percent"] = percent
        core.save_state(self.state)

    # ---- reporting ----
    def _set_mode(self, mode: str) -> None:
        self.mode = mode
        self.state["mode"] = mode
        self._save_daily_state(self._now())

    def _event(self, kind: str, text: str) -> None:
        event = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "kind": kind, "text": text}
        self.log.info("activity: %s", text)
        try:
            with ACTIVITY_PATH.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(event) + "\n")
            compact_activity(ACTIVITY_PATH)
        except OSError as exc:
            self.log.error("could not save activity: %r", exc)
        self._on_event(event)

    def _publish(self, battery: dict) -> None:
        self._on_snapshot({
            "percent": battery["percent"],
            "ac": battery["ac"],
            "charging": battery["charging"],
            "plug_on": self.plug_on,
            "error": self.error,
            "config_error": self._config_error,
            "mode": self.mode,
            "dry_run": self.dry_run,
            "on_at": int(self.cfg["battery"]["on_at"]),
            "off_at": int(self.cfg["battery"]["off_at"]),
            "checked": time.time(),
            "health": self._health,
            "game": None if self._skip_game else self.game,
            "energy": self._energy,
            "cloud": getattr(self.controller, "via_cloud", False),
            "settling": self._recheck_at is not None,
            "rate": float(self.cfg["power"]["rate"] or 0),
            "currency": str(self.cfg["power"]["currency"]),
            "cycles": self.state.get("discharged", 0) / 100,
            "cycles_since": self.state["cycles_since"],
        })

    async def _refresh_health(self) -> None:
        today = self._today()
        if self._health_day == today:
            return
        try:
            health = await asyncio.to_thread(read_health)
        except Exception as exc:  # noqa: BLE001 - health is informational; try again next check
            self.log.warning("could not read battery health: %r", exc)
            return
        self._health_day = today
        self._health = health
        if health:
            record_health(*health)
            self._roll_daily_if_needed()
            self._daily["health_full_mwh"], self._daily["health_design_mwh"] = health
            self._save_daily_state(self._now())
            self._write_report_safely()
            self._publish(core.read_battery())
