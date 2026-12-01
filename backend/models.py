from datetime import UTC, date, datetime
from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    NonNegativeFloat,
    PositiveFloat,
)


def as_utc(value: datetime) -> datetime:
    return value.astimezone(UTC)


UtcDatetime = Annotated[AwareDatetime, AfterValidator(as_utc)]
SnapshotId = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
IndicatorName = Literal["dayChangePct", "sma20", "sma50"]
DemoNewsPath = Annotated[str, Field(pattern=r"^/api/v1/demo/news/[a-z0-9-]+$")]


class Instrument(BaseModel):
    id: str
    symbol: str
    name: str
    mic: str | None
    currency: str
    timezone: str
    assetClass: Literal["equity", "crypto"] = "equity"
    base: str | None = None
    quote: str | None = None


class DailyBar(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)

    sessionDate: date
    open: PositiveFloat
    high: PositiveFloat
    low: PositiveFloat
    close: PositiveFloat
    volume: NonNegativeFloat


class DailyIndicators(BaseModel):
    sessionDate: date
    dayChangePct: float | None = Field(description="Percentage points, e.g. 1.25 for 1.25%.")
    sma20: float | None
    sma50: float | None


class News(BaseModel):
    id: str
    title: str
    publisher: str
    url: HttpUrl | DemoNewsPath
    publishedAt: UtcDatetime
    providerSentiment: Literal["positive", "negative", "neutral"] | None = None


class SourceMeta(BaseModel):
    source: str
    fetchedAt: UtcDatetime | None
    through: UtcDatetime | None
    status: Literal["fresh", "stale", "empty", "unavailable"]
    venue: str | None = None


class BarEvidence(BaseModel):
    id: str
    kind: Literal["bar"]
    sessionDate: date


class IndicatorEvidence(BaseModel):
    id: str
    kind: Literal["indicator"]
    sessionDate: date
    metric: IndicatorName


class NewsEvidence(BaseModel):
    id: str
    kind: Literal["news"]
    newsId: str


Evidence = Annotated[BarEvidence | IndicatorEvidence | NewsEvidence, Field(discriminator="kind")]


class OverviewData(BaseModel):
    instrument: Instrument
    bars: list[DailyBar] = Field(description="Up to 252 daily bars, oldest session first. Equity prices are split-adjusted.")
    indicators: list[DailyIndicators] = Field(description="One row per displayed bar, oldest session first. Unavailable values are null.")
    news: list[News] = Field(description="Up to 20 deduplicated articles from the seven days ending at newsMeta.fetchedAt, newest first.")
    marketMeta: SourceMeta
    newsMeta: SourceMeta


class Overview(OverviewData):
    snapshotId: SnapshotId
    evidence: list[Evidence] = Field(description="Resolve brief evidenceIds to bars, latest indicators, or news within this snapshot.")


class BriefRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    snapshotId: SnapshotId


class BriefItem(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, revalidate_instances="always")
    text: str = Field(min_length=1)
    evidenceIds: list[str] = Field(min_length=1)


class BriefContent(BaseModel):
    model_config = ConfigDict(extra="forbid", revalidate_instances="always")

    observations: list[BriefItem]
    risks: list[BriefItem]
    nextChecks: list[BriefItem]
    limitations: list[str]


class Brief(BriefContent):
    snapshotId: SnapshotId


class ApiError(BaseModel):
    detail: str
