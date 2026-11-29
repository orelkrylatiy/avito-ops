import unittest
from datetime import UTC, datetime
from zoneinfo import ZoneInfo
from avito_worker.followup import schedule_followup


class FollowupScheduleTests(unittest.TestCase):
    def test_delay_uses_elapsed_utc_time(self):
        sent = datetime(2026, 11, 29, 17, 3, tzinfo=ZoneInfo('Asia/Almaty'))
        self.assertEqual(schedule_followup(sent), datetime(2026, 11, 29, 12, 13, tzinfo=UTC))

    def test_quiet_hours_cross_midnight(self):
        sent = datetime(2026, 11, 29, 21, 55, tzinfo=ZoneInfo('Europe/Moscow'))
        self.assertEqual(schedule_followup(sent), datetime(2026, 11, 30, 6, tzinfo=UTC))
        sent = datetime(2026, 11, 30, 8, 30, tzinfo=ZoneInfo('Europe/Moscow'))
        self.assertEqual(schedule_followup(sent), datetime(2026, 11, 30, 6, tzinfo=UTC))

    def test_naive_time_rejected(self):
        with self.assertRaises(ValueError):
            schedule_followup(datetime(2026, 11, 29, 15, 3))
