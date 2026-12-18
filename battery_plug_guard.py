#!/usr/bin/env python3
"""Battery Plug Guard.

Keeps a Tapo P110 (or any Kasa/Tapo plug) switching mains AC so the laptop
battery stays inside a healthy window: stop charging at 80%, resume at 30%.

Battery state is read with the Windows API (GetSystemPowerStatus) - no deps.
Plug control is local-LAN via python-kasa (preferred) or plugp100, with TP-Link's cloud
as an optional fallback.

Usage:
    python battery_plug_guard.py --status      # show battery + saved plug state
    python battery_plug_guard.py --once        # evaluate once, act if needed
    python battery_plug_guard.py               # run the loop (default)
    python battery_plug_guard.py --on|--off    # force plug state (live only)
    python battery_plug_guard.py --live        # override dry_run from config
"""
from __future__ import annotations

import argparse
import asyncio
import ctypes
import json
import logging
import logging.handlers
import math
import os
import sys
import time
from ctypes import wintypes
from pathlib import Path

from plug_controller import PlugController, PlugError, normalize_mac
from secret_store import SECRET_PREFIX, protect_secret, unprotect_secret

__version__ = "2.5.0"

IS_EXE = bool(getattr(sys, "frozen", False))
BASE = Path(__file__).resolve().parent  # program files; a temporary folder in the .exe


def data_folder() -> Path:
    """Where settings and logs live: the project folder, or the user's folder for the .exe."""
    if not IS_EXE:
        return BASE
    folder = Path(os.environ["LOCALAPPDATA"]) / "Battery Plug Guard"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


DATA = data_folder()
CONFIG_PATH = DATA / "config.json"
STATE_PATH = DATA / "state.json"
LOG_PATH = DATA / "battery-plug-guard.log"

DEFAULTS = {
    "plug": {
        "host": "192.168.1.50",
        "mac": "",
        "username": "you@example.com",
        "password": "your-tapo-account-password",
        "backend": "auto",
        "cloud": True,
    },
    "battery": {
        "off_at": 80,
        "on_at": 30,
        "interval_seconds": 60,
        "settle_seconds": 20,
        "protect_below": 50,
        "keep_limit_sleep": False,
    },
    "gaming": {"apps": []},
    "power": {"rate": 0.0, "currency": "\u20b9"},
    "notifications": {"sound": True, "switches": False},
    "dry_run": True,
    "log_level": "INFO",
}


# ---------------------------------------------------------------- battery ----
class SYSTEM_POWER_STATUS(ctypes.Structure):
    _fields_ = [
        ("ACLineStatus", ctypes.c_ubyte),
        ("BatteryFlag", ctypes.c_ubyte),
        ("BatteryLifePercent", ctypes.c_ubyte),
        ("SystemStatusFlag", ctypes.c_ubyte),
        ("BatteryLifeTime", wintypes.DWORD),
        ("BatteryFullLifeTime", wintypes.DWORD),
    ]


def read_battery() -> dict:
    """Return {percent, ac, charging, no_battery}. percent is None if unknown."""
    if sys.platform != "win32":
        raise RuntimeError("Windows only (GetSystemPowerStatus)")
    status = SYSTEM_POWER_STATUS()
    if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(status)):
        raise ctypes.WinError()
    pct = status.BatteryLifePercent
    return {
        "percent": None if pct == 255 else int(pct),
        "ac": status.ACLineStatus == 1,
        "charging": bool(status.BatteryFlag & 8),
        "no_battery": status.BatteryFlag == 128,
    }


