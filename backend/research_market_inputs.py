import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from math import isfinite

import httpx

from .demo import DEMO_SOURCE
from .models import Overview
from .polymarket import SLUG, PredictionDetail
from .polymarket_alerts import estimate_complete_set
from .polymarket_source import PublicPolymarket, UpstreamUnavailable
from .research_analysis import QUOTE_MAX_AGE, key
from .research_models import CalculationTrace, Change, Claim, EvidenceItem, MarketMark, Signal
from .research_numbers import numeric_claim


BINANCE_FUTURES = "https://fapi.binance.com"


def btc_window_evidence(
    previous: MarketMark, current: MarketMark, snapshot: Overview | None,
    lookup: Callable[[str, datetime, datetime], tuple[str, float, float] | None] | None,
) -> tuple[list[EvidenceItem], Claim | None]:
    instrument = "CRYPTO:BTC-USD"
    start, end = (
        mark.asOf.astimezone(UTC).replace(second=0, microsecond=0) if mark.asOf is not None else None
        for mark in (previous, current)
    )
    if lookup is not None and start is not None and end is not None and start < end:
        result = lookup(instrument, start, end)
        if result is not None:
            source, first, last = result
            if all(isfinite(price) and price > 0 for price in (first, last)):
                value = (last / first - 1) * 100
                if isfinite(value):
                    endpoints = [
                        EvidenceItem(
                            id=key("btc_minute_close", source, at, price, label), kind="price", source=source,
                            title=f"BTC/USD · {label}分钟收盘价", observedAt=at, eventDate=at.date(),
                            instruments=[instrument], value=price, unit="USD",
                            detail=f"{at:%Y-%m-%d %H:%M} UTC，{source} 现货已收盘的 1 分钟 K 线。",
                        )
                        for label, at, price in (("起点", start, first), ("终点", end, last))
                    ]
                    inputs = [item.id for item in endpoints]
                    aggregate = EvidenceItem(
                        id=key("btc_window_return", previous.evidenceId, current.evidenceId, *inputs),
                        kind="calculation", title="BTC/USD 同窗口收益率", source=source,
                        observedAt=end, eventDate=end.date(), instruments=[instrument], value=value, unit="%",
                        detail=(f"{start:%Y-%m-%d %H:%M} 至 {end:%Y-%m-%d %H:%M} UTC，"
                                f"按 {source} 现货已收盘分钟价 {first:,.2f} → {last:,.2f} USD，变动 {value:+.2f}%。"),
                        calculation=CalculationTrace(formula="(终点收盘价 ÷ 起点收盘价 − 1) × 100",
                                                     inputEvidenceIds=inputs),
                    )
                    claim = numeric_claim(instrument, "btc_window_return", value, [aggregate.id],
                                          start_at=start, end_at=end)
                    return [aggregate, *endpoints], claim

    detail = "缺少同源分钟收盘价，且无可用日线，无法计算同窗口收益率。"
    if snapshot is not None and snapshot.instrument.id == instrument and snapshot.bars:
        if snapshot.marketMeta.source != DEMO_SOURCE:
            detail = f"仅有 {snapshot.marketMeta.source} 日线，无法计算同窗口收益率。"
    missing = EvidenceItem(
        id=key("btc_window_missing", previous.evidenceId, current.evidenceId, detail), kind="price",
        title="BTC/USD 同窗口分钟行情缺失", source="none", observedAt=current.asOf,
        instruments=[instrument], detail=detail,
    )
    return [missing], None


async def complete_set_signal(
    source: PublicPolymarket, detail: PredictionDetail, clock: Callable[[], datetime],
) -> tuple[Signal, EvidenceItem] | None:
    if not detail.marketSlug or not SLUG.fullmatch(detail.marketSlug) or detail.tradingStatus != "open":
        return None
    try:
        async with asyncio.timeout(12):
            market = await source.market_by_slug(detail.marketSlug)
            if market.condition_id != detail.conditionId:
                return None
            estimate = await estimate_complete_set(source, market, clock)
    except (UpstreamUnavailable, TimeoutError):
        return None
    if not estimate:
        return None
    text = (f"按两边各 {estimate['sharesPerOutcome']} 份和卖盘深度估计，"
            f"买入成本 {estimate['askCost']} USD、手续费 {estimate['estimatedFees']} USD，"
            f"净差额 {estimate['estimatedNetProfit']} USD。盘口和结算状态会变化。")
    evidence = EvidenceItem(
        id=key("complete_set", detail.conditionId, estimate["observedAt"], estimate["estimatedNetProfit"]),
        kind="probability", title=detail.question[:200], source="polymarket", observedAt=estimate["observedAt"],
        url=f"/prediction-markets/{detail.conditionId}", value=float(estimate["estimatedNetProfit"]), unit="USD", detail=text,
    )
    signal = Signal(id=key("complete_set_signal", detail.conditionId, estimate["estimatedNetProfit"]), kind="arbitrage",
                    title="双边盘口成本低于结算兑付", detail=text, instruments=[], evidenceIds=[evidence.id])
    return signal, evidence


