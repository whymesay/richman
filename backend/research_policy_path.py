"""Disjoint announcement-day and subsequent ten-year yield changes from existing public snapshots."""

from datetime import date

from .research_public import FeedReads, PublicFact, cached_feed, tips_url, treasury_url
from .research_real_rates import LABELS, SOURCES, RealRatePair, paired_history


SUBJECT = "议息前后十年期美债"
WIDTH = 12


def _block(before: RealRatePair, event: RealRatePair, last: RealRatePair) -> list[PublicFact]:
    rows = []
    day = event.sessionDate
    for point, period in ((before, "声明前一观测"), (event, "声明日"), (last, "随后第五次观测")):
        for i, (level, url) in enumerate(((point.nominalPct, treasury_url), (point.realPct, tips_url))):
            rows.append(PublicFact(label=LABELS[i], value=level, date=point.sessionDate, filed=day, unit="%",
                                   url=url(point.sessionDate.year), source=SOURCES[i], basis=period + " · 平价收益率"))
    for start, end, period in ((before, event, "声明当日"), (event, last, "随后五次观测")):
        nominal = round((end.nominalPct - start.nominalPct) * 100, 6)
        real = round((end.realPct - start.realPct) * 100, 6)
        for i, val in enumerate((nominal, real, round(nominal - real, 6))):
            rows.append(PublicFact(label=LABELS[i] + "变化", value=val, unit="bp", start=start.sessionDate,
                                   date=end.sessionDate, filed=day, source=SOURCES[i], url=None,
                                   basis=period + " · 端点相减"))
    return rows


def valid_policy_path(facts: list[PublicFact]) -> bool:
    if not facts or len(facts) > WIDTH * 3 or len(facts) % WIDTH:
        return False
    newer = None
    for offset in range(0, len(facts), WIDTH):
        block = facts[offset:offset + WIDTH]
        if any(not -20 <= row.value <= 100 for row in block[:6]):
            return False
        points = [RealRatePair(sessionDate=a.date, nominalPct=a.value, realPct=b.value,
                               compensationPct=a.value - b.value, connected=True)
                  for a, b in zip(block[:6:2], block[1:6:2])]
        base, day, end = (row.sessionDate for row in points)
        if (not 1 <= (day - base).days <= 5 or not 5 <= (end - day).days <= 25
                or newer and end > newer or block != _block(*points)):
            return False
        newer = base
    return True


def completed_windows(days: list[date], rates, tips) -> tuple[list[PublicFact], list[str]]:
    """Do not move a window across a missing TIPS print or cherry-pick around gaps."""
    if not days or sorted(set(days)) != days:
        return [], ["请核对已归档的议息日历。"]
    points = paired_history(rates, tips)
    index = {r.sessionDate: i for i, r in enumerate(points)}
    rows = []
    notes = []
    latest = max((r.sessionDate for r in rates), default=None)
    for day in reversed(days):
        if day not in index:
            if latest and day > latest and day == days[-1]:
                notes.append(f"{day} 的名义收益率尚未归档，以下只看更早的完整窗口。")
                continue
            if latest and day >= min(r.sessionDate for r in rates):
                notes.append(f"{day} 缺少同日配对收益率，到此停止回看。")
            break
        i = index[day]
        if i == 0:
            break
        interval = points[i:i + 6]
        if not all(row.connected for row in interval):
            notes.append(f"{day} 附近的名义与实际利率配对不连续，到此停止回看。")
            break
        if len(interval) != 6:
            if day == days[-1] and points[-1].sessionDate == latest:
                notes.append(f"{day} 尚未集齐随后五次观测，以下只看更早的完整窗口。")
                continue
            notes.append(f"{day} 缺少完整的后续观测，到此停止回看。")
            break
        if rows and interval[-1].sessionDate > rows[-WIDTH].date:
            notes.append(f"{day} 的观测与下一次会议重叠，到此停止回看。")
            break
        rows.extend(_block(points[i - 1], points[i], interval[-1]))
        if len(rows) == WIDTH * 3:
            break
    return rows, notes


def policy_path(store, reads: FeedReads) -> tuple[list[PublicFact], list[str]]:
    calendar, nominal, real = (cached_feed(store, key, reads=reads) for key in ("fomc", "treasury", "tips"))
    if any(not feed.batch or not feed.fetchedAt or feed.fetchedAt > reads.now or feed.state != "ok"
           for feed in (calendar, nominal, real)):
        return [], ["请先核对议息日历、美债曲线和 TIPS 的同步状态。"]
    facts, notes = completed_windows(calendar.batch.meetings or [], nominal.batch.rates or [], real.batch.tips or [])
    if not facts:
        notes.append("尚无相邻的声明前、声明日及随后五次完整配对观测。")
    elif (reads.now.date() - facts[2].date).days > 70:
        notes.append("最近完整窗口的声明已超过 70 天，仅供历史对照。")
    return facts, notes
