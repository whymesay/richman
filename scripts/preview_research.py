"""Exercise the autonomous planner and publication checks with scripted, offline model replies.

Run as a standalone CLI. The fixture never participates in the production model selection path.
"""

import argparse
import asyncio
from dataclasses import replace
from datetime import timedelta
import json
import os
from pathlib import Path
import signal
import sys
import tempfile
import time

if __package__:
    from .check_research_archive import recalculate
else:
    from check_research_archive import recalculate


class Demonstration:
    name = "离线流程演示（合成回复）"
    max_tokens = None

    async def read(self, *_args, **_kwargs):
        from backend.research_model import ModelReadError

        # Market reports continue to use the built-in rules.
        raise ModelReadError("no_evidence")

    async def complete_json(self, system, payload):
        if not payload.get("triggerRefs"):
            return json.dumps({"action": "insufficient", "limitations": ["离线演示只处理自动选题，请勿提交个人资料。"]})
        if measurements := payload.get("measurements"):
            directions = {
                ref: ("higher" if row["value"] > row["referenceValue"] else
                      "lower" if row["value"] < row["referenceValue"] else "unchanged")
                for ref, row in measurements.items()
            }
            first = next(iter(directions))
            return json.dumps({"action": "final", "audit": {
                "directions": directions,
                "counterexample": {
                    "text": "本次只核对归档窗口，更早或更晚的样本可能呈现不同方向。",
                    "evidenceIds": [first],
                },
            }})
        calls = [row for row in payload["toolResults"] if row["tool"] not in ("event_window", "volume_window")]
        if payload.get("metricCheck", {}).get("ref") and len(calls) == 1:
            args = {"sessions": 20}
            if payload.get("volumeRef"):
                args["comparison"] = "previous"
            return json.dumps({"action": "tools", "toolCalls": [{"id": "risk", "name": "risk_window", "arguments": args}]})
        if not calls:
            benchmarks = payload["benchmarks"]
            names = {entry["name"] for entry in payload["tools"]}
            tool = "price_window" if "price_window" in names else "compare_report"
            args = {}
            if benchmarks:
                tool = "relative_window"
                args = {"benchmark": "ARCX:SPY" if "ARCX:SPY" in benchmarks else benchmarks[0]}
            tools = [{"id": "demo", "name": tool, "arguments": args}]
            if "risk_window" in names:
                risk_args = {"sessions": 20}
                if payload.get("volumeRef"):
                    risk_args["comparison"] = "previous"
                tools.append({"id": "risk", "name": "risk_window", "arguments": risk_args})
            return json.dumps({"action": "tools", "toolCalls": tools})
        if not calls[0]["evidenceRefs"]:
            return json.dumps({"action": "insufficient", "limitations": ["本次样例缺少可比数据。"]})

        subject = payload["topic"].split(":")[-1]
        evidence = {row["ref"]: row for row in payload["evidence"]}
        primary = payload["triggerRefs"][0]
        other = calls[0]["evidenceRefs"][0]
        comparison = evidence[other]
        previous = payload.get("previous", {})
        check = previous.get("comparison", {})
        tracking = {"verdict": "inconclusive" if previous else "initial", "watch": "any"}
        refs = [primary, other, *previous.get("refs", [])[:1]]
        for name in ("anchor", "observed"):
            if check.get(name):
                refs.append(check[name])
        headline = "样例观测仍需下期数据核对"
        finding = "本次报告保留了当时可用的观测和参照数据。"
        risk = "发布时间和统计口径不同，不能直接判断是否同步。"
        risk_refs = [other]
        next_check = "下次同口径数据发布时，检查方向是否发生变化。"
        anchor = primary
        if calls[0]["tool"] in ("price_window", "relative_window"):
            relative = calls[0]["tool"] == "relative_window"
            sessions = calls[0]["data"]["sessions"]
            horizon = "单日" if sessions == 1 else f"近{sessions}期"
            peer = calls[0]["data"].get("benchmark", "").split(":")[-1]
            value = comparison["value"]
            direction = "higher" if value > 0 else "lower" if value < 0 else "unchanged"
            if relative:
                relation = {"higher": "高于", "lower": "低于", "unchanged": "等于"}[direction]
                headline = f"{subject} {horizon}表现{relation} {peer}"
                finding = f"按{horizon}的收盘价计算，{subject} 的收益{relation} {peer}。"
            else:
                movement = {"higher": "走高", "lower": "走低", "unchanged": "持平"}[direction]
                headline = f"{subject} {horizon}收盘价{movement}"
                finding = f"{horizon}从期初到期末，{subject} 收盘价{movement}，仍需检查中间波动。"
            risk = "区间收益不能反映中途最大跌幅，换一个观察窗口可能得到不同结果。"
            if len(calls) > 1 and calls[1]["evidenceRefs"]:
                risk_refs = calls[1]["evidenceRefs"][:2]
                worst, end = (evidence[ref]["value"] for ref in risk_refs)
                risk = ("期末仍低于窗口峰值，期间最大回撤还需结合持有时点判断。" if end < 0 else
                        "期末已回到窗口高点，期间仍出现过回撤。" if worst < 0 else
                        "窗口内未出现收盘回撤，仍无法排除盘中波动。")
                if calls[1]["data"].get("previousEnd"):
                    changes = calls[1]["evidenceRefs"][3:5]
                    drawdown, volatility = (evidence[ref]["value"] for ref in changes)
                    depth = "变浅" if drawdown > 0 else "加深" if drawdown < 0 else "持平"
                    spread = "上升" if volatility > 0 else "下降" if volatility < 0 else "持平"
                    risk += f"与前一等长窗口相比，最大回撤{depth}，日收益波动率{spread}。"
                    risk_refs.extend(changes)
            outcome = check.get("result")
            if outcome in ("met", "missed"):
                met = outcome == "met"
                tracking["verdict"] = "supported" if met else "challenged"
                finding = ("上次收盘方向条件已满足。" if met else "上次收盘方向条件未满足。") + finding
            if subject == "WDC" and relative and other in payload.get("retestRefs", []):
                anchor = other
                next_check = f"获得下一份完整收盘数据时，用原窗口核查相对 {peer} 的收益差方向是否延续。"
                tracking.update(watch="price", retest={"evidenceId": other, "test": "repeat"})
                status = payload.get("metricCheck", {}).get("status")
                if status in ("changed", "continued"):
                    direction_note = "改变" if status == "changed" else "延续"
                    finding += f"相对基准收益差的方向与前次相比已经{direction_note}。"
            elif payload["testableRefs"]:
                anchor = payload["testableRefs"][0]
                refs.append(anchor)
                relation = {"higher": "高于", "lower": "低于", "unchanged": "等于"}[direction]
                next_check = f"下一期收盘后，核对收盘价是否{relation}本次基准。"
                sessions = 1 if "1" in payload.get("sessionTargets", {}).get(anchor, {}) else None
                tracking.update(watch="price", condition={"evidenceId": anchor, "direction": direction, "sessions": sessions})
        if quote := payload.get("quoteRef"):
            value = evidence[quote]["value"]
            move = "高于" if value > 0 else "低于" if value < 0 else "等于"
            headline = f"样例合约 {subject} 的盘口中点{move}前次快照"
            finding = f"这两次报价的合约规则与结果相同，最新盘口中点{move}前次快照。"
            risk = "盘口中点不代表实际发生概率，价差和深度也会影响可成交价格。"
            next_check = "下次更新时，核对判定规则、截止时间及该结果的盘口中点是否发生改变。"
            risk_refs = [quote]
        if volume := payload.get("volumeRef"):
            refs.append(volume)
            finding += "与此前完整交易日相比，当期明显放量，但无法由此判断资金净流向。"
        for pair in payload.get("crossChecks", []):
            refs.extend(pair["refs"])
            finding += pair["detail"]
        for ref, row in evidence.items():
            if row.get("title") == "MU 模拟经营公告" and not previous:
                refs.append(ref)
                finding += "公告只说明公司更新了经营安排，后续市场表现尚待复盘。"
        for event in payload.get("eventWindows", []):
            if event["status"] == "observed":
                ref = event["relativeRef"] or event["returnRef"]
                refs.append(ref)
                measured = evidence[ref]["value"]
                sign = "为正" if measured > 0 else "为负" if measured < 0 else "持平"
                measure = "相对基准的收益差" if event["relativeRef"] else "收盘收益"
                finding += f"公告后已完成窗口的{measure}{sign}，这段变化也可能受其他消息影响。"
        return json.dumps({
            "action": "final", "tracking": tracking, "limitations": ["离线样例使用预设回复，仅供检查工作流程。"],
            "reading": {
                "headline": headline, "summary": [{"text": finding, "evidenceIds": list(dict.fromkeys(refs))}],
                "risks": [{"text": risk, "evidenceIds": risk_refs}],
                "nextChecks": [{"text": next_check, "evidenceIds": [anchor]}],
            },
        })


