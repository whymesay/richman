from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from backend.app import create_app
from backend.demo import DemoUsEquityProvider
from backend.research_fomc import FOMC_URL, meeting_windows, parse_decision, statement_days, statement_url
from backend.research_claude import ClaudeError, Packet, _parse
from backend.research_public import policy_facts
from backend.research_rates import TreasuryDay
from backend.research_store import ResearchStore


NOW = datetime(2026, 12, 18, 14, tzinfo=UTC)
ROOT = "/api/v1/research/claude"
DAY = date(2026, 12, 9)


def decision(action="raise", amount="by 1/4 percentage point to", interval="4 to 4-1/4"):
    return f"""<p class="article__time">December 09, 2026</p>
        <h3 class="title">Federal Reserve issues FOMC statement</h3>
        <p>The Committee decided to {action} the target range for the federal funds rate {amount} {interval} percent.</p>
        <p>One voter preferred to raise the target range for the federal funds rate by 1/2 percentage point.</p>
        <script>untrusted body</script>""".encode()


def meeting(stamp):
    return f"""<div class="row fomc-meeting" "><div>Statement:
        <a href="/monetarypolicy/files/monetary{stamp}a1.pdf">PDF</a>
        <a href="/newsevents/pressreleases/monetary{stamp}a.htm">HTML</a>
        <a href="/newsevents/pressreleases/monetary{stamp}a1.htm">Implementation</a>
        </div></div>""".encode()


def treasury():
    entries = [f"""<entry><content><properties xmlns="urn:test">
      <NEW_DATE>2026-12-{d:02}</NEW_DATE><BC_3MONTH>4.5</BC_3MONTH>
      <BC_2YEAR>4.0{index}</BC_2YEAR><BC_5YEAR>4.1</BC_5YEAR>
      <BC_10YEAR>4.12</BC_10YEAR><BC_30YEAR>5</BC_30YEAR>
      </properties></content></entry>""" for index, d in enumerate([8, 9, 10, 11, 14, 15, 16])]
    return ('<feed xmlns="urn:atom"><title>DailyTreasuryYieldCurveRateData</title>'
            + ''.join(entries) + '</feed>').encode()


