# Richman repository guide

Richman is a single-user financial research terminal for US equities, crypto, macro data, and read-only binary Polymarket markets. Its Chinese UI works with offline fixtures and optional live feeds.

## Local development

Use Python 3.13 and Node.js 22.12+ from the repository root.

```sh
python3.13 -m venv .venv
.venv/bin/python -m pip install -r backend/requirements-dev.txt
npm --prefix frontend ci
```

Start `backend.app:app` with the README's demo command, then run `npm --prefix frontend run dev` on port `5173`. Vite dev and preview proxy `/api` to `127.0.0.1:8000` by default. Set `RICHMAN_API_TARGET` to override it. `RICHMAN_STOCKS_API_TARGET` is the legacy fallback. [Demo startup](README.md#本地联调) · [Frontend setup](frontend/README.md)

For local previews, share the running service URL so the user can open it directly in Google Chrome. For agent UI checks and debugging, default to the built-in browser in headless mode.

## Feature entry points

| Area | Backend | Frontend |
| --- | --- | --- |
| Equities and crypto | [app.py](backend/app.py), [market.py](backend/market.py), [market_vendors.py](backend/market_vendors.py), [crypto.py](backend/crypto.py) | [stocks/](frontend/src/stocks/) serves `/stocks` and `/crypto` |
| Prediction markets | [polymarket.py](backend/polymarket.py) | [prediction-markets/](frontend/src/prediction-markets/) serves `/prediction-markets` |
| Research, macro, and workbench | [research_api.py](backend/research_api.py), [research.py](backend/research.py), [research_store.py](backend/research_store.py) | [research/](frontend/src/research/) serves `/`, `/macro`, `/workspace`, and the research tools |

`frontend/src/main.tsx` registers routes and error boundaries. Preserve existing `/stocks/:instrumentId` links. Reuse `frontend/src/shared/` for demo badges, UTC formatting, and safe source links.

## Contracts to preserve

- **API.** Update the Pydantic models, `backend/openapi.json`, and affected frontend `contract.ts` files together when the wire format changes. Preserve `camelCase` fields, explicit nulls, stable FastAPI `detail` codes, and string IDs. `dayChangePct` is a percentage. Prediction probabilities and payouts are fractions.
- **Frontend.** Fetch relative `/api/v1` endpoints through feature `api.ts` modules. Encode IDs in path segments, forward `request.signal` from loaders, and throw a `Response` with the HTTP status for the route error boundary. Keep filters in the URL and transient view state local.
- **Instrument providers.** Keep blocking provider, SQLite cache, and brief work on synchronous routes. Implement `MarketDataProvider.instruments()` and `.snapshot()`. Inject providers and interpreters through `create_app(provider=..., crypto_provider=..., interpret=...)`.
- **Market data.** Use UTC timestamps, exchange-session dates for equities, and completed UTC days for crypto. Switch the whole bar series on fallback and track market and news freshness separately. In `overview_for`, align bars and indicators by `sessionDate` and preserve stable snapshot and evidence IDs. A 252-bar overview needs 301 continuous input bars for SMA50 across the entire range.
- **Briefs.** Scope UI state to the instrument and snapshot. Abort pending requests on unmount. Post the displayed `snapshotId`, refresh the overview on `409 snapshot_changed`, and validate each `evidenceIds` reference against the same overview. Reserve `demo` for built-in synthetic data. For OpenAI briefs, send only eligible synthetic fields and map per-request citation aliases back to local evidence IDs. [Cloud brief implementation](backend/cloud.py)
- **Prediction detail.** Use `Depends(get_prediction_markets)` to get `PredictionMarkets`. FastAPI lifespan owns the service and source clients. Preserve rules, clarifications, and settlement when quotes are unavailable.
- **Research archive.** FastAPI lifespan runs the `ResearchEngine` scheduler. Use `ResearchStore` for the local SQLite WAL archive and preserve evidence versions when reopening reports or workbench answers. MCP opens the archive read-only and requires `RICHMAN_MCP_LOCAL_DATA=1` to expose real data. [MCP configuration](README.md#只读-mcp)
- **Style.** Use four-space Python indentation and `snake_case` internals. Use two-space TypeScript indentation, single quotes, `import type`, and PascalCase React components.

## Verification

- Run the affected `unittest` files in `backend/tests/`. Prefer injected clocks, synthetic upstreams, and temporary SQLite files. Use `TestClient` as a context manager to exercise lifespan. This scoped command also checks the runtime OpenAPI document against `backend/openapi.json`.

  ```sh
  .venv/bin/python -m unittest discover -s backend/tests -p 'test_polymarket.py' -v
  ```

- For cloud briefs, use the loopback capture in `backend/tests/test_cloud_acceptance.py`.
- For frontend changes, run `npm --prefix frontend run build` and smoke-test affected demo routes in a browser. Use `npm --prefix frontend run typecheck` for a standalone static check. [Acceptance walkthrough](README.md#验证)
