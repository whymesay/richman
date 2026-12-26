"""Paired comparisons. The resampling unit is a block of whole signal dates."""

import numpy as np
import pandas as pd

from backend.equity_downside import FACTORS, FrozenModel

SEED = 20261226
REPEATS = 5000
BLOCK = 3
ROUND_TRIP_PCT = .20
BORROW_PCT = 3.0
DIRECTIONS = {"bullish": 1, "neutral": 0, "bearish": -1}


def scored(frame: pd.DataFrame, model: FrozenModel) -> pd.DataFrame:
    if frame.empty:
        raise ValueError("empty_evaluation_panel")
    if frame.signal.min() <= model.trainedThrough.isoformat():
        raise ValueError("training_overlap")
    if not frame.original.isin(DIRECTIONS).all() or frame.duplicated(["cik", "signal"]).any():
        raise ValueError("invalid_evaluation_signal")
    values = [model.predict(v) for v in frame[list(FACTORS)].itertuples(name=None, index=False)]
    return frame.assign(score=[v[0] for v in values], candidate=[v[1] for v in values])


def pct(num: int, den: int) -> float | None:
    return 100 * int(num) / int(den) if den else None


def _mean(values: np.ndarray) -> float | None:
    return float(np.mean(values)) if len(values) else None


def counts(df: pd.DataFrame, key: str) -> dict:
    side = df[key].map(DIRECTIONS).to_numpy(int)
    moves = df.move.to_numpy(float)
    up, down = moves > 0, moves < 0
    long, short, active = side > 0, side < 0, side != 0
    win = side * moves > 0
    days = df.signal.to_numpy()
    other = (df.move < 0).groupby(df.signal).transform("mean").to_numpy()
    return {
        "calls": int(active.sum()), "hits": int(win.sum()), "rises": int(up[active].sum()),
        "bull": int(long.sum()), "bullHits": int(up[long].sum()), "bear": int(short.sum()),
        "bearHits": int(down[short].sum()), "bearDays": int(np.unique(days[short]).size),
        "bearIssuers": int(df.cik[short].nunique()), "bearRise": int(up[short].sum()),
        "bearRelativeHits": int((moves[short] < df.spyMove.to_numpy()[short]).sum()),
        "bearMeanPct": _mean(moves[short]),
        "bearMarketDownPct": _mean(100 * other[short]),
        "bearMedianPct": float(np.median(moves[short])) if short.any() else None,
        "worstBearRisePct": float(max(moves[short])) if short.any() else None,
        "accuracyPct": pct(win.sum(), active.sum()), "matchedLongPct": pct(up[active].sum(), active.sum()),
        "leadPp": pct(win.sum() - up[active].sum(), active.sum()),
        "coveragePct": pct(active.sum(), len(df)), "bearPrecisionPct": pct(down[short].sum(), short.sum()),
        "bearRecallPct": pct(down[short].sum(), down.sum()),
        "filledHits": int((win | (~active & up)).sum()),
        "filledPct": pct((win | (~active & up)).sum(), len(df)),
    }


def compare(df: pd.DataFrame) -> dict:
    if df.empty or not np.isfinite(df.move).all():
        raise ValueError("no_complete_outcomes")
    up, down = int((df.move > 0).sum()), int((df.move < 0).sum())
    output = {
        "eligible": len(df), "days": int(df.signal.nunique()), "issuers": int(df.cik.nunique()),
        "up": up, "down": down, "flat": len(df) - up - down, "baseDownPct": pct(down, len(df)),
        "original": counts(df, "original"), "candidate": counts(df, "candidate"),
    }
    # Split changes in bearish predictions so that an improvement caused by
    # dropping difficult cases is distinguishable from newly identified falls.
    old, new = df.original == "bearish", df.candidate == "bearish"
    output["switches"] = {
        name: {"calls": int(mask.sum()), "hits": int((df.move[mask] < 0).sum())}
        for name, mask in (("kept", old & new), ("removed", old & ~new), ("added", ~old & new))
    }
    return output


