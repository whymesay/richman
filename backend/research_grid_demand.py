"""An independent actual-load comparison for missing EIA day-ahead forecast hours."""
from datetime import UTC, timedelta
from statistics import median
from typing import Literal

from pydantic import BaseModel, FiniteFloat

from .models import UtcDatetime
from .research_grid import FRESH, GRID_SOURCE, HOUR, TIMEZONE
from .research_grid_replay import read_hours


class DemandWindow(BaseModel):
    hours: int
    actualMWh: FiniteFloat
    usualMWh: FiniteFloat
    changePct: FiniteFloat
    thresholdPct: FiniteFloat
    weeks: int
    aligned: int
    direction: Literal["low", "high", "flat"]


class DemandWatch(BaseModel):
    through: UtcDatetime
    missingForecast: list[UtcDatetime]
    previousDayPct: FiniteFloat | None
    windows: list[DemandWindow]
    direction: Literal["low", "high", "flat"]


def _window(grid, through, hours, *, omit=()):
    def sample(end):
        times = [end - i * HOUR for i in range(hours)]
        if any("D" not in grid.get(t, {}) for t in times):
            return
        return [grid[t]["D"] for index, t in enumerate(times) if index not in omit]

    current = sample(through)
    if not current:
        return
    local = through.astimezone(TIMEZONE)
    peers = []
    for week in range(1, 5):
        offset = timedelta(weeks=week)
        end = (local - offset).astimezone(UTC)
        # Exclude nonexistent or repeated local hours across the DST boundary.
        if any((end - i * HOUR).astimezone(TIMEZONE).replace(tzinfo=None) !=
               (through - i * HOUR).astimezone(TIMEZONE).replace(tzinfo=None) - offset
               for i in range(hours)):
            continue
        if row := sample(end):
            peers.append(row)
    if len(peers) < 3:
        return
    hours = len(current)
    totals = [sum(row) for row in peers]
    baseline = median(totals)
    actual = sum(current)
    change = 100 * (actual / baseline - 1)
    mad = median(abs(100 * (v / baseline - 1)) for v in totals)
    threshold = max(10.0, 4.4478 * mad)
    sign = 1 if change > 0 else -1
    aligned = sum(sign * (v / median(row[i] for row in peers) - 1) >= .05 - 1e-10
                  for i, v in enumerate(current))
    strong = abs(change) + 1e-9 >= threshold and aligned * 4 >= hours * 3
    return DemandWindow(hours=hours, actualMWh=actual, usualMWh=baseline, changePct=round(change, 3),
                        thresholdPct=round(threshold, 3), weeks=len(peers), aligned=aligned,
                        direction=("low" if change < 0 else "high") if strong else "flat")


def actual_only(grid, through, now):
    if not now - FRESH <= through <= now or "D" not in grid.get(through, {}):
        return None
    missing = [through - i * HOUR for i in range(6) if "DF" not in grid.get(through - i * HOUR, {})]
    if not missing:
        return None
    windows = [w for h in (3, 6, 24) if (w := _window(grid, through, h))]
    if len(windows) < 2 or [w.hours for w in windows[:2]] != [3, 6]:
        return None
    direction = windows[0].direction if windows[0].direction == windows[1].direction else "flat"
    prior = _previous_change(grid, through)
    return DemandWatch(through=through, windows=windows, missingForecast=missing, direction=direction,
                       previousDayPct=prior)


def fallback(db, signal, now):
    if not signal or signal.state != "incomplete":
        return None
    grid, _ = read_hours(db, now)
    return actual_only(grid, signal.through, now)


def watch(db, signal, now):
    from .research_radar_signals import Lead

    study = fallback(db, signal, now)
    if not study or study.direction == "flat":
        return None
    family = "gridDemand/" + study.through.astimezone(TIMEZONE).date().isoformat()
    packet = corroborated(db, study, now)
    previous = db.execute("""SELECT family,closed,observed,json_extract(payload,'$.level') FROM radar_event
                             WHERE family IN (?,?) AND json_valid(payload) ORDER BY closed IS NOT NULL, opened DESC LIMIT 1""",
                          (family + "/low", family + "/high")).fetchone()
    if previous and (not packet or previous[1] or previous[0] != family + "/" + study.direction
                     or previous[2] != study.through.isoformat()):
        return None
    low = study.direction == "low"
    window = study.windows[1]
    return Lead(
        family=family + "/" + study.direction, topic="gridDemand", category="grid",
        level="priority" if packet else "watch", direction="mixed", packet=packet,
        title="PJM 实测用电较同期" + ("偏低" if low else "偏高") + " · 缺日前预测",
        observedAt=study.through, expiresAt=study.through + 12 * HOUR,
        observation=(f"六小时用电 {window.actualMWh:,.0f} MWh，较前 {window.weeks} 周同一当地时段中位数"
                     f"变化 {window.changePct:+.2f}%。缺少同期预测，尚无法核对预期偏差。"),
        chain=["实测用电异常", "核对天气、节假日和分区差异", "等待日前预测补齐与云服务证据"],
        opportunity=("若负荷走低且云订单未减，跟踪运行效率和成本变化。" if low else
                     "若剔除天气后负荷仍高，跟踪供电与散热设备订单。"),
        alternative="工业排班、天气或节假日能改变区域总量，不能据此判断 AI 算力。",
        invalidation="若补齐的预测与实际用电接近，撤回超预期变化假设。",
        horizon="等待同一窗口的日前预测", symbols=["MSFT", "NVDA"] if low else ["ETN", "VRT"],
        sourceName="EIA · PJM 实测", sourceUrl=GRID_SOURCE,
    )


