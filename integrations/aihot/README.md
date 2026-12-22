# Richman 官方订阅

后端随项目提供[解析器](../../backend/aihot_feeds.py)、[采集调度](../../backend/research_radar_feeds.py)和[标的新闻匹配](../../backend/aihot.py)。无需额外安装、运行独立站点或配置模型。Python 后端和容器版使用同一份实现。

## 使用

1. 正式版打开「系统设置 → 功能开关」，开启「主动预警」和「AIHOT 官方订阅」。保存后自动启动调度。下一轮预警任务会读取订阅开关。
2. 在「主动预警 → 信源动态」查看采集时间、状态和原文链接。订阅随雷达暂停、恢复并共享请求额度。关闭订阅保留历史记录，不影响其他数据源。
3. 正式版可另行开启「新闻正文归档」。[新闻档案](../../README.md#新闻正文归档)在雷达截取 25 条标题前保存通过校验的条目。订阅中已有的正文直接保存，缺失的正文由独立队列补采。关闭 AIHOT 后，只有 AIHOT 提供的条目暂停补采。
4. 可选。在「系统设置 → 新闻与披露」配置标的查询词，例如 `{"XNAS:NVDA":"NVIDIA"}`。标的新闻按来源顺序读取本地标题，忽略大小写，仅匹配有原始发布时间的条目。无需独立实例地址。

[信源清单](../../backend/radar_feeds.json)固定美联储、美国能源信息署、英伟达、Google Cloud 和 Azure 的订阅地址、允许的域名与间隔。每个文档最多 1.5 MB，解析前 100 项，按链接去重并保存最新 25 个标题。云服务中断按较新的修订时间跟踪。解析器不访问条目链接，不把订阅正文作为模型指令。

英伟达季报只在公告链接、时间、标题、GUID 和表格勾稽通过时复用同一次响应中的结构化数据。符合条件的 EIA 核电增容公告由预警任务单独核验并计量，关闭订阅后不会启动这项核验。

## 更新和验证

新闻内容由后台定时刷新。解析规则随 Richman 发布。Python 实现移植自 [AIHOT main · d1b852b（2026-12-21）](https://github.com/KKKKhazix/AIHOT/tree/d1b852b85114c5ded6ddd472eeba29aeeb84ad56) 的 RSS 和日期处理逻辑，保留 [MIT 许可](../../backend/licenses/aihot/LICENSE) 与 [原始声明](../../backend/licenses/aihot/NOTICE)。

在仓库根目录可随时手动检查上游解析文件是否变化。

```sh
.venv/bin/python integrations/aihot/check_updates.py
```

检查器只向 GitHub 发出 HEAD 请求，对比基线和当前分支的 RSS、日期、条件请求、HTTP、标题与链接处理文件的 ETag，不读取本机研究库、不下载源码、不修改项目。若提示变化，核对差异，移植与这五个订阅相关的规则并补充测试，验证通过后再更新检查器中的基线提交。新增信源时同步检查固定域名、间隔和配额。

离线回归使用模拟订阅和临时数据库。

```sh
.venv/bin/python -m unittest backend.tests.test_aihot backend.tests.test_integrations backend.tests.test_research_radar_episode backend.tests.test_research_radar_issuer -v
```
