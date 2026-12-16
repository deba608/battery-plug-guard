#!/usr/bin/env python3
"""Battery Plug Guard.

Keeps a Tapo P110 (or any Kasa/Tapo plug) switching mains AC so the laptop
battery stays inside a healthy window: stop charging at 80%, resume at 30%.

Battery state is read with the Windows API (GetSystemPowerStatus) - no deps.
Plug control is local-LAN via python-kasa (preferred) or plugp100.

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
import base64
import ctypes
import json
import logging
import logging.handlers
import os
import sys
import time
from ctypes import wintypes
from pathlib import Path

__version__ = "2.3.0"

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
    },
    "battery": {
        "off_at": 80,
        "on_at": 30,
        "interval_seconds": 60,
        "settle_seconds": 20,
        "protect_below": 50,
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
    mac = plug.get("mac", "")
    if not isinstance(mac, str) or (mac.strip() and len(normalize_mac(mac)) != 12):
        return "The plug MAC address (plug.mac) needs 12 letters and numbers, or leave it empty."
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
    if limits["off_at"] <= limits["on_at"]:
        return (f"Stop charging ({limits['off_at']}%) must be above start charging "
                f"({limits['on_at']}%) in config.json.")
    interval = whole(battery.get("interval_seconds", 60))
    if interval is None or interval < 1:
        return "Check interval (battery.interval_seconds) must be a whole number of seconds, 1 or more."
    settle = whole(battery.get("settle_seconds", 20))
    if settle is None or settle < 0:
        return "battery.settle_seconds must be a whole number, 0 or more."
    protect = whole(battery.get("protect_below", 0))
    if protect is None or not 0 <= protect <= 100:
        return "battery.protect_below must be a whole number from 0 to 100."
    gaming = cfg.get("gaming", {})
    apps = gaming.get("apps", []) if isinstance(gaming, dict) else None
    if not isinstance(apps, list) or not all(isinstance(app, str) and app.strip() for app in apps):
        return "gaming.apps must be a list of program names."
    power = cfg.get("power", {})
    if not isinstance(power, dict):
        return "The power section in config.json must be an object."
    rate = power.get("rate", 0)
    if isinstance(rate, bool) or not isinstance(rate, (int, float)) or rate < 0:
        return "Electricity rate (power.rate) must be a number, 0 or more."
    if not isinstance(power.get("currency", ""), str):
        return "power.currency must be text, for example the currency symbol."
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


# ------------------------------------------------------------------ secrets ---
SECRET_PREFIX = "dpapi:"
CRYPTPROTECT_UI_FORBIDDEN = 0x01


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _dpapi(data: bytes, protect: bool) -> bytes:
    """Encrypt or decrypt bytes for the signed-in Windows user (DPAPI)."""
    if sys.platform != "win32":
        raise RuntimeError("Windows only (DPAPI)")
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    blob = ctypes.POINTER(_DATA_BLOB)
    crypt32.CryptProtectData.argtypes = (
        blob, wintypes.LPCWSTR, blob, wintypes.LPVOID, wintypes.LPVOID, wintypes.DWORD, blob)
    crypt32.CryptProtectData.restype = wintypes.BOOL
    crypt32.CryptUnprotectData.argtypes = (
        blob, ctypes.POINTER(wintypes.LPWSTR), blob, wintypes.LPVOID, wintypes.LPVOID,
        wintypes.DWORD, blob)
    crypt32.CryptUnprotectData.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = (wintypes.LPVOID,)
    kernel32.LocalFree.restype = wintypes.LPVOID
    source = ctypes.create_string_buffer(data, max(1, len(data)))
    in_blob = _DATA_BLOB(len(data), ctypes.cast(source, ctypes.POINTER(ctypes.c_char)))
    out_blob = _DATA_BLOB()
    if protect:
        ok = crypt32.CryptProtectData(ctypes.byref(in_blob), "Battery Plug Guard", None, None, None,
                                      CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out_blob))
    else:
        ok = crypt32.CryptUnprotectData(ctypes.byref(in_blob), None, None, None, None,
                                        CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out_blob))
    if not ok:
        raise OSError(ctypes.get_last_error(), "Windows could not protect the saved Tapo password")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(out_blob.pbData, wintypes.LPVOID))


def protect_secret(text: str) -> str:
    """Encrypt a secret for this Windows user and mark it so it can be recognised."""
    if not text:
        return ""
    sealed = _dpapi(text.encode("utf-8"), True)
    return SECRET_PREFIX + base64.b64encode(sealed).decode("ascii")


def unprotect_secret(value: str | None) -> str:
    """Decrypt a saved secret. Plain text from older configs is returned unchanged."""
    value = value or ""
    if not value.startswith(SECRET_PREFIX):
        return value
    try:
        sealed = base64.b64decode(value[len(SECRET_PREFIX):], validate=True)
        return _dpapi(sealed, False).decode("utf-8")
    except (OSError, ValueError) as exc:
        raise ValueError("could not decrypt the saved Tapo password") from exc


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


# -------------------------------------------------------------------- plug ---
class PlugError(RuntimeError):
    pass


def normalize_mac(value: str | None) -> str:
    """Reduce a MAC address to bare upper-case hex so formats compare equal."""
    return "".join(ch for ch in (value or "").upper() if ch in "0123456789ABCDEF")


class PlugController:
    """Talks to the plug over the LAN. Tries python-kasa, then plugp100."""

    def __init__(self, cfg: dict, logger: logging.Logger, dry_run: bool):
        self.cfg = cfg
        self.log = logger
        self.dry_run = dry_run
        self._device = None
        self._lock = asyncio.Lock()

    async def _find_by_mac(self) -> str | None:
        """Return the current IP of the plug with the configured MAC, if it answers."""
        wanted = normalize_mac(self.cfg.get("mac"))
        if not wanted:
            return None
        from kasa import Discover

        matches = []

        def on_raw(reply: dict) -> None:
            result = reply["discovery_response"].get("result") or {}
            if normalize_mac(result.get("mac")) == wanted:
                matches.append(reply["meta"]["ip"])

        async def ignore(_error) -> None:
            pass  # plugs that python-kasa cannot control still report their MAC

        found = await Discover.discover(
            discovery_timeout=3, on_discovered_raw=on_raw, on_unsupported=ignore
        )
        for device in found.values():
            await device.disconnect()
        return matches[0] if matches else None

    async def _locate(self) -> None:
        """Follow the plug if the router gave it a new IP. Keeps the old host on failure."""
        try:
            host = await self._find_by_mac()
        except Exception as exc:  # noqa: BLE001 - the configured host may still work
            self.log.warning("search by MAC failed: %r", exc)
            return
        if host and host != self.cfg["host"]:
            self.log.info("plug found by MAC at %s (was %s)", host, self.cfg["host"])
            self.cfg["host"] = host

    async def _connect_kasa(self, password: str):
        from kasa import Credentials, Discover

        creds = Credentials(self.cfg["username"], password)
        try:
            device = await Discover.discover_single(self.cfg["host"], credentials=creds)
        except TypeError:  # older python-kasa signature
            device = await Discover.discover_single(
                self.cfg["host"],
                username=self.cfg["username"],
                password=password,
            )
        await device.update()
        return device

    async def _connect_plugp100(self, password: str):
        try:  # plugp100 >= 6
            from plugp100.common.credentials import AuthCredential
            from plugp100.devices.factory import DeviceConnectConfiguration, connect
        except ImportError:  # plugp100 5.x
            from plugp100.common.credentials import AuthCredential
            from plugp100.new.device_factory import DeviceConnectConfiguration, connect

        config = DeviceConnectConfiguration(
            host=self.cfg["host"],
            credentials=AuthCredential(self.cfg["username"], password),
        )
        device = await connect(config)
        await device.update()
        return device

    async def _ensure(self):
        async with self._lock:
            if self._device is not None:
                return self._device
            password = unprotect_secret(self.cfg.get("password"))
            await self._locate()
            backend = self.cfg.get("backend", "auto").lower()
            order = ["kasa", "plugp100"] if backend == "auto" else [backend]
            errors = []
            for name in order:
                try:
                    device = await (self._connect_kasa(password) if name == "kasa"
                                    else self._connect_plugp100(password))
                    self._device = device
                    self.log.info("plug connected via %s", name)
                    return device
                except Exception as exc:  # noqa: BLE001 - try next backend
                    errors.append(f"{name}: {exc}")
                    self.log.debug("backend %s failed: %s", name, exc)
            raise PlugError("cannot reach plug -> " + " | ".join(errors))

    async def _call_toggle(self, device, on: bool) -> None:
        names = ("turn_on", "turnOn") if on else ("turn_off", "turnOff")
        for name in names:
            fn = getattr(device, name, None)
            if callable(fn):
                await fn()
                return
        fn = getattr(device, "set_state", None)
        if callable(fn):
            await fn(on)
            return
        raise PlugError("device exposes no known on/off method")

    async def state(self):
        """True/False if the plug state is readable, else None."""
        if self.dry_run:
            return None
        device = await asyncio.wait_for(self._ensure(), timeout=60)
        await asyncio.wait_for(device.update(), timeout=25)
        value = getattr(device, "is_on", None)
        return value if isinstance(value, bool) else None

    def energy(self) -> dict | None:
        """Watts now, and Wh today and this month, as of the last state() call."""
        device = self._device
        if self.dry_run or device is None:
            return None
        try:
            if hasattr(device, "get_component"):  # plugp100
                from plugp100.components.energy import EnergyComponent

                component = device.get_component(EnergyComponent)
                info = component.energy_info.info if component and component.energy_info else None
                if not info:
                    return None
                return {
                    "watts": info["current_power"] / 1000,
                    "today_wh": info["today_energy"],
                    "month_wh": info["month_energy"],
                }
            from kasa import Module

            module = device.modules.get(Module.Energy)
            if module is None:
                return None
            return {
                "watts": module.current_consumption,
                "today_wh": module.consumption_today * 1000,
                "month_wh": module.consumption_this_month * 1000,
            }
        except (KeyError, TypeError, AttributeError) as exc:
            self.log.debug("no energy data: %r", exc)
            return None

    async def set_state(self, on: bool) -> None:
        label = "ON" if on else "OFF"
        if self.dry_run:
            self.log.info("[dry-run] would turn plug %s", label)
            return
        device = await asyncio.wait_for(self._ensure(), timeout=60)
        await asyncio.wait_for(self._call_toggle(device, on), timeout=25)
        self.log.info("plug -> %s", label)

    async def reset(self) -> None:
        """Drop the cached connection so the next call reconnects."""
        device, self._device = self._device, None
        disconnect = getattr(device, "disconnect", None)  # python-kasa
        if disconnect is None:  # plugp100
            disconnect = getattr(getattr(device, "client", None), "close", None)
        if callable(disconnect):
            try:
                await asyncio.wait_for(disconnect(), timeout=5)
            except Exception as exc:  # noqa: BLE001 - connection is already being dropped
                self.log.debug("disconnect failed: %r", exc)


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