def persistence(lead, grid, now):
    """Test disjoint windows at fixed cutoffs, even if the day-ahead forecast never arrives."""
    from .research_radar_followup import FollowUp

    direction = lead.family.split("/")[-1]
    if lead.topic != "gridDemand" or direction not in ("low", "high"):
        return
    for offset in (6, 24):
        target = lead.observedAt + offset * HOUR
        if target > now:
            continue
        short, full = (_window(grid, target, h) for h in (3, 6))
        if not short or not full:
            continue
        # A repeated value may be real. Preserve the exact observation as a
        # quality note, leaving the directional question open for a later vintage.
        times = [target - i * HOUR for i in range(5, -1, -1)]
        repeats = [(a, b) for a, b in zip(times, times[1:]) if grid[a]["D"] == grid[b]["D"]]
        if repeats:
            a, b = repeats[0]
            yield FollowUp(
                kind=f"repeatDemand{offset}", through=target, recordedAt=now, outcome="mixed",
                title=f"{offset} 小时后 · 相邻实测相同，暂缓确认",
                text=(f"六小时内有 {len(repeats)} 对相邻读数相同。首对为 {a:%m-%d %H:%M} 和 "
                      f"{b:%m-%d %H:%M} UTC，均为 {grid[a]['D']:,.0f} MWh。"
                      "同值可能是真实读数。保留原记录，等待同一时段更新，不用这组读数确认偏离或反转。"),
                source="EIA · PJM 实测", sourceUrl=GRID_SOURCE), short, full
            continue
        if short.direction != full.direction:
            outcome, summary = "mixed", "长短窗口未同时确认"
        elif full.direction == direction:
            outcome, summary = "support", "实测仍同向偏离"
        elif full.direction == "flat":
            outcome, summary = "challenge", "实测未再达到原规则"
        else:
            outcome, summary = "challenge", "实测出现反向偏离"
        check = FollowUp(
            kind=f"demand{offset}", through=target, recordedAt=now, demandWindows=(short, full),
            title=f"{offset} 小时后{summary}",
            text=(f"随后独立六小时实测 {full.actualMWh:,.0f} MWh，较此前 {full.weeks} 周当地同期中位数"
                  f"变化 {full.changePct:+.2f}%，门槛 {full.thresholdPct:.2f}%，"
                  f"{full.aligned} 个小时同向偏离至少 5%。最后三小时较 {short.weeks} 周同期变化 "
                  f"{short.changePct:+.2f}%，门槛 {short.thresholdPct:.2f}%。只检验偏离是否延续，"
                  "不代表超出日前预测，也不能识别算力变化。"),
            outcome=outcome, source="EIA · PJM 实测", sourceUrl=GRID_SOURCE)
        yield check, short, full


def persistence_packet(db, lead, now, *, after=None, offset=None):
    """For an automatic challenge require a fresh, complete, non-repeating new sample."""
    from .research_claude import Packet
    from .research_public import PublicFact
    from .research_radar_followup import followups

    saved = {f.kind: f for f in followups(db, lead.key())
             if f.kind in ("demand6", "demand24") and f.through <= f.recordedAt <= now}
    if not saved:
        return None
    facts = []
    grid = read_hours(db, now)[0]
    previous = lead.family.rsplit("/", 1)[-1]
    for check, short, full in persistence(lead, grid, now):
        original = saved.get(check.kind)
        if not original or original != check.model_copy(update={"recordedAt": original.recordedAt}):
            continue
        if offset is not None:
            if short.direction != full.direction:
                continue
            if check.kind != f"demand{offset}":
                if check.kind == "demand6":
                    previous = full.direction
                continue
            if (not after or not after < original.recordedAt <= now or full.direction == previous
                    or now - check.through > FRESH):
                continue
        hours = int(check.kind[6:])
        for w in (full, short):
            for label, value in (("实测较同期变化", w.changePct), ("偏离门槛", w.thresholdPct)):
                facts.append(PublicFact(label=label, value=value, source="eia930:PJM", unit="%",
                                        date=check.through.date(), url=GRID_SOURCE,
                                        basis=(f"预警后第 {hours} 小时截止 · 最近 {w.hours} 小时 · 对照 {w.weeks} 周"
                                               f" · {w.aligned} 小时同向偏离至少 5%")))
    if facts:
        return Packet(subject="PJM 后续时段实测与历史同期", focus="gridDemand", facts=facts, demo=False)


