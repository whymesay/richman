"""Matched coverage and net portfolios for one issuance-disjoint external replication."""

import numpy as np
import pandas as pd

from scripts.equity_bear.diagnosis import shorts
from scripts.equity_bear.statistics import book_days, cumulate, interval, ratio, resampled, sample_indices
from scripts.equity_oos.metrics import compare
from scripts.equity_oos.score_quality import concordance

from .model import ADDED, KEYS, YEARS
from .panel import STRATEGIES

MODELS = ("fixed", "yearly")
BENCHMARKS = ("spy", "ijr", "iwm")
SCENARIOS = {"base": (.2, 3.), "zero": (0., 0.), "stress": (.4, 6.)}
TRIALS = 10000
PORTFOLIOS = (*STRATEGIES, "fixedLong", "yearlyLong", "universe", *BENCHMARKS)
TARGETS = {"fixed": ("original", "fixedLong", "universe", *BENCHMARKS),
           "yearly": ("original", "fixed", "yearlyLong", "universe", *BENCHMARKS)}


def quotas(df):
    daily = []
    for (day, group), sample in df.groupby(KEYS):
        item = {"day": day, "group": group, "n": len(sample)}
        for name in STRATEGIES:
            item[name] = [int(sample[name].eq(tag).sum()) for tag in ("bearish", "bullish", "neutral")]
        daily.append(item)
    return daily


def books(df, fee=.2, borrow=3.):
    if (df.groupby("signal")[["iwmMove", "iwmDividendPct"]].nunique().ne(1).any().any()
            or not np.isfinite(df[["iwmMove", "iwmDividendPct"]].to_numpy()).all() or (df.iwmDividendPct < 0).any()):
        raise ValueError("invalid_iwm")
    parts = []
    for name in MODELS:
        daily = book_days(df.assign(candidate=df[name]), fee, borrow)
        if parts:
            daily = daily[[col for col in daily.columns if col.startswith("candidate")]]
        parts.append(daily.rename(columns=lambda col: col.replace("candidate", name)))
    combined = pd.concat(parts, axis=1)
    combined["iwm"] = (df.iwmMove + df.iwmDividendPct - fee).groupby(df.signal).first()
    return combined


def draws(values, indices):
    return resampled(values.to_numpy(float), indices)


def paired(days: pd.DataFrame, ix: np.ndarray):
    totals = {k: draws(days[k], ix) for k in days}
    result = {}
    for method in MODELS:
        bears = totals[method+"Bear"]
        count = totals[method+"N"]
        diffs = {
            "bearVsHalf": ratio(totals[method+"Win"], bears) - 50,
            "accuracyVsLong": ratio(totals[method+"Right"] - totals[method+"Up"], count),
        }
        for other in (("original", "fixed") if method == "yearly" else ("original",)):
            suffix = other.title()
            diffs["bearVs"+suffix] = ratio(totals[method+"Win"] - totals[other+"Win"], bears)
            diffs["accuracyVs"+suffix] = ratio(totals[method+"Right"] - totals[other+"Right"], count)
        result[method] = {
            "direction": {k: interval(v, 2) for k, v in diffs.items()},
            "returns": {k: interval((totals[method] - totals[k])/len(days), 2) for k in TARGETS[method]},
        }
    return result


def evidence(df, days, ix):
    diagnostics = {}
    for feature in ADDED:
        scores = {}
        for (day, _), sample in df.groupby(KEYS):
            val = concordance(sample[feature+"Rank"].tolist(), (sample.move < 0).tolist())
            if val is not None:
                scores.setdefault(day, []).append(val)
        estimate = np.array([np.mean(scores[d]) if d in scores else np.nan for d in days.index])
        auc = ratio(resampled(np.nan_to_num(estimate), ix), resampled(np.isfinite(estimate).astype(float), ix))
        removed = df[feature+"Removed"].eq("bearish")
        if not removed.groupby([df.signal, df.group]).sum().equals(
                df.yearly.eq("bearish").groupby([df.signal, df.group]).sum()):
            raise ValueError("unmatched_drop")
        diff = days.yearlyWin - (removed & df.move.lt(0)).groupby(df.signal).sum()
        delta = ratio(draws(diff, ix), draws(days.yearlyBear, ix))
        area, lift = interval(auc, 8), interval(delta, 8)
        valid = bool(area["low"] is not None and area["low"] > 50 and lift["low"] is not None and lift["low"] > 0)
        diagnostics[feature] = {"n": int(df[feature].notna().sum()), "auc": area, "effect": lift,
                                "changedHits": int(diff.sum()), "supported": valid}
    return diagnostics


