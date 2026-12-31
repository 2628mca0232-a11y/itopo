import sys
import unittest
from datetime import date, datetime

sys.path.insert(0, "scripts")
from config import (
    DAILY_TARGET_UNITS,
    QUESTS,
    URGENT_BOOST_CAP,
    UTC,
    active_quests,
    compute_daily_cap,
    should_skip_precheck,
)


class PacingTests(unittest.TestCase):
    def test_auto_skips_expired_quests(self):
        after_urgent = datetime(2027, 1, 2, 0, 0, 0, tzinfo=UTC)
        slugs = {q.slug for q in active_quests(after_urgent)}
        self.assertEqual(len(slugs), 4)
        self.assertNotIn("get-started-with-agentforce-vibes", slugs)
        self.assertIn("ai-foundations-certifications", slugs)

    def test_urgent_boost_lifts_daily_cap(self):
        before_urgent_deadline = datetime(2026, 12, 31, 12, 0, 0, tzinfo=UTC)
        tracker = {"quests": {}}
        self.assertEqual(compute_daily_cap(tracker, before_urgent_deadline), URGENT_BOOST_CAP)

    def test_normal_cap_when_no_urgent_quest(self):
        mid_jan = datetime(2027, 1, 10, 12, 0, 0, tzinfo=UTC)
        tracker = {"quests": {}}
        self.assertEqual(compute_daily_cap(tracker, mid_jan), DAILY_TARGET_UNITS)

    def test_precheck_does_not_skip_when_urgent_incomplete(self):
        now_utc = datetime(2026, 12, 31, 12, 0, 0, tzinfo=UTC)
        tracker = {
            "last_run_date": "2026-12-31",
            "units_completed_today":  65,
            "quests": {},
        }
        self.assertFalse(should_skip_precheck(tracker, date(2026, 12, 31), now_utc))

    def test_precheck_skips_after_end_date(self):
        after_end = datetime(2027, 4, 2, 0, 0, 0, tzinfo=UTC)
        self.assertTrue(should_skip_precheck({}, date(2027, 4, 1), after_end))
        self.assertEqual(len(QUESTS), 7)


if __name__ == "__main__":
    unittest.main()