def check(lead, grid, now):
    from .research_radar_followup import FollowUp
    from .research_grid import load_signal

    if "D" not in grid.get(lead.observedAt, {}):
        return
    actual = load_signal(grid, lead.observedAt)
    window = next((w for w in actual.windows if w.hours == 6 and w.weeks >= 3), None)
    if not window or actual.through != lead.observedAt or actual.state == "incomplete":
        return
    direction = lead.family.split("/")[-1]
    if direction not in ("low", "high"):
        return
    confirmed = actual.state == "persistent" and actual.direction == direction
    yield FollowUp(kind="gridDemand", through=lead.observedAt, recordedAt=now,
                   title="补齐预测后同向持续偏离" if confirmed else "补齐预测后未确认同向持续偏离",
                   text=(f"同一六小时最新公布实测 {window.demandMWh:,.0f} MWh，"
                         f"相对日前预测 {window.surprisePct:+.2f}%。只能验证负荷，不能归因于算力。"),
                   outcome="support" if confirmed else "challenge" if actual.state in ("normal", "persistent") else "mixed",
                   source="EIA · PJM", sourceUrl=GRID_SOURCE)


SUBJECT = "PJM 用电与气温 · 实测对照"
QUESTION = (
    "PJM 日前预测尚未齐备。区分用电相对近四周同星期同时段的变化，与气温相对前一天当地同时段的变化。"
    "主观察须引用六小时实际、历史同期用电、相对变化和气温偏离变化中位数。"
    "温差为距约十八摄氏度的绝对偏离较前一天的变化，正值代表偏离增大。"
    "若提供同一六小时电量的前日变化，再与气温方向核对。区域用电不能识别 AI 算力、设施负荷或利用率，"
    "气温和用电的同向或反向均不能证明因果。不要把实测同期偏离写成超出日前预测。"
)
_MEASURES = (("实际用电量", "MWh", "actualMWh"), ("历史同期用电中位数", "MWh", "usualMWh"),
             ("较历史同期变化", "%", "changePct"), ("有效周数", "周", "weeks"))


def _fields(hour, windows, weather):
    from .research_radar_weather import SOURCE
    yield ("观测截止小时", "小时", "UTC", hour, "eia930:PJM", GRID_SOURCE)
    for w in windows:
        for label, unit, prop in _MEASURES:
            yield (label, unit, f"截至观测时点的 {w.hours} 小时", getattr(w, prop), "eia930:PJM", GRID_SOURCE)
    basis = "六小时平均气温绝对偏离较前一天同期变化 · 基准 65°F"
    yield ("气温偏离变化中位数", "℃", basis, weather.medianC, "NOAA:METAR", SOURCE)
    for station in weather.stations:
        yield (station.station + " 气温偏离变化", "℃", basis, station.departureChangeC, "NOAA:METAR", SOURCE)


def corroborated(db, study, now):
    from .research_claude import Packet
    from .research_public import PublicFact
    from .research_radar_feeds import read_document
    from .research_radar_weather import compare

    if len(study.windows) != 3 or study.windows[2].direction != study.direction:
        return None
    doc = read_document(db, "weather", now)
    weather = doc and compare(doc.temperatures, study.through, 6, now)
    if not weather:
        return None
    facts = [PublicFact(label=label, unit=unit, basis=basis, value=value, source=source,
                        date=study.through.date(), url=url)
             for label, unit, basis, value, source, url in _fields(study.through.hour, study.windows, weather)]
    packet = Packet(focus="gridDemand", subject=SUBJECT, facts=facts, demo=False, purpose="radar")
    if not packet.evidence_issue(now):
        return packet


