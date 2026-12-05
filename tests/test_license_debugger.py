import os
import subprocess
import unittest
from unittest.mock import patch

import agenthub_license as license


class DarwinDebuggerDetectionTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.enterContext(patch.object(license.platform, "system", return_value="Darwin"))
        self.enterContext(patch.object(license.os, "getpid", return_value=1234))

    @patch.object(license.subprocess, "check_output", return_value="    4004\n")
    def test_only_reads_the_running_hubs_flags(self, ps):
        self.assertFalse(license.detect_debugger())
        ps.assert_called_once_with(["/bin/ps", "-p", "1234", "-o", "flags="], text=True, timeout=3)

    @patch.object(license.subprocess, "check_output", return_value="    4804\n")
    def test_traced_hub_still_fails_startup_check(self, _ps):
        with self.assertRaisesRegex(license.LicenseError, "检测到调试环境"):
            license.enforce_anti_debug()

    @patch.object(license.subprocess, "check_output", side_effect=subprocess.TimeoutExpired("/bin/ps", 3))
    def test_existing_environment_checks_still_apply_on_timeout(self, _ps):
        with patch.dict(os.environ, {"DYLD_INSERT_LIBRARIES": "test-only-marker"}):
            self.assertTrue(license.detect_debugger())
