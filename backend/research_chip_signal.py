"""A relative move against a shorter reversal, with disjoint historical comparisons."""
from datetime import timedelta

from .research_chip_market import NDX, SOX, IndexPair, close, compare, last_session, shift

SUBJECT = "费城半导体与纳斯达克 100 · 相对走势分歧"
QUESTION = (
    "核对半导体相对纳斯达克 100 指数的短期变化与五日表现为何不同。主观察须引用 E1、E2、E3、E6 和 E10。"
    "涨跌幅差为两指数各自区间价格变化之差。样本位置不能解释为未来胜率。"
    "区分相对和绝对涨跌，不能由价格推断资金净流入、订单或算力利用率。"
    "考虑行业权重、估值和个别公司业绩的其他解释，给出随后五个交易日的观察条件。"
)
LABELS = ("费城半导体指数涨跌幅", "纳斯达克 100 涨跌幅", "半导体相对涨跌差")
PERIODS = (5, 1, 20)


def _fields(points, history):
    from .research_public import PublicFact

    latest, *past = points

    def row(label, value, unit, start, end, basis, url=SOX):
        return PublicFact(label=label, value=value, unit=unit, date=end, start=start, basis=basis,
                          source="Yahoo Finance", url=url)

    for n, initial in zip(PERIODS, past, strict=True):
        result = compare(initial, latest, n)
        basis = f"{n} 个交易日 · 收盘价格指数"
        yield row(LABELS[0], result.soxPct, "%", initial.day, latest.day, basis)
        yield row(LABELS[1], result.ndxPct, "%", initial.day, latest.day, basis, NDX)
        yield row(LABELS[2], result.relativePp, "个百分点", initial.day, latest.day, basis)
    gap = compare(past[0], latest, 5).relativePp
    yield row("相对涨跌差严格低于本期的历史窗口数", sum(v < gap for v in history), "个",
              shift(latest.day, -105), past[0].day, "此前 20 个互不重叠的五交易日窗口")
    end = past[0].day
    for value in history:
        start = shift(end, -5)
        yield row("历史半导体相对涨跌差", value, "个百分点", start, end, "前序五交易日 · 不含本期")
        end = start
    for point in points:
        yield row("费城半导体指数", point.sox, "点", None, point.day, "收盘")
        yield row("纳斯达克 100", point.ndx, "点", None, point.day, "收盘", NDX)


def facts_for(tape):
    rows = tape.rows
    if len(rows) < 106:
        return []
    points = [rows[-1 - n] for n in (0, *PERIODS)]
    history = [compare(rows[-6-i], rows[-1-i], 5).relativePp for i in range(5, 105, 5)]
    return list(_fields(points, history))


def valid(facts, now=None):
    if len(facts) != 38:
        return False
    try:
        points = [IndexPair(day=facts[i].date, sox=facts[i].value, ndx=facts[i+1].value)
                  for i in range(30, 38, 2)]
        end = points[0].day
        if now and end > last_session(now):
            return False
        for n, p in zip(PERIODS, points[1:], strict=True):
            if shift(end, -n) != p.day:
                return False
        history = [r.value for r in facts[10:30]]
        return (all(abs(n) < 200 and n == round(n, 4) for n in history)
                and list(_fields(points, history)) == facts)
    except (TypeError, OverflowError, ValueError, IndexError):
        return False


def signal(tape, now):
    from .research_claude import Packet
    from .research_radar_signals import Lead

    if tape.rows[-1].day != last_session(now) or not (facts := facts_for(tape)):
        return None
    five, one, month = [facts[i].value for i in (2, 5, 8)]
    lower = int(facts[9].value)
    upper = sum(f.value > five for f in facts[10:30])
    faster = five > 0
    if (five * one >= 0 or five * month <= 0 or abs(five) < 2 or abs(one) < 1
            or (lower if faster else upper) < 15):
        return None
    packet = Packet(subject=SUBJECT, focus="chipDivergence", facts=facts, purpose="radar", demo=False)
    if packet.evidence_issue(now):
        return None
    at = close(facts[0].date)
    if now - at > timedelta(days=5):
        return None
    context = f"{lower} 个低于本期" if faster else f"{upper} 个高于本期"
    return Lead(
        family="chipDivergence", topic="chipDivergence", category="market", level="priority", direction="mixed",
        title=("半导体五日领先，最近一日相对回落" if faster else "半导体五日落后，最近一日相对回升"),
        observedAt=at, expiresAt=at + timedelta(days=5), packet=packet,
        observation=(f"费城半导体指数五日 {facts[0].value:+.2f}%，纳斯达克 100 {facts[1].value:+.2f}%。"
                     f"五日涨跌差 {five:+.2f} 个百分点，单日 {one:+.2f}，二十日 {month:+.2f}。"
                     f"此前 20 个非重叠五日窗口中有 {context}。"),
        chain=["比较行业与成长股走势", "检查单日反向是否延续", "核对业绩现金含量与利率变化"],
        opportunity=("若五日相对强势恢复且现金流同步改善，再比较回款质量较好的供应商。"
                     if faster else "若相对修复持续且现金流未同步恶化，再比较融资依赖较低的供应商。"),
        alternative="指数成分有重叠，权重、利率和个别公司表现均可造成分歧。价格变化不能识别资金净流向。",
        invalidation="若首次预警之后的基准收盘至第五个交易日未再跑赢纳斯达克 100，放弃短期相对走强假设。",
        horizon="预警后首个收盘至其后第五个交易日", symbols=["NVDA", "MU", "SOXX", "QQQ"],
        sourceName="Yahoo Finance · SOX / NDX", sourceUrl=SOX,
    )
