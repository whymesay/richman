"""Post-test audit of frozen downside scores, without adjusting any threshold or comparing new models."""

import argparse
import csv
import gzip
import json
from collections import defaultdict
from hashlib import file_digest
from itertools import groupby
from math import isfinite
from pathlib import Path
from random import Random
from statistics import fmean

# The exact prediction tables used in this descriptive audit. Never replace a missing
# out-of-sample file with an in-sample score or fall back to a new fit.
INPUTS = {
    "panel/development.csv.gz": "9f6841f014c7b0b14744102cfcdb115f324b503a82529e7369f046f56e1a254c",
    "evaluation/windows.csv.gz": "aca4ce0e51cac23f362f5a5b8e3ba54d4312bf482c264ee8bfe6efe101ec2e2b",
    "transfer/predictions.csv.gz": "b422271bb3c84e7e0696a26a842116766de55429c2288e765abdee8d856c2479",
    "frozen/model.json": "c5d48edd471ded4970777cca37de3c4ec976c16a1d6f053211d8f919fd96f7e7",
}
SEED = 20261226
ORIGINAL = {"bullish": 0, "neutral": 1, "bearish": 2}


def concordance(scores: list[float], falls: list[bool]) -> float | None:
    """P(score for a falling stock > score for a non-falling stock) with half weight for ties."""
    if len(scores) != len(falls) or not all(isfinite(x) for x in scores):
        raise ValueError("invalid_scores")
    pairs = sum(falls) * (len(falls) - sum(falls))
    if not pairs:
        return None
    wins = non_falls_before = 0
    for _, group in groupby(sorted(zip(scores, falls, strict=True)), key=lambda x: x[0]):
        labels = [label for _, label in group]
        down = sum(labels)
        other = len(labels) - down
        wins += down * (2 * non_falls_before + other)
        non_falls_before += other
    return wins / (2 * pairs)


def daily(rows: list[dict], prior: float) -> dict:
    if (not rows or len({r["cik"] for r in rows}) != len(rows) or len({r["signal"] for r in rows}) != 1
            or not 0 <= prior <= 1):
        raise ValueError("invalid_cross_section")
    scores = [float(r["score"]) for r in rows]
    changes = [float(r["move"]) for r in rows]
    if not all(0 <= x <= 1 for x in scores) or not all(isfinite(x) for x in changes):
        raise ValueError("invalid_prediction")
    falls = [x < 0 for x in changes]
    new = concordance(scores, falls)
    old = concordance([ORIGINAL[r["original"]] for r in rows], falls)
    brier = fmean((x - y) ** 2 for x, y in zip(scores, falls, strict=True))
    base = fmean((prior - y) ** 2 for y in falls)
    return dict(signal=rows[0]["signal"], n=len(scores), score=fmean(scores), down=fmean(falls), auc=new,
                coarse=old, lead=(new - old if new is not None and old is not None else None),
                brier=brier, base=base, loss=brier - base)


def blocks(n: int, times=5000, span=3):
    """Resample whole contemporaneous cross sections, preserving the order within each circular block."""
    if n < 2 * span or span <= 0:
        raise ValueError("insufficient_dates")
    rng = Random(SEED)
    for _ in range(times):
        starts = [rng.randrange(n) for _ in range((n + span - 1) // span)]
        yield [(s + k) % n for s in starts for k in range(span)][:n]


def interval(values: list[float]) -> list[float]:
    xs = sorted(values)
    if not xs:
        raise ValueError("no_defined_draws")
    result = []
    for p in (.025, .975):
        offset = (len(xs) - 1) * p
        i = int(offset)
        result.append(xs[i] + (offset - i) * (xs[min(i + 1, len(xs) - 1)] - xs[i]))
    return result


def aggregate(days: list[dict], resample: bool) -> dict:
    avg = {}
    for key in ("score", "down", "auc", "coarse", "lead", "brier", "base", "loss"):
        values = [d[key] for d in days if d[key] is not None]
        avg[key] = fmean(values) if values else None
    out = dict(dates=len(days), windows=sum(d["n"] for d in days), defined=sum(d["auc"] is not None for d in days),
               **avg)
    if resample:
        draws = {"auc": [], "lead": [], "loss": []}
        for ix in blocks(len(days)):
            for key, series in draws.items():
                observed = [days[i][key] for i in ix if days[i][key] is not None]
                if observed:
                    series.append(fmean(observed))
        out["intervals"] = {key: interval(series) for key, series in draws.items()}
        out["draws"] = {key: len(series) for key, series in draws.items()}
    return out


def windows(path: Path):
    with gzip.open(path, "rt", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if int(row["horizon"]) == 20 and row["exit"]:
                yield row


def summarize(root: Path) -> tuple[dict, dict]:
    for key, ref in INPUTS.items():
        with (root / key).open("rb") as stream:
            if file_digest(stream, "sha256").hexdigest() != ref:
                raise ValueError("unexpected_frozen_input")
    training = defaultdict(list)
    for row in windows(root / "panel/development.csv.gz"):
        if row["exit"] >= "2022-01-01":
            raise ValueError("training_overlap")
        training[row["signal"]].append(float(row["move"]) < 0)
    prior = fmean(fmean(day) for day in training.values())
    samples = {"large": defaultdict(list), "unseen": defaultdict(list), "medium": defaultdict(list)}
    for key, path in (("large", "evaluation/windows.csv.gz"), ("medium", "transfer/predictions.csv.gz")):
        for row in windows(root / path):
            if row["signal"] < "2022-01-01":
                raise ValueError("test_overlap")
            samples[key][row["signal"]].append(row)
            if key == "large" and row["heldOut"] == "True":
                samples["unseen"][row["signal"]].append(row)
    summary = {"modelSha": INPUTS["frozen/model.json"], "prior": prior, "trainingDates": len(training)}
    periods = {}
    for key, sample in samples.items():
        timeline = [daily(rows, prior) for _, rows in sorted(sample.items())]
        periods[key] = timeline
        years = {year: aggregate(list(rows), False)
                 for year, rows in groupby(timeline, key=lambda x: x["signal"][:4])}
        summary[key] = {**aggregate(timeline, True), "years": years}
    return summary, periods


def save(root: Path, output: Path) -> None:
    summary, periods = summarize(root)
    output.mkdir(exist_ok=False, mode=0o700, parents=True)
    (output / "score-quality.json").write_text(json.dumps(summary, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    with (output / "score-quality.csv").open("x", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["样本", "判断日", "窗口数", "冻结分数均值", "实际下跌比例", "当日AUC", "原规则三档AUC",
                         "AUC差", "原始分数Brier", "训练期常数Brier", "误差差值", "训练期常数"])
        for key, title in (("large", "大盘股"), ("unseen", "大盘股预留子集"), ("medium", "中盘股")):
            for day in periods[key]:
                writer.writerow([title, *(day[x] for x in ("signal", "n", "score", "down", "auc", "coarse",
                                                          "lead", "brier", "base", "loss")), summary["prior"]])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    save(args.archive, args.output)
