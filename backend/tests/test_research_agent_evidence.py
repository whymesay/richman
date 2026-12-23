"""Typed tool boundaries, aligned observations and evidence required to publish a cross-asset finding."""

import asyncio
from datetime import UTC, datetime, timedelta
from itertools import accumulate, product
import json
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from backend.app import create_app
from backend.crypto import CryptoMarketProvider
from backend.polymarket import PredictionMarkets
from backend.polymarket_source import DEMO_OPEN, DEMO_SETTLED, DemoPolymarket
from backend.research_agent_calculations import (
    DRAWDOWN_CHANGE, DRAWDOWN_FORMULA, RETURN_FORMULA, SPREAD_FORMULA, VOLATILITY_CHANGE,
    VOLATILITY_FORMULA, VOLUME_FORMULA, calculation_note, drawdown_bounds, interval_return, relative_spread, risk_metrics,
)
from backend.research_agent_corrections import archive_corrections
from backend.research_agent_macro import MACRO_FORMULA
from backend.research_agent_quality import _check_language, evidence_rows
from backend.research_agent_quantitative import _fact
from backend.research_agent_quotes import BOOK_FORMULA, FUTURES_FORMULA
from backend.research_agent_retests import eligible, implies_forecast
from backend.research_agent_text import QualityError, _asserts_cause, check_directions, check_prose, risk_issue
from backend.research_agent_windows import periods_in, price_moves, window_issue
from backend.research_filing_comparison import FILING_FORMULA
from backend.research_models import (
    AgentTaskStep, CalculationSample, CalculationTrace, Claim, EvidenceItem, PolymarketAssociation, PolymarketEvidence,
    Reading,
)
from backend.research_orchestrator import ResearchTaskExecutor
from backend.research_tools import (
    EmptyArguments, LimitArguments, RegisteredTool, ResearchToolRegistry, ToolContext, build_research_tool_registry,
)

NOW = datetime(2026, 12, 1, 17, tzinfo=UTC)


class CrossMarket:
    name = "cross-asset-fixture"

    def __init__(self, listing=False):
        self.listing = listing
        self.payloads = []

    async def complete_json(self, system, payload):
        self.payloads.append(payload)
        if payload["round"] == 1:
            return json.dumps({"action": "tools", "toolCalls": [
                {"id": "stock", "name": "get_instrument_overview", "arguments": {"instrumentId": "XNAS:MU"}},
                {"id": "token", "name": "get_crypto_overview", "arguments": {"instrumentId": "CRYPTO:BTC-USD"}},
                {"id": "market", "name": "list_prediction_markets", "arguments": {"limit": 1}} if self.listing else
                {"id": "market", "name": "get_prediction_market", "arguments": {"conditionId": DEMO_OPEN}},
            ]})
        refs = list(payload["currentQuoteRefs"])
        if self.listing:
            refs.extend(payload["toolResults"][-1]["evidenceRefs"])
        return json.dumps({"action": "final", "reading": {
            "headline": "三个市场观察时点并不一致",
            "summary": [{"text": "收盘价与盘口报价属于不同交易时点。", "evidenceIds": refs}],
            "risks": [], "nextChecks": [],
        }})


