-- SQLite dump from Richman 2e86e1025d44, with one synthetic report and model-analyzed event.
PRAGMA user_version = 1;
BEGIN TRANSACTION;
CREATE TABLE financial_event (id TEXT PRIMARY KEY, published TEXT NOT NULL, data TEXT NOT NULL);
INSERT INTO "financial_event" VALUES('627493aa35792c52442b52b09a6e3460dd141880fab5fd6809310e71043009da','2026-12-02T16:00:00.000000+00:00','{"id":"627493aa35792c52442b52b09a6e3460dd141880fab5fd6809310e71043009da","title":"美光更新产能展望","firstSeenAt":"2026-12-02T16:00:00Z","lastSeenAt":"2026-12-02T16:00:00Z","publishedAt":"2026-12-02T16:00:00Z","nature":"report","evidence":[{"id":"3b95f951248699b02f4459835ffad07c01aa5eacf5b9f8174429d4d6b003433d","kind":"news","title":"美光更新产能展望","source":"rss:qa-media","publishedAt":"2026-12-02T16:00:00Z","observedAt":"2026-12-02T16:00:00Z","eventDate":null,"url":"https://news.example/legacy-mu","instruments":["XNAS:MU"],"value":null,"unit":null,"detail":"甲资料室旧稿","nature":"report"}],"instruments":["XNAS:MU"],"topics":[],"thesisIds":[],"direction":"positive","horizon":"一周","reasoning":"减产可能支撑报价。","counterpoint":"需求也可能放缓。","expectation":"此前预期产能稳定。","nextCheck":"核对下周报价。","firstPublishedAt":"2026-12-02T16:00:00Z"}');
CREATE TABLE macro_vintage (
    series TEXT NOT NULL, period TEXT NOT NULL, observed TEXT NOT NULL, value REAL NOT NULL,
    evidence_id TEXT REFERENCES research_evidence(id), PRIMARY KEY(series, period, observed)
);
CREATE TABLE market_snapshot (
    id TEXT PRIMARY KEY, data TEXT NOT NULL
);
CREATE TABLE monitor_rule (
    id TEXT PRIMARY KEY, enabled INTEGER NOT NULL, next_run TEXT NOT NULL, revision INTEGER NOT NULL, data TEXT NOT NULL
);
CREATE TABLE portfolio_position (instrument_id TEXT PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE prediction (
    id TEXT PRIMARY KEY, created TEXT NOT NULL, data TEXT NOT NULL
);
CREATE TABLE prediction_evaluation (id TEXT PRIMARY KEY REFERENCES prediction(id), data TEXT NOT NULL);
CREATE TABLE prediction_observation (
    series TEXT NOT NULL, mark_id TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY(series, mark_id)
);
CREATE TABLE report_snapshot (
    report_id TEXT NOT NULL REFERENCES research_report(id), instrument_id TEXT NOT NULL,
    snapshot_id TEXT NOT NULL REFERENCES market_snapshot(id), observed TEXT NOT NULL,
    PRIMARY KEY(report_id, instrument_id)
);
CREATE TABLE research_evidence (id TEXT PRIMARY KEY, data TEXT NOT NULL);
INSERT INTO "research_evidence" VALUES('3b95f951248699b02f4459835ffad07c01aa5eacf5b9f8174429d4d6b003433d','{"id":"3b95f951248699b02f4459835ffad07c01aa5eacf5b9f8174429d4d6b003433d","kind":"news","title":"美光更新产能展望","source":"rss:qa-media","publishedAt":"2026-12-02T16:00:00Z","observedAt":"2026-12-02T16:00:00Z","eventDate":null,"url":"https://news.example/legacy-mu","instruments":["XNAS:MU"],"value":null,"unit":null,"detail":"甲资料室旧稿","nature":"report"}');
CREATE TABLE research_report (
    id TEXT PRIMARY KEY REFERENCES research_run(id), period TEXT NOT NULL, created TEXT NOT NULL,
    data TEXT NOT NULL, sources TEXT NOT NULL
);
INSERT INTO "research_report" VALUES('00000000000040008000000000000019','close','2026-12-02T16:00:00.000000+00:00','{"id":"00000000000040008000000000000019","period":"close","createdAt":"2026-12-02T16:00:00Z","previousId":null,"taskId":null,"method":"local_model","model":"local-legacy","statusLabel":"数据待补齐","focus":[],"marks":[],"changes":[],"evidence":[{"id":"3b95f951248699b02f4459835ffad07c01aa5eacf5b9f8174429d4d6b003433d","kind":"news","title":"美光更新产能展望","source":"rss:qa-media","publishedAt":"2026-12-02T16:00:00Z","observedAt":"2026-12-02T16:00:00Z","eventDate":null,"url":"https://news.example/legacy-mu","instruments":["XNAS:MU"],"value":null,"unit":null,"detail":"甲资料室旧稿","nature":"report"}],"sources":[],"events":[{"id":"627493aa35792c52442b52b09a6e3460dd141880fab5fd6809310e71043009da","title":"美光更新产能展望","firstSeenAt":"2026-12-02T16:00:00Z","lastSeenAt":"2026-12-02T16:00:00Z","publishedAt":"2026-12-02T16:00:00Z","nature":"report","evidence":[{"id":"3b95f951248699b02f4459835ffad07c01aa5eacf5b9f8174429d4d6b003433d","kind":"news","title":"美光更新产能展望","source":"rss:qa-media","publishedAt":"2026-12-02T16:00:00Z","observedAt":"2026-12-02T16:00:00Z","eventDate":null,"url":"https://news.example/legacy-mu","instruments":["XNAS:MU"],"value":null,"unit":null,"detail":"甲资料室旧稿","nature":"report"}],"instruments":["XNAS:MU"],"topics":[],"thesisIds":[],"direction":"positive","horizon":"一周","reasoning":"减产可能支撑报价。","counterpoint":"需求也可能放缓。","expectation":"此前预期产能稳定。","nextCheck":"核对下周报价。"}],"signals":[{"id":"d015b5de3a3f0703cc62f9ec48be309cd23569695c4a8b8e8fff9df62c8bf6bf","kind":"event","title":"美光更新产能展望","detail":"核对最早披露和官方原文，再检查发布时间前后标的与基准的变动。","instruments":["XNAS:MU"],"evidenceIds":["3b95f951248699b02f4459835ffad07c01aa5eacf5b9f8174429d4d6b003433d"]}],"relationships":[],"analogues":[],"theses":[],"calendar":[],"limitations":["美股日线在实际收盘满 20 分钟后更新。盘中报告有可用的 Alpaca 延迟分钟线时同时显示，相关性和历史对照仍以完整日线计算。","跨市场比较使用共同交易日期，各市场收盘时点不同。相似日期按同方向及涨跌幅接近程度匹配，因果关系待验证。","宏观观测暂缺。配置 FRED 后可核对利率、美元、通胀和就业数据。"],"reading":{"headline":"旧版研究报告","summary":[{"text":"旧稿指出产能可能下调。","evidenceIds":["3b95f951248699b02f4459835ffad07c01aa5eacf5b9f8174429d4d6b003433d"]}],"risks":[],"nextChecks":[]}}','{"macro":[],"documents":[{"id":"legacy-mu","title":"美光更新产能展望","publisher":"甲资料室旧稿","url":"https://news.example/legacy-mu","publishedAt":"2026-12-02T16:00:00Z","kind":"report","source":"rss:qa-media","instruments":["XNAS:MU"]}],"calendar":[],"statuses":[]}');
CREATE TABLE research_run (
    id TEXT PRIMARY KEY, task_id TEXT, started TEXT NOT NULL, status TEXT NOT NULL, data TEXT NOT NULL
);
INSERT INTO "research_run" VALUES('00000000000040008000000000000019',NULL,'2026-12-02T16:00:00.000000+00:00','completed','{"id":"00000000000040008000000000000019","period":"close","taskId":null,"startedAt":"2026-12-02T16:00:00Z","completedAt":"2026-12-02T16:00:00Z","status":"completed","reason":null}');
CREATE TABLE research_thesis (id TEXT PRIMARY KEY, revision INTEGER NOT NULL, data TEXT NOT NULL);
CREATE TABLE thesis_revision (
    thesis_id TEXT NOT NULL REFERENCES research_thesis(id), revision INTEGER NOT NULL, data TEXT NOT NULL,
    PRIMARY KEY(thesis_id, revision)
);
CREATE INDEX active_research ON research_run(status, started);
CREATE INDEX report_created ON research_report(created DESC);
CREATE INDEX instrument_snapshots ON report_snapshot(instrument_id, observed DESC);
CREATE INDEX macro_replay ON macro_vintage(series, observed DESC, period DESC) WHERE evidence_id IS NOT NULL;
CREATE INDEX event_published ON financial_event(published DESC);
CREATE INDEX monitor_due ON monitor_rule(enabled, next_run);
COMMIT;
