"""Offline check for the sealed 2026-12-24 snapshot. No refit, live request or automatic submission."""

import argparse
import csv
import json
from datetime import UTC, date, datetime
from math import isclose, prod
from pathlib import Path

from backend.equity_experiment import MODEL_SHA
from backend.equity_history import EquityHistory, HistoryBar, sessions
from backend.market import current_price_session

from .evaluate import read_panel
from .metrics import compare
from .panel import THROUGH, digest, write_json

SNAPSHOT_SHA = "1c1b014b88e379e94913be6b74a46ef4f2d6d492d3ab749120b6d0a06326830b"
SPY_AT_SIGNAL = 740.22998046875
CALENDAR = sessions(THROUGH.year + 1)
INDEX = CALENDAR.index(THROUGH)
WINDOW = CALENDAR[INDEX:INDEX + 21]


def check_prices(path: Path, symbol: str, anchor: float, now: datetime) -> tuple[str, float | None]:
    """Use one complete split-adjusted series. A changed anchor prevents silent relabeling."""
    if not path.is_file():
        return "missing", None
    try:
        bars = []
        with path.open(encoding="utf-8-sig") as stream:
            for row in csv.DictReader(stream):
                day = date.fromisoformat(row["Date"][:10])
                if day < THROUGH:
                    continue
                bars.append(HistoryBar(sessionDate=day, open=row["Open"], high=row["High"], low=row["Low"],
                                       close=row["Close"], volume=row["Volume"], split=row["Stock Splits"]))
        if not bars:
            return "missing", None
        history = EquityHistory(instrumentId=symbol, source="yfinance", fetchedAt=now, bars=bars)
    except (ValueError, KeyError, csv.Error, TypeError):
        return "invalid", None
    dates = sessions(history.through.year)
    expected = dates[dates.index(THROUGH):dates.index(history.through) + 1]
    if ([b.sessionDate for b in bars] != list(expected) or history.through < WINDOW[-1]
            or not all(bar.volume for bar in bars[:len(WINDOW)])):
        return "missing", None
    split = prod(bar.split for bar in bars[1:] if bar.split)
    if not isclose(bars[0].close * split, anchor, rel_tol=1e-6):
        return "revised", None
    return "complete", (bars[20].close / bars[1].open - 1) * 100


def frozen_rows(snapshot: Path):
    if digest(snapshot) != SNAPSHOT_SHA:
        raise ValueError("snapshot_changed")
    frame = read_panel(snapshot)
    if (frame.cik.duplicated().any() or frame.symbol.duplicated().any() or not frame.signal.eq(str(THROUGH)).all()
            or not frame.symbol.str.fullmatch("[A-Z][A-Z.]{0,9}").all()):
        raise ValueError("invalid_snapshot")
    return frame


def assess(snapshot: Path, market: Path, destination: Path, now: datetime) -> None:
    frame = frozen_rows(snapshot)
    as_of = current_price_session("equity", now, completed_equity=True)
    ready = as_of >= WINDOW[-1]
    base, benchmark = (check_prices(market / "SPY.csv", "SPY", SPY_AT_SIGNAL, now)
                       if ready else ("waiting", None))
    data = []
    for row in frame.itertuples(index=False):
        state, change = (check_prices(market / (row.symbol + ".csv"), row.symbol, row.price, now)
                         if ready else ("waiting", None))
        data.append((state, change))
    frame["status"] = [d[0] for d in data]
    frame["move"] = [d[1] for d in data]
    frame["spyMove"] = benchmark
    complete = frame[frame.status == "complete"]
    summary = {
        "signal": str(THROUGH), "entry": str(WINDOW[1]), "end": str(WINDOW[-1]), "asOf": str(as_of),
        "snapshotSha": SNAPSHOT_SHA, "modelSha": MODEL_SHA, "n": len(frame),
        "benchmarkStatus": base, "benchmarkPct": benchmark, "coverage": frame.status.value_counts().to_dict(),
        "original": frame.original.value_counts().to_dict(), "candidate": frame.candidate.value_counts().to_dict(),
        "observed": compare(complete) if benchmark is not None and not complete.empty else None,
    }
    destination.mkdir(exist_ok=False, parents=True, mode=0o700)
    write_json(destination / "forward.json", summary)
    frame[["symbol", "cik", "signal", "original", "candidate", "score", "status", "move", "spyMove"]].to_csv(
        destination / "forward.csv", index=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("frozen_snapshot", type=Path, help="evaluation/current.csv.gz")
    parser.add_argument("market", type=Path, help="One Yahoo daily CSV per stock plus SPY.csv")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    assess(args.frozen_snapshot, args.market, args.output, datetime.now(UTC))
    print(json.loads((args.output / "forward.json").read_text())["coverage"])


if __name__ == "__main__":
    main()
