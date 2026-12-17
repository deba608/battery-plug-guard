"""Control of a Tapo/Kasa smart plug: over the LAN, or through the cloud if allowed."""
from __future__ import annotations

import asyncio
import logging
import time

from cloud_plug import CloudError, CloudPlug
from secret_store import unprotect_secret


LOCAL_RETRY_SECONDS = 300  # while on the cloud, how often to look for the plug on the LAN


class PlugError(RuntimeError):
    pass


def normalize_mac(value: str | None) -> str:
    """Reduce a MAC address to bare upper-case hex so formats compare equal."""
    return "".join(ch for ch in (value or "").upper() if ch in "0123456789ABCDEF")


class PlugController:
    """Talks to the plug over the LAN. Tries python-kasa, then plugp100.

    With plug.cloud on and a MAC address set, it uses TP-Link's cloud while the LAN does not work.
    """

    def __init__(self, cfg: dict, logger: logging.Logger, dry_run: bool):
        self.cfg = cfg
        self.log = logger
        self.dry_run = dry_run
        self._device = None
        self._lock = asyncio.Lock()
        self._cloud: CloudPlug | None = None
        self.via_cloud = False
        self._look_locally_at = 0.0
        self._last_backend: str | None = None

    async def _find_by_mac(self) -> str | None:
        """Return the current IP of the plug with the configured MAC, if it answers."""
        wanted = normalize_mac(self.cfg.get("mac"))
        if not wanted:
            return None
        from kasa import Discover

        found = asyncio.get_running_loop().create_future()

        def on_raw(reply: dict) -> None:
            result = reply["discovery_response"].get("result") or {}
            if normalize_mac(result.get("mac")) == wanted and not found.done():
                found.set_result(reply["meta"]["ip"])

        async def ignore(_error) -> None:
            pass  # plugs that python-kasa cannot control still report their MAC

        async def search(target: str) -> None:
            devices = await Discover.discover(
                target=target, discovery_timeout=2 if self._cloud_allowed() else 3,
                on_discovered_raw=on_raw, on_unsupported=ignore)
            for device in devices.values():
                await device.disconnect()

        # Ask the last known address too: a VPN can swallow the broadcast.
        searches = asyncio.gather(*(search(target) for target in ("255.255.255.255", self.cfg["host"])),
                                  return_exceptions=True)
        try:
            await asyncio.wait({found, searches}, return_when=asyncio.FIRST_COMPLETED)
            if found.done():
                return found.result()
            errors = [r for r in searches.result() if isinstance(r, Exception)]
            if len(errors) == 2:
                raise errors[0]
            return None
        finally:
            searches.cancel()
            await asyncio.gather(searches, return_exceptions=True)
            found.cancel()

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
            order.sort(key=lambda name: name != self._last_backend)  # what worked last goes first
            errors = []
            for name in order:
                try:
                    device = await (self._connect_kasa(password) if name == "kasa"
                                    else self._connect_plugp100(password))
                    self._device = device
                    self._last_backend = name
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
        if self.via_cloud and time.monotonic() >= self._look_locally_at:
            await self._look_locally()
        return await self._local_or_cloud(self._local_state, lambda cloud: cloud.state())

    async def _local_state(self):
        device = await asyncio.wait_for(self._ensure(), timeout=60)
        # With the cloud to fall back on, do not wait long for a plug on a network we left.
        await asyncio.wait_for(device.update(), timeout=6 if self._cloud_allowed() else 25)
        value = getattr(device, "is_on", None)
        return value if isinstance(value, bool) else None

    async def _look_locally(self) -> None:
        """Leave the cloud if the plug answers on this network again."""
        self._look_locally_at = time.monotonic() + LOCAL_RETRY_SECONDS
        if await self._on_this_network():
            self.via_cloud = False

    def _cloud_allowed(self) -> bool:
        # Without a MAC address there is no safe way to tell which plug on the account to use.
        return self.cfg.get("cloud") is True and bool(normalize_mac(self.cfg.get("mac")))

    async def _on_this_network(self) -> bool:
        """Look for the plug for about two seconds; a full local attempt takes over twenty."""
        if self._device is not None:
            return True
        try:
            host = await self._find_by_mac()
        except Exception as exc:  # noqa: BLE001 - the cloud may still work
            self.log.debug("search by MAC failed: %r", exc)
            return False
        if host:
            self.cfg["host"] = host
        return host is not None

    async def _local_or_cloud(self, local, remote):
        """Run the local action, or the cloud one if the LAN does not work and it is allowed."""
        if not self._cloud_allowed():
            return await local()
        was_cloud, problem = self.via_cloud, None
        if not was_cloud and await self._on_this_network():
            try:
                return await local()
            except Exception as exc:  # noqa: BLE001 - try the cloud
                problem = exc
                await self._drop_device()
        try:
            if self._cloud is None:
                self._cloud = CloudPlug(self.cfg["username"], unprotect_secret(self.cfg.get("password")),
                                        self.cfg.get("mac") or "", self.log)
            result = await asyncio.to_thread(remote, self._cloud)
        except CloudError as exc:
            if not was_cloud and problem is None:
                try:  # the network may hide the plug from the search but still reach it
                    return await local()
                except Exception as local_exc:  # noqa: BLE001 - both are reported below
                    problem = local_exc
                    await self._drop_device()
            raise PlugError(f"cannot reach plug -> cloud: {exc}"
                            + (f" | local: {problem!r}" if problem else "")) from exc
        if not was_cloud:
            self.log.info("plug connected via the TP-Link cloud (local: %s)",
                          repr(problem) if problem else "not on this network")
            self.via_cloud = True
            self._look_locally_at = time.monotonic() + LOCAL_RETRY_SECONDS
        return result

    def energy(self) -> dict | None:
        """Watts now, and Wh today and this month, as of the last state() call."""
        device = self._device
        if self.dry_run or self.via_cloud or device is None:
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
        await self._local_or_cloud(lambda: self._local_switch(on), lambda cloud: cloud.set_state(on))
        self.log.info("plug -> %s%s", label, " (cloud)" if self.via_cloud else "")

    async def _local_switch(self, on: bool) -> None:
        device = await asyncio.wait_for(self._ensure(), timeout=60)
        await asyncio.wait_for(self._call_toggle(device, on), timeout=6 if self._cloud_allowed() else 25)

    async def reset(self) -> None:
        """Drop the cached connection so the next call reconnects, trying the LAN first.

        The cloud session is kept: it does not depend on the network, and it remembers a
        refused login so that repeated checks cannot lock the account.
        """
        self.via_cloud = False
        await self._drop_device()

    async def _drop_device(self) -> None:
        device, self._device = self._device, None
        disconnect = getattr(device, "disconnect", None)  # python-kasa
        if disconnect is None:  # plugp100
            disconnect = getattr(getattr(device, "client", None), "close", None)
        if callable(disconnect):
            try:
                await asyncio.wait_for(disconnect(), timeout=5)
            except Exception as exc:  # noqa: BLE001 - connection is already being dropped
                self.log.debug("disconnect failed: %r", exc)
