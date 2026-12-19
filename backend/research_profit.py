"""Year-over-year operating income attribution using cached single-quarter GAAP statements."""

from datetime import date, datetime
from decimal import Decimal, localcontext
from itertools import groupby

from .research_public import FeedReads, PublicFact, cached_feed


ISSUERS = {"XNAS:NVDA": "nvidia_ir", "XNAS:AAPL": "apple_ir", "XNAS:MU": "micron_ir", "XNAS:MSFT": "microsoft_ir"}
SUBJECT = "单季营业利润分解"
FIELDS = ("营业收入", "毛利润", "营业利润")
EFFECTS = ("收入规模贡献", "毛利率贡献", "费用率贡献", "营业利润同比增减")
BASIS = "单季同比 · 两日均为季末 · 上年营业利润率与本期收入分解"
WIDTH = len(FIELDS) * 2 + len(EFFECTS)


def bridge_facts(instrument: str, facts: list[PublicFact], cutoff: date) -> list[PublicFact]:
    """Keep six raw operands and four signed effects, never blend quarterly and cumulative figures."""
    if instrument not in ISSUERS or not facts:
        return []
    if len({f.source for f in facts}) != 1 or facts[0].source not in (ISSUERS[instrument], "sec_edgar"):
        return []
    rows = [f for f in facts if f.label in FIELDS and "单季" in f.basis and "非 GAAP" not in f.basis]
    if not rows or any(f.unit != "USD" or abs(f.value) > 1e16 or not float(f.value).is_integer()
                       or f.date > cutoff or (f.filed and not f.date <= f.filed <= cutoff) for f in rows):
        return []
    dates = sorted({f.date for f in rows})
    if (len(dates) != 2 or dates[-1] != max(f.date for f in facts)
            or not 350 <= (dates[1] - dates[0]).days <= 380):
        return []
    periods = []
    for end in dates:
        period = [f for f in rows if f.date == end]
        if len({(f.start, f.basis, f.url, f.filed) for f in period}) != 1:
            return []
        data = {f.label: f for f in period}
        if len(period) != 3 or set(data) != set(FIELDS) or data["营业收入"].value <= 0:
            return []
        periods.append([data[name] for name in FIELDS])
    prior, current = periods
    left, right = prior[0], current[0]
    if left.start or right.start:
        if not left.start or not right.start:
            return []
        lengths = [(f.date - f.start).days + 1 for f in (left, right)]
        if not all(75 <= days <= 105 for days in lengths) or abs(lengths[0] - lengths[1]) > 7:
            return []
    elif right.source == "sec_edgar":
        return []
    if right.source != "sec_edgar" and (left.url, left.filed, left.basis) != (right.url, right.filed, right.basis):
        return []
    with localcontext() as ctx:
        ctx.prec = 50
        rev0, gross0, op0 = (Decimal(int(f.value)) for f in prior)
        rev1, gross1, op1 = (Decimal(int(f.value)) for f in current)
        scale = round((rev1 - rev0) * op0 / rev0)
        gross = round(gross1 - rev1 * gross0 / rev0)
        change = int(op1 - op0)
        # Allocate the sub-dollar rounding residual to the last term so the bridge closes.
        expense = change - scale - gross
    symbol = instrument.split(":")[1]
    prefix = symbol + " · "
    result = [f.model_copy(update={"label": prefix + f.label}) for f in prior + current]
    for name, value in zip(EFFECTS, (scale, gross, expense, change)):
        result.append(PublicFact(label=prefix + name, value=value, unit="USD", start=left.date, date=right.date,
                                 filed=right.filed, source=right.source, url=right.url, basis=BASIS))
    return result


def valid_bridge(facts: list[PublicFact], known_fact) -> bool:
    """Only fixed issuers and independently reproducible contributions can leave the archive."""
    seen = set()
    for symbol, items in groupby(facts, key=lambda f: f.label.partition(" · ")[0]):
        block = list(items)
        instrument = "XNAS:" + symbol
        if symbol in seen or instrument not in ISSUERS or len(block) != WIDTH:
            return False
        seen.add(symbol)
        raw = [f.model_copy(update={"label": f.label.partition(" · ")[2]}) for f in block[:6]]
        if not all(known_fact("quality", instrument, f) for f in raw):
            return False
        if bridge_facts(instrument, raw, date.max) != block:
            return False
    return bool(seen)


def cached_bridges(store, choices: dict[str, str], now: datetime, *,
                   reads: FeedReads | None = None) -> tuple[list[PublicFact], list[str], list[str]]:
    facts, missing, retained = [], [], []
    for instrument, source in sorted(choices.items()):
        feed = cached_feed(store, source, reads=reads)
        block = []
        if feed.batch and feed.fetchedAt and feed.fetchedAt <= now:
            block = bridge_facts(instrument, feed.batch.facts, now.date())
        if not block:
            missing.append(instrument)
            continue
        if feed.state != "ok" or (now.date() - block[-1].date).days > 120:
            retained.append(instrument)
        facts.extend(block)
    return facts, missing, retained
