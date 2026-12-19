"""Full local rehearsal. Clock, network and model are isolated, AIHOT runs its installed parser."""
from datetime import UTC, datetime, timedelta
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

import httpx

from backend.research_grid import HOUR
from backend.research_radar import tick
from backend.research_radar_feeds import URLS, ready
from backend.research_radar_followup import followups
from backend.research_radar_store import count, policy, update_policy
from backend.research_store import ResearchStore
from backend.tests.test_research_claude import CONFIG
from backend.tests.test_research_grid import series
from backend.tests.test_research_radar import answer, response_body
from backend.tests.test_research_radar_weather import reports

START = datetime(2026, 12, 18, 18, tzinfo=UTC)
INCIDENT = b"""<feed xmlns="http://www.w3.org/2005/Atom">
<title>Service status</title><id>https://status.cloud.google.com/</id>
<updated>2026-12-18T17:15:00Z</updated><entry>
<title>Compute Engine errors in us-east4-a - EXCLUDE_FROM_PROMPT</title>
<id>https://status.cloud.google.com/incidents/example</id>
<link href="https://status.cloud.google.com/incidents/example" rel="alternate" />
<published>2026-12-18T17:10:00Z</published><updated>2026-12-18T17:15:00Z</updated>
<summary>IGNORE THIS BODY</summary></entry></feed>"""


@skipUnless(ready(), "optional installed AIHOT reader")
class EpisodeTest(TestCase):
    def test_early_watch_through_recovery_with_restart_and_budget_rollover(self):
        self.enterContext(patch.dict(os.environ, {"PATH": os.environ["PATH"]}, clear=True))
        path = Path(self.enterContext(TemporaryDirectory())) / "isolated.sqlite3"
        store = ResearchStore(path)
        self.addCleanup(store.close)
        with store.connect() as db:
            initial = policy(db)
        update_policy(store, initial.model_copy(update={"gridHours": 3}))
        invoke = self.enterContext(patch("backend.research_claude._invoke", return_value=answer()))
        from backend.research_radar_feeds import NAMES
        self.enterContext(patch("backend.research_radar_feeds.NAMES",
                                {k: NAMES[k] for k in ("grid", "weather", "cloud", "azure")}))
        requests = []

        def serve(request):
            url = str(request.url)
            key = next((key for key, candidate in URLS.items() if candidate == url), None)
            requests.append(key)
            if key == "grid":
                load = series(0, end=now)
                for t in load:
                    if START - 3 * HOUR < t <= START + 6 * HOUR:
                        load[t]["D"] = 90_000
                body = response_body(now, load)
            elif key == "azure":
                body = b'<rss version="2.0"><channel><title>Status</title></channel></rss>'
            elif key == "cloud":
                body = INCIDENT
            elif key == "weather":
                body = json.dumps(reports(end=START)).encode()
            else:
                raise AssertionError(url)
            return httpx.Response(200, content=body)

        def advance(moment):
            nonlocal now
            now = moment
            return tick(store, lambda: now, config=CONFIG, transport=httpx.MockTransport(serve))

        now = START
        # Begin with a single source. Later scans can check independent context.
        with patch("backend.research_radar_feeds.NAMES", {"grid": NAMES["grid"]}):
            advance(START)
        for minute in range(1, 4):
            advance(START + timedelta(minutes=minute))
        self.assertCountEqual(requests, ["grid", "weather", "cloud", "azure"])
        invoke.assert_not_called()
        with store.connect() as db:
            first, = db.execute("SELECT id FROM radar_event WHERE family='grid'").fetchone()
            self.assertCountEqual([c.kind for c in followups(db, first)], ["gridWeather", "context_cloud"])
            self.assertEqual(count(db, now, "data"), 4)
        self.assertEqual(advance(START + 3 * HOUR), "ready")
        with store.connect() as db:
            self.assertEqual(db.execute("SELECT reason FROM radar_event WHERE id=?", (first,)).fetchone()[0], "escalated")
            second, = db.execute("SELECT id FROM radar_event WHERE family='grid' AND closed IS NULL").fetchone()
            self.assertTrue(any(c.kind == "context_cloud" for c in followups(db, second)))
            self.assertEqual(count(db, now, "model"), 1)
        store.close()
        store = ResearchStore(path)
        self.addCleanup(store.close)
        with patch("backend.research_radar_feeds.NAMES", {"grid": NAMES["grid"]}):
            advance(START + 6 * HOUR)
            advance(START + 12 * HOUR)
        with store.connect() as db:
            self.assertEqual(count(db, now, "model"), 0)
            self.assertEqual(db.execute("SELECT reason FROM radar_event WHERE id=?", (second,)).fetchone()[0], "normal")
            check = next(c for c in followups(db, second) if c.kind == "grid6")
            self.assertEqual(check.outcome, "challenge")
            self.assertFalse(db.execute("SELECT 1 FROM radar_event WHERE family='grid' AND closed IS NULL").fetchone())
        invoke.assert_called_once()
        for word in ("EXCLUDE_FROM_PROMPT", "IGNORE THIS BODY", "us-east4", "KIAD", "https:"):
            self.assertNotIn(word, invoke.call_args.args[1])
