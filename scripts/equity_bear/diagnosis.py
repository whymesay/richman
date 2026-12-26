"""Failure accounting on the earlier, already seen cohorts. Future conditions are never predictors."""

import argparse
from math import ceil, isclose, tanh
from pathlib import Path

import pandas as pd

from scripts.equity_oos.evaluate import read_panel
from scripts.equity_oos.metrics import BORROW_PCT, ROUND_TRIP_PCT, pct
from scripts.equity_oos.panel import digest, write_json
from scripts.equity_oos.score_quality import INPUTS


def mean(x: pd.Series) -> float | None:
    return float(x.mean()) if len(x) else None


def context(df: pd.DataFrame, frame: pd.DataFrame) -> dict:
    """Decompose hit rate additively, accounting for when and where short signals cluster."""
    peers = ["signal", "group"] if "group" in df else ["signal"]
    rates = df.move.lt(0).groupby([df[k] for k in peers]).transform("mean")
    base = 100 * df.move.lt(0).mean()
    same = 100 * rates.loc[frame.index].mean()
    hits = 100 * frame.move.lt(0).mean()
    heavy = frame.net.nsmallest(ceil(len(frame) * .1))
    losses = -frame.net.clip(upper=0).sum()
    return {
        "basePct": float(base), "matchedPct": float(same),
        "mixPp": float(same - base), "selectionPp": float(hits - same),
        "worstDecile": len(heavy),
        "lossSharePct": float(-100 * heavy.clip(upper=0).sum()/losses) if losses > 0 else None,
    }


def shorts(df: pd.DataFrame, key: str) -> dict:
    frame = df[df[key] == "bearish"].copy()
    if frame.empty:
        return {"n": 0}
    if (frame.duplicated(["signal", "cik"]).any() or not frame.exit.gt(frame.entry).all()
            or not df.index.is_unique or df[["move", "dividendPct", "spyMove"]].isna().any().any()):
        raise ValueError("invalid_short_data")
    borrow = (pd.to_datetime(frame.exit) - pd.to_datetime(frame.entry)).dt.days * BORROW_PCT / 365
    frame["net"] = -frame.move - frame.dividendPct - ROUND_TRIP_PCT - borrow
    down = frame.move < 0
    miss = ~down
    up_market = frame.spyMove > 0
    lag = frame.move < frame.spyMove
    hit_gain = mean(frame.net[down])
    miss_gain = mean(frame.net[miss])
    # Arithmetic decomposition of the average short P&L, without a hypothetical hedge or reinvestment.
    bridge = {"relative": mean(frame.spyMove - frame.move), "market": -mean(frame.spyMove),
              "distributions": -mean(frame.dividendPct), "fees": -ROUND_TRIP_PCT, "borrow": -mean(borrow)}
    if not isclose(sum(bridge.values()), frame.net.mean(), abs_tol=1e-9):
        raise ValueError("short_net_attribution")
    groups = {}
    for label, mask in (
        ("spyUp", up_market), ("spyOther", ~up_market), ("spyDown", frame.spyMove < 0),
        ("weakBusiness", frame.operations == "bearish"), ("otherBusiness", frame.operations != "bearish"),
        ("expensive", frame.valuation == "bearish"), ("notExpensive", frame.valuation != "bearish"),
        ("negativeGrowth", frame.growth < 0), ("positiveGrowth", frame.growth >= 0),
        ("sharpDrop", frame.relative5.lt(tanh(-.05 / .06)) if "relative5" in frame else frame.reversal.lt(-.05)),
    ):
        group = frame[mask]
        groups[label] = {"n": len(group), "down": int((group.move < 0).sum()),
                         "meanPct": mean(group.net), "dates": int(group.signal.nunique())}
    dates = df.assign(active=df[key] != "neutral", short=df[key] == "bearish").groupby("signal")[["active", "short"]].sum()
    weight = dates.short / dates.active.clip(lower=1)
    cases = frame.sort_values(["net", "signal", "symbol"]).head(6)
    return {
        "n": len(frame), "days": int(frame.signal.nunique()), "hits": int(down.sum()),
        "miss": int(miss.sum()), "missInRally": int((miss & up_market).sum()),
        "missButLag": int((miss & lag).sum()), "lag": int(lag.sum()),
        "profit": int((frame.net > 0).sum()), "hitButLoss": int((down & (frame.net <= 0)).sum()),
        "meanPct": mean(frame.net), "medianPct": float(frame.net.median()),
        "whenRightPct": hit_gain, "whenWrongPct": miss_gain,
        "breakevenPct": -100 * miss_gain / (hit_gain - miss_gain)
        if hit_gain is not None and miss_gain is not None and hit_gain > 0 > miss_gain else None,
        "signalShare": pct(len(frame), dates.active.sum()), "averageWeight": 100 * mean(weight),
        "allShort": int(weight.eq(1).sum()), "shareOver10": pct((frame.net <= -10).sum(), len(frame)),
        "bridge": bridge, "groups": groups, "context": context(df, frame),
        "worst": cases[["symbol", "signal", "move", "spyMove", "net"]].to_dict(orient="records"),
    }


def legacy(root: Path, destination: Path):
    audit = {}
    for name, path, candidate in (("large", "evaluation/windows.csv.gz", "candidate"),
                                  ("mid", "transfer/predictions.csv.gz", "fixed")):
        if digest(root / path) != INPUTS[path]:
            raise ValueError("prior_results_changed")
        data = read_panel(root / path)
        panel = data[data.horizon == 20]
        audit[name] = {tag: shorts(panel, key) for tag, key in (("original", "original"), ("v2", candidate))}
    write_json(destination, audit)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prior", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    legacy(args.prior, args.output)
