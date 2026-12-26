"""Project public statistics, signal history and model inputs into lazy web assets."""

import json
import re
from pathlib import Path

import numpy as np
import pandas as pd

from backend.equity_downside import FACTORS, FrozenModel

from .evaluate import gates, read_panel
from .panel import digest


def write_asset(path: Path, data: object) -> None:
    with path.open("x", encoding="utf-8") as out:
        json.dump(data, out, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        out.write("\n")


def _filing(accession: str) -> str:
    number = accession.split(" · ")[-1]
    if not re.fullmatch(r"\d{10}-\d\d-\d{6}", number):
        raise ValueError("invalid_filing_reference")
    return number


def _snapshot(row, model: FrozenModel) -> dict:
    vector = tuple(getattr(row, name) for name in FACTORS)
    score, side, effects = model.predict(vector)
    if abs(score - row.score) > 1e-9 or side != row.candidate:
        raise ValueError("current_model_mismatch")
    drivers = sorted(zip(FACTORS, effects, strict=True), key=lambda p: -abs(p[1]))
    return {
        "score": round(score * 100, 4), "candidate": row.candidate, "original": row.original,
        "votes": [row.trend, row.strength, row.operations, row.valuation],
        "growth": round(row.growth, 2), "margin": round(row.margin, 2),
        "pe": round(row.multiple, 2), "rank": round(row.rank, 2), "filed": row.filed,
        "accession": _filing(row.accession), "drivers": [[k, round(v, 6)] for k, v in drivers[:3]],
    }


def publish(panel: Path, frozen: Path, result: Path, output: Path) -> None:
    model = FrozenModel.model_validate_json((frozen / "model.json").read_bytes())
    report = json.loads((result / "report.json").read_text())
    inputs = json.loads((panel / "inputs.json").read_text())
    if (report["modelSha"] != digest(frozen / "model.json") or report["testSha"] != digest(panel / "test.csv.gz")
            or report["gates"] != gates(report) or report["passed"] != all(report["gates"].values())):
        raise ValueError("report_version_mismatch")
    windows = read_panel(result / "windows.csv.gz")
    main = windows[windows.horizon == 20]
    if len(main) != report["full"]["eligible"]:
        raise ValueError("unexpected_window_count")
    current = read_panel(result / "current.csv.gz")
    if not current.signal.eq(report["through"]).all():
        raise ValueError("inconsistent_current_date")
    now = {r.cik: _snapshot(r, model) for r in current.itertuples(index=False)}
    counts = main.cik.value_counts()
    bearish = main[main.candidate == "bearish"]
    shorts = bearish.cik.value_counts()
    wins = bearish[bearish.move < 0].cik.value_counts()
    companies = []
    for c in inputs["companies"]:
        cik = c["cik"]
        if (cik in now) != (c["current"] == "eligible"):
            raise ValueError("current_status_mismatch")
        companies.append({
            "symbol": c["symbol"], "name": c["name"], "cik": cik, "sector": c["sector"],
            "held": c["heldOut"], "status": c["current"], "n": int(counts.get(cik, 0)),
            "shorts": int(shorts.get(cik, 0)), "hits": int(wins.get(cik, 0)), "now": now.get(cik),
        })
    rows = main[(main.original == "bearish") | (main.candidate == "bearish")]
    cases = [[r.symbol, r.signal, r.entry, r.exit, r.original, r.candidate, round(r.score * 100, 4),
              round(r.move, 7), round(r.spyMove, 7), r.filed, _filing(r.accession)]
             for r in rows.sort_values(["signal", "symbol"], ascending=[False, True]).itertuples(index=False)]
    if sum(row[5] == "bearish" and row[7] < 0 for row in cases) != report["full"]["candidate"]["bearHits"]:
        raise ValueError("case_precision_loss")
    days = pd.read_csv(result / "daily.csv")
    ends = main.groupby("signal")["exit"].first()
    lines = []
    for key in ("candidate", "original", "candidateLong", "spy"):
        net = (np.cumprod(1 + days[key].to_numpy() / 100) - 1) * 100
        if abs(net[-1] - report["portfolio"][key]["netPct"]) > 1e-8:
            raise ValueError("curve_mismatch")
        lines.append(net.round(4).tolist())
    report["curve"] = {"dates": [ends[d] for d in days.signal], "values": lines}
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    write_asset(output / "report.json", report)
    write_asset(output / "companies.json", companies)
    write_asset(output / "bearish.json", cases)
