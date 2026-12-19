"""Hourly walk-forward reconstruction on EIA's current vintage. Does not replay release latency."""
from datetime import UTC, datetime, timedelta
import json
from math import isfinite
import re
from statistics import median
from typing import Literal

from pydantic import BaseModel, Field, FiniteFloat, model_validator

from .models import UtcDatetime
from .research_grid import Grid, HOUR, TIMEZONE, load_signal


DOM_URL = ("https://api.eia.gov/v2/electricity/rto/region-sub-ba-data/data/?api_key=DEMO_KEY"
           "&frequency=hourly&data[0]=value&facets[parent][]=PJM&facets[subba][]=DOM"
           "&sort[0][column]=period&sort[0][direction]=desc&length=1300")


class LoadPair(BaseModel):
    through: UtcDatetime
    domMWh: FiniteFloat = Field(gt=0)
    restMWh: FiniteFloat = Field(gt=0)


class PairedLoad(BaseModel):
    hours: Literal[3, 6]
    current: LoadPair
    weeks: list[LoadPair] = Field(min_length=3, max_length=4)

    @model_validator(mode="after")
    def matching_times(self):
        latest = self.current.through
        allowed = {t for t in _reference_hours(latest, self.hours)}
        dates = [p.through for p in self.weeks]
        if dates != sorted(set(dates), reverse=True) or not set(dates) <= allowed:
            raise ValueError("invalid_reference_hours")
        return self

    def changes(self):
        a = self.current.domMWh - sum(p.domMWh for p in self.weeks) / len(self.weeks)
        b = self.current.restMWh - sum(p.restMWh for p in self.weeks) / len(self.weeks)
        return a, b, a + b


def _reference_hours(end, hours):
    for week in range(1, 5):
        t = (end.astimezone(TIMEZONE) - timedelta(weeks=week)).astimezone(UTC)
        if all((t - i * HOUR).astimezone(TIMEZONE).hour == (end - i * HOUR).astimezone(TIMEZONE).hour
               for i in range(hours)):
            yield t


class RegionalCheck(BaseModel):
    paired: PairedLoad | None = None
    at: UtcDatetime
    weeks: int
    domMWh: FiniteFloat
    restMWh: FiniteFloat
    domPct: FiniteFloat
    restPct: FiniteFloat
    spreadPp: FiniteFloat
    state: Literal["concentrated", "broad", "opposite", "unclear"]


class Episode(BaseModel):
    startAt: UtcDatetime
    endAt: UtcDatetime
    direction: Literal["high", "low"]
    sustainedAt: UtcDatetime | None
    hours: int
    peakPct: FiniteFloat
    peakAt: UtcDatetime
    nextDay: Literal["continued", "reversed", "normal", "pending", "missing"]
    regional: RegionalCheck | None


class GridReplay(BaseModel):
    fromAt: UtcDatetime
    through: UtcDatetime
    validHours: int
    missingHours: int
    triggeredHours: int
    episodes: list[Episode]
    regionalThrough: UtcDatetime | None


