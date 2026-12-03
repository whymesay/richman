from unittest import TestCase
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from backend.app import create_app


ROOT = "/api/v1/research"
FIRST_WINDOW = ("12/11/2023", "12/12/2023", "12/13/2023", "12/14/2023", "12/15/2023", "12/18/2023", "12/19/2023")
SECOND_WINDOW = ("01/10/2024", "01/11/2024", "01/12/2024", "01/16/2024", "01/17/2024", "01/18/2024", "01/19/2024")
THIRD_WINDOW = ("02/12/2024", "02/13/2024", "02/14/2024", "02/15/2024", "02/16/2024", "02/20/2024", "02/21/2024")
FOURTH_WINDOW = ("03/11/2024", "03/12/2024", "03/13/2024", "03/14/2024", "03/15/2024", "03/18/2024", "03/19/2024")


def rows(prices):
    return "\n".join(f"{day},{close},{close},{close},{close},100" for day, close in prices.items())


class CpiReplayTest(TestCase):
    def setUp(self):
        self.enterContext(patch.dict("os.environ", {"RICHMAN_POLYMARKET_MODE": "demo"}, clear=True))
        dates = FIRST_WINDOW + SECOND_WINDOW + THIRD_WINDOW + FOURTH_WINDOW
        soxx = dict(zip(dates, (
            100, 110, 90, 111, 112, 113, 120,
            100, 95, 125, 121, 122, 123, 104,
            *([200] * 7),
            100, 120, 100, 101, 102, 103, 105,
        ), strict=True))
        qqq = dict(zip(dates, (
            200, 210, 190, 211, 212, 213, 240,
            100, 100, 115, 121, 122, 123, 99,
            *([200] * 7),
            100, 130, 100, 104, 105, 106, 110,
        ), strict=True))
        del qqq["02/15/2024"]
        self.responses = {"SOXX": httpx.Response(200, text=rows(soxx)), "QQQ": httpx.Response(200, text=rows(qqq))}
        self.requests = []

        def upstream(request):
            self.requests.append(request)
            return self.responses[request.url.params["symbol"]]

        self.enterContext(patch("backend.research_cpi.AsyncClient", side_effect=lambda **kwargs: httpx.AsyncClient(
            transport=httpx.MockTransport(upstream), **kwargs,
        )))
        self.client = self.enterContext(TestClient(create_app()))

    def sources(self):
        return self.client.get(f"{ROOT}/settings").raise_for_status().json()["cpiStudySources"]

    def run_study(self):
        return self.client.post(f"{ROOT}/lab/cpi-study").raise_for_status().json()

    def test_cpi_uses_paired_windows_and_reports_bls_and_quote_gaps(self):
        before = self.sources()
        self.assertEqual([(row["source"], row["status"], row["fetchedAt"]) for row in before], [
            ("bls:cpi", "fresh", None), ("kibot:SOXX", "empty", None), ("kibot:QQQ", "empty", None),
        ])
        self.assertEqual(self.requests, [])

        result = self.run_study()
        self.assertEqual(result["expectedSamples"], 34)
        self.assertEqual([row["referenceMonth"] for row in result["excludedReleases"]], ["2025-10", "2025-11"])
        self.assertIn("缺少可比的单月环比初值", result["excludedReleases"][1]["reason"])
        self.assertEqual(len(result["missingQuoteMonths"]), 31)
        self.assertIn("2024-01", result["missingQuoteMonths"])
        first, second, fourth = result["samples"]
        self.assertEqual((first["referenceMonth"], first["releasedAt"], first["url"]), (
            "2023-11", "2023-12-12T13:30:00Z", "https://www.bls.gov/news.release/archives/cpi_12122023.htm",
        ))
        self.assertEqual(second["sessionDates"], [
            "2024-01-10", "2024-01-11", "2024-01-12", "2024-01-16", "2024-01-17", "2024-01-18", "2024-01-19",
        ])
        self.assertEqual(fourth["releasedAt"], "2024-03-12T12:30:00Z")
        self.assertEqual(first["returns"], [
            {"horizon": 0, "soxxReturnRatio": 0.1, "qqqReturnRatio": 0.05, "excessReturnRatio": 0.05},
            {"horizon": 1, "soxxReturnRatio": -0.1, "qqqReturnRatio": -0.05, "excessReturnRatio": -0.05},
            {"horizon": 5, "soxxReturnRatio": 0.2, "qqqReturnRatio": 0.2, "excessReturnRatio": 0},
        ])
        self.assertEqual(result["summaries"], [
            {"horizon": 0, "medianSoxxReturnRatio": 0.1, "medianQqqReturnRatio": 0.05,
             "medianExcessReturnRatio": -0.05, "wins": 1},
            {"horizon": 1, "medianSoxxReturnRatio": 0, "medianQqqReturnRatio": 0,
             "medianExcessReturnRatio": 0, "wins": 1},
            {"horizon": 5, "medianSoxxReturnRatio": 0.05, "medianQqqReturnRatio": 0.1,
             "medianExcessReturnRatio": 0, "wins": 1},
        ])
        self.assertCountEqual([request.url.params["symbol"] for request in self.requests], ["SOXX", "QQQ"])
        for request in self.requests:
            self.assertEqual((request.url.host, request.url.path), ("api.kibot.com", "/"))
            self.assertEqual(request.headers["Accept-Encoding"], "identity")
            self.assertEqual({key: value for key, value in request.url.params.items() if key != "symbol"}, {
                "action": "history", "interval": "daily", "startdate": "12/11/2023", "enddate": "11/17/2026",
                "user": "guest", "password": "guest",
            })
        self.assertEqual(self.sources(), result["sources"])
        self.assertEqual([source["missingSessions"] for source in result["sources"]], [None, 210, 211])

    def test_cpi_represents_provider_failure_and_recovers_on_retry(self):
        self.assertTrue(self.run_study()["samples"])
        original = self.responses["QQQ"]
        encoded = httpx.Response(200, stream=httpx.ByteStream(b"unread body"), headers={"Content-Encoding": "gzip"})
        for failed in (httpx.Response(503), httpx.Response(200, text="401 Not Logged In"),
                       httpx.Response(200, text="12/11/2023,100,100,100,NaN,100"), encoded):
            with self.subTest(upstream=failed):
                self.responses["QQQ"] = failed
                result = self.run_study()
                self.assertEqual((result["samples"], result["summaries"]), ([], []))
                self.assertEqual(len(result["missingQuoteMonths"]), 34)
                self.assertEqual([source["status"] for source in self.sources()], ["fresh", "fresh", "unavailable"])
                self.assertIsNone(result["sources"][-1]["missingSessions"])
        self.assertFalse(encoded.is_stream_consumed)
        self.responses["QQQ"] = original
        self.assertEqual(len(self.run_study()["samples"]), 3)
        self.assertEqual(self.sources()[-1]["status"], "fresh")

    def test_cpi_distinguishes_empty_kibot_history_from_failure(self):
        self.responses["SOXX"] = httpx.Response(200, text="405 Data Not Found. No data found for the specified period for SOXX.")
        result = self.run_study()
        self.assertEqual((result["samples"], result["summaries"]), ([], []))
        self.assertEqual(len(result["missingQuoteMonths"]), 34)
        _, source, _ = self.sources()
        self.assertEqual((source["status"], source["missingSessions"], source["through"]), ("empty", 238, None))
        self.assertIsNotNone(source["fetchedAt"])
