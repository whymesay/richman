"""Serve a validate_equities export and the built Richman UI on loopback, without write or quote access."""

import argparse
import os
from datetime import UTC, date, datetime
from pathlib import Path
from shutil import copytree
from tempfile import TemporaryDirectory

import uvicorn
from py_vapid import Vapid
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, RedirectResponse
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Receive, Scope, Send
from starlette.websockets import WebSocket

from backend.credentials import CredentialStore
from backend.equity_history import unpack
from backend.equity_studies import StudyIndex
from backend.market import (
    HISTORY_SESSIONS,
    US_EQUITY_INSTRUMENTS,
    MarketData,
    current_price_session,
    equity_calendar,
    overview_for,
)
from backend.models import DailyBar, Instrument, SourceMeta
from backend.research_analysis import BENCHMARK_ID
from backend.research_push import WebPushConfig, WebPushService
from backend.research_store import ResearchStore
from scripts.validate_equities import export_info

DIST = Path(__file__).resolve().parents[1] / "frontend" / "dist"


class ArchiveFeed:
    def __init__(self, store: ResearchStore):
        self.bars = {}
        self.fetched = {}
        with store.connect() as db:
            cutoff, created = export_info(db)
            if created > datetime.now(UTC):
                raise ValueError("future_equity_export")
            self.created = created
            self.through = date.fromisoformat(cutoff)
            self.end = equity_calendar(self.through.year).session_close(cutoff).to_pydatetime()
            for key, version, data in db.execute("SELECT instrument,version,data FROM company_price_history"):
                tape = unpack(key, version, data)
                if not tape or tape.through != self.through or tape.fetchedAt > created:
                    raise ValueError("inconsistent_equity_export")
                self.bars[key] = [DailyBar(**bar.model_dump(exclude={"split"})) for bar in tape.bars[-HISTORY_SESSIONS:]]
                self.fetched[key] = tape.fetchedAt
        if BENCHMARK_ID not in self.bars or len(self.instruments()) < 2:
            raise ValueError("missing_equity_or_benchmark")

    def instruments(self) -> list[Instrument]:
        return [i for i in US_EQUITY_INSTRUMENTS if i.id in self.bars]

    def snapshot(self, instrument_id: str) -> MarketData:
        latest = current_price_session("equity", datetime.now(UTC), completed_equity=True)
        prices = SourceMeta(source="yfinance", venue="Yahoo Finance", fetchedAt=self.fetched[instrument_id],
                            through=self.end, status="fresh" if self.through == latest else "stale")
        news = SourceMeta(source="yfinance", fetchedAt=None, through=None, status="unavailable")
        return MarketData(self.bars[instrument_id], (), prices, news)


class ReadOnlyPreview:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] == "websocket":
            socket = WebSocket(scope, receive, send)
            await socket.accept()
            await socket.close(code=1008)
            return
        if scope["type"] == "http":
            if scope["method"] not in {"GET", "HEAD"}:
                await JSONResponse({"detail": "read_only_preview"}, 403)(scope, receive, send)
                return
            if scope["path"] == "/":
                await RedirectResponse("/stocks?view=judgment")(scope, receive, send)
                return
        await self.app(scope, receive, send)


def preview(path: Path, *, bundle: Path | None = None) -> ASGIApp:
    from backend.app import _InstrumentProviders, create_app

    bundle = bundle or DIST
    if not (bundle / "index.html").is_file():
        raise ValueError("Build the UI first with npm --prefix frontend run build")
    store = ResearchStore(path, read_only=True)
    feed = ArchiveFeed(store)
    market = _InstrumentProviders(feed, None, None)
    for i in feed.instruments():
        market.board_history.remember(overview_for(i, feed.snapshot(i.id)), datetime.now(UTC))
    web_push = WebPushService(store, WebPushConfig(vapid=Vapid(), public_key="", subject=""))
    app = create_app(market_services=lambda: market, research_store=store, credentials=CredentialStore(),
                     web_push=web_push)
    app.state.research.study_index = StudyIndex(replay=(feed.through, feed.created))

    @app.exception_handler(404)
    async def missing(request: Request, exc):
        route = request.url.path
        accept = request.headers.get("accept", "*/*")
        stock_route = route == "/stocks" or route.startswith("/stocks/")
        if route.startswith("/api/") or ("text/html" not in accept and not (stock_route and "*/*" in accept)):
            return JSONResponse({"detail": exc.detail}, 404)
        return FileResponse(bundle / "index.html", headers={"Cache-Control": "no-store"})

    app.mount("/", StaticFiles(directory=bundle))
    return ReadOnlyPreview(app)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--port", type=int, default=5183)
    args = parser.parse_args()
    path = args.archive.resolve(strict=True)
    if not (DIST / "index.html").is_file():
        parser.error("Build the UI first with npm --prefix frontend run build")
    with TemporaryDirectory() as folder:
        # Isolate create_app_from_env's default instance from private local settings.
        os.environ["RICHMAN_DATA_MODE"] = "live"
        os.environ["RICHMAN_RESEARCH_DB"] = str(Path(folder) / "unused.sqlite3")
        os.environ.pop("RICHMAN_PUBLIC_RESEARCH_DB", None)
        # Keep lazy chunks available to open tabs during subsequent frontend builds.
        bundle = copytree(DIST, Path(folder) / "dist")
        uvicorn.run(preview(path, bundle=bundle), host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
