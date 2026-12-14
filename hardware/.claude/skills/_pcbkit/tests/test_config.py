import _paths  # noqa: F401
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pcbkit import config


class ConfigTests(unittest.TestCase):
    def test_env_override_that_exists_wins(self):
        with tempfile.TemporaryDirectory() as t:
            exe = Path(t) / "fr.exe"
            exe.write_text("x")
            with mock.patch.dict(os.environ, {"PCBKIT_FREEROUTING": str(exe)}):
                self.assertEqual(config.freerouting_exe(), exe)

    def test_env_override_that_is_missing_is_an_error_not_a_fallback(self):
        # the default install may exist on this machine: a typo in the override must still not run it
        with mock.patch.dict(os.environ, {"PCBKIT_FREEROUTING": r"C:\nope\freerouting-cli.exe"}):
            with self.assertRaises(config.ToolMissing) as cm:
                config.freerouting_exe()
        self.assertEqual(cm.exception.tried, [r"C:\nope\freerouting-cli.exe"])

    def test_without_override_the_default_location_is_tried(self):
        env = {k: v for k, v in os.environ.items() if k != "PCBKIT_FREEROUTING"}
        with tempfile.TemporaryDirectory() as t, mock.patch.dict(os.environ, env, clear=True):
            os.environ["USERPROFILE"] = t
            with self.assertRaises(config.ToolMissing) as cm:
                config.freerouting_exe()
            self.assertTrue(cm.exception.tried[0].startswith(t))
            exe = Path(t) / "tools" / "freerouting" / "freerouting-cli.exe"
            exe.parent.mkdir(parents=True)
            exe.write_text("x")
            self.assertEqual(config.freerouting_exe(), exe)


if __name__ == "__main__":
    unittest.main()
