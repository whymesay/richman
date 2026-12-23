"""Offline audit of public autonomous research. Never opens credentials or starts a provider."""

import argparse
from collections import Counter
from datetime import timedelta
from decimal import Decimal
from functools import lru_cache
from itertools import accumulate
import json
from math import prod
from pathlib import Path
import sqlite3
import sys


def recalculate(evidence):
    """Check archived wire values using decimal arithmetic, independent of the production tools."""
    rows = {item["id"]: item for item in evidence}
    calculations = samples = 0

    def check(matches):
        if not matches:
            raise ValueError("独立复算与归档记录不符")

    def same(expected, actual):
        check(abs(expected - actual) < Decimal("1e-9"))

    for row in evidence:
        trace = row.get("calculation")
        if not trace:
            continue
        calculations += 1
        formula = trace["formula"]
        inputs = [rows[key] for key in trace["inputEvidenceIds"]]
        values = [Decimal(str(item["value"])) for item in inputs]
        if formula == "标的区间收益率 − 对照区间收益率":
            check(len(values) == 2 and row["unit"] == "个百分点")
            window = trace["window"]
            pairs = window["pairedReturns"]
            days = [pair["sessionDate"] for pair in pairs]
            check(days and len(days) == window["sampleCount"] and days == sorted(set(days)))
            check(window["startDate"] < days[0] == window["firstSampleDate"]
                  and days[-1] == window["lastSampleDate"] == window["endDate"])
            for field, expected in zip(("leftReturn", "rightReturn"), values, strict=True):
                factor = prod(1 + Decimal(str(pair[field])) for pair in pairs)
                same(expected, (factor - 1) * 100)
            samples += len(pairs)
            actual = values[0] - values[1]
        elif formula.startswith("(期末收盘价 / 期初收盘价"):
            check(len(values) == 2 and row["unit"] == "%")
            actual = (values[1] / values[0] - 1) * 100
        elif formula.startswith(("各日（收盘价", "（期末收盘价", "相邻收盘价", "当期成交量")):
            dates = [item["eventDate"] for item in inputs]
            expected_lengths = (21,) if formula.startswith("当期成交量") else (6, 21, 61)
            check(len(values) in expected_lengths)
            check(dates == sorted(set(dates)))
            check(row["unit"] == ("倍" if formula.startswith("当期成交量") else "%"))
            if formula.startswith("各日"):
                actual = min(price / peak - 1 for price, peak in zip(values, accumulate(values, max), strict=True)) * 100
            elif formula.startswith("（期末"):
                actual = (values[-1] / max(values) - 1) * 100
            elif formula.startswith("当期成交量"):
                actual = values[-1] * 20 / sum(values[:-1])
            else:
                returns = [right / left - 1 for left, right in zip(values, values[1:])]
                mean = sum(returns) / len(returns)
                actual = (sum((r - mean) ** 2 for r in returns) / (len(returns) - 1)).sqrt() * 100
        elif formula.startswith(("本窗口最大回撤", "本窗口日收益波动率", "本次同结果盘口中点", "本次观测值", "末次观测值 − 起始观测值")):
            check(len(values) == 2 and inputs[0]["unit"] == inputs[1]["unit"])
            check(row["unit"] == ("个百分点" if inputs[0]["unit"] == "%" else inputs[0]["unit"]))
            actual = values[0] - values[1]
        else:
            raise ValueError("归档出现尚未覆盖的计算公式")
        same(Decimal(str(row["value"])), actual)
    return calculations, samples


def source_rows(store, report_id):
    """Index the archived raw inputs, independently of the evidence copied into each task."""
    from backend.research_analysis import macro_identity

    prices, macros = {}, {}
    for symbol, snapshot in store.snapshots(report_id).items():
        for bar in snapshot.bars:
            prices[symbol, bar.sessionDate] = (snapshot.marketMeta.source, bar.close, bar.volume)
    batch = store.source_batch(report_id)
    for series in batch.macro:
        state = batch.macro_status(series.id)
        source = state.source if state else f"fred:{series.id}"
        for point in series.observations:
            identity, label = macro_identity(series.id, point, source)
            macros[series.id, point.date] = (source, point.value, identity, label)
    return prices, macros