class DirectionCheckTest(TestCase):
    @staticmethod
    def metric(title, value, formula):
        return EvidenceItem(id="metric", title=title, value=value, kind="calculation", source="demo",
                            calculation=CalculationTrace(formula=formula, inputEvidenceIds=["a", "b"]))

    def test_endpoint_wording_does_not_suggest_a_run_of_daily_gains(self):
        for label, formula, direction, expected in (
            ("连续 5 期收盘收益率", RETURN_FORMULA, "higher", "近 5 期累计收益率为正"),
            ("连续 1 期收盘收益率", RETURN_FORMULA, "lower", "单日收益率为负"),
            ("相隔 1 次观测的变化量", MACRO_FORMULA, "unchanged", "与上次观测持平"),
            ("相隔 24 次观测的变化量", MACRO_FORMULA, "lower", "较24次观测前下降"),
        ):
            with self.subTest(label=label):
                self.assertEqual(_fact(self.metric(f"标的 · {label}", 1, formula), direction), expected)

    def test_a_publication_date_is_not_a_return_window(self):
        for text in ("12月21日", "2026年12月21日", "2026-12-21日"):
            self.assertEqual(periods_in(f"{text}的报道中，单日下跌，近5期上涨"), [1, 5])
        self.assertEqual(periods_in("近21日仍待复算"), [21])

    def test_definite_relative_direction_uses_own_and_benchmark_from_the_same_evidence(self):
        lag = self.metric("MU 相对 SPY · 20 期收益差", -4.38, SPREAD_FORMULA)
        lead = self.metric("MU 相对 SPY · 5 期收益差", 1.3, SPREAD_FORMULA)
        self.assertEqual(calculation_note(lag), "标的跑输同期对照")
        for statement in ("MU 跑赢 SPY", "标的明显跑赢同期基准", "MU仍跑赢了对照"):
            with self.subTest(statement=statement), self.assertRaisesRegex(QualityError, "收益差方向"):
                check_directions(statement, [lag])
        for statement in ("MU 跑输 SPY", "SPY 跑赢 MU", "MU 跑赢 QQQ", "CMU 跑赢 SPY",
                          "MU 跑赢 SPYG", "无法确认 MU 跑赢 SPY", "若 MU 跑赢 SPY"):
            check_directions(statement, [lag])
        check_directions("MU 跑赢 SPY 的窗口较短，另一段 MU 跑输 SPY。", [lead, lag])
        with self.assertRaisesRegex(QualityError, "收益差方向"):
            check_directions("MU 跑输 SPY", [lead])

    def test_absolute_direction_respects_ticker_period_and_reversed_benchmark_subject(self):
        gain = self.metric("MU · 连续 20 期收盘收益率", 1.76, RETURN_FORMULA)
        loss = self.metric("MU · 连续 5 期收盘收益率", -1, RETURN_FORMULA)
        lag = self.metric("MU 相对 SPY · 20 期收益差", -4.38, SPREAD_FORMULA)
        for statement in ("MU 下跌", "MU 的表现中，股价走低", "MU 区间收盘价下行", "MU 收益率为负",
                          "MU 未上涨", "该股持平"):
            with self.subTest(statement=statement), self.assertRaisesRegex(QualityError, "区间收益方向"):
                check_directions(statement, [gain, lag])
        for statement in ("MU 20 期收盘收益为负", "MU 近 5 期上涨"):
            with self.subTest(statement=statement), self.assertRaisesRegex(QualityError, "区间收益方向"):
                check_directions(statement, [gain, loss])
        for statement in ("MU 上涨而 SPY 涨得更多", "SPY 股价下跌", "MU 当日回落", "MU 5 期下跌",
                          "CMU 下跌", "若 MU 下跌", "MU 下跌风险", "MU 跑输 SPY"):
            check_directions(statement, [gain, lag])
        with self.assertRaisesRegex(QualityError, "收益差方向"):
            check_directions("SPY 跑输 MU", [lag])

    def test_revenue_and_profit_cannot_substitute_for_each_other(self):
        revenue = self.metric("营业收入 · 同比变动", 1, FILING_FORMULA)
        profit = self.metric("营业利润 · 同比变动", -1, FILING_FORMULA)
        self.assertEqual(calculation_note(profit), "低于对照列")
        for statement in ("营收下降", "营业利润同比增长", "营业收入较去年同期持平"):
            with self.subTest(statement=statement), self.assertRaisesRegex(QualityError, "财报变化方向"):
                check_directions(statement, [profit, revenue])
        for statement in ("营收上升，营业利润同比下滑", "无法判断净利润是否持平", "营收增长率下滑",
                          "不代表营业利润增长", "若营业利润增长", "营业利润增长目标仍高"):
            check_directions(statement, [profit, revenue])

    def test_endpoint_return_does_not_establish_a_daily_path_or_volume_change(self):
        gain = self.metric("MU · 连续 20 期收盘收益率", 1.76, RETURN_FORMULA)
        volume = self.metric("MU · 成交量相对此前 20 期均量", 1.03, VOLUME_FORMULA)
        for claim in ("MU 价格持续上涨", "收盘价连续上涨", "股价一路走高"):
            with self.subTest(claim=claim), self.assertRaisesRegex(QualityError, "每天涨跌"):
                check_directions(claim, [gain])
        check_directions("MU 区间收盘价上涨，仍需核查成交量。", [gain])
        for claim in ("近期持续放量", "MU 交易量近期持续高于此前二十期均值", "量能逐日扩大"):
            with self.subTest(claim=claim), self.assertRaisesRegex(QualityError, "不能证明持续"):
                check_directions(claim, [volume])
        check_directions("当期成交量高于此前均量，无法确认持续放量。", [volume])
        for claim in ("本期明显放量", "成交量未同步放大", "成交量仅微幅放大，未突破均量", "成交量低于前20日均量"):
            with self.subTest(claim=claim), self.assertRaisesRegex(QualityError, "volume_window"):
                check_directions(claim, [gain])
        for claim in ("成交量未突破20日均量", "成交量低于此前20期均量"):
            with self.subTest(claim=claim), self.assertRaisesRegex(QualityError, "方向"):
                check_directions(claim, [gain, volume])
        check_directions("成交量高于此前20期均量。", [gain, volume])

    def test_comparisons_use_the_exact_value_and_each_reference(self):
        higher = self.metric("MU · 成交量相对此前 20 期均量", 1.00001, VOLUME_FORMULA)
        equal = higher.model_copy(update={"value": 1.0})
        lower = higher.model_copy(update={"value": 0.99999})
        for measurement, words in (
            (higher, ("当期缩量", "当期成交量等于此前20期均量", "成交量未高于均量", "成交量与前期均量持平")),
            (lower, ("MU 放量", "当期成交量高于此前均量", "成交量与均量相同")),
            (equal, ("当期明显缩量", "量能不及均量", "成交量低于此前二十期均量", "本期放量")),
        ):
            for word in words:
                with self.subTest(word=word), self.assertRaisesRegex(QualityError, "方向"):
                    check_directions(word, [measurement])
        for measure, word in ((higher, "本期放量"), (lower, "成交量不及前期均量"),
                              (lower, "未放量"), (equal, "成交量没有超过均量"),
                              (equal, "成交量等于此前 20 期均量"), (equal, "尚未确认放量")):
            check_directions(word, [measure])
        with self.assertRaisesRegex(QualityError, "volume_window"):
            check_directions("当期成交量等于此前均量", [])
        with self.assertRaisesRegex(QualityError, "20 期"):
            check_directions("成交量高于此前5日均量", [higher])

    def test_negated_expansion_does_not_reverse_a_low_volume_observation(self):
        low = self.metric("成交量", 0.79, VOLUME_FORMULA)
        high = self.metric("成交量", 1.02, VOLUME_FORMULA)
        for phrase in ("反弹缺少放量确认", "上涨未获放量支持", "没有出现明显放量", "反弹未伴随成交量高于此前20期均量"):
            with self.subTest(phrase=phrase):
                check_directions(phrase, [low])
                with self.assertRaisesRegex(QualityError, "方向"):
                    check_directions(phrase, [high])
                with self.assertRaisesRegex(QualityError, "volume_window"):
                    check_directions(phrase, [])
        with self.assertRaisesRegex(QualityError, "方向"):
            check_directions("本期确有放量", [low])

    def test_source_term_requires_support_when_mixed_into_a_chinese_reading(self):
        item = EvidenceItem(id="n", kind="news", title="原文", source="demo")
        claim = Claim(text="报道提及示例公司Пример。", evidenceIds=["n"])
        reading = Reading(headline="MU 的需求待验证", summary=[claim], risks=[], nextChecks=[])
        with self.assertRaisesRegex(QualityError, "外语片段"):
            _check_language(reading, {"n": item})
        _check_language(reading, {"n": item.model_copy(update={"title": "Пример 更新业绩"})})

    def test_macro_identifier_and_observation_counts_never_hide_reported_values(self):
        for text in ("DGS2 美国 2 年期国债收益率低于同一归档版本的期初读数。", "相隔 24 次观测，收益率较期初下降。",
                     "相隔3次和6次观测，收益率较各自期初上升。", "相隔12次、24次观测的收益率下降。",
                     "未来3次有效观测内，核对收益率是否跌破本轮反弹起点。",
                     "DGS10收益率与T10Y2Y的变化方向不同。"):
            check_prose(text)
        for text in ("DGS2收益率达到5", "DGS10收益率上升24个基点", "相隔24次观测，收益率为4.1",
                     "DGS10.4收益率", "收益率为24次", "收益率是5次观测后的4%"):
            with self.subTest(text=text), self.assertRaises(QualityError):
                check_prose(text)

    def test_period_and_benchmark_must_match_even_when_latest_and_interval_disagree(self):
        def price(symbol, n, value):
            day = (NOW - timedelta(days=5 - n)).date()
            return EvidenceItem(id=f"{symbol}{n}", title=f"{symbol} 收盘价 · {day}", kind="price", value=value,
                                instruments=[f"XNAS:{symbol}"], source="demo", observedAt=NOW, eventDate=day)

        own, peer = price("AAA", 0, 100), price("BBB", 0, 100)
        gain = interval_return(own, price("AAA", 5, 107.8), 5)
        benchmark = interval_return(peer, price("BBB", 5, 101), 5)
        pairs = [CalculationSample(sessionDate=own.eventDate + timedelta(days=i + 1), leftReturn=left,
                                    rightReturn=right)
                 for i, (left, right) in enumerate([
                     (0.1, 0), (112 / 110 - 1, 0), (111 / 112 - 1, 0), (110 / 111 - 1, 0), (-0.02, 0.01),
                 ])]
        spread = relative_spread(gain, benchmark, own.eventDate, pairs)
        evidence = [own, gain, benchmark, spread]
        rows = evidence_rows(evidence, {item.id: f"E{n}" for n, item in enumerate(evidence, 1)})
        table = rows[-1]["dailyReturns"]
        self.assertEqual(table["columns"], ["sessionDate", "XNAS:AAA", "XNAS:BBB"])
        self.assertEqual(table["unit"], "fraction")
        self.assertEqual(table["rows"][-1], [pairs[-1].sessionDate.isoformat(), -.02, .01])
        self.assertEqual(len(table["rows"]), 5)
        self.assertFalse(any("dailyReturns" in row for row in rows[:-1]))
        self.assertEqual([m.description() for m in price_moves(evidence, "XNAS:AAA") if m.peer],
                         ["AAA 单日下跌，跑输 BBB", "AAA 近5期上涨，跑赢 BBB"])

        def issue(headline, text="同一组归档收盘价。", refs=None):
            claim = Claim(text=text, evidenceIds=refs or [gain.id, spread.id])
            return window_issue(Reading(headline=headline, summary=[claim], risks=[], nextChecks=[]),
                                evidence, "XNAS:AAA")

        for headline in ("AAA 单日下跌，近5期跑赢 BBB", "AAA近五个交易日跑赢BBB，最新交易日跑输BBB",
                         "BBB近5期跑输AAA", "AAA单日下跌，近5期上涨", "AAA单日下跌但近5期反弹",
                         "AAA近5期跑赢BBB，最后3个交易日连续跑输BBB", "AAA连续三天下跌",
                         "AAA近5期跑赢BBB，最后两个交易日均单日跑输BBB",
                         "AAA近5期的最后3期逐日跑输BBB", "AAA连续三期单日跑输BBB",
                         "AAA单日下跌后仍低于近5期峰值"):
            self.assertIsNone(issue(headline), headline)
        self.assertIsNone(issue("AAA单日下跌", "12月21日的报道提到期货上涨，AAA单日跑输BBB。"))
        for label in ("最近交易日", "最近一个交易日", "最新完整交易日", "最近一个完整交易日", "最新完整日线"):
            self.assertIsNone(issue(f"AAA{label}跑输BBB"), label)
            self.assertIn("方向", issue(f"AAA{label}跑赢BBB"), label)
        for statement in ("AAA最新收盘下跌，近一周跑赢BBB。", "AAA单日跑输BBB，短期累计领先BBB。",
                          "AAA当日下跌，近期区间收益为正，同期BBB上涨。", "AAA单日跑输BBB，近一周跑输BBB。",
                          "AAA近一个交易周跑赢BBB。", "AAA最新交易日跑输BBB，短期累计领先与单日表现相反。"):
            self.assertIn("写明区间", issue("AAA单日下跌", statement), statement)
        self.assertIsNone(issue("AAA单日下跌", "AAA最新完整交易日跑输BBB，近5期累计跑赢BBB。"))
        self.assertIsNotNone(issue("AAA单日跑输BBB和CCC"))
        self.assertIsNotNone(issue("AAA单日跑输ccc"))
        self.assertIsNotNone(issue("AAA近5期持平于BBB"))
        self.assertIsNotNone(issue("AAA近5期跑赢半导体板块基准"))
        self.assertIsNotNone(issue("AAA近5期跑赢BBB", "AAA跑赢BBB", [own.id]))
        self.assertIsNone(issue("AAA需求领先BBB", "若下一期跑赢BBB，再复查。", [own.id]))
        only_price = Reading(headline="AAA单日跑输BBB", summary=[Claim(text="单日跑输BBB。", evidenceIds=[own.id])],
                             risks=[Claim(text="AAA仍落后于BBB。", evidenceIds=[own.id])], nextChecks=[])
        feedback = window_issue(only_price, [own], "XNAS:AAA")
        for label in ("标题", "关键依据第 1 条", "风险与反例第 1 条", "relative_window"):
            self.assertIn(label, feedback)
        self.assertNotIn(own.id, feedback)
        self.assertIn("写明区间", issue("AAA单日下跌", "AAA上涨。"))
        archived = SimpleNamespace(origin=SimpleNamespace(topic="XNAS:AAA"), evidenceNumbers=[],
                                   status="completed", reading=only_price, evidence=[own])
        missing, = archive_corrections(archived)
        self.assertEqual(missing.kind, "insufficient")
        self.assertIn("暂不判断", missing.text)
        archived.evidence = evidence
        archived.reading = Reading(headline="AAA反弹", summary=[Claim(text="AAA短线跑赢BBB。",
                                   evidenceIds=[gain.id, spread.id])], risks=[], nextChecks=[])
        corrected, = archive_corrections(archived)
        self.assertEqual(corrected.locations, ["标题", "关键依据第 1 条"])
        self.assertEqual(corrected.evidenceIds, [spread.id])
        self.assertIn("AAA 单日下跌，跑输 BBB", corrected.text)
        self.assertIn("AAA 近5期上涨，跑赢 BBB", corrected.text)
        self.assertIsNone(issue("价格复查", corrected.text, corrected.evidenceIds))
        self.assertEqual(archived.reading.headline, "AAA反弹")
        self.assertIsNone(issue("AAA单日下跌", "AAA单日下跌，近期报道关注订单，AAA近5期跑赢BBB。"))
        self.assertIn("方向", issue("AAA单日下跌", "AAA近5期上涨，最近完整交易日跑赢BBB。"))
        self.assertIn("方向", issue("AAA单日下跌", "AAA上一交易日跑输BBB，最新完整交易日上涨。"))
        self.assertIsNotNone(issue("AAA单日下跌", "AAA单日上涨，近5期跑赢BBB。"))
        self.assertIsNotNone(issue("AAA单日下跌", "AAA单日下跌，随后上涨。"))
        self.assertEqual(periods_in("标普500期货与沪深300期权，近5期"), [5])
        self.assertIsNone(issue("AAA近5期跑赢BBB", "AAA近5期前两个交易日均跑赢BBB。"))
        self.assertIsNotNone(issue("AAA近5期跑赢BBB", "AAA近5期前三个交易日均跑赢BBB。"))
        self.assertIsNone(issue("AAA近5期跑赢BBB", "AAA近5期跑赢BBB，最新单日跑输BBB，累计领先优势受到削弱。"))
        self.assertIsNone(issue("报道指AAA永续期货需求领先，暂不能验证股价强势延续"))
        self.assertIsNone(issue("报道指AAA年内资金流入落后于CCC，尚不能验证相对走势"))
        self.assertIsNone(issue("AAA近5期上涨", "11月27日AAA单日上涨并跑赢BBB，12月1日单日下跌并跑输BBB。"))
        check_directions("AAA单日下跌，AAA跑输BBB。", [spread])
        with self.assertRaisesRegex(QualityError, "收益差方向"):
            check_directions("AAA单日下跌。AAA近5期跑输BBB。", [spread])
        self.assertIsNotNone(issue("AAA近5期上涨", "11月27日AAA单日下跌并跑输BBB。"))
        self.assertIsNotNone(issue("AAA近5期上涨", "2025-11-27 AAA单日上涨并跑赢BBB。"))
        self.assertIsNotNone(issue("AAA需求领先且单日跑赢BBB"))
        self.assertIsNotNone(issue("AAA股价领先BBB"))
        for headline in ("AAA近期跑赢BBB", "AAA反弹", "AAA单日跑赢BBB", "AAA单日上涨", "AAA近5期下跌",
                         "AAA近20期跑赢BBB", "AAA近5期跑赢CCC", "AAA近5期跑输BBB", "AAA单日与近5期均跑赢BBB",
                         "AAA最后4个交易日连续跑输BBB", "AAA连续5天上涨", "AAA近5期跑赢整个行业",
                         "AAA近5期跑赢BBB，单日转为跑输BBB", "AAA单日转为跑输"):
            self.assertIsNotNone(issue(headline), headline)
        risk = Claim(text="AAA单日跑赢BBB", evidenceIds=[spread.id])
        reading = Reading(headline="近5期跑赢BBB", summary=[risk.model_copy(update={"text": "近5期跑赢BBB"})],
                          risks=[risk], nextChecks=[])
        self.assertIsNotNone(window_issue(reading, evidence, "XNAS:AAA"))
        self.assertIsNotNone(issue("AAA近5期上涨", "AAA单日跑赢BBB。"))
        self.assertIsNotNone(issue("AAA近5期跑赢BBB", refs=[gain.id]))
        self.assertIsNotNone(issue("AAA近5期上涨", "单日相对走弱尚未改变区间表现。", [gain.id]))
        self.assertIsNone(issue("AAA近5期上涨", "若单日跑输BBB，需另行复算。", [gain.id]))
        reversed_pairs = pairs.copy()
        reversed_pairs[1], reversed_pairs[-2] = (
            pairs[1].model_copy(update={"leftReturn": pairs[-2].leftReturn}),
            pairs[-2].model_copy(update={"leftReturn": pairs[1].leftReturn}),
        )
        evidence[-1] = relative_spread(gain, benchmark, own.eventDate, reversed_pairs)
        self.assertIsNone(issue("AAA单日转为跑输BBB", refs=[evidence[-1].id]))
        self.assertIsNone(issue("AAA单日下跌，较上一交易日由跑赢BBB转为跑输BBB。", refs=[evidence[-1].id]))
        self.assertIsNone(issue("AAA单日下跌，由上一交易日跑赢BBB转为单日跑输BBB。", refs=[evidence[-1].id]))
        self.assertIsNone(issue("AAA单日由跑赢BBB转为跑输BBB。", refs=[evidence[-1].id]))
        self.assertIsNone(issue("AAA单日跑输BBB，结束了此前连续一期跑赢BBB的表现", refs=[evidence[-1].id]))
        for text in ("AAA上一交易日单日跑赢BBB，最新交易日跑输BBB。",
                     "上一交易日AAA单日上涨，BBB持平，最新交易日AAA下跌。"):
            self.assertIsNone(issue("AAA单日下跌", text, [evidence[-1].id]), text)
        for text in ("AAA上一交易日单日跑输BBB。", "上一交易日AAA单日上涨，BBB单日下跌。"):
            self.assertIsNotNone(issue("AAA单日下跌", text, [evidence[-1].id]), text)
        evidence[-1] = spread
        self.assertIsNone(issue("AAA单日下跌", "近5期内AAA曾连续两日跑赢BBB，随后单日跑输BBB。"))
        self.assertIsNotNone(issue("AAA单日下跌", "近5期内AAA曾连续三日跑赢BBB。"))
        self.assertIsNotNone(issue("AAA单日下跌", "近5期内AAA曾连续两日跑赢BBB，随后单日跑赢BBB。"))
        self.assertIsNone(issue("AAA近5期上涨", "若下次跑输BBB，重新核验。"))
        self.assertIsNone(issue("AAA单日跑输BBB", "AAA单日跑输BBB，上次检查要求的相对领先尚未出现。"))
        self.assertIsNone(issue("AAA单日跑输BBB", "AAA单日跑输BBB，现有对照不支持其单日表现强于该基准。"))
        self.assertIsNone(issue("AAA单日跑输BBB", "AAA单日下跌，未达到上次核验的追平或跑赢BBB条件。"))
        self.assertIsNotNone(issue("AAA近5期跑赢BBB", "AAA近5期上涨，未达到上次核对的追平或跑赢BBB条件。"))
        third = price("CCC", 0, 100)
        third_gain = interval_return(third, price("CCC", 5, 116), 5)
        other_pairs = [s.model_copy(update={"rightReturn": value}) for s, value in zip(
            pairs, [0.16, 0, 0, 0, 0], strict=True)]
        other = relative_spread(gain, third_gain, own.eventDate, other_pairs)
        evidence.extend([third, third_gain, other])
        both = [gain.id, spread.id, other.id]
        self.assertIsNone(issue("AAA近5期跑赢BBB、跑输CCC", refs=both))
        self.assertIsNone(issue("AAA单日跑输BBB和CCC", "AAA单日下跌，仍跑输两者。", refs=both))
        self.assertIsNotNone(issue("AAA近5期跑赢BBB和CCC", refs=both))
        self.assertIsNotNone(issue("AAA近5期跑赢两者", refs=both))

    def test_comparable_columns_and_snapshots_cannot_be_reversed_in_words(self):
        cases = (
            ("营业利润 · 同比变动", FILING_FORMULA, -12.0, "营业利润低于上年同期", "营业利润高于上年同期"),
            ("GAAP 毛利率 · 同比变动", FILING_FORMULA, 0.2, "毛利率上升", "GAAP 毛利率低于对照列"),
            ("期末库存 · 较对照日变动", FILING_FORMULA, 0.0, "期末库存等于对照日", "库存增加"),
            ("经营活动现金流量净额 · 同比变动", FILING_FORMULA, -2.0, "经营活动现金流量净额同比下降", "经营现金流增长"),
            ("购置固定资产支出 · 同比变动", FILING_FORMULA, 0.5, "购置固定资产支出增加", "购置固定资产支出同比减少"),
            ("结果 · 盘口中点变化", BOOK_FORMULA, 0, "盘口中点等于前次可比快照", "盘口中点高于前次可比快照"),
            ("BTCUSDT 最近资金费率 · 快照差额", FUTURES_FORMULA, -0.01, "资金费率低于前次快照", "资金费率等于前次快照"),
            ("失业率 · 相隔 1 次观测的变化量", MACRO_FORMULA, -0.2,
             "失业率低于同一归档版本的期初读数", "失业率高于同一归档版本的期初读数"),
        )
        for title, formula, value, good, bad in cases:
            metric = self.metric(title, value, formula)
            with self.subTest(title=title):
                check_directions(good, [metric])
                check_directions("无法核实" + bad, [metric])
                with self.assertRaisesRegex(QualityError, "方向"):
                    check_directions(bad, [metric])
        check_directions("当期营收低于行业平均", [self.metric("营业收入 · 同比变动", 1.0, FILING_FORMULA)])

    def test_signed_spread_in_prose_does_not_round_to_zero_or_borrow_a_different_window(self):
        short = self.metric("MU 相对 SPY · 5 期收益差", 0.0001, SPREAD_FORMULA)
        long = self.metric("MU 相对 SPY · 20 期收益差", -1.0, SPREAD_FORMULA)
        self.assertIn("跑赢", calculation_note(short))
        check_directions("MU 跑赢 SPY", [short])
        check_directions("MU 近 5 期跑赢 SPY，20 期收益差为负", [short, long])
        check_directions("若下期收益差为负，重新核对基准。", [short])
        for word in ("MU 近 5 期跑输 SPY", "SPY 20 期跑输 MU", "5 期收益差为零", "20 期收益差为正"):
            with self.subTest(word=word), self.assertRaisesRegex(QualityError, "收益差方向"):
                check_directions(word, [short, long])

    def test_risk_change_needs_an_equal_length_comparison_and_respects_drawdown_sign(self):
        drawdown = self.metric("最大回撤", -10, DRAWDOWN_FORMULA)
        volatility = self.metric("日收益波动率", 0.4, VOLATILITY_FORMULA)
        shallower = self.metric("最大回撤变化", 10, DRAWDOWN_CHANGE)
        lower = self.metric("日收益波动率变化", -0.2, VOLATILITY_CHANGE)
        equal = self.metric("日收益波动率变化", 0, VOLATILITY_CHANGE)
        for claim in ("最大回撤变浅", "最大回撤没有扩大", "日收益波动率未显著上升", "日收益波动率较上期回落"):
            with self.subTest(claim=claim), self.assertRaisesRegex(QualityError, "comparison"):
                check_directions(claim, [drawdown, volatility])
        with self.assertRaisesRegex(QualityError, "显著性"):
            check_directions("波动率显著降低", [lower])
        with self.assertRaisesRegex(QualityError, "comparison"):
            check_directions("波动率降低", [shallower])
        for claim in ("最大回撤扩大", "最大回撤未变浅", "最大回撤持平", "波动率上升", "波动率没有下降"):
            with self.subTest(claim=claim), self.assertRaisesRegex(QualityError, "方向"):
                check_directions(claim, [shallower, lower])
        check_directions("日收益波动率持平", [equal])
        check_directions("最大回撤较前期变浅，波动率下降。", [shallower, lower])
        check_directions("若下期最大回撤扩大，核查波动率是否上升。", [drawdown])

    def test_risk_comparisons_cannot_borrow_previous_citations(self):
        drawdown = self.metric("最大回撤变化", -1, DRAWDOWN_CHANGE).model_copy(update={"id": "d"})
        vol = self.metric("波动率变化", -0.2, VOLATILITY_CHANGE).model_copy(update={"id": "v"})
        first = Claim(text="最大回撤较前5期加深。", evidenceIds=["d"])
        other = Claim(text="日收益波动率较前5期略有降低，回撤加深与波动率变化方向不一致。", evidenceIds=["v"])
        reading = Reading(headline="风险方向不一", summary=[first], risks=[other], nextChecks=[])
        evidence = {"d": drawdown, "v": vol}
        self.assertIn("同一条", risk_issue(reading, evidence))
        other.evidenceIds.append("d")
        self.assertIsNone(risk_issue(reading, evidence))
        evidence["d"] = drawdown.model_copy(update={"value": 1})
        self.assertIn("变浅", risk_issue(reading, evidence))
        conditional = Claim(text="若下期回撤加深，核对波动率是否升高。", evidenceIds=["v"])
        self.assertIsNone(risk_issue(reading.model_copy(update={"risks": [conditional]}), evidence))

    def test_rolling_drawdown_followups_depend_on_the_retained_path(self):
        def prices_for(values):
            return [EvidenceItem(id=str(i), title="AAA", kind="price", instruments=["XNAS:AAA"], source="demo",
                                 unit="USD", value=value, eventDate=(NOW - timedelta(days=5-i)).date())
                    for i, value in enumerate(values)]

        def depth(values):
            return max(1 - value / high for value, high in zip(values, accumulate(values, max)))

        # Compare with brute-force best possible suffixes for all tie,
        # flat, rising and falling paths over a small price alphabet.
        for values in product((90, 100, 110), repeat=6):
            prices = prices_for(values)
            drawdown = risk_metrics(prices, "AAA")[0]
            bounds = drawdown_bounds(drawdown, {row.id: row for row in prices})
            best = [depth(values[i:] + (200,) * i) for i in range(1, 7)]
            first = next((i for i, d in enumerate(best, 1) if d < depth(values)), None)
            self.assertEqual(bounds.earliest_shallower, first, values)
            self.assertEqual(bounds.negative_next, best[0] > 0, values)

        prices = prices_for([99, 110, 110, 105, 102, 100])
        drawdown, end, _ = risk_metrics(prices, "AAA")
        evidence = [*prices, drawdown, end]
        rows = {row.id: row for row in evidence}
        self.assertEqual(drawdown_bounds(drawdown, rows).earliest_shallower, 3)
        step = AgentTaskStep(round=1, tool="risk_window", arguments={"sessions": 5}, status="ok",
                             evidenceIds=[row.id for row in evidence], durationMs=1)
        self.assertEqual(eligible("XNAS:AAA", prices[-1].eventDate, evidence, [step]), [end.id])
        check = "下一交易日收盘后复算AAA滚动5期最大回撤，检查是否较当前窗口变浅。"
        def issue(text, ref):
            claim = Claim(text=text, evidenceIds=[ref])
            return risk_issue(Reading(headline="核对回撤", summary=[], risks=[], nextChecks=[claim]), rows)

        self.assertIn("不能变浅", issue(check, drawdown.id))
        self.assertIn("E7", issue(check, drawdown.id))
        self.assertIn("最早再过 3 期", issue(check, drawdown.id))
        reading = Reading(headline="核查", summary=[], risks=[],
                          nextChecks=[Claim(text=check, evidenceIds=[drawdown.id])])
        archived = SimpleNamespace(origin=SimpleNamespace(topic="XNAS:AAA"), evidenceNumbers=[],
                                   status="completed", reading=reading, evidence=evidence)
        corrected, = archive_corrections(archived)
        self.assertEqual(corrected.evidenceIds, [drawdown.id])
        self.assertIn("3 个新收盘价", corrected.text)
        self.assertIsNone(issue(corrected.text, drawdown.id))
        self.assertIn("不能变浅", issue(check.replace("下一交易日收盘后", "两个交易日后"), drawdown.id))
        self.assertIsNone(issue(check.replace("下一交易日收盘后", "3期后"), drawdown.id))
        self.assertIsNone(issue("下一期核对最大回撤是否加深，波动率是否收窄。", drawdown.id))
        self.assertIsNone(issue("下一期核对最大回撤是否加深，期末回撤是否变浅。", drawdown.id))
        self.assertIn("不能变浅", issue("下一期核对最大回撤和波动率，观察回撤是否收窄。", drawdown.id))
        self.assertIsNone(issue(check.replace("变浅", "加深"), drawdown.id))
        self.assertIsNone(issue(check.replace("最大", "期末"), end.id))
        self.assertIsNone(issue(check.replace("下一交易日", "三个交易日后"), drawdown.id))

    def test_volume_is_not_cash_flow_or_participant_information(self):
        volume = self.metric("MU · 成交量相对此前 20 期均量", 2.4, VOLUME_FORMULA)
        self.assertEqual(calculation_note(volume), "高于前期均量")
        for statement in ("伴随主力资金净流入", "机构明显离场", "外资大幅买入"):
            with self.subTest(statement=statement), self.assertRaisesRegex(QualityError, "交易主体"):
                check_directions(statement, [volume])
        for statement in ("未必有资金净流入", "放量不能说明主力进场", "当期成交量高于均量"):
            check_directions(statement, [volume])

    def test_retest_wording_distinguishes_the_registered_question_from_an_observed_direction(self):
        for text in ("符合前次登记的检查方向，但累计收益差较前次收窄。",
                     "领先幅度较上次略有扩大，符合前次登记的复测方向。",
                     "与上期的复测方向相符。", "未命中核查方向。"):
            self.assertTrue(implies_forecast(text), text)
        for text in ("本期与上期读数方向一致。", "本次复测方向是否改变？", "与上次观测方向相反。"):
            self.assertFalse(implies_forecast(text), text)

    def test_causal_questions_need_an_explicit_test_and_cannot_hide_factual_statements(self):
        question = "核查当季费用，检验费用增长是否导致利润减少。"
        self.assertFalse(_asserts_cause(question, check=True))
        self.assertTrue(_asserts_cause(question, check=False))
        for claim in ("核查当季费用，费用增长导致利润减少。", "费用增长导致利润减少，核查是否同步。",
                      "检验成本是否导致利润减少，需求同时推动销售额增长。", "是否由消费增长驱动"):
            with self.subTest(claim=claim):
                self.assertTrue(_asserts_cause(claim, check=True))

    def test_unfilled_template_text_is_not_a_research_finding(self):
        with self.assertRaisesRegex(QualityError, "占位符"):
            check_prose("<对象和定性判断>")


