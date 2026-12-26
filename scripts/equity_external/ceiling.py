"""How much can one invalid short possibly contribute? A bound, without imputing a price."""

from datetime import date
from math import fsum, isfinite


def short_ceiling(rows: list[dict], other_dates: dict) -> dict:
    """Keep all forecasts, dividends and costs. Only one short's gross outcome is free."""
    gaps = [r for r in rows if r["status"] != "complete"]
    if len(gaps) != 1 or gaps[0]["fixed"] != "bearish" or gaps[0]["status"] != "missing":
        raise ValueError("requires_single_unpriced_fixed_short")
    gap = gaps[0]
    day = gap["signal"]
    group = [r for r in rows if r["signal"] == day]
    if (len({r["cik"] for r in group}) != len(group)
            or len({(r["entry"], r["exit"]) for r in group}) != 1):
        raise ValueError("inconsistent_gap_day")
    age = (date.fromisoformat(gap["exit"]) - date.fromisoformat(gap["entry"])).days
    if age <= 0 or gap["entry"] <= day:
        raise ValueError("invalid_holding_period")
    costs = .2 + 3 * age / 365
    known = []
    for r in group:
        if r is gap or r["fixed"] == "neutral":
            continue
        move, cash = float(r["move"]), float(r["dividendPct"])
        if not isfinite(move + cash) or move < -100 or cash < 0 or r["fixed"] not in ("bearish", "bullish"):
            raise ValueError("invalid_known_payoff")
        known.append(-move - cash - costs if r["fixed"] == "bearish" else move + cash - .2)
    n = len(known) + 1
    total = fsum(known) - costs
    growth = 1 + other_dates["fixed"] / 100
    if not (isfinite(growth) and growth > 0):
        raise ValueError("invalid_wealth")
    sleeve = (total + 100) / n
    limit = 100 * (growth * (1 + sleeve / 100) - 1)
    comparisons = {}
    for fund in ("spy", "ijr", "iwm"):
        returns = {float(r[fund+"Move"]) + float(r[fund+"DividendPct"]) - .2 for r in group}
        if len(returns) != 1:
            raise ValueError("inconsistent_fund")
        gain = (1 + other_dates[fund] / 100) * (1 + returns.pop() / 100)
        if not (isfinite(gain) and gain > 0):
            raise ValueError("invalid_fund")
        comparisons[fund] = {"netPct": 100*(gain-1), "grossRequiredPct": 100*n*(gain/growth-1)-total}
    return {"signal": day, "symbol": gap["symbol"], "missingDays": gap["missingDays"], "names": n,
            "maxPeriodPct": sleeve, "maxNetPct": limit, "costPct": costs, "funds": comparisons}
