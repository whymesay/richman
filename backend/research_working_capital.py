"""Point-in-time cross-issuer coverage, using only the existing release balance sheets."""

from itertools import groupby

from .research_balance import valid_periods
from .research_profit import ISSUERS
from .research_public import FeedReads, PublicFact, balance_facts, cached_feed, valid_balance


SUBJECT = "营运资金与流动负债覆盖"
METRICS = ("流动资产合计", "流动负债合计", "应收账款净额", "存货", "营运资金", "流动比率", "剔除应收与存货后覆盖倍数")
WIDTH = len(METRICS) * 2
BASIS = "发行人公告 · 期末余额及据此计算的覆盖指标"


def _block(symbol: str, current: PublicFact, prior: PublicFact, values: list[list[float]]) -> list[PublicFact]:
    source = ISSUERS.get("XNAS:" + symbol)
    if (not source or current.source != source or prior.source != source
            or not valid_periods(current.date, prior.date)
            or (current.filed, current.url) != (prior.filed, prior.url)
            or current.filed and current.filed < current.date):
        return []
    metrics = list(METRICS)
    if source == "micron_ir":
        metrics[2] = "应收款项"
    result = []
    for anchor, amounts in zip((current, prior), values, strict=True):
        assets, obligations, receivables, inventory = amounts
        if (any(not 0 <= n <= 10**15 or n % 1_000_000 for n in amounts)
                or not assets or not obligations or receivables + inventory > assets):
            return []
        remaining = assets - receivables - inventory
        calculated = [assets - obligations, round(assets / obligations, 4), round(remaining / obligations, 4)]
        for i, (name, value) in enumerate(zip(metrics, amounts + calculated, strict=True)):
            result.append(PublicFact(label=f"{symbol} · {name}", value=value, unit="USD" if i < 5 else "倍",
                                     date=anchor.date, filed=anchor.filed, source=source, url=anchor.url, basis=BASIS))
    return result


def valid_working_capital(facts: list[PublicFact]) -> bool:
    seen = set()
    for symbol, rows in groupby(facts, key=lambda f: f.label.partition(" · ")[0]):
        block = list(rows)
        if symbol in seen or len(block) != WIDTH:
            return False
        seen.add(symbol)
        amounts = [[f.value for f in block[i:i + 4]] for i in (0, len(METRICS))]
        if _block(symbol, block[0], block[len(METRICS)], amounts) != block:
            return False
    return bool(seen)


def coverage_facts(instrument: str, facts: list[PublicFact]) -> list[PublicFact]:
    if not valid_balance(facts):
        return []
    amounts = [[facts[i + field].value for field in (3, 4, 1, 2)] for i in (0, 12)]
    return _block(instrument.split(":")[-1], facts[0], facts[12], amounts)


def cached_coverage(store, reads: FeedReads) -> tuple[list[PublicFact], list[str], list[str]]:
    facts, missing, retained = [], [], []
    for instrument, source in sorted(ISSUERS.items()):
        feed = cached_feed(store, source, reads=reads)
        block = []
        if feed.batch and feed.fetchedAt and feed.fetchedAt <= reads.now:
            block = coverage_facts(instrument, balance_facts(feed.batch))
        if not block:
            missing.append(instrument)
            continue
        if feed.state != "ok" or (reads.now.date() - block[0].date).days > 120:
            retained.append(instrument)
        facts.extend(block)
    return facts, missing, retained
