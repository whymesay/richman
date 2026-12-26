import asyncio
from collections.abc import Callable
from contextlib import aclosing, asynccontextmanager
from datetime import datetime
from functools import lru_cache, partial
from logging import LogRecord, getLogger
from sqlite3 import DatabaseError
from threading import Lock
from typing import Annotated, Any, Literal

from apprise import Apprise
from fastapi import BackgroundTasks, FastAPI, HTTPException, Query, WebSocket
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import PlainTextResponse
from httpx import URL
from pydantic import ValidationError

from .cloud import InvalidCloudBrief, InvalidCloudEvidence, OpenAIBrief
from .credentials import ApiCredential, CredentialStore
from .equity_directory import DirectoryResults, DirectoryUnavailable, EquityDirectory, ListingSelection
from .equity_outlook import InstrumentOverview, equity_outlook
from .feed_preferences import FeedPreferences
from .integrations import Integrations
from .crypto import CryptoMarketProvider
from .demo import DemoUsEquityProvider, demo_brief
from .live import FeedInactive, FeedUnavailable, relay_live
from .market import US_EQUITY_INSTRUMENTS, EquityCatalog, IntradayPrice, MarketDataProvider, overview_for
from .market_board import BoardHistory, MarketBoard, board_rows
from .market_live import CryptoQuotes, EquityQuotes
from .news_content import capture_market
from .market_vendors import NewsVendors, equity_and_news_from_env, price_snapshot
from .models import ApiError, Brief, BriefContent, BriefRequest, ExtendedQuote, Instrument, IntradaySeries, LatestQuote, Overview
from .notifications import configured_brief_notifier, notify_brief
from .polymarket import prediction_lifespan, router as prediction_router
from .research import ResearchEngine, public_database_path, research_database_path
from .research_analysis import BENCHMARK_ID
from .research_api import router as research_router
from .research_autopilot import router as autopilot_router
from .company_api import router as company_router
from .polymarket_tracking_api import router as tracking_markets_router
from .research_alerts_api import router as alerts_router
from .research_claude_api import router as claude_router
from .research_alert_impact import router as impact_router
from .research_radar_api import router as radar_router
from .research_cashflow_api import router as cashflow_router
from .research_wealth_api import router as wealth_router
from .research_boards import router as boards_router
from .research_quality import router as quality_router
from .research_screener import ScreenerRow
from .research_store import ResearchStore
from .research_push import WebPushService
from .research_market_push import router as market_push_router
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
        self.board_history = BoardHistory()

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
                try:
                    await app.state.agent_tasks.start()
                    yield
                finally:
                    await app.state.agent_tasks.close()
        finally:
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
        with app.state.research.news_archive.collecting():
            return load_overview(instrument_id, resolve_market())

    def load_overview(instrument_id: str, market: _InstrumentProviders, *, remember: bool = False) -> Overview:
        entry = market.instruments.get(instrument_id)
        if entry is None:
            raise HTTPException(status_code=404, detail="instrument_not_found")
        instrument, feed = entry
        aihot = app.state.research.aihot_news
        if market.news is not None:
            data = market.news.apply(instrument, price_snapshot(feed, instrument_id), aihot)
        else:
            data = feed.snapshot(instrument_id)
            if aihot is not None:
                data = aihot.apply(instrument_id, data)
        for article in data.news:
            capture_market(article, data.news_meta.source, instrument_id)
        if (remember and data.market_meta.source == "demo" and data.news_meta.source == "demo"
                and isinstance(feed, DemoUsEquityProvider)):
            return market.board_history.fixture(instrument, data)
        overview = overview_for(instrument, data)
        if remember:
            market.board_history.remember(overview, app.state.research.now())
        return overview

    def overview_from(instrument_id: str, vendor: str) -> Overview | None:
        instrument, feed = resolve_market().instruments[instrument_id]
        load = getattr(feed, "snapshot_from", None)
        data = load(instrument_id, vendor) if load else None
        return overview_for(instrument, data) if data is not None else None

    @app.get("/api/v1/instruments", tags=["Research"], summary="List supported instruments")
    def list_instruments() -> list[Instrument]:
        return list(app.state.research.instruments.values())

    @app.get("/api/v1/instruments/board", tags=["Research"], summary="Browse local instruments and completed daily prices")
    def market_board(asset_class: Annotated[Literal["equity", "crypto"], Query(alias="assetClass")]) -> MarketBoard:
        engine = app.state.research
        now = engine.now()
        catalog = {item.id: item for item in engine.instruments.values() if item.assetClass == asset_class}
        watched = [key for key in engine._watched_assets() if key in catalog]
        demo = demo_data_enabled()
        # Browsing the directory must not collect news or fetch one full overview
        # per symbol. Only the visible page will subscribe to current quotes.
        if demo:
            snapshots = {}
            for key, (item, feed) in initial_market.instruments.items():
                if key in catalog and (isinstance(feed, DemoUsEquityProvider) or
                                       isinstance(feed, CryptoMarketProvider) and feed.has_demo_data(key)):
                    snapshots[key] = initial_market.board_history.fixture(item, feed.snapshot(key))
            rows = board_rows(catalog, snapshots, now)
        else:
            history = resolve_market().board_history
            rows = history.archived_rows(engine.store, catalog, now)
            history.enrich(rows, now)
        return MarketBoard(assetClass=asset_class, dataMode="demo" if demo else "live", watched=watched,
                           freshnessCheckedAt=now, rows=rows)

    @app.get("/api/v1/instruments/directory", tags=["Research"], summary="Find additional US listings by ticker or name",
             responses={503: {"model": ApiError, "description": "US symbol directory unavailable."}})
    def search_directory(q: str = Query(min_length=1, max_length=80)) -> DirectoryResults:
        if directory is None or not integrations.directory_enabled:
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
        if directory is None or store.read_only or not integrations.directory_enabled:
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
    def get_overview(id: str) -> InstrumentOverview:
        market = resolve_market()
        with app.state.research.news_archive.collecting():
            overview = load_overview(id, market, remember=True)
        # Resolve local reader links after collection commits. They never enter model input or the snapshot hash.
        if overview.newsMeta.source != "demo" and overview.news:
            overview.archivedNews = app.state.research.news_archive.links(overview.news)
        now = app.state.research.now()
        # Benchmark context is optional. Never trigger a second upstream request
        # or put a locally derived view into the archived/cloud snapshot.
        benchmark = None
        if overview.instrument.assetClass == "equity" and id != BENCHMARK_ID and overview.bars:
            if overview.marketMeta.source == "demo":
                feed = market.equity
                if isinstance(feed, DemoUsEquityProvider) and BENCHMARK_ID in app.state.research.instruments:
                    benchmark = market.board_history.fixture(
                        app.state.research.instruments[BENCHMARK_ID], feed.snapshot(BENCHMARK_ID),
                    )
            elif not demo_data_enabled():
                try:
                    benchmark = market.board_history.benchmark(now) or store.snapshot(BENCHMARK_ID)
                except (ValidationError, DatabaseError):
                    getLogger(__name__).warning("Optional benchmark archive unavailable")
        outlook = equity_outlook(overview, benchmark, now)
        app.state.research.opinion_references.remember(overview, outlook)
        return InstrumentOverview(**dict(overview), outlook=outlook)

    @app.get(
        "/api/v1/instruments/{id}/daily", tags=["Research"], summary="Look up completed daily closes without news",
        responses={404: not_found},
    )
    def get_daily_prices(id: str) -> ScreenerRow | None:
        market = resolve_market()
        entry = market.instruments.get(id)
        if entry is None:
            raise HTTPException(status_code=404, detail="instrument_not_found")
        if demo_data_enabled():
            return None
        instrument, feed = entry
        overview = overview_for(instrument, price_snapshot(feed, id))
        return market.board_history.remember(overview, app.state.research.now())

    @app.get(
        "/api/v1/instruments/{id}/intraday", tags=["Research"], summary="Get completed intraday prices for one session",
        responses={404: not_found},
    )
    def get_intraday(id: str) -> IntradaySeries | None:
        entry = resolve_market().instruments.get(id)
        if entry is None:
            raise HTTPException(status_code=404, detail="instrument_not_found")
        instrument, feed = entry
        load = getattr(feed, "intraday_series", None)
        return load(instrument) if load is not None else None

    @app.get(
        "/api/v1/instruments/{id}/quote", tags=["Research"], summary="Get the latest instrument quote",
        responses={404: not_found},
    )
    async def get_quote(
        id: str, extended: Annotated[bool, Query(
            description="Prefer a current US premarket or after-hours snapshot or completed minute when available.",
        )] = False,
    ) -> ExtendedQuote | LatestQuote | None:
        market = await run_in_threadpool(resolve_market)
        entry = market.instruments.get(id)
        if entry is None:
            raise HTTPException(status_code=404, detail="instrument_not_found")
        instrument, feed = entry
        if extended and instrument.assetClass != "crypto":
            read_extended = getattr(feed, "extended_quote", None)
            if read_extended is not None and (price := await run_in_threadpool(read_extended, instrument)) is not None:
                return price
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
                cached = getattr(feed, "cached_session", None)
                upstream = pool.updates(instrument.symbol, order=equity_order,
                                        cached_session=partial(cached, instrument) if cached else None)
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
        automatic=research_automatic, intraday=intraday, overview_from=overview_from, quote_reader=get_quote,
        minute_closes=minute_closes, credentials=credential_store, feed_preferences=feed_preferences, integrations=integrations,
        web_push=app.state.web_push,
    )
    if market_services is not None and not demo_data_enabled() and not store.read_only:
        from .research_agent_acquisition import Acquisition
        app.state.research.acquisition = Acquisition(app.state.research)
    app.state.agent_tasks = ResearchTaskManager(
        lambda: app.state.research,
        lambda: getattr(app.state, "prediction_markets", None),
        app.state.research.store,
        clock=lambda: app.state.research.now(),
        model_getter=lambda: app.state.research.local_model or app.state.research.acp_agent_model,
    )
    app.include_router(tracking_markets_router)
    app.include_router(prediction_router)
    app.include_router(research_router)
    app.include_router(autopilot_router)
    app.include_router(market_push_router)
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
    directory = EquityDirectory(catalog) if not demo_data_enabled() else None

    @lru_cache(maxsize=1)
    def configure_market(alpaca: ApiCredential, massive_key: str, alpha_key: str, finnhub_key: str,
                         equity_order: tuple[str, ...], news_order: tuple[str, ...],
                         crypto_order: tuple[str, ...]) -> _InstrumentProviders:
        provider, news = equity_and_news_from_env(
            alpaca_key_id=alpaca.key, alpaca_secret_key=alpaca.secret, massive_key=massive_key, alpha_key=alpha_key,
            finnhub_key=finnhub_key, equity_order=equity_order, news_order=news_order, catalog=catalog,
        )
        crypto = CryptoMarketProvider.from_env(massive_key=massive_key, alpha_key=alpha_key, order=crypto_order)
        return _InstrumentProviders(provider, crypto, news)

    def market_services() -> _InstrumentProviders:
        return configure_market(credential_store.get("alpaca"), credential_store.get("massive").key,
                                credential_store.get("alpha_vantage").key, credential_store.get("finnhub").key,
                                *preferences.market_orders())

    return create_app(
        credentials=credential_store,
        market_services=market_services,
        directory=directory,
        integrations=integrations,
        research_store=store,
        public_research_store=(ResearchStore(public_path)
                               if public_path is not None and public_path.resolve() != path.resolve() else None),
        feed_preferences=preferences,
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