def describe(df, days):
    first = compare(df.assign(candidate=df.fixed))
    second = compare(df.assign(candidate=df.yearly))
    return {
        "eligible": len(df), "down": first["down"], "dates": len(days), "issuers": int(df.cik.nunique()),
        "original": first["original"], "fixed": first["candidate"], "yearly": second["candidate"],
        "replaced": {"fixed": first["switches"], "yearly": second["switches"]},
        "capital": {key: cumulate(days[key])["netPct"] for key in PORTFOLIOS},
    }


def better(view, method):
    return all(view[method][k] > view["original"][k] for k in ("bearHits", "hits"))


def beats(view, method):
    return all(view["capital"][method] > view["capital"][k] for k in BENCHMARKS)


def passed(whole, method, data):
    trials = whole["intervals"][method]
    group, years = whole["groups"], whole["years"]
    total = whole["all"]
    counts = total[method]
    net = whole["costs"]["base"]

    def lower(row):
        return row["low"] is not None and row["low"] > 0

    direction = {
        "matched": data["matched"], "complete": data["missing"] == 0,
        "sufficient": counts["bear"] >= 200 and counts["bearDays"] >= 30,
        "recall": counts["bearRecallPct"] is not None and counts["bearRecallPct"] >= total["original"]["bearRecallPct"],
        "groups": all(better(g, method) for g in group.values()),
        "years": sum(better(y, method) for y in years) >= 6,
        **{k: lower(ci) for k, ci in trials["direction"].items()},
    }
    targets = (*TARGETS[method], *(k+"Hold" for k in BENCHMARKS))
    profits = {
        "allCumulative": all(net[method] > net[k] for k in targets),
        "groups": all(beats(g, method) for g in group.values()),
        "years": sum(beats(y, method) for y in years) >= 6,
        **{k: lower(ci) for k, ci in trials["returns"].items()},
    }
    if set(group) != {"A", "B"} or [y["year"] for y in years] != list(YEARS):
        raise ValueError("incomplete_external_result")
    return {"direction": direction, "profits": profits, "improved": all(direction.values()),
            "ahead": direction["complete"] and all(profits.values()),
            "passed": all(direction.values()) and all(profits.values())}


def statistics(complete: pd.DataFrame, holds: dict, coverage: dict):
    days = books(complete)
    indices = sample_indices(len(days), 3, TRIALS)
    costs = {}
    for name, (fee, borrow) in SCENARIOS.items():
        active = books(complete, fee, borrow)
        costs[name] = {key: cumulate(active[key])["netPct"] for key in PORTFOLIOS}
        costs[name].update({key+"Hold": holds[key] - fee for key in BENCHMARKS})
    years = []
    for year, sample in complete.groupby(complete.signal.str[:4]):
        annual = days[days.index.str.startswith(year)]
        years.append({"year": int(year), **describe(sample, annual)})
    report = {
        "all": describe(complete, days), "costs": costs,
        "drawdowns": {key: cumulate(days[key])["drawdownPct"] for key in PORTFOLIOS},
        "years": years, "intervals": paired(days, indices), "evidence": evidence(complete, days, indices),
        "groups": {name: describe(g, books(g)) for name, g in complete.groupby("group")},
        "shorts": {name: shorts(complete, name) for name in STRATEGIES},
    }
    report["gates"] = {name: passed(report, name, coverage) for name in MODELS}
    return report, days
