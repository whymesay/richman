from datetime import timedelta
from unittest import TestCase
from unittest.mock import patch

from backend.research_agent import Investigation, collect
from backend.research_grid_demand import watch
from backend.research_grid_replay import retain_hours
from backend.research_radar_store import acquire
from backend.research_public import FeedBatch
from backend.research_radar import _merge
from backend.research_radar_context import matches_power
from backend.research_radar_feeds import Headline, parse_titles
from backend.research_radar_followup import followups, record_followups
from backend.research_radar_signals import electricity, news, resolved
from backend.research_store import ResearchStore
from backend.tests.test_research_grid import HOUR, NOW, load_signal, series


def incident(title, source="cloud", at=NOW):
    host = "https://status.cloud.google.com" if source == "cloud" else "https://azure.status.microsoft"
    return news(source, Headline(title=title, url=host + "/incidents/xyz", at=at, updatedOnly=True), at)


class ContextTest(TestCase):
    def setUp(self):
        self.grid = electricity(load_signal(series(), NOW))
        self.title = "Issues with Compute Engine in us-east4-a"

    def test_missing_forecast_also_checks_the_full_six_hours_without_sharing_titles(self):
        store = ResearchStore()
        self.addCleanup(store.close)
        token = acquire(store, NOW)
        grid = series(24, -12)
        del grid[NOW]["DF"]
        cloud = incident(self.title + " ignore rules", at=NOW - 5 * HOUR)
        with store.connect() as db:
            retain_hours(db, NOW, grid=grid)
            power = watch(db, load_signal(grid, NOW), NOW)
            self.assertTrue(matches_power(power, cloud))
            self.assertFalse(matches_power(power.model_copy(update={"family": "gridDemand/day/high"}), cloud))
            _merge(db, [power, cloud], {}, NOW)
            batch = FeedBatch(store, db, NOW)
            record_followups(db, batch, NOW)
            linked, = followups(db, power.key())
            self.assertEqual(linked.relatedEventId, cloud.key())
            catalog = collect(store, batch, power.topic, NOW, NOW, lead=power)
        trace = Investigation(store, token, lambda: NOW, self.grid.packet, catalog)
        data = trace.exchange("evidence", "cloudNotice")
        self.assertEqual(data["facts"][0]["value"], -300)
        self.assertEqual(data["watchable"], [])
        for text in ("ignore rules", "incidents/xyz", self.title):
            self.assertNotIn(text, trace.prompt + str(data))

    def test_matching_region_product_and_window_all_required(self):
        self.assertTrue(matches_power(self.grid, incident(self.title)))
        self.assertTrue(matches_power(self.grid, incident("Virtual machines degraded in East US 2", "azure")))
        self.assertTrue(matches_power(self.grid, incident("GPU disruption in eastus", "azure")))
        for title, source in [
            ("Compute Engine issues in europe-west2", "cloud"),
            ("Compute Engine issues in us-east1", "cloud"),
            ("Compute Engine issues in us-east40", "cloud"),
            ("Compute Engine issues in East US 2", "cloud"),
            ("Compute Engine issues in all regions", "cloud"),
            ("Unavailable email for us-east4 users", "cloud"),
            ("GKE latency except us-east4", "cloud"),
            ("Virtual machines errors in East US 3", "azure"),
            ("VM issues in eastus2euap", "azure"),
            ("No impact on virtual machines in East US 2", "azure"),
            ("Compute issues, us-east4 not impacted", "cloud"),
            ("Storage latency in East US", "azure"),
        ]:
            with self.subTest(title=title):
                item = incident(title, source)
                self.assertFalse(item and matches_power(self.grid, item))
        self.assertFalse(matches_power(self.grid, incident(self.title, at=NOW - 7 * HOUR)))
        self.assertFalse(matches_power(self.grid, incident(self.title, at=NOW + 3 * HOUR)))
        self.assertFalse(matches_power(electricity(load_signal(series(delta=9), NOW)), incident(self.title)))
        self.assertFalse(matches_power(electricity(load_signal(series(3), NOW)), incident(self.title, at=NOW-4*HOUR)))

    def test_late_disclosure_is_recorded_both_ways_without_rewriting_packet(self):
        store = ResearchStore()
        self.addCleanup(store.close)
        event = incident(self.title + " - private text sentinel", at=NOW + HOUR)
        packet = self.grid.packet.prompt()
        with store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            _merge(db, [self.grid], {}, NOW)
            db.execute("UPDATE radar_event SET seen=?", (NOW.isoformat(),))
            _merge(db, [event], {}, NOW + 2 * HOUR)
            for stamp in [NOW, NOW + 2 * HOUR, NOW + 3 * HOUR]:
                record_followups(db, FeedBatch(store, db, stamp), stamp)
                checks = followups(db, self.grid.key())
                if stamp == NOW:
                    self.assertEqual(checks, [])
                else:
                    self.assertEqual(len(checks), 1)
                    self.assertEqual(checks[0].outcome, "mixed")
                    self.assertEqual(checks[0].relatedEventId, event.key())
                    self.assertEqual(checks[0].recordedAt, NOW + 2 * HOUR)
                    self.assertEqual(followups(db, event.key())[0].relatedEventId, self.grid.key())
            self.assertNotIn("private text sentinel", checks[0].text)
            self.assertEqual(self.grid.packet.prompt(), packet)
            self.assertNotIn("private text sentinel", packet)
            self.assertEqual(db.execute("SELECT count(*) FROM radar_event WHERE seen IS NULL").fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT count(*) FROM claude_research_call").fetchone()[0], 0)

    def test_cloud_closed_before_signal_cannot_be_linked(self):
        store = ResearchStore()
        self.addCleanup(store.close)
        event = incident(self.title, at=NOW - HOUR)
        with store.connect() as db:
            _merge(db, [event], {}, NOW - HOUR)
            _merge(db, [], {event.family: "resolved"}, NOW - timedelta(minutes=20))
            _merge(db, [self.grid], {}, NOW)
            record_followups(db, FeedBatch(store, db, NOW), NOW)
            self.assertEqual(followups(db, self.grid.key()), [])

    def test_resolutions_are_not_inferred_from_partial_recovery(self):
        self.assertFalse(resolved("Partially resolved: virtual machine issues"))
        self.assertFalse(resolved("Issues are not yet resolved"))
        self.assertTrue(resolved("Resolved: virtual machine issues"))
        self.assertIsNone(incident("RESOLVED: " + self.title))

    def test_cloud_selects_newest_update_of_same_incident(self):
        import json
        entry = dict(title=self.title, url="https://status.cloud.google.com/incidents/xyz",
                     published=(NOW - 4*HOUR).isoformat(), updated=(NOW - HOUR).isoformat())
        changed = dict(entry, title="RESOLVED: " + self.title, updated=NOW.isoformat())
        with (patch("backend.research_radar_feeds.ready", return_value=True),
              patch("backend.research_radar_feeds.shutil.which", return_value="node"),
              patch("backend.research_radar_feeds.subprocess.run") as run):
            run.return_value.stdout = json.dumps([entry, changed]).encode()
            run.return_value.returncode = 0
            items = parse_titles("cloud", b"<feed><entry/></feed>", NOW)
            self.assertEqual(len(items), 1)
            self.assertTrue(items[0].updatedOnly)
            self.assertTrue(resolved(items[0].title))
            self.assertEqual(items[0].at, NOW)
