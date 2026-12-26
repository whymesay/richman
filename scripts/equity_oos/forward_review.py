"""One-shot review of the sealed 247 forecasts. No scheduler, database access, refit or order placement."""

import argparse
import csv
import json
import time
from datetime import UTC, date, datetime, timedelta
from math import fsum, isfinite
from pathlib import Path

from backend.market import current_price_session

from .evaluate import read_panel
from .forward_check import SPY_AT_SIGNAL, WINDOW, assess, check_prices, frozen_rows
from .metrics import BORROW_PCT, ROUND_TRIP_PCT, compare, daily
from .panel import THROUGH, digest, write_json


def fetch(symbol: str, last: date, target: Path) -> None:
    """Use the same raw daily and split convention as the archived input files."""
    import yfinance

    vendor_symbol = symbol.replace(".", "-")
    ticker = yfinance.Ticker(vendor_symbol)
    series = ticker.history(start=THROUGH.isoformat(), end=(last + timedelta(days=1)).isoformat(),
                            interval="1d", auto_adjust=False, actions=True, timeout=18)
    meta = ticker.history_metadata
    kind = "ETF" if symbol == "SPY" else "EQUITY"
    if (series.empty or meta.get("instrumentType") != kind or meta.get("symbol") != vendor_symbol
            or meta.get("exchangeTimezoneName") != "America/New_York" or meta.get("currency") != "USD"):
        raise ValueError("wrong_market_identity")
    columns = ["Open", "High", "Low", "Close", "Volume", "Dividends", "Stock Splits"]
    if not set(columns).issubset(series.columns) or series[columns].isna().any().any():
        raise ValueError("incomplete_market_fields")
    temporary = target.with_suffix(".partial")
    series[columns].to_csv(temporary, index_label="Date", mode="x")
    temporary.rename(target)


def dividend_pct(path: Path) -> float | None:
    """Only called on a validated price tape. Entry at the ex-date open earns no dividend."""
    cash = {}
    opening = None
    try:
        with path.open(encoding="utf-8-sig", newline="") as stream:
            for row in csv.DictReader(stream):
                day = date.fromisoformat(row["Date"][:10])
                if day == WINDOW[1]:
                    opening = float(row["Open"])
                if WINDOW[1] < day <= WINDOW[-1]:
                    value = float(row["Dividends"])
                    if not isfinite(value) or value < 0 or day in cash:
                        return None
                    cash[day] = value
    except (OSError, ValueError, KeyError, csv.Error, TypeError):
        return None
    if not opening or not isfinite(opening) or opening < 0 or sorted(cash) != list(WINDOW[2:]):
        return None
    return 100 * fsum(cash.values()) / opening


def collect(frame, folder: Path, last: date, now: datetime) -> dict:
    """Request only public symbols from the pinned snapshot. Never make up a missed ticker or splice tapes."""
    folder.mkdir(mode=0o700)
    errors = {}
    issuers = [("SPY", SPY_AT_SIGNAL), *zip(frame.symbol, frame.price, strict=True)]
    consecutive = 0
    for pos, (symbol, anchor) in enumerate(issuers):
        if pos:
            time.sleep(1)
        path = folder / (symbol + ".csv")
        if pos and pos % 25 == 0:
            print(f"已检查 {pos} / {len(issuers)} 条日线", flush=True)
        try:
            fetch(symbol, last, path)
        except Exception as exc:
            # Provider exceptions can contain URLs. Keep only the exception class.
            errors[symbol] = type(exc).__name__
            consecutive += 1
            if (not pos or consecutive >= 5 or "ratelimit" in type(exc).__name__.lower()
                    or "429" in str(exc)):
                break
            continue
        state, _ = check_prices(path, symbol, anchor, now)
        if state != "complete" or dividend_pct(path) is None:
            errors[symbol] = state if state != "complete" else "dividends"
            consecutive += 1
            if not pos or consecutive >= 5:
                break
        else:
            consecutive = 0
    return errors


def results(frame, market: Path, observed: dict) -> dict:
    """Withhold full-book numbers if any name, distribution or SPY is missing."""
    if observed["benchmarkStatus"] != "complete" or observed["coverage"] != {"complete": len(frame)}:
        return {"state": "incomplete", "portfolioPct": None}
    cash = {s: dividend_pct(market / (s + ".csv")) for s in ["SPY", *frame.symbol]}
    missing = [s for s, value in cash.items() if value is None]
    if missing:
        return {"state": "missingDividends", "unknownCash": missing, "portfolioPct": None}
    settled = frame.assign(
        entry=str(WINDOW[1]), exit=str(WINDOW[-1]), horizon=20, move=frame.move.astype(float),
        spyMove=float(observed["benchmarkPct"]), dividendPct=frame.symbol.map(cash), spyDividendPct=cash["SPY"],
    )
    pnl = daily(settled, [str(THROUGH)]).iloc[0]
    conflicts = settled[(settled.original == "bearish") & (settled.candidate == "bullish")]
    keys = ("original", "originalLong", "candidate", "candidateLong", "universe", "spy")
    return {"state": "complete", "portfolioPct": {key: float(pnl[key]) for key in keys},
            "accuracy": compare(settled), "conflicts": compare(conflicts) if not conflicts.empty else None}


