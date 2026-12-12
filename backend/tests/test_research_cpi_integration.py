"""The public lab endpoints, including their real credential and calendar dependencies."""

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from backend.research_cpi_sources import CURRENT, ICS, INDEX, SCHEDULE
from backend.research_macro_events import month_offset
from backend.research_store import ResearchStore
from backend.tests.test_research_macro_sources import ARCHIVE, calendar, report


ROOT = "/api/v1/research"


def synthetic_archive():
    pages, links = {}, []
    for index in range(37):
        month = date.fromisoformat(month_offset("2023-11", index) + "-01")
        if index == 23:
            links.append(f"<li>{month:%B %Y} Consumer Price Index – Not published</li>")
            continue
        day = (month + timedelta(days=32)).replace(day=9)
        url = f"{ARCHIVE}{day:%m%d%Y}.htm"
        links.append(f'<a href="{url}">HTML</a>')
        pages[url] = report(f"{month:%B %Y}", f"8:30 a.m. (ET) {day:%A, %B %d, %Y}",
                            f"USDL-{day:%y}-{index:04d}", "- 2.1" if index == 24 else "0.1 2.1", "0.2 2.3")
    pages[CURRENT] = pages[url]
    pages[INDEX] = "".join(links).encode()
    pages[ICS] = calendar()
    pages[SCHEDULE] = b"<table><tr><th>Reference Month</th></tr></table>"
    return pages, datetime.combine(day + timedelta(days=2), datetime.min.time(), UTC)


class CpiEndpointIntegrationTest(TestCase):
    def test_cold_legacy_study_then_manual_sync_uses_replacement_credential(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        path = folder / "research.sqlite"
        self.enterContext(patch.dict("os.environ", {
            "RICHMAN_RESEARCH_DB": str(path), "RICHMAN_DATA_MODE": "live", "RICHMAN_RESEARCH_AUTO": "0",
            "RICHMAN_MASSIVE_CACHE": str(folder / "cache.sqlite"), "RICHMAN_POLYMARKET_MODE": "demo",
        }, clear=True))
        from backend.app import create_app

        pages, now = synthetic_archive()
        subscription = {"url": "https://calendar.example/unchanged.ics", "name": "My calendar", "instruments": []}
        pages[subscription["url"]] = calendar()
        fred_requests = []

        def upstream(request):
            if request.url.host == "api.stlouisfed.org":
                fred_requests.append((request.url.path, request.url.params["api_key"]))
                return httpx.Response(200, json={"release_dates": [], "observations": []})
            self.assertNotIn("api_key", request.url.params)
            if request.url.host == "api.kibot.com":
                return httpx.Response(200, text="405 Data Not Found")
            return httpx.Response(200, content=pages[str(request.url)])

        transport = httpx.MockTransport(upstream)
        self.enterContext(patch("backend.research_sources._client", side_effect=lambda: httpx.Client(transport=transport)))
        self.enterContext(patch("backend.research_cpi_prices.AsyncClient",
                                side_effect=lambda **kw: httpx.AsyncClient(transport=transport, **kw)))
        app = create_app(research_store=ResearchStore(path))
        app.state.research.now = lambda: now
        client = self.enterContext(TestClient(app))
        revision = client.get(f"{ROOT}/settings").raise_for_status().json()["calendarSubscriptionsRevision"]
        client.put(f"{ROOT}/settings/calendars", json={
            "revision": revision, "subscriptions": [subscription],
        }).raise_for_status()
        saved_revision = client.get(f"{ROOT}/settings").raise_for_status().json()["calendarSubscriptionsRevision"]
        with self.assertLogs("httpx", level="INFO") as logs:
            for key, endpoint in (("private-first", "cpi-study"), ("private-second", "cpi-sync")):
                fred_requests.clear()
                client.put(f"{ROOT}/settings/credentials/fred", json={"key": key}).raise_for_status()
                response = client.post(f"{ROOT}/lab/{endpoint}").raise_for_status()
                self.assertEqual(set(fred_requests), {("/fred/release/dates", key), ("/fred/series/observations", key)})
                self.assertNotIn("private-", response.text)
                data = response.json()
                self.assertEqual(data["sources"][0]["status"], "fresh")
                if endpoint == "cpi-study":
                    self.assertEqual((data["expectedSamples"], data["coverage"]["nActual"]), (36, 35))
                    self.assertEqual([r["reason"] for r in data["excludedReleases"]], ["not_published"])
                    self.assertEqual(sum(s["actual"]["valuePp"] is None for s in data["samples"]), 1)
                else:
                    self.assertEqual(data["status"], "synced")
                now += timedelta(minutes=2)
            core = client.post(f"{ROOT}/lab/cpi-study", json={"metric": "core_yoy"}).raise_for_status()
            self.assertEqual(core.json()["coverage"]["nActual"], 36)
            settings = client.get(f"{ROOT}/settings").raise_for_status()
            self.assertEqual(settings.json()["calendarSubscriptions"], [subscription])
            self.assertEqual(settings.json()["calendarSubscriptionsRevision"], saved_revision)
            self.assertNotIn("private-", settings.text + core.text)
        self.assertNotIn("private-", "\n".join(logs.output))
