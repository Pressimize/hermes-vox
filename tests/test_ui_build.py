"""The generated UI files match their sources, and the Desktop file stays inside what Desktop loads."""

import re
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

try:  # an installed Hermes on PYTHONPATH
    from hermes_cli import plugin_validate_desktop as lint
except ImportError:
    lint = None
SDK = Path(lint.__file__).resolve().parents[1] / "apps/desktop/src/sdk/index.ts" if lint else None


class UiBuildTest(unittest.TestCase):
    def test_generated_files_are_current(self):
        done = subprocess.run([sys.executable, str(ROOT / "ui" / "build.py"), "--check"], capture_output=True,
                              text=True)
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_desktop_file_imports_only_what_the_loader_maps(self):
        source = (ROOT / "desktop" / "plugin.js").read_text(encoding="utf-8")
        imports = re.findall(r'^import .*? from "([^"]+)";', source, re.M)
        self.assertEqual(sorted(set(imports)), ["@hermes/plugin-sdk", "react"])
        self.assertNotIn("__HERMES_", source)

    @unittest.skipUnless(SDK and SDK.is_file(), "needs the source of an installed Hermes")
    def test_desktop_file_uses_names_the_installed_sdk_has(self):
        source, sdk = (ROOT / "desktop" / "plugin.js").read_text(encoding="utf-8"), SDK.read_text(encoding="utf-8")
        self.assertEqual(lint.desktop_surface_findings(source), [])
        self.assertEqual(lint.desktop_review_findings(source), [])
        for name in sorted(set(re.findall(r"\bsdk\.(\w+)", source))):
            self.assertRegex(sdk, rf"(export (const|function) {name}\b|export \{{[^}}]*\b{name}\b)", name)
        for name in sorted(set(re.findall(r"\bhost\.state\.(\w+)", source))):
            self.assertRegex(sdk, rf"\n    {name}: ", name)


if __name__ == "__main__":
    unittest.main()
