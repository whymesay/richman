import asyncio
import logging
import re
from collections.abc import Callable
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime, time, timedelta
from os import getenv
from pathlib import Path
from threading import Lock
from time import perf_counter
from uuid import uuid4

from fastapi.concurrency import run_in_threadpool

from .aihot import AIHotNews, parse_queries
from .company_index import QualityIndex
from .credentials import ApiCredential, CredentialProvider, CredentialStore
from .crypto import CRYPTO_VENDORS, VENDORS_BY_QUOTE
from .equity_opinions import OpinionReferences
from .equity_studies import StudyIndex
from .exchange_rates import ExchangeRates
from .feed_preferences import FeedPreferences
from .integrations import IntegrationEdit, Integrations, IntegrationView, associations_for
from .market import (
    EQUITY_BAR_DELAY, NEW_YORK, IntradayPrice, current_price_session, equity_calendar, equity_hours,
    equity_window, with_archived_market,
)
from .market_vendors import EQUITY_VENDORS, NEWS_VENDORS
from .models import Instrument, Overview, SourceMeta
from .news_archive import NewsArchive
from .notifications import (
    research_notification_body, research_notifiers, research_report_base_url, send_research_notification,
)
from .polymarket import PREDICTION_VENDORS, PredictionMarkets
from .polymarket_source import DEMO_OPEN, UpstreamUnavailable
from .research_agent_acp import ACPResearchModel
from .research_agent_news import report_news
from .research_market_alerts import MarketAlerts
from .polymarket_consensus import ConsensusMonitor
from .research_trade_alerts import TradeAlerts
from .research_quote_alerts import QuoteAlerts, QuoteReader
from .research_alerts import AlertQuote, active_alerts, alert_quotes, evaluate_earnings_alerts
from .research_analysis import (
    BTC_ID, DEFAULT_ASSETS, INDEX_ID, ROLLING_PROBABILITY_SAMPLE_INTERVAL, ROLLING_PROBABILITY_WINDOW,
    assets_for, collect_news, compare, current_mark_status, event_evidence_version, event_evidence_versions, event_groups,
    find_signals, intraday_marks, key, macro_marks, material_claims, news_available_at, price_marks, probability_mark,
    probability_signal, relationships, review_theses, rule_reading, thesis_signals, thesis_statements, with_event_analysis,
)
from .research_cpi import CpiReplay
from .research_cpi_local import configured_provider
from .research_earnings_archive import EarningsArchive, EarningsCalendar
from .research_macro_sync import CpiSync, ExpectationProvider
from .research_market_inputs import btc_window_evidence, complete_set_signal, derivative_signals, derivatives
from .research_metrics import Prediction, PredictionEvaluation, evaluate_prediction, pending_prediction_status
from .research_selection import collect_selections
from .research_model import UNVERIFIED_HEADLINE, LocalResearchModel, ModelReadError, ModelReading
from .research_models import (
    Claim, EventConclusion, EvidenceItem, MarketMark, ModelDiagnostic, Monitor, MonitorDraft,
    PolymarketAssociation, Reading, ResearchPeriod, ResearchReport, Signal, SourceSettings, StoredEventAnalysis,
    StoredRun, ToolFinding, WorkspacePlan, WorkspaceResult,
)
from .research_investigation import valid_mark
from .research_numbers import market_numeric_claims
from .research_quality_capture import quality_sample
from .research_query import InvalidWorkspaceDateRange, correlation_findings, plan_workspace, research_tools, sec_findings
from .research_sources import FILING_VENDORS, MACRO_VENDORS, ResearchSources, SourceBatch, _FRED_TIMEZONE
from .research_store import ProbabilityObservation, ProbabilityWindow, ResearchConflict, ResearchStore, calendar_revision
from .research_push import WebPushService
from .vendor_config import demo_data_enabled, vendor_order


LOGGER = logging.getLogger("uvicorn.error.richman.research")
WATCH_CONDITION = re.compile(r"0x[0-9a-f]{64}", re.IGNORECASE)
DEFAULT_DB = Path.home() / ".cache/richman/research.sqlite3"


def research_database_path() -> Path:
    path = getenv("RICHMAN_RESEARCH_DB")
    if path:
        return Path(path).expanduser()
    return DEFAULT_DB if demo_data_enabled() else DEFAULT_DB.with_name("research-live.sqlite3")


def public_database_path() -> Path | None:
    path = getenv("RICHMAN_PUBLIC_RESEARCH_DB")
    return Path(path).expanduser() if path and not demo_data_enabled() else None