async def replay(engine, provider):
    """Feed earlier sessions to real workers, leaving the final one for the normal lifespan."""
    from backend.polymarket import PredictionMarkets
    from backend.polymarket_source import DemoPolymarket
    from backend.research_materials import MaterialExcerpt, ResearchMaterial
    from backend.research_sources import SourceBatch, SourceDocument
    from backend.research_tasks import ResearchTaskManager

    assets, clock, original = engine.assets, engine.now, engine.sources

    class ExampleSources:
        def collect(self, now):
            if provider.offset != 2:
                return SourceBatch()
            address = "https://example.invalid/demo/announcement"
            return SourceBatch(documents=[SourceDocument(
                id="sample-announcement", title="MU 模拟经营公告", source="demo", publisher="合成公告",
                kind="official", url=address, publishedAt=now - timedelta(minutes=10), instruments=["XNAS:MU"],
                material=ResearchMaterial(excerpts=[MaterialExcerpt(
                    label="演练材料", text="本段为虚构样例。公司更新下一阶段的经营安排，执行情况待复核。", url=address,
                )]),
            )])
    # Advance the book cache together with the replayed market clock.
    markets = PredictionMarkets(DemoPolymarket(), now=lambda: engine.now(), elapsed=lambda: engine.now().timestamp())
    manager = ResearchTaskManager(lambda: engine, lambda: markets, engine.store, clock=lambda: engine.now())
    try:
        engine.assets = ["XNAS:MU", "XNAS:WDC", "ARCX:SPY"]
        engine.sources = ExampleSources()
        await manager.start()
        for offset in (2, 1):
            provider.offset = offset
            moment = provider.snapshot("XNAS:MU").market_meta.through + timedelta(minutes=15)
            engine.now = lambda moment=moment: moment
            report = await engine.run("close", markets)
            async with asyncio.timeout(30):
                while True:
                    status = await manager.automation()
                    if status.lastReportId == report.id and not status.active and not status.pending:
                        if status.needsAttention:
                            raise SystemExit("跨期演练出现未核实的判断")
                        break
                    await asyncio.sleep(.05)
    finally:
        await manager.close()
        engine.assets, engine.now, engine.sources, provider.offset = assets, clock, original, 0
    return await engine.run("premarket", markets)


