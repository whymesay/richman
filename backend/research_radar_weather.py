"""Local weather context for PJM. Actual station readings, never forecast errors."""
from datetime import UTC, datetime, timedelta
import json
from math import isfinite
from statistics import mean, median
from typing import Literal

from pydantic import BaseModel, Field, FiniteFloat

from .models import UtcDatetime
from .research_grid import HOUR, TIMEZONE

URL = "https://aviationweather.gov/api/data/metar?ids=KIAD,KBWI,KPHL,KPIT&format=json&hours=48"
SOURCE = "https://aviationweather.gov/data/metar/?ids=KIAD,KBWI,KPHL,KPIT"
HEADERS = {"User-Agent": "Richman/1.0 (personal research; local hourly observations)"}
STATIONS = {"KIAD": "华盛顿杜勒斯", "KBWI": "巴尔的摩", "KPHL": "费城", "KPIT": "匹兹堡"}
BASE_C = (65 - 32) / 1.8


class Reading(BaseModel):
    station: Literal["KIAD", "KBWI", "KPHL", "KPIT"]
    end: UtcDatetime
    celsius: FiniteFloat = Field(ge=-60, le=60)


class StationDelta(BaseModel):
    station: str
    name: str
    currentC: FiniteFloat
    previousC: FiniteFloat
    departureChangeC: FiniteFloat


class ComparisonPeriod(BaseModel):
    through: UtcDatetime
    demandMWh: FiniteFloat | None
    stationCount: int
    repeated: bool


class TemperatureContext(BaseModel):
    current: ComparisonPeriod
    yesterday: ComparisonPeriod
    weeks: list[ComparisonPeriod]
    dailyPct: FiniteFloat | None
    weeklyPct: FiniteFloat | None
    weeklyDepartureC: FiniteFloat | None
    commonStations: list[str]
    pairedWeeks: int
    archivedFrom: UtcDatetime | None


class WeatherCheck(BaseModel):
    context: TemperatureContext | None = None
    through: UtcDatetime
    hours: int
    sourceUrl: str = SOURCE
    stations: list[StationDelta]
    medianC: FiniteFloat
    state: Literal["milder", "stronger", "mixed"]


def parse_weather(body, now) -> list[Reading]:
    data = json.loads(body)
    if not isinstance(data, list) or not 1 <= len(data) <= 400:
        raise ValueError("weather_data")
    values = {}
    for row in data:
        if not isinstance(row, dict) or row.get("icaoId") not in STATIONS:
            raise ValueError("unknown_station")
        if row.get("metarType") != "METAR":
            continue
        seconds, value = row.get("obsTime"), row.get("temp")
        if value is None:
            continue
        if (type(seconds) is not int or not 0 <= seconds < 4102444800
                or type(value) not in (int, float) or not isfinite(value)
                or not isinstance(row.get("receiptTime"), str) or not isinstance(row.get("reportTime"), str)):
            raise ValueError("weather_observation")
        measured = datetime.fromtimestamp(seconds, UTC)
        received = datetime.fromisoformat(row["receiptTime"])
        through = datetime.fromisoformat(row["reportTime"])
        if not received.tzinfo or not through.tzinfo:
            raise ValueError("weather_timezone")
        through = through.astimezone(UTC)
        if (received > now or through > now or now - through > 49 * HOUR
                or not through - timedelta(minutes=20) <= measured <= through
                or through.minute or through.second or through.microsecond):
            continue
        item = Reading(station=row["icaoId"], end=through, celsius=value)
        key = (item.station, through)
        if key in values and values[key] != item:
            raise ValueError("conflicting_temperature")
        values[key] = item
    if len({key[0] for key in values}) < 3:
        raise ValueError("weather_coverage")
    return list(values.values())


def compare(readings, through, hours, now):
    if not readings or hours not in (3, 6) or not now - 18 * HOUR <= through <= now:
        return None
    lookup = {(r.station, r.end): r.celsius for r in readings}
    if len(lookup) != len(readings):
        return None
    period = [through - i * HOUR for i in range(hours)]
    # Skip mismatched or repeated local clock profiles around a DST change.
    previous = [t - 24 * HOUR for t in period]
    local = [t.astimezone(TIMEZONE).hour for t in period]
    if len(set(local)) != hours or local != [t.astimezone(TIMEZONE).hour for t in previous]:
        return None
    stations = []
    for station, name in STATIONS.items():
        if not all((station, hour) in lookup for hour in period + previous):
            continue
        current = [lookup[station, t] for t in period]
        before = [lookup[station, t] for t in previous]
        change = mean(abs(a - BASE_C) - abs(b - BASE_C) for a, b in zip(current, before))
        stations.append(StationDelta(station=station, name=name, currentC=round(mean(current), 2),
                                     previousC=round(mean(before), 2), departureChangeC=round(change, 2)))
    if len(stations) < 3:
        return None
    moves = [s.departureChangeC for s in stations]
    state = ("milder" if sum(v <= -2 for v in moves) >= 3 else
             "stronger" if sum(v >= 2 for v in moves) >= 3 else "mixed")
    return WeatherCheck(through=through, hours=hours, stations=stations, state=state,
                        medianC=round(median(moves), 2))