def daily(df: pd.DataFrame, trading_days: list[str] | None = None) -> pd.DataFrame:
    """Keep abstaining dates at zero. Fixed gross exposure, equal allocations, no future selection."""
    if df.empty or df.horizon.nunique() != 1:
        raise ValueError("expected_one_horizon")
    if df.groupby("signal")[["entry", "exit", "spyMove", "spyDividendPct"]].nunique().gt(1).any().any():
        raise ValueError("unaligned_benchmark")
    times = pd.to_datetime(df.exit) - pd.to_datetime(df.entry)
    if (times.dt.days < 0).any() or (df.entry <= df.signal).any():
        raise ValueError("invalid_trading_window")
    borrow = times.dt.days.to_numpy() * BORROW_PCT / 365
    total = df.move.to_numpy() + df.dividendPct.to_numpy()
    out = pd.DataFrame({
        "signal": df.signal.to_numpy(), "n": 1, "up": (df.move > 0).to_numpy(int),
        "spy": (df.spyMove + df.spyDividendPct).to_numpy() - ROUND_TRIP_PCT,
        "universe": total - ROUND_TRIP_PCT,
    })
    for key in ("candidate", "original"):
        side = df[key].map(DIRECTIONS).to_numpy(int)
        gain = side * total - ROUND_TRIP_PCT - (side < 0) * borrow
        short = side < 0
        out[key + "N"] = (side != 0).astype(int)
        out[key + "Bear"] = short.astype(int)
        out[key + "Win"] = (short & (df.move.to_numpy() < 0)).astype(int)
        # Only a short changes the hit count versus being long the same stocks.
        out[key + "Net"] = -np.sign(df.move.to_numpy()) * short
        out[key] = np.where(side, gain, 0)
        out[key + "Long"] = np.where(side, total - ROUND_TRIP_PCT, 0)
    grouped = out.groupby("signal", sort=True).sum()
    for key in ("spy", "universe"):
        grouped[key] /= grouped.n
    for key in ("candidate", "original"):
        n = grouped[key + "N"].clip(lower=1)
        grouped[key] /= n
        grouped[key + "Long"] /= n
    if trading_days is not None and list(grouped.index) != trading_days:
        raise ValueError("missing_portfolio_date")
    return grouped


def _compound(values: np.ndarray) -> dict:
    nav = np.r_[1.0, np.cumprod(1 + values / 100)]
    if np.min(nav) <= 0:
        raise ValueError("portfolio_insolvent")
    return {
        "netPct": float((nav[-1] - 1) * 100),
        "drawdownPct": float(100 * (nav / np.maximum.accumulate(nav) - 1).min()),
        "meanPct": float(values.mean()),
    }


def portfolio(df: pd.DataFrame, days: pd.DataFrame, spy: pd.DataFrame) -> dict:
    start, stop = df.entry.min(), df.exit.max()
    tape = spy.loc[start:stop]
    if tape.empty or tape.index[0] != start or tape.index[-1] != stop:
        raise ValueError("missing_passive_spy")
    start_price = tape.open.iloc[0]
    # Hold one split-adjusted share plus distributions in cash. No assumed reinvestment.
    hold = (tape.close + tape.dividend.cumsum() - tape.dividend.iloc[0]) / start_price
    net = 100 * (hold - 1) - ROUND_TRIP_PCT
    result = {key: _compound(days[key].to_numpy()) for key in
              ("candidate", "original", "candidateLong", "universe", "spy")}
    result.update(first=start, last=stop, buyHoldPct=float(net.iloc[-1]))
    return result


def bootstrap(days: pd.DataFrame, block: int = BLOCK) -> dict:
    """Circular, paired moving-block interval. Denominator-free resamples are not successes."""
    n = len(days)
    if n < 2 * block or block < 1:
        raise ValueError("too_few_date_blocks")
    rng = np.random.default_rng(SEED)
    starts = rng.integers(0, n, size=(REPEATS, (n + block - 1) // block))
    selected = ((starts[:, :, None] + np.arange(block)) % n).reshape(REPEATS, -1)[:, :n]

    def summed(key: str) -> np.ndarray:
        x = days[key].to_numpy(float)
        return np.r_[x.sum(), x[selected].sum(axis=1)]

    def ratio(num: np.ndarray, den: np.ndarray) -> np.ndarray:
        return np.divide(100 * num, den, out=np.full_like(num, np.nan), where=den > 0)

    def interval(x: np.ndarray) -> dict:
        sample = x[1:][np.isfinite(x[1:])]
        valid = len(sample) >= .975 * REPEATS and np.isfinite(x[0])
        low, high = np.quantile(sample, [.025, .975]).tolist() if valid else (None, None)
        return {"point": float(x[0]) if np.isfinite(x[0]) else None, "low": low, "high": high, "valid": len(sample)}

    new = ratio(summed("candidateWin"), summed("candidateBear"))
    old = ratio(summed("originalWin"), summed("originalBear"))
    gain = summed("candidateNet")
    return {
        "lead": interval(ratio(gain, summed("candidateN"))),
        "bearVsHalf": interval(new - 50), "bearVsOld": interval(new - old),
        "allVsOld": interval(ratio(gain - summed("originalNet"), summed("n"))),
        "returnVsLong": interval((summed("candidate") - summed("candidateLong")) / n),
        "returnVsSpy": interval((summed("candidate") - summed("spy")) / n),
        "returnVsOld": interval((summed("candidate") - summed("original")) / n),
    }
