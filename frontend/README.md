# richman 终端前端

## 本地启动

从仓库根目录按[本机快速启动](../README.md#本机快速启动)安装依赖后，运行 `.venv/bin/python scripts/start_local.py` 可在 [5174](http://127.0.0.1:5174/) 使用真实行情。追加 `--sample` 可在 [5173](http://127.0.0.1:5173/?view=wealth) 试用带持仓、净资产快照和月度收支的临时演示库。

首页标题菜单切换市场、持仓、财务视图，用「自定义看板」保存偏好。净资产、月度收支和持仓分别在 `/wealth`、`/cashflow`、`/portfolio`。收支表格与持仓表格都支持先预览再导入。使用临时演示库时请只用模拟数据。

分开启动时，先按[本地联调](../README.md#本地联调)启动 FastAPI。另开终端，在仓库根目录使用 Node.js 22.12 或更新版本启动前端。

```sh
npm --prefix frontend ci
npm --prefix frontend run dev
```

打开 `http://127.0.0.1:5173/` 进入市场总览。桌面侧栏和手机菜单分为「我的空间」「全球市场」「研究中心」「更多研究工具」和「数据与设置」。美股在 `/stocks`，加密货币在 `/crypto`，两者共用行情和解读组件。Polymarket 离线样例的验收 ID 见根目录 `README.md`。

```sh
npm --prefix frontend run typecheck
node --test frontend/tests/*.test.mjs
npm --prefix frontend run build
npm --prefix frontend run preview
```

构建输出到 `frontend/dist/`，预览地址为 <http://127.0.0.1:4173/>。

## 使用界面

- 默认使用深色主题。用顶栏的太阳或月亮按钮切换主题。当前浏览器会记住主题和桌面侧栏的收起状态。按 `⌘ K` 或 `Ctrl K` 搜索页面、股票或交易对。
- 市场总览可用箭头调序，最多选取四张行情卡片。暂缺报价的选择会保留。也可以将个人持仓或净资产置顶。净资产、持仓、月度收支与首页金额共用遮挡开关。同一站点的其他标签页会同步收起编辑框，请先保存修改。真实版行情卡片的推送与收盘行情分开显示，历史报告不会订阅。工作台的时间选择器只修改问题草稿，点击「开始研究」才提交。
- 月度收支按用户本地日期和原币统计。前端将 `month`、`currency`、`kind`、`category` 保留在 URL，使用 `GET /api/v1/research/cashflow` 返回的 `revision` 编辑 `/entries`、`/entries/{id}` 或 `/budget`。收到 `409 cashflow_changed` 时保留草稿并提示核对。清除预算时将 `amount` 设为 `null`，不删除流水。
- 首页可用 `/?view=wealth`、`/?view=portfolio` 或 `/?view=market` 临时切换首屏，保存看板时清除此参数。「本月收支」卡片只读取 `GET /api/v1/research/cashflow/summary`，不传输交易明细和备注。
- 市场总览和历史报告的「行情走势」使用该报告归档的完整日线。可选择标的和 5、20、60、120 日或全部区间，切换折线和日 K，移动指针或用方向键逐日查看。点击、轻触或按回车可固定读数，点击日期旁的关闭按钮或按 Esc 返回最新收盘价。涨跌幅相对于所选区间的期初收盘价。历史不足时显示实际覆盖范围。
- 在「市场涨跌」中点击「涨跌幅」切换升序或降序。点击标的行可进入行情详情。
- 在美股和加密货币详情页，选择「宽屏图表」可将研究面板移至日 K 图下方。窄屏自动改为上下排列。

## 接口联调

开发模式和构建预览都将浏览器的同源 `/api` 请求代理至 `http://127.0.0.1:8000`。启动 Vite 时可用 `RICHMAN_API_TARGET` 指定统一后端地址，原有的 `RICHMAN_STOCKS_API_TARGET` 继续作为备用配置。自行托管 `dist/` 时，将页面路由回退到 `index.html`，并将 `/api` 交给同源 FastAPI。

| 请求 | 页面使用的字段 |
| --- | --- |
| `GET /api/v1/research/overview` | 版本化的研判、观测、与前次比较、来源状态及证据。研究页的契约在 `src/research/contract.ts`。 |
| `GET /api/v1/research/wealth?currency=CNY` | 余额、持仓折算、合计、估值版本及近期快照。类型见 `src/research/wealth/contract.ts`。 |
| `GET /api/v1/research/fx?quote=CNY` | 美元参考汇率序列、来源、日期与新鲜度。 |
| `GET /api/v1/instruments/directory?q=VOO` | 查询可添加的证券。精确代码或常用别名可以在当前目录之外查找。 |
| `GET /api/v1/research/chart/{id}?reportId=…` | 按报告和标的读取归档日线。 |
| `GET /api/v1/research/history/{reportId}` | 读取历史报告。报告引用通过 `/api/v1/research/evidence/{id}` 解析。 |
| `GET /api/v1/prediction-markets` | 二元市场摘要，按 `eventTitle`、`question` 搜索，按 `tradingStatus` 筛选，显示 `outcomeLabels` 和 `marketEndUtc`。 |
| `GET /api/v1/prediction-markets/{conditionId}` | 报价、规则及澄清、判定来源、结算状态和兑付比例。详情使用完整的字符串 `conditionId`。 |

正式契约位于 `backend/openapi.json`，前端类型位于 `src/prediction-markets/contract.ts`。样例标识来自 `source: demo`。盘中报价使用 `impliedProbability`，以 `asOf` 标明采集时间。已结算的市场使用 `settlementResult.payouts[].fraction` 显示兑付比例。
