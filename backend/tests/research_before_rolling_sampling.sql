-- SQLite dump from Richman 0d103e4, with an hourly rolling alert sent and another task waiting for retry 2.
PRAGMA user_version = 1;
BEGIN TRANSACTION;
CREATE TABLE financial_event (id TEXT PRIMARY KEY, published TEXT NOT NULL, data TEXT NOT NULL);
CREATE TABLE financial_event_analysis (
    event_id TEXT NOT NULL REFERENCES financial_event(id), revision INTEGER NOT NULL, data TEXT NOT NULL,
    PRIMARY KEY(event_id, revision)
);
CREATE TABLE macro_vintage (
    series TEXT NOT NULL, period TEXT NOT NULL, observed TEXT NOT NULL, value REAL NOT NULL,
    evidence_id TEXT REFERENCES research_evidence(id), vendor TEXT NOT NULL DEFAULT 'fred', vintage TEXT,
    PRIMARY KEY(series, period, observed)
);
CREATE TABLE market_snapshot (
    id TEXT PRIMARY KEY, data TEXT NOT NULL
);
CREATE TABLE monitor_recovery (
    monitor_id TEXT PRIMARY KEY REFERENCES monitor_rule(id), revision INTEGER NOT NULL,
    retry_count INTEGER NOT NULL, next_retry TEXT, last_error TEXT, last_success TEXT
);
INSERT INTO "monitor_recovery" VALUES('ab4553eaaa17405bafec15b5122681ff',1,0,NULL,NULL,'2026-12-04T13:00:20.000000+00:00');
INSERT INTO "monitor_recovery" VALUES('607bdc83ff9641afaf256d6d68169b8a',1,1,'2026-12-04T13:13:20.000000+00:00','probability_upstream_unavailable',NULL);
INSERT INTO "monitor_recovery" VALUES('bdc9dfd07f8641749addc01a91e6fa0e',1,0,NULL,NULL,NULL);
INSERT INTO "monitor_recovery" VALUES('8f675f2e926a485494755692c78d0642',1,0,NULL,NULL,NULL);
CREATE TABLE monitor_rule (
    id TEXT PRIMARY KEY, enabled INTEGER NOT NULL, next_run TEXT NOT NULL, revision INTEGER NOT NULL, data TEXT NOT NULL
);
INSERT INTO "monitor_rule" VALUES('ab4553eaaa17405bafec15b5122681ff',1,'2026-12-04T14:00:20.000000+00:00',1,'{"name":"旧版滚动提醒","prompt":null,"trigger":"probability","intervalMinutes":60,"period":"intraday","instruments":[],"conditionId":"0x0000000000000000000000000000000000000000000000000000000000000001","probabilityOutcome":"Yes","polymarketTracking":{"mode":"rolling_hour","marketEndUtc":"2026-12-04T19:00:20Z","associationReason":null},"thresholdPp":8.0,"thesisId":null,"notify":true,"enabled":true,"sourceClaim":null,"id":"ab4553eaaa17405bafec15b5122681ff","revision":1,"nextRunAt":"2026-12-04T14:00:20Z","lastRunAt":"2026-12-04T13:00:20Z"}');
INSERT INTO "monitor_rule" VALUES('607bdc83ff9641afaf256d6d68169b8a',1,'2026-12-04T14:03:20.000000+00:00',1,'{"name":"旧版待重试任务","prompt":null,"trigger":"probability","intervalMinutes":60,"period":"intraday","instruments":[],"conditionId":"0x0000000000000000000000000000000000000000000000000000000000000001","probabilityOutcome":"Yes","polymarketTracking":{"mode":"rolling_hour","marketEndUtc":"2026-12-04T19:00:20Z","associationReason":null},"thresholdPp":8.0,"thesisId":null,"notify":false,"enabled":true,"sourceClaim":null,"id":"607bdc83ff9641afaf256d6d68169b8a","revision":1,"nextRunAt":"2026-12-04T14:03:20Z","lastRunAt":"2026-12-04T13:08:20Z"}');
INSERT INTO "monitor_rule" VALUES('bdc9dfd07f8641749addc01a91e6fa0e',1,'2026-12-04T14:09:20.000000+00:00',1,'{"name":"旧版相邻提醒","prompt":null,"trigger":"probability","intervalMinutes":60,"period":"intraday","instruments":[],"conditionId":"0x0000000000000000000000000000000000000000000000000000000000000001","probabilityOutcome":"Yes","polymarketTracking":{"mode":"adjacent","marketEndUtc":"2026-12-04T19:00:20Z","associationReason":null},"thresholdPp":8.0,"thesisId":null,"notify":false,"enabled":true,"sourceClaim":null,"id":"bdc9dfd07f8641749addc01a91e6fa0e","revision":1,"nextRunAt":"2026-12-04T14:09:20Z","lastRunAt":null}');
INSERT INTO "monitor_rule" VALUES('8f675f2e926a485494755692c78d0642',0,'2026-12-04T14:09:20.000000+00:00',1,'{"name":"旧版停用滚动任务","prompt":null,"trigger":"probability","intervalMinutes":60,"period":"intraday","instruments":[],"conditionId":"0x0000000000000000000000000000000000000000000000000000000000000001","probabilityOutcome":"Yes","polymarketTracking":{"mode":"rolling_hour","marketEndUtc":"2026-12-04T19:00:20Z","associationReason":null},"thresholdPp":8.0,"thesisId":null,"notify":false,"enabled":false,"sourceClaim":null,"id":"8f675f2e926a485494755692c78d0642","revision":1,"nextRunAt":"2026-12-04T14:09:20Z","lastRunAt":null}');
CREATE TABLE portfolio_position (instrument_id TEXT PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE prediction (
    id TEXT PRIMARY KEY, created TEXT NOT NULL, data TEXT NOT NULL
);
CREATE TABLE prediction_evaluation (id TEXT PRIMARY KEY REFERENCES prediction(id), data TEXT NOT NULL);
CREATE TABLE prediction_observation (
    series TEXT NOT NULL, mark_id TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY(series, mark_id)
);
INSERT INTO "prediction_observation" VALUES('ab4553eaaa17405bafec15b5122681ff','0x0000000000000000000000000000000000000000000000000000000000000001:Yes','{"id":"0x0000000000000000000000000000000000000000000000000000000000000001:Yes","name":"Will BTC/USD reach 100 at expiry? · Yes","category":"probability","value":62.0,"unit":"%","move":null,"moveUnit":"pp","asOf":"2026-12-04T13:00:09Z","date":null,"source":"polymarket","status":"fresh","evidenceId":"73939c8c179b54fae4989b54d37a155a0572fc03874f0f9bf33aa290b0163d9e","liquidity":"盘口价差 4.0 个百分点，最优买 / 卖档 300 / 200 份","quality":"midpoint","currentStatus":null}');
CREATE TABLE prediction_window (
    series TEXT NOT NULL, mark_id TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY(series, mark_id)
);
INSERT INTO "prediction_window" VALUES('ab4553eaaa17405bafec15b5122681ff','0x0000000000000000000000000000000000000000000000000000000000000001:Yes','{"marks":[{"id":"0x0000000000000000000000000000000000000000000000000000000000000001:Yes","name":"Will BTC/USD reach 100 at expiry? · Yes","category":"probability","value":50.0,"unit":"%","move":null,"moveUnit":"pp","asOf":"2026-12-04T12:00:09Z","date":null,"source":"polymarket","status":"fresh","evidenceId":"2688cc0d54632208c76a2db87cf87dd806b3ead634e67da2929cdda153c4e39e","liquidity":"盘口价差 4.0 个百分点，最优买 / 卖档 300 / 200 份","quality":"midpoint","currentStatus":null},{"id":"0x0000000000000000000000000000000000000000000000000000000000000001:Yes","name":"Will BTC/USD reach 100 at expiry? · Yes","category":"probability","value":62.0,"unit":"%","move":null,"moveUnit":"pp","asOf":"2026-12-04T13:00:09Z","date":null,"source":"polymarket","status":"fresh","evidenceId":"73939c8c179b54fae4989b54d37a155a0572fc03874f0f9bf33aa290b0163d9e","liquidity":"盘口价差 4.0 个百分点，最优买 / 卖档 300 / 200 份","quality":"midpoint","currentStatus":null}],"alerted_direction":1}');
CREATE TABLE report_snapshot (
    report_id TEXT NOT NULL REFERENCES research_report(id), instrument_id TEXT NOT NULL,
    snapshot_id TEXT NOT NULL REFERENCES market_snapshot(id), observed TEXT NOT NULL,
    PRIMARY KEY(report_id, instrument_id)
);
CREATE TABLE research_delivery (
    signal_id TEXT NOT NULL, channel_id TEXT NOT NULL, report_id TEXT NOT NULL REFERENCES research_report(id),
    channel TEXT NOT NULL, body TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt TEXT, claim_until TEXT, sent_at TEXT,
    PRIMARY KEY(signal_id, channel_id)
);
INSERT INTO "research_delivery" VALUES('d02ce8733e39fcef85be17c2dc11d44c9f7f83bbbe2a967a2778d89dd1e06bb6','1a150d79674428dfc5f57ec3f623e6b32576681779136bc8168cd95c63eea5a3','e3ba1cf8487444cea3bb9157241a4952','JSON','Richman · 预测市场隐含概率异动
标的 · 未确认
变化与关注理由 · 滚动一小时 · Will BTC/USD reach 100 at expiry? · Yes 变动 +12.00 个百分点。核对盘口、流动性与判定规则。
盘口 · 50.00%（2026-12-04 12:00:09 UTC，盘口价差 4.0 个百分点，最优买 / 卖档 300 / 200 份） → 62.00%（2026-12-04 13:00:09 UTC，盘口价差 4.0 个百分点，最优买 / 卖档 300 / 200 份）
原始判定规则 · Resolves Yes if the designated BTC/USD settlement price is at least 100 USD at expiry.
合约详情 · http://localhost:5173/prediction-markets/0x0000000000000000000000000000000000000000000000000000000000000001
待核证据 · 核对同窗口成交方向、盘口深度、对应公告和结算来源，确认变化原因所需的证据。
相关主题 · 暂无明确关联
报告 · http://localhost:5173/history/e3ba1cf8487444cea3bb9157241a4952','sent',1,NULL,NULL,'2026-12-04T13:00:20.000000+00:00');
CREATE TABLE research_evidence (id TEXT PRIMARY KEY, data TEXT NOT NULL);
INSERT INTO "research_evidence" VALUES('2688cc0d54632208c76a2db87cf87dd806b3ead634e67da2929cdda153c4e39e','{"id":"2688cc0d54632208c76a2db87cf87dd806b3ead634e67da2929cdda153c4e39e","kind":"probability","title":"Will BTC/USD reach 100 at expiry? · Yes","source":"polymarket","publishedAt":null,"observedAt":"2026-12-04T12:00:09Z","eventDate":null,"url":"/prediction-markets/0x0000000000000000000000000000000000000000000000000000000000000001","instruments":[],"value":50.0,"unit":"%","detail":"盘口价差 4.0 个百分点，最优买 / 卖档 300 / 200 份。盘口中点。市场截止：2026-12-04 19:00:20 UTC。判定规则：Resolves Yes if the designated BTC/USD settlement price is at least 100 USD at expiry.","nature":null,"filing":null,"calculation":null,"polymarket":{"conditionId":"0x0000000000000000000000000000000000000000000000000000000000000001","marketEndUtc":"2026-12-04T19:00:20Z","rulesText":"Resolves Yes if the designated BTC/USD settlement price is at least 100 USD at expiry.","association":null},"material":null}');
INSERT INTO "research_evidence" VALUES('73939c8c179b54fae4989b54d37a155a0572fc03874f0f9bf33aa290b0163d9e','{"id":"73939c8c179b54fae4989b54d37a155a0572fc03874f0f9bf33aa290b0163d9e","kind":"probability","title":"Will BTC/USD reach 100 at expiry? · Yes","source":"polymarket","publishedAt":null,"observedAt":"2026-12-04T13:00:09Z","eventDate":null,"url":"/prediction-markets/0x0000000000000000000000000000000000000000000000000000000000000001","instruments":[],"value":62.0,"unit":"%","detail":"盘口价差 4.0 个百分点，最优买 / 卖档 300 / 200 份。盘口中点。市场截止：2026-12-04 19:00:20 UTC。判定规则：Resolves Yes if the designated BTC/USD settlement price is at least 100 USD at expiry.","nature":null,"filing":null,"calculation":null,"polymarket":{"conditionId":"0x0000000000000000000000000000000000000000000000000000000000000001","marketEndUtc":"2026-12-04T19:00:20Z","rulesText":"Resolves Yes if the designated BTC/USD settlement price is at least 100 USD at expiry.","association":null},"material":null}');
CREATE TABLE research_report (
    id TEXT PRIMARY KEY REFERENCES research_run(id), period TEXT NOT NULL, created TEXT NOT NULL,
    data TEXT NOT NULL, sources TEXT NOT NULL
);
INSERT INTO "research_report" VALUES('e3ba1cf8487444cea3bb9157241a4952','intraday','2026-12-04T13:00:20.000000+00:00','{"id":"e3ba1cf8487444cea3bb9157241a4952","period":"intraday","createdAt":"2026-12-04T13:00:20Z","previousId":null,"taskId":"ab4553eaaa17405bafec15b5122681ff","method":"rules","model":null,"modelDiagnostic":{"status":"not_configured","model":null,"httpStatus":null},"statusLabel":"数据待补齐","focus":[],"marks":[{"id":"0x0000000000000000000000000000000000000000000000000000000000000001:Yes","name":"Will BTC/USD reach 100 at expiry? · Yes","category":"probability","value":62.0,"unit":"%","move":null,"moveUnit":"pp","asOf":"2026-12-04T13:00:09Z","date":null,"source":"polymarket","status":"fresh","evidenceId":"73939c8c179b54fae4989b54d37a155a0572fc03874f0f9bf33aa290b0163d9e","liquidity":"盘口价差 4.0 个百分点，最优买 / 卖档 300 / 200 份","quality":"midpoint","currentStatus":null}],"changes":[{"id":"0x0000000000000000000000000000000000000000000000000000000000000001:Yes","name":"Will BTC/USD reach 100 at expiry? · Yes","delta":12.0,"unit":"pp","previousValue":50.0,"previousEvidenceId":"2688cc0d54632208c76a2db87cf87dd806b3ead634e67da2929cdda153c4e39e","evidenceId":"73939c8c179b54fae4989b54d37a155a0572fc03874f0f9bf33aa290b0163d9e"}],"evidence":[{"id":"73939c8c179b54fae4989b54d37a155a0572fc03874f0f9bf33aa290b0163d9e","kind":"probability","title":"Will BTC/USD reach 100 at expiry? · Yes","source":"polymarket","publishedAt":null,"observedAt":"2026-12-04T13:00:09Z","eventDate":null,"url":"/prediction-markets/0x0000000000000000000000000000000000000000000000000000000000000001","instruments":[],"value":62.0,"unit":"%","detail":"盘口价差 4.0 个百分点，最优买 / 卖档 300 / 200 份。盘口中点。市场截止：2026-12-04 19:00:20 UTC。判定规则：Resolves Yes if the designated BTC/USD settlement price is at least 100 USD at expiry.","nature":null,"filing":null,"calculation":null,"polymarket":{"conditionId":"0x0000000000000000000000000000000000000000000000000000000000000001","marketEndUtc":"2026-12-04T19:00:20Z","rulesText":"Resolves Yes if the designated BTC/USD settlement price is at least 100 USD at expiry.","association":null},"material":null},{"id":"2688cc0d54632208c76a2db87cf87dd806b3ead634e67da2929cdda153c4e39e","kind":"probability","title":"Will BTC/USD reach 100 at expiry? · Yes","source":"polymarket","publishedAt":null,"observedAt":"2026-12-04T12:00:09Z","eventDate":null,"url":"/prediction-markets/0x0000000000000000000000000000000000000000000000000000000000000001","instruments":[],"value":50.0,"unit":"%","detail":"盘口价差 4.0 个百分点，最优买 / 卖档 300 / 200 份。盘口中点。市场截止：2026-12-04 19:00:20 UTC。判定规则：Resolves Yes if the designated BTC/USD settlement price is at least 100 USD at expiry.","nature":null,"filing":null,"calculation":null,"polymarket":{"conditionId":"0x0000000000000000000000000000000000000000000000000000000000000001","marketEndUtc":"2026-12-04T19:00:20Z","rulesText":"Resolves Yes if the designated BTC/USD settlement price is at least 100 USD at expiry.","association":null},"material":null}],"sources":[{"source":"polymarket","fetchedAt":"2026-12-04T13:00:09Z","through":"2026-12-04T13:00:09Z","status":"fresh","venue":"Polymarket"}],"events":[],"signals":[{"id":"d02ce8733e39fcef85be17c2dc11d44c9f7f83bbbe2a967a2778d89dd1e06bb6","kind":"probability","title":"预测市场隐含概率异动","detail":"滚动一小时 · Will BTC/USD reach 100 at expiry? · Yes 变动 +12.00 个百分点。核对盘口、流动性与判定规则。\n盘口 · 50.00%（2026-12-04 12:00:09 UTC，盘口价差 4.0 个百分点，最优买 / 卖档 300 / 200 份） → 62.00%（2026-12-04 13:00:09 UTC，盘口价差 4.0 个百分点，最优买 / 卖档 300 / 200 份）","instruments":[],"evidenceIds":["73939c8c179b54fae4989b54d37a155a0572fc03874f0f9bf33aa290b0163d9e","2688cc0d54632208c76a2db87cf87dd806b3ead634e67da2929cdda153c4e39e"]}],"relationships":[],"analogues":[],"theses":[],"calendar":[],"limitations":["美股日线在实际收盘满 20 分钟后更新。盘中报告有可用的 Alpaca 延迟分钟线时同时显示，相关性和历史对照仍以完整日线计算。","跨市场比较使用共同交易日期，各市场收盘时点不同。相似日期按同方向及涨跌幅接近程度匹配，因果关系待验证。","宏观观测暂缺。可配置宏观数据来源以核对利率、美元、通胀和就业数据。","预测市场报价受价差、深度、参与者偏差和判定规则影响，事件实际概率仍有不确定性。"],"reading":{"headline":"预测市场隐含概率异动","summary":[{"text":"滚动一小时 · Will BTC/USD reach 100 at expiry? · Yes 变动 +12.00 个百分点。核对盘口、流动性与判定规则。\n盘口 · 50.00%（2026-12-04 12:00:09 UTC，盘口价差 4.0 个百分点，最优买 / 卖档 300 / 200 份） → 62.00%（2026-12-04 13:00:09 UTC，盘口价差 4.0 个百分点，最优买 / 卖档 300 / 200 份）","evidenceIds":["73939c8c179b54fae4989b54d37a155a0572fc03874f0f9bf33aa290b0163d9e","2688cc0d54632208c76a2db87cf87dd806b3ead634e67da2929cdda153c4e39e"]}],"risks":[],"nextChecks":[{"text":"核对同窗口成交方向、盘口深度、对应公告和结算来源，确认变化原因所需的证据。","evidenceIds":["73939c8c179b54fae4989b54d37a155a0572fc03874f0f9bf33aa290b0163d9e","2688cc0d54632208c76a2db87cf87dd806b3ead634e67da2929cdda153c4e39e"]}],"pendingJudgments":[]},"dailyStatusLabel":null,"freshnessCheckedAt":null}','{"macro":[],"documents":[],"calendar":[],"statuses":[]}');
CREATE TABLE research_run (
    id TEXT PRIMARY KEY, task_id TEXT, started TEXT NOT NULL, status TEXT NOT NULL, data TEXT NOT NULL
);
INSERT INTO "research_run" VALUES('138f3c33aa08484bb021d2b79fcbe5db','ab4553eaaa17405bafec15b5122681ff','2026-12-04T12:00:20.000000+00:00','skipped','{"id":"138f3c33aa08484bb021d2b79fcbe5db","period":"intraday","taskId":"ab4553eaaa17405bafec15b5122681ff","startedAt":"2026-12-04T12:00:20Z","completedAt":"2026-12-04T12:00:20Z","status":"skipped","reason":"probability_baseline_initialized","retryAttempt":0,"deliveries":[],"monitorRevision":1,"scheduled":true}');
INSERT INTO "research_run" VALUES('e3ba1cf8487444cea3bb9157241a4952','ab4553eaaa17405bafec15b5122681ff','2026-12-04T13:00:20.000000+00:00','completed','{"id":"e3ba1cf8487444cea3bb9157241a4952","period":"intraday","taskId":"ab4553eaaa17405bafec15b5122681ff","startedAt":"2026-12-04T13:00:20Z","completedAt":"2026-12-04T13:00:20Z","status":"completed","reason":null,"retryAttempt":0,"deliveries":[],"monitorRevision":1,"scheduled":true}');
INSERT INTO "research_run" VALUES('c7f78657221d4de6b17e85ce16f69bea','607bdc83ff9641afaf256d6d68169b8a','2026-12-04T13:03:20.000000+00:00','failed','{"id":"c7f78657221d4de6b17e85ce16f69bea","period":"intraday","taskId":"607bdc83ff9641afaf256d6d68169b8a","startedAt":"2026-12-04T13:03:20Z","completedAt":"2026-12-04T13:03:20Z","status":"failed","reason":"probability_upstream_unavailable","retryAttempt":0,"deliveries":[],"monitorRevision":1,"scheduled":true}');
INSERT INTO "research_run" VALUES('2bf659b6ea4e47f9a0da6850bcccc445','607bdc83ff9641afaf256d6d68169b8a','2026-12-04T13:08:20.000000+00:00','failed','{"id":"2bf659b6ea4e47f9a0da6850bcccc445","period":"intraday","taskId":"607bdc83ff9641afaf256d6d68169b8a","startedAt":"2026-12-04T13:08:20Z","completedAt":"2026-12-04T13:08:20Z","status":"failed","reason":"probability_upstream_unavailable","retryAttempt":1,"deliveries":[],"monitorRevision":1,"scheduled":true}');
CREATE TABLE research_thesis (id TEXT PRIMARY KEY, revision INTEGER NOT NULL, data TEXT NOT NULL);
CREATE TABLE research_watchlist (instrument_id TEXT PRIMARY KEY NOT NULL);
CREATE TABLE thesis_revision (
    thesis_id TEXT NOT NULL REFERENCES research_thesis(id), revision INTEGER NOT NULL, data TEXT NOT NULL,
    PRIMARY KEY(thesis_id, revision)
);
CREATE TABLE workspace_answer (id TEXT PRIMARY KEY, data TEXT NOT NULL);
CREATE INDEX active_research ON research_run(status, started);
CREATE INDEX research_run_started ON research_run(started);
CREATE INDEX research_run_task ON research_run(task_id) WHERE task_id IS NOT NULL;
CREATE INDEX report_created ON research_report(created DESC);
CREATE INDEX report_period_created ON research_report(period, created);
CREATE INDEX research_delivery_due ON research_delivery(next_attempt) WHERE next_attempt IS NOT NULL;
CREATE INDEX research_delivery_report ON research_delivery(report_id);
CREATE INDEX instrument_snapshots ON report_snapshot(instrument_id, observed DESC);
CREATE INDEX macro_replay ON macro_vintage(series, observed DESC, period DESC) WHERE evidence_id IS NOT NULL;
CREATE INDEX event_published ON financial_event(published DESC);
CREATE INDEX monitor_due ON monitor_rule(enabled, next_run);
COMMIT;
