"""Freeze on expired labels, then evaluate with the independent report pass."""

import json
from collections import Counter
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from backend.company_financials import CATALOG_CIKS
from backend.equity_downside import FACTORS, TEST_START, VERSION, FrozenModel, unseen

from .metrics import (
    BLOCK,
    BORROW_PCT,
    REPEATS,
    ROUND_TRIP_PCT,
    SEED,
    bootstrap,
    compare,
    daily,
    pct,
    portfolio,
    scored,
)
from .model import fit
from .panel import (
    CUTOFF,
    DAYS,
    FIRST,
    HORIZONS,
    PLAN,
    ROSTER,
    THROUGH,
    compressed,
    digest,
    write_json,
)


def read_panel(path: Path) -> pd.DataFrame:
    return pd.read_csv(path, dtype={"cik": str, "symbol": str}, keep_default_na=False)


def check_inputs(frame: pd.DataFrame, test: bool) -> None:
    if frame.empty or frame.duplicated(["cik", "signal", "horizon"]).any():
        raise ValueError("duplicate_or_empty_panel")
    if set(frame.cik) & set(CATALOG_CIKS.values()) or not frame.cik.str.fullmatch("[0-9]{10}").all():
        raise ValueError("unexpected_issuer")
    if not test and any(unseen(cik) for cik in frame.cik.unique()):
        raise ValueError("issuer_leakage")
    if not ((frame.filed <= frame.financialDate) & (frame.financialDate < frame.signal)).all():
        raise ValueError("disclosure_lookahead")
    if not np.isfinite(frame[[*FACTORS, "move", "dividendPct", "spyMove", "spyDividendPct"]].to_numpy(float)).all():
        raise ValueError("invalid_panel")
    if not np.allclose(frame.move, 100 * (frame.close / frame.open - 1), atol=1e-10, rtol=0):
        raise ValueError("return_mismatch")
    days = {str(day): i for i, day in enumerate(DAYS)}
    for row in frame[["signal", "entry", "exit", "horizon"]].drop_duplicates().itertuples(index=False):
        i = days[row.signal]
        if (i < FIRST or row.horizon not in (HORIZONS if test else (20,)) or (i - FIRST) % row.horizon
                or days[row.entry] != i + 1 or days[row.exit] != i + row.horizon
                or (test and i < CUTOFF) or (not test and i + row.horizon >= CUTOFF)):
            raise ValueError("panel_split_or_grid")


def freeze(development: Path, target: Path) -> None:
    """Takes a single training file. No test directory, test data or score feedback."""
    df = read_panel(development)
    check_inputs(df, test=False)
    folds = []
    for year in (2019, 2020, 2021):
        model = fit(df, date(year, 1, 1))
        # Do not reuse an outcome straddling a validation fold boundary in two folds.
        validation = df[(df.signal >= f"{year}-01-01") & (df.exit < f"{year + 1}-01-01")]
        folds.append({"year": year, "model": model.model_dump(mode="json"),
                      "validation": compare(scored(validation, model))})
    model = fit(df)
    target.mkdir(mode=0o700, parents=True, exist_ok=False)
    write_json(target / "model.json", model.model_dump(mode="json"))
    write_json(target / "freeze.json", {
        "developmentSha": digest(development), "modelSha": digest(target / "model.json"), "folds": folds,
    })


def offsets(path: Path, model: FrozenModel, first: pd.DataFrame) -> list[dict]:
    grouped = np.zeros((20, 5), dtype=np.int64)
    d = first.candidate
    grouped[0] = [(d != "neutral").sum(), first.move[d != "neutral"].gt(0).sum(),
                  (d == "bearish").sum(), first.move[d == "bearish"].lt(0).sum(),
                  first.move[d == "bearish"].gt(0).sum()]
    idx = {str(day): i for i, day in enumerate(DAYS)}
    for batch in pd.read_csv(path, chunksize=25000):
        if batch.empty:
            continue
        if batch.signal.min() < str(TEST_START):
            raise ValueError("offset_start")
        totals = batch[["phase", "signal"]].drop_duplicates()
        for phase, signal in totals.itertuples(index=False, name=None):
            if not 0 < phase < 20 or (idx[signal] - FIRST) % 20 != phase or idx[signal] + 20 >= len(DAYS):
                raise ValueError("offset_grid")
        for phase, _, move, *vector in batch[["phase", "signal", "move", *FACTORS]].itertuples(index=False, name=None):
            _, direction, _ = model.predict(vector)
            if direction != "neutral":
                row = grouped[phase]
                row[0] += 1
                row[1] += move > 0
                if direction == "bearish":
                    row[2] += 1
                    row[3] += move < 0
                    row[4] += move > 0
    return [{"phase": i, "calls": n, "hits": up + wins - misses, "rises": up,
             "bear": short, "bearHits": wins, "leadPp": pct(wins - misses, n)}
            for i, (n, up, short, wins, misses) in enumerate(grouped.tolist())]


def gates(report: dict) -> dict[str, bool]:
    main = report["full"]
    old, new = main["original"], main["candidate"]
    test = report["unseen"]["candidate"] if report["unseen"] else {}
    intervals = report["intervals"]
    results = {
        "coverage": (new["coveragePct"] or 0) >= 10,
        "bearSupport": new["bear"] >= 200 and new["bearDays"] >= 30 and new["bear"] * 2 >= old["bear"],
        "years": len(report["years"]) == 5 and sum(
            (entry["candidate"]["leadPp"] or 0) > 0 for entry in report["years"]) >= 4,
        "phases": len(report["phases"]) == 20 and sum(
            (row["leadPp"] or 0) > 0 for row in report["phases"]) >= 15,
        "unseen": (test.get("leadPp") or 0) > 0 and (test.get("bearPrecisionPct") or 0) > 50,
        "passive": report["portfolio"]["candidate"]["netPct"] > report["portfolio"]["buyHoldPct"],
    }
    for key in ("lead", "bearVsHalf", "bearVsOld", "allVsOld", "returnVsLong", "returnVsSpy"):
        results[key] = (intervals.get(key, {}).get("low") or 0) > 0
    return results