# ------------------------------------------------------------------ config ---
def deep_merge(base: dict, override: dict) -> dict:
    out = dict(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def load_config(path: Path) -> dict:
    if not path.exists():
        path.write_text(json.dumps(DEFAULTS, indent=2), encoding="utf-8")
        return json.loads(json.dumps(DEFAULTS))
    loaded = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(loaded, dict):
        raise ValueError("config.json must contain a JSON object")
    return deep_merge(DEFAULTS, loaded)


def validate_config(cfg: dict) -> str | None:
    """Return a short description of the first problem, or None if the config can be used."""
    def whole(value) -> int | None:
        if isinstance(value, bool):
            return None
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    if not isinstance(cfg, dict):
        return "config.json must contain a JSON object."
    plug = cfg.get("plug")
    if not isinstance(plug, dict) or not isinstance(plug.get("host"), str) or not plug["host"].strip():
        return "Plug IP address (plug.host) is missing in config.json."
    parts = plug["host"].strip().split(".")
    if len(parts) != 4 or not all(p.isascii() and p.isdigit() and int(p) <= 255 for p in parts):
        return "Plug IP address (plug.host) must look like 192.168.1.50."
    mac = plug.get("mac", "")
    if not isinstance(mac, str) or (mac.strip() and len(normalize_mac(mac)) != 12):
        return "The plug MAC address (plug.mac) needs 12 letters and numbers, or leave it empty."
    if not isinstance(plug.get("cloud", False), bool):
        return "plug.cloud in config.json must be true or false, without quotes."
    if plug.get("backend", "auto") not in ("auto", "kasa", "plugp100"):
        return "plug.backend in config.json must be auto, kasa or plugp100."
    battery = cfg.get("battery")
    if not isinstance(battery, dict):
        return "The battery section is missing in config.json."
    limits = {}
    for key, label in (("off_at", "Stop charging (battery.off_at)"),
                       ("on_at", "Start charging (battery.on_at)")):
        value = whole(battery.get(key))
        if value is None or not 0 <= value <= 100:
            return f"{label} must be a whole number from 0 to 100."
        limits[key] = value
    if limits["off_at"] - limits["on_at"] < 5:
        return (f"Stop charging ({limits['off_at']}%) must be at least 5% above start charging "
                f"({limits['on_at']}%) in config.json.")
    interval = whole(battery.get("interval_seconds", 60))
    if interval is None or not 15 <= interval <= 3600:
        return ("Check interval (battery.interval_seconds) must be a whole number of seconds "
                "from 15 to 3600.")
    settle = whole(battery.get("settle_seconds", 20))
    if settle is None or settle < 0:
        return "battery.settle_seconds must be a whole number, 0 or more."
    protect = whole(battery.get("protect_below", 0))
    if protect is None or not 0 <= protect <= 100:
        return "battery.protect_below must be a whole number from 0 to 100."
    if not isinstance(battery.get("keep_limit_sleep", False), bool):
        return "battery.keep_limit_sleep in config.json must be true or false, without quotes."
    gaming = cfg.get("gaming", {})
    apps = gaming.get("apps", []) if isinstance(gaming, dict) else None
    if not isinstance(apps, list) or not all(isinstance(app, str) and app.strip() for app in apps):
        return "gaming.apps must be a list of program names."
    power = cfg.get("power", {})
    if not isinstance(power, dict):
        return "The power section in config.json must be an object."
    rate = power.get("rate", 0)
    if (isinstance(rate, bool) or not isinstance(rate, (int, float))
            or not math.isfinite(rate) or rate < 0):
        return "Electricity rate (power.rate) must be a number, 0 or more."
    currency = power.get("currency", "")
    if not isinstance(currency, str) or not currency.strip() or len(currency.strip()) > 4:
        return "power.currency must be a short symbol, for example \u20b9 or $."
    notifications = cfg.get("notifications", {})
    if not isinstance(notifications, dict):
        return "The notifications section in config.json must be an object."
    for key, default in (("sound", True), ("switches", False)):
        if not isinstance(notifications.get(key, default), bool):
            return f"notifications.{key} in config.json must be true or false, without quotes."
    if not isinstance(cfg.get("dry_run", True), bool):
        return "dry_run in config.json must be true or false, without quotes."
    if not isinstance(cfg.get("log_level", "INFO"), str):
        return "log_level in config.json must be text."
    return None


def load_state() -> dict:
    if STATE_PATH.exists():
        try:
            return json.loads(STATE_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    return {}


def save_state(state: dict) -> None:
    temporary = STATE_PATH.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(state, indent=2), encoding="utf-8")
    os.replace(temporary, STATE_PATH)


_instance_mutex = None


def acquire_single_instance() -> bool:
    """Return False if another process is already controlling the plug."""
    global _instance_mutex
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
    handle = kernel32.CreateMutexW(None, False, "Local\\BatteryPlugGuard")
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel32.CloseHandle(handle)
        return False
    _instance_mutex = handle  # held until the process exits
    return True


def setup_logging(level: str) -> logging.Logger:
    logger = logging.getLogger("battery-plug-guard")
    level = level if isinstance(level, str) else "INFO"
    logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    if not logger.handlers:
        fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%Y-%m-%d %H:%M:%S")
        fh = logging.handlers.RotatingFileHandler(
            LOG_PATH, maxBytes=512_000, backupCount=3, encoding="utf-8"
        )
        fh.setFormatter(fmt)
        logger.addHandler(fh)
        sh = logging.StreamHandler(sys.stdout)
        sh.setFormatter(fmt)
        logger.addHandler(sh)
    return logger


# ------------------------------------------------------------------ logic ----
def evaluate(percent: int, plug_on: bool, cfg: dict) -> tuple[bool, str | None]:
    off_at = int(cfg["off_at"])
    on_at = int(cfg["on_at"])
    if off_at <= on_at:
        raise ValueError(f"off_at ({off_at}) must be greater than on_at ({on_at})")
    if plug_on and percent >= off_at:
        return False, f"battery {percent}% >= off_at {off_at}% -> cut AC"
    if not plug_on and percent <= on_at:
        return True, f"battery {percent}% <= on_at {on_at}% -> restore AC"
    return plug_on, None


async def run_once(controller: PlugController, state: dict, cfg: dict, logger: logging.Logger) -> bool:
    battery = read_battery()
    # The plug itself is the source of truth; saved state is only a fallback.
    actual = await controller.state()
    plug_on = bool(state.get("plug_on", True)) if actual is None else actual
    logger.info(
        "battery=%s%% ac=%s charging=%s plug=%s",
        battery["percent"], battery["ac"], battery["charging"],
        "ON" if plug_on else "OFF",
    )
    percent = battery["percent"]
    if percent is None:
        logger.warning("battery percent unknown - nothing to do")
        return False
    desired, reason = evaluate(percent, plug_on, cfg["battery"])
    if reason is None:
        return False
    logger.info(reason)
    await controller.set_state(desired)
    state["plug_on"] = desired
    state["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
    if not controller.dry_run:
        save_state(state)
    return True


async def loop(controller: PlugController, state: dict, cfg: dict, logger: logging.Logger) -> None:
    interval = max(15, int(cfg["battery"]["interval_seconds"]))
    settle = max(0, int(cfg["battery"]["settle_seconds"]))
    while True:
        try:
            changed = await run_once(controller, state, cfg, logger)
        except KeyboardInterrupt:
            raise
        except Exception as exc:  # noqa: BLE001 - keep daemon alive
            logger.error("cycle failed: %r", exc)
            await controller.reset()
            changed = False
        await asyncio.sleep(settle if changed else interval)


# -------------------------------------------------------------------- main ---
def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Keep battery healthy via smart plug AC switching.")
    parser.add_argument("--config", default=str(CONFIG_PATH))
    parser.add_argument("--status", action="store_true", help="print battery + saved plug state")
    parser.add_argument("--once", action="store_true", help="run one evaluation and exit")
    parser.add_argument("--on", action="store_true", help="force plug ON (live)")
    parser.add_argument("--off", action="store_true", help="force plug OFF (live)")
    parser.add_argument("--live", action="store_true", help="disable dry_run for this run")
    parser.add_argument("--dry-run", action="store_true", help="force dry_run for this run")
    args = parser.parse_args(argv)

    try:
        cfg = load_config(Path(args.config))
    except (OSError, ValueError) as exc:
        print(f"Could not read {args.config}: {exc}", file=sys.stderr)
        return 1
    problem = validate_config(cfg)
    if problem:
        print(f"Settings problem: {problem}", file=sys.stderr)
        return 1
    logger = setup_logging(cfg.get("log_level", "INFO"))
    state = load_state()

    dry_run = bool(cfg.get("dry_run", True))
    if args.live or args.on or args.off:
        dry_run = False
    if args.dry_run:
        dry_run = True
    controller = PlugController(cfg["plug"], logger, dry_run)

    if args.status:
        battery = read_battery()
        logger.info("battery: %s%% | ac=%s | charging=%s", battery["percent"], battery["ac"], battery["charging"])
        logger.info("saved plug state: %s | dry_run=%s", "ON" if state.get("plug_on", True) else "OFF", dry_run)
        return 0

    if not (args.on or args.off or args.once) and not acquire_single_instance():
        logger.error("Battery Plug Guard is already running")
        return 1

    async def runner():
        try:
            if args.on or args.off:
                await controller.set_state(bool(args.on))
                if not dry_run:
                    state["plug_on"] = bool(args.on)
                    state["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
                    save_state(state)
                return
            if args.once:
                await run_once(controller, state, cfg, logger)
                return
            await loop(controller, state, cfg, logger)
        finally:
            await controller.reset()

    try:
        asyncio.run(runner())
    except KeyboardInterrupt:
        logger.info("stopped by user")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
