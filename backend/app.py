from collections.abc import Callable
from contextlib import asynccontextmanager
from os import getenv
from typing import Any

from apprise import Apprise
from fastapi import BackgroundTasks, FastAPI, HTTPException
from fastapi.responses import PlainTextResponse
from pydantic import ValidationError

from .aihot import AIHotNews
from .alpaca_stocks import AlpacaUsEquityProvider
from .cloud import InvalidCloudBrief, InvalidCloudEvidence, OpenAIBrief
from .crypto import CryptoMarketProvider
from .demo import DemoUsEquityProvider, demo_brief
from .market import MarketDataProvider, overview_for
from .market_vendors import NewsVendors, equity_and_news_from_env
from .massive_stocks import MassiveUsEquityProvider
from .models import ApiError, Brief, BriefContent, BriefRequest, Instrument, Overview
from .notifications import brief_notifier_from_env, notify_brief
from .polymarket import prediction_lifespan, router as prediction_router
from .research import ResearchEngine, research_database_path
from .research_api import router as research_router
from .research_store import ResearchStore


BriefInterpreter = Callable[[Overview], BriefContent | dict[str, Any]]
demo_provider = DemoUsEquityProvider()


def create_app(
    provider: MarketDataProvider | None = None,
    interpret: BriefInterpreter | None = None,
    *,
    crypto_provider: MarketDataProvider | None = None,
    brief_notifier: Apprise | None = None,
    research_store: ResearchStore | None = None,
    research_automatic: bool = False,
    news_vendors: NewsVendors | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        try:
            async with prediction_lifespan(app), app.state.research.schedule(app.state.prediction_markets):
                yield
        finally:
            app.state.research.store.close()

    app = FastAPI(
        lifespan=lifespan,
        title="Richman Research API",
        version="0.1.0",
        description="Local research API for US stocks, crypto and prediction markets with optional OpenAI brief generation.",
    )
    market_provider = demo_provider if provider is None else provider
    interpreter = interpret if interpret is not None else OpenAIBrief.from_env() or demo_brief
    providers = (market_provider,) if crypto_provider is None else (market_provider, crypto_provider)
    instruments = {instrument.id: (instrument, feed) for feed in providers for instrument in feed.instruments()}
    aihot = AIHotNews.from_env() if news_vendors is None else None
    not_found = {"model": ApiError, "description": "Unknown instrument (instrument_not_found)."}

    def current_overview(instrument_id: str) -> Overview:
        entry = instruments.get(instrument_id)
        if entry is None:
            raise HTTPException(status_code=404, detail="instrument_not_found")
        instrument, feed = entry
        if news_vendors is not None:
            if isinstance(feed, (AlpacaUsEquityProvider, MassiveUsEquityProvider)):
                data = feed.snapshot(instrument_id, include_news=False)
            else:
                data = feed.snapshot(instrument_id)
            return overview_for(instrument, news_vendors.apply(instrument, data))
        data = feed.snapshot(instrument_id)
        if aihot is not None:
            data = aihot.apply(instrument_id, data)
        return overview_for(instrument, data)

    def overview_from(instrument_id: str, vendor: str) -> Overview | None:
        instrument, feed = instruments[instrument_id]
        load = getattr(feed, "snapshot_from", None)
        data = load(instrument_id, vendor) if load else None
        return overview_for(instrument, data) if data is not None else None

    @app.get("/api/v1/instruments", tags=["Research"], summary="List supported instruments")
    def list_instruments() -> list[Instrument]:
        return [instrument for instrument, _ in instruments.values()]

    @app.get(
        "/api/v1/instruments/{id}/overview", tags=["Research"], summary="Get a daily research snapshot",
        responses={404: not_found},
    )
    def get_overview(id: str) -> Overview:
        return current_overview(id)

    @app.post(
        "/api/v1/instruments/{id}/brief", tags=["Research"], summary="Generate a brief with verified citations",
        responses={
            404: not_found,
            409: {"model": ApiError, "description": "Snapshot changed (snapshot_changed). Refresh the overview."},
            502: {"model": ApiError, "description": "Invalid brief (invalid_brief) or citation (invalid_evidence)."},
            503: {"model": ApiError, "description": "Interpreter unavailable (brief_unavailable)."},
        },
    )
    def create_brief(id: str, request: BriefRequest, background_tasks: BackgroundTasks) -> Brief:
        overview = current_overview(id)
        if request.snapshotId != overview.snapshotId:
            raise HTTPException(status_code=409, detail="snapshot_changed")
        evidence_ids = {evidence.id for evidence in overview.evidence}
        try:
            content = BriefContent.model_validate(interpreter(overview))
        except InvalidCloudEvidence:
            raise HTTPException(status_code=502, detail="invalid_evidence") from None
        except (ValidationError, InvalidCloudBrief):
            raise HTTPException(status_code=502, detail="invalid_brief") from None
        except (ConnectionError, TimeoutError) as error:
            raise HTTPException(status_code=503, detail="brief_unavailable") from error
        for item in (*content.observations, *content.risks, *content.nextChecks):
            if not evidence_ids.issuperset(item.evidenceIds):
                raise HTTPException(status_code=502, detail="invalid_evidence")
        brief = Brief(snapshotId=overview.snapshotId, **content.model_dump())
        if brief_notifier is not None:
            background_tasks.add_task(notify_brief, brief_notifier, overview.instrument.id)
        return brief

    @app.get(
        "/api/v1/demo/news/{news_id}", tags=["Demo"], summary="Read a synthetic news article",
        response_class=PlainTextResponse,
        responses={404: {"model": ApiError, "description": "Unknown demo article (article_not_found)."}},
    )
    def read_demo_article(news_id: str) -> str:
        article = demo_provider.articles.get(news_id)
        if article is None:
            raise HTTPException(status_code=404, detail="article_not_found")
        news = article.news
        return f"{news.title}\n{news.publisher} · {news.publishedAt.isoformat()}\n\n{article.body}\n"

    intraday = getattr(market_provider, "intraday_price", None)
    app.state.research = ResearchEngine(research_store or ResearchStore(),
                                        {item.id: item for item, _ in instruments.values()},
                                        current_overview, automatic=research_automatic, intraday=intraday, overview_from=overview_from,
                                        minute_closes=getattr(crypto_provider, "minute_closes", None))
    app.include_router(prediction_router)
    app.include_router(research_router)
    return app


def create_app_from_env() -> FastAPI:
    provider, news_vendors = equity_and_news_from_env()
    return create_app(
        provider=provider,
        crypto_provider=CryptoMarketProvider.from_env(),
        brief_notifier=brief_notifier_from_env(),
        research_store=ResearchStore(research_database_path()),
        research_automatic=getenv("RICHMAN_RESEARCH_AUTO", "1") == "1",
        news_vendors=news_vendors,
    )


app = create_app_from_env()