def mark_issue(mark, evidence, prices, macros, period):
    """Verify the marked level, its raw reference and the stated change."""
    row = evidence.get(mark.evidenceId)
    if not row or row.source != mark.source or row.value != mark.value:
        return "mark_evidence"
    if mark.category == "macro":
        if macros.get((mark.id, mark.date)) != (mark.source, mark.value, row.id, row.detail):
            return "report_macro"
        history = sorted((day, stored[1]) for (topic, day), stored in macros.items()
                         if topic == mark.id and day < mark.date)
        expected = mark.value - history[-1][1] if history else None
    elif mark.category in ("equity", "crypto") and not mark.id.endswith(":intraday"):
        if prices.get((mark.id, mark.date), ())[:2] != (mark.source, mark.value):
            return "report_price"
        cutoff = mark.date - timedelta(days=mark.date.weekday()) if period == "weekly" else mark.date
        history = sorted((day, stored[1]) for (symbol, day), stored in prices.items()
                         if symbol == mark.id and day < cutoff)
        expected = None
        if history and (period != "weekly" or (cutoff - history[-1][0]).days <= 7):
            expected = float((Decimal(str(mark.value)) / Decimal(str(history[-1][1])) - 1) * 100)
    else:
        return None
    if row.eventDate != mark.date:
        return "mark_date"
    if (expected is None) != (mark.move is None) or expected is not None and abs(expected - mark.move) > 0.00000051:
        return "mark_change"
    return None


def check_sources(task, prices, macros, previous=None, db=None):
    """Check every price, volume, same-vintage macro input and each leg of the paired daily returns."""
    from backend.research_agent_source_check import SourcePacket, external_rows, task_packet
    checked = 0
    external = set()
    if getattr(task, "steps", ()):
        external = external_rows(task, {row.id: row for row in task.evidence})
        if packet := task_packet(task):
            entry = db.execute(
                "SELECT data FROM research_agent_source WHERE version=? AND report_id=? AND topic=?",
                (packet.version(), task.origin.reportId, task.origin.topic),
            ).fetchone() if db is not None else None
            reference = {d: prices[task.origin.topic, d][1] for d, _ in packet.closes
                         if (task.origin.topic, d) in prices and prices[task.origin.topic, d][0] == packet.check.primary}
            if not entry or SourcePacket.model_validate_json(entry[0]) != packet or reference != packet.reference:
                raise ValueError("source_version")
            from backend.research_agent_discovery import audit_searches
            audit_searches(db, task, packet.check)
    for item in task.evidence:
        if item.id in external:
            checked += int(item.kind == "price")
            continue
        # A follow-up retains its original comparison anchors. A new pull
        # may have a shorter history or a different release vintage.
        previous_input = (previous is not None and item.id not in task.origin.evidenceIds
                          and item == previous[0].get(item.id))
        market, series = previous[1] if previous_input else (prices, macros)
        if item.kind in ("price", "volume") and item.eventDate and item.value is not None:
            symbol, = item.instruments
            feed, close, volume = market[symbol, item.eventDate]
            if feed != item.source or (close if item.kind == "price" else volume) != item.value:
                raise ValueError("market_input")
            checked += 1
        if item.kind == "macro" and item.eventDate and item.source.startswith(("fred:", "gdelt_cloud:macro:")):
            if series[item.source.rpartition(":")[2], item.eventDate] != (
                    item.source, item.value, item.id, item.detail):
                raise ValueError("macro_input")
            checked += 1
        if item.calculation and (window := item.calculation.window) and window.pairedReturns:
            left, right = item.instruments
            previous_day = window.startDate
            for pair in window.pairedReturns:
                for symbol, change in ((left, pair.leftReturn), (right, pair.rightReturn)):
                    first = Decimal(str(market[symbol, previous_day][1]))
                    last = Decimal(str(market[symbol, pair.sessionDate][1]))
                    if abs(last / first - 1 - Decimal(str(change))) >= Decimal("1e-10"):
                        raise ValueError("paired_return")
                previous_day = pair.sessionDate
    return checked