def valid_demand(facts):
    from .research_radar_weather import SOURCE, STATIONS
    if not 17 <= len(facts) <= 18:
        return False
    first = facts[0]
    if (first.label != "观测截止小时" or first.unit != "小时" or first.basis != "UTC"
            or not 0 <= first.value < 24 or not first.value.is_integer()):
        return False
    for i, f in enumerate(facts):
        source, url = ("eia930:PJM", GRID_SOURCE) if i < 13 else ("NOAA:METAR", SOURCE)
        if f.source != source or f.url != url or f.date != first.date or f.start or f.filed:
            return False
    sign = 1 if facts[3].value > 0 else -1
    for i, hours in enumerate((3, 6, 24)):
        values = facts[1 + 4*i:5 + 4*i]
        for f, (label, unit, _) in zip(values, _MEASURES):
            if (f.label, f.unit, f.basis) != (label, unit, f"截至观测时点的 {hours} 小时"):
                return False
        a, b, change, weeks = [f.value for f in values]
        if (not all(10000 * hours <= n <= 300000 * hours for n in (a, b))
                or change != round(100 * (a / b - 1), 3) or change * sign < 10 or weeks not in (3, 4)):
            return False
    labels = {code + " 气温偏离变化" for code in STATIONS}
    if (facts[13].label != "气温偏离变化中位数" or not all(f.label in labels for f in facts[14:])
            or not all(f.unit == "℃" and abs(f.value) <= 80 and
                       f.basis == "六小时平均气温绝对偏离较前一天同期变化 · 基准 65°F" for f in facts[13:])):
        return False
    return facts[13].value == round(median(f.value for f in facts[14:]), 2)


def _previous_change(grid, end):
    period = [end - i * HOUR for i in range(6)]
    before = [t - 24 * HOUR for t in period]
    if any("D" not in grid.get(t, {}) for t in period + before):
        return None
    hours = [t.astimezone(TIMEZONE).hour for t in period]
    if len(set(hours)) != 6 or hours != [t.astimezone(TIMEZONE).hour for t in before]:
        return None
    current = sum(grid[t]["D"] for t in period)
    previous = sum(grid[t]["D"] for t in before)
    return round(100 * (current / previous - 1), 3)


def daily_rows(db, now, hour):
    """Six-hour changes vs yesterday, aligned to the original local wall clock."""
    from .research_public import PublicFact

    grid, _ = read_hours(db, now)
    local_now = now.astimezone(TIMEZONE)
    for back in range(8):
        local = (local_now - timedelta(days=back)).replace(hour=hour, minute=0, second=0, microsecond=0)
        end = local.astimezone(UTC)
        if end > now or end.astimezone(TIMEZONE).hour != hour:
            continue
        change = _previous_change(grid, end)
        if change is None:
            continue
        yield PublicFact(label="六小时实测用电较前日同期变化", value=change,
                         unit="%", basis=f"纽约当地 {hour:02d} 时截止 · 实测用电", source="eia930:PJM",
                         date=end.date(), url=GRID_SOURCE)



def early_packet(db, lead, now):
    """Use a fixed independent three-hour window, never a moving partial six-hour total."""
    from .research_claude import Packet
    from .research_public import PublicFact

    if (lead.topic != "gridDemand" or lead.level != "priority" or not lead.packet or lead.packet.demo
            or lead.packet.evidence_issue(now) or lead.family.split("/")[-1] not in ("low", "high")
            or not lead.observedAt + 3 * HOUR <= now < lead.observedAt + 6 * HOUR):
        return
    grid, _ = read_hours(db, now)
    end = lead.observedAt + 3 * HOUR
    early = _window(grid, end, 3)
    if not early or early.direction == "flat":
        return
    # A run of identical values could be genuine, but cannot independently
    # establish continuation. Keep it out of the trigger and never fill gaps.
    actual = [grid.get(lead.observedAt + i * HOUR, {}).get("D") for i in range(6)]
    if any(value is None for value in actual[:4]) or any(a == b for a, b in zip(actual[:3], actual[1:4])):
        return
    n = next((i for i, value in enumerate(actual) if value is None), len(actual)) - 1
    if n < 3:
        return
    extra = sum(actual[i] == actual[i-1] for i in range(4, n + 1))
    basis = (f"原窗口后第 1 至 3 小时 · 截至 UTC {end.hour:02d} 时 · 对照当地同期 {early.weeks} 周"
             f" · {early.aligned} 小时同向偏离至少 5%")
    values = [
        PublicFact(label=label, value=value, unit=unit, date=end.date(), basis=basis,
                   source="eia930:PJM", url=GRID_SOURCE)
        for label, value, unit in (("后续三小时实测较同期变化", early.changePct, "%"),
                                   ("后续三小时偏离门槛", early.thresholdPct, "%"),
                                   ("后续三小时实测电量", early.actualMWh, "MWh"),
                                   ("对照周同期电量中位数", early.usualMWh, "MWh"))]
    if n > 3:
        last = lead.observedAt + n * HOUR
        values.append(PublicFact(label="后续观察外相邻读数相同次数", value=extra, unit="次", date=last.date(),
                                basis=f"第 4 至 {n} 小时逐项与前小时比较 · 截至 UTC {last.hour:02d} 时 · 不计入三小时变化",
                                source="eia930:PJM", url=GRID_SOURCE))
    return Packet(subject="PJM 预警后的首段独立实测 · 六小时尚未完成", focus="gridDemand", facts=values, demo=False)
