from datetime import UTC, date, datetime, timedelta
from unittest import TestCase

from backend.research_radar_calendar import next_window


def ny_due(key, checked, latest=None):
    return next_window(key, datetime.fromisoformat(checked + "+00:00"),
                       date.fromisoformat(latest) if latest else None).isoformat(timespec="minutes")


class PublicationWindowsTest(TestCase):
    def test_monthly_and_quarterly_disclosures_follow_observation_not_cache_date(self):
        from backend.research_radar_calendar import publication
        self.assertEqual(ny_due("tic", "2026-12-18T13:48", "2026-10-01"), "2027-01-19T21:15+00:00")
        self.assertEqual(ny_due("tic", "2027-01-19T21:20", "2026-10-01"), "2027-01-22T21:20+00:00")
        self.assertEqual(ny_due("tic", "2027-01-19T21:20", "2026-11-01"), "2027-02-18T21:15+00:00")
        self.assertEqual(ny_due("tic", "2027-02-18T21:20", "2026-12-01"), "2027-03-18T20:15+00:00")
        self.assertEqual(publication("tic", date(2026, 12, 1)).periodEnd, date(2027, 1, 31))
        self.assertEqual(ny_due("etf", "2026-12-18T15:00", "2026-09-30"), "2027-03-11T17:15+00:00")
        self.assertEqual(ny_due("etf", "2027-03-11T16:30", "2026-09-30"), "2027-03-11T18:30+00:00")
        for key, latest in (("etf", date(2026, 12, 31)), ("tic", date(2027, 10, 1)), ("tic", None)):
            self.assertIsNone(next_window(key, datetime(2027, 12, 1, tzinfo=UTC), latest))

    def test_cftc_effective_date_holidays_and_dst(self):
        for checked, expected in [
            ("2026-12-04T22:00", "2026-12-11T21:30"),
            ("2026-12-11T22:00", "2026-12-16T21:30"),
            ("2026-12-16T22:00", "2026-12-18T21:30"),
            ("2026-12-23T22:00", "2026-12-30T21:30"),
            ("2026-12-30T22:00", "2027-01-04T21:30"),
            ("2027-06-16T21:00", "2027-06-21T20:30"),
            ("2027-06-21T21:00", "2027-06-23T20:30"),
        ]:
            with self.subTest(checked):
                self.assertEqual(ny_due("cftc", checked), expected + "+00:00")

    def test_late_publication_one_recheck_and_pre_release_cooldown(self):
        self.assertEqual(ny_due("cftc", "2026-12-18T13:38"), "2026-12-19T13:38+00:00")
        self.assertEqual(ny_due("cftc", "2026-12-18T22:00", "2026-12-14"), "2026-12-19T22:00+00:00")
        self.assertEqual(ny_due("cftc", "2026-12-19T22:00", "2026-12-14"), "2026-12-23T21:30+00:00")
        self.assertEqual(ny_due("h41", "2026-12-17T23:45", "2026-12-09"), "2026-12-20T23:45+00:00")
        self.assertEqual(ny_due("h41", "2026-12-17T23:45", "2026-12-16"), "2026-12-24T23:30+00:00")

    def test_pre_release_fetch_does_not_delay_an_expected_new_period(self):
        self.assertEqual(ny_due("cftc", "2026-12-18T13:38", "2026-12-14"), "2026-12-18T21:30+00:00")
        self.assertEqual(ny_due("cftc", "2026-12-18T21:20", "2026-12-14"), "2026-12-18T23:20+00:00")
        self.assertEqual(ny_due("cftc", "2026-12-18T13:38", "2026-12-16"), "2026-12-19T13:38+00:00")
        self.assertEqual(ny_due("h41", "2026-12-16T08:30", "2026-12-09"), "2026-12-17T23:30+00:00")

    def test_friday_rates_available_only_after_local_day_closes(self):
        for source in ("treasury", "tips"):
            self.assertEqual(ny_due(source, "2026-12-18T15:00"), "2026-12-19T05:15+00:00")
            self.assertEqual(ny_due(source, "2026-12-19T06:00"), "2026-12-22T05:15+00:00")
            self.assertEqual(ny_due(source, "2027-03-13T06:00"), "2027-03-16T04:15+00:00")
        self.assertEqual(ny_due("funding", "2026-12-19T00:02"), "2026-12-21T14:30+00:00")

    def test_all_windows_advance_with_sparse_calendars(self):
        start = datetime(2026, 12, 1, tzinfo=UTC)
        for n in range(410):
            now = start + timedelta(days=n)
            for key in ("treasury", "tips", "cftc", "h41", "funding"):
                check = next_window(key, now)
                self.assertTrue(now < check <= now + timedelta(days=9))
        self.assertIsNone(next_window("cloud", start))
