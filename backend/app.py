import asyncio
from collections.abc import Callable
from contextlib import aclosing, asynccontextmanager
from datetime import datetime
from functools import lru_cache
from logging import LogRecord, getLogger
from threading import Lock
from typing import Any

from apprise import Apprise
from fastapi import BackgroundTasks, FastAPI, HTTPException, Query, WebSocket
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import PlainTextResponse
from httpx import URL
from pydantic import ValidationError

from .aihot import AIHotNews
from .alpaca_stocks import AlpacaUsEquityProvider
from .cloud import InvalidCloudBrief, InvalidCloudEvidence, OpenAIBrief
from .credentials import ApiCredential, CredentialStore
from .equity_directory import DirectoryResults, DirectoryUnavailable, EquityDirectory, ListingSelection
from .feed_preferences import FeedPreferences
from .integrations import Integrations
from .crypto import CryptoMarketProvider
from .demo import DemoUsEquityProvider, demo_brief
from .live import FeedInactive, FeedUnavailable, relay_live
from .market import US_EQUITY_INSTRUMENTS, EquityCatalog, IntradayPrice, MarketDataProvider, overview_for
from .market_live import CryptoQuotes, EquityQuotes
from .market_vendors import NewsVendors, equity_and_news_from_env
from .massive_stocks import MassiveUsEquityProvider
from .models import ApiError, Brief, BriefContent, BriefRequest, Instrument, LatestQuote, Overview
from .notifications import configured_brief_notifier, notify_brief
from .polymarket import prediction_lifespan, router as prediction_router
from .research import ResearchEngine, public_database_path, research_database_path
from .research_api import router as research_router
from .research_autopilot import router as autopilot_router
from .company_api import router as company_router
from .research_alerts_api import router as alerts_router
from .research_claude_api import router as claude_router
from .research_alert_impact import router as impact_router
from .research_radar_api import router as radar_router
from .research_cashflow_api import router as cashflow_router
from .research_wealth_api import router as wealth_router
from .research_boards import router as boards_router
from .research_quality import router as quality_router
from .research_store import ResearchStore
from .research_push import WebPushService
from .research_agent_acp import ACPResearchModel
from .research_tasks import ResearchTaskManager
from .vendor_config import demo_data_enabled


BriefInterpreter = Callable[[Overview], BriefContent | dict[str, Any]]


@lru_cache(maxsize=1)
def _demo_provider() -> DemoUsEquityProvider:
    return DemoUsEquityProvider()


class _InstrumentProviders:
    def __init__(self, equity: MarketDataProvider | None, crypto: MarketDataProvider | None, news: NewsVendors | None):
        if equity is None and demo_data_enabled():
            equity = _demo_provider()
        self.equity = equity
        self.crypto = crypto
        self.news = news

    @property
    def instruments(self) -> dict[str, tuple[Instrument, MarketDataProvider]]:
        providers = (feed for feed in (self.equity, self.crypto) if feed is not None)
        return {instrument.id: (instrument, feed) for feed in providers for instrument in feed.instruments()}


