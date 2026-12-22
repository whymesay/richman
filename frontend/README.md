# richman 终端前端

## 本地启动

从仓库根目录按[本机快速启动](../README.md#本机快速启动)安装依赖后，运行 `.venv/bin/python scripts/start_local.py` 可在 [5174](http://127.0.0.1:5174/) 使用真实行情。追加 `--sample` 可在 [5173](http://127.0.0.1:5173/?view=wealth) 试用带持仓、净资产快照和月度收支的临时演示库。

首页标题菜单切换市场、持仓、财务视图，用「自定义看板」保存偏好。净资产、月度收支和持仓分别在 `/wealth`、`/cashflow`、`/portfolio`。收支表格与持仓表格都支持先预览再导入。使用临时演示库时请只用模拟数据。

快速启动会在独立的临时目录构建网页，与本目录的测试构建隔离。需要热更新时分开启动。先按[本地联调](../README.md#本地联调)启动 FastAPI。另开终端，在仓库根目录使用 Node.js 22.22 或更新版本启动前端。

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
- 市场总览可用箭头调序，最多选取四张行情卡片。暂缺报价的选择会保留。也可以将个人持仓或净资产置顶。净资产、持仓、月度收支与首页金额共用遮挡开关。同一站点的其他标签页会同步收起编辑框，请先保存修改。「系统设置 → 功能开关 → 显示最新报价」在此浏览器的各个标签页同步。行情卡片、主图、涨跌榜、持仓和净资产共用最新可用的价格，历史报告不会订阅。工作台的时间选择器只修改问题草稿，点击「开始研究」才提交。
- 月度收支按用户本地日期和原币统计。前端将 `month`、`currency`、`kind`、`category` 保留在 URL，使用 `GET /api/v1/research/cashflow` 返回的 `revision` 编辑 `/entries`、`/entries/{id}` 或 `/budget`。收到 `409 cashflow_changed` 时保留草稿并提示核对。清除预算时将 `amount` 设为 `null`，不删除流水。
- 首页可用 `/?view=wealth`、`/?view=portfolio` 或 `/?view=market` 临时切换首屏，保存看板时清除此参数。「本月收支」卡片只读取 `GET /api/v1/research/cashflow/summary`，不传输交易明细和备注。
- 正式版首页默认跟随美股时段，再点「自动」固定当前时段。路径参数 `period` 可选 `premarket`、`intraday`、`close` 或 `weekly`。各时段有独立摘要和报告，图表保留所选标的，切换时段不发起生成操作。盘前和常规时段结束后，展开摘要可查看分时回看。只加载当前页最多 8 只美股，逐项标明尾端分钟价和时间。当前时段仍在使用上期报告时，标题旁会标明「上期」。点击报告时间可回到对应归档。
- 主图的「分时」支持美股盘前、盘中和盘后数据，加密资产按 UTC 日分段。可见的行情卡片小图和主图共用同一份分时序列，每分钟更新，切换标的保留分时或日线的选择。切换到日线后使用报告或自选标的的完整收盘序列。可选择标的和 5、20、60、120 日或全部区间，切换折线和日 K，移动指针或用方向键逐日查看。点击、轻触或按回车可固定读数，点击日期旁的关闭按钮或按 Esc 返回最新收盘价。涨跌幅相对于所选区间的期初收盘价。历史不足时显示实际覆盖范围。
- 首页和历史报告保留 `instrument`、`chart` 与 `days`。例如 [SPY 盘前分时](http://127.0.0.1:5174/?view=market&period=premarket&instrument=ARCX%3ASPY&chart=premarket) 或 [QQQ 120 日日线](http://127.0.0.1:5174/?view=market&period=close&instrument=XNAS%3AQQQ&chart=candles&days=120)。切换研究时段时保留标的，区间采用新时段默认值。光标和展开状态留在当前页面。
- `/stocks` 和 `/crypto` 直接进入行情列表，`view=heat` 切换热力图。搜索、自选、市场、涨跌区间、排序与页码分别保存在 `q`、`watch`、`market`、`period`、`sort` 和 `page`。本页最多订阅 12 个标的，行情刷新不会改变分页成员。手动补齐日线最多并发两项，切换页面或隐藏标签页会停止查询。
- 在行情列表选择「对比走势」，或用快捷搜索输入 `盘后 QQQ SPY`，可直接打开 `?compare=XNAS%3AQQQ%2CARCX%3ASPY&chart=afterhours`。日线使用共同的 5 日或 20 日区间，分时使用共同的 UTC 分钟。切回列表保留原筛选。单标的可输入 `英伟达盘前`，加密货币可输入 `BTCUSD ETHUSD`。
- 顶栏市场时钟按交易日历标出盘前、盘中、盘后与休市，展开可核对美东、本地、UTC 时间。查看个股主价格旁的「日涨跌依据」，可核对行情源与归档前收。报告同时标明期次和真实生成时段，切换期次不会改写报告时间。
- 日线对比保留所选区间。120 期与全部会按需核对每组日线，单个标的校验失败时整组保留已载入的短序列。分时缺口用断续线标识，方向键跳到相邻的实际报价。点击图表或回车可固定读数，Esc 取消。缩放以末点的实际时间为准，对比图按可见共同区间重算涨跌和回撤。短时波动的核对提示按单一来源相邻三点计算，时间差最多两个采样间隔，中间值相对前后两点各偏离至少 3%，而前后两点相差不超过 0.5%。
- 通过 `MarketRefresh` 手动刷新自选、筛选、持仓或净资产时，账本或列表与已订阅的行情并行查询，复用在途请求。查看收盘价与固定报告不启用分时。
- 在美股盘后打开「盘后」，主图优先显示盘后分时。选择盘中仍可查看当日常规分时。主报价保留最新可用价格，盘后相对当日收盘的变化另列。点击「市场涨跌」旁的信号图标查看每项报价，延迟或缺失时可单独重试。
- 个股和 `/screener/compare` 支持 `chart=intraday`、`premarket`、`regular`、`afterhours`。从首页分时图进入详情或对比会保留时段。对比只取 2–4 个标的共同的 UTC 分钟收盘点，图表显示每分钟更新的共同区间，最新报价单独更新。带 `reportId` 的历史对比只读归档日线。
- 在 `/agents` 中为任务选择「美股盘中」，可通过 `GET /api/v1/research/monitors/schedule?trigger=intraday&intervalMinutes=240` 预览接下来三次检查的时间。预览展示美东和 UTC 时间，任务在保存后按设置执行。
- 在「市场涨跌」中点击「涨跌幅」切换升序或降序。点击标的行可进入行情详情。
- 美股和加密货币详情页的主报价与历史图表读数分开。移动游标或固定读数不影响最新价格。选择「宽屏图表」可将研究面板移至日 K 图下方。窄屏自动改为上下排列。
- 「最新价提醒」需在系统设置单独开启，再到 `/alerts` 订阅价格条件。后台按分钟采样，收到新触发后顶栏可直接跳转到记录。进入历史报告不会改变当前报价或提醒。
- 变更行情订阅与校验时，检查 `src/stocks/useInstrumentQuote.ts` 和 `src/stocks/latestQuote.ts`。恢复、断流、跨时段和重排测试见 `e2e/intraday.spec.ts`、`e2e/market-workspace.spec.ts`、`e2e/dashboard-quotes.spec.ts` 及 `e2e/live-valuation.spec.ts`。

## 接口联调

开发模式和构建预览都将浏览器的同源 `/api` 请求代理至 `http://127.0.0.1:8000`。启动 Vite 时可用 `RICHMAN_API_TARGET` 指定统一后端地址。自行托管 `dist/` 时，将页面路由回退到 `index.html`，并将 `/api` 交给同源 FastAPI。

| 请求 | 页面使用的字段 |
| --- | --- |
| `GET /api/v1/research/session` | `dataMode` 区分演示与正式行情，`extended` 标识延长时段，`nextChangeAt` 用于时段切换。`previousSessionClose` 为所示交易日的前一交易日收盘时间，`lastClose` 为已结束的最近一次常规收盘时间。 |
| `GET /api/v1/instruments/board?assetClass=equity` | 本地行情目录、自选、日线与核对时间。加密资产使用 `assetClass=crypto`。读取目录不会逐个请求外部行情。 |
| `GET /api/v1/instruments/{id}/daily` | 按需读取单一标的的完整日线，核对标的、币种与时点后更新行情列表缓存。不会生成报告或改写历史研究数据。 |
| `GET /api/v1/instruments/{id}/quote` | 最新成交及来源。`extended=true` 在延长时段返回最新可用的行情快照（`kind=snapshot`）或已结束的分钟收盘价（`kind=minute`）。盘后的 `regularClose` 记录同源常规收市成交，无法核对及盘前均为 `null`。 |
| `WS /api/v1/live/instruments/{id}` | 盘前、盘后推送成交带 `session` 和 `kind=trade`。`previousClose` 用于计算日涨跌，无法核对时为 `null`。迟到的行情查询可补齐同源、同交易日的比较基准，保留成交价及其时间。 |
| `GET /api/v1/instruments/{id}/intraday` | 按时段划分的分钟价格序列，含来源、采样间隔、前收和交易日。 |
| `GET /api/v1/research/status?period=auto` | 当前时段对应的报告、任务和行情状态。 |
| `GET /api/v1/research/overview` | 版本化的研判、观测、与前次比较、来源状态及证据。研究页的契约在 `src/research/contract.ts`。 |
| `GET /api/v1/research/wealth?currency=CNY` | 余额、持仓折算、合计、估值版本及近期快照。类型见 `src/research/wealth/contract.ts`。 |
| `GET /api/v1/research/fx?quote=CNY` | 美元参考汇率序列、来源、日期与新鲜度。 |
| `GET /api/v1/instruments/directory?q=VOO` | 查询可添加的证券。精确代码或常用别名可以在当前目录之外查找。 |
| `GET /api/v1/research/chart/{id}?reportId=…` | 按报告和标的读取归档日线。 |
| `GET /api/v1/research/history/{reportId}` | 读取历史报告。报告引用通过 `/api/v1/research/evidence/{id}` 解析。 |
| `GET /api/v1/prediction-markets` | 二元市场摘要，按 `eventTitle`、`question` 搜索，按 `tradingStatus` 筛选，显示 `outcomeLabels` 和 `marketEndUtc`。 |
| `GET /api/v1/prediction-markets/{conditionId}` | 报价、规则及澄清、判定来源、结算状态和兑付比例。详情使用完整的字符串 `conditionId`。 |

正式契约位于 `backend/openapi.json`，前端类型位于 `src/prediction-markets/contract.ts`。样例标识来自 `source: demo`。盘中报价使用 `impliedProbability`，以 `bookAt` 和 `tradeAt` 区分盘口与成交时间，`asOf` 标明采集时间。已结算的市场使用 `settlementResult.payouts[].fraction` 显示兑付比例。