def retain(db, readings, now):
    """Retain the latest verified station-hour, without making an extra weather request."""
    floor = now - timedelta(days=35)
    db.execute("DELETE FROM radar_weather_hours WHERE hour<?", (floor.isoformat(),))
    row = db.execute("SELECT fetched FROM radar_source WHERE source='weather'").fetchone()
    if not row or not row[0] or not readings:
        return
    try:
        fetched = datetime.fromisoformat(row[0])
    except (TypeError, ValueError):
        return
    if (fetched.tzinfo != UTC or not floor <= fetched <= now or
            db.execute("SELECT 1 FROM radar_weather_hours WHERE fetched=? LIMIT 1", (row[0],)).fetchone()):
        return
    keys = {(r.end, r.station) for r in readings}
    if (len(keys) != len(readings) or len({r.station for r in readings}) < 3
            or any(r.end > fetched or fetched - r.end > 49 * HOUR or r.end.minute or r.end.second or r.end.microsecond
                   for r in readings)):
        return
    db.executemany("""INSERT INTO radar_weather_hours VALUES(?,?,?,?)
        ON CONFLICT(hour,station) DO UPDATE SET temperature=excluded.temperature,fetched=excluded.fetched
        WHERE radar_weather_hours.fetched < excluded.fetched""",
        [(r.end.isoformat(), r.station, r.celsius, row[0]) for r in readings if r.end >= floor])


def _aligned(end, through, hours, days):
    local = through.astimezone(TIMEZONE)
    for i in range(hours):
        anchor = (through-i*HOUR).astimezone(TIMEZONE)
        peer = (end-i*HOUR).astimezone(TIMEZONE)
        if (peer.replace(tzinfo=None) != anchor.replace(tzinfo=None) - timedelta(days=days)
                or any(t.replace(fold=0).utcoffset() != t.replace(fold=1).utcoffset() for t in (anchor, peer))):
            return False
    return (local.date()-end.astimezone(TIMEZONE).date()).days == days


def context(db, check, readings, now):
    """Compare the same PJM windows and station set. A day delta never explains a week delta."""
    from .research_grid_replay import read_hours

    through, hours = check.through, check.hours
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='radar_weather_hours'").fetchone():
        return None
    grid = read_hours(db, now)[0]
    current = {(r.station, r.end): r.celsius for r in readings if r.end <= through}
    if len(current) != sum(r.end <= through for r in readings):
        return
    lookup = {}
    for stamp, station, value, fetched in db.execute("""SELECT hour,station,temperature,fetched
            FROM radar_weather_hours WHERE hour>=? AND hour<=? AND fetched<=?""",
            ((through-timedelta(days=35)).isoformat(), through.isoformat(), now.isoformat())):
        end = datetime.fromisoformat(stamp)
        taken = datetime.fromisoformat(fetched)
        if (station in STATIONS and end.tzinfo == UTC and taken.tzinfo == UTC and end <= taken <= now
                and taken-end <= 49 * HOUR and isinstance(value, (int, float)) and -60 <= value <= 60):
            lookup[station, end] = value
    archived = min((t for _, t in lookup), default=None)
    names = [s.station for s in check.stations]
    dates = []
    temperatures = []
    for days in (0, 1, 7, 14, 21, 28):
        end = (through.astimezone(TIMEZONE)-timedelta(days=days)).astimezone(UTC)
        times = [end-i*HOUR for i in range(hours)]
        aligned = _aligned(end, through, hours, days)
        values = [grid.get(t, {}).get("D") for t in times]
        total = sum(values) if aligned and all(values) else None
        repeated = bool(total and any(x == y for x, y in zip(values, values[1:])))
        source = current if days <= 1 else lookup
        departures = {s: mean(abs(source[s, t] - BASE_C) for t in times)
                      for s in names if aligned and all((s, t) in source for t in times)}
        temperatures.append(departures)
        dates.append(ComparisonPeriod(through=end, stationCount=len(departures), demandMWh=total, repeated=repeated))
    latest, prior, *weeks = dates
    if not latest.demandMWh or latest.stationCount < 3:
        return
    daily = round(100*(latest.demandMWh/prior.demandMWh-1), 3) if prior.demandMWh else None
    used = [i for i in range(2, 6) if dates[i].demandMWh is not None]
    common = [s for s in names if used and all(s in temperatures[i] for i in used)]
    count = sum(len(temperatures[i]) >= 3 for i in used)
    weekly = delta = None
    if len(used) >= 3:
        weekly = round(100*(latest.demandMWh/median(dates[i].demandMWh for i in used)-1), 3)
        if len(common) >= 3:
            delta = round(median(temperatures[0][s] - median(temperatures[i][s] for i in used)
                                 for s in common), 2)
    return TemperatureContext(current=latest, yesterday=prior, weeks=weeks, dailyPct=daily, weeklyPct=weekly,
                              weeklyDepartureC=delta, commonStations=common, pairedWeeks=count, archivedFrom=archived)
