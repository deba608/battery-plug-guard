"""Start-at-sign-in test. Uses its own registry key, not the real one."""
import sys
import unittest
import winreg
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import battery_plug_app as app  # noqa: E402


class StartupTest(unittest.TestCase):
    def test_on_and_off(self):
        original, app.RUN_KEY = app.RUN_KEY, r"Software\\BatteryPlugGuardTest"
        self.addCleanup(setattr, app, "RUN_KEY", original)
        self.addCleanup(winreg.DeleteKey, winreg.HKEY_CURRENT_USER, app.RUN_KEY)
        app.set_start_at_sign_in(False)
        self.assertFalse(app.starts_at_sign_in())
        app.set_start_at_sign_in(True)
        self.assertTrue(app.starts_at_sign_in())
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, app.RUN_KEY) as key:
            self.assertTrue(winreg.QueryValueEx(key, app.RUN_NAME)[0].endswith('" --background'))
        app.set_start_at_sign_in(False)
        self.assertFalse(app.starts_at_sign_in())


if __name__ == "__main__":
    unittest.main()