class FomcTest(TestCase):
    def test_numeric_decision_only_from_confirmed_date_and_committee_not_dissent(self):
        for body, expected in ((decision(), (400, 425, 25)), (decision("maintain", "at", "3-3/4 to 4"), (375, 400, 0)),
                               (decision("lower", "by 1/2 percentage point to", "3-1/2 to 3-3/4"), (350, 375, -50))):
            event = parse_decision(body, DAY)
            self.assertEqual((event.lowerBp, event.upperBp, event.changeBp), expected)
        for invalid in (decision("maintain"), decision("raise", "at"), decision(interval="4 to 4-1/2"),
                        decision() * 2, decision().replace(b"December 09", b"December 08"),
                        decision().replace(b"The Committee decided", b"A member preferred"),
                        decision().replace(b"FOMC statement", b"meeting minutes")):
            with self.assertRaises(ValueError):
                parse_decision(invalid, DAY)

    def test_strict_matches_and_rejection_of_unconfirmed_dates(self):
        good = meeting("20261209")
        wrong = good.replace(b"1209a1.pdf", b"1208a1.pdf")
        other = good.replace(b"fomc-meeting", b"other")
        external = good.replace(b'href="/newsevents', b'href="https://other.org/newsevents')
        for invalid in (wrong, other, external, meeting("20270112"), good[:-6]):
            with self.assertRaises(ValueError):
                statement_days(invalid, NOW.date())
        self.assertEqual(statement_days(good * 2 + meeting("20270112"), NOW.date()), [date(2026, 12, 9)])

    def test_exact_dates_intervals_and_bounded_prompt(self):
        dates = [date(2026, 10, 1) + timedelta(days=i) for i in range(70)]
        history = [TreasuryDay(sessionDate=d, twoYearPct=4 + i * .02, tenYearPct=4 - i * .01)
                   for i, d in enumerate(dates)]
        windows = meeting_windows([dates[i] for i in (0, 1, 22, 44, 69)], history)
        self.assertEqual(len(windows), 4)
        self.assertIsNone(windows[0].afterFive)
        self.assertEqual(windows[1].sameDay.twoYearBp, 2)
        self.assertEqual(windows[1].afterFive.spreadBp, -18)
        self.assertEqual(windows[1].afterFive.through, dates[49])
        rows = policy_facts(windows)
        self.assertEqual(len(rows), 15)
        self.assertNotIn(dates[1], {f.filed for f in rows})
        self.assertFalse(meeting_windows([dates[44]], history[:40] + history[45:]))
        self.assertIsNone(meeting_windows([dates[44]], history[:45] + history[51:])[0].afterFive)

    def test_decomposition_uses_exact_endpoints_and_never_alters_paid_evidence(self):
        days = [date(2026, 12, i) for i in (8, 9, 10, 11, 14, 15, 16)]
        rates = [TreasuryDay(sessionDate=d, twoYearPct=4 - .01 * i, tenYearPct=4 + .02 * i)
                 for i, d in enumerate(days)]
        original = meeting_windows([DAY], rates)
        real = {days[0]: 2.1, DAY: 2.09, days[-1]: 2.22}
        windows = meeting_windows([DAY], rates, real=real)
        self.assertEqual(policy_facts(windows), policy_facts(original))
        event, = windows
        for move, values in ((event.sameDay, (2, -1, 3)), (event.afterFive, (12, 12, 0)),
                             (event.followingFive, (10, 13, -3))):
            self.assertEqual((move.tenYearBp, move.realTenYearBp, move.compensationBp), values)
        del real[days[0]]
        event, = meeting_windows([DAY], rates, real=real)
        self.assertIsNone(event.sameDay.compensationBp)
        self.assertIsNone(event.afterFive.realTenYearBp)
        self.assertEqual(event.followingFive.realTenYearBp, 13)
        self.assertIsNone(meeting_windows([DAY], rates[:-1], real=real)[0].followingFive)
        self.assertEqual(meeting_windows([DAY], [rates[0], *rates]), [])

    def test_combines_two_real_fetch_paths_without_automatic_download_or_model(self):
        self.enterContext(patch.dict("os.environ", {
            "RICHMAN_DATA_MODE": "live", "RICHMAN_POLYMARKET_MODE": "demo", "RICHMAN_RESEARCH_AUTO": "0",
        }, clear=True))
        store = ResearchStore(Path(self.enterContext(TemporaryDirectory())) / "calendar.sqlite3")
        app = create_app(provider=DemoUsEquityProvider(), research_store=store)
        app.state.research.now = lambda: NOW
        client = self.enterContext(TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 1234)))
        headers = {"X-Richman-Action": "research", "Origin": "http://127.0.0.1:5173"}
        seen = []

        def capture(request):
            seen.append(str(request.url))
            if str(request.url) == FOMC_URL:
                return httpx.Response(200, stream=httpx.ByteStream(meeting("20261209")))
            if str(request.url) == statement_url(DAY):
                return httpx.Response(200, stream=httpx.ByteStream(decision()))
            self.assertEqual(request.url.host, "home.treasury.gov")
            return httpx.Response(200, stream=httpx.ByteStream(treasury()))

        def submit(focus):
            return client.post(ROOT + "/refresh", headers=headers, json={"focus": focus}).raise_for_status().json()

        with patch("backend.research_public._client", lambda: httpx.Client(transport=httpx.MockTransport(capture))), \
                patch("backend.research_claude._invoke", side_effect=AssertionError):
            self.assertFalse(submit("policy")["eligible"])
            self.assertEqual(seen, [FOMC_URL])
            self.assertEqual(len(submit("curve")["rateHistory"]), 7)
            view = client.get(ROOT + "/preview?focus=policy").raise_for_status().json()
            self.assertTrue(view["eligible"])
            self.assertEqual(view["meetingWindows"][0]["afterFive"]["spreadBp"], -6)
            self.assertEqual(view["publicUsage"]["requestsToday"], 2)
            self.assertEqual(view["publicUsage"]["sourceRequestsToday"], 1)
            self.assertEqual(len(view["packet"]["facts"]), 6)
            self.assertNotIn("https", view["prompt"])
            self.assertNotIn("Implementation", view["prompt"])
            self.assertEqual(submit("policy")["packetId"], view["packetId"])
            self.assertEqual(len(seen), 2)
            target = ROOT + "/decision"
            params = {"statementDate": DAY.isoformat()}
            self.assertEqual(client.post(target, headers=headers, json={"statementDate": "2026-12-08"}).status_code, 409)
            self.assertEqual(client.post(target, headers=headers, json={**params, "url": "https://test"}).status_code, 422)
            self.assertEqual(client.post(target, json=params).status_code, 403)
            with patch.dict("os.environ", {"RICHMAN_PUBLIC_REQUESTS_PER_DAY": "2"}):
                self.assertFalse(client.post(target, headers=headers, json=params).json()["meetingWindows"][0]["decisionRefreshable"])
            self.assertEqual(len(seen), 2)
            updated = client.post(target, headers=headers, json=params).raise_for_status().json()
            self.assertTrue(updated["eligible"])
            self.assertNotIn("voter", updated["prompt"])
            self.assertNotIn("https", updated["prompt"])
            self.assertEqual(updated["publicUsage"]["sourceRequestsToday"], 2)
            self.assertNotEqual(view["packetId"], updated["packetId"])
            self.assertEqual(updated["meetingWindows"][0]["decision"]["changeBp"], 25)
            self.assertFalse(updated["meetingWindows"][0]["decisionRefreshable"])
            self.assertEqual(client.post(target, headers=headers, json=params).json(), updated)
            self.assertEqual(len(seen), 3)
            from backend.research_public import real_curve, refresh_feed
            from backend.tests.test_research_real_rates import xml
            paired = real_curve(xml([(8, 2), (9, 2.01), (16, 2.03)]), NOW.date())
            with patch("backend.research_public.fetch_public", return_value=paired):
                refresh_feed(store, "tips", NOW)
            local = client.get(ROOT + "/preview?focus=policy").raise_for_status().json()
            self.assertEqual(local["packetId"], updated["packetId"])
            self.assertEqual(local["prompt"], updated["prompt"])
            self.assertEqual(local["meetingWindows"][0]["followingFive"]["compensationBp"], -2)
            self.assertEqual(len(seen), 3)
            self.assertEqual(client.post(ROOT + "/analyze", json={"focus": "policy", "packetId": view["packetId"]},
                                         headers=headers).status_code, 409)
            packet = Packet.model_validate(updated["packet"])
            claim = {"text": "决议后收益率出现分化。", "refs": ["E3", "E5"]}
            payload = {"modelUsage": {"vendor/model": {}}, "structured_output": {
                "observation": claim, "counterpoint": claim, "nextCheck": claim,
            }}
            self.assertEqual(_parse(payload, packet, "id", NOW).reading.observation.refs, ["E3", "E5"])
            claim["refs"] = ["E1", "E2"]
            with self.assertRaisesRegex(ClaudeError, "claude_invalid_citations"):
                _parse(payload, packet, "id", NOW)
