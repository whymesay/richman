import asyncio
import csv
import re
from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from io import StringIO
from statistics import median
from typing import Literal

from exchange_calendars import get_calendar
from httpx import AsyncClient, HTTPError
from pydantic import BaseModel, FiniteFloat, HttpUrl

from .market import NEW_YORK
from .models import SourceMeta, UtcDatetime


# BLS archived original release dates, 08:30 ET. Archive: https://www.bls.gov/bls/news-release/cpi.htm
# shortcut: fixed to the audited three-year sample, extend the index when changing the study window.
_RELEASE_DAYS = (
    ("2023-11", "2023-12-12"),
    ("2023-12", "2024-01-11"),
    ("2024-01", "2024-02-13"),
    ("2024-02", "2024-03-12"),
    ("2024-03", "2024-04-10"),
    ("2024-04", "2024-05-15"),
    ("2024-05", "2024-06-12"),
    ("2024-06", "2024-07-11"),
    ("2024-07", "2024-08-14"),
    ("2024-08", "2024-09-11"),
    ("2024-09", "2024-10-10"),
    ("2024-10", "2024-11-13"),
    ("2024-11", "2024-12-11"),
    ("2024-12", "2025-01-15"),
    ("2025-01", "2025-02-12"),
    ("2025-02", "2025-03-12"),
    ("2025-03", "2025-04-10"),
    ("2025-04", "2025-05-13"),
    ("2025-05", "2025-06-11"),
    ("2025-06", "2025-07-15"),
    ("2025-07", "2025-08-12"),
    ("2025-08", "2025-09-11"),
    ("2025-09", "2025-10-24"),
    ("2025-12", "2026-01-13"),
    ("2026-01", "2026-02-13"),
    ("2026-02", "2026-03-11"),
    ("2026-03", "2026-04-10"),
    ("2026-04", "2026-05-12"),
    ("2026-05", "2026-06-10"),
    ("2026-06", "2026-07-14"),
    ("2026-07", "2026-08-12"),
    ("2026-08", "2026-09-11"),
    ("2026-09", "2026-10-14"),
    ("2026-10", "2026-11-10"),
)
_CLOSE = re.compile(r"[0-9]{1,12}(?:\.[0-9]{1,12})?")
_RELEASES = tuple((month, date.fromisoformat(day)) for month, day in _RELEASE_DAYS)
_KIBOT_URL = "https://api.kibot.com/"
_SYMBOLS = ("SOXX", "QQQ")
_MAX_BYTES = 128 * 1024

CpiHorizon = Literal[0, 1, 5]
_HORIZONS: tuple[CpiHorizon, ...] = (0, 1, 5)


class CpiSourceStatus(SourceMeta):
    missingSessions: int | None = None


class CpiExcludedRelease(BaseModel):
    referenceMonth: str
    reason: str
    url: HttpUrl


class CpiWindowReturn(BaseModel):
    horizon: CpiHorizon
    soxxReturnRatio: FiniteFloat
    qqqReturnRatio: FiniteFloat
    excessReturnRatio: FiniteFloat


class CpiSample(BaseModel):
    referenceMonth: str
    releasedAt: UtcDatetime
    url: HttpUrl
    sessionDates: list[date]
    returns: list[CpiWindowReturn]


class CpiSummary(BaseModel):
    horizon: CpiHorizon
    medianSoxxReturnRatio: FiniteFloat
    medianQqqReturnRatio: FiniteFloat
    medianExcessReturnRatio: FiniteFloat
    wins: int


class CpiStudyResult(BaseModel):
    expectedSamples: int
    samples: list[CpiSample]
    summaries: list[CpiSummary]
    excludedReleases: list[CpiExcludedRelease]
    missingQuoteMonths: list[str]
    sources: list[CpiSourceStatus]


_EXCLUDED_RELEASES = (
    CpiExcludedRelease(
        referenceMonth="2025-10", reason="联邦政府停摆期间缺少总体 CPI 初值。",
        url=HttpUrl("https://www.bls.gov/cpi/additional-resources/2025-federal-government-shutdown-impact-cpi-faq.htm"),
    ),
    CpiExcludedRelease(
        referenceMonth="2025-11", reason="BLS 公告提供 9 月至 11 月累计变动，缺少可比的单月环比初值。",
        url=HttpUrl("https://www.bls.gov/news.release/archives/cpi_12182025.htm"),
    ),
)
_BLS_STATUS = CpiSourceStatus(
    source="bls:cpi", status="fresh", fetchedAt=None, venue="内置公告索引",
    through=datetime.combine(_RELEASES[-1][1], time(8, 30), NEW_YORK),
)


