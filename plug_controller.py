"""Local-LAN control of a Tapo/Kasa smart plug."""
from __future__ import annotations

import asyncio
import logging

from secret_store import unprotect_secret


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
