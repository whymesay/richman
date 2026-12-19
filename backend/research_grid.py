"""PJM demand surprises. No load-to-compute conversion or inferred utilisation."""
from datetime import UTC, datetime, timedelta
import json
from math import isfinite
import re
from statistics import median
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, FiniteFloat, model_validator

from .models import UtcDatetime

GRID_URL = ("https://api.eia.gov/v2/electricity/rto/region-data/data/?api_key=DEMO_KEY"
            "&frequency=hourly&data[0]=value&facets[respondent][]=PJM&facets[type][]=D"
            "&facets[type][]=DF&sort[0][column]=period&sort[0][direction]=desc&length=2400")
GRID_SOURCE = "https://www.eia.gov/electricity/gridmonitor/dashboard/electric_overview/balancing_authority/PJM"
TIMEZONE = ZoneInfo("America/New_York")
HOUR = timedelta(hours=1)
FRESH = 5 * HOUR
Grid = dict[datetime, dict[str, float]]


class LoadWindow(BaseModel):
    hours: int
    demandMWh: FiniteFloat
    forecastMWh: FiniteFloat
    surprisePct: FiniteFloat
    sameWeekdayPct: FiniteFloat | None
    baselinePct: FiniteFloat | None
    thresholdPp: FiniteFloat | None
    weeks: int
    alignedHours: int
    direction: Literal["high", "low", "flat"]


class LoadSignal(BaseModel):
    through: UtcDatetime
    state: Literal["stale", "incomplete", "normal", "watch", "persistent"]
    direction: Literal["high", "low", "flat"]
    windows: list[LoadWindow]
    sourceUrl: str = GRID_SOURCE

    @model_validator(mode="after")
    def check_windows(self):
        windows = {w.hours: w for w in self.windows}
        if (self.sourceUrl != GRID_SOURCE or self.through != self.through.replace(minute=0, second=0, microsecond=0)
                or [w.hours for w in self.windows] != [h for h in (3, 6, 24) if h in windows]
                or (self.state, self.direction) != _grade(windows, self.state == "stale")):
            raise ValueError("grid_window_mismatch")
        for h, w in windows.items():
            values = (w.baselinePct, w.sameWeekdayPct, w.thresholdPp)
            if (not all(h * 10_000 <= n <= h * 300_000 for n in (w.demandMWh, w.forecastMWh))
                    or w.surprisePct != round((w.demandMWh / w.forecastMWh - 1) * 100, 3)
                    or not 0 <= w.weeks <= 4 or not 0 <= w.alignedHours <= h
                    or (w.weeks >= 3 and None in values)
                    or (w.weeks < 3 and (any(n is not None for n in values) or w.direction != "flat"))
                    or (w.direction != "flat" and (w.alignedHours < required_hours(h) or
                        w.direction != ("high" if w.surprisePct > 0 else "low")))):
                raise ValueError("grid_observation_mismatch")
        return self


def _grade(windows: dict[int, LoadWindow], stale: bool):
    state, direction = "normal", "flat"
    if stale:
        state = "stale"
    elif not all(h in windows and windows[h].weeks >= 3 for h in (3, 6)):
        state = "incomplete"
    elif windows[3].direction != "flat":
        state, direction = "watch", windows[3].direction
        if windows[6].direction == direction and 24 in windows and windows[24].weeks >= 3:
            state = "persistent"
    elif 24 not in windows or windows[24].weeks < 3:
        state = "incomplete"
    return state, direction


