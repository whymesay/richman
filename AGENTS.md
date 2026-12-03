# Repository Guidelines

## Project Overview

Richman is a personal research terminal for US equities, crypto pairs, and read-only binary Polymarket markets. The Chinese-language UI supports offline fixtures, optional live feeds, and evidence-linked research briefs for stocks and crypto.

## Architecture & Data Flow

- React Router loaders fetch relative `/api/v1` endpoints through feature `api.ts` modules. `/` shows the market research overview. `/stocks`, `/crypto`, and `/prediction-markets` provide market data. Existing `/stocks/:instrumentId` links still resolve.
- `ResearchEngine` collects market and source observations and publishes reports via `ResearchStore`. FastAPI lifespan owns its scheduler. SQLite WAL keeps reports, snapshots, citations, events, thesis revisions, monitors, forecasts, evaluations, and positions on the local machine.
- Synchronous instrument routes call `MarketDataProvider.snapshot()` and pass the result to `overview_for` in `backend/market.py`. It aligns bars and indicators on `sessionDate`, tracks market and news freshness separately, and builds stable snapshot and evidence IDs. A 252-bar response needs 301 input bars to warm SMA50 for the whole range.
- Briefs post the displayed `snapshotId`. The backend verifies it and checks every `evidenceIds` reference against the same overview. Refresh on `409 snapshot_changed`. `backend/cloud.py` sends only eligible synthetic evidence to OpenAI and maps per-request citation aliases back to local IDs. Reserve `demo` for built-in synthetic data.
- The async prediction router gets `PredictionMarkets` via `Depends(get_prediction_markets)`. FastAPI lifespan owns the service and its demo or live source clients. Detail loads quotes, rules, clarifications, and settlement. Preserve partial detail when quotes are unavailable.

## Key Directories

| Path | Responsibility |
| --- | --- |
| `backend/` | API, normalization, and source adapters. `backend/massive_stocks.py` uses the exchange calendar and SQLite cache. `backend/crypto.py` uses completed UTC days and switches whole series on fallback. |
| `backend/research*.py` | Research API, scheduler, archive, source adapters, replay, local model, and read-only MCP. |
| `frontend/src/research/` | Market overview, evidence, intelligence, theses, monitors, portfolios, and prediction lab. |
| `frontend/src/stocks/` | Shared equity and crypto instrument picker, charts, news, and briefs. |
| `frontend/src/prediction-markets/` | Market list, URL-backed search and status filters, and condition-ID detail routes. |
| `frontend/src/shared/` | Reusable demo badge, UTC formatting, and safe source links. |
| `backend/tests/` | API and adapter tests, synthetic upstream cases, and cloud acceptance. |

## Development Commands

From the repository root, install backend dependencies and start FastAPI in demo mode.

```sh
python3.13 -m venv .venv
.venv/bin/python -m pip install -r backend/requirements-dev.txt
env -u MASSIVE_API_KEY -u RICHMAN_CRYPTO_SOURCES -u OPENAI_API_KEY \
  RICHMAN_POLYMARKET_MODE=demo .venv/bin/python -m uvicorn backend.app:app --host 127.0.0.1 --port 8000
```

| Task | Command from the repository root |
| --- | --- |
| Install frontend dependencies | `npm --prefix frontend ci` |
| Run frontend in a second terminal | `npm --prefix frontend run dev` (port `5173`) |
| Type-check frontend | `npm --prefix frontend run typecheck` |
| Build frontend | `npm --prefix frontend run build` (type-checks before bundling) |
| Preview frontend build | `npm --prefix frontend run preview` (port `4173`) |
| Run backend tests | `.venv/bin/python -m unittest discover -s backend/tests -v` |
| Lint | Unconfigured. Use the TypeScript check for frontend static analysis. |

## Code Conventions & Common Patterns

- Use four-space Python indentation and `snake_case` internals. Use two-space TypeScript indentation, single quotes, `import type`, and PascalCase React components. Preserve `camelCase` JSON fields, explicit nulls, and stable FastAPI `detail` codes.
- Keep blocking provider, SQLite, and brief work on the synchronous instrument path. Add feeds through `MarketDataProvider.instruments()` and `.snapshot()`. Use `create_app(provider=..., crypto_provider=..., interpret=...)` to inject implementations.
- Keep IDs as strings and URL-encode route parameters, including `XNAS:AAPL`, `CRYPTO:BTC-USD`, and full Polymarket condition IDs. Use UTC timestamps and retain exchange-session dates for equity bars. `dayChangePct` is a percentage. Prediction probabilities and payouts are fractions.
- Forward `request.signal` in route loaders and throw a `Response` with the HTTP status for the route error boundary. Keep view state local, filters in the URL, and brief state scoped to the instrument and snapshot. Abort pending briefs when their panel unmounts.

## Important Files

- `backend/app.py` exports `backend.app:app` for Uvicorn and the `create_app` factory for tests.
- `backend/models.py`, `backend/polymarket.py`, and the research modules define the Pydantic API models. Keep `backend/openapi.json` and the relevant frontend `contract.ts` in sync with wire changes.
- `frontend/src/main.tsx` wires routes, lazy stock views, and route error boundaries. `frontend/vite.config.ts` configures API forwarding. `frontend/tsconfig.json` enables strict TypeScript checking.
- `README.md` documents provider settings and acceptance steps. `frontend/README.md` covers proxy and static hosting setup.

## Runtime/Tooling Preferences

- Use Python 3.13 with a local virtual environment and pip. `backend/requirements-dev.txt` includes `backend/requirements.txt`.
- Use Node.js 22.12+ and npm with `frontend/package-lock.json`. Vite dev and preview proxy same-origin `/api` to `127.0.0.1:8000` by default. Set `RICHMAN_API_TARGET` to override it. `RICHMAN_STOCKS_API_TARGET` is the fallback setting.

## Testing & QA

- Use standard-library `unittest` and FastAPI `TestClient` as a context manager to exercise lifespan. For a scoped run, use `.venv/bin/python -m unittest discover -s backend/tests -p 'test_polymarket.py' -v`. Use the demo provider environment above for repeatable tests.
- Follow existing tests with injected clocks, synthetic transports, and temporary SQLite files. `backend/tests/test_polymarket.py` uses `backend/tests/polymarket_cases.json` and checks that runtime `/openapi.json` matches the checked-in schema. `backend/tests/test_cloud_acceptance.py` uses a loopback capture server.
- For frontend changes, run the build and smoke-test the affected demo routes in the browser. The root README walkthrough covers active quotes, settled payouts, instrument switching, chart indicators, and brief citations. Automated frontend tests and coverage thresholds are unconfigured.
