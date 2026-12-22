import pathlib
import re
import unittest

SITE = pathlib.Path(__file__).resolve().parent.parent / "site"


class SiteCacheTests(unittest.TestCase):
    def setUp(self) -> None:
        self.html = (SITE / "index.html").read_text(encoding="utf-8")
        self.worker = (SITE / "sw.js").read_text(encoding="utf-8")

    def test_worker_is_loaded_with_a_relative_address(self) -> None:
        self.assertIn('serviceWorker.register("./sw.js"', self.html)

    def test_scripts_and_styles_carry_a_version(self) -> None:
        # Without ?v= the worker would leave them alone and could not pair them with a saved page.
        files = re.findall(r'(?:src|href)="([^"]+\.(?:js|css)[^"]*)"', self.html)
        self.assertTrue(any("app.js?v=" in f for f in files))
        for name in files:
            self.assertRegex(name, r"\?v=\d+$")

    def test_off_switch_is_present_once(self) -> None:
        self.assertEqual(len(re.findall(r"^const OFF = (?:true|false);$", self.worker, re.M)), 1)


if __name__ == "__main__":
    unittest.main()