def markdown(review: dict) -> str:
    title = f"# {THROUGH} 收盘判断的前瞻核对"
    lines = [title, "", f"从 {WINDOW[1]} 开盘到 {WINDOW[-1]} 收盘，共 20 个交易日。",
             f"完整股价 {review['coverage'].get('complete', 0)} / {review['n']}，"
             f"SPY 股价{'完整' if review['benchmarkStatus'] == 'complete' else '缺失或需复查'}。", ""]
    if review["state"] != "complete":
        lines += ["**数据未齐，暂不报告整体回报。** 核对 review.json 中的缺失和修订记录。"
                  "没有用剩余股票补仓。方向明细见 detail/forward.csv。"]
    else:
        lines += ["| 方法 | 方向命中 | 看空命中 | 组合净回报 | 同股全多 |",
                  "| --- | ---: | ---: | ---: | ---: |"]
        p = review["portfolioPct"]
        for key, label in (("original", "原规则"), ("candidate", "冻结实验")):
            x = review["accuracy"][key]
            hits = f"{x['hits']} / {x['calls']}" if x["calls"] else "无方向"
            bears = f"{x['bearHits']} / {x['bear']}" if x["bear"] else "无看空"
            lines.append(f"| {label} | {hits} | {bears} | {p[key]:+.2f}% | {p[key + 'Long']:+.2f}% |")
        lines += ["", f"全体等权净回报 {p['universe']:+.2f}%，SPY 同窗净回报 {p['spy']:+.2f}%。"]
        if review["conflicts"]:
            c = review["conflicts"]
            lines += ["", f"原规则看空、实验看多的 {c['eligible']} 只中，"
                      f"{c['down']} 只下跌，{c['up']} 只上涨，{c['flat']} 只平盘。"]
        lines += ["", "按方向等权，计入现金股息，单边费用 10 基点，年化借券费 3%。平盘不计命中。"]
    lines += ["", "本批只有一个判断日，无法据此认定存在稳定超额收益。"]
    if review["candidateBears"] == 0:
        lines.append("实验模型未发出看空，本批数据无法验证它识别下跌的能力。")
    lines += ["", f"原始判断 SHA-256 为 `{review['snapshotSha']}`。", ""]
    return "\n".join(lines)


def run(snapshot: Path, destination: Path, now: datetime, *, market: Path | None = None,
        download: bool = False) -> dict:
    if download == (market is not None):
        raise ValueError("select_exactly_one_source")
    frame = frozen_rows(snapshot)
    last = current_price_session("equity", now, completed_equity=True)
    if last < WINDOW[-1]:
        return {"state": "waiting", "n": len(frame), "asOf": str(last), "end": str(WINDOW[-1])}
    if market is not None and not market.is_dir():
        raise ValueError("missing_market_folder")
    destination.mkdir(parents=True, mode=0o700, exist_ok=False)
    errors = {}
    if download:
        market = destination / "market"
        errors = collect(frame, market, last, now)
    if market is None:
        raise ValueError("missing_market_folder")
    tapes = {symbol: market / (symbol + ".csv") for symbol in ["SPY", *frame.symbol]}
    hashes = {s: digest(p) for s, p in tapes.items() if p.is_file()}
    assess(snapshot, market, destination / "detail", now)
    detail = json.loads((destination / "detail/forward.json").read_bytes())
    settled = read_panel(destination / "detail/forward.csv")
    result = results(settled, market, detail)
    if hashes != {s: digest(p) for s, p in tapes.items() if p.is_file()}:
        raise ValueError("market_changed_during_review")
    summary = {
        "n": len(frame), "asOf": str(last), "signal": str(THROUGH), "entry": str(WINDOW[1]), "end": str(WINDOW[-1]),
        "snapshotSha": detail["snapshotSha"], "modelSha": detail["modelSha"], "coverage": detail["coverage"],
        "candidateBears": detail["candidate"].get("bearish", 0),
        "benchmarkStatus": detail["benchmarkStatus"], "roundTripPct": ROUND_TRIP_PCT, "borrowYearPct": BORROW_PCT,
        "source": "yfinance" if download else "local", "fetchErrors": errors, "priceSha": hashes, **result,
    }
    write_json(destination / "review.json", summary)
    (destination / "review.md").write_text(markdown(summary), encoding="utf-8")
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path, help="Sealed evaluation/current.csv.gz")
    parser.add_argument("output", type=Path, help="A new directory")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--market", type=Path, help="Existing CSVs with splits and dividend columns")
    source.add_argument("--download", action="store_true", help="Fetch the fixed public list from Yahoo after maturity")
    args = parser.parse_args()
    report = run(args.snapshot, args.output, datetime.now(UTC), market=args.market, download=args.download)
    if report["state"] == "waiting":
        print(f"待验证 {report['n']} 条。最近可用收盘日 {report['asOf']}，预计到期日 {report['end']}。")
        return
    print((args.output / "review.md").read_text(encoding="utf-8"))
    if report["state"] != "complete":
        raise SystemExit(2)


if __name__ == "__main__":
    main()
