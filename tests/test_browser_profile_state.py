import tempfile
import unittest
from pathlib import Path

from avito_worker.browser_session import _chrome_profile_directory_matches


class BrowserProfileStateTests(unittest.TestCase):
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
