"""Diluted EPS bridge. Reconcile reported precision before attributing the change."""

from datetime import date
from fractions import Fraction
from itertools import groupby

from .research_profit import ISSUERS
from .research_public import FeedReads, PublicBatch, PublicFact, cached_feed
from .research_share_rows import ShareRow


SUBJECT = "单季稀释每股收益分解"
METRICS = ("净利润", "基本加权平均股数", "稀释加权平均股数", "基本每股收益", "稀释每股收益")
EFFECTS = ("净利润影响", "稀释股数影响", "剩余差额", "稀释每股收益同比增减")
WIDTH = 2 * len(METRICS) + len(EFFECTS)
PER_SHARE = "美元/股"
QUARTER = "单季 · GAAP · 公告列示"
BRIDGE = "单季同比 · 两日均为季末 · 先变利润再变股数"


def _compatible(profit: int, row: ShareRow, scale: int) -> bool:
    # Intersect both independently implied income intervals with reported net income.
    # Units of 1/400 USD keep the half-cent and half-share-step boundaries exact.
    low, high = (profit - 500_000) * 400, (profit + 500_000) * 400
    for shares, cents in ((row.basicShares, row.basicCents), (row.dilutedShares, row.dilutedCents)):
        if not 0 < shares < 10**13 or shares % scale or not 0 < cents < 10**8:
            return False
        low = max(low, (2 * cents - 1) * (2 * shares - scale))
        high = min(high, (2 * cents + 1) * (2 * shares + scale))
    return low < high


def _block(symbol: str, nets: list[PublicFact], rows: tuple[ShareRow, ShareRow]) -> list[PublicFact]:
    current, prior = nets
    source = ISSUERS.get("XNAS:" + symbol)
    if (not source or current.source != source or prior.source != source
            or not 350 <= (current.date - prior.date).days <= 380
            or (current.filed, current.url) != (prior.filed, prior.url)
            or current.filed and current.filed < current.date):
        return []
    scale = 1_000 if source == "apple_ir" else 1_000_000
    prefix = symbol + " · "
    facts = []
    for net, row in zip(nets, rows):
        if not 0 < net.value < 10**15 or net.value % 1_000_000:
            return []
        profit = int(net.value)
        if (row.basicShares > row.dilutedShares or row.basicCents < row.dilutedCents
                or not _compatible(profit, row, scale)):
            return []
        amounts = (profit, row.basicShares, row.dilutedShares, row.basicCents / 100, row.dilutedCents / 100)
        for metric, value, unit in zip(METRICS, amounts, ("USD", "股", "股", PER_SHARE, PER_SHARE)):
            facts.append(PublicFact(label=prefix + metric, value=value, unit=unit, date=net.date,
                                    filed=net.filed, source=source, url=net.url, basis=QUARTER))
    new, old = rows
    # Work in ten-thousandths of a dollar so displayed effects sum to the reported change.
    earnings = round(Fraction(int(current.value - prior.value) * 10000, old.dilutedShares))
    denominator = round(Fraction(int(current.value) * 10000 * (old.dilutedShares - new.dilutedShares),
                                 old.dilutedShares * new.dilutedShares))
    total = 100 * (new.dilutedCents - old.dilutedCents)
    for metric, value in zip(EFFECTS, (earnings, denominator, total - earnings - denominator, total)):
        facts.append(PublicFact(label=prefix + metric, value=value / 10000, unit=PER_SHARE, start=prior.date,
                                date=current.date, filed=current.filed, source=source, url=current.url, basis=BRIDGE))
    return facts


def eps_facts(instrument: str, batch: PublicBatch, cutoff: date) -> list[PublicFact]:
    if instrument not in ISSUERS or not batch.shares or not batch.sharesChecked:
        return []
    nets = [f for f in batch.facts if f.label == "净利润" and "单季" in f.basis and "非 GAAP" not in f.basis]
    if (len(nets) != 2 or nets[0].date != max(f.date for f in batch.facts) or nets[0].basis != nets[1].basis
            or any(f.unit != "USD" or f.date > cutoff or (f.filed and f.filed > cutoff)
                   or (f.start and not 75 <= (f.date - f.start).days + 1 <= 105) for f in nets)):
        return []
    return _block(instrument.split(":")[1], nets, batch.shares)


def valid_eps(facts: list[PublicFact]) -> bool:
    seen = set()
    for symbol, items in groupby(facts, key=lambda f: f.label.partition(" · ")[0]):
        block = list(items)
        if symbol in seen or len(block) != WIDTH:
            return False
        seen.add(symbol)
        rows = []
        for offset in (0, len(METRICS)):
            basic, diluted, eps, dep = (f.value for f in block[offset + 1:offset + 5])
            if not (0 < eps < 10**6 and 0 < dep < 10**6 and 1 <= basic <= diluted < 10**13
                    and min(eps, dep) >= .01):
                return False
            rows.append(ShareRow(basicCents=round(eps * 100), dilutedCents=round(dep * 100),
                                 basicShares=int(basic), dilutedShares=int(diluted)))
        if _block(symbol, [block[0], block[len(METRICS)]], (rows[0], rows[1])) != block:
            return False
    return bool(seen)


def cached_eps(store, reads: FeedReads) -> tuple[list[PublicFact], list[str], list[str]]:
    facts, missing, retained = [], [], []
    for instrument, source in sorted(ISSUERS.items()):
        feed = cached_feed(store, source, reads=reads)
        block = []
        if feed.batch and feed.fetchedAt and feed.fetchedAt <= reads.now:
            block = eps_facts(instrument, feed.batch, reads.now.date())
        if not block:
            missing.append(instrument)
            continue
        if feed.state != "ok" or (reads.now.date() - block[0].date).days > 120:
            retained.append(instrument)
        facts.extend(block)
    return facts, missing, retained
