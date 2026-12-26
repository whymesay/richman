"""Post-test descriptions only. These outputs never feed the classifier or its promotion gates."""

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from backend.equity_experiment import MODEL_SHA

from .evaluate import read_panel
from .metrics import BORROW_PCT, ROUND_TRIP_PCT, pct
from .publish import write_asset


def attach_costs(frame: pd.DataFrame) -> pd.DataFrame:
    """Hypothetical per-instrument short, ignoring collateral yield and borrow availability."""
    days = (pd.to_datetime(frame.exit) - pd.to_datetime(frame.entry)).dt.days
    if ((days < 0).any() or (frame.dividendPct < 0).any()
            or not np.isfinite(frame[["move", "dividendPct"]]).all().all()):
        raise ValueError("invalid_trade")
    fee = ROUND_TRIP_PCT + days * BORROW_PCT / 365
    return frame.assign(borrowAndFees=fee, shortNet=-frame.move - frame.dividendPct - fee)


def short_summary(frame: pd.DataFrame, side: str) -> dict:
    short = frame[frame[side] == "bearish"]
    positive = short.shortNet > 0
    worst = short.loc[short.shortNet.idxmin()] if len(short) else None
    return {
        "cases": len(short), "profitable": int(positive.sum()),
        "rightButNotProfitable": int(((short.move < 0) & ~positive).sum()),
        "netMeanPct": float(short.shortNet.mean()) if len(short) else None,
        "netMedianPct": float(short.shortNet.median()) if len(short) else None,
        "worst": ({"symbol": worst.symbol, "date": worst.signal, "netPct": float(worst.shortNet)}
                  if worst is not None else None),
    }


def score_bands(frame: pd.DataFrame) -> list[dict]:
    """Fixed five-point sections. No learned boundaries, no smoothing or probability mapping."""
    if not frame.score.between(0, 1).all():
        raise ValueError("invalid_score")
    group = np.minimum(19, np.floor(frame.score * 20)).astype(int)
    result = []
    for k, df in frame.groupby(group):
        down = int((df.move < 0).sum())
        result.append({"min": int(k) * 5, "max": (int(k) + 1) * 5,
                       "n": len(df), "days": int(df.signal.nunique()), "issuers": int(df.cik.nunique()),
                       "down": down, "downPct": pct(down, len(df)), "up": int((df.move > 0).sum())})
    return result


def describe(result: Path, published: Path, output: Path) -> None:
    report = json.loads((result / "report.json").read_text())
    if (report["modelSha"] != MODEL_SHA or report["costs"]["borrowYearPct"] != BORROW_PCT
            or report["costs"]["roundTripPct"] != ROUND_TRIP_PCT):
        raise ValueError("diagnostic_version_changed")
    sample = read_panel(result / "windows.csv.gz")
    primary = attach_costs(sample[sample.horizon == 20])
    cases = primary[(primary.original == "bearish") | (primary.candidate == "bearish")]
    costs = []
    public_rows = json.loads((published / "bearish.json").read_text())
    for row, requested in zip(cases.sort_values(["signal", "symbol"], ascending=[False, True]).itertuples(),
                              public_rows, strict=True):
        if ([row.symbol, row.signal, row.entry, row.exit, row.original, row.candidate] != requested[:6]
                or abs(row.move - requested[7]) > 1.e-7):
            raise ValueError("case_order_changed")
        costs.append([round(row.dividendPct, 7), round(row.borrowAndFees, 7), round(row.shortNet, 7)])
    out = {"modelSha": MODEL_SHA, "bands": score_bands(primary)}
    for key, group in (("full", primary), ("unseen", primary[primary.heldOut]),
                       ("former", primary[primary.cik.isin([
                           s["cik"] for s in json.loads((published / "companies.json").read_text())
                           if s["status"] == "outside"
                       ])])):
        if len(group) != report[key]["eligible"]:
            raise ValueError("cohort_changed")
        out[key] = {}
        for name in ("candidate", "original"):
            row = short_summary(group, name)
            if (row["cases"] != report[key][name]["bear"]
                    or row["profitable"] + row["rightButNotProfitable"] != report[key][name]["bearHits"]):
                raise ValueError("inconsistent_diagnostic")
            out[key][name] = row
    output.mkdir(mode=0o700, exist_ok=False, parents=True)
    write_asset(output / "risk.json", out)
    write_asset(output / "costs.json", costs)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("result", type=Path)
    cli.add_argument("published", type=Path)
    cli.add_argument("output", type=Path)
    args = cli.parse_args()
    describe(args.result, args.published, args.output)


if __name__ == "__main__":
    main()
