# CPI 公告、预期与历史回放

## 核验范围

截至 2026-12-12，按[美国劳工统计局（BLS）公告归档](https://www.bls.gov/bls/news-release/cpi.htm)逐期核对了 2023-11 至 2026-11 的参考月、公告编号、解禁时间及 Table A。37 个参考月共 36 份公告。[2025-10 因停摆未发布](https://www.bls.gov/cpi/additional-resources/2025-federal-government-shutdown-impact-cpi-faq.htm)，不计为已发布样本。时间以公告正文的美东解禁时刻为代理，按当日夏令时规则转换到 UTC。日历只提供候选时间。

| 指标 | 公告初值可用 | 缺口 |
| --- | ---: | --- |
| 总体环比 `headline_mom`、核心环比 `core_mom`，季调 | 各 35/36 | [2025-11 公告](https://www.bls.gov/news.release/archives/cpi_12182025.htm)只给出 9 月至 11 月的两个月变动 |
| 总体同比 `headline_yoy`、核心同比 `core_yoy`，未季调 | 各 35/36 | [2026-10 公告第 1–2 页](https://www.bls.gov/news.release/archives/cpi_11102026.pdf)说明缺少上年同期基数 |

上述数字来自公开原文的人工核验。核验时在独立临时库中使用提取的字段摘要，摘要哈希只标识这些字段。它们不代表任一本机的自动同步成功率。核对本地实际覆盖请运行下文的 `--report`。

## 如何核对两组历史证据

### 同一份公告，两次独立调查

[2026-11 CPI 公告](https://www.bls.gov/news.release/archives/cpi_12102026.htm)于 2026-12-10 13:30 UTC 解禁。下表按总体环比、总体同比、核心环比、核心同比排列，数值单位为 %，意外值为初值减去相应调查值，单位为百分点（pp）。

| 来源与列 | 总体环比 | 总体同比 | 核心环比 | 核心同比 | 四项意外值（pp） |
| --- | ---: | ---: | ---: | ---: | --- |
| BLS Table A 初值 | −0.1 | 3.7 | 0.2 | 2.9 | — |
| [Scotiabank，第一页](https://www.scotiabank.com/content/dam/scotiabank/sub-brands/scotiabank-economics/english/documents/daily-points/dailypoints20261210.pdf#page=1) 的 Consensus | −0.1 | 3.7 | 0.2 | 2.9 | 0、0、0、0 |
| [SMBC，第六页 Table 1](https://www.smbcgroup.com/americas/getmedia/4c98246b-9e55-4711-9c39-88b6c08d10db/US%20Rates%20Weekly%2020261204.pdf#page=6) 的 Market Consensus (Median) | 0.0 | 3.8 | 0.2 | 2.9 | −0.1、−0.1、0、0 |

- Scotiabank 的 BNS 列是自家预测（0.0、3.8、0.3、3.0），不能用作市场共识。刊头标注 12 月 10 日 07:30 EST，对应 12:30 UTC。所核 PDF 的修改时间为 12:45:20 UTC，回归样例保留两者，用较晚时间限制该版本的可见性。
- SMBC 只采用 12 月 4 日的日期精度。以纽约当日结束时刻作为保守界限，UTC 为 12 月 5 日 04:59:59.999999，精确发布时间留空。SMBC Forecast 列不参与计算。
- 两份资料的刊印时间和文件修改时间都不能单独证明当时的公开上线时刻，也不证明 Richman 已接收。严格档案重建依赖人工核验的版本证据。若无法核实最初公开版本，请用 `manual` 导入。两家数据分别保留，禁止拼接或按表现选源。

在这组核验记录中，`strict_archive` 下每个来源的四项调查各覆盖 **1/36** 份公告，其余各缺 35 份。两个来源都覆盖同一个月。本次临时库的实际导入时间为 2026-12-12 13:36:04 UTC，晚于公告，`as_operated` 各为 **0/36**。这组资料没有提供其他月份或模型预期。

### 初值与修订

[2025-09-11 发布的 8 月公告](https://www.bls.gov/news.release/archives/cpi_09112025.htm)中，总体季调环比为 **+0.4%**。[2026-02-13 公告 Table A](https://www.bls.gov/news.release/archives/cpi_02132026.htm)的 All items 行、Aug. 2025 列为 **+0.3%**。后者作为修订单列，并保留来源和公布日。回放 8 月初值始终用 +0.4%。[ALFRED](https://alfred.stlouisfed.org/help) 的日期级快照可用于同一版本内的指数比值核验，无法证明公告当日盘中的可用时刻。

## 本地导入和复查

在仓库根目录运行命令。使用与后端相同的数据模式及 `RICHMAN_RESEARCH_DB` 配置。先在来源设置中同步目标月份，再导入你有权使用的本地文件。默认不下载第三方预期。输入使用 UTF-8（可带 BOM），上限 64 MiB。建议先看 `--dry-run` 的隔离行号、错误原因和预计覆盖，再决定是否 `--apply`。

```sh
.venv/bin/python -m backend.research_macro_import --provider forex_factory --file /path/to/forex_factory_cache.csv --dry-run
.venv/bin/python -m backend.research_macro_import --provider manual_verified --file /path/to/reviewed.jsonl --dry-run
.venv/bin/python -m backend.research_macro_import --provider manual_verified --file /path/to/reviewed.jsonl --apply
.venv/bin/python -m backend.research_macro_import --report
```

JSONL 每行一项指标。下例展示已人工核对的来源版本。可用 `shasum -a 256` 复核获授权文件的哈希。CLI 记录填写的文档哈希，并另行计算导入文件及记录的哈希，不会联网确认文档真伪。

```json
{"referenceMonth":"2026-11","metric":"headline_mom","provider":"scotiabank","kind":"consensus","forecast":"-0.1%","sourceColumn":"Consensus","sourceUrl":"https://www.scotiabank.com/content/dam/scotiabank/sub-brands/scotiabank-economics/english/documents/daily-points/dailypoints20261210.pdf#page=1","sourceRecordId":"Daily Points 2026-12-10 07:30 EST p.1","evidenceNote":"On Deck · November US CPI · Consensus","publishedAt":"2026-12-10T12:30:00Z","sourceVersionAt":"2026-12-10T07:45:20-05:00","documentSha256":"c31b640727b2936393d25c61692e9118a749a5fd5fdd3f22c68eba715ab68aef","versionVerified":true}
```

- `manual_verified` 需要明确的来源、列名、版本标识、核验说明、时间证据和 `versionVerified: true`。精确时刻必须含时区偏移。仅有日期时用 `"publishedAt":"2026-12-04","sourceTimezone":"America/New_York"`。同日日期不能作为公告前证据。若手头版本晚于原文时间，请同时填写 `sourceVersionAt`。实际接收时间由程序在读取文件完成后记录，无法用文件指定。
- `manual` 与 `forex_factory` 均归为 `historical_unverified`，仅在 `exploratory` 模式可用。CSV 只接受 USD 的 CPI m/m、CPI y/y、Core CPI m/m、Core CPI y/y。带偏移的 DateTime 用于匹配唯一公告，不能用作调查发布时间。只读取 Forecast 作为预期。缺失值（空、—、N/A）保持为空，数值必须带百分号。
- `--report` 按已发布且时间明确的公告计数。每个来源和类别分别给出严格可用预期数 `nStrict`、同时有初值的期数 `nComparable`、公告前本机已持有的合格预期数 `nHeldBeforeRelease`、排除原因及各质量层被选中和未选中的版本数。重复导入保留首次接收时间。同源同刻的不同值要人工复查。
- 在「CPI 公告事件研究」中选择相同来源名、指标、类别与模式重放。导入回归和公告解析回归均可离线执行，测试使用最小表格样例与注入时钟，不访问用户归档。

```sh
.venv/bin/python -m unittest discover -s backend/tests -p 'test_research_macro*.py' -v
```

## 可选的本地实时预期文件

默认关闭。如你已获授权，可让本地数据发布程序在公告前更新一个 JSONL 文件。在实时模式启动后端前，同时设置以下三个环境变量。使用与文件内 `provider` 完全一致的单一来源名。

```sh
export RICHMAN_CPI_LIVE_AUTHORIZED=1
export RICHMAN_CPI_LIVE_PROVIDER=survey
export RICHMAN_CPI_LIVE_FILE="$HOME/richman-data/current-cpi.jsonl"
```

- 启动时文件须已存在，使用普通文件的绝对路径，大小不超过 256 KiB，不接受目录、符号链接、管道或 URL。Richman 仅读取此文件。请让发布程序完整写入临时文件后原子替换，避免读到半条记录。演示模式不采集。
- 沿用上面的审核 JSONL 格式。每批只放一个来源、一个待公布参考月的当前版本。调查和模型须分别标明类别及列名。实时时间精度限定为带偏移的 `publishedAt`，日期级档案请走离线导入。必须提供 `sourceRecordId`、`evidenceNote` 和 `versionVerified: true`。有单独修订时间时填写 `sourceVersionAt`。这些时间必须早于本次读取。原始行保存在本机，请勿在任何字段中写入凭证。
- 自动任务在计划发布前七天内按日检查，最后一天按小时，最后半小时每五分钟。实际采集结束时已到计划发布时刻的批次不会记入公告前快照。回放另按确认的实际公告时间过滤。重复接收相同行保留第一次接收时间。
- 不接受 HTTP 请求指定文件路径。若运行时文件异常或任一行校验失败，本批不入库，已归档的快照仍保留。取消授权时，移除 `RICHMAN_CPI_LIVE_AUTHORIZED` 并重启后端。

## 免费渠道与授权边界

| 渠道 | 能提供什么 | 使用限制 |
| --- | --- | --- |
| [Forex Factory 社区 CSV](https://huggingface.co/datasets/Ehsanrs2/Forex_Factory_Calendar) | 数据集页面标示 2007-01-01 至 2025-04-07，含带偏移的事件时间与预测列 | 页面区间不能证明美国 CPI 四项都有覆盖。需另核实数据来源和使用权限。未批量下载或逐条审计该文件 |
| [Investing.com 经济日历](https://www.investing.com/economic-calendar/cpi-69)及[社区汇编](https://github.com/superpilot69/fred-us-macro-open-data) | 历史事件、预测和前值 | 只有事后导出时按未验证资料处理。逐条确认环比或同比，不得互换。仅支持用户授权后整理成本地 JSONL |
| [Cleveland Fed](https://www.clevelandfed.org/indicators-and-data/inflation-nowcasting) | 模型估算，通常在工作日美东约 10 点更新 | 用 `kind=nowcast` 与 `sourceColumn=Nowcast` 单独导入。当天 10 点的版本无法用于 08:30 的公告前决策 |
| [Trading Economics](https://tradingeconomics.com/api/calendar.aspx) | 调查、机构预测和历史时点查询 | 三者分开看待，未确认长期免费的历史时点权限，未启用付费服务 |

公开可读不等于获准批量采集或再分发。遇到事后更新的新闻或缺少版本依据的预期，保留缺口或选择探索模式。各期限的行情结果另按成熟状态计数，不能据此声称获得公告后可执行的交易收益。

## 怎么读回放结果

- `expectedSamples` 统计窗口内已确认且时刻明确的公告数，包含没有所选初值或预期的公告。计划与未刊月份单列。每期 `windows` 固定列出 D0、D1、D5，只有已收盘且两只标的基准价、目标价均齐备的期限才会写入 `returns`。旧客户端应通过 `horizon` 匹配，按各自的 `nReady` 取分母。
- 预期差按十进制百分数相减。调查先四舍五入至一位小数，再与初值比较是否相等。模型估算的绝对差小于 0.05 个百分点才归入符合预期。两种类别不混合。Wilson 95% 区间描述抽样不确定性，无法消除共同冲击和事件间相关性。
- 严格档案模式还按真实公告顺序逐期对照。各组、各期限只取本次公告美东日期以前已经收盘的收益差。至少有 10 个历史值后，才计算其历史中位数与本期收益差的绝对误差，最后列出平均绝对误差和有效对照数。样本不足时误差留空。价格是事后复权的结果标签，这项对照只用于观察历史样本稳定性。
- 同日其他发布计划取自 CPI 公布前 46 天内最近一份已经完成的研究报告，保留报告链接。日历提示可能同时影响价格的事件。它不确认其他指标已发布，也无法穷尽同日事件。
- `GET /api/v1/research/settings` 中的来源状态反映当前采集情况，不能当成历史回放特征。真实同步时以内容哈希在本机保存压缩的 BLS 原始公告，冲突初值在 `macro_value_conflict` 中待核对。历史回放仍使用已确认的第一份初值。