def linked_inputs(task, report, articles):
    """Verify trigger and compare_report rows, including non-numeric article content."""
    if (task.origin.reportId != report.id or (task.origin.reportAsOf or task.origin.asOf) != report.createdAt
            or task.origin.asOf > task.createdAt):
        return None
    frozen = {item.id: item for item in report.evidence}
    evidence = {item.id: item for item in task.evidence}
    triggers = set(task.origin.evidenceIds)
    if any(row.id not in triggers or row.id in frozen and row != frozen[row.id] for row in articles):
        return None
    frozen.update({row.id: row for row in articles})
    references = triggers | {ref for step in task.steps if step.tool == "compare_report" for ref in step.evidenceIds}
    if any(ref not in frozen or evidence.get(ref) != frozen[ref] for ref in references):
        return None
    return len(references)


def audit(store, report_id, *, details=False):
    from backend.research_agent_archive import read_agent_result
    from backend.research_agent_followups import verified_follow_ups
    from backend.research_agent_news import replay_articles
    from backend.research_agent_quality import archive_warnings
    from backend.research_agent_corrections import archive_corrections
    from backend.research_models import AgentTaskRequest

    if not store.read_only:
        raise ValueError("read_only_required")
    report = store.report(report_id)
    if report is None or report.id != report_id:
        raise ValueError("unknown_report")

    @lru_cache(maxsize=4)
    def inputs_for(identifier):
        return source_rows(store, identifier)

    prices, macros = inputs_for(report_id)
    issues, counts, topics = Counter(), Counter(), set()
    review = []
    if report.method != "local_model" or not report.modelDiagnostic or report.modelDiagnostic.status != "ok":
        issues["report_model"] += 1
    if any(item.source == "demo" for item in report.evidence):
        issues["demo_evidence"] += 1
    evidence = {item.id: item for item in report.evidence}
    if len(evidence) != len(report.evidence):
        issues["duplicate_evidence"] += 1
    if not report.reading.summary or not report.marks:
        issues["empty_report"] += 1
    if any(ts and ts > report.createdAt for item in report.evidence for ts in (item.observedAt, item.publishedAt)):
        issues["future_evidence"] += 1
    claims = [*report.reading.summary, *report.reading.risks, *report.reading.nextChecks,
              *report.reading.pendingJudgments]
    for claim in claims:
        if not claim.evidenceIds or not set(claim.evidenceIds) <= evidence.keys():
            issues["report_citation"] += 1
    for mark in report.marks:
        if mark.status != "fresh":
            issues["non_fresh_mark"] += 1
        if issue := mark_issue(mark, evidence, prices, macros, report.period):
            issues[issue] += 1
    with store.connect() as db:
        verified = {}
        records = db.execute("""
            SELECT o.topic,t.id,t.status,t.request,t.data,t.isolated,o.rowid
            FROM research_agent_origin o JOIN research_agent_task t ON t.id=o.task_id
            WHERE o.report_id=? ORDER BY t.rowid
        """, (report_id,))
        for topic, task_id, status, request, raw, isolated, order in records:
            counts["tasks"] += 1
            topics.add(topic)
            if isolated:
                issues["isolated"] += 1
                continue
            try:
                original = AgentTaskRequest.model_validate_json(request)
                if original.scopes != ["public"]:
                    issues["out_of_scope"] += 1
                    continue
            except (ValueError, TypeError):
                issues["invalid_request"] += 1
                continue
            if status != "completed":
                issues["not_published"] += 1
                continue
            task = read_agent_result(raw, task_id, status, topic=topic, report_id=report_id)
            if task is None:
                issues["archive_invalid"] += 1
                continue
            if original.question != task.question or original.template != task.template:
                issues["request_mismatch"] += 1
                continue
            counts["published"] += 1
            calls = task.modelCalls
            counts["calls"] += len(calls)
            usage = [call for call in calls if call.inputTokens is not None and call.outputTokens is not None]
            counts["inputTokens"] += sum(call.inputTokens for call in usage)
            counts["outputTokens"] += sum(call.outputTokens for call in usage)
            counts["usageSamples"] += len(usage)
            counts["revised"] += int(any(row.outcome == "revise" for row in task.reviews))
            counts["directions"] += sum(len(row.directionChecks) for row in task.reviews)
            counts["directionAudits"] += int(any(row.directionChecks for row in task.reviews))
            if not calls or any(not call.reportedModel or call.reportedModel != call.requestedModel for call in calls):
                issues["model_receipt"] += 1
            if not any(call.phase == "challenge" and call.outcome == "final" for call in calls):
                issues["no_challenge"] += 1
            articles = replay_articles(store, task.origin, report.createdAt)
            if articles is None:
                issues["article_version"] += 1
                continue
            bound = linked_inputs(task, report, articles)
            if bound is None:
                issues["report_inputs"] += 1
                continue
            counts["linkedInputs"] += bound
            warnings = archive_warnings(task)
            issues.update(warnings.keys())
            if details and warnings:
                positions = {item.id: f"E{n}" for n, item in enumerate(task.evidence, 1)}
                corrections = [
                    {"kind": row.kind, "locations": row.locations, "text": row.text,
                     "refs": [positions[ref] for ref in row.evidenceIds]}
                    for row in archive_corrections(task)
                ]
                review.append({"taskId": task_id, "warnings": warnings,
                               **({"corrections": corrections} if corrections else {})})
            try:
                previous = None
                if task.origin.previousTaskId:
                    prior = store.agent_task(task.origin.previousTaskId)
                    if (not prior or prior.status != "completed" or not prior.origin or prior.origin.topic != topic
                            or prior.origin.asOf > task.origin.asOf
                            or not db.execute("SELECT 1 FROM research_agent_origin WHERE task_id=? AND rowid<?",
                                              (prior.id, order)).fetchone()):
                        issues["previous_task"] += 1
                        continue
                    if prior.origin.reportId != report_id:
                        previous = ({item.id: item for item in prior.evidence}, inputs_for(prior.origin.reportId))
                inputs = check_sources(task, prices, macros, previous, db)
                total, pairs = recalculate([item.model_dump(mode="json") for item in task.evidence])
            except (KeyError, ValueError, TypeError, ArithmeticError):
                issues["unverified_calculation_or_source"] += 1
                continue
            counts["sourceInputs"] += inputs
            counts["recalculated"] += total
            counts["dailyPairs"] += pairs
            if task.comparison or task.metricChecks:
                verified[task_id] = (order, task)
        follow_ups, missing = verified_follow_ups(db, verified)
        if missing:
            issues["unverified_follow_up"] += missing
        if follow_ups:
            counts["verifiedFollowUps"] = len(follow_ups)
            counts.update(row.result for row in follow_ups)
    return {
        "reportId": report_id, "createdAt": report.createdAt.isoformat(), "method": report.method,
        "modelStatus": report.modelDiagnostic.status if report.modelDiagnostic else None,
        "marks": len(report.marks), "reportClaims": len(claims), "topics": len(topics),
        "counts": dict(counts), "issues": dict(issues),
        **({"review": review} if details else {}),
    }


