"""Cloud control and the fallback to it, against a simulated TP-Link server."""
import asyncio
import logging
import ssl
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import cloud_plug  # noqa: E402
import guard_engine as ge  # noqa: E402
import plug_controller as pc  # noqa: E402

LOG = logging.getLogger("test-cloud")
LOG.addHandler(logging.NullHandler())
LOG.propagate = False
MAC = "AA-BB-CC-DD-EE-FF"


class FakeServer:
    def __init__(self):
        self.on, self.version, self.online = True, 5, 1
        self.mac, self.region = "AABBCCDDEEFF", "ap-southeast-1"
        self.login = {"error_code": 0, "result": {"token": "TOKEN"}}
        self.logins, self.writes, self.hosts = 0, [], set()
        self.lists = 0
        self.expire = self.fail_writes = 0
        self.responds = True

    def __call__(self, url, _context, body=None, headers=None, method="GET", link=None):
        self.hosts.add(url.split("/")[2])
        call = (body or {}).get("method")
        if call == "login":
            self.logins += 1
            return self.login
        if call == "getDeviceList":
            return {"error_code": 0, "result": {"deviceList": [
                {"deviceMac": self.mac, "deviceId": "ID", "deviceRegion": self.region}]}}
        if self.expire:
            self.expire -= 1
            raise cloud_plug.CloudTokenExpired("refused")
        if method == "PATCH":
            if self.fail_writes:
                self.fail_writes -= 1
                raise cloud_plug.CloudError("HTTP 500")
            assert body["version"] == self.version + 1
            self.version += 1
            self.writes.append(body["state"]["desired"]["on"])
            if self.responds:
                self.on = self.writes[-1]
            return {"version": self.version}
        if "shadows" in url:
            return {"shadows": [{"version": self.version, "state": {"reported": {"on": self.on}}}]}
        self.lists += 1
        return {"data": [{"thingName": "ID", "status": self.online}]}


class CloudCase(unittest.TestCase):
    def setUp(self):
        self.server = FakeServer()
        for target, name, value in ((cloud_plug, "request", self.server),
                                    (cloud_plug.time, "sleep", lambda _: None),
                                    (cloud_plug, "CONFIRM_SECONDS", 0)):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)


class CloudPlugTest(CloudCase):
    def setUp(self):
        super().setUp()
        self.plug = cloud_plug.CloudPlug("me@example.com", "secret", MAC, LOG)

    def test_reads_and_switches_with_one_login(self):
        self.assertTrue(self.plug.state())
        self.plug.set_state(False)
        self.assertFalse(self.plug.state())
        self.assertEqual((self.server.writes, self.server.logins), ([False], 1))
        self.assertEqual(self.server.hosts, {"wap.tplinkcloud.com", "aps1-app-server.iot.i.tplinknbu.com"})

    def test_logs_in_again_when_the_token_expires(self):
        self.plug.state()
        self.server.expire = 1
        self.assertTrue(self.plug.state())
        self.assertEqual(self.server.logins, 2)

    def test_refused_login_is_not_repeated(self):
        for login in ({"error_code": -20601, "msg": "Incorrect"},
                      {"error_code": 0, "result": {"errorCode": "-20677", "errorMsg": "MFA"}}):
            self.server.login, self.server.logins = login, 0
            plug = cloud_plug.CloudPlug("me@example.com", "secret", MAC, LOG)
            for _ in range(5):
                with self.assertRaises(cloud_plug.CloudLoginError):
                    plug.state()
            self.assertEqual(self.server.logins, 1)

    def test_offline_plug_is_not_trusted(self):
        self.server.online = 0
        with self.assertRaisesRegex(cloud_plug.CloudError, "offline"):
            self.plug.state()

    def test_first_online_check_runs_even_just_after_boot(self):
        # time.monotonic() on Windows is uptime, which can start below the throttle window.
        with mock.patch.object(cloud_plug.time, "monotonic", return_value=5.0):
            self.assertTrue(self.plug.state())
        self.assertEqual(self.server.lists, 1)

    def test_online_check_is_not_repeated_on_every_read(self):
        self.assertTrue(self.plug.state())
        self.assertTrue(self.plug.state())
        self.assertEqual(self.server.lists, 1)
        self.plug._online_checked -= cloud_plug.ONLINE_CHECK_SECONDS + 1
        self.assertTrue(self.plug.state())
        self.assertEqual(self.server.lists, 2)
        self.server.online = 0
        self.plug._online_checked -= cloud_plug.ONLINE_CHECK_SECONDS + 1
        with self.assertRaisesRegex(cloud_plug.CloudError, "offline"):
            self.plug.state()

    def test_write_is_retried_but_must_be_confirmed(self):
        self.server.fail_writes = 2
        self.plug.set_state(False)
        self.assertEqual(self.server.writes, [False])
        self.server.responds = False
        with self.assertRaisesRegex(cloud_plug.CloudError, "confirm"):
            self.plug.set_state(True)

    def test_other_plugs_and_other_hosts_are_refused(self):
        self.server.mac = "112233445566"
        with self.assertRaisesRegex(cloud_plug.CloudError, "MAC"):
            self.plug.state()
        for url in ("https://evil.com", "https://aps1-wap.tplinkcloud.com.evil.com", ""):
            with self.assertRaises(cloud_plug.CloudError):
                cloud_plug.region_of({"appServerUrl": url})
        self.assertEqual(cloud_plug.region_of({"appServerUrl": "https://aps1-wap.tplinkcloud.com"}), "aps1")

    def test_certificate_file_loads(self):
        self.assertEqual(len(ssl.create_default_context(cafile=str(cloud_plug.CA_FILE)).get_ca_certs()), 1)