def parse_dom(body: bytes, now: datetime) -> dict[datetime, float]:
    raw = json.loads(body)
    if not isinstance(raw, dict) or not isinstance(raw.get("response"), dict):
        raise ValueError("dom_schema")
    rows = raw["response"].get("data")
    if not isinstance(rows, list) or not 1 <= len(rows) <= 5000:
        raise ValueError("dom_size")
    out = {}
    for row in rows:
        if (not isinstance(row, dict) or row.get("subba") != "DOM" or row.get("parent") != "PJM"
                or row.get("value-units") != "megawatthours"
                or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d", str(row.get("period")))):
            raise ValueError("dom_area")
        time = datetime.strptime(row["period"], "%Y-%m-%dT%H").replace(tzinfo=UTC)
        if time > now or row.get("value") is None:
            continue
        if not isinstance(row["value"], (str, float, int)):
            raise ValueError("dom_range")
        val = float(row["value"])
        if not isfinite(val) or not 1000 <= val <= 100000 or out.setdefault(time, val) != val:
            raise ValueError("dom_invalid")
    if not out:
        raise ValueError("dom_empty")
    return out


def regional_check(grid, dom, end, direction, hours=6) -> RegionalCheck | None:
    def pair(t):
        times = [t - i * HOUR for i in range(hours)]
        if any(s not in dom or not 0 < dom[s] < grid.get(s, {}).get("D", 0) for s in times):
            return None
        selected = sum(dom[s] for s in times)
        return selected, sum(grid[s]["D"] for s in times) - selected

    recent = pair(end)
    if not recent:
        return None
    peers, weeks = [], []
    for t in _reference_hours(end, hours):
        if match := pair(t):
            peers.append(match)
            weeks.append(LoadPair(through=t, domMWh=match[0], restMWh=match[1]))
    if len(peers) < 3:
        return None
    current = LoadPair(through=end, domMWh=recent[0], restMWh=recent[1])
    paired = PairedLoad(hours=hours, current=current, weeks=weeks)
    selected, rest = [(recent[i] / median(p[i] for p in peers) - 1) * 100 for i in (0, 1)]
    sign = 1 if direction == "high" else -1
    gap = selected - rest
    if sign * selected <= -3:
        state = "opposite"
    elif sign * selected >= 3 and sign * gap >= 3:
        state = "concentrated"
    elif sign * selected >= 3 and sign * rest >= 3:
        state = "broad"
    else:
        state = "unclear"
    return RegionalCheck(at=end, paired=paired, weeks=len(peers), domMWh=recent[0], restMWh=recent[1],
                         domPct=round(selected, 3), restPct=round(rest, 3), spreadPp=round(gap, 3), state=state)


def replay(grid: Grid, dom: dict[datetime, float], now: datetime) -> GridReplay | None:
    observations = [t for t, row in grid.items() if t <= now and "D" in row]
    if not observations:
        return None
    through = max(observations)
    start = max(min(observations) + timedelta(weeks=4, hours=23), through - timedelta(hours=21*24 - 1))
    if start > through:
        return None
    samples = {}
    # A fixed cutoff for each hour restricts both actuals and comparison windows.
    for i in range((through - start) // HOUR + 1):
        t = start + HOUR * i
        if "D" not in grid.get(t, {}):
            continue
        signal = load_signal(grid, t)
        if signal.state not in ("stale", "incomplete"):
            samples[t] = signal
    episodes = []
    triggered = 0
    for t, signal in samples.items():
        if signal.state == "normal":
            continue
        triggered += 1
        sustained = signal.state == "persistent"
        error = signal.windows[0].surprisePct
        if episodes and episodes[-1].direction == signal.direction and episodes[-1].endAt + HOUR == t:
            episode = episodes[-1]
            episode.hours += 1
            episode.endAt = t
            if sustained and not episode.sustainedAt:
                episode.sustainedAt = t
            if abs(error) > abs(episode.peakPct):
                episode.peakPct, episode.peakAt = error, t
        else:
            episodes.append(Episode(startAt=t, endAt=t, direction=signal.direction, sustainedAt=t if sustained else None,
                                    hours=1, peakPct=error, peakAt=t, nextDay="pending", regional=None))
    for episode in episodes:
        next_at = episode.startAt + timedelta(days=1)
        if future := samples.get(next_at):
            episode.nextDay = ("normal" if future.direction == "flat" else
                               "continued" if future.direction == episode.direction else "reversed")
        elif next_at <= through:
            episode.nextDay = "missing"
        # Use the first decision time, never the ex-post peak, for regional follow-up.
        episode.regional = regional_check(grid, dom, episode.startAt, episode.direction, 3)
    return GridReplay(fromAt=start, through=through, validHours=len(samples),
                      missingHours=(through - start) // HOUR + 1 - len(samples), triggeredHours=triggered,
                      episodes=episodes, regionalThrough=max((t for t in dom if t <= through), default=None))


LOAD_SCHEMA = """
CREATE TABLE IF NOT EXISTS radar_hours (
    hour TEXT PRIMARY KEY, demand REAL, forecast REAL, dominion REAL
);
CREATE TABLE IF NOT EXISTS radar_weather_hours (
    hour TEXT NOT NULL, station TEXT NOT NULL, temperature REAL NOT NULL,
    fetched TEXT NOT NULL, PRIMARY KEY(hour,station)
);
CREATE TABLE IF NOT EXISTS radar_grid_revision (
    observed TEXT NOT NULL, hour TEXT NOT NULL, series TEXT NOT NULL,
    previous REAL, latest REAL, PRIMARY KEY(observed,hour,series)
);
CREATE TABLE IF NOT EXISTS radar_replay (
    id INTEGER PRIMARY KEY CHECK(id=1), created TEXT NOT NULL, result TEXT NOT NULL
);
"""


def read_hours(db, now) -> tuple[Grid, dict[datetime, float]]:
    grid, dom = {}, {}
    for stamp, actual, forecast, area in db.execute("""
        SELECT hour,demand,forecast,dominion FROM radar_hours WHERE hour BETWEEN ? AND ? ORDER BY hour
    """, ((now - timedelta(days=65)).isoformat(), now.isoformat())):
        time = datetime.fromisoformat(stamp)
        if time.tzinfo != UTC or time.minute or time.second or time.microsecond:
            raise ValueError("bad_load_time")
        if area and 1000 <= area <= 100000:
            dom[time] = area
        pair = {k: v for k, v in (("D", actual), ("DF", forecast)) if v and 10000 <= v <= 300000}
        if pair:
            grid[time] = pair
    return grid, dom


def _revisions(db, now, grid, latest):
    # Only compare overlapping hours, never a fresh leading edge against a null.
    # Preserve the old value before clearing missing hours from the current feed.
    cutoff = now - timedelta(days=7)
    db.execute("DELETE FROM radar_grid_revision WHERE observed<?", (cutoff.isoformat(),))
    changes = []
    rows = db.execute("""SELECT hour,demand,forecast FROM radar_hours
                         WHERE hour BETWEEN ? AND ? ORDER BY hour""",
                      (max(cutoff, min(grid)).isoformat(), latest.isoformat()))
    first, last = db.execute("SELECT min(hour),max(hour) FROM radar_hours WHERE demand IS NOT NULL").fetchone()
    for stamp, actual, forecast in rows:
        if not last or stamp > last:
            break
        if stamp < first:
            continue
        pair = grid.get(datetime.fromisoformat(stamp), {})
        for name, old in (("D", actual), ("DF", forecast)):
            new = pair.get(name)
            if old != new:
                changes.append((now.isoformat(), stamp, name, old, new))
    db.executemany("INSERT OR IGNORE INTO radar_grid_revision VALUES(?,?,?,?,?)", changes)


def retain_hours(db, now, *, grid=None, dom=None):
    # Preserve the opposite series. A gap in a newer extract removes obsolete values
    # inside its coverage, instead of silently filling a missing hour with yesterday's feed.
    floor = (now - timedelta(days=65)).isoformat()
    db.execute("DELETE FROM radar_hours WHERE hour<?", (floor,))
    if grid:
        latest = max(t for t in grid if t <= now and "D" in grid[t])
        _revisions(db, now, grid, latest)
        db.execute("UPDATE radar_hours SET demand=NULL,forecast=NULL WHERE hour BETWEEN ? AND ?",
                   (min(grid).isoformat(), latest.isoformat()))
        db.executemany("""
            INSERT INTO radar_hours(hour,demand,forecast) VALUES(?,?,?)
            ON CONFLICT(hour) DO UPDATE SET demand=excluded.demand,forecast=excluded.forecast
        """, [(t.isoformat(), pair.get("D"), pair.get("DF")) for t, pair in grid.items()
              if t <= latest and t.isoformat() >= floor])
    if dom:
        db.execute("UPDATE radar_hours SET dominion=NULL WHERE hour BETWEEN ? AND ?",
                   (min(dom).isoformat(), max(dom).isoformat()))
        db.executemany("""
            INSERT INTO radar_hours(hour,dominion) VALUES(?,?)
            ON CONFLICT(hour) DO UPDATE SET dominion=excluded.dominion
        """, [(t.isoformat(), n) for t, n in dom.items() if t <= now and t.isoformat() >= floor])
    study = replay(*read_hours(db, now), now)
    if study:
        db.execute("INSERT OR REPLACE INTO radar_replay(id,created,result) VALUES(1,?,?)",
                   (now.isoformat(), study.model_dump_json()))
    else:
        db.execute("DELETE FROM radar_replay")


def read_replay(db, now):
    row = db.execute("SELECT result FROM radar_replay WHERE created<=?", (now.isoformat(),)).fetchone()
    return GridReplay.model_validate_json(row[0]) if row else None