def create_app(
    provider: MarketDataProvider | None = None,
    interpret: BriefInterpreter | None = None,
    *,
    crypto_provider: MarketDataProvider | None = None,
    brief_notifier: Apprise | None = None,
    research_store: ResearchStore | None = None,
    public_research_store: ResearchStore | None = None,
    research_automatic: bool = False,
    news_vendors: NewsVendors | None = None,
    credentials: CredentialStore | None = None,
    integrations: Integrations | None = None,
    market_services: Callable[[], _InstrumentProviders] | None = None,
    feed_preferences: FeedPreferences | None = None,
    directory: EquityDirectory | None = None,
    web_push: WebPushService | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        try:
            async with prediction_lifespan(app), app.state.research.schedule(app.state.prediction_markets):
                await app.state.agent_tasks.start()
                yield
        finally:
            await app.state.agent_tasks.close()
            app.state.research.store.close()
            if app.state.research.public_store is not app.state.research.store:
                app.state.research.public_store.close()

    app = FastAPI(
        lifespan=lifespan,
        title="Richman Research API",
        version="0.1.0",
        description="Local research API for US stocks, crypto and prediction markets with optional OpenAI brief generation.",
    )
    store = research_store if research_store is not None else ResearchStore()
    credential_store = credentials if credentials is not None else CredentialStore(store.path)
    integrations = integrations or Integrations(credential_store, automatic=research_automatic)
    app.state.credentials = credential_store
    app.state.web_push = web_push if web_push is not None else WebPushService(store)
    if market_services is None:
        fixed = _InstrumentProviders(provider, crypto_provider, news_vendors)
        resolve_market = lambda: fixed
    else:
        resolve_market = market_services
    initial_market = resolve_market()
    # Keep the shared subscription bounded. Added symbols subscribe only when their detail is visible.
    base_symbols = {item.symbol for item in US_EQUITY_INSTRUMENTS}
    shared_symbols = tuple(item.symbol for item, _ in initial_market.instruments.values()
                           if item.assetClass == "equity" and item.symbol in base_symbols)
    equity_quotes = EquityQuotes(shared_symbols, credential_store)
    crypto_quotes = CryptoQuotes()

    @lru_cache(maxsize=16)
    def extra_quotes(symbol: str) -> EquityQuotes:
        return EquityQuotes((symbol,), credential_store)

    listing_lock = Lock()
    not_found = {"model": ApiError, "description": "Unknown instrument (instrument_not_found)."}

    def current_overview(instrument_id: str) -> Overview:
        market = resolve_market()
        entry = market.instruments.get(instrument_id)
        if entry is None:
            raise HTTPException(status_code=404, detail="instrument_not_found")
        instrument, feed = entry
        if market.news is not None:
            if isinstance(feed, (AlpacaUsEquityProvider, MassiveUsEquityProvider)):
                data = feed.snapshot(instrument_id, include_news=False)
            else:
                data = feed.snapshot(instrument_id)
            return overview_for(instrument, market.news.apply(instrument, data))
        data = feed.snapshot(instrument_id)
        if aihot := AIHotNews.available(integrations.values):
            data = aihot.apply(instrument_id, data)
        return overview_for(instrument, data)

    def overview_from(instrument_id: str, vendor: str) -> Overview | None:
        instrument, feed = resolve_market().instruments[instrument_id]
        load = getattr(feed, "snapshot_from", None)
        data = load(instrument_id, vendor) if load else None
        return overview_for(instrument, data) if data is not None else None

    @app.get("/api/v1/instruments", tags=["Research"], summary="List supported instruments")
    def list_instruments() -> list[Instrument]:
        return list(app.state.research.instruments.values())

    @app.get("/api/v1/instruments/directory", tags=["Research"], summary="Find additional US listings by ticker or name",
             responses={503: {"model": ApiError, "description": "US symbol directory unavailable."}})
    def search_directory(q: str = Query(min_length=1, max_length=80)) -> DirectoryResults:
        if directory is None:
            return DirectoryResults(source="none", asOf=None, matches=[])
        if not q.strip():
            raise HTTPException(422, "invalid_instrument_query")
        try:
            return directory.find(q)
        except DirectoryUnavailable as error:
            raise HTTPException(503, "instrument_directory_unavailable") from error

    @app.post("/api/v1/instruments/directory", tags=["Research"], summary="Save a verified listing in the local catalog",
              responses={404: not_found, 409: {"model": ApiError, "description": "Directory disabled or listing changed."},
                         503: {"model": ApiError, "description": "US symbol directory unavailable."}})
    def add_instrument(selection: ListingSelection) -> Instrument:
        if directory is None or store.read_only:
            raise HTTPException(409, "instrument_directory_disabled")
        with listing_lock:
            existing = app.state.research.instruments.get(selection.instrumentId)
            if existing is not None:
                if existing.name != selection.name:
                    raise HTTPException(409, "instrument_listing_changed")
                return existing
            try:
                item = directory.lookup(selection.instrumentId)
            except DirectoryUnavailable as error:
                raise HTTPException(503, "instrument_directory_unavailable") from error
            if item is None:
                raise HTTPException(404, "instrument_not_found")
            if item.name != selection.name or any(i.symbol == item.symbol for i in directory.catalog.instruments()):
                raise HTTPException(409, "instrument_listing_changed")
            if store.save_instrument(item) != item:
                raise HTTPException(409, "instrument_listing_changed")
            directory.catalog.include(item)
            app.state.research.instruments = app.state.research.instruments | {item.id: item}
            return item

    @app.get(
        "/api/v1/instruments/{id}/overview", tags=["Research"], summary="Get a daily research snapshot",
        responses={404: not_found},
    )
    def get_overview(id: str) -> Overview:
        return current_overview(id)

    @app.get(
        "/api/v1/instruments/{id}/quote", tags=["Research"], summary="Get the latest instrument quote",
        responses={404: not_found},
    )
    async def get_quote(id: str) -> LatestQuote | None:
        entry = resolve_market().instruments.get(id)
        if entry is None:
            raise HTTPException(status_code=404, detail="instrument_not_found")
        instrument, feed = entry
        load = getattr(feed, "latest_quote", None)
        if load is not None:
            return await run_in_threadpool(load, instrument)
        if instrument.assetClass != "crypto" or (
            isinstance(feed, CryptoMarketProvider) and feed.has_demo_data(id)
        ):
            return None
        _, _, crypto_order = feed_preferences.market_orders() if feed_preferences else ((), (), ())
        updates = crypto_quotes.updates(instrument, order=crypto_order)
        try:
            async with asyncio.timeout(8):
                async for quote in updates:
                    return quote
        except (TimeoutError, FeedInactive, FeedUnavailable):
            return None
        finally:
            await updates.aclose()
        return None

    @app.websocket("/api/v1/live/instruments/{id}")
    async def stream_quote(socket: WebSocket, id: str) -> None:
        async def updates():
            market = await run_in_threadpool(resolve_market)
            entry = market.instruments.get(id)
            if entry is None:
                raise FeedInactive
            instrument, feed = entry
            if isinstance(feed, DemoUsEquityProvider) or (
                isinstance(feed, CryptoMarketProvider) and feed.has_demo_data(id)
            ):
                raise FeedInactive
            equity_order, _, crypto_order = feed_preferences.market_orders() if feed_preferences else ((), (), ())
            if instrument.assetClass == "crypto":
                upstream = crypto_quotes.updates(instrument, order=crypto_order)
            else:
                pool = equity_quotes if instrument.symbol in shared_symbols else extra_quotes(instrument.symbol)
                upstream = pool.updates(instrument.symbol, order=equity_order)
            async with aclosing(upstream):
                async for quote in upstream:
                    yield quote

        await relay_live(socket, updates())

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
        interpreter = interpret if interpret is not None else OpenAIBrief.from_settings(
            credential_store.get("openai").key, config=integrations.values,
        ) or demo_brief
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
        notifier = brief_notifier if brief_notifier is not None else configured_brief_notifier(integrations.values)
        if notifier is not None:
            background_tasks.add_task(notify_brief, notifier, overview.instrument.id)
        return brief

    @app.get(
        "/api/v1/demo/news/{news_id}", tags=["Demo"], summary="Read a synthetic news article",
        response_class=PlainTextResponse,
        responses={404: {"model": ApiError, "description": "Unknown demo article (article_not_found)."}},
    )
    def read_demo_article(news_id: str) -> str:
        article = _demo_provider().articles.get(news_id) if demo_data_enabled() else None
        if article is None:
            raise HTTPException(status_code=404, detail="article_not_found")
        news = article.news
        return f"{news.title}\n{news.publisher} · {news.publishedAt.isoformat()}\n\n{article.body}\n"

    def configured_intraday(instrument_id: str) -> IntradayPrice | None:
        load = getattr(resolve_market().equity, "intraday_price", None)
        return load(instrument_id) if load is not None else None

    def configured_minute_closes(instrument_id: str, start: datetime, end: datetime) -> tuple[str, float, float] | None:
        load = getattr(resolve_market().crypto, "minute_closes", None)
        return load(instrument_id, start, end) if load is not None else None

    intraday = configured_intraday if market_services is not None else getattr(initial_market.equity, "intraday_price", None)
    minute_closes = (configured_minute_closes if market_services is not None
                     else getattr(initial_market.crypto, "minute_closes", None))
    app.state.research = ResearchEngine(
        store, {item.id: item for item, _ in initial_market.instruments.values()}, current_overview,
        public_store=public_research_store,
        automatic=research_automatic, intraday=intraday, overview_from=overview_from,
        minute_closes=minute_closes, credentials=credential_store, feed_preferences=feed_preferences, integrations=integrations,
        web_push=app.state.web_push,
    )
    app.state.acp_agent_model = ACPResearchModel.from_settings(integrations.values)
    app.state.agent_tasks = ResearchTaskManager(
        lambda: app.state.research,
        lambda: getattr(app.state, "prediction_markets", None),
        app.state.research.store,
        clock=app.state.research.now,
        model_getter=lambda: app.state.research.local_model or app.state.acp_agent_model,
    )
    app.include_router(prediction_router)
    app.include_router(research_router)
    app.include_router(autopilot_router)
    app.include_router(alerts_router)
    app.include_router(wealth_router)
    app.include_router(cashflow_router)
    app.include_router(claude_router)
    app.include_router(radar_router)
    app.include_router(impact_router)
    app.include_router(boards_router)
    app.include_router(quality_router)
    app.include_router(company_router)
    return app


def create_app_from_env(*, credentials: CredentialStore | None = None) -> FastAPI:
    path = research_database_path()
    public_path = public_database_path()
    credential_store = credentials if credentials is not None else CredentialStore(path)
    # Background research is opt-in from System Settings. Environment variables
    # cannot turn the scheduler on or off.
    integrations = Integrations(credential_store, automatic=False)
    store = ResearchStore(path)
    preferences = FeedPreferences(store)
    catalog = EquityCatalog(store.added_instruments() if not demo_data_enabled() and path.exists() else ())
    directory_enabled = integrations.values.get("RICHMAN_EQUITY_DIRECTORY", "1") == "1"
    directory = EquityDirectory(catalog) if not demo_data_enabled() and directory_enabled else None

    @lru_cache(maxsize=1)
    def configure_market(alpaca: ApiCredential, massive_key: str, alpha_key: str, finnhub_key: str,
                         equity_order: tuple[str, ...], news_order: tuple[str, ...],
                         crypto_order: tuple[str, ...], aihot_url: str, aihot_queries: str) -> _InstrumentProviders:
        provider, news = equity_and_news_from_env(
            alpaca_key_id=alpaca.key, alpaca_secret_key=alpaca.secret, massive_key=massive_key, alpha_key=alpha_key,
            finnhub_key=finnhub_key, equity_order=equity_order, news_order=news_order, catalog=catalog,
            config={"RICHMAN_AIHOT_URL": aihot_url, "RICHMAN_AIHOT_QUERIES": aihot_queries},
        )
        crypto = CryptoMarketProvider.from_env(massive_key=massive_key, alpha_key=alpha_key, order=crypto_order)
        return _InstrumentProviders(provider, crypto, news)

    def market_services() -> _InstrumentProviders:
        config = integrations.values
        return configure_market(credential_store.get("alpaca"), credential_store.get("massive").key,
                                credential_store.get("alpha_vantage").key, credential_store.get("finnhub").key,
                                *preferences.market_orders(), config.get("RICHMAN_AIHOT_URL", ""),
                                config.get("RICHMAN_AIHOT_QUERIES", ""))

    return create_app(
        credentials=credential_store,
        market_services=market_services,
        directory=directory,
        integrations=integrations,
        research_store=store,
        public_research_store=(ResearchStore(public_path)
                               if public_path is not None and public_path.resolve() != path.resolve() else None),
        feed_preferences=preferences,
        research_automatic=(not demo_data_enabled()
                            and integrations.values.get("RICHMAN_RESEARCH_AUTO", "0") == "1"),
        web_push=WebPushService(store),
    )


def _redact_query_keys(record: LogRecord) -> bool:
    args = record.args
    if (isinstance(args, tuple) and len(args) > 1 and isinstance(url := args[1], URL)
            and (b"api_key=" in url.query or b"apikey=" in url.query)):
        record.args = (args[0], url.copy_with(params=url.params.remove("api_key").remove("apikey")), *args[2:])
    return True


getLogger("httpx").addFilter(_redact_query_keys)
app = create_app_from_env()