def next_run(task: MonitorDraft, now: datetime) -> datetime:
    if task.trigger == "intraday":
        # Anchor to the exchange open. A long job or a restart must not shift later slots.
        window = equity_window(now)
        if window.phase != "intraday":
            return window.next_open
        step = timedelta(minutes=task.intervalMinutes)
        candidate = window.opens + ((now - window.opens) // step + 1) * step
        return candidate if candidate < window.closes else window.next_open
    if task.trigger not in ("premarket", "close", "weekly"):
        tracking = task.polymarketTracking
        interval = timedelta(minutes=task.intervalMinutes)
        if tracking and tracking.mode == "rolling_hour":
            # Keep spare time for scheduler and upstream latency before the last quote leaves the window.
            interval = min(interval, ROLLING_PROBABILITY_SAMPLE_INTERVAL)
        regular = now + interval
        deadline = tracking.marketEndUtc if tracking else None
        return min(regular, deadline) if deadline else regular
    local_day = now.astimezone(NEW_YORK).date()
    calendar = equity_calendar(local_day.year)
    for day in calendar.sessions_in_range(local_day.isoformat(), (local_day + timedelta(days=12)).isoformat()):
        if task.trigger == "weekly" and calendar.next_session(day).isocalendar().week == day.isocalendar().week:
            continue
        if task.trigger == "premarket":
            candidate = calendar.session_open(day).to_pydatetime() - timedelta(minutes=30)
        else:
            delay = timedelta(minutes=25) if task.trigger == "weekly" else EQUITY_BAR_DELAY
            candidate = calendar.session_close(day).to_pydatetime() + delay
        if candidate > now:
            return candidate
    return now + timedelta(days=1)


def _missed_session(monitor: Monitor, now: datetime) -> bool:
    """A late automatic run must not turn regular trading into a premarket report."""
    if monitor.trigger not in ("premarket", "intraday", "close"):
        return False
    window = equity_window(now)
    if window.phase != monitor.trigger:
        return True
    if monitor.trigger == "premarket":
        return now < window.opens - timedelta(minutes=30)
    return monitor.trigger == "close" and window.closes <= now < window.closes + EQUITY_BAR_DELAY


def _with_fallback(batch: SourceBatch, prior: SourceBatch, now: datetime) -> SourceBatch:
    failed = {status.source for status in batch.statuses if status.status == "unavailable"}
    recovered = set()
    present = {series.id for series in batch.macro}
    today = now.astimezone(_FRED_TIMEZONE).date()
    for series in prior.macro:
        status = prior.macro_status(series.id)
        source = status.source if status else f"fred:{series.id}"
        if (series.id not in present and source in failed
                and all(point.date < today and point.vintageDate < today for point in series.observations)):
            recovered.add(source)
            batch.macro.append(series)
            present.add(series.id)
    for event in prior.calendar:
        if event.source in failed and event.date >= now.astimezone(NEW_YORK).date():
            recovered.add(event.source)
            batch.calendar.append(event)
    prior_outlooks = {doc.id: doc.material for doc in prior.documents if doc.material and doc.material.outlook}
    for document in batch.documents:
        current = document.material
        previous = prior_outlooks.get(document.id)
        if (current and current.outlook and previous and current.outlook == previous.outlook
                and not any(item.url and item.url.fragment and item.url.fragment.startswith("page=") for item in current.excerpts)):
            current.excerpts.extend(item for item in previous.excerpts
                                    if item.url and item.url.fragment and item.url.fragment.startswith("page="))
    batch.calendar.sort(key=lambda item: (item.date, item.title))
    fallback = {status.source: status for status in prior.statuses}
    batch.statuses = [fallback.get(status.source, status).model_copy(update={"status": "stale"})
                      if status.source in recovered else status for status in batch.statuses]
    return batch


class ResearchEngine:
    def __init__(
        self, store: ResearchStore, instruments: dict[str, Instrument], overview: Callable[[str], Overview], *,
        automatic: bool = False, sources: ResearchSources | None = None, clock: Callable[[], datetime] | None = None,
        intraday: Callable[[str], IntradayPrice | None] | None = None,
        overview_from: Callable[[str, str], Overview | None] | None = None,
        minute_closes: Callable[[str, datetime, datetime], tuple[str, float, float] | None] | None = None,
        credentials: CredentialStore | None = None, expectation_provider: ExpectationProvider | None = None,
        feed_preferences: FeedPreferences | None = None, integrations: Integrations | None = None,
        public_store: ResearchStore | None = None, web_push: WebPushService | None = None,
        quote_reader: QuoteReader | None = None,
    ):
        self.store = store
        self.public_store = public_store if public_store is not None else store
        self.web_push = web_push
        self.instruments = instruments
        self.overview = overview
        self.overview_from = overview_from
        self.intraday = intraday
        self.minute_closes = minute_closes
        self._automatic_default = automatic
        self._settings_changed: Callable[[], None] | None = None
        self.on_research_update: Callable[[], None] | None = None
        self.credentials = credentials if credentials is not None else CredentialStore(store.path)
        self._credential_lock = Lock()
        self.integrations = integrations or Integrations(self.credentials, automatic=automatic)
        self.feed_preferences = feed_preferences
        self.active_prediction_order: tuple[str, ...] | None = None
        self.sources = sources if sources is not None else self._configured_sources()
        self.now = clock or (lambda: datetime.now(UTC))
        offline = demo_data_enabled() or store.read_only
        self.market_alerts = MarketAlerts(self)
        self.trade_alerts = TradeAlerts(self)
        self.consensus = ConsensusMonitor(self)
        self.quote_alerts = QuoteAlerts(self, None if offline else quote_reader)
        self.news_archive = NewsArchive(store, self.integrations, lambda: self.now(), offline=offline,
                                        public_store=self.public_store)
        self.fx = self._exchange_rates()
        if not offline and expectation_provider is None:
            expectation_provider = configured_provider(lambda: self.now())
        self.cpi_sync = CpiSync(store, lambda: self.sources, lambda: self.now(),
                                offline=offline, provider=expectation_provider)
        self.cpi_replay = CpiReplay(store, self.cpi_sync, lambda: self.now())
        self.quality_index = QualityIndex()
        self.study_index = StudyIndex()
        self.opinion_references = OpinionReferences()
        self.earnings = EarningsArchive(
            store, lambda provider: self.credentials.get(provider).key, self._earnings_instruments,
            lambda: self.now(), demo=demo_data_enabled(),
        )
        self.model_lock = asyncio.Lock()
        self._apply_integrations()

    @property
    def local_impact_available(self) -> bool:
        return (not demo_data_enabled() and self.store is not self.public_store
                and (self.store.path is None or self.store.path != self.public_store.path))

    def _apply_integrations(self) -> None:
        config = self.integrations.values
        self.acquisition = None
        self.automatic = self._automatic_default if self.news_archive.offline else (
            config.get("RICHMAN_RESEARCH_AUTO", "1" if self._automatic_default else "0") == "1"
        )
        self.acp_agent_model = ACPResearchModel.from_settings(config)
        self.radar_enabled = (config.get("RICHMAN_RADAR_ENABLED") == "1"
                              and not demo_data_enabled() and not self.public_store.read_only)
        self.aihot_enabled = self.radar_enabled and config.get("aihotEnabled") == "1"
        self.aihot_news = None
        if self.aihot_enabled and (queries := config.get("RICHMAN_AIHOT_QUERIES")):
            try:
                self.aihot_news = AIHotNews(self.public_store, parse_queries(queries), self.now)
            except ValueError:
                LOGGER.warning("Invalid saved AIHOT query mapping")
        self.local_model, self.model_config_error = LocalResearchModel.from_settings(
            api_key=self.credentials.get("local_model").key, config=config,
        )
        self.notification_channels = research_notifiers(config)
        self.report_base_url = research_report_base_url(config)
        self.use_derivatives = config.get("RICHMAN_RESEARCH_DERIVATIVES") == "binance"
        self.condition = config.get("RICHMAN_RESEARCH_POLYMARKET_CONDITION", "").lower() or None
        if self.condition and not WATCH_CONDITION.fullmatch(self.condition):
            self.condition = None
        self.polymarket_associations = associations_for(config, self.instruments)
        configured = config.get("RICHMAN_RESEARCH_INSTRUMENTS", "")
        assets = [asset for value in configured.split(",") if (asset := value.strip())]
        self.default_assets = [asset for asset in DEFAULT_ASSETS if asset in self.instruments] or list(self.instruments)[:6]
        self.assets = assets or self.default_assets

    def integration_settings(self) -> IntegrationView:
        with self._credential_lock:
            return self.integrations.view(self.default_assets)

    def save_integrations(self, edit: IntegrationEdit) -> None:
        if self.store.read_only:
            raise ResearchConflict("integration_locked")
        with self._credential_lock:
            previous = self.integrations.values
            try:
                self.integrations.save(edit, self.instruments)
            finally:
                # A competing process may have committed a newer revision.
                current = self.integrations.values
                if current != previous:
                    self._apply_integrations()
                    if changed := self._settings_changed:
                        changed()
                if any(current.get(key) != previous.get(key) for key in (
                    "RICHMAN_SEC_USER_AGENT", "RICHMAN_SEC_CIKS", "RICHMAN_RESEARCH_RSS",
                )):
                    self.sources = self._configured_sources()

    def _configured_sources(self) -> ResearchSources:
        orders = self.feed_preferences.orders if self.feed_preferences else {}
        return ResearchSources.from_settings(
            fred_key=self.credentials.get("fred").key, gdelt_key=self.credentials.get("gdelt_cloud").key,
            calendars=self.store.calendar_subscriptions, config=self.integrations.values,
            macro_order=orders.get("macro", ()), filing_order=orders.get("filings", ()),
        )

    def _exchange_rates(self) -> ExchangeRates:
        order = self.feed_preferences.orders.get("fx", ()) if self.feed_preferences else ()
        return ExchangeRates(self.credentials, lambda: self.now(), offline=demo_data_enabled() or self.store.read_only,
                             order=order)

    def save_feed(self, feed: str, vendors: list[str] | None, previous: list[str] | None) -> None:
        with self._credential_lock:
            if not self.feed_preferences:
                raise ResearchConflict("feed_order_locked")
            try:
                self.feed_preferences.save(feed, vendors, previous)
            finally:
                if feed == "fx" and self.fx.order != self.feed_preferences.orders.get("fx", ()):
                    self.fx = self._exchange_rates()
                if feed in ("macro", "filings"):
                    self.sources = self._configured_sources()

    def set_credential(self, provider: CredentialProvider, credential: ApiCredential | None) -> None:
        with self._credential_lock:
            self.credentials.set(provider, credential)
            if provider == "alpha_vantage" and "alpha_vantage" in self.fx.order:
                self.fx = self._exchange_rates()
            if provider in ("fred", "gdelt_cloud"):
                self.sources = self._configured_sources()
            if provider == "local_model":
                self.local_model, self.model_config_error = LocalResearchModel.from_settings(
                    api_key=self.credentials.get(provider).key, config=self.integrations.values,
                )

    def _watched_assets(self) -> list[str]:
        return list(dict.fromkeys((*self.assets, *self.store.watched_instruments())))

    def _earnings_instruments(self) -> list[Instrument]:
        assets = dict.fromkeys((*self._watched_assets(), *(item.instrumentId for item in self.store.positions()),
                                *(rule.instrumentId for rule in active_alerts(self.store) if rule.kind == "earnings")))
        return [item for asset in assets if (item := self.instruments.get(asset)) is not None and item.assetClass == "equity"]

    def refresh_earnings_calendar(self) -> EarningsCalendar:
        with self.news_archive.collecting():
            self.earnings.refresh()
        calendar = self.earnings.calendar()
        evaluate_earnings_alerts(self.store, calendar, self.now())
        return calendar

    def alphapilot_enabled(self) -> bool:
        if demo_data_enabled() or self.store.read_only:
            return False
        equity = self.feed_preferences.market_orders()[0] if self.feed_preferences else ()
        return "alphapilot" in (equity or vendor_order("RICHMAN_EQUITY_VENDORS", EQUITY_VENDORS))

    def settings(self) -> SourceSettings:
        preferences = self.feed_preferences
        equity, news, crypto = preferences.market_orders() if preferences else ((), (), ())
        equity = equity or vendor_order("RICHMAN_EQUITY_VENDORS", EQUITY_VENDORS)
        crypto = crypto or vendor_order("RICHMAN_CRYPTO_VENDORS", CRYPTO_VENDORS)
        news = news or vendor_order("RICHMAN_NEWS_VENDORS", NEWS_VENDORS)
        orders = preferences.orders if preferences else {}
        prediction = orders.get("prediction") or vendor_order("RICHMAN_PREDICTION_VENDORS", PREDICTION_VENDORS)
        active_prediction = self.active_prediction_order or prediction
        macro = orders.get("macro") or vendor_order("RICHMAN_MACRO_VENDORS", MACRO_VENDORS)
        filings = orders.get("filings") or vendor_order("RICHMAN_FILINGS_VENDORS", FILING_VENDORS)
        market_vendors = set(equity).union(crypto, news, self.fx.order)
        credentials = self.credentials.configured()
        calendars = self.store.calendar_subscriptions()
        channels = {
            "Yahoo Finance": "yfinance" in market_vendors,
            "AlphaPilot": "alphapilot" in equity,
            "Frankfurter": "frankfurter" in self.fx.order,
            "Alpha Vantage": "alpha_vantage" in market_vendors and "alpha_vantage" in credentials,
            "Finnhub": "finnhub" in market_vendors and "finnhub" in credentials,
            "Alpaca": (not equity or "alpaca" in equity) and "alpaca" in credentials,
            "Massive": (not equity or not news or "massive" in market_vendors) and "massive" in credentials,
            "交易所现货": any(name in crypto for name in ("coinbase", "binance", "okx", "massive")),
            "Polymarket": "polymarket" in active_prediction,
            "Skewtape": "skewtape" in active_prediction and "skewtape" in credentials,
            "AIHOT": "aihot" in news and self.aihot_news is not None,
            "FRED / ALFRED": "fred" in self.sources.macro_vendors,
            "SEC EDGAR": "sec_edgar" in self.sources.filing_vendors,
            "GDELT Cloud（宏观）": "gdelt_cloud" in self.sources.macro_vendors,
            "GDELT Cloud（财报）": "gdelt_cloud" in self.sources.filing_vendors,
            "RSS / Atom": self.sources.has_rss_feeds, "Binance USDⓈ-M 衍生品": self.use_derivatives,
            "官方发布日历": bool(calendars),
        }
        latest = self.store.latest()
        watched = self._watched_assets()
        model = self.local_model
        feed_routes = {
            "equity": list(equity),
            "cryptoUsd": [name for name in crypto if name in VENDORS_BY_QUOTE["USD"]],
            "cryptoUsdt": [name for name in crypto if name in VENDORS_BY_QUOTE["USDT"]],
            "news": list(news),
            "fx": list(self.fx.order),
            "macro": list(macro or (self.sources.macro_vendors if demo_data_enabled() else ("fred",))),
            "filings": list(filings or (self.sources.filing_vendors if demo_data_enabled() else ("sec_edgar",))),
            "prediction": list(prediction) or ["demo"],
        }
        if demo_data_enabled():
            if not equity:
                feed_routes["equity"] = [name for name in ("alpaca", "massive") if name in credentials] or ["demo"]
            if not crypto:
                feed_routes["cryptoUsd"] = feed_routes["cryptoUsdt"] = ["demo"]
            if not news:
                feed_routes["news"] = ["massive"] if "massive" in credentials else ["demo"]
        return SourceSettings(automatic=self.automatic, localModel=model.name if model else None,
                              feedRoutes=feed_routes, dataMode="demo" if demo_data_enabled() else "live",
                              feedChoices=preferences.choices if preferences else {},
                              feedOverrides=sorted(preferences.orders) if preferences else [],
                              modelConfigError=self.model_config_error,
                              notify=bool(self.notification_channels), configured=[name for name, active in channels.items() if active],
                              credentials=credentials,
                              calendarSubscriptions=calendars,
                              calendarSubscriptionsRevision=calendar_revision(calendars),
                              instruments=[asset for asset in watched if asset in self.instruments],
                              unknownInstruments=[asset for asset in watched if asset not in self.instruments],
                              conditionId=self.condition, statuses=latest.sources if latest else [],
                              cpiStudySources=self.cpi_sync.statuses(), cpiProviders=self.store.cpi_providers())

    def plan(self, prompt: str) -> MonitorDraft:
        names = {asset: instrument.name for asset, instrument in self.instruments.items()}
        assets = assets_for(prompt, names)
        thes = next((thesis for thesis in self.store.theses() if thesis.title in prompt), None)
        if thes:
            assets = list(dict.fromkeys([*assets, *thes.instruments]))
        if any(word in prompt for word in ("持仓", "组合")):
            assets = list(dict.fromkeys([*assets, *(item.instrumentId for item in self.store.positions())]))
        condition = WATCH_CONDITION.search(prompt)
        condition_id = condition.group().lower() if condition else self.condition
        threshold = re.search(r"(\d+(?:\.\d+)?)\s*个?百分点", prompt)
        duration = re.search(r"每\s*(\d+|[一二三四五六七八九十两])\s*(?:个)?(分钟|小时|天)", prompt)
        interval = 240
        if duration:
            number, unit = duration.groups()
            number = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10, "两": 2}.get(number, number)
            interval = max(15, min(10_080, int(number) * {"分钟": 1, "小时": 60, "天": 1440}[unit]))
        if condition or any(word in prompt for word in ("概率", "降息预期", "Polymarket")):
            trigger, period, interval = "probability", "intraday", interval if duration else 15
        elif "盘前" in prompt:
            trigger, period = "premarket", "premarket"
        elif "每周" in prompt or "周报" in prompt:
            trigger, period = "weekly", "weekly"
        elif "收盘" in prompt or "盘后" in prompt:
            trigger, period = "close", "close"
        elif "盘中" in prompt and "全天" not in prompt:
            trigger, period, interval = "intraday", "intraday", min(390, interval)
        elif not duration and any(word in prompt for word in ("异动", "异常", "财报", "公告")):
            trigger, period, interval = "signal", "intraday", 30
        else:
            trigger, period = "interval", "intraday"
        return MonitorDraft(name=prompt[:48], prompt=prompt, trigger=trigger, period=period, intervalMinutes=interval,
                            instruments=assets[:12], conditionId=condition_id, thesisId=thes.id if thes else None,
                            thresholdPp=min(100, float(threshold.group(1))) if threshold and float(threshold.group(1)) > 0 else 8,
                            notify=any(word in prompt for word in ("通知", "提醒", "预警", "推送")))

    @asynccontextmanager
    async def schedule(self, markets: PredictionMarkets):
        from . import company_agent
        from .research_radar import run_radar

        loop = asyncio.get_running_loop()
        tasks = {}

        def start(name, job, *args):
            if name not in tasks or tasks[name].done():
                tasks[name] = asyncio.create_task(job(*args), name=name)

        def start_enabled():
            # Settings are saved on a worker thread. Only the lifespan loop owns
            # tasks. A disable lets active work finish before its next check.
            if self._settings_changed is None:
                return
            if self.on_research_update:
                self.on_research_update()
            if company_agent.enabled(self):
                start("company", company_agent.run, self)
            if self.radar_enabled:
                start("radar", run_radar, self.public_store, self.now, self.integrations, self.news_archive)
            if self.automatic:
                start("research", self._loop, markets)
                if not self.cpi_sync.offline:
                    start("cpi", self._cpi_loop)
                if not self.earnings.demo:
                    start("earnings", self._earnings_loop)

        self._settings_changed = lambda: loop.call_soon_threadsafe(start_enabled)
        try:
            start_enabled()
            if "polymarket" in (self.active_prediction_order or ()) and not self.store.read_only:
                start("market-alerts", self.market_alerts.run, markets)
                start("wallet-consensus", self.consensus.run, markets)
                start("trade-alerts", self.trade_alerts.run, markets)
                if self.web_push and self.web_push.enabled:
                    from .research_market_push import market_push_loop

                    start("market-push", market_push_loop, self)
            if not self.news_archive.offline:
                start("news", self.news_archive.run)
                start("quotes", self.quote_alerts.run)
            # A channel can be added after startup. The empty queue path performs no I/O.
            start("notifications", self._notification_loop)
            if self.web_push is not None and self.web_push.enabled and not demo_data_enabled():
                from .research_autopilot import dashboard_for
                from .research_push import autopilot_push_loop
                start("autopilot", autopilot_push_loop, self, self.web_push, dashboard_for)
            yield
        finally:
            self._settings_changed = None
            for task in tasks.values():
                task.cancel()
            await asyncio.gather(*tasks.values(), return_exceptions=True)

    async def _cpi_loop(self) -> None:
        while self.automatic:
            try:
                await run_in_threadpool(self.cpi_sync.run)
            except Exception:
                LOGGER.warning("CPI archive synchronization failed")
            await asyncio.sleep(30)

    async def _earnings_loop(self) -> None:
        while self.automatic:
            refresh = asyncio.create_task(run_in_threadpool(self.refresh_earnings_calendar))
            try:
                await asyncio.shield(refresh)
            except asyncio.CancelledError:
                # Cancelling the await cannot stop a running worker. Finish its SQLite writes before closing the store.
                await asyncio.gather(refresh, return_exceptions=True)
                raise
            except Exception:
                LOGGER.warning("Earnings calendar refresh failed")
            await asyncio.sleep(15 * 60)

    async def _loop(self, markets: PredictionMarkets):
        seeded = False
        bootstrap = True
        while self.automatic:
            try:
                if not seeded:
                    await run_in_threadpool(self.seed_monitors)
                    seeded = True
                if bootstrap and self.automatic:
                    try:
                        period = "intraday" if demo_data_enabled() else equity_window(self.now()).phase
                        bootstrap = await self.run(period, markets, bootstrap=True) is None
                    except ResearchConflict as error:
                        bootstrap = str(error) != "initial_report_exists"
                    except Exception:
                        LOGGER.warning("Initial research failed. The scheduler will retry with backoff")
                if self.automatic:
                    await self._run_due_monitors(markets, background=True)
            except ResearchConflict:
                pass
            except Exception:
                LOGGER.warning("Research scheduler iteration failed")
            await asyncio.sleep(30)

    async def _run_due_monitors(self, markets: PredictionMarkets, *, background: bool = False) -> None:
        for monitor in await run_in_threadpool(self.store.monitors, self.now()):
            if background and not self.automatic:
                break
            try:
                await self.run(monitor.period, markets, monitor, scheduled=True)
            except ResearchConflict:
                continue
            except Exception:
                LOGGER.warning("Scheduled research failed for task %s", monitor.id)

    async def _notification_loop(self) -> None:
        while True:
            try:
                await self.deliver_notifications()
            except Exception:
                LOGGER.warning("Research notification queue unavailable")
            await asyncio.sleep(30)

    async def deliver_notifications(self) -> None:
        while (channels := tuple(self.notification_channels)) and (
            delivery := await run_in_threadpool(self.store.claim_delivery, self.now(), channels)
        ):
            signal, channel, body, lease = delivery
            try:
                async with asyncio.timeout(15):
                    sent = await send_research_notification(self.notification_channels[channel], body)
            except Exception:
                sent = False
            await run_in_threadpool(self.store.finish_delivery, signal, channel, lease, self.now(), sent)

    def seed_monitors(self) -> None:
        for period, name in (("premarket", "美股盘前研究"), ("intraday", "盘中市场巡检"),
                             ("close", "美股盘后复盘"), ("weekly", "每周市场总结")):
            draft = MonitorDraft(name=name, trigger=period, period=period)
            self.store.seed_monitor(Monitor(**draft.model_dump(), id=f"sys-{period}", revision=1, nextRunAt=next_run(draft, self.now())))

    def _snapshot(
        self, asset: str, vendor: str | None = None, *, quality: list[dict] | None = None,
    ) -> Overview | None:
        started = perf_counter()
        reason = None
        try:
            if vendor is not None:
                return self.overview_from(asset, vendor) if self.overview_from else None
            snapshot = self.overview(asset)
        except (OSError, UpstreamUnavailable, ValueError) as exc:
            LOGGER.warning("Research instrument unavailable")
            snapshot = None
            reason = ("timeout" if isinstance(exc, TimeoutError) else
                      "upstream_unavailable" if isinstance(exc, UpstreamUnavailable) else
                      "io_error" if isinstance(exc, OSError) else "invalid_value")
        if quality is not None:
            elapsed = (perf_counter() - started) * 1000
            meta = snapshot.marketMeta if snapshot else SourceMeta(
                source="instrument", status="unavailable", fetchedAt=None, through=None)
            quality.append(quality_sample(meta, "snapshot", target=asset, elapsed_ms=elapsed, reason=reason))
            if snapshot:
                quality.append(quality_sample(snapshot.newsMeta, "news", target=asset))
        return snapshot

    def follow_instrument(self, instrument_id: str) -> SourceMeta | None:
        snapshot = self._snapshot(instrument_id)
        if snapshot is None or not snapshot.bars or snapshot.marketMeta.status != "fresh":
            return None
        self.store.follow_instrument(instrument_id)
        return snapshot.marketMeta

    def _collect_sources(self):
        with self.news_archive.collecting():
            if self.automatic and not self.news_archive.offline and isinstance(self.sources, ResearchSources):
                return self.sources.collect(self.now(), statements=True)
            return self.sources.collect(self.now())

    def _recover_session(self, current: Overview) -> Overview | None:
        """A partial refresh can omit a close that this feed already published and we archived."""
        instrument, meta = current.instrument, current.marketMeta
        if meta.status != "stale" or meta.source == "demo" or not current.bars:
            return None
        now = self.now()
        day = current_price_session(instrument.assetClass, now, completed_equity=True)
        if current.bars[-1].sessionDate >= day:
            return None
        if instrument.assetClass == "equity":
            close = equity_hours(day)[1]
            available = close + EQUITY_BAR_DELAY
        else:
            available = close = datetime.combine(day + timedelta(days=1), time.min, UTC)
        archived = self.store.session_snapshot(instrument.id, meta.source, day, available, now)
        if (not archived or archived.marketMeta.through != close or not archived.marketMeta.fetchedAt
                or not available <= archived.marketMeta.fetchedAt <= now):
            return None
        return with_archived_market(current, archived)

    def _collect_snapshots(self, target: list[str], quality: list[dict]) -> tuple[dict[str, Overview], list[str]]:
        snapshots = {}
        recovered = []
        for asset in target:
            if asset in self.instruments and (snapshot := self._snapshot(asset, quality=quality)) is not None:
                # Preserve the upstream status in the quality log even when the archive can repair the input.
                if replacement := self._recover_session(snapshot):
                    snapshot = replacement
                    recovered.append(f"{snapshot.instrument.symbol}（{snapshot.bars[-1].sessionDate}）")
                snapshots[asset] = snapshot
        return snapshots, recovered

    async def _synthesize(
        self, evidence: list[EvidenceItem], question: str, events: dict[str, list[str]] | None = None,
        *, findings: list[ToolFinding] | None = None,
        hypothesis_statements: dict[str, tuple[str, list[str]]] | None = None,
        plan: WorkspacePlan | None = None,
        numeric_claims: list[Claim] | None = None, background: bool = False,
    ) -> tuple[ModelReading | None, ModelDiagnostic]:
        model = self.local_model
        if model is None:
            return None, ModelDiagnostic(status="invalid_config" if self.model_config_error else "not_configured")
        archive_enabled = self.news_archive.enabled
        if archive_enabled:
            evidence = [item for item in evidence if item.kind != "news" or item.source == "demo"
                        or item.material and (item.material.has_original_detail or item.material.outlook)]
            if not evidence:
                return None, ModelDiagnostic(status="no_evidence", model=model.name)
        if background and (cooldown := await run_in_threadpool(self.store.model_backoff, model, self.now())):
            return None, ModelDiagnostic(status="busy", model=model.name, cooldown=cooldown)
        if self.model_lock.locked() or self.local_model is not model:
            return None, ModelDiagnostic(status="busy", model=model.name)
        async with self.model_lock:
            try:
                reading = await model.read(evidence, question, events, findings=findings, hypothesis_statements=hypothesis_statements,
                                           plan=plan, numeric_claims=numeric_claims or (),
                                           can_retry=lambda: (self.local_model is model and (not background or self.automatic)
                                                              and (not archive_enabled or self.news_archive.enabled)))
            except ModelReadError as error:
                cooldown = None
                if background and self.local_model is model:
                    cooldown = await run_in_threadpool(self.store.record_model_failure, model, self.now(), error)
                return None, ModelDiagnostic(status=error.status, model=model.name, httpStatus=error.http_status,
                                             cooldown=cooldown)
        return reading, ModelDiagnostic(status="ok", model=model.name)

    async def test_model(self) -> ModelDiagnostic:
        sample = EvidenceItem(id="model-test-quote", kind="price", title="诊断样例报价", source="demo", value=100, unit="USD")
        _, diagnostic = await self._synthesize([sample], "连接与结构化输出测试。请复述样例报价并引用该证据。")
        return diagnostic

    async def run(
        self, period: ResearchPeriod, markets: PredictionMarkets, monitor: Monitor | None = None, *, scheduled: bool = False,
        bootstrap: bool = False,
    ) -> ResearchReport | None:
        now = self.now()
        scheduled_at = next_run(monitor, now) if scheduled and monitor else None
        run = await run_in_threadpool(self.store.claim, period, now, monitor, scheduled_at, bootstrap=bootstrap)
        try:
            if scheduled and monitor and _missed_session(monitor, now):
                await run_in_threadpool(self.store.finish, run, now, status="skipped", reason="outside_market_session")
                return None
            report = await self._produce(run, period, markets, monitor, scheduled, bootstrap)
        except asyncio.CancelledError:
            with suppress(ResearchConflict):
                await run_in_threadpool(self.store.finish, run, self.now(), status="failed", reason="run_interrupted")
            raise
        except Exception:
            with suppress(ResearchConflict):
                await run_in_threadpool(self.store.finish, run, self.now(), status="failed", reason="research_failed")
            raise
        if report is not None and self.on_research_update:
            self.on_research_update()
        return report

    async def _observe_probability(
        self, mark: MarketMark, evidence: EvidenceItem, monitor: Monitor | None,
    ) -> tuple[MarketMark | None, ProbabilityObservation | None, str | None]:
        stamp = mark.asOf
        if mark.quality != "midpoint" or stamp is None:
            return None, None, "probability_unavailable"
        tracking = monitor.polymarketTracking if monitor else None
        series = monitor.id if monitor and monitor.trigger == "probability" else "market"
        rolling = tracking is not None and tracking.mode == "rolling_hour"
        if rolling:
            window = await run_in_threadpool(self.store.probability_window, series, mark.id)
            latest = window.marks[-1] if window else None
        else:
            window = None
            latest = await run_in_threadpool(self.store.probability_observation, series, mark.id)
        if latest and latest.source != mark.source:
            latest, window = None, None
        if latest and latest.asOf and stamp <= latest.asOf:
            return latest, None, "probability_below_threshold"

        recent = []
        previous = latest
        if rolling:
            cutoff = stamp - ROLLING_PROBABILITY_WINDOW
            recent = [row for row in window.marks if row.asOf and row.asOf >= cutoff] if window else []
            previous = recent[0] if recent else None
        change = compare([mark], [previous]) if previous else []
        threshold = monitor.thresholdPp if monitor else 8
        direction = 0
        reason = "probability_baseline_initialized" if previous is None else "probability_below_threshold"
        if change and abs(change[0].delta) >= threshold:
            direction = 1 if change[0].delta > 0 else -1
            reason = ("probability_window_already_alerted"
                      if window and recent and window.alerted_direction == direction else None)
        next_window = ProbabilityWindow(marks=[*recent, mark], alerted_direction=direction) if rolling else None
        return previous, ProbabilityObservation(series, mark, evidence, tracking is not None, next_window), reason

    async def _produce(self, run: StoredRun, period: ResearchPeriod, markets: PredictionMarkets,
                       monitor: Monitor | None, scheduled: bool, bootstrap: bool = False) -> ResearchReport | None:
        condition = (monitor.conditionId if monitor else None) or self.condition
        tracking = monitor.polymarketTracking if monitor else None
        deadline = tracking.marketEndUtc if tracking else None
        if not condition and markets.source.name == "demo":
            condition = DEMO_OPEN
        outcome = monitor.probabilityOutcome if monitor else "Yes"
        detail = None
        quote_failed = False
        quality = []
        quote_ms = None
        quote_error = None
        if condition and (deadline is None or self.now() < deadline):
            started = perf_counter()
            try:
                async with asyncio.timeout(12):
                    detail = await markets.probability_detail(condition, outcome)
            except (UpstreamUnavailable, TimeoutError) as exc:
                quote_failed = True
                quote_error = "timeout" if isinstance(exc, TimeoutError) else "upstream_unavailable"
            quote_ms = (perf_counter() - started) * 1000
        now = self.now()
        probability = None
        closed = deadline is not None and deadline <= now
        if detail is not None:
            if deadline and (detail.marketEndUtc is None or deadline < detail.marketEndUtc):
                detail = detail.model_copy(update={"marketEndUtc": deadline})
            closed = (detail.tradingStatus == "closed" or (tracking is not None and detail.resolutionStatus == "settled")
                      or (detail.marketEndUtc is not None and detail.marketEndUtc <= now))
            quote_failed = any(quote.reason == "upstream_unavailable" for quote in detail.outcomes
                               if quote.label.casefold() == outcome.casefold())
            if tracking is None:
                association = self.polymarket_associations.get(detail.conditionId)
            else:
                association = PolymarketAssociation(instruments=monitor.instruments, reason=tracking.associationReason,
                                                    status="confirmed") if tracking.associationReason else None
            probability = probability_mark(detail, outcome, now, association=association)
        if quote_failed and probability is None:
            failed_meta = SourceMeta(source=detail.source if detail else markets.source.name, status="unavailable",
                                     fetchedAt=None, through=None)
            quality.append(quality_sample(failed_meta, "prediction", elapsed_ms=quote_ms,
                                          reason=quote_error or "upstream_unavailable"))
        scheduled_probability = scheduled and monitor is not None and monitor.trigger == "probability"
        if scheduled_probability or tracking is not None:
            if closed:
                await run_in_threadpool(self.store.finish, run, now, status="skipped", reason="probability_market_closed")
                return None
            if quote_failed:
                await run_in_threadpool(self.store.finish, run, now, status="failed", reason="probability_upstream_unavailable")
                return None
        quote_previous = None
        observation = None
        reason = "probability_unavailable"
        if probability:
            quote_previous, observation, reason = await self._observe_probability(*probability, monitor)
        if scheduled_probability and reason is not None:
            await run_in_threadpool(self.store.finish, run, now, status="skipped", observation=observation, reason=reason)
            return None

        prior = await run_in_threadpool(self.store.latest)
        task_prior = await run_in_threadpool(self.store.latest, None, monitor.id) if monitor is not None else None
        positions = await run_in_threadpool(self.store.positions)
        theses = await run_in_threadpool(self.store.theses)
        pending = await run_in_threadpool(self.store.pending)
        watched = await run_in_threadpool(self._watched_assets)
        alerts = await run_in_threadpool(active_alerts, self.store)
        target = list(dict.fromkeys([
            *(monitor.instruments if monitor else []), *watched,
            *(rule.instrumentId for rule in alerts if rule.kind in ("price", "volume")),
            *(item.instrumentId for item in positions), *(asset for thesis in theses for asset in thesis.instruments),
            *(asset for item in pending for asset in (item.instrumentId, item.benchmarkId) if asset),
        ]))
        (snapshots, recovered), fresh_sources = await asyncio.gather(
            run_in_threadpool(self._collect_snapshots, target, quality), run_in_threadpool(self._collect_sources),
        )
        repairs = []
        if self.acquisition and (scheduled or bootstrap):
            repairs = await run_in_threadpool(self.acquisition.repair, watched, snapshots)
        old_batch = await run_in_threadpool(self.store.source_batch, prior.id) if prior else SourceBatch()
        now = self.now()
        failed_feeds = {meta.source for meta in fresh_sources.statuses if meta.status == "unavailable"}
        batch = _with_fallback(fresh_sources, old_batch, now)
        quality.extend(quality_sample(meta, "feed", reason="upstream_unavailable" if meta.source in failed_feeds
                                      and meta.status == "stale" else None) for meta in batch.statuses)
        extras = await derivatives(now) if self.use_derivatives else ([], [])
        official = detail._official_source if tracking is None and detail is not None and probability else None
        arb = await complete_set_signal(official, detail, self.now) if official is not None else None
        quotes = await alert_quotes(alerts, markets, self.now, probability[0] if probability else None)
        report = await self._publish(run, monitor, scheduled, prior, task_prior, pending, snapshots, batch,
                                     probability, quote_previous, observation, extras, arb, quotes,
                                     target=target, tracking_alert=tracking is not None and reason is None,
                                     quality=quality, quote_ms=quote_ms, background=scheduled or bootstrap,
                                     recovered=recovered, repairs=repairs)
        if report and any(rule.kind == "earnings" for rule in alerts):
            try:
                calendar = await run_in_threadpool(self.earnings.calendar)
                await run_in_threadpool(evaluate_earnings_alerts, self.store, calendar, self.now())
            except Exception:
                # The report has already committed. The next report or refresh will retry the calendar check.
                LOGGER.warning("Earnings alert check failed after report %s was archived", report.id)
        return report

    async def _publish(
        self, run: StoredRun, monitor: Monitor | None, scheduled: bool, prior: ResearchReport | None,
        task_prior: ResearchReport | None, pending: list[Prediction], snapshots: dict[str, Overview], batch: SourceBatch,
        probability: tuple[MarketMark, EvidenceItem] | None, quote_previous: MarketMark | None,
        observation: ProbabilityObservation | None,
        extras: tuple[list[MarketMark], list[EvidenceItem]], arb: tuple[Signal, EvidenceItem] | None,
        quotes: list[AlertQuote],
        *, target: list[str], tracking_alert: bool, quality: list[dict], quote_ms: float | None, background: bool,
        recovered: list[str], repairs: list[str] | None = None,
    ) -> ResearchReport | None:
        period = run.period
        now = self.now()
        tracking = monitor.polymarketTracking if monitor else None
        theses = await run_in_threadpool(self.store.theses)
        news = collect_news(snapshots, batch, now)
        if self.news_archive.enabled:
            news = await run_in_threadpool(self.news_archive.enrich, news, now)
        news = report_news(news, snapshots)
        archived = await run_in_threadpool(self.store.evidence, [article.id for article in news])
        existing = await run_in_threadpool(self.store.event_candidates, news, archived)
        names = {asset: instrument.name for asset, instrument in self.instruments.items()}
        events = event_groups(news, existing, theses, names, now, archived={item.id: item for item in archived})
        marks, evidence = price_marks(snapshots, period, now)
        other_marks, other_evidence = macro_marks(batch, now)
        marks.extend(other_marks)
        evidence.extend(other_evidence)
        if period == "intraday" and self.intraday is not None:
            minutes, price_evidence = await run_in_threadpool(
                intraday_marks, snapshots, self.intraday, self.now, self._snapshot,
            )
            marks.extend(minutes)
            evidence.extend(price_evidence)
        marks.extend(extras[0])
        evidence.extend(extras[1])
        if arb:
            evidence.append(arb[1])
        quote_evidence = None
        if probability:
            quote_mark, quote_evidence = probability
            marks.append(quote_mark)
            evidence.append(quote_evidence)
        previous_marks = {mark.id: mark for mark in prior.marks} if prior else {}
        if quote_previous:
            previous_marks[quote_previous.id] = quote_previous
        elif tracking and probability:
            previous_marks.pop(quote_mark.id, None)
        changes = compare(marks, list(previous_marks.values()))
        old_ids = [change.previousEvidenceId for change in changes]
        threshold = monitor.thresholdPp if monitor else 8
        tracking_signal = probability_signal(quote_evidence, changes, threshold, now) if tracking_alert and quote_evidence else None
        btc_claim = None
        tracking_refs = []
        if tracking_signal:
            mode = "滚动一小时" if tracking.mode == "rolling_hour" else "相邻报价"
            start = f"{quote_previous.value:.2f}%（{quote_previous.asOf:%Y-%m-%d %H:%M:%S} UTC，{quote_previous.liquidity}）"
            end = f"{quote_mark.value:.2f}%（{quote_mark.asOf:%Y-%m-%d %H:%M:%S} UTC，{quote_mark.liquidity}）"
            tracking_signal.id = key("probability_signal", monitor.id, quote_evidence.id)
            tracking_signal.detail = f"{mode} · {tracking_signal.detail}\n盘口 · {start} → {end}"
            if tracking.associationReason:
                tracking_signal.detail += f"\n关联依据 · {tracking.associationReason}"
            tracking_refs = tracking_signal.evidenceIds.copy()
            if BTC_ID in tracking_signal.instruments:
                lookup = self.minute_closes if quote_mark.source != "demo" and quote_mark.asOf.replace(second=0, microsecond=0) <= now else None
                btc, btc_claim = await run_in_threadpool(btc_window_evidence, quote_previous, quote_mark, snapshots.get(BTC_ID), lookup)
                evidence.extend(btc)
                tracking_signal.evidenceIds.append(btc[0].id)
                tracking_refs.extend(item.id for item in btc)
                tracking_signal.detail += f"\n{btc[0].title} · {btc[0].detail}"
        evidence.extend(await run_in_threadpool(self.store.evidence, old_ids))
        evidence.extend(article for event in events for article in event.evidence)
        evidence = list({item.id: item for item in evidence}.values())
        last_report_at = prior.createdAt if prior else None
        reviews = review_theses(theses, events, last_report_at, names=names)
        signals = find_signals(marks, snapshots)
        if arb:
            signals.insert(0, arb[0])
        probability_index = len(signals)
        thesis_signal_start = len(signals)
        signals.extend(thesis_signals(reviews))
        thesis_signal_slice = slice(thesis_signal_start, len(signals))
        signals.extend(derivative_signals(marks, changes))
        for event in events[:12]:
            if event.nature == "rumor" or not (event.instruments or event.topics):
                continue
            if event.publishedAt < now - timedelta(hours=24) and event.evidence[0].source != "demo":
                continue
            refs = [article.id for article in event.evidence]
            signals.append(Signal(id=key("news_signal", event.id, *sorted(refs)), kind="event", title=event.title[:140],
                                  detail=event.nextCheck, instruments=event.instruments, evidenceIds=refs))
        new_signal = False
        if monitor:
            known = {signal.id for signal in task_prior.signals} if task_prior else set()
            watched = set(monitor.instruments)
            thesis = next((item for item in theses if item.id == monitor.thesisId), None)
            if thesis:
                watched.update(thesis.instruments)
            if any(word in (monitor.prompt or "") for word in ("持仓", "组合")):
                positions = await run_in_threadpool(self.store.positions)
                watched.update(item.instrumentId for item in positions)
            theme_refs = {item.id for event in events if monitor.thesisId in event.thesisIds for item in event.evidence}

            def matches_watch(signal: Signal) -> bool:
                return signal.id not in known and (
                    not watched or not watched.isdisjoint(signal.instruments) or not theme_refs.isdisjoint(signal.evidenceIds)
                    or (monitor.trigger == "probability" and signal.kind == "probability")
                )

            new_signal = any(matches_watch(signal) for signal in signals)
            if scheduled and monitor.trigger == "signal" and not new_signal:
                possible = probability_signal(quote_evidence, changes, threshold, now) if quote_evidence else None
                if possible is None or not matches_watch(possible):
                    await run_in_threadpool(self.store.finish, run, now, status="skipped", reason="no_new_signal",
                                            observation=observation)
                    return None
        relations, analogues = relationships(snapshots)
        limits = ["美股日线在实际收盘满 20 分钟后更新。盘中报告有可用的 Alpaca 延迟分钟线时同时显示，相关性和历史对照仍以完整日线计算。",
                  "跨市场比较使用共同交易日期，各市场收盘时点不同。相似日期按同方向及涨跌幅接近程度匹配，因果关系待验证。"]
        if repairs:
            limits.append("日线缺失或不足，已按完整交易序列补采 " + "、".join(repairs) + "。")
        if recovered:
            limits.append("最新拉取的日线缺少已收盘交易日。" + "、".join(recovered)
                          + " 采用同一来源在收盘后归档的整段行情和指标，保留原采集时间。新闻单独更新。")
        if not batch.macro:
            limits.append("宏观观测暂缺。可配置宏观数据来源以核对利率、美元、通胀和就业数据。")
        if any(mark.source == "demo" for mark in marks) or any(item.source == "demo" for item in evidence):
            limits.append("部分来源是本地合成样例。仅使用同类来源比较样例与样例、真实行情与真实行情。")
        if probability:
            limits.append("预测市场报价受价差、深度、参与者偏差和判定规则影响，事件实际概率仍有不确定性。")
        selections, stock_evidence = {}, []
        if tracking is None and self.alphapilot_enabled():
            stocks = [self.instruments[asset] for asset in target if asset in self.instruments
                      and (asset not in snapshots or snapshots[asset].marketMeta.source != "demo")]
            selections, stock_evidence, missing = await run_in_threadpool(collect_selections, stocks, now)
            limits.extend(missing)
            evidence.extend(stock_evidence)
            # Keep monitored selections visible first, including after a context rejection.
            focus = set(monitor.instruments) if monitor else set()
            stock_evidence.sort(key=lambda item: (item.instruments[0] not in focus, item.value is None, -(item.value or 0)))
        article_ids = {item.id: item for item in evidence}
        report_events = events[:24]
        analyses = await run_in_threadpool(self.store.event_analyses, [event.id for event in report_events])
        model = self.local_model
        versions = {event.id: event_evidence_versions(event.evidence) for index, event in enumerate(report_events)
                    if event.id in analyses or (model is not None and index < 4)}
        event_refs = {}
        if model is not None:
            for event in report_events[:4]:
                current = versions[event.id]
                previous = analyses.get(event.id)
                if previous is not None and previous.evidenceVersions == current:
                    continue
                refs = list(current) if previous is None else sorted(
                    current, key=lambda ref: previous.evidenceVersions.get(ref) == current[ref])
                event_refs[event.id] = refs[:3]
        statements = thesis_statements(theses, reviews, article_ids) if model else {}
        statement_keys = {f"H{index}": key for index, key in enumerate(statements, 1)}
        statement_refs = list(dict.fromkeys(ref for refs in statements.values() for ref in refs))[:12]
        materials = material_claims(evidence, last_report_at)
        index_intraday = next((mark for mark in marks if mark.id == f"{INDEX_ID}:intraday"), None)
        prioritized = dict.fromkeys([*([index_intraday.evidenceId] if index_intraday else []),
                                     *(item.id for item in stock_evidence[:6]),
                                     *statement_refs, *(ref for ids in event_refs.values() for ref in ids),
                                     *(ref for claim in materials for ref in claim.evidenceIds),
                                     *(mark.evidenceId for mark in marks), *old_ids, *article_ids])
        question = (f"生成{period}市场综述。关注主题状态、主要变化、潜在反证以及下一项检查。"
                    "区分美股交易日和加密市场 UTC 日，明确收盘日期。仅概括有证据的跟踪范围。"
                    "不要把补录正文当成新事件，不将不同日期、盘前期货和现货收盘拼成一段走势。")
        if stock_evidence:
            question += ("引用 AlphaPilot 的实际披露，结合净利润、经营现金流与指数归属说明美股筛选依据及反证。"
                         "区分财报期间和披露时点，缺项不等于零。指数覆盖只反映研究范围，选股分不可解释为收益或胜率。")
        if materials:
            question += "分别指出新增披露、影响哪条假设及还需什么数据。区分已披露财务数据、管理层指引和媒体转述。"
        if period == "intraday":
            question += "盘中延迟行情请注明时点和前收盘基准，完整日线状态请注明对应交易日。"
        if monitor and monitor.prompt:
            question = f"优先回答跟踪问题「{monitor.prompt}」。若缺少直接证据，明确指出缺口。{question}"
        numeric_claims = market_numeric_claims(marks, changes, article_ids, period) if model else []
        if tracking_signal:
            prioritized = dict.fromkeys(tracking_refs)
            numeric_claims = [claim for claim in numeric_claims if all(ref in prioritized for ref in claim.evidenceIds)]
            if btc_claim:
                numeric_claims.append(btc_claim)
            question = ("总结本次预测市场盘口起止观测和已归档的同窗口 BTC 行情。分钟行情缺失时明确说明，"
                        "日线不能代替同窗口行情。列出还需核对哪些成交、公告或结算来源证据才能解释变化，原因待验证。")
        synthesis, model_diagnostic = await self._synthesize(
            [article_ids[ref] for ref in prioritized if ref in article_ids], question, event_refs,
            hypothesis_statements={alias: (statement[2], statements[statement]) for alias, statement in statement_keys.items()},
            numeric_claims=numeric_claims, background=background,
        )
        if synthesis and synthesis._scope_note:
            limits.append(synthesis._scope_note)
        new_analyses = {}
        if synthesis and model is not None:
            analyzed_at = self.now()
            for assessment in synthesis.events:
                event_id = assessment.id
                previous = analyses.get(event_id)
                conclusion = EventConclusion.model_validate(assessment.model_dump(exclude={"id", "evidenceIds"}))
                citations = list(dict.fromkeys(assessment.evidenceIds))
                changed = []
                if previous is not None:
                    changed = [field for field in EventConclusion.model_fields
                               if getattr(conclusion, field) != getattr(previous.conclusion, field)]
                    if set(citations) != set(previous.evidenceIds):
                        changed.append("evidenceIds")
                new_analyses[event_id] = StoredEventAnalysis(
                    revision=previous.revision + 1 if previous else 1, evidenceVersion=event_evidence_version(versions[event_id]),
                    analyzedAt=analyzed_at, model=model.name, reportId=run.id, evidenceIds=citations, changedFields=changed,
                    conclusion=conclusion, evidenceVersions=versions[event_id],
                )
            analyses.update(new_analyses)
            if synthesis.hypothesisMatches:
                equivalents = {statement_keys[alias]: refs for alias, refs in synthesis.hypothesisMatches.items()}
                reviews = review_theses(theses, events, last_report_at, names=names, equivalents=equivalents)
                signals[thesis_signal_slice] = thesis_signals(reviews)
        displayed_events = [with_event_analysis(event, analysis, versions[event.id])
                            if (analysis := analyses.get(event.id)) else event for event in report_events]
        for event in displayed_events:
            if event.analysis is None:
                continue
            missing = [ref for ref in event.analysis.evidenceIds if ref not in article_ids]
            if missing:
                for item in await run_in_threadpool(self.store.evidence, missing, report_id=event.analysis.reportId):
                    article_ids[item.id] = item
                    evidence.append(item)
        created_at = self.now()
        deadline = quote_evidence.polymarket.marketEndUtc if quote_evidence else tracking.marketEndUtc if tracking else None
        if tracking and deadline and deadline <= created_at:
            await run_in_threadpool(self.store.finish, run, created_at, status="skipped", reason="probability_market_closed")
            return None
        if tracking_signal:
            signals.insert(probability_index, tracking_signal)
        elif tracking is None and quote_evidence and (signal := probability_signal(quote_evidence, changes, threshold, created_at)):
            signals.insert(probability_index, signal)
        matching_signals = [signal for signal in signals if matches_watch(signal)] if monitor else []
        if scheduled and monitor and monitor.trigger == "signal" and not matching_signals:
            await run_in_threadpool(self.store.finish, run, created_at, status="skipped", reason="no_new_signal",
                                    observation=observation)
            return None
        for index, mark in enumerate(marks):
            if (status := current_mark_status(mark, created_at, completed_equity=True)) is not None and status != mark.status:
                marks[index] = mark.model_copy(update={"status": status})
        status_label, daily_status_label, reading = rule_reading(marks, signals, events, period)
        if synthesis:
            reading = (synthesis.reading.model_copy(update={"headline": reading.headline})
                       if index_intraday else synthesis.reading)
            # The full text belongs in the evidence reader. Appending a raw
            # syndication header to a model summary can duplicate a cited
            # story and displace a finding. Keep the verified numeric rows.
            structured = {item.id for item in evidence if item.material and
                          (item.material.financials or item.material.outlook)}
            materials = [claim for claim in materials if structured.intersection(claim.evidenceIds)]
        if materials:
            # Keep the model's supporting facts next to its conclusion, even on disclosure-heavy days.
            lead = 2 if synthesis else 0
            reading = reading.model_copy(update={
                "summary": [*reading.summary[:lead], *materials, *reading.summary[lead:]][:5],
            })
        if stock_evidence and not any(item.id in claim.evidenceIds for item in stock_evidence
                                      for claim in reading.summary):
            candidate = stock_evidence[0]
            selection = selections[candidate.instruments[0]]
            basis = (f"报告期末 {selection.periodEnd}，净利率贡献 {selection.profitPoints:+d} 分。"
                     if selection.profitPoints is not None else "请核对财报覆盖范围。")
            if selection.cashFlowPoints is not None:
                basis += f"经营现金流占营收贡献 {selection.cashFlowPoints:+d} 分。"
            stock_claim = Claim(text=f"AlphaPilot · {candidate.title}。{basis}", evidenceIds=[candidate.id])
            reading = reading.model_copy(update={"summary": [*reading.summary[:2], stock_claim, *reading.summary[2:]][:5]})
        if tracking_signal:
            reading = reading.model_copy(update={
                "headline": tracking_signal.title,
                "summary": (synthesis.reading.summary if synthesis and synthesis.reading.summary else
                            [Claim(text=tracking_signal.detail[:450], evidenceIds=tracking_signal.evidenceIds)]),
                "nextChecks": (synthesis.reading.nextChecks if synthesis and synthesis.reading.nextChecks else
                               [Claim(text="核对同窗口成交方向、盘口深度、对应公告和结算来源，确认变化原因所需的证据。",
                                      evidenceIds=tracking_signal.evidenceIds)]),
            })
        if synthesis and (not reading.summary or reading.headline == UNVERIFIED_HEADLINE):
            watched = set(monitor.instruments) if monitor else set()
            eligible = {mark.evidenceId for mark in marks if (item := article_ids.get(mark.evidenceId))
                        and valid_mark(mark, item, created_at)
                        and (not watched or watched.intersection(item.instruments))}
            observations = [row for row in numeric_claims if len(row.evidenceIds) == 1
                            and row.evidenceIds[0] in eligible]
            if reading.summary:
                # Only promote an exact, already cited observation. Do not extract
                # numbers from the rejected title or imply a market-wide move.
                lead = next((row for row in reading.summary if row in observations and row.numericFact
                             and row.numericFact.metric in ("daily_return", "weekly_return")
                             and row.numericFact.endDate), None)
                if lead:
                    title = f"{lead.numericFact.endDate} · {lead.text}"
                    if len(title) <= 90:
                        reading = reading.model_copy(update={"headline": title})
            elif observations:
                # A partial reply may still have useful cited risks and checks.
                updates = {"summary": observations[:2]}
                if reading.headline == UNVERIFIED_HEADLINE:
                    updates["headline"] = "本期观测已核对，模型结论仍待验证"
                reading = reading.model_copy(update=updates)
                limits.append("模型未给出可核验的摘要。此处仅列程序核对的本期观测，保留有引用的风险和待查事项。")
            else:
                limits.append("模型未给出可核验的摘要，当前范围也没有可补充的有效行情指标。")
        sources = [status.model_copy(update={"venue": status.venue or asset})
                   for asset, snapshot in snapshots.items() for status in (snapshot.marketMeta, snapshot.newsMeta)] + batch.statuses
        if probability:
            archived_quote = marks[-1]
            sources.append(SourceMeta(source=archived_quote.source, fetchedAt=archived_quote.asOf,
                                      through=archived_quote.asOf, status=archived_quote.status, venue="Polymarket"))
            quality.append(quality_sample(sources[-1], "prediction", elapsed_ms=quote_ms))
        for result in quotes:
            meta = result.meta
            if result.quote:
                mark, item = result.quote
                mark.status = current_mark_status(mark, created_at) or mark.status
                marks.append(mark)
                evidence.append(item)
                meta = meta.model_copy(update={"status": mark.status})
                sources.append(meta)
            quality.append(quality_sample(meta, "prediction", target=result.target,
                                          elapsed_ms=result.elapsed_ms, reason=result.reason))
        if self.use_derivatives:
            sources.extend(SourceMeta(source="binance-futures", fetchedAt=now, through=mark.asOf if mark else None,
                                      status=mark.status if mark else "unavailable", venue=symbol)
                           for symbol in ("BTCUSDT", "ETHUSDT")
                           for mark in [next((item for item in extras[0] if item.id == f"{symbol}:mark"), None)])
            quality.extend(quality_sample(meta, "derivative", target=meta.venue) for meta in sources[-2:])
        for asset in target:
            if asset in self.instruments and asset not in snapshots:
                sources.append(SourceMeta(source="instrument", fetchedAt=None, through=None, status="unavailable", venue=asset))
        report = ResearchReport(
            id=run.id, period=period, createdAt=created_at, previousId=prior.id if prior else None,
            taskId=monitor.id if monitor else None, method="local_model" if synthesis else "rules",
            model=model_diagnostic.model if synthesis else None, modelDiagnostic=model_diagnostic, statusLabel=status_label,
            focus=list(dict.fromkeys(topic for event in events[:8] for topic in event.topics))[:4], marks=marks, changes=changes,
            evidence=evidence, sources=sources, events=displayed_events, signals=signals, relationships=relations, analogues=analogues,
            theses=reviews, calendar=batch.calendar[:40], limitations=limits, reading=reading,
            dailyStatusLabel=daily_status_label, stockSelections=selections,
        )
        evaluations = await run_in_threadpool(self._evaluate, pending, snapshots, created_at)
        finished_at = self.now()
        if tracking and deadline and deadline <= finished_at:
            await run_in_threadpool(self.store.finish, run, finished_at, status="skipped", reason="probability_market_closed")
            return None
        notifications = []
        if tracking is not None:
            matching_signals = [tracking_signal] if tracking_signal else []
        if matching_signals and monitor and monitor.notify and self.notification_channels:
            channels = [(channel, str(notifier[0].service_name)) for channel, notifier in self.notification_channels.items()]
            for signal in matching_signals:
                body = research_notification_body(report, signal, monitor.thesisId, self.report_base_url, tracked=tracking is not None)
                notifications.extend((signal.id, channel, name, body) for channel, name in channels)
        await run_in_threadpool(self.store.finish, run, finished_at, report=report, snapshots=snapshots, batch=batch,
                                events=events, event_analyses=new_analyses, evaluations=evaluations,
                                observation=observation, notifications=notifications, quality=quality)
        return report

    def _evaluate(self, pending: list[Prediction], snapshots: dict[str, Overview], now: datetime) -> list[PredictionEvaluation]:
        evaluations = []
        original_sources = {}
        for prediction in pending:
            asset = prediction.instrumentId
            overview = snapshots.get(asset)
            if self.overview_from and asset in self.instruments and (overview is None or overview.marketMeta.source != prediction.source):
                status = pending_prediction_status(prediction, self.instruments[asset].assetClass, now, snapshots.get)
                if status == "pending":
                    continue
                key = (asset, prediction.source)
                if key not in original_sources:
                    original_sources[key] = self._snapshot(*key)
                overview = original_sources[key] or overview
            if overview is not None:
                evaluation = evaluate_prediction(prediction, overview, snapshots.get(prediction.benchmarkId), now=now,
                                                 quotes=self.store.prediction_quotes)
                if evaluation is not None:
                    evaluations.append(evaluation)
        return evaluations

    async def query(self, question: str) -> WorkspaceResult:
        now = self.now()
        plan = plan_workspace(question, self.instruments)
        filing_day = now.astimezone(NEW_YORK).date() - timedelta(days=1)
        financial = plan.metric in ("net_margin", "fundamentals")
        as_of = plan.asOf or (filing_day if financial else None)
        if as_of is not None and as_of > filing_day:
            raise InvalidWorkspaceDateRange
        plan.asOf = as_of
        before = datetime.combine(as_of + timedelta(days=1), time.min, NEW_YORK) if as_of is not None else None
        if plan.unsupportedReason:
            return WorkspaceResult(id=uuid4().hex, createdAt=now, question=question, reportId=None, method="rules", evidence=[], plan=plan,
                                   reading=Reading(headline=plan.unsupportedReason, summary=[], risks=[], nextChecks=[]), limitations=[])
        report = await run_in_threadpool(self.store.latest, before=before)
        reviewed = plan.kind == "evidence_review" and not financial
        articles = []
        if reviewed and self.news_archive.enabled:
            cutoff = before - timedelta(microseconds=1) if before else now
            articles = await run_in_threadpool(self.news_archive.workspace, question, plan.instruments, cutoff)
        if report is None and reviewed and before is None and not articles:
            return WorkspaceResult(id=uuid4().hex, createdAt=now, question=question, reportId=None, method="rules", evidence=[], plan=plan,
                                   reading=Reading(headline="等待第一份研究报告", summary=[], risks=[], nextChecks=[]),
                                   limitations=["生成市场研究后可从工作台检索本地证据。"])

        def visible(item: EvidenceItem) -> bool:
            if as_of is None or before is None:
                return True
            published = news_available_at(item) if item.kind == "news" else item.publishedAt
            return (all(at is None or at < before for at in (published, item.observedAt))
                    and (item.eventDate is None or item.eventDate <= as_of)
                    and (item.filing is None or item.filing.filed <= as_of)
                    and (item.material is None or item.material.filed is None or item.material.filed <= as_of))

        known: dict[str, EvidenceItem] = {}
        if report is not None and not financial and plan.kind not in ("correlation", "earnings_event_study"):
            if before is not None:
                archived = await run_in_threadpool(self.store.workspace_evidence_before, before)
                known = {item.id: item for item in archived if visible(item)}
            else:
                if reviewed:
                    events = await run_in_threadpool(self.store.events)
                    known = {item.id: item for event in events for item in event.evidence}
                known.update({item.id: item for item in report.evidence})
        matched_assets = plan.instruments
        generated: list[EvidenceItem] = articles
        if financial:
            tools: list[ToolFinding] = []
            assert as_of is not None
            margin = plan.metric == "net_margin"
            include_facts = not margin or any(term in question.replace("净利润率", "") for term in ("净利润", "收入", "营收", "存货", "库存", "资本开支"))
            for asset in matched_assets[:3]:
                facts = await run_in_threadpool(self.sources.fundamentals_at, asset, as_of,
                                                period_start=plan.periodStart, period_end=plan.periodEnd)
                findings, evidence = sec_findings(asset, facts, now, as_of=as_of, include_margin=margin, include_facts=include_facts)
                tools.extend(findings)
                generated.extend(evidence.values())
        elif plan.kind == "correlation":
            tools, generated = await run_in_threadpool(correlation_findings, plan, self.store, now=now, before=before)
        else:
            tools = await run_in_threadpool(research_tools, question, plan, report, self.store, now=now, before=before)
        if generated:
            await run_in_threadpool(self.store.save_evidence, generated)
        generated_ids = {item.id for item in generated}
        tool_refs = list(dict.fromkeys([*(ref for item in tools for ref in item.evidenceIds), *(item.id for item in generated)]))
        missing = [ref for ref in tool_refs if ref not in known]
        known.update({item.id: item for item in await run_in_threadpool(self.store.evidence, missing)
                      if item.id in generated_ids or visible(item)})
        for tool in tools:
            tool.evidenceIds = [ref for ref in tool.evidenceIds if ref in known]
            tool.numericClaims = [claim for claim in tool.numericClaims if all(ref in known for ref in claim.evidenceIds)]
        tool_items = {ref: known[ref] for ref in tool_refs if ref in known}
        if not reviewed:
            matches = list(tool_items.values())
        else:
            assets = set(matched_assets)
            terms = set(re.findall(r"[A-Za-z0-9]+|[㐀-鿿]{2,}", question.lower()))
            terms.update(question[index:index + 2] for index in range(len(question) - 1) if re.fullmatch(r"[㐀-鿿]{2}", question[index:index + 2]))

            def relevance(item: EvidenceItem) -> int:
                text = item.title.lower() + " " + (item.detail or "").lower()
                if item.material:
                    text += " " + " ".join(part.text.lower() for part in item.material.excerpts)
                return len(assets.intersection(item.instruments)) * 8 + sum(term in text for term in terms)

            relevant = sorted((item for item in known.values() if item.id not in tool_items and relevance(item)), key=relevance, reverse=True)
            # Keep every requested tool result and its operands, then fill the
            # usual retrieval window with additional matches from the archive.
            matches = [*tool_items.values(), *relevant[:max(0, 22 - len(tool_items))]]
            if not matches and report is not None:
                matches = [item for item in report.evidence if item.kind != "news" and visible(item)][:8]
        numeric_claims = (market_numeric_claims(report.marks, report.changes, {item.id: item for item in matches}, report.period)
                          if self.local_model and report is not None and matches else None)
        synthesis, _ = await self._synthesize(matches, question, findings=tools, plan=plan, numeric_claims=numeric_claims) if matches else (None, None)
        reading = synthesis.reading if synthesis else Reading(
            headline=(tools[0].text if financial and not matches and tools else "与问题相关的本地证据"), risks=[], nextChecks=[],
            summary=[Claim(text=item.title + (f"，{item.value:.2f} {item.unit or ''}".rstrip() if item.value is not None else ""),
                           evidenceIds=[item.id]) for item in matches[:5]],
        )
        # Preserve all selected evidence even if the model rejected the full context.
        tool_items.update((item.id, item) for item in matches)
        limitations = (["检索范围为已入库的研究快照和情报。"] if synthesis else
                       ["目前使用本地证据检索。可配置本地模型生成引用驱动的综合解读。"])
        if synthesis and synthesis._scope_note:
            limitations.append(synthesis._scope_note)
        if plan.kind == "earnings_event_study" and not matched_assets:
            limitations.append("财报事件研究需要指定已注册的美股标的。")
        elif plan.kind == "price_replay" and not any(item.tool == "price_replay" for item in tools):
            limitations.append("价格回测需要已归档的标的日线。")
        elif financial and not matched_assets:
            limitations.append("财务披露查询需要指定已注册的标的。")
        if before is not None and reviewed and not matches:
            limitations.append(f"截至 {plan.asOf} 缺少可用归档证据。")
        return WorkspaceResult(id=uuid4().hex, createdAt=self.now(), question=question,
                               reportId=report.id if report else None, method="local_model" if synthesis else "rules", reading=reading,
                               evidence=list(tool_items.values()), tools=tools, plan=plan, limitations=limitations)
