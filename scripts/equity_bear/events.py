"""Descriptive case studies selected after seeing the largest losses. Never import into forecasting."""

import csv
from pathlib import Path

# Signal, later disclosure, exchange session, SEC Archives path, short Chinese summary.
EVENTS = {
    "PLAB": ("2025-11-12", "2025-12-10", "2025-12-10",
             "810136/000114036125045083/ef20060918_ex99-1.htm",
             "当季收入同比降 3.1%，环比增 2.6%。公司给出下季收入区间 2.17 亿至 2.25 亿美元。"),
    "GOGO": ("2025-04-24", "2025-05-09", "2025-05-09",
             "1537054/000095017025067981/gogo-ex99_1.htm",
             "公司披露合并口径收入同比增 121%，将收购业务纳入可比口径后增 4%。不能把并购增幅当成内生增长。"),
    "GSHD": ("2024-07-08", "2024-07-24", "2024-07-25",
             "1726978/000172697824000067/a20240630-earningsrelease1.htm",
             "公司披露二季度核心收入同比增 20%，净利润从上年同期 720 万美元增至 1,090 万美元。"),
    "FWRD": ("2024-05-08", "2024-05-08", "2024-05-09",
             "912728/000162828024021897/0001628280-24-021897-index.htm",
             "SEC 在判断日收盘后收到一季度业绩文件。开盘前已发生大幅重定价，不能按前一日收盘价建立空头。"),
}


def describe(market: Path, rows: list[dict]) -> dict:
    events = {}
    for symbol, (signal, released, day, source, note) in EVENTS.items():
        row, = [r for r in rows if r["symbol"] == symbol and r["signal"] == signal]
        if (not signal <= released <= day <= row["exit"] or row["entry"] > day
                or "bearish" not in (row["candidate"], row["original"])):
            raise ValueError("unexpected_event_window")
        with (market / (symbol + ".csv")).open(encoding="utf-8-sig", newline="") as stream:
            history = [r for r in csv.DictReader(stream) if signal <= r["Date"][:10] <= day]
        if not history or history[-1]["Date"][:10] != day:
            raise ValueError("missing_event_quote")
        prior, now = (float(x["Close"]) for x in history[-2:])
        events[symbol] = dict(symbol=symbol, signal=signal, released=released, session=day,
                              stockPct=100*(now/prior-1), entryPct=100*(float(row["open"])/float(row["price"])-1),
                              open=float(row["open"]), close=float(row["close"]), signalClose=float(row["price"]),
                              dayOpen=float(history[-1]["Open"]), dayClose=now, move=float(row["move"]),
                              original=row["original"], candidate=row["candidate"], note=note,
                              source="https://www.sec.gov/Archives/edgar/data/" + source)
    return events


def timing(rows: list[dict]) -> dict:
    result = {}
    for name in ("original", "candidate"):
        panel = [r for r in rows if r[name] == "bearish" and r["status"] == "complete"]
        close = [float(r["close"]) < float(r["price"]) for r in panel]
        entry = [float(r["move"]) < 0 for r in panel]
        result[name] = dict(n=len(panel), fromClose=sum(close), hits=sum(entry),
                            lost=sum(a and not b for a, b in zip(close, entry, strict=True)),
                            gained=sum(not a and b for a, b in zip(close, entry, strict=True)))
    return result
