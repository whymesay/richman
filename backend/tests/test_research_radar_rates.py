from unittest import TestCase
from unittest.mock import patch

from backend.research_public import real_curve, refresh_feed, treasury_curve
from backend.research_radar_rates import rate_watch
from backend.research_store import ResearchStore
from backend.tests.test_research_public import curve
from backend.tests.test_research_real_rates import NOW, xml

DAYS = (10, 11, 14, 15, 16, 17)


class RateWatchTest(TestCase):
    def check(self, nominal=4.06, real=2.06, days=DAYS):
        store = ResearchStore()
        self.addCleanup(store.close)
        left = treasury_curve(curve([(i, 3, 4 if i != 17 else nominal) for i in DAYS]), NOW.date())
        right = real_curve(xml([(i, 2 if i != 17 else real) for i in days]), NOW.date())
        with patch("backend.research_public.fetch_public", side_effect=[left, right]) as fetch:
            refresh_feed(store, "treasury", NOW)
            refresh_feed(store, "tips", NOW)
            with store.connect() as db:
                db.execute("BEGIN")
                r = rate_watch(store, db, NOW)
                self.assertEqual(db.total_changes, 0)
            self.assertEqual(fetch.call_count, 2)
        return r

    def test_quiet_window_and_compensating_shocks(self):
        quiet = self.check()
        self.assertEqual((quiet.state, quiet.nominalBp, quiet.realBp, quiet.compensationBp),
                         ("paired", 6, 6, 0))
        self.assertIsNone(quiet.trigger)
        self.assertEqual(self.check(real=1.85).trigger, "offsetWatch")
        self.assertEqual(self.check(real=1.80).trigger, "offsetPriority")
        self.assertEqual(self.check(nominal=4.15, real=1.75).trigger, "nominal")

    def test_mismatched_days_and_gaps_do_not_hide_a_nominal_warning(self):
        stale = self.check(nominal=4.19, days=DAYS[:-1])
        self.assertEqual((stale.state, stale.nominalDate.day, stale.realDate.day), ("unpaired", 17, 16))
        self.assertEqual((stale.trigger, stale.nominalBp), ("nominal", 19))
        self.assertIsNone(stale.realBp)
        gap = self.check(days=DAYS[:3]+DAYS[4:])
        self.assertEqual(gap.state, "incomplete")
        self.assertIsNone(gap.compensationBp)
        self.assertIsNone(gap.trigger)
