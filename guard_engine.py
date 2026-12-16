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
import json
import subprocess
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import battery_plug_guard as core

ACTIVITY_PATH = core.BASE / "activity.jsonl"
HEALTH_PATH = core.BASE / "battery-health.csv"

AUTO, PAUSED, FULL = "auto", "paused", "full"
FAILURES_BEFORE_ALERT = 3
MAX_EVENTS = 1000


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


def friendly_error(exc: BaseException) -> str:
    text = repr(exc).lower()
    if any(word in text for word in ("authentic", "credential", "invalid login", "unauthorized")):
        return "The plug rejected the login. Check the Tapo email and password in Settings."
    return "Can't reach the plug. Check that the laptop and the plug are on the same Wi-Fi."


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

        self._loop: asyncio.AbstractEventLoop | None = None
        self._lock: asyncio.Lock | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()

    def _load_config(self) -> None:
        self.cfg = core.load_config(core.CONFIG_PATH)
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
            async with self._lock:
                await self.tick()
            await self._refresh_health()
            interval = max(15, int(self.cfg["battery"]["interval_seconds"]))
            try:
                await asyncio.wait_for(self._stopped.wait(), timeout=interval)
            except TimeoutError:
                pass
        await self.controller.reset()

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
        self._set_mode(AUTO)
        self._want_on = True
        self._event("user", f"You started charging to {self.cfg['battery']['off_at']}%")
        await self.tick()

    async def _do_full(self) -> None:
        self._set_mode(FULL)
        self._full_ticks = 0
        self._want_on = True
        self._event("user", "You started a one-time charge to 100%")
        await self.tick()

    async def _do_pause(self) -> None:
        self._set_mode(PAUSED)
        self._want_on = True
        self._event("user", "You paused the limit")
        await self.tick()

    async def _do_resume(self) -> None:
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

    async def _do_protect(self) -> None:
        """The laptop is about to sleep or shut down and cannot switch the plug later."""
        limit = int(self.cfg["battery"].get("protect_below", 0))
        percent = core.read_battery()["percent"]
        if percent is None or percent >= limit or self.plug_on:
            return
        await self._switch(True, f"Battery {percent}% before sleep or shutdown, plug turned on")

    async def _do_quit(self) -> None:
        if self.plug_on is False:
            try:
                await self._switch(True, "App closed, plug turned on")
            except Exception as exc:  # noqa: BLE001 - still quit
                self.log.error("could not turn the plug on before quitting: %r", exc)
        self._stopped.set()

    # ---- one check ----
    async def tick(self) -> None:
        battery = {"percent": None, "ac": False, "charging": False}
        try:
            battery = core.read_battery()
            actual = await self.controller.state()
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
        if on:
            self._want_on = False
        self._event("on" if on else "off", f"{text} (test mode)" if self.dry_run else text)
        if not self.dry_run:
            self.state["plug_on"] = on
            self.state["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
            core.save_state(self.state)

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
        self.error = friendly_error(exc)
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

    # ---- reporting ----
    def _set_mode(self, mode: str) -> None:
        self.mode = mode
        self.state["mode"] = mode
        core.save_state(self.state)

    def _event(self, kind: str, text: str) -> None:
        event = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "kind": kind, "text": text}
        self.log.info("activity: %s", text)
        try:
            with ACTIVITY_PATH.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(event) + "\n")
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
            "mode": self.mode,
            "dry_run": self.dry_run,
            "on_at": int(self.cfg["battery"]["on_at"]),
            "off_at": int(self.cfg["battery"]["off_at"]),
            "checked": time.time(),
            "health": self._health,
        })

    async def _refresh_health(self) -> None:
        today = time.strftime("%Y-%m-%d")
        if self._health_day == today:
            return
        self._health_day = today
        try:
            self._health = await asyncio.to_thread(read_health)
            if self._health:
                record_health(*self._health)
                self._publish(core.read_battery())
        except Exception as exc:  # noqa: BLE001 - health is informational
            self.log.warning("could not read battery health: %r", exc)