async def _kibot_closes(
    client: AsyncClient, symbol: str, start: date, end: date, sessions: set[date],
) -> dict[date, Decimal] | None:
    # Kibot defaults to split- and cash-dividend-adjusted data.
    params = {"action": "history", "symbol": symbol, "interval": "daily", "user": "guest", "password": "guest",
              "startdate": start.strftime("%m/%d/%Y"), "enddate": end.strftime("%m/%d/%Y")}
    try:
        content = bytearray()
        async with asyncio.timeout(20), client.stream("GET", _KIBOT_URL, params=params) as response:
            response.raise_for_status()
            if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                return None
            async for chunk in response.aiter_bytes():
                if len(content) + len(chunk) > _MAX_BYTES:
                    return None
                content.extend(chunk)
        body = content.decode("utf-8-sig").strip()
        # Kibot also reports API errors in HTTP 200 response bodies.
        if body.startswith("405 Data Not Found"):
            return {}
        closes = {}
        for row in csv.reader(StringIO(body), strict=True):
            if len(row) != 6 or not _CLOSE.fullmatch(row[4]):
                return None
            session = datetime.strptime(row[0], "%m/%d/%Y").date()
            close = Decimal(row[4])
            if session not in sessions or session in closes or close <= 0:
                return None
            closes[session] = close
        return closes if body else None
    except (HTTPError, TimeoutError, ValueError, csv.Error):
        return None


class CpiReplay:
    def __init__(self):
        self.sources = [_BLS_STATUS, *(
            CpiSourceStatus(source=f"kibot:{symbol}", status="empty", fetchedAt=None, through=None, venue="拆股与分红复权")
            for symbol in _SYMBOLS
        )]

    async def run(self, now: Callable[[], datetime]) -> CpiStudyResult:
        calendar = get_calendar("XNAS", start=_RELEASES[0][1] - timedelta(days=7), end=_RELEASES[-1][1] + timedelta(days=14))
        windows = [
            [session.date() for session in calendar.sessions_window(calendar.previous_session(day), 7)]
            for _, day in _RELEASES
        ]
        start, end = windows[0][0], windows[-1][-1]
        sessions = {session.date() for session in calendar.sessions_in_range(start, end)}
        async with AsyncClient(timeout=12, headers={"Accept": "text/csv,text/plain", "Accept-Encoding": "identity"}) as client:
            quotes = await asyncio.gather(*(_kibot_closes(client, symbol, start, end, sessions) for symbol in _SYMBOLS))

        required = {session for window in windows for session in window}
        fetched = now()
        sources = [_BLS_STATUS]
        for symbol, closes in zip(_SYMBOLS, quotes, strict=True):
            sources.append(CpiSourceStatus(
                source=f"kibot:{symbol}", venue="拆股与分红复权",
                status="unavailable" if closes is None else "fresh" if closes else "empty",
                fetchedAt=fetched if closes is not None else None,
                through=calendar.session_close(max(closes)).to_pydatetime() if closes else None,
                missingSessions=len(required - closes.keys()) if closes is not None else None,
            ))

        soxx, qqq = (closes if closes is not None else {} for closes in quotes)
        samples, missing = [], []
        moves = {horizon: [] for horizon in _HORIZONS}
        for (month, day), window in zip(_RELEASES, windows, strict=True):
            if any(session not in soxx or session not in qqq for session in window):
                missing.append(month)
                continue
            returns = []
            base_soxx, base_qqq = soxx[window[0]], qqq[window[0]]
            for horizon in _HORIZONS:
                target = window[horizon + 1]
                soxx_return = soxx[target] / base_soxx - 1
                qqq_return = qqq[target] / base_qqq - 1
                excess = soxx_return - qqq_return
                moves[horizon].append((soxx_return, qqq_return, excess))
                returns.append(CpiWindowReturn(horizon=horizon, soxxReturnRatio=soxx_return,
                                               qqqReturnRatio=qqq_return, excessReturnRatio=excess))
            samples.append(CpiSample(
                referenceMonth=month, releasedAt=datetime.combine(day, time(8, 30), NEW_YORK),
                url=HttpUrl(f"https://www.bls.gov/news.release/archives/cpi_{day:%m%d%Y}.htm"),
                sessionDates=window, returns=returns,
            ))

        summaries = []
        for horizon, values in moves.items():
            if values:
                s, q, excess = zip(*values, strict=True)
                summaries.append(CpiSummary(
                    horizon=horizon, medianSoxxReturnRatio=median(s), medianQqqReturnRatio=median(q),
                    medianExcessReturnRatio=median(excess), wins=sum(value > 0 for value in excess),
                ))
        result = CpiStudyResult(expectedSamples=len(windows), samples=samples, summaries=summaries,
                                excludedReleases=list(_EXCLUDED_RELEASES), missingQuoteMonths=missing, sources=sources)
        self.sources = sources
        return result
