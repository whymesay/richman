"""One fixed, date-balanced ridge logistic model. No hyperparameter search."""

from datetime import date

import numpy as np
import pandas as pd

from backend.equity_downside import (
    FACTORS,
    MARKET_FACTORS,
    TEST_START,
    FrozenModel,
    Term,
    unseen,
)


def training_set(frame: pd.DataFrame, before: date) -> pd.DataFrame:
    if before > TEST_START:
        raise ValueError("out_of_sample_training")
    # Purge windows not fully known before the forecast origin. Compute split
    # from the actual issuer, never from a possibly stale CSV flag or symbol.
    held = {cik for cik in frame["cik"].unique() if unseen(cik)}
    labels = frame[(frame["exit"] < before.isoformat()) & ~frame.cik.isin(held)]
    if labels.empty or (labels.signal >= labels.exit).any() or labels.duplicated(["signal", "cik"]).any():
        raise ValueError("invalid_training_panel")
    return labels.sort_values(["signal", "cik"], ignore_index=True)


def _quantile(x: np.ndarray, w: np.ndarray, level: float) -> float:
    order = np.argsort(x)
    return float(x[order[np.searchsorted(np.cumsum(w[order]), level)]])


def fit(frame: pd.DataFrame, before: date = TEST_START) -> FrozenModel:
    train = training_set(frame, before)
    days = train.signal.nunique()
    weight = 1.0 / (days * train.groupby("signal").cik.transform("size").to_numpy(float))
    x = train[list(FACTORS)].to_numpy(float)
    y = (train.move < 0).to_numpy(float)
    if not np.isfinite(x).all() or not np.isfinite(train.move).all() or len(np.unique(y)) < 2:
        raise ValueError("invalid_training_values")
    center = weight @ x
    scale = np.sqrt(weight @ ((x - center) ** 2))
    scale[scale < 1e-8] = 1.0
    design = np.column_stack((np.ones(len(x)), (x - center) / scale))
    penalty = np.array([0.0] + [.25 if name in MARKET_FACTORS else .05 for name in FACTORS])
    beta = np.zeros(design.shape[1])
    for _ in range(50):
        prob = 1 / (1 + np.exp(-np.clip(design @ beta, -40, 40)))
        gradient = design.T @ (weight * (prob - y)) + penalty * beta
        if abs(gradient).max() < 1e-11:
            break
        hessian = (design.T * (weight * prob * (1 - prob))) @ design + np.diag(penalty)
        beta -= np.linalg.solve(hessian, gradient)
    else:
        raise ValueError("downside_did_not_converge")
    # Round model parameters, not test observations, for stable portable replay.
    return FrozenModel(
        trainedThrough=date.fromisoformat(train.exit.max()), trainingWindows=len(x), trainingDays=days,
        trainingIssuers=train.cik.nunique(), intercept=round(float(beta[0]), 12),
        bullBelow=round(min(.45, _quantile(prob, weight, .25)), 12),
        bearAbove=round(max(.50, _quantile(prob, weight, .90)), 12),
        terms=tuple(Term(name=n, center=round(float(c), 12), scale=round(float(s), 12),
                         weight=round(float(b), 12))
                    for n, c, s, b in zip(FACTORS, center, scale, beta[1:], strict=True)),
    )