class ResearchToolEvidenceTest(TestCase):
    def setUp(self):
        self.enterContext(patch.dict("os.environ", {"RICHMAN_DATA_MODE": "demo"}, clear=True))
        self.engine = create_app(crypto_provider=CryptoMarketProvider()).state.research
        self.addCleanup(self.engine.store.close)
        self.engine.now = lambda: NOW
        self.markets = PredictionMarkets(DemoPolymarket(), now=self.engine.now)
        self.registry = build_research_tool_registry(self.engine)
        self.context = ToolContext(self.engine, frozenset({"public"}), NOW, self.markets)

    def execute(self, model, *, template="cross_asset"):
        executor = ResearchTaskExecutor(model, self.registry, self.engine, clock=self.engine.now,
                                        prediction_markets=self.markets)
        return asyncio.run(executor.run("核对三类市场", template=template))

    def test_qualitative_text_cannot_smuggle_trade_instructions_prices_or_links(self):
        for value in ("建议立即买入。", "请加仓", "保证收益", "Buy now", "买\u200b入标的", "报价为123.5",
                      "成交量放大到 2.5 倍", "达到此前的两倍", "相对指标升至 １．５", "预计 3x",
                      "20期收益率为5", "成交量20期均值为 3.75", "风险敞口千分比 5‰",
                      "流入１，２３４万美元", "成交额达到 $12,356", "详情见https://example.org", "升至百分之九"):
            with self.subTest(value=value), self.assertRaises(QualityError):
                check_prose(value)
        for value in ("核对 20 期收益率与基准的方向", "成交量 20 日均值回升", "比较 5 个交易日的回报率",
                      "概率在 2026-12-03 出现变化", "净买入仍低于前月。", "下个交易日检查是否延续。", "对照 20 个交易日的价格表现。"):
            check_prose(value)

    def test_automatic_payload_excludes_asset_mapping_and_embedded_links(self):
        context = PolymarketEvidence(conditionId=DEMO_OPEN, marketEndUtc=None,
            rulesText="以正式结算为准。https://example.org/secret",
            association=PolymarketAssociation(status="confirmed", instruments=["XNAS:MU"], reason="用户私有备注"))
        item = EvidenceItem(id="local", source="demo", kind="probability", title="合约问题",
                            detail="用户私有备注", instruments=["XNAS:MU"], polymarket=context)
        rows = json.dumps(evidence_rows([item], {"local": "E1"}), ensure_ascii=False)
        self.assertIn("以正式结算为准", rows)
        for private in ("XNAS:MU", "secret", "用户私有备注", "local"):
            self.assertNotIn(private, rows)

    def test_invalid_limitations_block_publication_and_are_never_returned(self):
        class Inconsistent(CrossMarket):
            async def complete_json(self, system, payload):
                answer = json.loads(await super().complete_json(system, payload))
                if answer["action"] == "final":
                    answer["limitations"] = ["立即买入标的"]
                return json.dumps(answer)

        task = self.execute(Inconsistent())
        self.assertEqual(task.status, "needs_review")
        self.assertIsNone(task.reading)
        self.assertNotIn("立即买入标的", task.model_dump_json())

    def test_daily_market_and_actual_tradeable_book_required_together(self):
        model = CrossMarket()
        task = self.execute(model)
        self.assertEqual(task.status, "completed", task.limitations)
        payload = model.payloads[-1]
        self.assertEqual(len(payload["currentQuoteRefs"]), 3)
        self.assertNotIn("archivedNews", json.dumps(payload))
        self.assertNotIn("https://", json.dumps(payload))
        self.assertFalse(any("truncated" in (step.output or {}) for step in task.steps))
        rows = [item for item in task.evidence if item.id in task.reading.summary[0].evidenceIds]
        self.assertEqual([item.source for item in rows], ["demo", "demo", "demo"])
        self.assertEqual(rows[-1].value, .47)
        self.assertEqual(rows[-1].unit, "probability")
        self.assertEqual(rows[-1].observedAt, NOW)
        self.assertIn("样例读数", rows[-1].polymarket.rulesText)
        task = self.execute(CrossMarket(listing=True))
        self.assertEqual(task.status, "needs_review")
        self.assertIsNone(task.reading)
        self.assertIn("盘口", task.limitations[-1])

    def test_quotes_are_versioned_and_settlement_is_visible_without_a_price(self):
        async def read(condition=DEMO_OPEN):
            return await self.registry.acall("get_prediction_market", {"conditionId": condition}, self.context)

        listed = asyncio.run(self.registry.acall("list_prediction_markets", {"limit": 1}, self.context))
        self.assertEqual(listed.evidence[0].observedAt, NOW.replace(hour=12))
        self.assertFalse(listed.currentQuoteIds)
        first = asyncio.run(read())
        self.assertEqual(len(first.currentQuoteIds), 1)
        self.assertNotEqual(first.evidence[0].id, listed.evidence[0].id)
        self.context = ToolContext(self.engine, frozenset({"public"}), NOW + timedelta(minutes=3), self.markets)
        stale = asyncio.run(read())
        self.assertFalse(stale.currentQuoteIds)
        self.assertTrue(stale.data["clarifications"])
        settled = asyncio.run(read(DEMO_SETTLED))
        self.assertFalse(settled.currentQuoteIds)
        self.assertEqual(settled.data["settlementResult"]["winningOutcome"], "Yes")
        self.assertIsNotNone(settled.evidence[0].polymarket.rulesText)

    def test_non_read_only_denied_defaults_deduplicated_and_rejected_arguments_not_archived(self):
        calls = []
        self.registry = ResearchToolRegistry([
            RegisteredTool("mutate", "禁止写入", EmptyArguments, lambda *_: calls.append("write"), read_only=False),
            RegisteredTool("lookup", "读取", LimitArguments, lambda _, args: calls.append(args.limit)),
        ])
        self.assertEqual(self.registry.call("mutate", {}, self.context).error, "scope_denied")

        class UnsafeModel:
            name = "unsafe-input"

            async def complete_json(inner, system, payload):
                if payload["round"] == 1:
                    return json.dumps({"action": "tools", "toolCalls": [
                        {"id": "a", "name": "mutate"},
                        {"id": "b", "name": "lookup", "arguments": {"url": "sensitive-string"}},
                        {"id": "c", "name": "lookup", "arguments": {}},
                        {"id": "d", "name": "lookup", "arguments": {"limit": 10}},
                    ]})
                self.assertEqual([tool["name"] for tool in payload["tools"]], ["lookup"])
                self.assertNotIn("sensitive-string", json.dumps(payload))
                return json.dumps({"action": "insufficient", "limitations": ["没有可引用的证据。"]})

        task = self.execute(UnsafeModel(), template=None)
        self.assertEqual(calls, [10])
        self.assertEqual(task.status, "needs_review")
        self.assertEqual([step.error for step in task.steps], ["scope_denied", "invalid_arguments", None])
        self.assertNotIn("sensitive-string", task.model_dump_json())
