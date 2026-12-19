# Richman 财经采集器

基于 [AIHOT 固定版本](https://github.com/KKKKhazix/AIHOT/tree/b8563eb69dc64790a650887bb8294f4e9a8ee58d) 改造。上游代码使用 MIT 许可。保留 [LICENSE](LICENSE) 和 [NOTICE](NOTICE)，上游名称、图标以及信源内容各有独立的使用条款。

## 在项目根目录安装

使用 Python 3.13、Git 和符合上游要求的 Node.js 24.22.1 或更高版本。网关、数据源和用户持仓无需提供给安装器。

```sh
.venv/bin/python integrations/aihot/install.py --install
.venv/bin/python integrations/aihot/install.py --check
git -C .aihot-upstream rev-parse HEAD
git -C .aihot-upstream status --short
```

安装器会将固定提交取到独立的 `.aihot-upstream/` 工作树，写入适配文件，并以 `npm ci --ignore-scripts` 安装锁定的依赖。工作树和依赖已从主仓库忽略。已有同一提交的浅克隆也可使用。再次运行时若检测到不同版本或与预期不符的本地修改，安装器会停止。应先保存并核对工作树内的自行修改。

## 运行时

启动 [主动预警](../../docs/radar.md)。后端按[固定信源清单](../../backend/radar_feeds.json)请求美联储货币政策、美国能源信息署、英伟达新闻室、Google Cloud 和 Azure 公开订阅。沿用 AIHOT 的 RSS 和 Atom 解析器，新增从标准输入读取已下载内容的 [read.ts](read.ts)。Richman 负责 HTTP、额度、退避、来源校验、时间过滤与本地去重。解析子进程只收到固定源代号和订阅原文，环境仅设 UTC，输出标题、链接和时间。订阅解析器不抓取链接正文，也不会启动 AIHOT 的编辑模型或 PostgreSQL。

英伟达官方订阅有时会附完整季报。后端只在订阅地址、公告链接、GUID、标题、发布日期、财季及报表勾稽同时通过时，从同一次响应中提取结构化数值。解析过程在本地完成，原文不会落入证据包。只接纳新季度，已归档的同季公告仍由独立下载路径负责更正。标题重复、日期不一致、订阅截断或缺表时仍保留有效标题，独立采集计划不变。美国能源信息署的在役核电增容公告可由终端做单独核验。只有与已完成 PJM 研究的观测相距不超过 36 小时，且标题、发布时间、EIA 官网固定路径和纯数字文章编号都匹配，才可发起一次计量请求。禁止跳转，不开放任意文章下载。核对页面自身地址、标题、日期、申报范围、区域与项目数据。解析失败保留原新闻，不重复请求。其他信源只使用标题、时间和原文链接。

独立工作树还包括六类投研主题、实体词表、品牌文案、检索分类以及面向原始披露的筛选提示词。保留原来的技术主题标识，便于读取历史链接。终端只用其中的采集组件。单独启动上游发布站点、完整工作流或配置上游模型会产生额外的服务和费用，均不属于终端默认启动方式。

## 从公告到复核

Richman 在本机按来源和原文发布时间合并匹配的公告。同一批文件更新时保留首次发现时点。会议纪要、经济预测与英伟达经营公告可进入[公告复核](../../docs/radar.md#公告进入复核队列)。回看从原文发布后开始，实时任务从终端发现后开始。没有可核验的定量数据时，保留待核状态。RSS 正文和标题都不会作为模型指令。

## 不联网核对

依赖安装后，在项目根目录运行以下命令。样例由标准输入提供，网址仅用来验证来源。

```sh
printf '%s' '<rss version="2.0"><channel><item><title>Grid update</title><link>https://www.eia.gov/example</link><pubDate>Thu, 17 Dec 2026 12:00:00 GMT</pubDate></item></channel></rss>' | node .aihot-upstream/scripts/richman-feed.ts richman-eia
npm --prefix .aihot-upstream run typecheck
```

后端未找到对应脚本、Node.js 或 XML 解析依赖时，信源动态中显示「待安装」。安装后下一个可用采集时段会自动接入。仅运行容器版后端时不会自动安装 Node.js 或网关客户端。