def parse_grid(body: bytes) -> Grid:
    response = json.loads(body)
    if not isinstance(response, dict) or not isinstance(response.get("response"), dict):
        raise ValueError("grid_schema")
    rows = response["response"].get("data")
    if not isinstance(rows, list) or not 0 < len(rows) <= 5000:
        raise ValueError("grid_rows")
    result: Grid = {}
    for row in rows:
        if (not isinstance(row, dict) or row.get("respondent") != "PJM"
                or row.get("type") not in ("D", "DF") or row.get("value-units") != "megawatthours"
                or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d", str(row.get("period")))):
            raise ValueError("grid_schema")
        end = datetime.strptime(row["period"], "%Y-%m-%dT%H").replace(tzinfo=UTC)
        value = row.get("value")
        if value is None:
            continue
        if not isinstance(value, (str, float, int)):
            raise ValueError("grid_range")
        n = float(value)
        if not isfinite(n) or not 10_000 <= n <= 300_000:
            raise ValueError("grid_range")
        pair = result.setdefault(end, {})
        if pair.setdefault(row["type"], n) != n:
            raise ValueError("grid_conflict")
    return result


def _paired(grid: Grid, end: datetime, hours: int):
    rows = [grid.get(end - i * HOUR, {}) for i in range(hours)]
    if any("D" not in r or "DF" not in r for r in rows):
        return None
    actual = sum(r["D"] for r in rows)
    forecast = sum(r["DF"] for r in rows)
    return actual, forecast, (actual / forecast - 1) * 100


def hour_aligned(actual, forecast, sign):
    return sign * (actual / forecast - 1) * 100 >= 2 - 1e-8


def required_hours(hours):
    return (3 * hours + 3) // 4


def _window(grid: Grid, end: datetime, hours: int) -> LoadWindow | None:
    sample = _paired(grid, end, hours)
    if not sample:
        return None
    demand, forecast, error = sample
    peers = []
    for week in range(1, 5):
        previous = (end.astimezone(TIMEZONE) - timedelta(weeks=week)).astimezone(UTC)
        # Only compare identical local clock profiles, including the hours around DST changes.
        if any((previous - i * HOUR).astimezone(TIMEZONE).hour != (end - i * HOUR).astimezone(TIMEZONE).hour
               for i in range(hours)):
            continue
        if row := _paired(grid, previous, hours):
            peers.append(row)
    baseline = history = threshold = None
    aligned = 0
    direction = "flat"
    if len(peers) >= 3:
        baseline = median(row[2] for row in peers)
        history = (demand / median(row[0] for row in peers) - 1) * 100
        mad = median(abs(row[2] - baseline) for row in peers)
        threshold = max({3: 5.0, 6: 4.0, 24: 3.0}[hours], 3 * 1.4826 * mad)
        sign = 1 if error > 0 else -1
        for i in range(hours):
            pair = grid[end - i * HOUR]
            if hour_aligned(pair["D"], pair["DF"], sign):
                aligned += 1
        if (abs(error) >= 3 - 1e-8 and sign * (error - baseline) >= threshold - 1e-8
                and aligned >= required_hours(hours)):
            direction = "high" if sign > 0 else "low"
    return LoadWindow(hours=hours, demandMWh=demand, forecastMWh=forecast, surprisePct=round(error, 3),
                      weeks=len(peers), alignedHours=aligned, direction=direction,
                      sameWeekdayPct=None if history is None else round(history, 3),
                      baselinePct=None if baseline is None else round(baseline, 3),
                      thresholdPp=None if threshold is None else round(threshold, 3))


def confirmed_normal(grid: Grid, signal: LoadSignal) -> bool:
    """Require both non-overlapping three-hour windows to be within their own thresholds."""
    if signal.state != "normal":
        return False
    previous = _window(grid, signal.through - 3 * HOUR, 3)
    return bool(previous and previous.weeks >= 3 and previous.direction == "flat")


def load_signal(grid: Grid, now: datetime) -> LoadSignal:
    end = max((t for t, values in grid.items() if t <= now and "D" in values), default=None)
    if end is None:
        raise ValueError("grid_unavailable")
    windows = {h: w for h in (3, 6, 24) if (w := _window(grid, end, h))}
    state, direction = _grade(windows, now - end > FRESH)
    return LoadSignal(through=end, state=state, direction=direction, windows=list(windows.values()))


def interval_signals(grid: Grid, previous: LoadSignal, current: LoadSignal) -> list[LoadSignal]:
    """Detect short, already-ended deviations strictly between two successful collections."""
    gap = current.through - previous.through
    if (not HOUR < gap <= 12 * HOUR or previous.state == "incomplete"
            or current.state in ("incomplete", "stale")):
        return []
    finished = []
    candidate = None
    previous_direction = previous.direction if previous.state != "stale" else None
    # A delayed collection may have aged the previous snapshot. Recheck the boundary
    # in the new vintage without allowing a previously active episode to count as new.
    if previous_direction is None:
        if "D" not in grid.get(previous.through, {}):
            return []
        earlier = load_signal(grid, previous.through)
        if earlier.state == "incomplete":
            return []
        previous_direction = earlier.direction
    for i in range(1, gap // HOUR + 1):
        t = previous.through + HOUR * i
        if "D" not in grid.get(t, {}):
            candidate = previous_direction = None
            continue
        signal = current if t == current.through else load_signal(grid, t)
        if signal.state in ("incomplete", "stale"):
            candidate = previous_direction = None
            continue
        if signal.direction != previous_direction:
            if candidate is not None:
                finished.append(candidate)
            candidate = signal if previous_direction is not None and signal.direction != "flat" else None
        elif candidate and candidate.state == "watch" and signal.state == "persistent":
            candidate = signal
        previous_direction = signal.direction
    return finished


SUBJECT = "PJM 区域电力需求"
GRID_QUESTION = (
    "判断 PJM 实际负荷相对日前预测及近四周同星期同当地时段的偏差有无持续性。"
    "主观察须引用六小时实际与预测电量，以及至少一项历史对照。"
    "区域总量不能识别数据中心用电或推断算力增减。区分天气、假日、工业错峰与供给故障，"
    "说明电力或设备产业链潜在机会成立所需的独立验证和失效条件。"
)
_MEASURES = (
    ("实际电量", "MWh", "demandMWh"), ("日前预测电量", "MWh", "forecastMWh"),
    ("相对预测偏差", "%", "surprisePct"), ("相对同星期电量中位数变化", "%", "sameWeekdayPct"),
    ("同星期预测偏差中位数", "%", "baselinePct"), ("同向偏差小时数", "小时", "alignedHours"),
    ("有效对照周数", "周", "weeks"),
)


def grid_facts(signal: LoadSignal):
    from .research_public import PublicFact
    if len(signal.windows) != 3 or any(w.weeks < 3 for w in signal.windows):
        return []
    fields = [("观测截止小时", "UTC", "小时", signal.through.hour)]
    for w in signal.windows:
        fields.extend((name, f"截至观测时点的 {w.hours} 小时", unit, getattr(w, key)) for name, unit, key in _MEASURES)
    return [PublicFact(label=name, basis=basis, value=value, unit=unit, date=signal.through.date(),
                       source="eia930:PJM", url=GRID_SOURCE) for name, basis, unit, value in fields]


def valid_grid(facts) -> bool:
    if len(facts) != 1 + 3 * len(_MEASURES):
        return False
    first = facts[0]
    if ((first.label, first.basis, first.unit) != ("观测截止小时", "UTC", "小时")
            or not 0 <= first.value <= 23 or not float(first.value).is_integer()):
        return False
    if any(f.source != "eia930:PJM" or f.url != GRID_SOURCE or f.date != first.date
           or f.filed is not None or f.start is not None for f in facts):
        return False
    for idx, hours in enumerate((3, 6, 24)):
        offset = 1 + idx * len(_MEASURES)
        rows = facts[offset:offset + len(_MEASURES)]
        for f, (name, unit, _) in zip(rows, _MEASURES):
            if (f.label, f.unit, f.basis) != (name, unit, f"截至观测时点的 {hours} 小时"):
                return False
        demand, forecast, error, relative, baseline, aligned, weeks = [f.value for f in rows]
        if (not all(hours * 10_000 <= n <= hours * 300_000 for n in (demand, forecast))
                or error != round((demand / forecast - 1) * 100, 3)
                or not all(-100 < n <= 3000 for n in (relative, baseline))
                or aligned not in range(hours + 1) or weeks not in (3, 4)):
            return False
    return True
