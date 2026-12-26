"""Supplementary ETF comparison. IJH does not affect ranks, model fitting or the registered tests."""

import argparse
import csv
import json
from pathlib import Path

import pandas as pd

from backend.equity_experiment import MODEL_SHA

from .evaluate import read_panel
from .metrics import bootstrap, daily, portfolio
from .panel import DAYS, digest, read_prices
from .publish import write_asset
from .transfer import GRID


def etf_prices(path: Path) -> pd.DataFrame:
    meta = json.loads(path.with_suffix(".meta").read_text())
    if meta["symbol"] != "IJH" or meta["instrumentType"] != "ETF" or meta["currency"] != "USD":
        raise ValueError("unexpected_benchmark")
    with path.open(encoding="utf-8-sig") as stream:
        if any(float(row["Capital Gains"]) for row in csv.DictReader(stream)):
            raise ValueError("unexpected_capital_gains")
    series, dividends, invalid = read_prices(path, "IJH")
    if invalid or series is None or tuple(b.sessionDate for b in series.bars) != DAYS:
        raise ValueError("incomplete_ijh")
    return pd.DataFrame([{"date": str(b.sessionDate), "open": b.open, "close": b.close,
                          "dividend": dividends[b.sessionDate]} for b in series.bars]).set_index("date")


def compare_etf(frame: pd.DataFrame, tape: pd.DataFrame, scheduled: list[str]) -> dict:
    """Use exactly the stock entry and exit dates. A holder at the ex-date open gets no dividend."""
    if (not tape.index.is_unique or not tape.index.is_monotonic_increasing or
            not (frame.entry.isin(tape.index) & frame.exit.isin(tape.index)).all()):
        raise ValueError("missing_etf_dates")
    cumulative = tape.dividend.cumsum()
    opening = frame.entry.map(tape.open)
    trial = frame.assign(
        spyMove=100 * (frame.exit.map(tape.close) / opening - 1),
        spyDividendPct=100 * (frame.exit.map(cumulative) - frame.entry.map(cumulative)) / opening,
    )
    result = {}
    for name in ("fixed", "ranked"):
        labeled = trial.assign(candidate=trial[name])
        days = daily(labeled, scheduled)
        totals = portfolio(labeled, days, tape)
        result.update(sameWindows=totals["spy"], passivePct=totals["buyHoldPct"],
                      first=totals["first"], last=totals["last"])
        result[name] = bootstrap(days)["returnVsSpy"]
    return result


def run(path: Path, results: Path, destination: Path) -> None:
    report = json.loads((results / "transfer.json").read_text())
    tape = etf_prices(path)
    rows = read_panel(results / "predictions.csv.gz")
    frame = rows.loc[rows.exit != ""].copy()
    for col in ("move", "dividendPct"):
        frame[col] = pd.to_numeric(frame[col])
    stats = compare_etf(frame, tape, [str(DAYS[i]) for i in GRID])
    if (report["modelSha"] != MODEL_SHA or len(frame) != report["fixed"]["full"]["eligible"]
            or any(report["fixed"]["portfolio"][k] != stats[k] for k in ("first", "last"))):
        raise ValueError("unexpected_comparison")
    stats.update(dataSha=digest(path), sampleSha=report["sampleSha"])
    write_asset(destination, stats)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ijh", type=Path)
    parser.add_argument("results", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    run(args.ijh, args.results, args.destination)


if __name__ == "__main__":
    main()
