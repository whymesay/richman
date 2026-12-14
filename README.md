# Richman 个人金融面板

Richman 是自部署的中文个人金融面板。把净资产、持仓或市场行情放在首页，跟踪美股、ETF、加密货币、宏观数据和二元预测市场。研究报告关联原始证据，持仓与余额保存在本地。这是单用户应用，适合仅在本机使用。没有银行或券商登录，也不执行交易。

## 本机快速启动

在仓库根目录安装 Python 3.13 和 Node.js 22.12+ 对应的依赖。安装一次即可。

```sh
python3.13 -m venv .venv
.venv/bin/python -m pip install -r backend/requirements-dev.txt
npm --prefix frontend ci
```

选一个启动命令，等终端打印地址后在 Chrome 打开。按 Ctrl+C 一起停止网页与 API。

| 启动命令 | 页面与数据 |
| --- | --- |
| `.venv/bin/python scripts/start_local.py` | [真实行情](http://127.0.0.1:5174/) · API 8001。无需先填密钥。首次启动会生成一份研究报告。默认使用 `~/.cache/richman/research-live.sqlite3`，保留后续录入的持仓和资产。 |
| `.venv/bin/python scripts/start_local.py --sample` | [个人看板样例](http://127.0.0.1:5173/?view=wealth) · API 8000。含 5 笔持仓、4 笔手工余额、12 份净资产快照、6 个月的收支与本月预算。过往快照使用模拟的月末对账单，本期按单项余额和持仓计算。 |
| `.venv/bin/python scripts/start_local.py --demo` | [空白演示](http://127.0.0.1:5173/) · API 8000。离线行情，无预填持仓。 |

两个演示选项都忽略外部的 `RICHMAN_*` 和 `OPENAI_*` 配置，每次新建临时归档，正常退出后删除。请勿录入个人数据或密钥。真实版沿用当前进程中导出的数据库路径、供应商、调度等配置。请为真实版和演示版保留独立数据库。若端口占用，可在启动命令后追加 `--port 5180 --api-port 8080`。也可以采用[分进程联调](#本地联调)或下方 Docker 方案。

### 第一次使用

- **选首页。** 点击标题切换[市场](http://127.0.0.1:5174/?view=market)、[财务](http://127.0.0.1:5174/?view=wealth)和[持仓](http://127.0.0.1:5174/?view=portfolio)三种视图。也可按 `⌘ K` 或 `Ctrl K`，输入「财务总览」等名称后回车。要保留默认视图、最多四张行情卡片和右侧财务卡片，打开「自定义看板」保存。用卡片右侧的箭头调序，暂时没有报价的选择会保留。偏好跟随当前浏览器和站点端口。
- **看行情。** 首次采集时可以先记账，报告生成后首页自动更新。点击行情卡片的代码打开详情。主图可切换标的、收盘走势与日 K，点「对比」可按共同日期比较两个标的的涨跌和回撤。真实版卡片底部有单独的最新报价和 UTC 时间，仅在页面可见时订阅，美股限常规交易时段。可在「自定义看板」中关闭。
- **搜索标的。** 使用快捷搜索、自选或持仓中的输入框，输入代码或常用中文别名。真实版按需下载 [Nasdaq 官方证券目录](https://www.nasdaqtrader.com/trader.aspx?id=symboldirdefs)，在本机匹配，不将关键词传给目录服务。添加后标的保存在本地目录，加入自选或录入持仓后，下一轮研究会尝试采集。目录收录不保证行情源覆盖或交易资格。
- **整理资产。** 在「个人持仓」录入数量和可选的单位成本，在「净资产」补充现金、存款、其他资产和负债。负债填正数，系统扣减一次。已有持仓会自动计入。持仓表默认按币种与行情类别分别排列，组内市值从大到小。可切换到按盈亏率、单日贡献或代码排序，导出沿用当前筛选和顺序。支持人民币、美元、港币、欧元、日元和英镑。眼睛按钮在同一站点的各页面和标签页同步遮挡金额，收起编辑框与导出入口。先保存未提交的编辑。遮挡仅影响界面，数据库和已导出的文件仍含原始金额。
- **对比净资产。** 「记录快照」保留当时的余额、完整日线价格和汇率。同一币种按 UTC 日期保留每日最后一笔用于绘图，最多展示 366 个记录日。净资产变化包含出入金、手动调整及汇率影响，不能当作投资回报率。缺少报价、数据过期、混用真实与演示行情或持有暂不折算的 USDT 时，页面标明未计入的项目并暂停合计和快照。
- **记账。** 从财务首页点「记一笔」，或进入「月度收支」按本地日期记录收入和支出、设置当月预算。点击趋势图切换月份，点分类看明细。账本按原币种独立汇总，不会增减净资产中的余额。请勿在备注中填写卡号、密码等敏感信息。
- **接入数据源。** 在[系统设置](#系统设置)中配置第三方服务、密钥和研究参数，在「数据源管理」查看实际尝试顺序与最近采集情况。公开来源无需购买订阅。保存密钥后，后台任务也可能使用套餐额度。查看[供应商和回退顺序](#数据供应商和回退顺序)。

### 导出资产和持仓

CSV 文件在浏览器里生成，可能包含账户名称、金额、成本或备注，请妥善存放。完整迁移请参阅[归档备份与恢复](#备份和恢复研究归档)。

| 入口 | 文件内容 |
| --- | --- |
| 个人持仓 → 持仓与收益 → 导出 | 当前筛选下的持仓、单位成本、行业、杠杆和主题编号，可在同一目录及主题环境重新预览和导入。单次导入上限为 100 笔、65,536 个字符。仅校正持仓，不重建交易流水。 |
| 净资产 → 资产与负债明细 → 导出 | 仅导出当前筛选。原币负债金额为正，折合净值为负。缺少有效估值时折合列留空，并列出原因。 |
| 净资产 → 净资产记录 | 导出当前币种所有可见记录日的汇总，或点进某日，导出按当时汇率和价格冻结的资产明细。 |

### 收支表格

打开「月度收支 → CSV」，下载空白模板，或导出所选月份和币种的全部明细。导出包含备注，忽略页面上的类别筛选，不含预算、持仓和余额。妥善保管下载的文件。

```csv
日期,收支,分类,金额,币种,备注
2025-01-02,支出,餐饮,28.50,CNY,午餐
2025-01-03,收入,利息分红,5.00,USD,
```

可在一个 UTF-8 CSV 文件里放入多个月份和币种，每次最多 500 笔、131,072 个字符。也接受英文列名 `day,kind,category,amount,currency,note`，备注列可省略。分类使用弹窗列出的名称。金额为正数，最多两位小数。文件仅在本机预览，发现问题会列出行号。日期、收支、分类、金额、币种和备注全部相同的记录默认跳过，核实后可勾选保留。确认后整批写入，期间账本发生变化需重新预览。导入多个月份后打开最新一笔所在的月份和币种。

## Docker Compose 一键启动

安装 Docker 和 Docker Compose v2.17 或更新版本，在仓库根目录运行以下命令。

```sh
docker compose up --build --wait
```

命令构建前后端镜像，等待 FastAPI、网页和同源 `/api` 通过健康检查。启动后在 Chrome 打开 `http://127.0.0.1:5173/`。首次运行会在后台生成报告，也可点击「生成研究」。默认使用 Yahoo Finance 等真实行情源和 Polymarket 公共 API。缺少凭据或上游不可用时，页面显示相应的来源状态。

```sh
curl -fsS http://127.0.0.1:5173/api/v1/research/status
```

日常配置可直接在[系统设置](#系统设置)中修改。要在部署时指定端口、存储路径或锁定某项配置，可在仓库根目录创建 `.env` 或导出同名环境变量，再运行同一个启动命令。

| 变量 | 用途 |
| --- | --- |
| `RICHMAN_PORT` | 宿主机本地访问端口，默认 `5173`。 |
| `RICHMAN_EQUITY_DIRECTORY` | 默认 `1`。设为 `0` 后停用美股目录搜索，已保存的标的仍可访问。 |
| `RICHMAN_MASSIVE_CACHE` | Massive 缓存，容器内默认 `/var/cache/richman/massive-stocks.sqlite3`。 |
| `RICHMAN_CRYPTO_SOURCES` | 逗号分隔的加密货币行情源，配置值见下文。 |
| `RICHMAN_POLYMARKET_WEBHOOK_URL` | 机会通知地址，默认不发送。 |
| `RICHMAN_POLYMARKET_ALERTS_DB` | 通知去重库，容器内默认 `/var/cache/richman/polymarket-alerts.sqlite3`。自定义时使用 `/var/cache/richman/` 下的绝对路径以保留去重状态。 |
| `RICHMAN_AIHOT_URL` | 可选的 AIHOT 实例地址，需与查询词一起配置。 |
| `RICHMAN_AIHOT_QUERIES` | JSON 对象，将标的 ID 映射到 AIHOT 搜索词。 |
| `OPENAI_MODEL` | 云端解读模型，默认 `gpt-4.1-mini`。 |
| `RICHMAN_BRIEF_NOTIFICATION_URLS` | 解读完成后推送到以空白分隔的 Apprise 地址，默认空值。 |

用 `docker compose ps` 查看健康状态，用 `docker compose logs backend frontend` 查看启动日志。`docker compose down` 停止服务。在原项目目录重新运行启动命令时，挂载于 `/var/cache/richman` 的 `massive-cache` 命名卷会保留研究归档、行情缓存和通知去重状态。自定义 SQLite 路径时使用该卷内的绝对路径。Compose 默认仅绑定宿主机回环地址，研究 API 可修改本机主题、任务、预测和持仓，适合受信任的单用户环境。

### 备份和恢复研究归档

研究状态接口会检查 SQLite 归档能否读取。可在服务运行时备份已提交的报告、证据、预测和持仓。下面的命令将备份保存到宿主机目录。备份中含个人研究数据，凭据文件和行情缓存单独保管。

```sh
mkdir -p -m 700 research-backups
docker compose run --rm --no-deps -T \
  --volume "$PWD/research-backups:/backups" backend \
  python -m backend.research_backup backup /backups/research-backup.sqlite3
```

恢复时停服务，将备份恢复到命名卷里的新文件，再用新文件启动。示例关闭自动研究及通知，便于先打开一份旧报告及其引用，并核对预测和持仓。确认后再调整正式部署配置。

```sh
docker compose stop frontend backend
docker compose run --rm --no-deps -T \
  --volume "$PWD/research-backups:/backups:ro" backend \
  python -m backend.research_backup restore \
  /backups/research-backup.sqlite3 /var/cache/richman/research-restored.sqlite3
RICHMAN_RESEARCH_DB=/var/cache/richman/research-restored.sqlite3 \
  RICHMAN_RESEARCH_AUTO=0 RICHMAN_RESEARCH_NOTIFICATION_URLS= RICHMAN_POLYMARKET_WEBHOOK_URL= \
  docker compose up --wait
```

直接运行后端时，可在仓库根目录运行 `.venv/bin/python -m backend.research_backup backup 备份路径 --source 研究库路径` 和 `.venv/bin/python -m backend.research_backup restore 备份路径 新库路径`。目标目录需要已存在并支持硬链接。命令会拒绝覆盖现有文件。

## 系统设置

在「系统设置 → 部署环境」中按变量名或用途搜索，可直接跳转到对应设置。

打开「系统设置」即可管理 API 凭据、OpenAI 和自部署模型、AIHOT 新闻、SEC 与 RSS、宏观及财报来源、预测市场、通知、自动研究、美股目录、基础关注列表和币安衍生品。发布日历和手动添加的关注标的也在这里管理。

同一项配置按 **非空环境变量 → 页面保存值 → 内置默认值** 的顺序读取。环境变量锁定对应项，移除变量或设为空并重启后端后，原有页面设置会重新生效。Compose 修改 `.env` 后运行 `docker compose up --wait` 以更新容器环境。API 密钥只从「API 凭据」读取，旧版密钥环境变量已停用。

| 页面操作 | 生效时间 |
| --- | --- |
| 修改自动研究、美股目录、预测市场供应商顺序或 Polymarket Webhook | 保存后重启后端。Compose 可运行 `docker compose restart backend`。 |
| 修改其他第三方服务或研究参数 | 下一次请求或研究使用新值。已归档的报告和证据保持原样。 |

API 凭据和第三方服务设置保存在研究库旁的 `<研究库文件名>.credentials` 文件中，权限为 `0600`。Compose 默认路径为 `/var/cache/richman/research-live.sqlite3.credentials`，随 `massive-cache` 卷持久化。研究归档备份不包含该文件，迁移时请单独妥善保管。页面不会回显已保存的 API 密钥、Apprise 地址和 Webhook 地址。供应商顺序、发布日历和手动添加的关注项保存在研究库中，随归档一起备份。

数据模式（`RICHMAN_DATA_MODE`、`RICHMAN_POLYMARKET_MODE`）、数据库与缓存路径、端口和前端代理由部署环境决定。额外的模型受信任主机（`RICHMAN_LOCAL_MODEL_TRUSTED_HOSTS`）、[CPI 本地文件与授权](docs/cpi-evidence.md)（`RICHMAN_CPI_LIVE_FILE`、`RICHMAN_CPI_LIVE_PROVIDER`、`RICHMAN_CPI_LIVE_AUTHORIZED`）和[只读 MCP 的真实数据权限](#只读-mcp)（`RICHMAN_MCP_LOCAL_DATA`）也只能在对应进程中配置。

### API 凭据

打开「系统设置 → API 凭据」，选择供应商后保存、更新或清除密钥。Alpaca 同时填写 Key ID 和 Secret Key。页面只显示配置状态和用途，可在选择供应商后查看它在当前调用顺序中的位置。升级旧版部署时，将此前在环境中配置的密钥在此处重新录入一次。

可先使用免密接口，需要其他覆盖范围时再核对账户权限。[Alpaca Basic](https://docs.alpaca.markets/docs/about-market-data-api) 的实时美股数据覆盖 IEX。[Alpha Vantage 复权日线](https://www.alphavantage.co/documentation/#dailyadj)和 [Finnhub 美股历史日线](https://finnhub.io/docs/api/stock-candles)需要相应的付费权限。[Massive](https://massive.com/pricing) 按产品授权，具体额度以供应商的账户页面为准。

Docker 默认通过圣路易斯联储的公开 ALFRED 数据读取 CPI、失业率、2 年期和 10 年期国债收益率、10 年期减 2 年期利差及广义美元指数。宏观页可按日期查询历史版本，利差以百分点显示。保存 FRED 凭据后，服务通过 FRED API 读取观测和发布日历。[ALFRED 历史版本](https://alfred.stlouisfed.org/help/downloaddata) · [2 年期收益率](https://fred.stlouisfed.org/series/DGS2) · [10 年减 2 年利差](https://fred.stlouisfed.org/series/T10Y2Y)

公开日历会尝试读取 CPI、就业报告、[GDP](https://fred.stlouisfed.org/release?rid=53)、[个人收入与支出](https://fred.stlouisfed.org/release?rid=54)和[每周失业救济申请](https://fred.stlouisfed.org/release?rid=180)的发布日期。只显示上游确实公布的条目，只有日期的事件保留到当天结束。在「系统设置 → 关注与日历 → 发布日历」添加 BEA 的公开 ICS 地址，即可订阅 GDP、个人收入与支出等官方日程。订阅保存在研究库中，下一轮研究会采集日程。选填关联标的时，条目进入相关持仓的风险日历。多个页面同时修改订阅时，过期的提交会提示冲突并保留草稿。[FRED 发布日历](https://fred.stlouisfed.org/releases/calendar) · [BEA 日历订阅](https://www.bea.gov/news/schedule/icalendar)

## 数据供应商和回退顺序

真实数据模式下，在「系统设置」或「数据源管理」中调整美股日线、标的新闻、加密货币 USD 和 USDT 日线、参考汇率、宏观指标、财报和预测市场的来源顺序，也可恢复默认值。预测市场顺序需重启后端，其他顺序对后续请求生效。服务逐个尝试适用于该标的且具备所需凭据的来源。上游全部失败时保留可用的部分数据，并标明缺失或过期状态。

正式版与 Compose 的默认顺序如下。

| 数据 | 从左到右尝试 |
| --- | --- |
| 美股日线 | [yfinance](https://ranaroussi.github.io/yfinance/) → Alpaca → Massive |
| USD 加密日线 | [Coinbase Exchange](https://docs.cdp.coinbase.com/api-reference/exchange-api/rest-api/products/get-product-candles) → yfinance → Massive |
| USDT 加密日线 | OKX → Binance |
| 新闻 | yfinance → 已配置的 AIHOT → Massive |
| 汇率 | [Frankfurter](https://frankfurter.dev/) 美元参考汇率。可在界面加入 [Alpha Vantage 汇率](https://www.alphavantage.co/documentation/#currency-exchange)作为备选 |
| 宏观与二元预测 | FRED / ALFRED、Polymarket 公共接口 |

汇率换算只向上游查询货币对和日期，不发送余额、成本或持仓。Frankfurter 合并查询所需币种近 30 天的参考汇率。按默认顺序添加 Alpha Vantage 后，仅缺少有效报价的币种会查询其单点汇率。有效结果缓存一小时。超过 4 天或请求失败后沿用的旧报价，会标注过期并退出净资产合计。超过 7 天的参考价不再沿用。跨币种使用美元交叉换算，每一项四舍五入至两位小数。参考价和历史收盘价均不可用作成交报价。

| 配置变量 | 可选供应商 | 示例 |
| --- | --- | --- |
| `RICHMAN_EQUITY_VENDORS` | `yfinance`、`alpha_vantage`、`finnhub`、`alpaca`、`massive` | `yfinance,alpha_vantage` |
| `RICHMAN_CRYPTO_VENDORS` | `yfinance`、`alpha_vantage`、`massive`、`coinbase`、`okx`、`binance` | `yfinance,alpha_vantage,coinbase,okx,binance` |
| `RICHMAN_NEWS_VENDORS` | `yfinance`、`alpha_vantage`、`finnhub`、`aihot`、`massive` | `yfinance,alpha_vantage` |
| `RICHMAN_FX_VENDORS` | `frankfurter`、`alpha_vantage` | `frankfurter,alpha_vantage` |
| `RICHMAN_FILINGS_VENDORS` | `sec_edgar`、`gdelt_cloud` | `sec_edgar,gdelt_cloud` |
| `RICHMAN_MACRO_VENDORS` | `fred`、`gdelt_cloud` | `fred,gdelt_cloud` |
| `RICHMAN_PREDICTION_VENDORS` | `polymarket`、`skewtape` | `polymarket,skewtape` |

- Yahoo Finance 通过 `yfinance` 读取日线和标的新闻，无需 API Key。Alpha Vantage 凭据在系统设置中填写，完整拆股调整美股日线需要有权访问 `TIME_SERIES_DAILY_ADJUSTED` 完整历史的套餐。两家都覆盖 USD 加密交易对。USDT 日线可选欧易或币安。
- Finnhub 凭据在「系统设置 → API 凭据」填写。用 `RICHMAN_EQUITY_VENDORS=finnhub,yfinance` 和 `RICHMAN_NEWS_VENDORS=finnhub,yfinance` 可优先读取 Finnhub 美股日线和标的新闻。拆股调整日线需要 Premium 权限，北美公司新闻支持免费档。两条链按各自的配置回退。 [日线接口](https://finnhub.io/docs/api/stock-candles) · [公司新闻接口](https://finnhub.io/docs/api/company-news)
- `RICHMAN_EQUITY_VENDORS` 包含 `finnhub` 且保存凭据后，美股详情会读取最新价、相对昨收的涨跌幅和报价时间。报价按标的缓存 30 秒，独立于历史日线取数。 [最新报价接口](https://finnhub.io/docs/api/quote)
- 行情和新闻各自回退。日线优先使用覆盖最近已收盘日期的 301 根连续历史，指标按选中的整段日线计算。新闻优先使用含过去七天内有效文章的来源。配置的研究 RSS 和 SEC 公告继续独立进入研究事件。
- GDELT Cloud 需开通相应宏观或 SEC 财报模块。宏观观测和历史版本按序列回退，宏观回放在同一来源内识别修订。已配置的 FRED 和 ICS 独立提供发布日期。财报按标的回退。GDELT 公告只有申报日期时，从纽约时间次日零点起纳入研究。GDELT 财报事实缺少会计期间起始日时，工作台可引用数值和原文，净利率计算需要具备可核对的完整会计期间。
- Skewtape 按原 Polymarket 条件 ID 回退。规则和结算状态按供应商提供的字段显示。成交报价需要 Builder 或以上权限，逐结果在最近一笔成交之前最多 24 小时内查找。缺失报价或兑付比例时保留可用详情。只有备用元数据时，结果标签采用上游的 `1` 和 `2`。Yes／No 监控使用 Polymarket 的实时盘口中点。

个股和加密货币详情的报价栏与日 K 图共用同一笔最新报价。初始请求和 WebSocket 推送按报价时间比较，延迟返回或重连后的旧报价不会覆盖更新的价格。报价栏同时显示来源和报价时间。图表支持滚轮缩放、拖动和触屏双指缩放，点击 K 线可查看当日 OHLC 和指标。展示的日 K 使用已完成的交易日，实时报价单独标示。

美股推送默认优先使用已配置的 Alpaca IEX，再尝试 Yahoo Finance。显式配置供应商后，可用的 Alpaca、Finnhub 和 Yahoo Finance 推送依次尝试，未列入 Yahoo Finance 时仍留作推送备选。常规交易时段内，一个标的连续 90 秒没有时间更新的有效报价时会尝试下一来源。IEX 仅覆盖该交易所，Yahoo Finance 的时效随标的和数据授权而异。加密货币 USD 用 Coinbase Exchange，USDT 按配置使用欧易或币安。离线样例保留固定行情。断线时详情显示最后一次成功收到的报价并自动重连。

## 研究终端配置

研究任务以美股交易所日历计算盘前、盘后和每周时点，支持按间隔巡检、信号和 Polymarket 盘口中点变化触发。配置 Alpaca 且有可用数据时，盘中报告显示常规交易时段的延迟 SIP 分钟收盘价和相对前一交易日收盘的涨跌幅。任务执行结果、报告、证据和主题修订可以在终端回查。系统默认用本地规则生成报告。

| 变量 | 用途 |
| --- | --- |
| `RICHMAN_RESEARCH_DB` | 研究 SQLite 文件。Compose 默认使用独立的正式库 `/var/cache/richman/research-live.sqlite3`。自定义正式归档时使用命名卷内的真实数据归档路径。本机正式库默认为 `~/.cache/richman/research-live.sqlite3`，直接启动演示后端时为 `~/.cache/richman/research.sqlite3`。快速启动的两种演示使用临时库。 |
| `RICHMAN_RESEARCH_AUTO` | 默认 `1`，设为 `0` 时由用户手动发起研究。 |
| `RICHMAN_RESEARCH_INSTRUMENTS` | 逗号分隔的基础关注列表。默认关注 QQQ、SOXX、SPY、TLT、MU、WDC、BTC/USD 和 ETH/USD。手动添加的关注项另存在研究库中。主题、持仓、待评估预测和任务也可纳入标的。 |
| `RICHMAN_RESEARCH_POLYMARKET_CONDITION` | 实时模式下研究报告使用的完整二元市场条件 ID。个别监控任务可指定市场和 Yes／No 结果。 |
| `RICHMAN_RESEARCH_POLYMARKET_ASSOCIATIONS` | 按完整条件 ID 索引的 JSON 对象。每项填写 `instruments`（已注册的标的 ID）、`reason`、`status`（`confirmed` 或 `candidate`），可选填 `topic`。只有已确认且未到市场截止时间的配置给信号关联标的。未配置的市场仍可按条件 ID 监控概率。 |
| `RICHMAN_RESEARCH_NOTIFICATION_URLS` | 以空白分隔的研究通知 Apprise 地址，每个地址独立记录投递结果。 |
| `RICHMAN_RESEARCH_APP_URL` | 通知中的报告访问地址，默认 `http://localhost:5173`。Compose 沿用 `RICHMAN_PORT`，快速启动脚本使用实际前端端口。在其他设备阅读通知时，设置为接收者能访问的 Richman 地址。 |
| `RICHMAN_RESEARCH_DERIVATIVES` | 设为 `binance` 后读取 BTC、ETH 的 USDⓈ-M 永续标记价格、资金费率和未平仓量。 |
| `RICHMAN_SEC_USER_AGENT`、`RICHMAN_SEC_CIKS` | 启用 SEC EDGAR。用带联系邮箱的 User-Agent。CIK 为标的 ID 到 SEC CIK 的 JSON 对象，例如 `{"XNAS:MU":"723125"}`。省略映射时使用 AAPL 和 MU。 |
| `RICHMAN_RESEARCH_RSS` | JSON 数组，每项包含 `name`、`url`、`nature`，可带 `instruments`。`nature` 取 `official`、`report` 或 `rumor`，用于标记官方 IR、媒体和传闻来源。 |
| `RICHMAN_LOCAL_MODEL_URL`、`RICHMAN_LOCAL_MODEL` | 一起设置 OpenAI 兼容服务的 API 基础地址和模型名，例如 `http://127.0.0.1:11434/v1`。Docker Desktop 可用 `http://host.docker.internal:11434/v1`。模型需支持 Chat Completions JSON 输出。 |
| `RICHMAN_LOCAL_MODEL_TRUSTED_HOSTS` | 额外受信任的主机名或 IP，以逗号分隔，填写主机部分。使用 `http://ollama:11434/v1`、`http://10.10.10.20:11434/v1` 或 `https://models.internal/llm/v1` 时，将对应的 `ollama`、`10.10.10.20` 或 `models.internal` 加入列表。 |
| `RICHMAN_LOCAL_MODEL_TIMEOUT_SECONDS`、`RICHMAN_LOCAL_MODEL_MAX_TOKENS` | 可选。请求总超时（正数秒，默认 25）和生成上限（正整数 token，默认 1400）。 |

在「系统设置 → 关注与日历 → 关注标的」中按代码、名称或完整 ID 搜索注册目录。目录包括 AMD、MRVL、ARM 和 ALAB。添加时用当前行情源核对最新完整日线，成功后从下一轮研究起生效，重启后仍可用。设置页会列出基础关注列表中的未注册 ID。配置有误时，已注册的关注项仍可采集。

### 每日研究与提醒

| 入口 | 可以核对的内容 |
| --- | --- |
| 市场总览 `/` | 可更换的行情卡片、日线与成交量、持仓、汇率和研究摘要。历史报告按原报告 ID 读取图表。 |
| 净资产 `/wealth` | 手工余额、负债、自动汇总的持仓、币种换算、资产结构与历史快照。 |
| 月度收支 `/cashflow` | 按月和币种独立的预算、结余、支出构成、近六个月趋势和 [CSV 导入导出](#收支表格)。收入为零时不计算结余率。 |
| 个人持仓 `/portfolio` | 数量、成本、持仓盈亏、权重、买卖记录、CSV 导入和风险日历。 |
| 自选看板 `/watchlist` | 关注标的的收盘价、涨跌幅、20 日走势、量比、RSI、均线位置、最新事件和启用中的条件。可添加关注或移除手动添加的标的，移除时保留持仓、提醒和历史记录。基础列表在「系统设置」中管理。 |
| 每日摘要 `/daily` | 美东当天的财报、隔夜事件、下一批宏观日程、最近完整行情、当前持仓风险和最近一份报告的判断。点击证据可回到原报告。 |
| AI 研究历史 `/workspace/history` | 用问题、回答文字或标的搜索，可收藏和只看收藏。工作台首页列出最近四条问答。收藏状态单独保存，重新打开问答时仍使用原来的证据。 |
| 提醒中心 `/alerts` | 管理价格、成交量、财报、宏观指标和预测市场条件。可暂停、重新启用和删除，触发历史保留在本机。 |
| 数据质量 `/quality` | 分来源查看最近 24 小时、7 天、30 天或 90 天的可用率、平均耗时、P95、过期、空结果、不可用和最近失败原因。 |

每日摘要按纽约交易日历从前一个交易日收盘后查至当日开盘，尚未开盘时查至当前时刻。休市期间从最近收盘查至当前时刻。最多展示 12 条隔夜事件。价格表单独标明归档日期，美股比较相邻完整交易日的前收盘与次日开盘，加密货币比较连续两个完整 UTC 日的收盘。盘中不会推算未完成日线的开盘缺口。持仓风险按币种分开，样例与真实来源分别计算。看板和摘要都可以手动生成盘中研究。

提醒按研究报告检查完整日线收盘价、相对前 20 期均量的倍数、宏观观测和有效预测市场盘口中点。预测概率在界面中输入百分数，接口使用 0 到 1 的小数。条件从未满足变为满足时提醒一次，过期或缺失的行情不会重新激活已命中的条件。财报提醒还会在刷新日历时检查，按美东已确认的财报日期去重。关闭自动研究后可手动运行。提醒中心只记录站内提醒，自动研究任务的外部通知配置另行管理。

数据质量以已归档报告中的采集项为单位，可用率为状态为 `fresh` 的项数占比。没有采集时间的空项不计入分母。耗时只统计实测的标的快照和预测详情调用，包含缓存、新闻或来源回退所用的时间。旧报告没有计时的项目显示「未计时」。未生成报告的任务可在「自动研究任务」核对执行记录。

### 标的筛选与研究工具

按 `⌘ K`（Mac）或 `Ctrl K` 打开「快速跳转」，输入页面名称、股票代码、公司名称或完整标的 ID。搜索交易对时可输入 `BTC/USD`、`BTCUSD` 或 `btc_usd`。精确匹配的标的排在前面，按上下键选择，回车打开。标的目录暂不可用时仍可搜索页面。

生成研究后，可在「标的筛选」按 1、5、20 期涨跌、20 期相对表现、量比或 RSI 比较关注标的和本轮采集标的。美股按完整交易日计期，对比 SPY；USD 加密交易对按完整 UTC 日线计期，对比 BTC/USD。相对表现要求两边窗口连续且起止日期一致，并区分实盘和样例。缺少可比基准或完整窗口时，相应数值留空。每行标明日线截止日、来源和时效，可从收盘证据回到当时的研究归档。

可组合筛选资产类别、数据时效、收盘价与 SMA50 的位置和 20 期相对收益。跑赢、跑输分别指相对收益大于零、小于零，基准本身及无法计算的标的可在「无可比数据」中查看。筛选和排序保存在地址栏，清除筛选会保留排序。新生成的加密快照按连续 UTC 日线计算前 20 日均量、量比、RSI(14) 和 ATR(14)，缺日会重新开始计算，单日成交量缺失只影响成交量相关指标。历史归档保留原值。

在「标的筛选」中勾选 2–4 个标的，点击「对比走势」。切换筛选条件时，已选标的会保留。也可直接点击 20 期相对收益下方的基准，或从报告「跨市场关联」中的标的对进入对比。对比链接保存报告 ID、标的和区间。点击「调整标的」可在同一份报告中重新选择，点击「查看最新筛选」切回最新归档。

走势对比从每项归档中读取最多 100 条连续完整日线，取最近 5、20 或 60 期共同日期。每期跨相邻两个共同日期，遇到美股休市时跳过没有共同收盘价的日期。美股交易日与加密货币 UTC 日线的收盘时刻不同。累计涨跌幅以各自期初收盘为基准，最大回撤按共同日期的收盘价计算，均不换汇。页面标出不足的期数和过期行情，样例与真实行情分开对比。点击图例可突出一条曲线，轻触图表或用方向键查看读数，也可展开逐日明细。

仅选两项时，点击「研究相关性」会把标的带入工作台，默认询问最近 30 个自然日的日收益相关性。可以编辑问题，点击「开始研究」才会计算并归档。工作台使用提交时可用的日线，计算窗口可能与对比图不同。可用 `BTC/USD` 和 `BTC/USDT` 指定不同交易对。

从报告的「全部信号」进入机会雷达，会固定显示该报告的信号和证据版本。点击「查看最新信号」回到自动更新的雷达。从研究历史打开报告后，页面的返回链接保留原来的筛选条件和分页。

例如，BTC 价格条件可配置 `{"instruments":["CRYPTO:BTC-USD"],"topic":"加密货币","reason":"以 Coinbase BTC-USD 的指定时点价格结算","status":"confirmed"}`，用该市场的完整条件 ID 作键。利率决议可填写利率主题和选定的标的，公司监管审批可填写相关公司及行业。报价证据保存配置依据、确认状态、市场截止时间及判定规则。

跟踪指定合约时，任务接口可用 `polymarketTracking` 保存合约截止时间和用户确认的关联依据，或只跟踪合约。滚动一小时模式使用一小时内最早的合格盘口作基线，按最多 30 分钟的间隔安排采样，为调度和上游延迟留出余量。同方向持续越过阈值只提醒一次，直到回到阈值内或反向越过阈值。合约关闭或到达截止时间后，任务自动停用。

关联 BTC/USD 时，通知和报告引用同一盘口窗口内、两个时点之前最近已完成的 Coinbase Exchange 分钟收盘价。通过 `RICHMAN_CRYPTO_VENDORS` 或 `RICHMAN_CRYPTO_SOURCES` 启用 `coinbase` 可读取分钟线。端点缺失时标明同窗口行情缺失。

跟踪美光存储供需时，在「投资主题」选择 `XNAS:MU`，添加如「美光 GAAP 毛利率同比上升」的假设，并记录下次要核对的 DRAM／NAND 售价、出货量和成本。启用 SEC 后，研究报告从最近一份美光 10-Q／10-K 归档收入、GAAP 毛利率、期末库存和购置固定资产支出。从主题假设的引用可打开披露值、报表对照期间及 SEC 原文位置。业绩 8-K 的 Exhibit 99.1 提供管理层指引区间、点估计及公告所列对照财季。美光官网有同季电话会讲稿时，归档同时摘录管理层列出的原因并链接相应页码。

可在 `RICHMAN_RESEARCH_RSS` 配置 `[{"name":"Micron IR","url":"https://investors.micron.com/rss/pressrelease.aspx","nature":"official","instruments":["XNAS:MU"]}]`。订阅中已有的正文或摘要会作为摘录保存。美光 IR 订阅只有标题时，会从美光官网补采最近相关公告，保留涉及产能、产品、客户和供需的段落。媒体与传闻摘录保留订阅出处及所声明的转述来源，读者可据此交叉核对。材料修订生成新的证据引用，历史报告仍显示当时归档的版本。

自动任务失败后每 5 分钟重试，最多重试 3 次，且每次重试都安排在下一次例行运行前。任务页分别显示最近成功、计划重试和通知状态。通知包含标的、信号变化与关注理由、相关主题以及原报告链接。公告和主题通知根据报告中的证据列出已披露的本期值、对照值及假设的支持或挑战线索。失败渠道每 5 分钟按首发正文补发，服务重启后从 SQLite 接续。通知接收端已收到但本地未能确认时，重试可能产生重复消息。

研究模型向配置的服务发送本轮证据。连接仅接受 HTTP(S)，默认信任回环和 Docker 宿主机别名。额外主机由部署者显式信任。研究模型的可选密钥通过系统设置填写，以 Bearer 凭据发送，HTTPS 网关校验服务端证书。切换模型地址前请核对或清除旧密钥，避免将其发送给新服务。OpenAI 凭据用于单标的云端解读，其合成证据限制见下文。启用实际来源前应核对用途许可、本机存储和模型访问权限。

模型配置完成后，可在「系统设置」中用合成样例测试连接、结构化输出和引用。无模型配置或模型请求失败时，本轮报告使用本地规则，首页显示该报告的解读方式和回退原因。

工作台将每次问答和当时的证据、计算输入一同保存在研究 SQLite。提交后可保留地址栏里的问答链接，服务重启后仍可打开。点开引用可在抽屉核对当时的材料并返回原回答。

相关性证据保存每个窗口实际参与计算的共同交易日期和两项日收益。证据抽屉可查看逐日样本，并打开完整精度的 JSON 复算 Pearson 相关系数。

问「MU 最近四次财报发布后三个交易日的表现」时，工作台使用已归档的公司业绩公告或 SEC 8-K 业绩披露。它从公告后的首个完整交易日数起，将前一交易日收盘和第 3 个交易日收盘比较。每个财季只取最早披露，缺少财季标签的 8-K 可按报告日或相邻披露时间归并。可用 `2025-04-01 至 2025-10-31` 指定区间，按美东首发日期筛选，含首尾两日，再取最近 N 期。日线有缺口的期次仍显示原公告和缺失日期，平均收益只纳入窗口完整的期次。连续同向价格问题使用价格回放规则。归档问答保留研究计划、工具结果和实际样本数。

投资主题报告按新公告复核假设及失效条件，并引用对应标题和原文。指定标的的主题逐条核对证据的来源映射，缺少映射时从该条标题识别标的。内置规则按公告中的事实表述匹配同文或明确表示数量翻倍的同义表述。配置本地模型后，可核对更多同义的官方公告。报告给出待核对的线索，主题判断和修订由用户保存。

新建方向预测以发布时可用的最近完整日线收盘为目标基准，从发布后的第一个常规开盘起数，第 N 个交易日收盘到期。盘前发布时当日可为第 1 日。加密资产按 UTC 日线计算。以冻结基准和到期收盘计算目标收益及方向评分，价格持平计为未命中。路径缺日线时，最大不利波动留空。

模拟可选下个开盘、首个可用报价或指定收盘。首个可用报价来自到期前归档的同源盘中报告，报价时点须晚于发布。指定收盘使用标的交易日历，须晚于发布且不晚于到期收盘。模拟在到期收盘退出，按入场和退出名义金额各扣所填基点，收益以入场名义金额为分母，费用默认为 0。入场缺失或无效时，仍保存方向、目标收益和 Brier Score，并显示无法成交的原因。

美股评估等待到期收盘和 20 分钟日线延迟。到期后显示行情缺失、来源变化、基准修订或无法评分等状态。已评估结果及原研究引用从归档读取。升级前的预测沿用旧收盘口径，新字段在读取时补默认值，SQLite 无需迁移。旧版程序回滚时使用升级前数据库副本，以免尝试读取新版预测字段。

预测与回测页按信号类型和模型版本统计到期评估。价格回放用下一交易日收盘前首次归档的行情计算信号。时点归档和缺少时点归档的回溯样本分别列出样本量、命中率和平均方向收益，收益按当前可用的完整日线计算。新闻回放按符合标的及关键词的最早归档证据入样，使用该证据原始发布时间和本机采集时间中的较晚者。宏观回放使用本机报告首次捕获的宏观新值和历史观测修订。分析 CPI 预期差还需要独立的历史一致预期数据。回放范围由实际可用的完整日线和归档材料决定。采集暂时无行情时，持仓估值和回放可沿用最近有效的归档日线，并标明截止日期和过期状态。

价格规则回放可填写每边交易费用（基点），按入场与离场的各自成交金额扣除。净超额使用相同入场与离场收盘价的做多净收益作比较。各持有窗口可能重叠，页面显示每次信号的平均收益。

「预测与回测 → 历史回放」的策略净值按单个持仓逐日计算，持有期间跳过重叠信号，退出当日可重新入场。对照基准为同一标的在所选时段买入并持有，两边均计入费用。可对比全期、样本内和样本外的净值曲线与最大回撤。默认以较早的 70% 日线为样本内，也可指定样本内最后一天。分段验证会排除观察或持有窗口跨越分界的信号。默认允许事后重建并显示笔数，选择「仅时点归档」后只使用当时已留存的信号。表单默认连续 2 日同向，未传 `lookback` 的 API 请求仍默认 3 日。

持仓可手动维护，也可导入含 `instrumentId,quantity` 的 UTF-8 CSV，可选列为 `entryPrice,sector,leverage,thesisId`。更新已有标的时，省略的字段保留原值。明确留空会清除成本或主题关联，并将行业或杠杆重置为「未分类」或 1。最多 100 笔、65,536 个字符。用「预览更改」查看新增、更新和未变项。确认时会重新校验原始 CSV 和持仓版本，版本冲突时可「重新核对」。整份文件通过验证后一次写入，未列出的持仓保持不变。

在「个人持仓」用「记录买入」建仓或加仓，买入手续费计入移动加权平均成本。减仓时按成交价减原单位成本乘以卖出数量，再扣除卖出手续费。清仓后操作记录和分币种累计已实现收益继续保留。缺少单位成本时先编辑补录。手动编辑、移除和 CSV 导入只校正持仓，不结算收益。所有操作均为本地记账，不会向交易所或券商下单。

持仓页按同币种的已估值市值计算单一持仓权重，显示最大持仓及前三大持仓的合计权重。真实行情和样例各自计算，沿用的过期行情计入对应估值组。

### 确认财报日程与预期差回放

「财报与预期」在真实数据模式下可直接读取美光（MU）的官方 RSS 来确认财报日期。在「系统设置 → API 凭据」添加免费档 Finnhub 或 Alpha Vantage 密钥，即可自动归档与公司公告同一标的、同一美东日期的市场预期。两家来源和公司公告各有链接，预计日期只有匹配公司公告后才会进入确认日历。当前免 Benzinga 的发行方确认覆盖美光。 [美光官方 RSS](https://investors.micron.com/rss/pressrelease.aspx) · [Finnhub 财报日历](https://finnhub.io/docs/api/earnings-calendar) · [Alpha Vantage 财报日历](https://www.alphavantage.co/documentation/#earnings-calendar)

Finnhub 财报日历提供同口径的非 GAAP 预期值与实际值，可用于 EPS 预期差回放。Alpha Vantage 日历提供 EPS 预期和财季截止日，EPS 口径未注明，因此只归档预期。Alpha Vantage 至多每两小时请求一次，给免费密钥的其他用途留出额度。自动研究开启时，发行方日历和 Finnhub 每 15 分钟核对近 14 日及未来 45 日的日期，也可使用页面的刷新按钮。配置有 Benzinga Earnings 权限的 Massive 密钥时，覆盖未启用免费来源的研究配置，并保留已有归档。 [Alpha Vantage 免费额度](https://www.alphavantage.co/support/) · [Massive / Benzinga 财报接口](https://massive.com/docs/rest/partners/benzinga/earnings)

Richman 将财报日美东零点以前、本机实际采集且来源尚未返回实际值的 EPS 和营收一致预期写入 SQLite。数值、口径或计划日期变化时保留新版本。已观察到实际 EPS 后，首个实际值与本机观察时间作为回放输入。页面同时列出供应商计划时间、供应商更新时间与本机归档时间。调整后的报告日期用于重新核对快照资格，历史接口中的估计值无法补成过去的快照。回放只使用财季、币种和 EPS 口径匹配的公告前快照。

在「财报预期差回放」选标的、期限、每边费用和美东分界日。回放使用 Q1 至 Q4 财报。Finnhub 要求本机在公司确认的财报日当天或之后首次读到实际值，Benzinga 核对供应商更新时间也在财报日当天或之后。规则固定为实际 EPS 高于预期看涨、低于预期看跌。比例预期差以预期值的绝对值为分母，预期为零的样本排除。模拟从本机首次观察到实际 EPS 后的下一个常规开盘入场，按第 N 个交易日收盘离场，两边按成交额扣费。基准用同一时段做多。分界日含在较早样本内，样本外只包括之后公布和入场的财报，跨界样本排除。保留同一分界和同一规则，可重复核对样本外结果。

首次有效营收与 EPS 分别归档，迟到的营收不会改写 EPS 的首次观察时间。Finnhub 在确认日期之前出现过的实际 EPS，即使中途消失后重新出现，也不会作为新的公告后样本入选。

回放提交后，参数会保存在页面地址中。重新打开链接或使用浏览器后退时，终端会按这些参数和届时可用的归档重新计算。更改参数会隐藏旧结果，切换日历标的会清除上一标的的回放。日历日期和回放的财报日期可以独立设置。

真实样本从开启采集后逐步积累，并受可用完整日线长度限制。离线模式可点击「运行 AAPL 样例」，查看四期财报在分界日 `2026-07-01` 前后的分组结果。

### CPI 公告事件研究

在「数据源管理」查看最近成功时间、已核实公告、缺期与下次重试，也可手动同步。真实模式下，开启 `RICHMAN_RESEARCH_AUTO=1` 后，现有调度器从 2023-11 参考月开始分批回填，并按天检查最近 90 天和未来 45 天。到期计划会提前安排检查，失败时退避重试。BLS 公告正文和 Table A 确认首发时间与四项初值。BLS 日历、FRED 和 ICS 只提供候选，未配置密钥时仍能通过公开源同步。独立的 ALFRED 公告日版本只用于核验。离线 demo 只读本地 CPI 记录，不会自动填充真实事件或联网。

在「预测与回测 → 历史回放」选择「CPI 公告事件研究」。可指定时区明确的截止时间、参考月区间（最多 120 个月）或滚动 36 个月。默认按总体季调环比、`manual_verified` 来源、市场共识和 `strict_archive` 重建。没有合格预期仍可查看全部公告。预期按来源和类别单独选取，市场共识不使用模型估算或机构自家预测补缺。[预期来源、证据、授权边界与导入方法](docs/cpi-evidence.md)

- 严格档案模式要求公告前可核验的公开证据。本机模式 `as_operated` 还要求公告前已收到预期、公告时已收到初值。探索模式 `exploratory` 容许未验证的历史预期，隐藏胜率与区间。
- D0 为公告后首次交易所收盘。D1、D5 各自顺延 1、5 个交易日。每个期限只要求 SOXX 和 QQQ 均有 D0 前一交易日与目标交易日的收盘价。未收盘、缺行情和有效样本分别计数。跑赢比例为该期限超额收益为正的期数除以有效期数，零样本返回空值。
- [Kibot 访客接口](https://www.kibot.com/api/api-access.html)提供事后拆股与现金分红复权日线，仅作历史反应标签，包含隔夜与公告前波动。前收盘价在读到公告时已无法成交。请遵守[Kibot 使用许可](https://www.kibot.com/license.html)。

升级时，首次打开可写研究库会在原 SQLite WAL 库中增建公告、版本、初值与修订、预期、状态、租约、行情缓存和冲突表。旧报告、凭证和订阅保留原样。只读 MCP 不执行迁移。大范围回填可能需要多轮，状态栏会标出未完成的范围。

### 只读 MCP

在支持 stdio MCP 的客户端中注册下列命令。客户端工作目录使用仓库根目录，也可以在客户端配置中指定 Python 的绝对路径和研究库路径。

```sh
.venv/bin/python -m backend.research_mcp
# Compose 部署
docker compose exec -T backend python -m backend.research_mcp
```

工具可读市场研究、金融事件、研究历史、价格回放和持仓。默认返回合成证据和有限的报告元数据。为获准读取真实归档及持仓的本地客户端设置 `RICHMAN_MCP_LOCAL_DATA=1`，自定义研究库时同时设置 `RICHMAN_RESEARCH_DB`。Compose 客户端在 `exec` 中传入 `-e RICHMAN_MCP_LOCAL_DATA=1`。MCP 以只读模式打开研究库。手工余额、净资产快照、收支和预算未作为 MCP 工具发布。

## 本地联调

在仓库根目录使用 Python 3.13 启动服务。以下命令使用独立的临时研究库，在三个市场读取离线样例，并用本地规则生成解读。

```sh
python3.13 -m venv .venv
.venv/bin/python -m pip install -r backend/requirements.txt
richman_demo_dir=$(mktemp -d)
env -u RICHMAN_CRYPTO_SOURCES \
  -u RICHMAN_EQUITY_VENDORS -u RICHMAN_CRYPTO_VENDORS -u RICHMAN_NEWS_VENDORS -u RICHMAN_FX_VENDORS \
  -u RICHMAN_FILINGS_VENDORS -u RICHMAN_MACRO_VENDORS -u RICHMAN_PREDICTION_VENDORS \
  -u RICHMAN_AIHOT_URL -u RICHMAN_AIHOT_QUERIES -u RICHMAN_SEC_USER_AGENT -u RICHMAN_SEC_CIKS -u RICHMAN_RESEARCH_RSS \
  -u RICHMAN_RESEARCH_DERIVATIVES -u RICHMAN_LOCAL_MODEL_URL -u RICHMAN_LOCAL_MODEL \
  -u RICHMAN_LOCAL_MODEL_TRUSTED_HOSTS \
  -u RICHMAN_LOCAL_MODEL_TIMEOUT_SECONDS -u RICHMAN_LOCAL_MODEL_MAX_TOKENS \
  -u RICHMAN_BRIEF_NOTIFICATION_URLS -u RICHMAN_RESEARCH_NOTIFICATION_URLS -u RICHMAN_RESEARCH_APP_URL \
  -u RICHMAN_POLYMARKET_WEBHOOK_URL -u RICHMAN_RESEARCH_POLYMARKET_CONDITION -u RICHMAN_RESEARCH_POLYMARKET_ASSOCIATIONS \
  -u RICHMAN_RESEARCH_AUTO -u RICHMAN_RESEARCH_INSTRUMENTS -u RICHMAN_EQUITY_DIRECTORY -u RICHMAN_PORT -u OPENAI_MODEL \
  RICHMAN_DATA_MODE=demo RICHMAN_POLYMARKET_MODE=demo \
  RICHMAN_RESEARCH_DB="$richman_demo_dir/research.sqlite3" \
  .venv/bin/python -m uvicorn backend.app:app --host 127.0.0.1 --port 8000
```

另开一个终端，在仓库根目录使用 Node.js 22.12 或更新版本启动界面。

```sh
npm --prefix frontend ci
npm --prefix frontend run dev
```

打开 `http://127.0.0.1:5173/` 进入市场总览。窄屏可从「终端导航」展开各组页面。前端构建使用 `npm --prefix frontend run build`，构建后可用 `npm --prefix frontend run preview` 预览。

OpenAPI 契约位于 `backend/openapi.json`，运行时可从 `http://127.0.0.1:8000/openapi.json` 读取。开发与构建预览都默认将同源 `/api` 转发到 `http://127.0.0.1:8000`。后端端口变更时，启动前端时设置 `RICHMAN_API_TARGET`。

| 接口 | 用法 |
| --- | --- |
| `POST /api/v1/research/lab/cpi-sync` | 手动检查公告，支持可选的 `startMonth`、`endMonth`、`rolling36`。返回调度状态与各来源采集结果。 |
| `POST /api/v1/research/lab/cpi-study` | 空请求体可用。除参考月筛选外支持 `asOf`、`metric`、`mode`、`provider`、`expectationKind`。显式指定历史截止时从公告归档重建。 |
| `GET /api/v1/research/overview` | 返回最新的市场总览。可用 `period` 选择 `premarket`、`intraday`、`close` 或 `weekly`。没有报告时返回 `null`。 |
| `GET /api/v1/research/wealth` | 按 `currency` 返回当前估值、明细和历史快照，缺少必要行情时完整净资产为 `null`。 |
| `GET /api/v1/research/cashflow` | 按 `month` 和 `currency` 返回分月收支、预算、当月明细和版本。追加 `/summary` 仅返回所选月汇总。 |
| `POST /api/v1/research/cashflow/import/preview` | 提交 `{ "csv": "…" }`，检查错误和重复记录。确认时向 `/api/v1/research/cashflow/import` 提交原文、`revision` 和可选的 `includeDuplicates`。 |
| `POST /api/v1/research/run` | 传入 `{ "period": "intraday" }` 生成并归档报告。`409 research_running` 表示已有研究运行。 |
| `GET /api/v1/instruments` | 返回标的列表。美股 ID 包含交易所 MIC，例如 `XNAS:AAPL`、`XNYS:IBM`。加密货币 ID 形如 `CRYPTO:BTC-USD`。 |
| `GET /api/v1/instruments/{id}/overview` | 返回 `snapshotId`、最多 252 根日 K、逐日 `indicators`、新闻、两组来源状态和 `evidence`。日 K 与指标按 `sessionDate` 升序，可按日期关联。 |
| `GET /api/v1/instruments/{id}/quote` | 返回最新美股报价的 `source`、`price`、`asOf` 和 `dayChangePct`。无可用报价时返回 `null`。 |
| `POST /api/v1/instruments/{id}/brief` | 传入 `{ "snapshotId": "…" }`，返回中文观察、风险、下一步研究建议和局限。 |

同一服务进程内，多个页面查看相同交易对时共用上游连接。美元交易对的 Coinbase 推送受限或中断时，自动改为每 15 秒查询[最近一笔成交](https://docs.cdp.coinbase.com/api-reference/exchange-api/rest-api/products/get-product-ticker)，标为「定时」，每 8 次查询后尝试恢复推送。推送与查询都使用交易所提供的成交时间。

`WS /api/v1/live/instruments/{id}` 推送单笔 `LatestQuote`。`WS /api/v1/live/prediction-markets/{conditionId}` 推送该合约的盘口。浏览器使用同源连接，Vite 和 Compose 均转发 WebSocket 升级。

`dayChangePct` 使用百分数，例如 `1.25` 表示上涨 1.25%。SMA20 和 SMA50 使用对应窗口的收盘价，历史样本不足时该值为 `null`。新闻限最近七天，按文章 ID 和 URL 去重，最多返回 20 条。两组来源状态各自返回 `source`、`fetchedAt`、`through`、`status`。自造样例的时间和 `fresh` 状态以固定的样例截点为准。

用 `overview.evidence` 按 `id` 解析解读条目的 `evidenceIds`。`bar` 和 `indicator` 使用 `sessionDate` 定位，`indicator` 另含 `metric`。`news` 使用 `newsId` 查找新闻和原文链接。收到 `409 snapshot_changed` 时重新请求概览，`502` 表示解读结构或引用无效，`503 brief_unavailable` 表示解读服务不可用。

```sh
richman_snapshot_id=$(curl -fsS http://127.0.0.1:8000/api/v1/instruments/XNAS:AAPL/overview \
  | .venv/bin/python -c 'import json, sys; print(json.load(sys.stdin)["snapshotId"])')
curl -fsS http://127.0.0.1:8000/api/v1/instruments/XNAS:AAPL/brief \
  -H 'Content-Type: application/json' \
  --data "{\"snapshotId\":\"$richman_snapshot_id\"}"
```

## 解读完成通知

在「系统设置 → 通知渠道」分别填写解读完成通知和研究通知的 [Apprise](https://github.com/caronc/apprise) 地址，多个地址以空格分隔。地址包含凭据，保存后只显示配置状态。页面允许常用远程渠道，包括下表三种渠道、Slack、邮件和 JSON Webhook。其他 Apprise 插件由部署端管理。后端需能访问目标服务。也可在部署时使用 `RICHMAN_BRIEF_NOTIFICATION_URLS` 和 `RICHMAN_RESEARCH_NOTIFICATION_URLS` 锁定对应渠道。

| 渠道 | Apprise 地址 | 渠道侧准备 |
| --- | --- | --- |
| Telegram | `tgram://BOT_TOKEN/CHAT_ID` | 用 BotFather 创建机器人。私聊先向机器人发送 `/start`，群聊或频道需加入机器人并授予发消息权限。 [Telegram 配置](https://appriseit.com/services/telegram/) |
| 飞书 | `feishu://WEBHOOK_TOKEN` | 在目标群添加自定义机器人，取 webhook 最后一段作为 token。可在机器人设置中使用关键词 `Richman` 或后端出口 IP 白名单。若强制验签，可另接支持签名的 Shoutrrr 发送组件。 [飞书配置](https://open.feishu.cn/document/ukTMukTMukTM/ucTM5YjL3ETO24yNxkjN) · [Shoutrrr](https://shoutrrr.nickfedor.com/v0.23.0/services/chat/lark/) |
| Discord | `discord://WEBHOOK_ID/WEBHOOK_TOKEN` | 用具备管理 Webhook 权限的账号在目标频道创建 Webhook，取地址最后两段。 [Discord 配置](https://appriseit.com/services/discord/) |

```dotenv
RICHMAN_BRIEF_NOTIFICATION_URLS='tgram://BOT_TOKEN/CHAT_ID feishu://WEBHOOK_TOKEN discord://WEBHOOK_ID/WEBHOOK_TOKEN'
```

在页面保存测试目标的实际地址后，在 AAPL 点击「生成解读」，也可调用上面的 `POST /api/v1/instruments/XNAS:AAPL/brief`。启用后，每次成功生成解读都会触发通知。接口先返回解读，后台随后尝试发送标的 ID 和完成状态，并在服务端日志记录各渠道结果。试发时到目标会话核对内容。进程中断时待发通知可能丢失。清除页面保存的地址即可停止后续通知。若渠道由环境变量锁定，先移除变量并重启后端，再检查页面是否还有保存的地址。

## 美股行情来源

美股概览使用拆股调整的日线计算量价指标。为 252 根日线补齐 SMA50 需要覆盖最近 301 个可用交易日。交易所实际收盘满 20 分钟后才纳入当日，提前收市按实际收盘时间计算。

下表为正式版默认的美股日线顺序。设置页自定义顺序或非空的 `RICHMAN_EQUITY_VENDORS` 会覆盖默认值。

| 日线顺序 | 来源 | 配置和覆盖 |
| --- | --- | --- |
| 首选 | [yfinance](https://ranaroussi.github.io/yfinance/) | 通过第三方开源客户端读取 Yahoo Finance 的数据。供个人研究，须遵守数据来源的使用条款。 |
| 备选 | [Alpaca Basic](https://docs.alpaca.markets/docs/market-data-faq#historical-data) | 免费的历史 SIP 日线覆盖全美交易所，查询截止时点须早于最近 15 分钟。在系统设置填写 Key ID 和 Secret Key。 |
| 备选 | [Massive Stocks Basic](https://massive.com/docs/rest/stocks/aggregates/custom-bars) | 免费层提供两年日末历史。在系统设置填写 Massive 凭据，也可使用已有的 Stocks 订阅。 |

日线覆盖不足、限流或请求失败时，按需查询下一个已启用的来源。若数据都不完整，优先使用截至交易日较近的来源，同一交易日优先使用历史更长的序列。日 K 和指标使用同一来源，由 `marketMeta.source` 标明。历史不足的指标返回 `null`。Alpaca 日线缓存在服务进程内，收到 `429` 后按上游限流头暂停请求。新闻独立按新闻来源顺序读取。

目录检索使用 `GET /api/v1/instruments/directory?q=VOO`。过滤测试标的和不支持的证券，已加入本地目录的标的由本地检索提供。文件在服务进程缓存六小时，拒绝采集日期超过七天的文件。确认添加时 `POST /api/v1/instruments/directory` 提交搜索返回的 `instrumentId` 和 `name`，服务重新核对目录。带类别的代码如 `XNYS:BRK.B` 在本地保留点号，发往 Yahoo 时转换为 `BRK-B`。

### Massive 日线和新闻

安装依赖后，在仓库根目录启动服务，再在系统设置中填写 Massive 凭据。

```sh
.venv/bin/python -m uvicorn backend.app:app --host 127.0.0.1 --port 8000
```

日线查询截止到最近可用的美东交易日，使用拆股调整的历史数据。行情及上游指标按交易日复用缓存，新闻缓存一小时。美股行情、指标、新闻和分页共用每滚动 60 秒 5 次的请求预算。未缓存的标的可能因限流返回部分数据。已有行情或新闻缓存时保留原数据并标明时效。 [Massive 基础套餐请求额度](https://massive.com/knowledge-base/article/what-is-the-request-limit-for-massives-restful-apis)

SQLite 默认保存在 `~/.cache/richman/massive-stocks.sqlite3`，可用 `RICHMAN_MASSIVE_CACHE` 设置单独的本机文件。上游返回 `401` 会清除该账号缓存，`403` 会清除被拒绝的数据缓存。更换 Key 时清除旧数据。订阅到期时，停止服务并移除对应的本机缓存文件。

本机验收可分别读取 `GET /api/v1/instruments/XNAS:AAPL/overview` 和 `GET /api/v1/instruments/XNYS:IBM/overview`。仅启用 Massive 时，冷缓存下两次请求间隔至少一分钟，并核对 `marketMeta.source` 与 `newsMeta.source` 都为 `massive`。显式设置 `RICHMAN_EQUITY_VENDORS=alpaca,massive`、`RICHMAN_NEWS_VENDORS=massive` 且 Alpaca 历史覆盖完整时，应显示 `marketMeta.source=alpaca` 和 `newsMeta.source=massive`。最后一个 `sessionDate` 应为最近可用美东交易日，新闻应包含原发行方和原文链接。重新打开同一标的应复用有效缓存。实际 Key 和真实响应留在账号持有人本机。

### 美股技术指标

详情页按同一交易日对齐价格、成交量、指标和解读引用。Massive 日线按美东交易日聚合，价格和成交量使用该接口的拆股调整口径。成交量单位为股，可含小数。价格收益率不含股息。 [日线接口](https://massive.com/docs/rest/stocks/aggregates/custom-bars) · [成交量口径](https://massive.com/knowledge-base/article/why-does-volume-return-as-a-decimal-value-from-the-aggregates-endpoint)

使用 Alpaca 日线时，所有量价指标都从该来源的日线计算。使用 Massive 日线时，SMA20、SMA50 和 RSI(14) 取自 Stocks Basic 已包含的日线指标 API，参数为拆股调整和收盘价。冷缓存下，单个标的通常需要 5 次 Massive 请求，先取实际日 K 和新闻，再取三项上游指标。 [Massive 指标覆盖与补值说明](https://massive.com/blog/new-technical-indicators-apis)

| 字段 | 口径 |
| --- | --- |
| `volumeAvg20` | 此前连续 20 个交易日的成交量算术平均，窗口截止于当日前一交易日。 |
| `relativeVolume20` | 当日成交量除以前 20 日均量，以倍数表示。 |
| `rsi14` | Massive 行情使用上游 14 日 RSI，起算与平滑以供应商的结果为准。Alpaca 行情和本地样例用 14 次收盘变动的均值起算，随后用 Wilder 平滑，全平为 50。 |
| `atr14` | 真实波幅取当日高低差和最高价、最低价各自距昨收的绝对差的最大值。取最初 14 个真实波幅的均值，随后用 Wilder 平滑，单位与报价相同。 |

本地 Wilder 平滑按 `(上期值 × 13 + 当期值) ÷ 14` 更新。RSI 和 ATR 至少需要 15 根连续日线。缺失交易日或不完整日 K 会重启计算窗口，周末和休市日自然跳过。由于 Massive 会前值填充，均线和 RSI 只展示达到最小连续日线要求、且与行情日期匹配的上游值。上游 RSI 的平滑历史可能包含更早的缺口。缺失的上游指标返回 `null`。单日缺成交量时仍显示价格，量比为 `null`，此前 20 日完整时仍可显示基准均量。当日零量且基准大于零时量比为 0，基准为零时量比为 `null`。页面以 `—` 表示空值。过期缓存的结果保留数据截止时间和来源状态。

## 加密货币日线

使用 `GET /api/v1/instruments` 查找 `assetClass=crypto`，再通过概览接口读取 `CRYPTO:BTC-USD`、`CRYPTO:ETH-USD`、`CRYPTO:BTC-USDT` 或 `CRYPTO:ETH-USDT`。页面从 `instrument.quote` 读取报价币种，从 `marketMeta.venue` 读取交易场所。日线按 UTC 划日，包含已收盘的周末，`marketMeta.through` 为最后一根日线结束的 UTC 零点。当前交易对提供日 K、指标和解读，新闻面板显示接入状态。

在目标运行地核对访问和用途许可后，可用 `RICHMAN_CRYPTO_VENDORS` 配置尝试顺序。旧配置 `RICHMAN_CRYPTO_SOURCES` 非空且新变量未设置时，沿用旧配置的来源集合和旧版优先级。正式版缺少可用上游时报告不可用。演示版默认使用本地合成数据。

| 配置值 | 报价币 | 场所和凭据 |
| --- | --- | --- |
| `coinbase` | USD 首选 | [Coinbase Exchange 公共蜡烛图](https://docs.cdp.coinbase.com/api-reference/exchange-api/rest-api/products/get-product-candles)，无需密钥。 |
| `yfinance` | USD 备选 | 通过 Yahoo Finance 读取加密货币日线，无需密钥。 |
| `massive` | USD 备选 | 多交易所聚合，需要具备对应权限的 Massive 凭据。Currencies 与 Stocks 各有独立预算。 |
| `okx` | USDT 首选 | 欧易（OKX Spot）官方公共现货行情，无 Key，使用 `1Dutc`。 |
| `binance` | USDT 备选 | 币安（Binance Spot）官方公共现货行情，无 Key。 |

例如 `RICHMAN_CRYPTO_SOURCES=massive,coinbase` 启用 USD 主备。启用多源时，优先使用覆盖最近已收盘 UTC 日且可预热 SMA50 的完整连续序列。回退后根据所选来源的整段行情重算指标，短历史只计算有足够样本的值。加密行情缓存保存在服务进程内，真实证据留在本机。

## AIHOT 新闻

在独立的 AIHOT 实例中启用采集和模型处理，配置所需信源并将参与方式设为 `editorial`。richman 读取 AIHOT 公开 API 中已进入「全部动态」搜索范围的文章。信源格式见 [AIHOT 信源文档](https://github.com/KKKKhazix/AIHOT/blob/a4af5ac64660284ed91c29a45bc66125fadf2b98/docs/sources.md)。

在「系统设置 → 新闻与披露」中一起保存 AIHOT 实例地址和标的搜索词映射。使用 Docker Compose 时，实例地址需能从 backend 容器访问，例如 Docker Desktop 上宿主机的 `http://host.docker.internal:3000`。若要在部署时锁定这两项，可按以下示例配置环境变量并重启后端。

```sh
export RICHMAN_AIHOT_URL=http://127.0.0.1:3000
export RICHMAN_AIHOT_QUERIES='{"XNAS:AAPL":"Apple","CRYPTO:BTC-USD":"Bitcoin"}'
```

正式版默认在 Yahoo Finance 之后尝试 AIHOT。需要优先读取 AIHOT 时，在标的新闻调用顺序中将它移到首位。每次请求读取最近七天按原始发布时间排序的首批最多 100 条搜索结果，去重后展示最多 20 条。使用 AIHOT 时，`newsMeta.source` 为 `aihot`，新闻包含标题、发布方、发布时间和原文链接。

复验时可用一条标题含 `Apple`、`pubDate` 在七天内的 RSS 新闻。使用本机 RSS 服务时，在 AIHOT 的 `PRIVATE_FEED_HOSTS` 加入该服务的主机名。采集并处理后，先确认 AIHOT 公开接口能搜到条目，再确认 richman 概览中的新闻和证据引用。

```sh
curl -fsS --get "$RICHMAN_AIHOT_URL/api/v1/items" \
  --data 'mode=all&window=7d&by=published' --data-urlencode 'q=Apple'
curl -fsS http://127.0.0.1:8000/api/v1/instruments/XNAS%3AAAPL/overview
```

## Polymarket 只读市场

列表接口 `GET /api/v1/prediction-markets` 返回二元市场摘要。选择市场后，页面调用 `GET /api/v1/prediction-markets/{conditionId}`，展示市场隐含概率、原始规则、澄清、判定来源和结算。真实列表支持金融、经济与加密货币分类，当前页可按交易状态、关键词筛选和排序。列表的成对参考价、24 小时成交量与详情的盘口各有独立时点。已结算的详情展示官方结果和各结果兑付比例。[Polymarket 市场目录](https://docs.polymarket.com/api-reference/markets/list-markets-keyset-pagination)

详情历史图使用 `GET /api/v1/prediction-markets/{conditionId}/history?outcome=0&interval=1w`，可查看两个结果的近 1 日、1 周或 1 月价格。按实际时间间隔绘制，缺失数据不会用当前报价补齐。历史价格只读，缓存 120 秒。[官方历史价格接口](https://docs.polymarket.com/api-reference/markets/get-a-tokens-price-history)

交易中的官方市场详情订阅 Polymarket 公共盘口 WebSocket。买一、卖一、价差和隐含概率随行情更新。价差不超过 0.10 时使用盘口中点，价差更宽时使用最近成交。断线时详情重新查询交易和结算状态，兑付数据尚未发布时会在页面打开期间有限补查。结算规则仍可在详情页查看。

| 离线样例 `conditionId` | 浏览器验收 |
| --- | --- |
| `0x0000000000000000000000000000000000000000000000000000000000000001` | 交易中，Yes 为 47%（盘口中点、价差 0.10），No 为 53%（最近成交、价差 0.14）。规则截止为 21:00 UTC，市场结束时间为 22:00 UTC。含一条澄清，判定机构为「样例观测站」。 |
| `0x0000000000000000000000000000000000000000000000000000000000000002` | 已结算，Yes 和 No 分别兑付 100% 和 0%，结算时间为 2026-11-30 21:10 UTC。 |

从列表打开两个样例，核对标题旁的「本地样例」和上述结果。可直接访问 `/prediction-markets/<conditionId>` 复验详情。后端离线样例的来源为合成机构。官方子市场及判定来源链接、缺失行情、争议和均分兑付可用 `backend/tests/test_polymarket.py` 的固定模拟上游用例复跑。

Docker 默认读取 Polymarket 官方公共 API。直接启动后端时，可将 `RICHMAN_POLYMARKET_MODE` 设为 `live` 启用官方 API。本地联调默认使用 `demo`。真实模式的列表读取未关闭市场，已关闭市场可通过完整条件 ID 打开。行情缓存 30 秒，市场元数据、澄清和结算缓存 60 秒。行情刷新失败时，详情继续显示可用的规则和来源，并标明报价缺失。

### 新事件机会通知

在实时模式下启用 Polymarket 官方来源，在「系统设置」中保存获准接收行情摘要的 HTTP(S) Webhook 地址，再重启后端。也可通过 `RICHMAN_POLYMARKET_WEBHOOK_URL` 锁定该地址。服务启动时扫描一次，每轮结束 60 秒后再次检查，按创建时间翻页覆盖最近一小时内仍开放的事件。

同一二元市场的两种结果各买至少 10 份，同时满足盘口的最小订单份数和每边 1 美元的最低买入额。按两边的卖盘逐档计算买入成本和市场适用的 taker 手续费。只有两边都能买足，且每对 1 美元的兑付扣除成本和手续费后仍为正，才发送通知。超过两分钟的盘口、未知费率及不支持的费率曲线会被跳过。

Webhook 接收 JSON，包含事件链接、子市场条件 ID、每边成交均价和最差报价、预计总手续费及净收益。首次成功通知后，同一事件 ID 在并发或重启后仍会跳过。去重状态默认保存在 `~/.cache/richman/polymarket-alerts.sqlite3`，可通过 `RICHMAN_POLYMARKET_ALERTS_DB` 指定本机文件。多个后端进程需共享同一文件。接收端可用 `Idempotency-Key` 对超时或进程中断后的重试去重。盘口随时会变化，估算仅计入交易手续费。

## 云端解读

按「本地联调」启动离线样例，再在「系统设置 → API 凭据」保存 OpenAI 密钥。默认模型为 `gpt-4.1-mini`，可在「系统设置」中换成支持 Responses API 结构化输出的模型，也可通过 `OPENAI_MODEL` 锁定。无 OpenAI 凭据时，解读使用本地规则。

在「美股」选择 AAPL，点击「生成解读」，核对结果中的「云端解读基于自造样例」提示以及行情、指标和新闻引用。也可用上面的 `overview` 和 `brief` 命令发起同一次验收。

请求采用单次结构化输出，设置 `store:false`。云端只接收获准的自造证据字段，包括最近收盘价、最近指标和样例新闻标题及时间。每次请求使用新的引用 ID，服务端只接受该次请求发送的引用，再映射回 `overview.evidence`。

真实数据按来源许可在本机展示。云端放行需核实来源及字段授权和云账户的数据处理配置。混合快照会在 `limitations` 中说明被排除的来源。没有获准的证据时，`brief` 返回空的研究条目和局限说明，且不发起云请求。

## 数据适配器

实现 `backend/market.py` 定义的 `MarketDataProvider` 协议，通过 `backend.app.create_app(provider=..., crypto_provider=...)` 注入。适配器的 `instruments()` 提供标的列表，`snapshot(instrument_id)` 提供标准化日线、新闻与来源状态。要为 252 根日线都计算 SMA50，适配器需提供至少 301 根日线。可用 `interpret=` 注入解读器，应用负责校验快照和引用。

`demo` 是后端自造样例的保留来源标签。真实数据适配器应使用自身固定的来源标识。

## 验证

```sh
.venv/bin/python -m pip install -r backend/requirements-dev.txt
.venv/bin/python -m unittest discover -s backend/tests -v
node --test frontend/tests/*.test.mjs
npm --prefix frontend run build
```

CI 运行后端单元测试和契约检查、CPI 与数据源页面的离线渲染测试、前端构建以及 Chromium 验收。在本机运行下列命令前，先按前面的步骤安装依赖并构建前端。浏览器验收用独立的临时研究库生成报告，从证据和研究历史核对同一份归档。

```sh
npm --prefix frontend exec -- playwright install chromium
npm --prefix frontend run test:e2e
```

用公开 AAPL 日线复算指标。回放 2015-12-08 至 2017-02-16 的 301 个交易日，读取样本的 OHLC 和 Volume 列，用 Decimal 分别核对 252 个交易日的七项指标。2017-02-16 的对照值为前 20 日均量 33,015,870 股、相对成交量 0.669920 倍、Wilder RSI(14) 88.716980 和 ATR(14) 1.577531 USD。回放以独立结果模拟 SMA 和 RSI 端点，检查上游字段的日期对齐。 [固定版本样本](https://github.com/plotly/datasets/blob/6a88de1c9a95f0019566d3b568eb26444feda686/finance-charts-apple.csv)

```sh
aapl_sample=$(mktemp)
curl -fsSL https://raw.githubusercontent.com/plotly/datasets/6a88de1c9a95f0019566d3b568eb26444feda686/finance-charts-apple.csv -o "$aapl_sample"
RICHMAN_AAPL_HISTORY_CSV="$aapl_sample" .venv/bin/python -m unittest backend.tests.test_massive_stocks.MassiveStocksTest.test_public_aapl_history_matches_decimal_reference -v
rm "$aapl_sample"
```

在市场总览生成一份周报，从证据链接打开来源，再到「研究历史」检查报告可回查。从「情报中心」筛选 MU，建立主题并保存一次修订。在「自动研究任务」输入「每 4 小时跟踪 MU 供需变化」生成配置并保存。可用上一节的 CSV 列录入样例持仓，在「预测与回测」记录方向预测并运行价格规则回放。禁用真实来源时结果标记为「本地样例」。

「研究历史」按报告生成日期筛选，「情报中心」按事件发布时间筛选。两处都可组合选择标的、投资主题和研究任务。起止日期按 UTC 计算，包含当天。报告按归档中的行情快照、证据和主题评审匹配。情报的任务筛选返回曾收录在该任务报告中的事件。列表可翻到更早的记录，旧报告内的证据仍打开当时的归档版本。

`GET /api/v1/research/history` 与 `GET /api/v1/research/events` 接受 `start`、`end`、`instrument`、`thesis`、`task` 和 `limit`。翻页时保留筛选条件，将 `Next-Cursor` 或 `Previous-Cursor` 响应头的值作为 `cursor` 传入。响应体仍为数组。

从「美股」和「加密货币」分别切换 AAPL、IBM 和 BTC／ETH 的 USD、USDT 交易对，核对日 K、均线和报价单位。美股和加密详情随所选日线更新成交量、均量、相对成交量、RSI 和 ATR。在 AAPL 生成解读，从引用跳至对应日 K、指标或本机样例新闻原文。Polymarket 的交易中和已结算市场可用上文两个样例 ID 复验。
