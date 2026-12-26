"""Audit matched decisions on exchange dates. Percentages except share counts, flags and raw features."""

import numpy as np
import pandas as pd

from scripts.equity_oos.metrics import BLOCK, BORROW_PCT, DIRECTIONS, REPEATS, ROUND_TRIP_PCT, SEED, compare
from scripts.equity_oos.score_quality import concordance

from .factors import BLOCKS, FACTORS, KEYS, WEIGHTS

BOOKS = ("original", "candidate", "candidateLong", "universe", "spy", "ijr")
TARGETS = ("original", "candidateLong", "universe", "spy", "ijr")
FAMILY = len(FACTORS) + len(BLOCKS)


def sample_indices(n: int, span: int = BLOCK, repetitions: int = REPEATS) -> np.ndarray:
    if span < 1 or n < 2 * span:
        raise ValueError("too_few_days")
    choices = np.random.default_rng(SEED).integers(0, n, size=(repetitions, (n + span - 1) // span))
    return ((choices[:, :, None] + np.arange(span)) % n).reshape(repetitions, -1)[:, :n]


def interval(samples: np.ndarray, family: int = 1) -> dict:
    valid = samples[1:][np.isfinite(samples[1:])]
    center = float(samples[0]) if np.isfinite(samples[0]) else None
    alpha = .025 / family
    if len(valid) < .975 * (len(samples) - 1) or center is None:
        return dict(point=center, low=None, high=None, valid=len(valid))
    lo, hi = np.quantile(valid, [alpha, 1-alpha])
    return dict(point=center, low=float(lo), high=float(hi), valid=len(valid))


def ratio(n: np.ndarray, d: np.ndarray) -> np.ndarray:
    return np.divide(100 * n, d, out=np.full(n.shape, np.nan), where=d > 0)


def resampled(values: np.ndarray, indices: np.ndarray) -> np.ndarray:
    return np.r_[values.sum(), values[indices].sum(axis=1)].astype(float)


def cumulate(period_pct: pd.Series) -> dict:
    values = period_pct.to_numpy(float)
    if not len(values) or not np.isfinite(values).all() or (values <= -100).any():
        raise ValueError("invalid_portfolio_returns")
    wealth = np.r_[1., np.cumprod(1 + values / 100)]
    return dict(netPct=float(100 * (wealth[-1]-1)), meanPct=float(values.mean()),
                drawdownPct=float((wealth / np.maximum.accumulate(wealth) - 1).min() * 100))


def book_days(df: pd.DataFrame, fee: float = ROUND_TRIP_PCT, borrow: float = BORROW_PCT) -> pd.DataFrame:
    """No capital or signal-count inflation. Re-enter all active positions each period."""
    numeric = ["move", "dividendPct", "spyMove", "spyDividendPct", "ijrMove", "ijrDividendPct"]
    fixed = ["entry", "exit", *numeric[2:]]
    if (df.empty or df.duplicated(["signal", "cik"]).any() or df.groupby("signal")[fixed].nunique().gt(1).any().any()
            or df[["signal", "cik", "entry", "exit"]].isna().any().any()
            or not np.isfinite([fee, borrow]).all() or ("status" in df and not df.status.eq("complete").all())
            or not np.isfinite(df[numeric].to_numpy()).all() or (df.entry <= df.signal).any() or fee < 0 or borrow < 0
            or (df[["dividendPct", "spyDividendPct", "ijrDividendPct"]] < 0).any().any()):
        raise ValueError("invalid_book_panel")
    held = (pd.to_datetime(df.exit) - pd.to_datetime(df.entry)).dt.days
    if (held <= 0).any():
        raise ValueError("invalid_holding_dates")
    out = df[["signal"]].copy()
    out["n"] = 1
    total = df.move + df.dividendPct
    out["universe"] = total - fee
    for b in ("spy", "ijr"):
        out[b] = df[b+"Move"] + df[b+"DividendPct"] - fee
    for k in ("original", "candidate"):
        side = df[k].map(DIRECTIONS)
        if side.isna().any():
            raise ValueError("unclassified_trade")
        out[k+"N"] = side.ne(0).astype(int)
        out[k+"Bear"] = side.eq(-1).astype(int)
        out[k+"Win"] = (side.eq(-1) & df.move.lt(0)).astype(int)
        out[k+"Right"] = (side * df.move > 0).astype(int)
        out[k+"Up"] = (side.ne(0) & df.move.gt(0)).astype(int)
        out[k] = (side * total - fee - (side < 0) * borrow * held / 365).where(side.ne(0), 0.)
        out[k+"Long"] = (total - fee).where(side.ne(0), 0.)
    grouped = out.groupby("signal", sort=True).sum()
    windows = df.drop_duplicates("signal").sort_values("signal")
    if (windows.exit.shift(1) > windows.signal).any():
        raise ValueError("overlapping_holds")
    for key in ("spy", "ijr", "universe"):
        grouped[key] /= grouped.n
    for key in ("original", "candidate"):
        count = grouped[key+"N"].clip(lower=1)
        grouped[key] /= count
        grouped[key+"Long"] /= count
    if not (grouped.originalN.eq(grouped.candidateN) & grouped.originalBear.eq(grouped.candidateBear)).all():
        raise ValueError("unmatched_books")
    return grouped


def paired(days: pd.DataFrame, span: int = BLOCK) -> dict:
    ix = sample_indices(len(days), span)

    def totals(key):
        return resampled(days[key].to_numpy(float), ix)

    bears, n = totals("candidateBear"), totals("candidateN")
    hits = totals("candidateWin")
    total = totals("candidateRight")
    result = {
        "bearVsOld": interval(ratio(hits - totals("originalWin"), bears)),
        "bearVsHalf": interval(ratio(hits, bears) - 50),
        "accuracyVsOld": interval(ratio(total - totals("originalRight"), n)),
        "accuracyVsLong": interval(ratio(total - totals("candidateUp"), n)),
    }
    for key in TARGETS:
        result[key] = interval((totals("candidate") - totals(key)) / len(days))
    return result


def evidence(df: pd.DataFrame, by: pd.DataFrame) -> dict:
    """Paired within-date AUC and leave-one-block-out short precision. No pooling of correlated stock pairs."""
    ix = sample_indices(len(by))
    slopes = {}
    for key in FACTORS:
        dates = {}
        for (day, _), group in df.groupby(KEYS, sort=True):
            scores = group[key+"Rank"].to_numpy() * np.sign(WEIGHTS[key])
            value = concordance(scores.tolist(), group.move.lt(0).tolist())
            if value is not None:
                dates.setdefault(day, []).append(value)
        day_auc = np.array([np.mean(dates[d]) if d in dates else np.nan for d in by.index])
        observed = resampled(np.isfinite(day_auc).astype(float), ix)
        values = ratio(resampled(np.nan_to_num(day_auc), ix), observed)
        slopes[key] = {**interval(values, FAMILY), "n": int(df[key].notna().sum()), "dates": len(dates)}
    drops = {}
    count = resampled(by.candidateBear.to_numpy(float), ix)
    for block in BLOCKS:
        alt = df[block+"Removed"].eq("bearish")
        if not alt.groupby([df.signal, df.group]).sum().eq(
                df.candidate.eq("bearish").groupby([df.signal, df.group]).sum()).all():
            raise ValueError("ablation_quota_change")
        baseline = (alt & df.move.lt(0)).groupby(df.signal).sum().reindex(by.index)
        diff = by.candidateWin - baseline
        drops[block] = {**interval(ratio(resampled(diff.to_numpy(float), ix), count), FAMILY),
                        "changedHits": int(diff.sum())}
    return dict(factors=slopes, leaveOut=drops, family=FAMILY, confidencePct=(1 - .05 / FAMILY)*100)


def short_years(df: pd.DataFrame, days: pd.DataFrame) -> list[dict]:
    result = []
    for year, sample in df.groupby(df.signal.str[:4]):
        y = days[days.index.str.startswith(year)]
        summary = compare(sample)
        net = {k: cumulate(y[k])["netPct"] for k in BOOKS}
        result.append({
            "year": int(year), "days": len(y), "n": len(sample), "netPct": net,
            **{k: {name: summary[k][name] for name in ("bear", "bearHits", "calls", "hits", "rises")}
               for k in ("original", "candidate")},
        })
    return result


def ahead(row: dict) -> bool:
    return (row["candidate"]["bearHits"] > row["original"]["bearHits"]
            and row["candidate"]["hits"] > row["original"]["hits"])


def beats_etfs(values: dict) -> bool:
    return values["candidate"] > max(values["spy"], values["ijr"])


def gates(whole: dict, groups: dict, availability: dict) -> dict:
    stats, intervals = whole["summary"], whole["intervals"]
    c = stats["candidate"]
    years, capital = whole["years"], whole["netPct"]

    def positive(key: str):
        return intervals[key]["low"] is not None and intervals[key]["low"] > 0

    direction = {
        "quotas": availability["matched"], "complete": availability["missing"] == 0,
        "support": c["bear"] >= 200 and c["bearDays"] >= 30,
        "recall": c["bearRecallPct"] is not None and c["bearRecallPct"] >= stats["original"]["bearRecallPct"],
        **{key: positive(key) for key in ("bearVsOld", "bearVsHalf", "accuracyVsOld", "accuracyVsLong")},
        "groups": all(ahead(g["summary"]) for g in groups.values()),
        "years": sum(map(ahead, years)) >= 5,
    }
    returns = {
        "allCumulative": all(v < capital["candidate"] for k, v in capital.items() if k != "candidate"),
        **{k: positive(k) for k in TARGETS}, "years": sum(beats_etfs(y["netPct"]) for y in years) >= 5,
        "groups": all(beats_etfs(g["netPct"]) for g in groups.values()),
    }
    if set(groups) != {"A", "B"} or {r["year"] for r in years} != set(range(2021, 2027)):
        raise ValueError("unexpected_cohort")
    return {"direction": direction, "returns": returns, "improved": all(direction.values()),
            "outperformed": bool(direction["complete"] and all(returns.values())),
            "passed": all(direction.values()) and all(returns.values())}
