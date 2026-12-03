# richman 终端前端

## 本地启动

先按仓库根目录 `README.md` 启动 FastAPI。另开终端，在仓库根目录使用 Node.js 22.12 或更新版本启动前端。

```sh
npm --prefix frontend ci
npm --prefix frontend run dev
```

打开 `http://127.0.0.1:5173/` 进入市场总览。桌面侧栏和窄屏「终端导航」提供研究中心、市场数据、个人研究和系统入口。美股在 `/stocks`，加密货币在 `/crypto`，两者共用行情和解读组件。Polymarket 离线样例的验收 ID 见根目录 `README.md`。

```sh
npm --prefix frontend run typecheck
npm --prefix frontend run build
npm --prefix frontend run preview
```

构建输出到 `frontend/dist/`，预览地址为 <http://127.0.0.1:4173/>。

## 接口联调

开发模式和构建预览都将浏览器的同源 `/api` 请求代理至 `http://127.0.0.1:8000`。启动 Vite 时可用 `RICHMAN_API_TARGET` 指定统一后端地址，原有的 `RICHMAN_STOCKS_API_TARGET` 继续作为备用配置。自行托管 `dist/` 时，将页面路由回退到 `index.html`，并将 `/api` 交给同源 FastAPI。

| 请求 | 页面使用的字段 |
| --- | --- |
| `GET /api/v1/research/overview` | 版本化的研判、观测、与前次比较、来源状态及证据。研究页的契约在 `src/research/contract.ts`。 |
| `GET /api/v1/research/history/{reportId}` | 读取历史报告。报告引用通过 `/api/v1/research/evidence/{id}` 解析。 |
| `GET /api/v1/prediction-markets` | 二元市场摘要，按 `eventTitle`、`question` 搜索，按 `tradingStatus` 筛选，显示 `outcomeLabels` 和 `marketEndUtc`。 |
| `GET /api/v1/prediction-markets/{conditionId}` | 报价、规则及澄清、判定来源、结算状态和兑付比例。详情使用完整的字符串 `conditionId`。 |

正式契约位于 `backend/openapi.json`，前端类型位于 `src/prediction-markets/contract.ts`。样例标识来自 `source: demo`。盘中报价使用 `impliedProbability`，以 `asOf` 标明采集时间。已结算的市场使用 `settlementResult.payouts[].fraction` 显示兑付比例。
