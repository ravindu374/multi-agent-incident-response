"""Information barrier: the controller package must never import the lab (which holds ground truth)."""
import re
import unittest

from oncall.settings import ROOT

LAB_IMPORT = re.compile(r"^\s*(from|import)\s+oncall\b", re.MULTILINE)


class IsolationTest(unittest.TestCase):
    def test_controller_and_agents_do_not_import_the_lab(self):
        for package in ("controller", "agents"):
            with self.subTest(package=package):
                offenders = [p.name for p in (ROOT / package).rglob("*.py") if LAB_IMPORT.search(p.read_text("utf-8"))]
                self.assertEqual(offenders, [])

    def test_the_service_does_not_import_the_lab(self):
        # only its demo wiring (__main__.py) may plug in the lab's simulated executor
        offenders = [p.name for p in (ROOT / "service").rglob("*.py")
                     if p.name != "__main__.py" and LAB_IMPORT.search(p.read_text("utf-8"))]
        self.assertEqual(offenders, [])


if __name__ == "__main__":
    unittest.main()