def audit_assigned(store, *, details=False):
    """Check only reports referenced by autonomous work, including previous failed attempts."""
    if not store.read_only:
        raise ValueError("read_only_required")
    with store.connect() as db:
        ids = [row[0] for row in db.execute("""
            SELECT report_id FROM research_agent_origin GROUP BY report_id ORDER BY min(rowid)
        """)]
    return [audit(store, report_id, details=details) for report_id in ids]


def main():
    parser = argparse.ArgumentParser(description="只读复核报告下的公开自主研究，输出汇总计数。")
    parser.add_argument("--database", required=True, type=Path, help="已有研究归档的 SQLite 文件")
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument("--report-id", help="报告 ID")
    scope.add_argument("--all-assigned", action="store_true", help="逐份复核已有自动任务的报告")
    parser.add_argument("--details", action="store_true", help="附上已发布任务的复查提示和任务 ID")
    args = parser.parse_args()
    if not args.database.is_file():
        parser.error("找不到归档文件")
    from backend.research_store import ResearchStore

    store = ResearchStore(args.database, read_only=True)
    try:
        reports = (audit_assigned(store, details=args.details) if args.all_assigned
                   else [audit(store, args.report_id, details=args.details)])
    except (ValueError, sqlite3.Error):
        parser.error("无法读取指定报告或归档格式不兼容")
    finally:
        store.close()
    print(json.dumps(reports if args.all_assigned else reports[0], ensure_ascii=False, indent=2))
    return int(not reports or any(item["issues"] or not item["topics"] for item in reports))


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    sys.exit(main())