def verify(app, latest):
    from fastapi.testclient import TestClient

    endpoint = "/api/v1/research/agent/tasks"
    with TestClient(app, client=("127.0.0.1", 1234), base_url="http://127.0.0.1:8000") as client:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            view = client.get(endpoint, params={"compact": True}).raise_for_status().json()
            status = view["automation"]
            if (status["lastReportId"] == latest.id and status["completed"]
                    and not status["active"] and not status["pending"]):
                break
            time.sleep(.1)
        else:
            raise SystemExit("离线演示未能完成自动选题和归档")
        ids = {row["id"] for row in view["tasks"]}
        topics = {row["origin"]["topic"] for row in view["tasks"]}
        waiting = [row for row in view["tasks"] if row["waitingForEvidence"]]
        # The first book has no comparable snapshot. No model may run on it.
        if (len(waiting) != 1 or not waiting[0]["origin"]["topic"].endswith(":Yes")
                or waiting[0]["status"] != "needs_review" or waiting[0]["modelCalls"]
                or not any(row["status"] == "completed" and row["origin"]["topic"] == waiting[0]["origin"]["topic"]
                           and row["createdAt"] > waiting[0]["createdAt"] for row in view["tasks"])):
            raise SystemExit("首份快照未正确等待补证，或下一次报价没有自动触发")
        if (status["needsAttention"] or status["awaitingEvidence"] or status["completed"] != len(ids) - len(waiting)
                or status["tracked"] != len(topics)
                or not {"XNAS:MU", "ARCX:SPY", "CRYPTO:BTC-USD"} <= topics or status["tokenLimit"] is not None):
            raise SystemExit("离线演练未覆盖预期主题或仍有待复核任务")
        observed, contrasts, tools = set(), set(), set()
        originals = {}
        audited = 0
        risk_windows = set()
        repeated = 0
        calculations = samples = 0
        for task_id in ids:
            task = client.get(endpoint + "/" + task_id).raise_for_status().json()
            if task_id == waiting[0]["id"]:
                if (task["reading"] or [s["tool"] for s in task["steps"]] != ["quote_change"]
                        or task["steps"][0]["evidenceIds"]):
                    raise SystemExit("首份报价不应产生差额或判断")
                continue
            if (task["status"] != "completed" or task["model"] != Demonstration.name
                    or not task["steps"]
                    or not task["reviews"] or task["reviews"][-1]["outcome"] != "verified"
                    or not task["modelCalls"] or task["modelCalls"][-1]["phase"] != "challenge"):
                raise SystemExit(f"离线任务 {task_id} 未完成独立复核")
            tools.update(step["tool"] for step in task["steps"] if step["requestedBy"] == "system")
            if check := task["comparison"]:
                observed.add(check["result"])
                if task["origin"]["previousTaskId"] not in ids:
                    raise SystemExit("前次判断没有保留原任务")
            count, paired = recalculate(task["evidence"])
            calculations += count
            samples += paired
            values = {row["id"]: row["value"] for row in task["evidence"]}
            evidence = set(values)
            originals[task_id] = evidence
            reading = task["reading"]
            for record in task["reviews"][-1].get("directionChecks", []):
                value, reference = values[record["evidenceId"]], record["referenceValue"]
                if record["direction"] != ("higher" if value > reference else "lower" if value < reference else "unchanged"):
                    raise SystemExit("逐项反证中的方向不符合原始数据")
                audited += 1
            cited = {ref for section in ("summary", "risks") for item in reading[section] for ref in item["evidenceIds"]}
            for step in task["steps"]:
                if step["tool"] == "quote_change":
                    ref, current, earlier = step["evidenceIds"]
                    if ref not in cited or values[ref] != round(values[current] - values[earlier], 12):
                        raise SystemExit("盘口差额或引用未通过复算")
            for measurement in task.get("metricChecks", []):
                if measurement["status"] in ("continued", "changed"):
                    if (measurement["sourceTaskId"] not in ids or measurement["observedEvidenceId"] not in cited
                            or measurement["observedValue"] != values[measurement["observedEvidenceId"]]):
                        raise SystemExit("复测未连回原任务或本期结果")
                    repeated += 1
            risk_windows.update(
                row["title"].split("期")[-1] for row in task["evidence"]
                if row["id"] in cited and row["title"].endswith(("最大回撤变化", "日收益波动率变化"))
            )
            for pair in task["crossChecks"]:
                if len(set(pair["evidenceIds"])) != 2 or not set(pair["evidenceIds"]) <= cited:
                    raise SystemExit("方向分歧未同时覆盖两项原始数据")
                contrasts.add(pair["kind"])
            if (len(evidence) != len(task["evidence"])
                    or any(not reading[section] or not all(claim["evidenceIds"] and set(claim["evidenceIds"]) <= evidence
                                                         for claim in reading[section])
                           for section in ("summary", "risks", "nextChecks"))
                    or any(not set(row["calculation"]["inputEvidenceIds"]) <= evidence
                           for row in task["evidence"] if row["calculation"])
                    or any(step["status"] != "ok" or not set(step["evidenceIds"]) <= evidence for step in task["steps"])):
                raise SystemExit(f"离线任务 {task_id} 归档引用或计算输入不完整")
        if repeated < 2:
            raise SystemExit("未完成两轮相邻收盘的原口径复测")
        if risk_windows != {"最大回撤变化", "日收益波动率变化"}:
            raise SystemExit("演练未覆盖相邻等长窗口的风险比较")
        if not audited:
            raise SystemExit("演练未覆盖单独的计算方向复核")
        if not {"event_window", "volume_window", "quote_change"} <= tools:
            raise SystemExit("未完成公告、盘口和放量信号的自动核验")
        if "relative_return" not in contrasts:
            raise SystemExit("缺少标的与同期收益差的方向分歧")
        follow_ups = view["quality"]["followUps"]
        if (view["quality"]["unverifiedFollowUps"]
                or not {"met", "missed", "continued"} <= {row["result"] for row in follow_ups}
                or any(row["sourceEvidenceId"] not in originals[row["sourceTaskId"]]
                       or row["observedEvidenceId"] not in originals[row["taskId"]] for row in follow_ups)):
            raise SystemExit("近期核查未能关联登记任务及本次计算")
        if not {"met", "missed"} <= observed:
            raise SystemExit(f"未覆盖两种方向核查结果 {observed}")
        history = client.get(endpoint, params={"compact": True, "topicHistory": "XNAS:MU"}).json()["topics"]
        if history["total"] != 3 or len(history["outcomes"]["items"]) != 2:
            raise SystemExit("跨期核查记录不完整")
        windows = history["items"][0]["eventWindows"]
        if ([row["status"] for row in windows] != ["observed", "pending"]
                or not windows[0]["relativeEvidenceId"] or windows[0]["sourceTaskId"] != history["items"][-1]["taskId"]):
            raise SystemExit("公告后跨期复盘未保留原任务或同期基准")
        dashboard = client.get("/api/v1/research/autopilot").raise_for_status().json()
        linked = dashboard["reportResearch"]
        expected = {row["id"] for row in view["tasks"] if row["origin"]["reportId"] == latest.id}
        linked_tasks = []
        for number in range(1, linked["pages"] + 1):
            params = {"compact": True, "topicReport": latest.id, "topicPage": number}
            page = client.get(endpoint, params=params).raise_for_status().json()["topics"]
            if (page["reportId"] != latest.id or page["page"] != number or page["total"] != len(expected)
                    or number == 1 and page != linked):
                raise SystemExit("自动驾驶与报告任务分页不一致")
            linked_tasks.extend(row["taskId"] for row in page["items"])
        if len(linked_tasks) != len(expected) or set(linked_tasks) != expected:
            raise SystemExit("自动驾驶面板引用了不同报告的任务")
        probe = client.post("/api/v1/research/agent/probe", headers={"X-Richman-Action": "research"},
                            json={key: status[key] for key in ("provider", "model", "policy")}).raise_for_status().json()
        after = client.get(endpoint, params={"compact": True}).raise_for_status().json()
        if not probe["verified"] or ids != {row["id"] for row in after["tasks"]}:
            raise SystemExit("合成多轮验收未通过或意外产生了正式任务")
        print(f"已逐项核验 {len(topics)} 个主题、{status['completed']} 项合成研究的结论、风险与引用，"
              f"独立复算 {calculations} 个指标和 {samples} 组逐日收益。首份快照等待补证，后续报价已自动跟进。"
              "覆盖方向条件满足、未满足、基准分歧、成交量复算、指标复测、风险变化及公告后复盘，另通过隔离多轮验收。")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serve", action="store_true", help="Start a temporary, loopback-only demo backend")
    parser.add_argument("--port", default=8000, type=int)
    parser.add_argument("--web-port", default=5173, type=int, help="Port of the loopback frontend")
    args = parser.parse_args()
    if args.serve and (not 1 <= args.web_port <= 65535 or not 1 <= args.port <= 65535 or args.web_port == args.port):
        parser.error("请为前端和 API 指定两个不同的有效端口。")
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    with tempfile.TemporaryDirectory(prefix="richman-agent-preview-") as folder:
        # No inherited providers, notifications, credentials or paths to existing databases.
        path = os.environ["PATH"]
        os.environ.clear()
        os.environ.update(PATH=path, HOME=folder, RICHMAN_DATA_MODE="demo", RICHMAN_PORT=str(args.web_port),
                          RICHMAN_RESEARCH_DB=str(Path(folder) / "bootstrap.sqlite3"))
        from backend.app import create_app
        from backend.crypto import CryptoMarketProvider
        from backend.demo import DEMO_FETCHED_AT, DemoUsEquityProvider
        from backend.research_metrics import prediction_close_at
        from backend.research_store import ResearchStore

        class HistoricalEquities(DemoUsEquityProvider):
            offset = 0

            def snapshot(self, instrument_id):
                sample = super().snapshot(instrument_id)
                if not self.offset:
                    if instrument_id == "XNAS:WDC":
                        # Recompute the indicator in the normal overview path with an explicit volume spike.
                        history = sample.bars[-21:-1]
                        raw = sum(row.volume for row in history) / 20
                        bar = sample.bars[-1].model_copy(update={"volume": float(round(raw * 2.4))})
                        return replace(sample, bars=[*sample.bars[:-1], bar])
                    return sample
                # Truncate before computing any indicators or exposing news.
                bars = sample.bars[:-self.offset]
                through = prediction_close_at("equity", bars[-1].sessionDate)
                return replace(sample, bars=bars, news=(),
                               market_meta=sample.market_meta.model_copy(update={
                                   "through": through, "fetchedAt": through + timedelta(minutes=5),
                               }))

        provider = HistoricalEquities()
        app = create_app(provider=provider, crypto_provider=CryptoMarketProvider(), research_automatic=True,
                         research_store=ResearchStore(Path(folder) / "preview.sqlite3"))
        app.state.research.local_model = Demonstration()
        # Match the demo market vintage. Do not show a past date as the next
        # observation just because the host machine is ahead of these fixtures.
        started = time.monotonic()
        app.state.research.now = lambda: DEMO_FETCHED_AT + timedelta(hours=8, seconds=time.monotonic() - started)
        latest = asyncio.run(replay(app.state.research, provider))
        if args.serve:
            import uvicorn

            uvicorn.run(app, host="127.0.0.1", port=args.port)
        else:
            verify(app, latest)


if __name__ == "__main__":
    # Uvicorn replays SIGTERM after draining requests. Unwind the temporary
    # directory context when the launcher stops its child process.
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        main()
    except KeyboardInterrupt:
        pass
