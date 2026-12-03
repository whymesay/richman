import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from math import isfinite

import httpx

from .polymarket import SLUG, PredictionDetail
from .polymarket_alerts import estimate_complete_set
from .polymarket_source import PublicPolymarket, UpstreamUnavailable
from .research_analysis import QUOTE_MAX_AGE, key
from .research_models import Change, EvidenceItem, MarketMark, Signal


BINANCE_FUTURES = "https://fapi.binance.com"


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
