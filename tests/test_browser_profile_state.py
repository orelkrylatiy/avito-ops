import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from avito_worker.browser_session import _chrome_executable, _chrome_profile_directory_matches


class BrowserProfileStateTests(unittest.TestCase):
    def test_configured_browser_binary_is_used(self):
        with tempfile.TemporaryDirectory() as directory:
            executable = Path(directory) / "chromium"
            executable.write_text("binary")
            executable.chmod(0o700)
            with patch.dict("os.environ", {"AVITO_CHROME_EXECUTABLE": str(executable)}):
                self.assertEqual(_chrome_executable(), str(executable.resolve()))

    def test_default_profile_without_explicit_flag_requires_local_state_match(self):
        with tempfile.TemporaryDirectory() as directory:
            profile = Path(directory)
            (profile / "Local State").write_text('{"profile":{"last_used":"Default"}}')
            self.assertTrue(_chrome_profile_directory_matches(profile, "Default", []))
            self.assertFalse(_chrome_profile_directory_matches(profile, "Profile 1", []))
            self.assertFalse(_chrome_profile_directory_matches(
                profile, "Default", ["--profile-directory=Profile 1"]
            ))


if __name__ == "__main__":
    unittest.main()
