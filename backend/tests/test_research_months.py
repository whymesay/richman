from datetime import UTC, date, datetime
from unittest import TestCase

from backend.research_claude import Packet, _parse
from backend.research_months import inflation_window, verified_months
from backend.research_public import monthly_csv
from backend.research_review import compare
from backend.tests.test_research_claude import result


NOW = datetime(2026, 12, 18, tzinfo=UTC)


def observations(count, *, base=100, skip=None, partial=None):
    rows = ["observation_date,CPIAUCSL,UNRATE"]
    for i in range(count):
        if i == skip:
            continue
        year, month = divmod(2025 * 12 + 10 + i, 12)
        rows.append(f"{year}-{month+1:02d}-01,{base + i},{'' if partial == i else 5 - i/10}")
    return monthly_csv(("\n".join(rows) + "\n").encode(), NOW.date())


class MonthlyReviewTest(TestCase):
    def test_fixed_reference_month_never_slides_forward_on_late_review(self):
        prior = observations(2)
        later = observations(11)
        history = verified_months(later.months, later.facts, NOW.date())
        self.assertEqual(len(history), 11)
        window = inflation_window(prior.facts, history)
        self.assertEqual(window.baseline.month, date(2025, 12, 1))
        self.assertEqual(window.observations[-1].month, date(2026, 3, 1))
        self.assertEqual(window.status, "complete")
        self.assertEqual(len(window.observations), 4)
        revised = observations(5, base=105)
        anchored = inflation_window(prior.facts, revised.months)
        self.assertNotEqual(anchored.observations[0].cpi, anchored.baseline.cpi)
        self.assertEqual(anchored.baseline.cpi, 101)
        self.assertEqual(anchored.observations[-1].cpi, 109)

    def test_gaps_partial_last_month_mismatches_and_wrong_vintage(self):
        prior = observations(2)
        for later in (observations(6, skip=2), observations(6, partial=2)):
            history = verified_months(later.months, later.facts, NOW.date())
            self.assertIsNone(history[2].unemployment)
            window = inflation_window(prior.facts, history)
            self.assertEqual(window.status, "missing")
            self.assertEqual(len(window.observations), 1)
        self.assertEqual(inflation_window(prior.facts, observations(4, partial=3).months).status, "waiting")
        later = observations(8)
        self.assertIsNone(verified_months(later.months, later.facts, date(2026, 6, 1)))
        self.assertIsNone(verified_months(later.months[1:] + later.months[-1:], later.facts, NOW.date()))
        later.months[-2].cpi += .015
        self.assertIsNone(verified_months(later.months, later.facts, NOW.date()))
        self.assertIsNone(inflation_window(observations(3, partial=2).facts, later.months))

    def test_review_has_no_observations_for_another_subject_or_partial_history(self):
        packet = Packet(subject="美国宏观", focus="inflation", facts=observations(2).facts, demo=False)
        reply = result()
        for part in reply["structured_output"].values():
            part["refs"] = ["E2", "E4"]
        saved = _parse(reply, packet, "id", NOW)
        latest = observations(5)
        current = packet.model_copy(update={"facts": latest.facts})
        self.assertEqual(compare(packet, saved, current, months=latest.months).nextInflation.status, "complete")
        self.assertEqual(compare(packet, saved, None, months=latest.months).nextInflation.status, "missing")