def _split(df: pd.DataFrame) -> list[dict]:
    return [dict(year=int(year), **compare(rows)) for year, rows in df.groupby(df.signal.str[:4])]


def _coverage(inputs: dict) -> dict:
    companies = inputs["companies"]
    mapped = [c for c in companies if c["test20"].get("eligible")]
    return {
        "membershipWindows": inputs["membershipWindows"],
        "roster": len(companies), "held": sum(c["heldOut"] for c in companies),
        "tapes": sum("bars" in c for c in companies), "reports": sum("filings" in c for c in companies),
        "statuses": dict(Counter(c["status"] for c in companies)),
        "current": dict(Counter(c["current"] for c in companies)),
        "scheduled": dict(sum((Counter(c["test20"]) for c in companies), Counter())),
        "former": sum(c["current"] == "outside" for c in mapped),
        "invalidBars": sum(len(c.get("invalid", [])) for c in companies),
    }


def _bands(df: pd.DataFrame) -> list[dict]:
    results = []
    for low, high in zip((0, .4, .45, .5, .55), (.4, .45, .5, .55, 1), strict=True):
        s = df[(df.score >= low) & (df.score < high)]
        results.append({"from": low, "to": high, "count": len(s), "falls": int((s.move < 0).sum()),
                        "score": float(s.score.mean()) if len(s) else None})
    return results


def evaluate(panel: Path, freeze_dir: Path, output: Path) -> None:
    frozen = json.loads((freeze_dir / "freeze.json").read_text())
    weight_file = freeze_dir / "model.json"
    inputs = json.loads((panel / "inputs.json").read_text())
    if (inputs["plan"] != PLAN or inputs["roster"] != ROSTER or inputs["through"] != str(THROUGH)
            or digest(weight_file) != frozen["modelSha"]
            or frozen["developmentSha"] != inputs["files"]["development.csv.gz"]):
        raise ValueError("frozen_model_mismatch")
    for name in ("development.csv.gz", "test.csv.gz", "offsets.csv.gz", "current.csv.gz", "spy.csv"):
        if digest(panel / name) != inputs["files"][name]:
            raise ValueError("panel_hash_mismatch")
    model = FrozenModel.model_validate_json(weight_file.read_bytes())
    pool = {c["cik"]: c for c in inputs["companies"]}
    frame = read_panel(panel / "test.csv.gz")
    check_inputs(frame, test=True)
    for cik, symbol in frame[["cik", "symbol"]].drop_duplicates().itertuples(index=False, name=None):
        if pool[cik]["symbol"] != symbol:
            raise ValueError("cik_mismatch")
    tests = {h: scored(frame[frame.horizon == h], model) for h in HORIZONS}
    main = tests[20]
    held = main[main.cik.map(unseen)]
    former = main[main.cik.map(lambda k: pool[k]["current"] == "outside")]
    missing = {cik: c["test20"].get("eligible", 0) for cik, c in pool.items()}
    if {k: n for k, n in missing.items() if n} != main.cik.value_counts().to_dict():
        raise ValueError("coverage_mismatch")
    if inputs["membershipWindows"]["mapped"] != sum(sum(c["test20"].values()) for c in pool.values()):
        raise ValueError("population_count_mismatch")
    grid = [str(DAYS[i]) for i in range(FIRST, len(DAYS) - 20, 20) if i >= CUTOFF]
    days = daily(main, grid)
    spy = pd.read_csv(panel / "spy.csv", index_col="date")
    phases = offsets(panel / "offsets.csv.gz", model, main)
    current = scored(read_panel(panel / "current.csv.gz"), model)
    report = {
        "rule": VERSION, "through": str(THROUGH), "trainedThrough": str(model.trainedThrough),
        "training": {"windows": model.trainingWindows, "days": model.trainingDays, "issuers": model.trainingIssuers},
        "thresholds": {"bull": model.bullBelow, "bear": model.bearAbove},
        "modelSha": frozen["modelSha"], "developmentSha": frozen["developmentSha"],
        "testSha": inputs["files"]["test.csv.gz"], "coverage": _coverage(inputs),
        "development": [{"year": r["year"], **r["validation"]} for r in frozen["folds"]],
        "full": compare(main), "years": _split(main), "unseen": compare(held) if len(held) else None,
        "former": compare(former) if len(former) else None,
        "otherHorizons": {str(h): compare(tests[h]) for h in (5, 60)},
        "phases": phases, "portfolio": portfolio(main, days, spy),
        "resampling": {"block": BLOCK, "draws": REPEATS, "seed": SEED},
        "costs": {"roundTripPct": ROUND_TRIP_PCT, "borrowYearPct": BORROW_PCT},
        "intervals": bootstrap(days), "sensitivity": {str(b): bootstrap(days, b) for b in (1, 6)},
        "bands": _bands(main), "current": current.candidate.value_counts().to_dict(),
    }
    report["gates"] = gates(report)
    report["passed"] = all(report["gates"].values())
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    write_json(output / "report.json", report)
    days.to_csv(output / "daily.csv")
    for name, df in (("current", current), ("windows", pd.concat(tests.values()))):
        with compressed(output / f"{name}.csv.gz") as text:
            df.assign(heldOut=df.cik.map(unseen)).to_csv(text, index=False)
