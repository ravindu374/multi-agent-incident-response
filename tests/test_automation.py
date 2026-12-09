"""Block 9b: earned automation (controller/automation.py) and the reviewed file it writes."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from controller.automation import DEFAULT_PATH, always_a_person, earn, load
from controller.memory import Feedback
from controller.plan import INTENTS, PlannedAction


def act(intent: str, target: str = "warehouse", **params) -> PlannedAction:
    return PlannedAction(intent=intent, target=target, params=params, risk=INTENTS[intent].risk, rationale="t")


def experience(fixed=(), failed=()):
    return SimpleNamespace(outcome=Feedback(incident_id="i", resolved=bool(fixed), fixed_by=list(fixed), failed=list(failed)))


class EarnTest(unittest.TestCase):
    def test_a_kind_of_fix_earns_it_with_enough_verified_uses_that_worked(self):
        record = [experience(fixed=[act("restore_config", "metrics-api")])] * 19
        self.assertFalse(earn(record).earned("restore_config"))  # 19 uses: fewer than 20
        self.assertIn("fewer than 20", earn(record).why_not("restore_config"))
        self.assertTrue(earn(record * 2).earned("restore_config"))

    def test_too_many_failures_and_it_has_not_earned_it(self):
        good = [experience(fixed=[act("quarantine_records")])] * 19
        bad = [experience(failed=[act("quarantine_records")])] * 2
        automation = earn(good + bad)
        self.assertEqual((automation.intents["quarantine_records"].worked,
                          automation.intents["quarantine_records"].failed), (19, 2))
        self.assertFalse(automation.earned("quarantine_records"))  # 90.5 % < 95 %
        self.assertIn("below 95%", automation.why_not("quarantine_records"))

    def test_an_incident_counts_once_per_kind_of_fix_and_worked_beats_failed(self):
        both = experience(fixed=[act("restore_config", "metrics-api")], failed=[act("restore_config", "ingest")])
        record = earn([both] * 25).intents["restore_config"]
        self.assertEqual((record.worked, record.failed), (25, 0))

    def test_irreversible_or_high_risk_never_earn_it_whatever_their_record(self):
        record = [experience(fixed=[act("stop_session", pid=7), act("rotate_credential", role="etl")])] * 100
        automation = earn(record)
        self.assertFalse(automation.earned("stop_session"))
        self.assertFalse(automation.earned("rotate_credential"))
        self.assertEqual(automation.why_not("stop_session"), "cannot be undone: always a person")
        # even if someone edits the file by hand, the rule holds
        automation.intents["stop_session"].earned = True
        self.assertFalse(automation.earned("stop_session"))

    def test_a_missing_file_means_nothing_has_earned_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            automation = load(Path(tmp) / "none.json")
        self.assertFalse(any(automation.earned(i) for i in INTENTS))

    def test_the_file_round_trips_and_a_wrong_file_is_refused(self):
        automation = earn([experience(fixed=[act("block_client", "metrics-api", ip="10.0.0.9")])] * 30)
        with tempfile.TemporaryDirectory() as tmp:
            path = automation.save(Path(tmp) / "automation.json")
            self.assertEqual(load(path), automation)
            path.write_text('{"format": "something else"}', encoding="utf-8")
            with self.assertRaises(ValueError):
                load(path)


class ReviewedFileTest(unittest.TestCase):
    """config/automation.json is what a person reviewed and committed."""

    def test_it_loads_and_never_lets_an_irreversible_or_high_risk_fix_run_alone(self):
        self.assertTrue(DEFAULT_PATH.exists(), "config/automation.json is missing: python -m controller automation --write")
        automation = load(DEFAULT_PATH)
        self.assertEqual(set(automation.intents), set(INTENTS))
        for intent in INTENTS:
            if always_a_person(intent):
                self.assertFalse(automation.earned(intent), intent)
        self.assertTrue(any(automation.earned(i) for i in INTENTS))


if __name__ == "__main__":
    unittest.main()