async def derivatives(now: datetime) -> tuple[list[MarketMark], list[EvidenceItem]]:
    async def read(client: httpx.AsyncClient, symbol: str) -> tuple[list[MarketMark], list[EvidenceItem]]:
        try:
            ticker, interest = await asyncio.gather(
                client.get("/fapi/v1/premiumIndex", params={"symbol": symbol}),
                client.get("/fapi/v1/openInterest", params={"symbol": symbol}),
            )
            premium = ticker.raise_for_status().json()
            interest_data = interest.raise_for_status().json()
            if premium.get("symbol") != symbol or interest_data.get("symbol") != symbol:
                return [], []
            stamp = datetime.fromtimestamp(int(premium["time"]) / 1000, UTC)
            oi_stamp = datetime.fromtimestamp(int(interest_data["time"]) / 1000, UTC)
            if abs(oi_stamp - stamp) > timedelta(minutes=2):
                return [], []
            price, funding, open_interest = float(premium["markPrice"]), float(premium["lastFundingRate"]), float(interest_data["openInterest"])
            if not (all(isfinite(value) for value in (price, funding, open_interest)) and 0 < price < 1e9 and abs(funding) <= 1 and 0 < open_interest < 1e12):
                return [], []
        except (ValueError, OverflowError, TypeError, KeyError, AttributeError, httpx.HTTPError):
            return [], []
        status = "fresh" if all(abs(now - item) <= QUOTE_MAX_AGE for item in (stamp, oi_stamp)) else "stale"
        base = symbol.removesuffix("USDT")
        marks, items = [], []
        for field, title, value, unit, measure, time in (
            ("mark", "永续标记价格", price, "USDT", "percent", stamp),
            ("funding", "最近资金费率", funding * 100, "%", "pp", stamp),
            ("interest", "永续未平仓量", open_interest, base, "percent", oi_stamp),
        ):
            mark_id = f"{symbol}:{field}"
            item = EvidenceItem(id=key("derivative", mark_id, time, value), kind="derivative", title=f"{symbol} {title}",
                                source="binance-futures", observedAt=time, value=value, unit=unit,
                                url=f"https://www.binance.com/en/futures/{symbol}", instruments=[f"CRYPTO:{base}-USDT"])
            items.append(item)
            marks.append(MarketMark(id=mark_id, name=item.title, category="derivative", value=value, unit=unit, move=None,
                                    moveUnit=measure, asOf=time, source=item.source, status=status, evidenceId=item.id))
        return marks, items

    try:
        async with asyncio.timeout(9), httpx.AsyncClient(base_url=BINANCE_FUTURES, timeout=5, trust_env=False) as client:
            groups = await asyncio.gather(*(read(client, symbol) for symbol in ("BTCUSDT", "ETHUSDT")))
    except TimeoutError:
        return [], []
    return [mark for marks, _ in groups for mark in marks], [item for _, items in groups for item in items]


def derivative_signals(marks: list[MarketMark], changes: list[Change]) -> list[Signal]:
    by_id = {item.id: item for item in marks if item.status == "fresh"}
    deltas = {item.id: item for item in changes}
    signals = []
    for base in ("BTC", "ETH"):
        prefix = f"{base}USDT"
        price, interest = deltas.get(f"{prefix}:mark"), deltas.get(f"{prefix}:interest")
        funding = by_id.get(f"{prefix}:funding")
        if price is None or interest is None or funding is None or abs(price.delta) < 1 or abs(interest.delta) < 3:
            continue
        if price.delta * interest.delta > 0 and price.delta * funding.value >= 0:
            continue
        detail = (f"相邻观测间标记价格 {price.delta:+.2f}%，未平仓量 {interest.delta:+.2f}%，"
                  f"最近资金费率 {funding.value:+.4f}%。核对杠杆变化与资金费率结算周期。")
        signals.append(Signal(id=key("derivative_signal", price.evidenceId, interest.evidenceId), kind="derivative",
                              title=f"{prefix} 价格与衍生品指标背离", detail=detail, instruments=[f"CRYPTO:{base}-USDT"],
                              evidenceIds=[price.evidenceId, price.previousEvidenceId, interest.evidenceId, interest.previousEvidenceId, funding.evidenceId]))
    return signals
