"""Config validation, saved state and password encryption tests."""
import copy
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import battery_plug_guard as core  # noqa: E402


class ConfigTest(unittest.TestCase):
    def setUp(self):
        self.cfg = copy.deepcopy(core.DEFAULTS)
        self.cfg["dry_run"] = False

    def test_defaults_are_valid(self):
        self.assertIsNone(core.validate_config(self.cfg))

    def test_limits_must_be_ordered(self):
        self.cfg["battery"]["off_at"] = 30
        self.cfg["battery"]["on_at"] = 80
        self.assertIn("above", core.validate_config(self.cfg))

    def test_values_must_have_the_right_type(self):
        for section, key, value in (
            ("battery", "off_at", "eighty"),
            ("battery", "on_at", True),
            ("battery", "interval_seconds", "soon"),
            ("battery", "interval_seconds", 0),
            ("battery", "protect_below", 150),
            ("gaming", "apps", "game.exe"),
            ("power", "rate", "cheap"),
        ):
            cfg = copy.deepcopy(self.cfg)
            cfg[section][key] = value
            self.assertIsNotNone(core.validate_config(cfg), (section, key, value))
        cfg = copy.deepcopy(self.cfg)
        cfg["dry_run"] = "false"
        self.assertIn("dry_run", core.validate_config(cfg))
        cfg = copy.deepcopy(self.cfg)
        cfg["battery"]["keep_limit_sleep"] = "yes"
        self.assertIn("keep_limit_sleep", core.validate_config(cfg))

    def test_limits_need_a_five_point_gap(self):
        self.cfg["battery"].update(off_at=34, on_at=30)
        self.assertIn("5%", core.validate_config(self.cfg))
        self.cfg["battery"].update(off_at=35, on_at=30)
        self.assertIsNone(core.validate_config(self.cfg))

    def test_interval_matches_the_app_range(self):
        for bad in (14, 3601):
            cfg = copy.deepcopy(self.cfg)
            cfg["battery"]["interval_seconds"] = bad
            self.assertIsNotNone(core.validate_config(cfg), bad)
        self.cfg["battery"]["interval_seconds"] = 15
        self.assertIsNone(core.validate_config(self.cfg))

    def test_host_and_backend_are_checked(self):
        for host in ("", "not-an-ip", "999.1.1.1", "1.2.3", "1.2.3.\u00b2"):
            cfg = copy.deepcopy(self.cfg)
            cfg["plug"]["host"] = host
            self.assertIsNotNone(core.validate_config(cfg), host)
        cfg = copy.deepcopy(self.cfg)
        cfg["plug"]["backend"] = "telnet"
        self.assertIn("backend", core.validate_config(cfg))

    def test_rate_must_be_finite_and_currency_short_text(self):
        for bad in (float("nan"), float("inf"), -1):
            cfg = copy.deepcopy(self.cfg)
            cfg["power"]["rate"] = bad
            self.assertIsNotNone(core.validate_config(cfg), bad)
        for bad in ("", "   ", "rupees"):
            cfg = copy.deepcopy(self.cfg)
            cfg["power"]["currency"] = bad
            self.assertIsNotNone(core.validate_config(cfg), bad)

    def test_notifications_must_be_booleans(self):
        self.assertIsNone(core.validate_config(self.cfg))
        cfg = copy.deepcopy(self.cfg)
        del cfg["notifications"]
        self.assertIsNone(core.validate_config(cfg))
        for bad in ({"sound": "yes", "switches": False},
                    {"sound": True, "switches": 1},
                    "loud"):
            cfg = copy.deepcopy(self.cfg)
            cfg["notifications"] = bad
            self.assertIsNotNone(core.validate_config(cfg), bad)

    def test_mac_must_be_twelve_hex_or_empty(self):
        self.cfg["plug"]["mac"] = ""
        self.assertIsNone(core.validate_config(self.cfg))
        self.cfg["plug"]["mac"] = "AA:BB:CC:DD:EE:FF"
        self.assertIsNone(core.validate_config(self.cfg))
        self.cfg["plug"]["mac"] = "not-a-mac"
        self.assertIsNotNone(core.validate_config(self.cfg))


    def test_config_root_must_be_an_object(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.json"
            path.write_text("[1, 2, 3]", encoding="utf-8")
            with self.assertRaises(ValueError):
                core.load_config(path)


class CloudOptionTest(unittest.TestCase):
    def test_cloud_option_is_on_by_default_and_must_be_a_boolean(self):
        cfg = copy.deepcopy(core.DEFAULTS)
        self.assertIs(cfg["plug"]["cloud"], True)
        self.assertIsNone(core.validate_config(cfg))
        cfg["plug"]["cloud"] = "yes"
        self.assertIn("plug.cloud", core.validate_config(cfg))


class StateTest(unittest.TestCase):
    def test_save_is_atomic_and_round_trips(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "state.json"
            original, core.STATE_PATH = core.STATE_PATH, path
            self.addCleanup(setattr, core, "STATE_PATH", original)
            core.save_state({"plug_on": False, "discharged": 42})
            self.assertEqual(core.load_state(), {"plug_on": False, "discharged": 42})
            self.assertFalse(path.with_suffix(".json.tmp").exists())
            path.write_text("{broken", encoding="utf-8")
            self.assertEqual(core.load_state(), {})


class SecretTest(unittest.TestCase):
    def test_password_round_trips_encrypted(self):
        saved = core.protect_secret("hunter2-secret")
        self.assertTrue(saved.startswith(core.SECRET_PREFIX))
        self.assertNotIn("hunter2", saved)
        self.assertEqual(core.unprotect_secret(saved), "hunter2-secret")

    def test_old_plain_text_configs_still_work(self):
        self.assertEqual(core.unprotect_secret("plain-password"), "plain-password")
        self.assertEqual(core.unprotect_secret(""), "")
        self.assertEqual(core.unprotect_secret(None), "")
        self.assertEqual(core.protect_secret(""), "")

    def test_damaged_secret_raises_clear_error(self):
        with self.assertRaises(ValueError):
            core.unprotect_secret(core.SECRET_PREFIX + "not-base64")


if __name__ == "__main__":
    unittest.main()