class SearchTest(unittest.TestCase):
    """The search by MAC, with python-kasa's discovery replaced."""

    def find(self, discover):
        from kasa import Discover
        controller = pc.PlugController({"host": "192.0.2.1", "mac": MAC, "cloud": True}, LOG, False)
        with mock.patch.object(Discover, "discover", discover):
            return asyncio.run(asyncio.wait_for(controller._find_by_mac(), 5))

    def test_stops_at_the_first_match_and_survives_one_failed_search(self):
        async def discover(target, on_discovered_raw, **_):
            if target == "255.255.255.255":
                raise OSError("no broadcast")
            on_discovered_raw({"discovery_response": {"result": {"mac": MAC}}, "meta": {"ip": "192.0.2.1"}})
            await asyncio.sleep(60)
        self.assertEqual(self.find(discover), "192.0.2.1")

    def test_ignores_other_devices_and_reports_a_dead_network(self):
        async def other(target, on_discovered_raw, **_):
            on_discovered_raw({"discovery_response": {"result": {"mac": "112233445566"}}, "meta": {"ip": "x"}})
            return {}
        self.assertIsNone(self.find(other))

        async def dead(target, **_):
            raise OSError("no network")
        with self.assertRaises(OSError):
            self.find(dead)


class LocalDevice:
    is_on = True
    broken = False

    async def update(self):
        if self.broken:
            raise OSError("no route")

    async def turn_on(self):
        self.is_on = True

    async def turn_off(self):
        self.is_on = False


class FallbackTest(CloudCase):
    def make(self, cloud=True, local=None, dry_run=False):
        controller = pc.PlugController({"host": "192.0.2.1", "mac": MAC, "username": "me@example.com",
                                        "password": "secret", "cloud": cloud}, LOG, dry_run)
        self.tries = 0
        self.local = local

        async def ensure():
            self.tries += 1
            if self.local is None:
                raise pc.PlugError("cannot reach plug -> kasa: timed out")
            return self.local

        async def find():
            return "192.0.2.9" if self.local else None

        controller._ensure, controller._find_by_mac = ensure, find
        return controller

    def test_local_network_is_preferred(self):
        controller = self.make(local=LocalDevice())
        self.assertTrue(asyncio.run(controller.state()))
        self.assertFalse(controller.via_cloud)
        self.assertEqual(self.server.logins, 0)

    def test_cloud_is_never_used_unless_allowed(self):
        with self.assertRaises(pc.PlugError):
            asyncio.run(self.make(cloud=False).state())
        self.assertIsNone(asyncio.run(self.make(dry_run=True).state()))
        no_mac = self.make()
        no_mac.cfg["mac"] = ""
        with self.assertRaises(pc.PlugError):
            asyncio.run(no_mac.state())
        self.assertEqual(self.server.hosts, set())

    def test_falls_back_then_returns_to_the_local_network(self):
        async def run():
            controller = self.make()
            self.assertTrue(await controller.state())
            await controller.set_state(False)
            self.assertFalse(await controller.state())
            self.assertTrue(controller.via_cloud)
            self.assertIsNone(controller.energy())
            self.assertEqual(self.tries, 0)  # the slow local attempt is skipped
            self.local = LocalDevice()
            controller._look_locally_at = 0
            self.assertTrue(await controller.state())
            self.assertFalse(controller.via_cloud)
            self.assertEqual(controller.cfg["host"], "192.0.2.9")
        asyncio.run(run())

    def test_changing_wifi_moves_a_working_connection_to_the_cloud(self):
        async def run():
            controller = self.make(local=LocalDevice())
            await controller.state()
            self.local.broken = True
            self.assertTrue(await controller.state())
            self.assertTrue(controller.via_cloud)
        asyncio.run(run())

    def test_tries_locally_when_both_the_search_and_the_cloud_fail(self):
        self.server.online = 0

        async def run():
            controller = self.make(local=LocalDevice())

            async def hidden():
                return None
            controller._find_by_mac = hidden
            self.assertTrue(await controller.state())
            self.assertFalse(controller.via_cloud)
            self.assertEqual(self.tries, 1)
        asyncio.run(run())

    def test_refused_login_survives_a_reset(self):
        self.server.login = {"error_code": -20601, "msg": "Incorrect"}

        async def run():
            controller = self.make()
            for _ in range(3):
                with self.assertRaises(pc.PlugError) as caught:
                    await controller.state()
                await controller.reset()
            self.assertIn("rejected the login", ge.friendly_error(caught.exception))
        asyncio.run(run())
        self.assertEqual(self.server.logins, 1)

    def test_connection_test_names_the_cloud(self):
        message = ge.test_connection({"cloud": True}, LOG, lambda *_: self.make())
        self.assertEqual(message, "Connected through the TP-Link cloud. The plug is on.")
        self.server.online = 0
        message = ge.test_connection({"cloud": True}, LOG, lambda *_: self.make())
        self.assertIn("through the TP-Link cloud", message)
        self.assertIn("Can't reach", message)


if __name__ == "__main__":
    unittest.main()
