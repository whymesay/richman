"""Read-only challenger. Never replaces consensus-v1 or fits on a user's archive."""

from datetime import date
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, FiniteFloat, ValidationError

from .equity_composite import Timeline
from .equity_downside import FACTORS, TEST_START, FrozenModel, features
from .equity_outlook import Direction
from .models import SnapshotId

ARTIFACT = Path(__file__).with_name("equity_downside_model.json")
MODEL_SHA = "c5d48edd471ded4970777cca37de3c4ec976c16a1d6f053211d8f919fd96f7e7"


class Driver(BaseModel):
    name: str
    effect: FiniteFloat


class Experiment(BaseModel):
    rule: Literal["downside-v2"]
    modelId: SnapshotId
    trainedThrough: date
    sessionDate: date
    horizon: Literal[20] = 20
    direction: Direction
    score: FiniteFloat = Field(ge=0, le=1)
    bullBelow: FiniteFloat
    bearAbove: FiniteFloat
    drivers: list[Driver]


@lru_cache(maxsize=1)
def artifact() -> tuple[str, FrozenModel] | None:
    """A deployment loads a single set of weights. No fallback or live retraining."""
    try:
        raw = ARTIFACT.read_bytes()
        # A replacement could still be a valid model while having no connection
        # to the frozen history shown alongside each prediction.
        if sha256(raw).hexdigest() != MODEL_SHA:
            return None
        return MODEL_SHA, FrozenModel.model_validate_json(raw)
    except (OSError, ValidationError):
        return None


def experimental_call(line: Timeline, expected: date) -> Experiment | None:
    if (line.history.source != "yfinance" or line.history.through != expected or expected < TEST_START
            or not line.benchmark or line.benchmark.through != expected):
        return None
    params = artifact()
    if not params or not (vector := features(line, len(line.calendar) - 1)):
        return None
    version, model = params
    score, side, effects = model.predict(vector)
    # These are contributions to the logit, not percentage-point chances.
    ordered = sorted(zip(FACTORS, effects, strict=True), key=lambda p: abs(p[1]), reverse=True)
    return Experiment(
        rule=model.rule, modelId=version, trainedThrough=model.trainedThrough, sessionDate=expected,
        direction=side, score=score, bullBelow=model.bullBelow, bearAbove=model.bearAbove,
        drivers=[Driver(name=k, effect=v) for k, v in ordered[:3] if abs(v) > 1e-10],
    )
